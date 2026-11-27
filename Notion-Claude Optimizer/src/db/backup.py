"""
Nightly backup manager.

For SQLite: copies the database file using the sqlite3 backup API (atomic).
For PostgreSQL: exports via pg_dump to a portable .dump file (custom format).

Both write atomically (temp file → rename) so cloud-sync folders are safe.

Two optional destinations are supported:
  BACKUP_CLOUD_DIR  — Google Drive (or similar); keeps only the 1 most recent backup.
  BACKUP_LOCAL_DIR  — External HDD (or similar); keeps the N most recent backups
                      (controlled by BACKUP_LOCAL_COUNT, default 6).

If only the legacy BACKUP_DIR key is configured it is treated as the local destination.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from src.core.config import BASE_DIR, get_env, get_secret, logger


# ── pg_dump discovery ─────────────────────────────────────────────────────────

def _find_pg_dump() -> str | None:
    """Return the path to pg_dump, or None if not found."""
    override = get_env("PG_DUMP_PATH", "").strip()
    if override and Path(override).is_file():
        return override
    found = shutil.which("pg_dump")
    if found:
        return found
    if os.name == "nt":
        prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        for version in range(17, 11, -1):
            candidate = prog / "PostgreSQL" / str(version) / "bin" / "pg_dump.exe"
            if candidate.is_file():
                return str(candidate)
    return None


# ── BackupManager ─────────────────────────────────────────────────────────────

class BackupManager:
    FILE_PREFIX    = "notion_mirror_"
    FILE_SUFFIX_PG = ".dump"
    FILE_SUFFIX_SQ = ".db"

    def __init__(self):
        self._pg_dump = _find_pg_dump()
        self._backend = get_env("DB_BACKEND", "sqlite").strip().lower()

    # ── Destination helpers ───────────────────────────────────────────────────

    def _cloud_dir(self) -> Path | None:
        d = get_env("BACKUP_CLOUD_DIR", "").strip()
        return Path(d).expanduser() if d else None

    def _local_dir(self) -> Path | None:
        d = get_env("BACKUP_LOCAL_DIR", "").strip()
        if d:
            return Path(d).expanduser()
        # Backward compat: fall back to old BACKUP_DIR
        old = get_env("BACKUP_DIR", "").strip()
        return Path(old).expanduser() if old else None

    def _local_count(self) -> int:
        try:
            return max(1, int(get_env("BACKUP_LOCAL_COUNT", "6") or "6"))
        except ValueError:
            return 6

    # ── Public API ────────────────────────────────────────────────────────────

    def is_configured(self) -> bool:
        return bool(self._cloud_dir() or self._local_dir())

    def backup_dir_exists(self) -> bool:
        cloud = self._cloud_dir()
        local = self._local_dir()
        return bool(
            (cloud and cloud.is_dir()) or
            (local and local.is_dir())
        )

    @property
    def _file_suffix(self) -> str:
        return self.FILE_SUFFIX_SQ if self._backend == "sqlite" else self.FILE_SUFFIX_PG

    def today_backup_exists(self) -> bool:
        date_str = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
        suffix   = self._file_suffix
        for dest in filter(None, [self._cloud_dir(), self._local_dir()]):
            if not dest.is_dir():
                continue
            for f in dest.glob(f"{self.FILE_PREFIX}*{suffix}"):
                if date_str in f.name:
                    return True
        return False

    def run_backup(self) -> tuple[bool, str]:
        """Write a backup to each configured destination. Returns (all_ok, message)."""
        # Reload config in case settings changed since __init__
        self._backend = get_env("DB_BACKEND", "sqlite").strip().lower()
        self._pg_dump = _find_pg_dump()

        cloud = self._cloud_dir()
        local = self._local_dir()

        if not cloud and not local:
            return False, "No backup destination configured."

        ts        = datetime.now(tz=timezone.utc).strftime("%Y%m%d-%H%M%S")
        dest_name = f"{self.FILE_PREFIX}{ts}_full{self._file_suffix}"

        results: list[tuple[str, bool, str]] = []

        if cloud:
            ok, msg = self._write_to_dest(cloud, dest_name)
            if ok:
                self._prune_to_count(cloud, 1)
            results.append(("Cloud", ok, msg))

        if local:
            ok, msg = self._write_to_dest(local, dest_name)
            if ok:
                self._prune_to_count(local, self._local_count())
            results.append(("Local", ok, msg))

        all_ok  = all(ok for _, ok, _ in results)
        message = "  |  ".join(f"{label}: {msg}" for label, _, msg in results)
        return all_ok, message

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _write_to_dest(self, dest_dir: Path, filename: str) -> tuple[bool, str]:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return False, f"Cannot create directory: {exc}"
        dest_path = dest_dir / filename
        if self._backend == "sqlite":
            return self._run_sqlite_backup(dest_path)
        return self._run_pg_backup(dest_path)

    def _prune_to_count(self, dest_dir: Path, keep: int) -> None:
        """Delete oldest backups from dest_dir, retaining only `keep` files."""
        if not dest_dir.is_dir():
            return
        suffix = self._file_suffix
        files  = sorted(dest_dir.glob(f"{self.FILE_PREFIX}*{suffix}"), key=lambda f: f.name)
        for f in files[:-keep] if len(files) > keep else []:
            try:
                f.unlink()
                logger.info(f"Pruned old backup: {f.name}")
            except Exception as exc:
                logger.warning(f"Could not prune {f.name}: {exc}")

    # ── SQLite backup ─────────────────────────────────────────────────────────

    def _run_sqlite_backup(self, dest_path: Path) -> tuple[bool, str]:
        db_path_str = get_env("SQLITE_PATH", "").strip()
        db_path = Path(db_path_str) if db_path_str else BASE_DIR / "data" / "notion_mirror.db"
        if not db_path.exists():
            return False, "SQLite database file not found."
        tmp = dest_path.with_suffix(".tmp")
        try:
            src = sqlite3.connect(str(db_path))
            dst = sqlite3.connect(str(tmp))
            src.backup(dst)
            dst.close()
            src.close()
            tmp.replace(dest_path)
            size_mb = dest_path.stat().st_size / (1024 * 1024)
            logger.info(f"SQLite backup written: {dest_path} ({size_mb:.1f} MB)")
            return True, f"Saved {dest_path.name} ({size_mb:.1f} MB)"
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            return False, str(exc)

    # ── PostgreSQL backup ─────────────────────────────────────────────────────

    def _run_pg_backup(self, dest_path: Path) -> tuple[bool, str]:
        self._pg_dump = _find_pg_dump()
        if not self._pg_dump:
            return False, (
                "pg_dump not found. Install PostgreSQL client tools, or set "
                "PG_DUMP_PATH in Settings."
            )

        host   = get_env("PG_HOST",   "localhost")
        port   = get_env("PG_PORT",   "5432")
        user   = get_env("PG_USER",   "postgres")
        dbname = get_env("PG_DBNAME", "notion_mirror")
        passwd = get_secret("PG_PASSWORD", "")
        env    = {**os.environ, "PGPASSWORD": passwd}

        try:
            fd, tmp_path = tempfile.mkstemp(
                suffix=".tmp", prefix=dest_path.stem, dir=dest_path.parent
            )
            os.close(fd)
        except Exception as exc:
            return False, f"Cannot write to backup directory: {exc}"

        cmd = [
            self._pg_dump,
            "-h", host, "-p", port, "-U", user,
            "-F", "c",
            "-f", tmp_path,
            dbname,
        ]

        try:
            result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=300)
            if result.returncode != 0:
                Path(tmp_path).unlink(missing_ok=True)
                return False, f"pg_dump failed: {result.stderr.strip()}"
            Path(tmp_path).rename(dest_path)
            size_mb = dest_path.stat().st_size / (1024 * 1024)
            logger.info(f"PostgreSQL backup written: {dest_path} ({size_mb:.1f} MB)")
            return True, f"Saved {dest_path.name} ({size_mb:.1f} MB)"
        except subprocess.TimeoutExpired:
            Path(tmp_path).unlink(missing_ok=True)
            return False, "pg_dump timed out after 5 minutes."
        except Exception as exc:
            Path(tmp_path).unlink(missing_ok=True)
            return False, f"Backup error: {exc}"

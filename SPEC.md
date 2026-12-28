# Notion-Claude Optimizer: spec

Last updated: 2026-12-28

## Purpose

Kept a copy of a Notion workspace on a Windows PC so that Claude could search it quickly and cheaply.

## Status

No longer used or developed by its author since December 2026. It is kept for reference and is free to use under its licence.

## What it does

- Copies Notion pages to the PC every few minutes, including deletions.
- Lets Claude Desktop search the copy through a local MCP server.
- Tries to repair sync errors by itself and does nightly upkeep.
- Backs up the database to Google Drive and a local disk.

## How it works

- A Python app in the Windows system tray, with its code in `Notion-Claude Optimizer/src/`.
- Data is kept in SQLite by default, with PostgreSQL as an option.
- Reading uses the local copy. Changes are written to Notion.
- Keys are kept in a local `.env` file, which must never be committed.

## Updating and releasing

Pull the latest code and run the setup in the `Notion-Claude Optimizer` folder. `build_launcher.bat` rebuilds the Windows launcher. `WEAVE.md` is a beginner's guide.

## Known limits

- Windows only.
- The copy can be a few minutes behind Notion.
- The README still uses the older name, Notion Local Sync, in its title.
- Only the sync improvements have automated tests.

## What's next

Nothing planned.

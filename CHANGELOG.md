# Changelog

This tracks what changed between versions of localclean, newest first.
It exists so "what changed since last time" is answered by reading one
file instead of comparing folders or file names by hand — that job now
belongs to git (each commit is a timestamped, attributed snapshot) plus
this human-readable summary of *why* each one mattered.

Format follows [Keep a Changelog](https://keepachangelog.com/). Versions
correspond to git tags (`git tag`), not to copies of files.

## [Unreleased]

### Fixed
- Dashboard SmartScan and CLI `scan` used to report two different Downloads
  numbers under lookalike labels: CLI "Old Downloads" was
  `scan_old_downloads()` (entries over 50 MB; files also skip if newer than
  60 days *and* under 50 MB), while the dashboard tile "Large Downloads
  folder" was a raw `du` of the entire ~/Downloads tree. SmartScan now
  calls the same `scan_old_downloads()` path, titled "Old Downloads". The
  same class of silent disagreement existed for Adobe (two hardcoded
  folders vs `build_adobe_trash_plan()`), .DS_Store (`find` + 6 KB guess vs
  real file sizes on the CLI roots), Trash (user Trash only vs user +
  volume trashes), and User Caches (local `_du` vs `scan_simple_directory`).
  Those tiles now reuse the CLI scanners. `_du()` in smartscan.py still
  exists as a thin wrapper around `run_du_size`. SmartScan still does **not**
  pass `global_excludes` into those scanners (no config ctx on the dashboard
  path) — flagged only, not fixed in this pass. Regression:
  `tests/test_smartscan_align.py`.
- `global_excludes` only protected `scan` and `clean`. Other commands that
  actually move (or rewrite) user files never consulted the same patterns:
  `devclean`, `languages`, `uninstall`, `ubinary`, `maintain` (Adobe caches
  and `memory_relief`), `smooth` (via `memory_relief` / Adobe), and
  `privacy`. Each now reads `_app_config(ctx).global_excludes` and drops
  matching paths via `_matches_exclude` before they enter the deletion /
  thinning plan. `protect` is deliberately exempt (hardcoded PUA leftovers,
  not general user files — an exclude must not be able to hide malware).
  `snapshots` is also left alone: it deletes APFS Time Machine snapshots by
  name through `tmutil`, not paths `global_excludes` can describe. Coverage
  in `tests/test_command_excludes.py` for Adobe, `devclean`, and uninstall
  plans.
- Exclude matching missed a real macOS quirk: `/tmp` and `/var` are symlinks
  to `/private/tmp` and `/private/var`, so resolving a scanned path (for
  accurate `du` sizing) could rewrite it to a form that no longer matched an
  exclude pattern written the natural way. Caught by actually running the
  test suite on macOS (not just in a Linux sandbox) — `scan_simple_directory`
  now checks both the resolved and as-configured forms of each path. Also
  fixed a related edge case in the exclude matcher's multi-segment fallback
  (`Path(core).parts` instead of a raw "/".split()). New regression test:
  `ScanSimpleDirectorySymlinkExcludeTests`.
- `global_excludes` and per-category exclude patterns (documented in
  `README.md` and `config.example.toml`) were accepted by every scanner
  function but never actually applied anywhere, and the `clean` command
  didn't even pass them into the scan at all — so a configured exclude
  protected nothing, in preview or in real execution. Added
  `_matches_exclude()` in `localclean/core/scanner.py`, wired it into
  every scan_* function and into `clean`, and added
  `tests/test_scanner_excludes.py` to keep it that way.

## [0.1.0-dev] - 2026-09-04

Initial tracked baseline: safe-by-default dry-run scanning across
caches, logs, trash, .DS_Store, old downloads, browser caches, Adobe,
dev artifacts and Xcode; `send2trash`-based execution with JSON +
Markdown reports and an `undo` command; Mac Mini health diagnostics;
Launch Agents / Background Items inspector; app uninstaller; local
PUA/threat check (`protect`); SmartScan priority dashboard; menu bar
and dashboard companions in `bin/`.

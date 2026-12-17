# Changelog

This tracks what changed between versions of localclean, newest first.
It exists so "what changed since last time" is answered by reading one
file instead of comparing folders or file names by hand — that job now
belongs to git (each commit is a timestamped, attributed snapshot) plus
this human-readable summary of *why* each one mattered.

Format follows [Keep a Changelog](https://keepachangelog.com/). Versions
correspond to git tags (`git tag`), not to copies of files.

## [Unreleased]

### Safer removal (macOS 27.3 review, batch 1)
- Removing system items with the password dialog: two files with the same name
  (e.g. one plist in both LaunchAgents and LaunchDaemons) got the same Trash
  name, so the second replaced the first for good. Each item now gets its own
  name, and nothing in the Trash is ever replaced.
- Those removals are now saved in the same report as the rest of the cleanup, so
  `undo` finds them. macOS won't let `undo` write to system folders, so it
  prints the exact command to put each one back.
- "Moved" is now checked on disk, item by item. Before, only the last item's
  result counted, so a failed move could be reported as done.
- A background helper is called "left behind" only when its program is certainly
  gone. A folder localclean can't read, or a disk that isn't connected, used to
  count as gone (new `core/paths.py`).
- `protect` no longer offers to remove a working LaunchAgent that starts its
  program by name only (`python3`) or from a folder localclean can't read.
- Uninstall matches whole names only. "Arc" used to pick up "Archive Photos" and
  any agent whose text contained "search". It now goes by bundle ID, exact app
  name, or an agent that starts the app's own files, so it can find fewer
  leftovers than before. The preview lists every item, not just the first 20.
- Report file names no longer use an app's name unfiltered (it could contain `/`).

### Security
- Dashboard: a file or app name containing `"` could break out of a button's
  `onclick` attribute and run script with access to the dashboard's Python
  bridge. Values placed inside `onclick` are now JS- and HTML-escaped, and
  `esc()` also escapes `'`.
- Dashboard `execute()` only accepts the subcommands SmartScan and the
  dashboard's own buttons send (`clean`, `maintain`, `privacy`, …); anything
  else, such as `undo` or `uninstall`, is refused. `--force` is added only for
  subcommands that would otherwise prompt.
- Dashboard path checks (`trash_files`, `reveal`, `open_update_page`,
  `recheck_signature`, left-behind helpers) resolve `..` and symlinks and require
  the path to be strictly inside the allowed folder. Before, `trash_files` would
  accept `~/Documents` itself, and prefix matching let `~/DocumentsOld` or
  `/Applications/../etc` through.
- Maintenance commands run without a shell (`shlex.split`, no `shell=True`).
- Privacy dry-run `.command` file quotes the project path with `shlex.quote`.
- Dependabot now watches GitHub Actions and Python dependencies.
- `SECURITY.md`: how to report a security problem privately. The CI workflow's
  token is now read-only (`permissions: contents: read`).

### Added
- `localclean privacy --net` — read-only network watch. Three answers: new
  destinations since you last looked, the top 5 senders in the last 24 hours,
  and apps that sent over 1 MB while nobody was using the Mac. Destinations are
  reverse-DNS names grouped by domain (`1e100.net`, not a changing server name);
  the first day only learns what's normal. Also in the dashboard, at the top of
  the Privacy tab; opening it counts as having looked. The menu bar takes a
  sample every 15 minutes (`nettop`, `lsof`, `ioreg`); new destinations show as
  an amber item that opens the Privacy tab, until looked at. SmartScan shows the
  same as a P3 line. Stored in
  `~/localclean/reports/net-history.jsonl` and `net-seen.json`. Nothing is
  blocked and nothing is sent anywhere. Logic in `core/netwatch.py`, with tests.

### Changed
- The dashboard's data feed (`smartscan --json`) moved out of the CLI command into
  `smartscan.build_dashboard_payload()`, one small function per dashboard section.
  The JSON is unchanged; new tests cover its shape, a failing section staying
  empty, and nothing but JSON reaching stdout.
- Time Machine snapshots: the `snapshots` command, SmartScan and the `maintain`
  task each had their own copy of the `tmutil` code. They now share
  `maintenance/snapshots.py`, with tests.

- Retired the root `localclean.py` launcher. The `bin/localclean` wrapper, the
  dashboard, the menu bar and SmartScan's "execute P1" all start commands the
  same way now: `python -P -m localclean` (`localclean/launch.py`).

### Fixed
- `maintain --execute` for command tasks (DNS flush, Quick Look, fonts,
  Launch Services) never ran anything: a local `import subprocess` later in
  `run_task` shadowed the module, so every command failed with
  `UnboundLocalError`. Now runs, with a test.
- The `login_items` maintenance task crashed with `NameError`
  (`get_agents_summary` was never imported).
- Removing root-owned items with the admin password dialog mangled non-ASCII
  names (`Café` became `Caf\u00e9`), so `mv` got the wrong path. The
  AppleScript string is now escaped the AppleScript way.
- Privacy tab "Check in Terminal (dry run)": the Terminal window it opened had
  the dashboard's access, not Terminal's, so Recent Items still looked hidden.
  It now opens a small `.command` file (`~/localclean/privacy-dry-run.command`)
  the way Finder does.
- Privacy sweep: Saved Application State is now emptied instead of moved to
  the Trash (moving the folder itself removed it for good). Safari cookies are
  found in Safari's container (the old `~/Library/Cookies` path no longer
  exists, so Safari was never signed out); Chromium browsers check both cookie
  locations. An open browser is skipped with "close it first". A folder macOS
  won't let the dashboard read now says so instead of silently disappearing,
  and the Privacy tab has a "Check in Terminal (dry run)" button for it (no
  Full Disk Access needed; the button can only run `localclean privacy`).
  The Quick Look row is gone: macOS 27 has no thumbnail cache there.
- Network watch overstated traffic (Grammarly "sent 1.9 GB"). An app that
  `nettop` left out of one sample had its whole running total counted again
  when it came back, and traffic between apps on the same Mac (127.0.0.1)
  counted as internet traffic. Last totals are now kept for every process,
  a process is only counted from zero if `ps` shows it started since the
  previous sample, and `nettop -t external` skips the loopback interface.
  History recorded before the fix is discarded once; seen destinations are kept.
- Starting localclean from your home folder could pick up `~/localclean` (the
  reports folder) instead of the real package; `-P` stops Python looking in the
  current folder first. A test reproduces this.
- `snapshots` said "No local Time Machine snapshots found" when `tmutil` itself
  failed (e.g. no Full Disk Access). It now says it couldn't list them.

## [0.3.0] - 2026-12-10

First public release: packaging (`pyproject.toml`, `pipx install`), MIT licence,
GitHub Actions running the tests on macOS, and a safer `undo`.

### Added
- Sleep: things you keep awake on purpose can be listed in `config.toml` under
  `[sleep] expected` (default: Live Captions; e.g. add "External drive"). They show
  as a note in `check` and the menu bar instead of counting as a sleep problem.
- Dashboard: **Updates** tab — plain-language macOS/firmware status, what needs
  attention with a button for each (Open Software Update, Update via Homebrew,
  Open App Store, Open Login Items, Show in Finder), the automatic-update
  switches, older apps, and an app signature check. "Check now" runs the check
  from the window. A Security badge sits beside Health in the header and on the
  Overview.
- Dashboard: **Login items** tab (was Agents) adds "Background items from all
  apps", grouped by app with running / switched-off / updater-off / leftover
  labels and an Open Login Items settings button.
- Uninstall (dashboard and CLI) also finds the app's system LaunchDaemons and the
  helper tools they run, separates items that need the admin password, offers
  the app's own uninstaller when it ships one (Citrix, Adobe, Maxon, …), and
  reports exactly what moved and what is still there.
- `python -m localclean <command>` works (added `localclean/__main__.py`).
- `localclean updates`: read-only security update status. Pending macOS/Apple
  updates via `softwareupdate --list` (on Apple silicon this covers firmware),
  the automatic-update switches (Security Responses and XProtect data switched
  off are flagged as urgent), when XProtect last changed, outdated Homebrew
  casks/formulae and App Store apps (when `brew` / `mas` are installed), app
  updaters switched off in Login Items, and third-party apps unchanged for over
  a year. `--verify-signatures` adds `codesign --verify --deep --strict` per app
  (catches bundles broken by tampering, or by `ubinary`/`languages`).
  `--offline` skips Apple/App Store; `--json` for the dashboard.
- Health checklist: "Security updates" row, from the last `updates` result plus
  a live read of the auto-update switches (no network, so the 60s menu bar poll
  stays cheap).
- Hardware profile reads the system firmware version.
- `agents --btm` groups helpers by app (several helpers share one name in System
  Settings, which looks like duplicates), explains that switching an item off
  doesn't remove it, warns when an app's updater is switched off, and lists
  items whose plist or app no longer exists.

### Changed
- Health commands: five names for three jobs are now three commands —
  `status` (quick look), `check` (full diagnostics) and `doctor` (setup).
  `health` and `diagnostics` still work but are hidden from `--help`.
  The menu bar's Full Diagnostics now opens `localclean check`.
- The 2,200-line `cli.py` is now a `localclean/cli/` package grouped by job
  (`overview`, `cleanup`, `system`, `security`), with `cli/__init__.py` as a
  one-line-per-command table of contents. No behaviour change.
- `undo` logic moved to `localclean/core/restore.py` so its safety rules can be
  tested directly. `undo --list` now numbers reports 1, 2, 3…

### Fixed
- `undo` could overwrite your work: "never overwrites existing files" was only
  checked when the plan was shown. A file saved at that spot while you read the
  plan was replaced with the old copy (a folder was moved *inside* the new one).
  It is now checked again just before each move.
- `undo` matched Trash items by name only, so two different folders with the
  same name (e.g. `Application Support/LM Studio` and `Logs/LM Studio`) both
  pointed at one Trash item and one could be restored to the wrong place.
  Cleanups now record where each item landed in the Trash (`trash_path` in the
  report). Older reports restore an item only when exactly one Trash item can be
  it; otherwise it is shown as "? Ambiguous" and skipped, never guessed.
- `ubinary` refuses to run on Intel Macs. It removes Intel code from apps,
  which on an Intel Mac is the only code the Mac can run. Checked in the
  command and again where apps are modified.
- Background Items: dumpbtm writes home folders as `/Users/<uid>/…`, so helpers
  in your own Library (Grammarly, Figma, Zoom, localclean's menu bar) were
  wrongly shown as "file no longer exists". Paths are now mapped to the real
  home folder. Truly missing files are labelled "stale" (harmless).
- New "left behind" state: a helper whose plist is still installed but whose
  program is gone (e.g. Citrix Plugin Broker after Citrix Workspace was
  removed). The Login items tab offers "Remove left-behind" for these
  (stops user agents, moves plists to Trash; /Library ones via the macOS
  password dialog).
- An unsigned uninstaller inside a vendor's folder (e.g. Maxon's
  `uninstall.app`) is a note, not a warning. Saved results are re-graded under
  the current rules when loaded.
- Signature check marked every `codesign --strict` failure as "damaged". Failures
  are now graded: changed after signing (red — e.g. files removed by
  `languages`/`ubinary`), not signed at all (amber, with its path), and
  strict-format-only such as Finder metadata, an obsolete resource envelope or
  Chromium's app_mode_loader (folded "Signature notes", not a problem). Each app
  has a Recheck button, so a reinstall can be confirmed without a full re-scan.
- Dashboard "Uninstall leftovers" always reported success: system-owned files
  (e.g. Citrix's helpers in /Library) silently failed to move, and the result
  ignored the error list.
- `agents` no longer pre-selects auto-updaters (Sparkle, `*updater*`) for removal;
  updaters keep apps patched and are now marked "keep for security". A leftover
  app's updater (e.g. CleanMyMac) is still flagged.
- The agent remove/keep rules existed twice (CLI and dashboard) and could drift;
  `maintenance/agents.recommend_agent` is now the only copy.
- `agents --execute` stops each trashed agent with `launchctl bootout` instead of
  leaving it running until logout, and no longer says "Removed" after you cancel
  at the second confirmation.
- Background Items parsing (checked against a real macOS 27 `sfltool dumpbtm`):
  records are read per UID, other users' records are dropped and an app listed
  under several UIDs is counted once. `[enabled, disallowed]` items were counted
  as enabled; they are switched off in System Settings and now count as
  "switched off but still installed".
- Acrobat's update service (ARMDC) is no longer listed as a leftover to review.

### Tests
- `tests/test_dashboard_api.py`: uninstall result honesty, admin split, vendor
  uninstaller search, Background Items grouping, input checks on the new buttons.
- `tests/test_updates.py`: softwareupdate / mas / brew parsers, auto-update
  settings, install history, findings and the health row.
- `tests/test_agents_btm.py`: multi-UID parsing, disallowed handling, grouping,
  orphan detection, updater recommendations and `launchctl bootout` target.
- `tests/test_restore.py`, `tests/test_executor_trash.py`: undo's safety rules
  (never overwrite, never guess between same-named Trash items, recorded Trash
  locations, reports never modified) against a temporary fake Trash.
- `tests/test_sleep_assertions.py`: `[sleep] expected`, including a blank name
  not hiding every sleep problem.

## [0.2.2] - 2026-10-22

### Fixed
- macOS 27 support (reviewed on 27.0.1, build 26A434). The Background Items
  hint in `doctor` was gated on `macos_name == "Tahoe"`, which is blank on 27, so
  it silently disappeared. Checks are now numeric (`macos_major() >= 26`).
  The macOS 27 marketing name is deliberately left blank until confirmed.
  "Tahoe" wording in user-facing text is now version-neutral, and stale claims
  that `sfltool dumpbtm` asks for a password were removed (it runs unprivileged).
- Dashboard header and launch log were hard-coded to "v2.4"; they now show
  `localclean.__version__`.

### Changed
- `ubinary` is opt-in: `--execute` alone stays report-only and modifying apps
  needs `--modify-apps`. Thinning replaces each app's code signature with an
  ad-hoc one, which can break hardened-runtime apps, keychain/iCloud
  entitlements and in-app updaters; the help and confirmation text now say so.
- `ubinary` checks the `codesign` result. It keeps a copy of the original
  binary and restores it if the re-sign fails or times out (previously the
  return code was ignored and the app was left thinned and unsigned).
- `read_btm` returns an error when `sfltool dumpbtm` prints output that parses
  to zero items, instead of reporting "0 enabled / 0 total".

### Tests
- Added `tests/test_ubinary.py` (codesign failure restores the original,
  success keeps the thinned binary, dumpbtm zero-items guard) and macOS 27 /
  `macos_major` cases in `tests/test_machine.py`.

## [0.2.1] - 2026-09-04

### Fixed
- Menu bar "Safari / Chrome / Browser caches" ran `localclean memory --relieve`
  (a general RAM-pressure purge) with the real command left as a trailing
  `#` comment that never executed. It now runs
  `localclean clean --category browser_caches --execute`. One-click
  `--execute` matches the Adobe item on the same menu (`maintain --tasks
  adobe --execute`): both are low-risk, send2trash, no separate dry-run
  from this path. `run_full_check` (`localclean check`) was removed — `check`
  is an alias of `diagnostics`, already wired as "Full Diagnostics".
  `run_memory_relief` is now a real "Relieve memory pressure" item
  (`memory --relieve --execute`): distinct from the browser/Adobe tiles
  and from Smooth (fonts + Launch Services + relief + agent review).
  Command strings live in `localclean/menubar_actions.py` so tests do not
  need rumps. Regression: `tests/test_menubar_actions.py`.

## [0.2.0] - 2026-09-04

### Investigated
- Adobe Caches tile at 507.6 MB: measured live on 2026-09-04. `build_adobe_trash_plan()` total is 507.6 MB of which **507.5 MB is `~/Library/Caches/Adobe`**, specifically `Adobe/CCX Welcome` (learn 230M, stock 128M, discover_panel 128M — Photoshop `.psdt` / `.mp4` welcome assets). Extra SAFE_ADOBE_PATTERNS beyond the old two-folder check add **0.1 MB** (`com.adobe.ARMDCHelper`). The old dashboard's two folders would also total 507.5 MB *today*. The tile was empty earlier because User Application Caches cleanup had trashed `Library/Caches/Adobe*`; Creative Cloud daemons still running without Photoshop (`CCXProcess`, `Adobe Desktop Service`, `Creative Cloud Helper`, Core Sync) re-downloaded CCX Welcome (folder mtime 17:16, `settings.json` 17:33). Not silent growth from the alignment fix; the extra globs are not the 507 MB.
- User Application Caches moving 927.6 MB → 621.5 MB (and 1.4 GB when re-measured): dashboard SmartScan is **event-driven** (button, post-Run refresh, boot). No recurring dashboard timer. `health-history.jsonl` is written every ~60s by the **menu bar** `localclean health` poll to `~/localclean/reports/` (18 KB), **not** `~/Library/Caches`. No localclean/grok/t3/pywebview cache dir under Caches. Live `du`: Caches **1.4 GB** = Claude `com.anthropic.claudefordesktop.ShipIt` **833 MB** (written seconds ago) + Adobe **508 MB** + GeoServices **75 MB**. Hundreds of MB between checks is consistent with those two background downloaders, not with this app inflating its own tile. Confirm next time with: `du -sh ~/Library/Caches ~/Library/Caches/Adobe ~/Library/Caches/com.anthropic.claudefordesktop.ShipIt`. Note: the caches tile includes Adobe, so Adobe and User Caches overlap.

### Fixed
- SmartScan loaded CLI scanners without `[global_excludes]`. It now calls
  `resolve_config(None)` (same as the CLI with no `--config`) and passes
  `global_excludes` into `_scan_cli_category`, Adobe plans, languages,
  dev tools, large files, and privacy size totals. Proved with a temp
  `config.toml` in `tests/test_smartscan_align.py`
  (`SmartscanHonorsConfigExcludesTests`).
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

# CLAUDE.md — working on localclean

Instructions for AI coding assistants (and a checklist for me). Read this before changing anything.

## What this is

A privacy-first macOS maintenance tool in Python: a CLI (Typer + Rich), a dashboard window
(PyWebView, `bin/localclean-dashboard.py` + `bin/dashboard.html`) and a menu bar app (rumps).
Nothing leaves the machine. macOS only; Python 3.11+.

## How we work

- **Discuss before code.** Explain the plan, the options and the risks, and wait for a yes before
  writing or changing code.
- **Plain words.** Short sentences, no jargon without a one-line explanation. Show results, not effort.
- **I commit and push myself**, from Terminal on the Mac. Give me the exact commands. Commits use my
  GitHub noreply address, never a personal email.
- Update `CHANGELOG.md` (under "Unreleased") with every change: what changed and *why*.

## Safety rules for the product (never break these)

- Dry run by default. Nothing changes without `--execute`.
- Everything goes to the Trash (`send2trash` via `core/executor.execute_trash_plan`), never `rm`.
  Every cleanup writes a report so `undo` can put things back.
- Protected folders (`~/Library/Caches`, `~/Library/Logs`, `Saved Application State`) are emptied,
  never moved themselves.
- LM Studio models and other user data are info-only, never auto-deleted.

## Security rules for the code

- **Anything from outside is untrusted:** file and app names, network data, plists, settings files.
- **Commands:** pass arguments as a list. Never `shell=True`, never build a shell string from data.
- **Paths:** resolve them, then check they are strictly inside the allowed folder
  (`_inside()` in the dashboard). Never use a plain `startswith()` check.
- **Dashboard HTML:** every value goes through `esc()`; values inside `onclick="…"` go through
  `escJs()`. No exceptions.
- **Dashboard bridge:** `execute()` only runs subcommands in `ALLOWED_SUBCOMMANDS`. A new risky
  action gets its own checked method, not a wider allowlist.
- **Admin actions** (`protect._admin_trash`) quote every path; keep the AppleScript escaping as is.
- No secrets, personal data or diagnostic dumps in git (see `.gitignore`).

## Checks before saying "done"

1. Run the tests: `python -m unittest discover tests`
2. Run the linter: `ruff check localclean bin tests` (rules in `pyproject.toml`)
3. Add a test that actually runs the new code, not just imports it.
4. List anything new that takes outside input, and how it is escaped or checked.
5. **Say what you could not verify.** For example, the Linux shell can't run macOS tools or the
   dashboard, so those need a check on the Mac.

CI runs lint and the tests on every push (`.github/workflows/tests.yml`). Dependabot checks
dependencies weekly. Before each release, do a security review: what comes from outside, where does
it end up, how much can each button do, what happens on failure, what is in git history.

## Running it on the Mac

```bash
cd ~/Projects/localclean && source .venv/bin/activate
find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null   # after moving modules
python -m unittest discover tests
launchctl kickstart -k gui/$(id -u)/com.localclean.menubar        # restart the menu bar
```

## Conventions

- `--json` commands send Rich output to stderr and print clean JSON to stdout at the end; the
  dashboard depends on this.
- Command logic lives in tested modules (`core/`, `maintenance/`, `categories/`); `cli/` stays thin.
- Less is more: don't add features most people won't use.

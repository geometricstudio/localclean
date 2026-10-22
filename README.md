# localclean — Privacy-First, Fully Local macOS Maintenance

**A trustworthy, open, local-only alternative to CleanMyMac-style tools.**

Everything runs on your Mac. No cloud, no telemetry, no accounts, no "phone home". You control every byte.

## Philosophy & Safety First

Cleaning tools are dangerous when done wrong. This project follows strict principles:

1. **Dry-run by default** — `localclean scan` never deletes anything. You must explicitly `--execute`.
2. **Trash, don't unlink** — Files are moved to your Trash using `send2trash` (recoverable).
3. **Full audit trail** — Every action produces a timestamped JSON + Markdown report in `~/localclean/reports/`.
4. **Risk tiers** — Categories are clearly labeled (Low / Medium / Review / Developer).
5. **User in control** — Powerful excludes, per-category selection, config file.
6. **No magic** — Transparent Python code you can read and modify.
7. **Respect macOS protections** — We never touch SIP-protected areas without explicit advanced flags.

## What It Can Do (Current Capabilities)

### Safe Cleanup Categories
- User caches, logs, browser caches
- Old/large files in Downloads
- .DS_Store files
- Adobe Creative Cloud caches (very high value on creative machines)
- Time Machine local snapshots
- Full app leftover removal (Application Support, Caches, Containers, Preferences, Launch Agents, etc.)

### Mac Mini Focused Diagnostics & Health
- `localclean health` / `check` / `diagnostics` — Full system diagnostics with a Mac Mini Health Score (0-100) + actionable checklist
- Memory scored from **swap + compressor** (not Apple's "free %" which looks fine while a 16 GB Mini is already swapping)
- Load compared to core count (M2 Pro = 10 cores; a load of 2.5 is not a warning)
- RAM advisor: Chrome / Adobe / Figma / LM Studio / Citrix grouped by cost
- Background Items (macOS 26+) via `sfltool dumpbtm` (the old login-items API is gone)
- Power & sleep behavior (external drives like BookStudio)
- `localclean large` — large & old files in home folders; USB volumes are opt-in

### Performance & Smoothness (Explicit & Safe)
- `localclean smooth` — Curated safe actions for perceived responsiveness (font caches, Launch Services, safe cache relief, Launch Agents review)
- `memory_relief` — Safe cache purging when memory pressure is high
- Launch Agents / Login Items inspector + safe disabling (`agents`)
- Font cache refresh, Launch Services rebuild, Quick Look reset, DNS flush

### Other High-Value Tools
- Powerful interactive App Uninstaller
- Full execution engine with detailed JSON + Markdown reports in `~/localclean/reports/`
- Everything stays explicit and user-initiated (no aggressive background automation)

## Quick Start

```bash
cd Projects/localclean
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# See what could be cleaned (completely safe)
localclean scan

# Or with more detail
localclean scan --detailed --category user_caches

# When you're ready (still moves to Trash, not permanent delete)
localclean clean --category user_caches --execute
```

## Full Disk Access (Important)

For best results (especially system-wide and `/Library/Caches`), grant **Full Disk Access**:

1. System Settings → Privacy & Security → Full Disk Access
2. Click the `+` and add the Python interpreter from your venv, or create a small launcher script.

Without it, some folders will show "Permission denied" (we handle this gracefully).

## Configuration

Copy `config.example.toml` to `~/.config/localclean/config.toml` (or use `--config`).

You can set:
- Minimum file age / size per category
- Global and per-category exclude globs
- Default behavior for developer folders
- Report retention

## Why Build Another One?

Excellent local tools already exist (sweeprs [Rust TUI], Mole [Go], mac-cleanup scripts, etc.). Building our own gives:

- 100% code you control and can audit line-by-line
- Extreme safety defaults tailored to how *you* use the machine (heavy photo libraries, Adobe Creative Cloud, many side projects)
- Beautiful local-first reporting and future integration with your other privacy / redaction / geometric tools
- A platform you can extend without worrying about telemetry or subscription pressure

## Current Status

The tool is in a solid, usable state focused on **safe, explicit, Mac-mini-friendly** maintenance and diagnostics.

**Key working features:**
- Comprehensive scanning and safe cleanup (caches, logs, browser data, Adobe, downloads, .DS_Store, app leftovers, etc.)
- Full execution engine using `send2trash` + detailed timestamped reports
- `localclean health` / `check` / `diagnostics` — Mac Mini Health Score + detailed safe system diagnostics with clear recommendations
- `localclean smooth` and `memory_relief` — explicit tools for perceived smoothness and low-RAM relief on 16GB M-series machines
- Strong support for background process management (`agents`, launch_agents, login_items)
- Interactive high-value App Uninstaller
- Maintain tasks for DNS flush, font caches, Launch Services, Quick Look, Time Machine snapshots, etc.

Everything is designed to be:
- Dry-run by default
- Transparent and auditable
- Conservative (we respect that modern macOS is already quite good at many things)
- Particularly useful for Mac minis (especially 16GB models)

See the Quick Demo section below for the most useful commands.

## Philosophy on "Making macOS Faster"

We are deliberately conservative here.

macOS (especially on Apple Silicon) is already very good at performance and memory management. Most "optimizer" tools sell the illusion of big gains while doing very little (or risky things).

What actually moves the needle on a Mac mini (particularly 16GB models):

- Reducing unnecessary background processes and wake-ups (`agents`, `launch_agents`, `smooth`)
- Keeping storage reasonably free
- Occasional safe cache relief when things feel laggy (`memory_relief`, `smooth`)
- Not letting the system run for months without a restart

`localclean smooth` exists as an explicit, transparent way to hit the highest-signal safe actions. It will never promise magic speedups.

The tool is already very useful in its current state for both junk removal and performance tuning.

## Quick Demo (Most Useful Commands)

```bash
# After running ./bin/install-localclean.sh + source ~/.zshrc

localclean check                  # Full safe diagnostics + Health Score + Recommendations
localclean health                 # Same thing (shorter name)
localclean doctor                 # This Mac (chip, RAM, macOS version) + Full Disk Access
localclean memory                 # Swap/compressor + per-app RAM advisor (16 GB)
localclean large                  # Large & old files (home folders; --volumes for USB)
localclean smooth                 # Safe, explicit actions for perceived smoothness
localclean agents                 # Launch Agents + Background Items
localclean privacy                # Recents, saved windows, Quick Look, clipboard
localclean privacy --browsers     # Also cookies/history (signs you out)
localclean protect                # Local PUA leftovers + XProtect status (not cloud AV)
localclean space                  # Folder map + Mail downloads + iOS backups
localclean history                # Health score over time
localclean maintain --list        # See everything available
```

When ready to act (always review first):

```bash
localclean smooth --execute
localclean memory --relieve
localclean maintain --tasks memory_relief,launch_agents --execute
localclean uninstall "AppName" --execute
```

## Easy Running (Recommended)

After `./setup.sh`, make `localclean` available from anywhere:

```bash
cd ~/Projects/localclean
./bin/install-localclean.sh
source ~/.zshrc
```

Then just type `localclean` from any directory.

**Manual options** (add to your `~/.zshrc`):

```zsh
# Easiest: Alias
alias localclean='~/Projects/localclean/bin/localclean'

# Or add to PATH
export PATH="$HOME/Projects/localclean/bin:$PATH"
```

### Manual options

**Option 1 – Alias (easiest)**
Add this to your `~/.zshrc`:

```zsh
alias localclean='~/Projects/localclean/bin/localclean'
```

**Option 2 – Add to PATH**
```zsh
export PATH="$HOME/Projects/localclean/bin:$PATH"
```

Then reload with `source ~/.zshrc`.

The wrapper script (`bin/localclean`) automatically activates the correct virtual environment.

## Contributing / Using

This is your personal tool. Fork it in your Projects folder, modify freely, and keep the safety model strict.

---

Built locally. Runs locally. Stays local.

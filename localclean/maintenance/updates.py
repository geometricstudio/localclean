"""
Security update status: macOS + firmware, Apple's background security data,
and third-party apps.

Read-only. Nothing here installs, downloads or changes a setting.

Sources (all local or Apple/Homebrew/App Store only):
  - softwareupdate --list           pending macOS updates (contacts Apple; slow)
  - com.apple.SoftwareUpdate prefs  automatic update switches
  - /Library/Receipts/InstallHistory.plist + XProtect file dates
  - brew outdated / mas outdated    when those tools are installed
  - sfltool dumpbtm                 updaters the user switched off
  - codesign --verify (opt-in)      damaged or modified app bundles

On Apple silicon, firmware updates ship inside macOS updates, so the macOS
check covers firmware too.

The last full result is cached so `health` (polled by the menu bar every
60s) can report it without touching the network.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SU_PREFS = Path("/Library/Preferences/com.apple.SoftwareUpdate.plist")
INSTALL_HISTORY = Path("/Library/Receipts/InstallHistory.plist")
XPROTECT_FILES = (
    Path("/Library/Apple/System/Library/CoreServices/XProtect.bundle/Contents/Info.plist"),
    Path("/Library/Apple/System/Library/CoreServices/XProtect.app/Contents/Info.plist"),
    Path("/var/protected/trustd/private/XProtect.bundle/Contents/Info.plist"),
)

# (preference key, what it controls, severity if switched off)
AUTO_SETTINGS: Tuple[Tuple[str, str, str], ...] = (
    ("AutomaticCheckEnabled", "Check for updates automatically", "warn"),
    ("AutomaticDownload", "Download new updates when available", "info"),
    ("AutomaticallyInstallMacOSUpdates", "Install macOS updates automatically", "info"),
    ("CriticalUpdateInstall", "Install Security Responses and system files", "bad"),
    ("ConfigDataInstall", "Install XProtect / malware definition updates", "bad"),
)

XPROTECT_STALE_DAYS = 60
APP_STALE_DAYS = 365
CACHE_STALE_DAYS = 7


@dataclass
class PendingUpdate:
    label: str
    title: str = ""
    version: str = ""
    recommended: bool = False
    restart: bool = False

    @property
    def is_macos(self) -> bool:
        return bool(re.search(r"macos|security", f"{self.label} {self.title}", re.I))


@dataclass
class OutdatedApp:
    name: str
    installed: str = ""
    latest: str = ""
    source: str = ""  # brew-cask | brew-formula | app-store


@dataclass
class Finding:
    severity: str  # bad | warn | info
    area: str
    text: str
    action: str = ""


@dataclass
class UpdatesReport:
    checked_at: str = ""
    macos_version: str = ""
    build: str = ""
    firmware: str = ""
    apple_silicon: bool = False
    online_checked: bool = False
    online_error: str = ""
    pending: List[PendingUpdate] = field(default_factory=list)
    auto_settings: Dict[str, Optional[bool]] = field(default_factory=dict)
    xprotect_version: str = ""
    xprotect_last_change: str = ""  # ISO date
    last_macos_install: str = ""
    outdated: List[OutdatedApp] = field(default_factory=list)
    brew_note: str = ""
    mas_note: str = ""
    blocked_updaters: List[str] = field(default_factory=list)
    stale_apps: List[Dict[str, object]] = field(default_factory=list)
    signatures_checked: bool = False
    bad_signatures: List[Dict[str, str]] = field(default_factory=list)

    def findings(self, now: Optional[datetime] = None) -> List[Finding]:
        return build_findings(self, now=now)

    def to_json(self) -> dict:
        d = asdict(self)
        d["findings"] = [asdict(f) for f in self.findings()]
        return d


# ── Parsers (pure, unit-tested) ───────────────────────────────────────────

def parse_softwareupdate_list(text: str) -> List[PendingUpdate]:
    """Parse `softwareupdate --list` output.

    * Label: macOS Golden Gate 27.1-26B50
        Title: macOS 27.1, Version: 27.1, Size: 1234KiB, Recommended: YES, Action: restart,
    """
    out: List[PendingUpdate] = []
    current: Optional[PendingUpdate] = None
    for line in text.splitlines():
        m = re.match(r"^\s*\*\s*Label:\s*(.+?)\s*$", line)
        if m:
            current = PendingUpdate(label=m.group(1))
            out.append(current)
            continue
        if current and "Title:" in line:
            fields = dict(
                (k.strip().lower(), v.strip())
                for k, v in re.findall(r"(\w[\w ]*?):\s*([^,]*)", line)
            )
            current.title = fields.get("title", "")
            current.version = fields.get("version", "")
            current.recommended = fields.get("recommended", "").upper() == "YES"
            current.restart = "restart" in fields.get("action", "").lower()
    return out


def parse_mas_outdated(text: str) -> List[OutdatedApp]:
    """`mas outdated` lines: `497799835 Xcode (15.0 -> 15.1)`."""
    out = []
    for line in text.splitlines():
        m = re.match(r"^\s*\d+\s+(.+?)\s+\((.+?)\s*->\s*(.+?)\)\s*$", line)
        if m:
            out.append(OutdatedApp(m.group(1), m.group(2), m.group(3), "app-store"))
    return out


def parse_brew_outdated(blob: str) -> List[OutdatedApp]:
    """`brew outdated --greedy --json=v2`."""
    try:
        data = json.loads(blob or "{}")
    except json.JSONDecodeError:
        return []
    out = []
    for kind, source in (("casks", "brew-cask"), ("formulae", "brew-formula")):
        for e in data.get(kind, []) or []:
            inst = e.get("installed_versions") or ""
            if isinstance(inst, list):
                inst = ", ".join(str(v) for v in inst)
            out.append(OutdatedApp(
                name=str(e.get("name", "?")),
                installed=str(inst),
                latest=str(e.get("current_version", "")),
                source=source,
            ))
    return out


def auto_settings_from_prefs(prefs: dict) -> Dict[str, Optional[bool]]:
    """True/False when set; None when the key is absent (macOS default)."""
    out: Dict[str, Optional[bool]] = {}
    for key, _, _ in AUTO_SETTINGS:
        v = prefs.get(key)
        if isinstance(v, bool):
            out[key] = v
        elif isinstance(v, (int, str)) and str(v).strip().lstrip("-").isdigit():
            out[key] = int(v) != 0
        else:
            out[key] = None
    return out


def _parse_defaults_output(text: str) -> dict:
    """`defaults read <domain>` → {key: value} for simple `Key = 1;` lines."""
    out = {}
    for m in re.finditer(r"^\s*\"?(\w+)\"?\s*=\s*\"?([^;\"]*)\"?;", text, re.M):
        out[m.group(1)] = m.group(2).strip()
    return out


def install_history_dates(entries: Iterable[dict]) -> Tuple[Optional[datetime], Optional[datetime]]:
    """(last XProtect-related install, last macOS install) from InstallHistory."""
    xp: Optional[datetime] = None
    mac: Optional[datetime] = None
    for e in entries:
        name = str(e.get("displayName", ""))
        pkgs = " ".join(str(p) for p in e.get("packageIdentifiers", []) or [])
        d = e.get("date")
        if not isinstance(d, datetime):
            continue
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        if re.search(r"xprotect", f"{name} {pkgs}", re.I):
            xp = d if xp is None or d > xp else xp
        elif re.match(r"macOS\b", name) and e.get("processName") == "softwareupdated":
            mac = d if mac is None or d > mac else mac
    return xp, mac


def _days_since(iso: str, now: datetime) -> Optional[int]:
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return max(0, (now - d).days)


def build_findings(r: UpdatesReport, now: Optional[datetime] = None) -> List[Finding]:
    now = now or datetime.now(timezone.utc)
    f: List[Finding] = []

    if r.online_checked:
        mac = [p for p in r.pending if p.is_macos]
        other = [p for p in r.pending if not p.is_macos]
        for p in mac:
            fw = " (includes firmware)" if r.apple_silicon else ""
            f.append(Finding(
                "bad" if p.recommended else "warn", "macOS",
                f"Update available: {p.title or p.label}{fw}",
                "System Settings → General → Software Update",
            ))
        for p in other:
            f.append(Finding("warn", "Apple software", f"Update available: {p.title or p.label}",
                             "softwareupdate --install --all  (or System Settings)"))
    elif r.online_error:
        f.append(Finding("info", "macOS", f"Could not check for macOS updates: {r.online_error}"))

    for key, label, sev in AUTO_SETTINGS:
        if r.auto_settings.get(key) is False:
            f.append(Finding(sev, "Auto-update", f"Switched off: {label}",
                             "System Settings → General → Software Update → Automatic Updates (ⓘ)"))

    age = _days_since(r.xprotect_last_change, now)
    if age is not None and age > XPROTECT_STALE_DAYS:
        f.append(Finding("warn", "XProtect",
                         f"Malware definitions last changed {age} days ago",
                         "Check Automatic Updates; Apple normally updates XProtect every few weeks"))

    for o in r.outdated:
        where = {"brew-cask": "brew upgrade --cask", "brew-formula": "brew upgrade",
                 "app-store": "App Store → Updates"}.get(o.source, "")
        cmd = f"{where} {o.name}" if o.source.startswith("brew") else where
        f.append(Finding("warn", "Apps", f"{o.name}: {o.installed} → {o.latest}", cmd))

    for name in r.blocked_updaters:
        f.append(Finding("warn", "Apps",
                         f"{name}: its updater is switched off, so it won't patch itself",
                         "Turn it back on in Login Items & Extensions, or update by hand"))

    for b in r.bad_signatures:
        kind = signature_kind(b)
        if kind == "modified":
            f.append(Finding("bad", "Signatures",
                             f"{b['name']}: changed after the developer signed it ({b['error']})",
                             "Reinstall the app from its developer"))
        elif kind == "unsigned":
            f.append(Finding("warn", "Signatures",
                             f"{b['name']}: not signed by any developer ({b['path']})",
                             "Keep only if you know where it came from"))
        elif kind == "vendor_uninstaller":
            f.append(Finding("info", "Signatures",
                             f"{b['name']}: the vendor's own uninstaller isn't signed ({b['path']})",
                             "Common for uninstallers; it only runs when you remove the app"))
        else:
            f.append(Finding("info", "Signatures",
                             f"{b['name']}: fails only the strictest signature rules ({b['error']})",
                             "Not a sign of tampering; nothing to do"))

    for a in r.stale_apps:
        ver = f" {a['version']}" if a.get("version") else ""
        if a.get("superseded_by"):
            f.append(Finding("warn", "Apps",
                             f"{a['name']}{ver}: older copy kept beside {a['superseded_by']}; it won't get updates",
                             "Uninstall it if you no longer need it"))
        else:
            f.append(Finding("info", "Apps", f"{a['name']}{ver}: unchanged for {a['age_days']} days",
                             "Check the developer's site for a newer version"))
    return f


# ── Collectors (touch the system) ─────────────────────────────────────────

def _run(cmd: List[str], timeout: int, env: Optional[dict] = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **(env or {})})


def check_softwareupdate(timeout: int = 180) -> Tuple[List[PendingUpdate], str]:
    try:
        r = _run(["softwareupdate", "--list"], timeout=timeout)
    except FileNotFoundError:
        return [], "softwareupdate not found"
    except subprocess.TimeoutExpired:
        return [], f"timed out after {timeout}s"
    text = f"{r.stdout}\n{r.stderr}"
    pending = parse_softwareupdate_list(text)
    if not pending and "No new software available" not in text and r.returncode != 0:
        lines = (r.stderr or r.stdout).strip().splitlines()
        return [], lines[-1] if lines else f"exit {r.returncode}"
    return pending, ""


def read_auto_settings() -> Dict[str, Optional[bool]]:
    prefs: dict = {}
    try:
        prefs = plistlib.loads(SU_PREFS.read_bytes())
    except Exception:
        try:
            r = _run(["defaults", "read", str(SU_PREFS.with_suffix(""))], timeout=5)
            prefs = _parse_defaults_output(r.stdout)
        except Exception:
            prefs = {}
    return auto_settings_from_prefs(prefs)


def read_xprotect_and_install_dates() -> Tuple[str, str]:
    xp: Optional[datetime] = None
    mac: Optional[datetime] = None
    try:
        entries = plistlib.loads(INSTALL_HISTORY.read_bytes())
        xp, mac = install_history_dates(entries)
    except Exception:
        pass
    # macOS 15+ updates XProtect outside InstallHistory; use file dates too.
    for p in XPROTECT_FILES:
        try:
            d = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
            xp = d if xp is None or d > xp else xp
        except OSError:
            continue
    iso = lambda d: d.isoformat(timespec="seconds") if d else ""
    return iso(xp), iso(mac)


def _find_tool(name: str) -> Optional[str]:
    for c in (shutil.which(name), f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
        if c and Path(c).exists():
            return c
    return None


def check_brew(timeout: int = 90) -> Tuple[List[OutdatedApp], str]:
    brew = _find_tool("brew")
    if not brew:
        return [], "Homebrew not installed"
    try:
        # No auto-update: stays fast and offline; reflects brew's last `brew update`.
        r = _run([brew, "outdated", "--greedy", "--json=v2"], timeout=timeout,
                 env={"HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ENV_HINTS": "1"})
    except subprocess.TimeoutExpired:
        return [], "brew outdated timed out"
    except Exception as e:
        return [], str(e)
    return parse_brew_outdated(r.stdout), "as of Homebrew's last `brew update`"


def check_mas(timeout: int = 90) -> Tuple[List[OutdatedApp], str]:
    mas = _find_tool("mas")
    if not mas:
        return [], "mas not installed (brew install mas) — App Store apps not checked"
    try:
        r = _run([mas, "outdated"], timeout=timeout)
    except subprocess.TimeoutExpired:
        return [], "mas outdated timed out"
    except Exception as e:
        return [], str(e)
    return parse_mas_outdated(r.stdout), ""


def list_app_bundles() -> List[Path]:
    """Apps in /Applications and one folder deep (e.g. 'Adobe Acrobat DC/')."""
    apps: List[Path] = []
    root = Path("/Applications")
    try:
        for p in sorted(root.iterdir()):
            if p.suffix == ".app":
                apps.append(p)
            elif p.is_dir() and not p.name.startswith("."):
                apps.extend(sorted(q for q in p.glob("*.app")))
    except OSError:
        pass
    return apps


def _info(app: Path) -> dict:
    try:
        return plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    except Exception:
        return {}


def _product_name(name: str) -> str:
    """'Maxon Cinema 4D 2025' and 'Maxon Cinema 4D 2024' → 'maxon cinema 4d'."""
    n = re.sub(r"\b(19|20)\d{2}\b", "", name)          # years
    n = re.sub(r"\b\d+(\.\d+)+\b", "", n)              # dotted versions
    return re.sub(r"\s+", " ", n).strip().lower()


# Download pages for products that don't update themselves. Matched against
# _product_name(); anything else falls back to a web search for the name.
_UPDATE_PAGES = [
    (re.compile(r"^python\b"), "https://www.python.org/downloads/macos/"),
    (re.compile(r"\bcinema 4d\b"), "https://www.maxon.net/en/downloads"),
]


def update_page_url(name: str) -> str:
    """Where to get a newer version of a product (https only).

    Known products get their developer's download page; others get a web
    search for '<name> mac download'. Only the product name is sent.
    """
    from urllib.parse import quote_plus
    product = _product_name(str(name))
    for pattern, url in _UPDATE_PAGES:
        if pattern.search(product):
            return url
    return "https://duckduckgo.com/?q=" + quote_plus(f"{product or name} mac download")


def stale_apps(apps: Iterable[Path], now: Optional[datetime] = None,
               days: int = APP_STALE_DAYS,
               root: Path = Path("/Applications")) -> List[Dict[str, object]]:
    """Third-party products not changed in `days` (offline hint).

    Apps inside a folder in /Applications (e.g. 'Maxon Cinema 4D 2024/'
    holding the app plus render clients and tools) count as one product,
    dated by the most recently changed app in it. Apple apps, App Store
    apps (mas covers those) and uninstallers are skipped.

    Also marks a product as `superseded_by` when a newer copy of the same
    product sits beside it (e.g. Cinema 4D 2024 next to 2025): old copies
    never get patched.
    """
    now = now or datetime.now(timezone.utc)
    groups: Dict[str, Dict[str, object]] = {}
    for app in apps:
        if "uninstall" in app.stem.lower():
            continue
        info = _info(app)
        if str(info.get("CFBundleIdentifier", "")).startswith("com.apple."):
            continue
        if (app / "Contents" / "_MASReceipt").exists():
            continue
        try:
            mtime = datetime.fromtimestamp((app / "Contents" / "Info.plist").stat().st_mtime, tz=timezone.utc)
        except OSError:
            continue
        in_folder = app.parent != root and app.parent.parent == root
        key = str(app.parent) if in_folder else str(app)
        name = app.parent.name if in_folder else app.stem
        g = groups.setdefault(key, {"name": name, "path": key, "mtime": mtime,
                                    "version": "", "_main": None})
        if mtime > g["mtime"]:
            g["mtime"] = mtime
        # Version: the app whose name best matches the folder, else the first.
        main_score = len(set(app.stem.lower().split()) & set(name.lower().split()))
        if g["_main"] is None or main_score > g["_main"]:
            g["_main"] = main_score
            g["version"] = str(info.get("CFBundleShortVersionString", "")).strip()

    # Same product installed more than once (different year/version in the name).
    by_product: Dict[str, List[Dict[str, object]]] = {}
    for g in groups.values():
        by_product.setdefault(_product_name(str(g["name"])), []).append(g)
    for copies in by_product.values():
        if len(copies) > 1:
            newest = max(copies, key=lambda c: (str(c["name"]), c["mtime"]))
            for c in copies:
                if c is not newest:
                    c["superseded_by"] = newest["name"]

    out = []
    for g in groups.values():
        age = (now - g["mtime"]).days
        if age > days or g.get("superseded_by"):
            row = {"name": g["name"], "version": g["version"], "age_days": age, "path": g["path"]}
            if g.get("superseded_by"):
                row["superseded_by"] = g["superseded_by"]
            out.append(row)
    return sorted(out, key=lambda a: -int(a["age_days"]))


# codesign --strict failures that are about format, not tampering.
_STRICT_ONLY = re.compile(
    r"resource fork, Finder information|detritus|resource envelope is obsolete"
    r"|In subcomponent:|unsealed contents present in the root directory",
    re.I,
)


def classify_signature_error(err: str) -> str:
    """modified | unsigned | strict_only.

    modified    files inside the app changed after the developer signed it
                (e.g. language files or Intel code removed, or tampering)
    unsigned    the app was never signed
    strict_only fails only Apple's strictest rules (Finder metadata, an older
                signing format, a helper inside Chromium apps). Not a sign of
                tampering; Gatekeeper still accepts these apps.
    """
    e = err or ""
    if "not signed at all" in e:
        return "unsigned"
    if _STRICT_ONLY.search(e):
        return "strict_only"
    return "modified"


def signature_kind(b: Dict[str, str]) -> str:
    """Kind for a stored failure; an unsigned uninstaller inside a vendor's
    folder (e.g. /Applications/Maxon Cinema 4D 2026/uninstall.app) is a note."""
    kind = b.get("kind") or classify_signature_error(b.get("error", ""))
    p = Path(b.get("path", ""))
    if kind == "unsigned" and "ninstall" in p.name.lower() and p.parent != Path("/Applications"):
        return "vendor_uninstaller"
    return kind


def verify_app_signature(app: Path, timeout: int = 120) -> Optional[Dict[str, str]]:
    """None if the app passes `codesign --verify --deep --strict`, else the failure."""
    try:
        r = _run(["codesign", "--verify", "--deep", "--strict", str(app)], timeout=timeout)
    except subprocess.TimeoutExpired:
        return None  # very large bundle; not a verdict
    except Exception as e:
        return {"name": app.stem, "path": str(app), "error": str(e), "kind": "modified"}
    if r.returncode == 0:
        return None
    msg = (r.stderr or r.stdout).strip().splitlines()
    err = msg[-1] if msg else f"exit {r.returncode}"
    err = err.replace(str(app), "").strip(": ")
    return {"name": app.stem, "path": str(app), "error": err[:160],
            "kind": classify_signature_error(err)}


def verify_signatures(apps: Iterable[Path], timeout: int = 120, workers: int = 4) -> List[Dict[str, str]]:
    """Verify each app; return the failures (each with a `kind`)."""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return [r for r in ex.map(lambda a: verify_app_signature(a, timeout), list(apps)) if r]


def report_from_dict(d: dict) -> UpdatesReport:
    """Rebuild a report from the cached JSON (findings are recomputed)."""
    fields = {k: v for k, v in d.items() if k in UpdatesReport.__dataclass_fields__}
    fields["pending"] = [PendingUpdate(**p) for p in d.get("pending", [])]
    fields["outdated"] = [OutdatedApp(**o) for o in d.get("outdated", [])]
    return UpdatesReport(**fields)


def recheck_signature(path: str) -> Optional[dict]:
    """Re-verify one app (e.g. after reinstalling it) and update the cache.

    Returns the updated cached report, or None if there is no cache.
    """
    cache = load_cache()
    if cache is None:
        return None
    r = report_from_dict(cache)
    app = Path(path)
    r.bad_signatures = [b for b in r.bad_signatures if b.get("path") != str(app)]
    if app.exists():
        fail = verify_app_signature(app)
        if fail:
            r.bad_signatures.append(fail)
    save_cache(r)
    return r.to_json()


def forget_outdated(name: str, source: str = "") -> Optional[dict]:
    """Drop one item from the cached outdated list (e.g. after its Update button
    succeeded), so the Updates tab and health stop showing it until the next
    full check. Returns the updated cached report, or None if there is no cache.
    """
    cache = load_cache()
    if cache is None:
        return None
    r = report_from_dict(cache)
    r.outdated = [o for o in r.outdated
                  if not (o.name == name and (not source or o.source == source))]
    save_cache(r)
    return r.to_json()


def run_updates_check(online: bool = True, signatures: bool = False) -> UpdatesReport:
    from localclean.core.machine import detect_machine

    profile = detect_machine()
    r = UpdatesReport(
        checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        macos_version=profile.macos_version,
        build=profile.build,
        firmware=profile.firmware,
        apple_silicon=profile.is_apple_silicon,
    )

    with ThreadPoolExecutor(max_workers=4) as ex:
        fut_su = ex.submit(check_softwareupdate) if online else None
        fut_brew = ex.submit(check_brew)
        fut_mas = ex.submit(check_mas) if online else None
        fut_btm = ex.submit(_blocked_updaters)

        r.auto_settings = read_auto_settings()
        r.xprotect_last_change, r.last_macos_install = read_xprotect_and_install_dates()
        try:
            from localclean.protect import _xprotect_version
            r.xprotect_version = _xprotect_version()
        except Exception:
            pass
        apps = list_app_bundles()
        r.stale_apps = stale_apps(apps)
        if signatures:
            r.signatures_checked = True
            r.bad_signatures = verify_signatures(apps)

        if fut_su:
            r.pending, r.online_error = fut_su.result()
            r.online_checked = not r.online_error
        brew_items, r.brew_note = fut_brew.result()
        r.outdated.extend(brew_items)
        if fut_mas:
            mas_items, r.mas_note = fut_mas.result()
            r.outdated.extend(mas_items)
        else:
            r.mas_note = "skipped (--offline)"
        r.blocked_updaters = fut_btm.result()

    save_cache(r)
    return r


def _blocked_updaters() -> List[str]:
    try:
        from localclean.maintenance.btm import read_btm, updater_label
        rep = read_btm()
        if rep.error:
            return []
        return [f"{rep.group_name(i)} ({updater_label(i)})" for i in rep.blocked_updaters]
    except Exception:
        return []


# ── Cache (for health / menu bar) ─────────────────────────────────────────

def cache_path() -> Path:
    p = Path.home() / "localclean" / "reports"
    p.mkdir(parents=True, exist_ok=True)
    return p / "updates-last.json"


def save_cache(r: UpdatesReport) -> None:
    try:
        cache_path().write_text(json.dumps(r.to_json(), indent=2))
    except OSError:
        pass


def load_cache() -> Optional[dict]:
    """Last saved check, with findings recomputed under the current rules."""
    try:
        d = json.loads(cache_path().read_text())
    except (OSError, json.JSONDecodeError):
        return None
    try:
        return report_from_dict(d).to_json()
    except Exception:
        return d


def health_row(cache: Optional[dict], live_auto: Optional[Dict[str, Optional[bool]]] = None,
               now: Optional[datetime] = None) -> Tuple[str, str, str, int]:
    """(status, details, action, score_penalty) for the health checklist.

    Uses the cached full check plus a live read of the auto-update switches
    (cheap; no network).
    """
    now = now or datetime.now(timezone.utc)
    off_bad = [k for k, _, sev in AUTO_SETTINGS if sev == "bad" and (live_auto or {}).get(k) is False]
    if off_bad:
        return ("bad", "Security auto-updates switched off", "localclean updates", 10)
    if not cache:
        return ("unknown", "Not checked yet", "localclean updates", 0)
    age = _days_since(cache.get("checked_at", ""), now)
    findings = cache.get("findings", [])
    bad = [x for x in findings if x.get("severity") == "bad"]
    warn = [x for x in findings if x.get("severity") == "warn"]
    when = "today" if age == 0 else f"{age}d ago" if age is not None else "unknown"
    if bad:
        return ("bad", f"{len(bad)} urgent, {len(warn)} other (checked {when})", "localclean updates", 8)
    if warn:
        return ("warn", f"{len(warn)} to review (checked {when})", "localclean updates", 4)
    if not cache.get("online_checked"):
        return ("unknown", f"macOS updates not checked ({when}, offline or failed)", "localclean updates", 0)
    if age is not None and age > CACHE_STALE_DAYS:
        return ("warn", f"Up to date when checked {when}", "localclean updates", 0)
    return ("ok", f"Up to date (checked {when})", "", 0)

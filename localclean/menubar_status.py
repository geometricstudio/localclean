"""What the menu bar shows, as data.

The menu bar used to read `localclean health`'s printed report with regexes,
which missed the security-updates row, raised "storage low" whenever any ❌
appeared, and called Adobe's RAM use a cache problem. This module asks
compute_health() directly and turns its checklist into menu issues, so the
menu bar and the dashboard work from the same results.

Run as `python -m localclean.menubar_status [--caches]` to print JSON; the
menu bar does that in a subprocess so a slow check can't freeze it.
Everything apart from collect_status() is pure and tested without a Mac.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Dict, List, Optional

# A cache clean-up is offered only above this size.
CACHE_MIN_BYTES = 1024 ** 3

# Checklist area → what clicking that issue does.
#   "tab:<name>"   open the dashboard on that tab
#   "term:<id>"    open Terminal with menubar_actions.issue_terminal_actions()[id]
#   ""             show the details and suggested action in a dialog
AREA_ACTIONS: Dict[str, str] = {
    "Security updates": "tab:updates",
    "Storage": "tab:files",
    "Launch Agents": "tab:agents",
    "Memory": "term:memory",
    "Load": "term:memory",
    "Sleep Prevention": "",  # dialog listing each blocker and how long it has held
    "Network": "tab:privacy",
}

DASHBOARD_TABS = ("overview", "updates", "agents", "apps", "files", "privacy", "protect")


@dataclass
class Issue:
    area: str
    status: str   # warn | bad | info
    text: str     # what the menu shows
    detail: str   # longer text for the dialog
    action: str   # see AREA_ACTIONS


def _short(s: str, n: int = 60) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def issues_from_status(status: dict) -> List[Issue]:
    """Amber/red checklist rows → menu issues, red first. Unknown rows are skipped."""
    out: List[Issue] = []
    for row in status.get("rows", []):
        st = row.get("status")
        if st not in ("warn", "bad"):
            continue
        area = row.get("area", "?")
        details = row.get("details", "")
        action_text = row.get("action", "")
        out.append(Issue(
            area=area,
            status=st,
            text=_short(f"{area}: {details}" if details else area),
            detail=(action_text if action_text.startswith("•")
                    else "\n\n".join(x for x in (details, action_text) if x)),
            action=AREA_ACTIONS.get(area, ""),
        ))
    out.sort(key=lambda i: 0 if i.status == "bad" else 1)
    return out


def notes_from_status(status: dict) -> List[Issue]:
    """Info rows (e.g. "Live Captions on") — shown in the menu, never change the dot."""
    out: List[Issue] = []
    for row in status.get("rows", []):
        if row.get("status") != "info":
            continue
        area, details = row.get("area", "?"), row.get("details", "")
        out.append(Issue(area=area, status="info",
                         text=_short(f"{area} {details}" if details else area),
                         detail=row.get("action", "") or details, action=AREA_ACTIONS.get(area, "")))
    return out


def big_caches(caches: Optional[Dict[str, int]], minimum: int = CACHE_MIN_BYTES) -> Dict[str, int]:
    """Only the caches worth offering to clean."""
    return {k: v for k, v in (caches or {}).items() if v and v >= minimum}


def indicator(issues: List[Issue], caches: Dict[str, int]) -> str:
    """Menu bar title: 🔴 any red, 🟡 any amber or a big cache, '' = stay hidden."""
    if any(i.status == "bad" for i in issues):
        return "🔴"
    if issues or caches:
        return "🟡"
    return ""


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB", "MB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def network_row(summary: str) -> Optional[dict]:
    """An amber row when the network watch has new destinations; None otherwise.

    It stays until they've been looked at (dashboard Privacy tab or
    `localclean privacy --net`). Added after compute_health(), so it never
    changes the health score.
    """
    if not summary:
        return None
    return {"area": "Network", "status": "warn", "details": summary,
            "action": "Opens the dashboard's Privacy tab (read-only)."}


# ── Live collection (macOS) ───────────────────────────────────────────────

def cache_sizes() -> Dict[str, int]:
    """Browser and Adobe cache sizes, measured the same way their clean-ups find them."""
    sizes: Dict[str, int] = {}
    try:
        from localclean.categories.definitions import CORE_CATEGORIES
        from localclean.core.scanner import scan_browser_caches
        sizes["browser"] = scan_browser_caches(CORE_CATEGORIES["browser_caches"], []).total_size_bytes
    except Exception:
        pass
    try:
        from localclean.categories.adobe import expand_adobe_safe_locations
        from localclean.core.scanner import run_du_size
        sizes["adobe"] = sum((run_du_size(p) or 0) for p in expand_adobe_safe_locations())
    except Exception:
        pass
    return sizes


def collect_status(include_caches: bool = False) -> dict:
    from localclean.core.health import compute_health

    rep = compute_health()
    rows = [asdict(r) for r in rep.checklist]
    row = network_row(_network_summary())
    if row:
        rows.append(row)
    return {
        "score": rep.score,
        "label": rep.label,
        "checked_at": datetime.now().strftime("%H:%M"),
        "rows": rows,
        "caches": cache_sizes() if include_caches else None,
    }


def _network_summary() -> str:
    """Sample the network watch if it's due (every 15 min), then its one-line summary."""
    try:
        import time
        from localclean.core import netwatch
        netwatch.maybe_sample()
        state = netwatch.load_state()
        return netwatch.summary_line(netwatch.build_report(state, [], time.time()))
    except Exception:
        return ""


if __name__ == "__main__":
    try:
        print(json.dumps(collect_status(include_caches="--caches" in sys.argv[1:])))
    except Exception as e:
        print(json.dumps({"error": str(e)}))
        sys.exit(1)

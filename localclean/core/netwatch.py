"""
Network watch — which apps talk to the internet, and where. Read-only.

`localclean privacy --net` answers three questions and nothing more:
  1. Which destinations are new since you last looked?
  2. Which apps sent the most in the last 24 hours?
  3. Which apps sent data while nobody was using the Mac?

How it works:
- `nettop` gives bytes in/out per process (totals since each process started),
  so the traffic in a window is the change between two samples.
- `lsof` gives which process is connected to which remote address, and the
  full process names (`nettop` cuts them to 15 characters).
- `ioreg` gives how long since the keyboard or mouse was last used.
- Addresses are turned into names with reverse DNS (an ordinary lookup through
  the system resolver) and grouped by domain: reverse DNS names the server,
  e.g. lhr25s34-in-f14.1e100.net, and those names change all the time.

Visibility only: nothing is blocked, and nothing is sent anywhere. Without
sudo, `lsof` only sees connections from your own apps; system services still
show up in the byte totals, without destinations.

The menu bar takes a sample at most every 15 minutes. Storage, in
~/localclean/reports/:
  net-history.jsonl  one row per sample (traffic per app, idle or not)
  net-seen.json      which app has talked to which domain, plus the last
                     sample's counters and a small reverse-DNS cache

Standard library only. `run`, `resolve` and `now` can be swapped out, so the
logic is tested without a Mac.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

SAMPLE_EVERY_S = 15 * 60
BASELINE_S = 24 * 3600          # first day: learn what's normal, report nothing as new
DAY_S = 24 * 3600
IDLE_SEND_MIN_BYTES = 1024 ** 2  # "sending while idle" = over 1 MB in an idle window
MAX_GAP_S = 2 * 3600            # a longer gap means the Mac slept; no idle judgement
FORGET_PID_S = 2 * DAY_S        # counters of a process missing this long are dropped
DATA_VERSION = 2                # 2: fixed double counting; older history is discarded
KEEP_S = 7 * DAY_S              # history kept for a week
TOP_N = 5
DNS_FOUND_TTL_S = 7 * DAY_S
DNS_MISS_TTL_S = DAY_S
DNS_WAIT_S = 3.0

# -t external: real network interfaces only. Without it, apps talking to each other
# on this Mac (Grammarly ↔ app_inkwell over 127.0.0.1) were counted as internet traffic.
NETTOP = ["/usr/bin/nettop", "-P", "-L", "1", "-t", "external", "-J", "bytes_in,bytes_out"]
PS = ["/bin/ps", "-axo", "pid=,etime="]
LSOF = ["/usr/sbin/lsof", "+c", "0", "-i", "-n", "-P"]
IOREG = ["/usr/sbin/ioreg", "-c", "IOHIDSystem"]

# Suffixes where the domain is three labels, e.g. bbc.co.uk not co.uk.
TWO_LABEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "nhs.uk", "com.au", "net.au", "org.au",
    "co.nz", "co.jp", "ne.jp", "com.br", "com.cn", "com.hk", "co.in", "co.za",
}


class NetSampleError(RuntimeError):
    """nettop or lsof couldn't be read (not the same as 'no traffic')."""


# ── Parsing ───────────────────────────────────────────────────────────────

def _split_name_pid(field_: str) -> Tuple[str, Optional[int]]:
    """'Creative Cloud .1659' → ('Creative Cloud', 1659)"""
    name, _, pid = field_.rpartition(".")
    if not name or not pid.isdigit():
        return field_.strip(), None
    return name.strip(), int(pid)


def parse_nettop(text: str) -> Dict[int, Tuple[str, int, int]]:
    """pid → (short name, bytes_in, bytes_out) from `nettop -P -L 1` CSV.

    Works with and without `-J`: columns are found from the header line.
    """
    lines = [l for l in text.splitlines() if l.strip()]
    header_at = next((i for i, l in enumerate(lines) if "bytes_in" in l.split(",")), None)
    if header_at is None:
        return {}
    cols = lines[header_at].split(",")
    try:
        name_i, in_i, out_i = cols.index(""), cols.index("bytes_in"), cols.index("bytes_out")
    except ValueError:
        return {}
    out: Dict[int, Tuple[str, int, int]] = {}
    for line in lines[header_at + 1:]:
        parts = line.split(",")
        if len(parts) <= max(name_i, in_i, out_i):
            continue
        name, pid = _split_name_pid(parts[name_i])
        try:
            b_in, b_out = int(parts[in_i] or 0), int(parts[out_i] or 0)
        except ValueError:
            continue
        if pid is None:
            continue
        if pid in out:  # same process listed twice: add up
            _, i, o = out[pid]
            b_in, b_out = b_in + i, b_out + o
        out[pid] = (name, b_in, b_out)
    return out


def _unescape(s: str) -> str:
    r"""lsof writes unusual characters as \xNN, e.g. Claude\x20Helper."""
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), s)


def public_ip(host: str) -> Optional[str]:
    """The address if it's on the internet; None for this Mac, the home network, link-local."""
    host = host.strip("[]").split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return str(ip) if ip.is_global else None


def parse_lsof(text: str) -> Tuple[Dict[int, str], List[Tuple[int, str]]]:
    """(pid → full process name, [(pid, public remote ip)]) from `lsof +c 0 -i -n -P`."""
    names: Dict[int, str] = {}
    remotes: List[Tuple[int, str]] = []
    for line in text.splitlines()[1:]:
        parts = line.split(None, 8)
        if len(parts) < 9 or not parts[1].isdigit():
            continue
        pid = int(parts[1])
        names[pid] = _unescape(parts[0])
        name = parts[8]
        if "->" not in name:
            continue  # listening or unconnected
        remote = name.split("->", 1)[1].split(" ", 1)[0]
        host = remote.rsplit(":", 1)[0] if ":" in remote else remote
        ip = public_ip(host)
        if ip and (pid, ip) not in remotes:
            remotes.append((pid, ip))
    return names, remotes


def parse_idle_seconds(text: str) -> Optional[float]:
    """Seconds since the last keyboard/mouse input, from `ioreg -c IOHIDSystem`."""
    m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', text)
    return int(m.group(1)) / 1e9 if m else None


def parse_etime(value: str) -> Optional[int]:
    """`ps -o etime` → seconds: '03:04', '02:03:04', '1-02:03:04'."""
    value = value.strip()
    days = 0
    if "-" in value:
        d, _, value = value.partition("-")
        if not d.isdigit():
            return None
        days = int(d)
    parts = value.split(":")
    if not 2 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        return None
    secs = 0
    for p in parts:
        secs = secs * 60 + int(p)
    return days * 86400 + secs


def parse_ps_ages(text: str) -> Dict[int, int]:
    """pid → seconds since the process started, from `ps -axo pid=,etime=`."""
    ages: Dict[int, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            age = parse_etime(parts[1])
            if age is not None:
                ages[int(parts[0])] = age
    return ages


def app_label(name: str) -> str:
    """Helpers count as their app: 'Brave Browser Helper (Aperitif)' → 'Brave Browser'."""
    name = name.strip()
    return re.sub(r"\s+Helper(\s*\(.*\))?$", "", name) or name


def domain_of(hostname: str) -> str:
    """lhr25s34-in-f14.1e100.net → 1e100.net; news.bbc.co.uk → bbc.co.uk"""
    labels = [l for l in hostname.lower().rstrip(".").split(".") if l]
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in TWO_LABEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


# ── Commands ──────────────────────────────────────────────────────────────

def _run(cmd: List[str], run: Callable, ok_codes=(0,), timeout: int = 20) -> str:
    try:
        r = run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:  # missing, timed out…
        raise NetSampleError(f"{os.path.basename(cmd[0])}: {e}") from e
    if r.returncode not in ok_codes:
        msg = (r.stderr or r.stdout or "").strip() or f"exited {r.returncode}"
        raise NetSampleError(f"{os.path.basename(cmd[0])}: {msg}")
    return r.stdout or ""


def reverse_lookup(ips: List[str], resolve: Callable = socket.gethostbyaddr,
                   wait_s: float = DNS_WAIT_S) -> Dict[str, Optional[str]]:
    """ip → hostname (None = no name). IPs still waiting after wait_s are left out.

    Daemon threads, so a slow DNS server can't hold up the menu bar's check.
    """
    results: Dict[str, Optional[str]] = {}
    lock = threading.Lock()

    def one(ip: str) -> None:
        try:
            name = resolve(ip)[0]
        except Exception:
            name = None
        with lock:
            results[ip] = name

    threads = [threading.Thread(target=one, args=(ip,), daemon=True) for ip in ips]
    for t in threads:
        t.start()
    deadline = time.monotonic() + wait_s
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    with lock:
        return dict(results)


# ── Storage ───────────────────────────────────────────────────────────────

def reports_dir() -> Path:
    p = Path.home() / "localclean" / "reports"
    p.mkdir(parents=True, exist_ok=True)
    return p


def load_state(folder: Optional[Path] = None) -> dict:
    p = (folder or reports_dir()) / "net-seen.json"
    try:
        state = json.loads(p.read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict, folder: Optional[Path] = None) -> None:
    p = (folder or reports_dir()) / "net-seen.json"
    tmp = p.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
        os.replace(tmp, p)
    except OSError:
        pass


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t).isoformat(timespec="seconds")


def _epoch(iso: str) -> float:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0.0


def read_history(folder: Optional[Path] = None, since: float = 0.0) -> List[dict]:
    p = (folder or reports_dir()) / "net-history.jsonl"
    rows: List[dict] = []
    try:
        lines = p.read_text().splitlines()
    except OSError:
        return rows
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and _epoch(row.get("ts", "")) >= since:
            rows.append(row)
    return rows


def clear_history(folder: Optional[Path] = None) -> None:
    try:
        ((folder or reports_dir()) / "net-history.jsonl").write_text("")
    except OSError:
        pass


def append_history(row: dict, now: float, folder: Optional[Path] = None) -> None:
    """Append one row; once the file passes ~10 days of rows, keep only the last week."""
    p = (folder or reports_dir()) / "net-history.jsonl"
    try:
        with open(p, "a") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        with open(p) as f:
            count = sum(1 for _ in f)
        if count > 1000:
            keep = read_history(folder, since=now - KEEP_S)
            tmp = p.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in keep))
            os.replace(tmp, p)
    except OSError:
        pass


# ── Sampling ──────────────────────────────────────────────────────────────

@dataclass
class SampleResult:
    taken: bool
    new: List[Tuple[str, str]] = field(default_factory=list)   # (app, domain)
    error: str = ""


def take_sample(state: dict, run: Callable = subprocess.run,
                resolve: Callable = socket.gethostbyaddr,
                now: Callable[[], float] = time.time) -> Tuple[Optional[dict], List[Tuple[str, str]]]:
    """Read the commands once and update `state` in place.

    Returns (history row or None on the very first sample, new (app, domain) pairs).
    Raises NetSampleError if nettop or lsof can't be read.
    """
    t = now()
    procs = parse_nettop(_run(NETTOP, run))
    names, remotes = parse_lsof(_run(LSOF, run, ok_codes=(0, 1)))  # lsof exits 1 when nothing matches
    try:
        idle = parse_idle_seconds(_run(IOREG, run, timeout=10))
    except NetSampleError:
        idle = None
    try:
        ages = parse_ps_ages(_run(PS, run, timeout=10))
    except NetSampleError:
        ages = {}  # unknown start times: new processes are only counted from the next sample

    def label(pid: int, short: str = "") -> str:
        return app_label(names.get(pid) or short or f"pid {pid}")

    started = state.setdefault("started", t)

    # Traffic since the last sample, per app.
    # nettop gives totals since each process started, and sometimes leaves a
    # process out of a sample. So the last totals of every process are kept
    # (not just those in the previous sample), and a process is only counted
    # from zero when it really started since the previous sample. Anything
    # else that can't be explained (first sighting of an old process, totals
    # going down) is counted from here on, never all at once.
    row = None
    prev = state.get("last") or {}
    known: Dict[str, list] = {k: list(v) for k, v in (prev.get("procs") or {}).items()}
    if prev.get("t"):
        interval = t - prev["t"]
        apps: Dict[str, List[int]] = {}
        for pid, (short, b_in, b_out) in procs.items():
            k = known.get(str(pid))
            age = ages.get(pid)
            restarted = age is not None and age < interval
            if restarted:
                d_in, d_out = b_in, b_out
            elif k and b_in >= k[0] and b_out >= k[1]:
                d_in, d_out = b_in - k[0], b_out - k[1]
            else:
                d_in, d_out = 0, 0
            if d_in or d_out:
                tot = apps.setdefault(label(pid, short), [0, 0])
                tot[0] += d_in
                tot[1] += d_out
        row = {
            "ts": _iso(t),
            "interval_s": int(interval),
            "idle": bool(idle is not None and interval <= MAX_GAP_S and idle >= interval),
            "apps": apps,
        }
    for pid, (_, i, o) in procs.items():
        known[str(pid)] = [i, o, t]
    state["last"] = {"t": t, "procs": {
        pid: v for pid, v in known.items()
        if t - (v[2] if len(v) > 2 else prev.get("t", t)) <= FORGET_PID_S
    }}

    # Destinations: reverse DNS (cached), grouped by domain.
    cache = state.setdefault("dns", {})
    for ip in list(cache):
        name, when = cache[ip]
        if t - when > (DNS_FOUND_TTL_S if name else DNS_MISS_TTL_S):
            del cache[ip]
    todo = sorted({ip for _, ip in remotes if ip not in cache})
    for ip, name in reverse_lookup(todo, resolve).items():
        cache[ip] = [name, t]

    seen = state.setdefault("seen", {})
    new: List[Tuple[str, str]] = []
    for pid, ip in remotes:
        name = (cache.get(ip) or [None])[0]
        dest = domain_of(name) if name else ip
        app = label(pid)
        doms = seen.setdefault(app, {})
        if dest not in doms:
            doms[dest] = t
            if t - started >= BASELINE_S and (app, dest) not in new:
                new.append((app, dest))
    if row is not None:
        row["new"] = [list(x) for x in new]
    return row, new


def maybe_sample(force: bool = False, run: Callable = subprocess.run,
                 resolve: Callable = socket.gethostbyaddr,
                 now: Callable[[], float] = time.time,
                 folder: Optional[Path] = None) -> SampleResult:
    """Take a sample if the last one is 15+ minutes old (or force). Never raises."""
    try:
        state = load_state(folder)
        if state and state.get("version", 1) < DATA_VERSION:
            clear_history(folder)
            state.pop("last", None)   # next sample starts the counters again
        state["version"] = DATA_VERSION
        last_t = (state.get("last") or {}).get("t", 0)
        if not force and now() - last_t < SAMPLE_EVERY_S:
            return SampleResult(taken=False)
        row, new = take_sample(state, run=run, resolve=resolve, now=now)
        if row is not None:
            append_history(row, now(), folder)
        save_state(state, folder)
        return SampleResult(taken=True, new=new)
    except NetSampleError as e:
        return SampleResult(taken=False, error=str(e))
    except Exception as e:  # never break the menu bar over this
        return SampleResult(taken=False, error=f"{type(e).__name__}: {e}")


# ── Report ────────────────────────────────────────────────────────────────

@dataclass
class NetReport:
    watching_since: Optional[float]
    learning_until: Optional[float]   # end of the first day, or None once past it
    last_sample: Optional[float]
    hours_covered: float              # how much of the last 24 h was sampled
    new: List[Tuple[str, str, float]] = field(default_factory=list)   # app, domain, first seen
    top: List[Tuple[str, int, int]] = field(default_factory=list)     # app, sent, received
    idle: List[Tuple[str, int, int]] = field(default_factory=list)    # app, sent while idle, windows


def new_destinations(state: dict) -> List[Tuple[str, str, float]]:
    """First seen after the learning day and since `privacy --net` was last viewed. Newest first."""
    started = state.get("started")
    if started is None:
        return []
    learned, viewed = started + BASELINE_S, state.get("viewed_at") or 0
    out = [(app, dom, ts)
           for app, doms in state.get("seen", {}).items()
           for dom, ts in doms.items() if ts >= learned and ts > viewed]
    return sorted(out, key=lambda x: (-x[2], x[0], x[1]))


def build_report(state: dict, rows: List[dict], now: float) -> NetReport:
    started = state.get("started")
    day = [r for r in rows if _epoch(r.get("ts", "")) >= now - DAY_S]

    sent: Dict[str, List[int]] = {}
    idle_sent: Dict[str, List[int]] = {}
    for r in day:
        for app, (b_in, b_out) in r.get("apps", {}).items():
            tot = sent.setdefault(app, [0, 0])
            tot[0] += b_out
            tot[1] += b_in
            if r.get("idle") and b_out > IDLE_SEND_MIN_BYTES:
                it = idle_sent.setdefault(app, [0, 0])
                it[0] += b_out
                it[1] += 1

    top = sorted(((a, s, rcv) for a, (s, rcv) in sent.items() if s), key=lambda x: (-x[1], x[0]))[:TOP_N]
    idle = sorted(((a, s, n) for a, (s, n) in idle_sent.items()), key=lambda x: (-x[1], x[0]))
    learning = started + BASELINE_S if started is not None and now < started + BASELINE_S else None
    return NetReport(
        watching_since=started,
        learning_until=learning,
        last_sample=(state.get("last") or {}).get("t"),
        hours_covered=min(24.0, sum(r.get("interval_s", 0) for r in day) / 3600),
        new=new_destinations(state),
        top=top,
        idle=idle,
    )


def report_to_dict(report: NetReport) -> dict:
    """The report as plain JSON for the dashboard (times are Unix seconds)."""
    return {
        "watching_since": report.watching_since,
        "learning_until": report.learning_until,
        "last_sample": report.last_sample,
        "hours_covered": round(report.hours_covered, 1),
        "new": [{"app": a, "dest": d, "first_seen": t} for a, d, t in report.new],
        "top": [{"app": a, "sent": s, "received": r} for a, s, r in report.top],
        "idle": [{"app": a, "sent": s, "windows": n} for a, s, n in report.idle],
    }


def look(now: Optional[float] = None, folder: Optional[Path] = None) -> Tuple[NetReport, str]:
    """What `privacy --net` and the dashboard show: sample if due, report, then mark as looked at.

    Returns (report, sample error or ''). 'New' in this report is what was new
    before this look; the next look starts from now.
    """
    res = maybe_sample(folder=folder) if now is None else maybe_sample(now=lambda: now, folder=folder)
    now = time.time() if now is None else now
    rep = build_report(load_state(folder), read_history(folder, since=now - DAY_S), now)
    mark_viewed(now, folder)
    return rep, res.error


def mark_viewed(now: float, folder: Optional[Path] = None) -> None:
    """`privacy --net` was looked at: 'new' starts again from here."""
    state = load_state(folder)
    if state:
        state["viewed_at"] = now
        save_state(state, folder)


def summary_line(report: NetReport) -> str:
    """One short line for the menu bar / SmartScan, or '' when there's nothing to say."""
    if not report.new:
        return ""
    n = len(report.new)
    apps = sorted({a for a, _, _ in report.new})
    who = apps[0] if len(apps) == 1 else f"{len(apps)} apps"
    return f"{n} new destination{'s' if n != 1 else ''} ({who})"

"""Append-only health history (local JSONL)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import List


def _path() -> Path:
    p = Path.home() / "localclean" / "reports"
    p.mkdir(parents=True, exist_ok=True)
    return p / "health-history.jsonl"


def record_health(score: int, memory: str = "", swap_bytes: int = 0, free_pct: float = 0.0) -> None:
    row = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "score": score,
        "memory": memory,
        "swap_bytes": swap_bytes,
        "disk_free_pct": round(free_pct, 1),
    }
    try:
        with open(_path(), "a") as f:
            f.write(json.dumps(row) + "\n")
    except OSError:
        pass


def read_history(limit: int = 20) -> List[dict]:
    p = _path()
    if not p.exists():
        return []
    try:
        lines = p.read_text().splitlines()
    except OSError:
        return []
    rows = []
    for line in lines[-limit:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows

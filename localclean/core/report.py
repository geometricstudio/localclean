"""
Report generation (JSON + Markdown).

Planned for when we implement real --execute:
- Timestamped report in report_dir
- Full list of every path moved + size + category
- Summary stats
- Command that was run
- Machine info (macOS version, etc. — anonymized)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List


@dataclass
class CleanupReport:
    started_at: datetime
    executed: bool
    categories: List[str]
    total_moved_bytes: int
    items_moved: int
    errors: List[str]
    report_path: Path | None = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "started_at": self.started_at.isoformat(),
            "executed": self.executed,
            "categories": self.categories,
            "total_moved_bytes": self.total_moved_bytes,
            "items_moved": self.items_moved,
            "errors": self.errors,
        }


def generate_report(report: CleanupReport) -> Path:
    """Write JSON + pretty Markdown. Return path to the report."""
    # Implementation will go here once we have real execution
    raise NotImplementedError("Report generation will be wired up with the execution engine")

"""
Load ~/.config/localclean/config.toml (or --config).

Missing file is fine — defaults match config.example.toml.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "localclean" / "config.toml"


@dataclass
class AppConfig:
    default_dry_run: bool = True
    report_dir: str = "~/localclean/reports"
    keep_reports: int = 30
    min_age_days: int = 30
    min_size_mb: int = 5
    global_excludes: List[str] = field(default_factory=lambda: [
        "**/.git/**",
        "**/node_modules/**",
        "**/.venv/**",
        "**/venv/**",
        "**/__pycache__/**",
    ])
    large_files_min_size_mb: int = 100
    large_files_min_age_days: int = 30
    large_files_include_volumes: bool = False
    # Sleep blockers you keep on on purpose: shown as a note, not a problem.
    # Matched against the app or blocker name, e.g. "Live Captions", "External drive".
    sleep_expected: List[str] = field(default_factory=lambda: ["Live Captions"])
    path: Optional[Path] = None
    loaded: bool = False


def _as_bool(v, default: bool) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return default


def load_config(path: Optional[Path] = None) -> AppConfig:
    cfg = AppConfig()
    candidate = Path(path).expanduser() if path else DEFAULT_CONFIG_PATH
    if not candidate.exists():
        cfg.path = candidate
        return cfg

    try:
        import tomllib
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore
        except ImportError:
            cfg.path = candidate
            return cfg

    try:
        data = tomllib.loads(candidate.read_text())
    except Exception:
        cfg.path = candidate
        return cfg

    general = data.get("general") or {}
    cfg.default_dry_run = _as_bool(general.get("default_dry_run"), True)
    cfg.report_dir = str(general.get("report_dir") or cfg.report_dir)
    cfg.keep_reports = int(general.get("keep_reports") or cfg.keep_reports)

    thresholds = data.get("thresholds") or {}
    cfg.min_age_days = int(thresholds.get("min_age_days") or cfg.min_age_days)
    cfg.min_size_mb = int(thresholds.get("min_size_mb") or cfg.min_size_mb)

    excludes = data.get("global_excludes") or {}
    patterns = excludes.get("patterns")
    if isinstance(patterns, list) and patterns:
        cfg.global_excludes = [str(p) for p in patterns]

    large = data.get("large_files") or {}
    cfg.large_files_min_size_mb = int(
        large.get("min_size_mb") or cfg.large_files_min_size_mb
    )
    cfg.large_files_min_age_days = int(
        large.get("min_age_days") or cfg.large_files_min_age_days
    )
    cfg.large_files_include_volumes = _as_bool(
        large.get("include_volumes"), False
    )

    sleep = data.get("sleep") or {}
    expected = sleep.get("expected")
    if isinstance(expected, list):
        # Your list replaces the default; an empty list keeps the default (Live Captions).
        names = [str(x).strip() for x in expected if str(x).strip()]
        cfg.sleep_expected = names or cfg.sleep_expected

    cfg.path = candidate
    cfg.loaded = True
    return cfg


def resolve_config(cli_path: Optional[Path]) -> AppConfig:
    return load_config(cli_path)

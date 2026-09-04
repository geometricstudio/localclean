"""
Category definitions for localclean.

Each category declares:
- risk level (low / medium / review / developer / dangerous)
- default enabled state
- how to discover candidates
- safety rules (e.g. "only delete contents, never the parent folder itself")

This file is the single source of truth for what is considered "safe".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable, List, Optional, Pattern
import re


class RiskLevel(str, Enum):
    LOW = "low"           # Safe for most users, apps will rebuild
    MEDIUM = "medium"     # Usually fine but review recommended
    REVIEW = "review"     # Only after confirming the app is uninstalled
    DEVELOPER = "developer"  # Opt-in, can reclaim huge space for devs
    DANGEROUS = "dangerous"  # Almost never enabled by default


@dataclass
class Category:
    key: str
    name: str
    description: str
    risk: RiskLevel
    enabled_by_default: bool = True

    # For simple directory-based categories
    target_paths: List[str] = field(default_factory=list)  # e.g. ["~/Library/Caches"]

    # Whether we are allowed to delete the folder itself or only contents
    delete_contents_only: bool = True

    # Children of target_paths that must NEVER be deleted (fnmatch patterns,
    # case-insensitive). Used for system-critical caches where clearing causes
    # iCloud re-syncs, service logouts, or auth token loss.
    protected_children: List[str] = field(default_factory=list)

    # Only delete children whose modification time is older than this many
    # days. 0 = no age filter. Used for logs where recent files have
    # diagnostic value.
    min_age_days: int = 0

    # Custom discovery function (for complex cases like .DS_Store or leftover detection)
    discover_func: Optional[Callable[[], List[Path]]] = None

    # Extra metadata
    tags: List[str] = field(default_factory=list)


# Core safe categories for v0.1
CORE_CATEGORIES: dict[str, Category] = {
    "user_caches": Category(
        key="user_caches",
        name="User Application Caches",
        description="Contents of ~/Library/Caches. Apps will usually rebuild what they need.",
        risk=RiskLevel.LOW,
        target_paths=["~/Library/Caches"],
        delete_contents_only=True,
        protected_children=[
            # iCloud — clearing forces full re-sync and can cause data churn
            "CloudKit",
            "com.apple.cloudd",
            "com.apple.bird",            # iCloud Drive daemon
            "com.apple.icloud*",
            # Auth & identity — clearing can log you out of Apple services
            "com.apple.akd",
            "com.apple.AuthKit*",
            "com.apple.identityservices*",
            # Safari — requires Full Disk Access, silently permission-denied
            "com.apple.Safari",
            "com.apple.Safari.*",
            # System daemons — permission-denied without FDA
            "com.apple.ap.adprivacyd",
            "com.apple.containermanagerd",
            # Wallet / HomeKit / Family — service state, not rebuildable junk
            "com.apple.passd",
            "com.apple.homed",
            "com.apple.HomeKit*",
            "*familycircle*",
            # Spotlight metadata — clearing triggers expensive full re-index
            "com.apple.spotlight*",
            "com.apple.metadata*",
        ],
        tags=["safe", "daily"],
    ),
    "user_logs": Category(
        key="user_logs",
        name="User Logs",
        description="~/Library/Logs — diagnostic logs older than 7 days. Recent logs kept for debugging.",
        risk=RiskLevel.LOW,
        target_paths=["~/Library/Logs"],
        delete_contents_only=True,
        min_age_days=7,
        tags=["safe", "daily"],
    ),
    "trash": Category(
        key="trash",
        name="Trash Bins",
        description="~/.Trash and trashes on mounted volumes.",
        risk=RiskLevel.LOW,
        target_paths=[],  # special handling
        delete_contents_only=True,
        tags=["safe", "daily"],
    ),
    "ds_store": Category(
        key="ds_store",
        name=".DS_Store Files",
        description="Finder metadata files. Harmless but numerous.",
        risk=RiskLevel.LOW,
        target_paths=[],  # discovered via walk
        delete_contents_only=False,  # individual files
        tags=["safe", "cosmetic"],
    ),
    "old_downloads": Category(
        key="old_downloads",
        name="Old Downloads",
        description="Large or old files in ~/Downloads (configurable thresholds).",
        risk=RiskLevel.LOW,
        target_paths=["~/Downloads"],
        delete_contents_only=False,
        tags=["safe", "space"],
    ),
    "browser_caches": Category(
        key="browser_caches",
        name="Browser Caches (Safari / Chrome / etc.)",
        description="Web browser caches and temp data. Can be large and safe to clear.",
        risk=RiskLevel.LOW,
        target_paths=[],
        delete_contents_only=False,
        tags=["safe", "daily", "browser"],
    ),
}

# Developer categories (opt-in)
DEV_CATEGORIES: dict[str, Category] = {
    "xcode": Category(
        key="xcode",
        name="Xcode Derived Data & Device Support",
        description="Can reclaim 20-100+ GB for heavy iOS/macOS developers.",
        risk=RiskLevel.DEVELOPER,
        enabled_by_default=False,
        target_paths=[
            "~/Library/Developer/Xcode/DerivedData",
            "~/Library/Developer/Xcode/Archives",
            "~/Library/Developer/Xcode/iOS DeviceSupport",
        ],
        delete_contents_only=True,
        tags=["developer", "xcode", "huge"],
    ),
    "dev_artifacts": Category(
        key="dev_artifacts",
        name="Language & Build Artifacts",
        description="node_modules, target/, .next/, Python venvs, etc. in your project folders.",
        risk=RiskLevel.DEVELOPER,
        enabled_by_default=False,
        tags=["developer", "projects"],
    ),
}

ALL_CATEGORIES = {**CORE_CATEGORIES, **DEV_CATEGORIES}


def get_category(key: str) -> Optional[Category]:
    return ALL_CATEGORIES.get(key)


def list_enabled_categories(include_dev: bool = False) -> List[Category]:
    cats = []
    for cat in ALL_CATEGORIES.values():
        if cat.enabled_by_default or (include_dev and cat.risk == RiskLevel.DEVELOPER):
            cats.append(cat)
    return cats

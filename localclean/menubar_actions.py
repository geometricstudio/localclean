"""Shell command strings the menu bar companion opens in Terminal.

Kept free of rumps and AppleScript so tests can assert what each menu
item actually runs without launching a GUI.
"""

from __future__ import annotations


def browser_caches_command() -> str:
    """One-click Safari/Chrome/etc. cache cleanup (send2trash)."""
    return "localclean clean --category browser_caches --execute"


def adobe_caches_command() -> str:
    """One-click Adobe cache cleanup — same as the existing Adobe menu item."""
    return "localclean maintain --tasks adobe --execute"


def memory_relief_command() -> str:
    """Safe cache purge aimed at swap/compressor pressure, not one browser."""
    return "localclean memory --relieve --execute"


def smooth_command() -> str:
    return "localclean smooth --execute"


def diagnostics_command() -> str:
    return "localclean diagnostics"


def agents_command() -> str:
    return "localclean agents"


def wired_terminal_actions() -> dict[str, str]:
    """Action id → command for every menu item that opens Terminal.

    `localclean check` is not here: it is an alias of `diagnostics`,
    already wired as Full Diagnostics.
    """
    return {
        "browser_caches": browser_caches_command(),
        "adobe_caches": adobe_caches_command(),
        "memory_relief": memory_relief_command(),
        "smooth": smooth_command(),
        "diagnostics": diagnostics_command(),
        "agents": agents_command(),
    }

#!/usr/bin/env python3
"""
Convenience launcher for localclean.

Usage: ./localclean.py scan
Or after install: localclean scan
"""

from localclean.cli import app

if __name__ == "__main__":
    app()

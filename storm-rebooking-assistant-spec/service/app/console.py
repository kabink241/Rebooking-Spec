"""Make printing safe on consoles that cannot show every character (a Windows terminal in cp1252, for example).

A model reply can contain arrows or typographic quotes. Without this, printing one raises UnicodeEncodeError after the
work (and the database write) is already done.
"""
from __future__ import annotations

import sys


def make_console_safe() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

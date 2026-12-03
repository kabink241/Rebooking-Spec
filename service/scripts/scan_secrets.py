"""Fail if a key is anywhere a commit would put it. Prints file and line, never the secret.

    python -m scripts.scan_secrets

Scans every file git tracks or would add (so a forgotten .env is caught even before `git add`), and fails if a real .env
is tracked. Real values are never needed here: the patterns match the shape of a key.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from app.config import REPO_ROOT

PATTERNS = {
    "OpenRouter key": re.compile(r"sk-or-v1-[A-Za-z0-9]{24,}"),
    "Supabase secret or publishable key": re.compile(r"sb_(?:secret|publishable)_[A-Za-z0-9_-]{16,}"),
    "JWT (a Supabase anon or service_role key)": re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "key assigned in a file": re.compile(r"\b(?:SUPABASE_SERVICE_ROLE_KEY|SUPABASE_KEY|OPENROUTER_API_KEY|SERVICE_API_KEY)\s*[:=]\s*[\"']?(?!<)([A-Za-z0-9_\-.]{16,})"),
}
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".zip", ".ico", ".pdf", ".woff", ".woff2"}


def candidate_files(root: Path) -> list[Path]:
    """Tracked files plus untracked files git would add (it honours .gitignore)."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    return [root / p for p in out if p]


def find_secrets(files: list[Path], root: Path) -> list[tuple[str, int, str]]:
    hits = []
    for f in files:
        rel = str(f.relative_to(root)).replace("\\", "/")
        if f.name == ".env" or (f.name.startswith(".env.") and f.name != ".env.example"):
            hits.append((rel, 0, "a real .env file is tracked or about to be committed"))
            continue
        if f.suffix.lower() in BINARY_SUFFIXES or "node_modules" in f.parts or not f.is_file():
            continue
        try:
            lines = f.read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(lines, start=1):
            for kind, pat in PATTERNS.items():
                if pat.search(line):
                    hits.append((rel, n, kind))
    return hits


def main(argv=None) -> int:
    try:
        files = candidate_files(REPO_ROOT)
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("[FAIL] could not list files: is this a git repository, and is git installed?")
        return 2
    hits = find_secrets(files, REPO_ROOT)
    for rel, n, kind in hits:
        print(f"[FOUND] {rel}{':' + str(n) if n else ''}: {kind}")
    print(f"scanned {len(files)} files: " + ("NO SECRETS FOUND" if not hits else f"{len(hits)} problem(s)"))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())

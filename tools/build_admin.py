#!/usr/bin/env python3
"""Build the single-file src/muse2api/static/admin.html from the Vite + shadcn/ui web/ app.

Usage:
  python3 tools/build_admin.py           # Run Vite build and write src/muse2api/static/admin.html
  python3 tools/build_admin.py --check   # Verify admin.html matches web/ sources (pure Python)
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
DIST_HTML = WEB_DIR / "dist" / "index.html"
OUTPUT = ROOT / "src" / "muse2api" / "static" / "admin.html"

HASH_MARKER_RE = re.compile(r"<!--\s*web-src-sha256:([0-9a-f]{64})\s*-->")

TRACKED_WEB_FILES = (
    "index.html",
    "package.json",
    "tsconfig.json",
    "tsconfig.app.json",
    "tsconfig.node.json",
    "vite.config.ts",
    "components.json",
)


def compute_web_hash() -> str:
    h = hashlib.sha256()
    paths: list[Path] = []
    for name in TRACKED_WEB_FILES:
        p = WEB_DIR / name
        if p.is_file():
            paths.append(p)
    src_dir = WEB_DIR / "src"
    if src_dir.is_dir():
        for p in sorted(src_dir.rglob("*")):
            if p.is_file():
                paths.append(p)
    skill_md = ROOT / "skills" / "muse2api" / "SKILL.md"
    if skill_md.is_file():
        paths.append(skill_md)

    for p in sorted(paths, key=lambda x: x.relative_to(ROOT).as_posix()):
        rel = p.relative_to(ROOT).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _npm_bin() -> str:
    cmd = "npm.cmd" if os.name == "nt" else "npm"
    found = shutil.which(cmd)
    if not found:
        raise RuntimeError("npm is required to build web/ admin UI")
    return found


def build_html() -> str:
    npm = _npm_bin()
    if not (WEB_DIR / "node_modules").is_dir():
        subprocess.run([npm, "ci"], cwd=str(WEB_DIR), check=True)
    subprocess.run([npm, "run", "build"], cwd=str(WEB_DIR), check=True)
    if not DIST_HTML.is_file():
        raise FileNotFoundError(f"Expected Vite singlefile output missing: {DIST_HTML}")
    raw = DIST_HTML.read_text(encoding="utf-8").rstrip("\n")
    digest = compute_web_hash()
    return f"{raw}\n<!-- web-src-sha256:{digest} -->\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build single-file admin.html from web/")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify admin.html matches web/ sources without running Vite",
    )
    args = parser.parse_args()

    expected_hash = compute_web_hash()
    if args.check:
        if not OUTPUT.is_file():
            print("admin.html is missing. Run: python3 tools/build_admin.py", file=sys.stderr)
            return 1
        current = OUTPUT.read_text(encoding="utf-8")
        m = HASH_MARKER_RE.search(current)
        if not m or m.group(1) != expected_hash:
            print("admin.html is out of date. Run: python3 tools/build_admin.py", file=sys.stderr)
            return 1
        print("OK: admin.html is up to date.")
        return 0

    rendered = build_html()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(rendered, encoding="utf-8")
    print(f"Built {OUTPUT.relative_to(ROOT)} ({len(rendered.encode('utf-8'))} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

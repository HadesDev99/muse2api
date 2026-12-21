#!/usr/bin/env python3
"""Generate Tauri v2 latest.json updater manifest from signed release artifacts.

Usage:
  python3 tools/build_updater_manifest.py \
    --version 2.0.1 \
    --repo HadesDev99/muse2api \
    --tag v2.0.1 \
    --artifacts-dir ./release-assets \
    --output ./release-assets/latest.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from urllib.parse import quote


def detect_platform(filename: str) -> str | None:
    lower = filename.lower()
    if lower.endswith(".app.tar.gz"):
        if "x64" in lower or "x86_64" in lower or "intel" in lower:
            return "darwin-x86_64"
        return "darwin-aarch64"
    if lower.endswith(".nsis.zip") or lower.endswith("-setup.exe") or lower.endswith("_x64-setup.exe"):
        if "arm64" in lower or "aarch64" in lower:
            return "windows-aarch64"
        return "windows-x86_64"
    if lower.endswith(".msi.zip") or lower.endswith(".msi"):
        if "arm64" in lower or "aarch64" in lower:
            return "windows-aarch64"
        return "windows-x86_64"
    return None


def build_manifest(
    version: str,
    repo: str,
    tag: str,
    artifacts_dir: Path,
    notes: str = "",
) -> dict:
    platforms: dict[str, dict[str, str]] = {}
    for sig_path in sorted(artifacts_dir.rglob("*.sig")):
        bundle_name = sig_path.name[:-4]
        bundle_path = sig_path.with_name(bundle_name)
        if not bundle_path.is_file():
            continue
        platform_key = detect_platform(bundle_name)
        if not platform_key:
            continue
        # Prefer NSIS installer over MSI when both exist for Windows
        if platform_key in platforms and bundle_name.lower().endswith(".msi"):
            continue
        signature = sig_path.read_text(encoding="utf-8").strip()
        if not signature:
            continue
        url = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{quote(bundle_name, safe='')}"
        platforms[platform_key] = {
            "signature": signature,
            "url": url,
        }

    return {
        "version": version.lstrip("v"),
        "notes": notes or f"Muse2API {tag}",
        "pub_date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build Tauri v2 updater latest.json")
    parser.add_argument("--version", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--artifacts-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--notes", default="")
    args = parser.parse_args()

    manifest = build_manifest(
        version=args.version,
        repo=args.repo,
        tag=args.tag,
        artifacts_dir=args.artifacts_dir,
        notes=args.notes,
    )
    if not manifest["platforms"]:
        raise SystemExit("No signed updater artifacts (.sig) found to build latest.json")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {args.output} with platforms: {', '.join(sorted(manifest['platforms']))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

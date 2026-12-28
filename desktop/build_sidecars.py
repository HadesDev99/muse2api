#!/usr/bin/env python3
"""Build all desktop sidecars for Muse2API (Rust worker, wiremux, PyInstaller backend).

Works on both macOS and Windows (locally or in GitHub Actions):
  python3 desktop/build_sidecars.py
  python3 desktop/build_sidecars.py --target x86_64-apple-darwin
  python3 desktop/build_sidecars.py --skip-rust --skip-wiremux
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import os
import platform
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP_DIR = ROOT / "desktop"
TAURI_DIR = DESKTOP_DIR / "src-tauri"
BINARIES_DIR = TAURI_DIR / "binaries"
RESOURCES_SERVER_DIR = TAURI_DIR / "resources" / "server"
ICONS_DIR = TAURI_DIR / "icons"
BUILD_TMP_DIR = DESKTOP_DIR / ".build"

WIREMUX_REPO = os.environ.get("MUSE2API_WIREMUX_REPO", "https://github.com/HadesDev99/wiremux.git")
WIREMUX_REF = os.environ.get("MUSE2API_WIREMUX_REF", "v2.0.2")
WIREMUX_RELEASE_ASSETS = {
    "x86_64-pc-windows-msvc": "wiremux-windows-x86_64.exe",
    "aarch64-apple-darwin": "wiremux-macos-arm64",
    "x86_64-apple-darwin": "wiremux-macos-x86_64",
    "x86_64-unknown-linux-gnu": "wiremux-linux-x86_64",
    "aarch64-unknown-linux-gnu": "wiremux-linux-aarch64",
}


def run(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    print(f"[build] $ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, check=True)


def detect_rust_target() -> str:
    out = subprocess.check_output(["rustc", "-vV"], text=True)
    for line in out.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError("Could not detect Rust host target triple via rustc -vV")


def is_windows_target(target: str) -> bool:
    return "windows" in target.lower()


def chmod_exec(path: Path) -> None:
    if os.name != "nt":
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def build_rust_worker(target: str, explicit_target: bool) -> Path:
    rust_dir = ROOT / "rust-worker"
    cmd = ["cargo", "build", "--release"]
    if explicit_target:
        cmd.extend(["--target", target])
    run(cmd, cwd=rust_dir)

    ext = ".exe" if is_windows_target(target) else ""
    src = (
        rust_dir / "target" / target / "release" / f"muse-noise-worker{ext}"
        if explicit_target
        else rust_dir / "target" / "release" / f"muse-noise-worker{ext}"
    )
    if not src.is_file():
        raise FileNotFoundError(f"Compiled Rust worker not found: {src}")

    BINARIES_DIR.mkdir(parents=True, exist_ok=True)
    dst = BINARIES_DIR / f"muse-noise-worker-{target}{ext}"
    shutil.copy2(src, dst)
    chmod_exec(dst)
    print(f"[build] Ready: {dst} ({dst.stat().st_size:,} bytes)", flush=True)
    return dst


def _resolve_local_wiremux_dir() -> Path | None:
    override = os.environ.get("MUSE2API_WIREMUX_SRC", "").strip()
    if override:
        p = Path(override).expanduser().resolve()
        if (p / "Cargo.toml").is_file():
            return p
    sibling = ROOT.parent / "wiremux"
    if (sibling / "Cargo.toml").is_file():
        return sibling
    return None


def _parse_sha256sums(text: str) -> dict[str, str]:
    sums: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and len(parts[0]) == 64:
            sums[parts[-1].lstrip("*")] = parts[0].lower()
    return sums


def _try_download_prebuilt_wiremux(target: str, dst: Path) -> Path | None:
    if os.environ.get("MUSE2API_WIREMUX_PREBUILT", "1").strip().lower() in ("0", "false", "no"):
        return None
    asset_name = WIREMUX_RELEASE_ASSETS.get(target)
    if not asset_name or not WIREMUX_REPO.startswith("https://github.com/"):
        return None

    repo_base = WIREMUX_REPO[:-4] if WIREMUX_REPO.endswith(".git") else WIREMUX_REPO
    base_url = f"{repo_base.rstrip('/')}/releases/download/{WIREMUX_REF}"
    headers = {"User-Agent": "muse2api-build-sidecars"}
    try:
        req_sums = urllib.request.Request(f"{base_url}/SHA256SUMS", headers=headers)
        with urllib.request.urlopen(req_sums, timeout=20) as resp:
            expected_sha = _parse_sha256sums(resp.read().decode("utf-8")).get(asset_name)
        if not expected_sha:
            raise ValueError(f"{asset_name} missing from SHA256SUMS")

        req_bin = urllib.request.Request(f"{base_url}/{asset_name}", headers=headers)
        with urllib.request.urlopen(req_bin, timeout=60) as resp:
            payload = resp.read()
        actual_sha = hashlib.sha256(payload).hexdigest().lower()
        if actual_sha != expected_sha:
            raise ValueError(f"SHA-256 mismatch for {asset_name}: got {actual_sha}, expected {expected_sha}")

        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.with_suffix(dst.suffix + ".part")
        tmp_dst.write_bytes(payload)
        os.replace(tmp_dst, dst)
        chmod_exec(dst)
        print(f"[build] Downloaded prebuilt wiremux ({WIREMUX_REF}, sha256 verified): {dst} ({len(payload):,} bytes)", flush=True)
        return dst
    except Exception as exc:
        print(f"[build] Prebuilt wiremux unavailable ({exc}); falling back to source build.", flush=True)
        return None


def build_wiremux(target: str, explicit_target: bool) -> Path:
    ext = ".exe" if is_windows_target(target) else ""
    BINARIES_DIR.mkdir(parents=True, exist_ok=True)
    dst = BINARIES_DIR / f"wiremux-{target}{ext}"
    local_dir = _resolve_local_wiremux_dir()

    def _compile_and_copy(src_dir: Path) -> Path:
        cmd = ["cargo", "build", "--release", "--locked", "--bin", "wiremux"]
        if explicit_target:
            cmd.extend(["--target", target])
        run(cmd, cwd=src_dir)
        built = (
            src_dir / "target" / target / "release" / f"wiremux{ext}"
            if explicit_target
            else src_dir / "target" / "release" / f"wiremux{ext}"
        )
        if not built.is_file():
            raise FileNotFoundError(f"Compiled wiremux binary not found: {built}")
        shutil.copy2(built, dst)
        chmod_exec(dst)
        print(f"[build] Ready: {dst} ({dst.stat().st_size:,} bytes)", flush=True)
        return dst

    if local_dir is not None:
        return _compile_and_copy(local_dir)

    prebuilt = _try_download_prebuilt_wiremux(target, dst)
    if prebuilt is not None:
        return prebuilt

    with tempfile.TemporaryDirectory(prefix="muse2api-wiremux-") as tmp:
        clone_dir = Path(tmp) / "wiremux"
        run(["git", "clone", "--depth", "1", "--branch", WIREMUX_REF, WIREMUX_REPO, str(clone_dir)])
        return _compile_and_copy(clone_dir)


def build_python_server(python_bin: str) -> Path:
    static_dir = ROOT / "src" / "muse2api" / "static"
    required_assets = (
        static_dir / "admin.html",
        static_dir / "guided_login.html",
        ROOT / "version.json",
    )
    for asset in required_assets:
        if not asset.is_file():
            raise FileNotFoundError(f"Required backend asset missing: {asset}")

    work_dir = BUILD_TMP_DIR / "pyinstaller-work"
    dist_dir = BUILD_TMP_DIR / "pyinstaller-dist"
    spec_dir = BUILD_TMP_DIR / "pyinstaller-spec"
    for d in (work_dir, dist_dir, spec_dir):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    sep = ";" if os.name == "nt" else ":"
    cmd = [
        python_bin,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "muse2api-server",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(spec_dir),
        "--paths",
        str(ROOT / "src"),
        "--add-data",
        f"{static_dir / 'admin.html'}{sep}muse2api/static",
        "--add-data",
        f"{static_dir / 'guided_login.html'}{sep}muse2api/static",
        "--add-data",
        f"{ROOT / 'version.json'}{sep}.",
        "--collect-all",
        "curl_cffi",
        "--collect-all",
        "certifi",
        "--hidden-import",
        "_cffi_backend",
        "--hidden-import",
        "uvicorn.logging",
        "--hidden-import",
        "uvicorn.loops.auto",
        "--hidden-import",
        "uvicorn.loops.asyncio",
        "--hidden-import",
        "uvicorn.protocols.http.auto",
        "--hidden-import",
        "uvicorn.protocols.http.h11_impl",
        "--hidden-import",
        "uvicorn.protocols.websockets.auto",
        "--hidden-import",
        "uvicorn.protocols.websockets.websockets_impl",
        "--hidden-import",
        "uvicorn.protocols.websockets.wsproto_impl",
        "--hidden-import",
        "uvicorn.lifespan.on",
        "--hidden-import",
        "uvicorn.lifespan.off",
        "--hidden-import",
        "multipart",
        "--hidden-import",
        "python_multipart",
        "--exclude-module",
        "tkinter",
        "--exclude-module",
        "pytest",
        str(DESKTOP_DIR / "backend_entry.py"),
    ]
    run(cmd, cwd=ROOT)

    built_dir = dist_dir / "muse2api-server"
    if not built_dir.is_dir():
        raise FileNotFoundError(f"PyInstaller output directory missing: {built_dir}")

    if RESOURCES_SERVER_DIR.exists():
        shutil.rmtree(RESOURCES_SERVER_DIR)
    RESOURCES_SERVER_DIR.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(built_dir, RESOURCES_SERVER_DIR, symlinks=True)

    exe_name = "muse2api-server.exe" if os.name == "nt" else "muse2api-server"
    server_exe = RESOURCES_SERVER_DIR / exe_name
    if not server_exe.is_file():
        raise FileNotFoundError(f"Packaged server binary missing: {server_exe}")
    chmod_exec(server_exe)
    print(f"[build] Ready: {RESOURCES_SERVER_DIR}", flush=True)
    return server_exe


def _write_png(path: Path, size: int, pixels: bytes) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)
        raw.extend(pixels[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), level=9))
        + chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def render_master_icon_png(dest: Path, size: int = 1024) -> None:
    """Render a crisp rounded-square Muse2API app icon PNG using stdlib only."""
    buf = bytearray(size * size * 4)
    radius = size * 0.22
    pad = size * 0.05
    inner_min = pad
    inner_max = size - pad

    # Simple geometric M emblem coordinates in normalized [0, 1] box
    def in_m_glyph(nx: float, ny: float) -> bool:
        if ny < 0.27 or ny > 0.75 or nx < 0.22 or nx > 0.78:
            return False
        # Left vertical stem
        if 0.22 <= nx <= 0.325:
            return True
        # Right vertical stem
        if 0.675 <= nx <= 0.78:
            return True
        # Left diagonal into center V
        if 0.29 <= nx <= 0.50:
            t = (nx - 0.29) / (0.50 - 0.29)
            cy = 0.27 + t * (0.59 - 0.27)
            if abs(ny - cy) <= 0.062:
                return True
        # Right diagonal out of center V
        if 0.50 <= nx <= 0.71:
            t = (nx - 0.50) / (0.71 - 0.50)
            cy = 0.59 - t * (0.59 - 0.27)
            if abs(ny - cy) <= 0.062:
                return True
        return False

    for y in range(size):
        ny = (y + 0.5) / size
        row_off = y * size * 4
        for x in range(size):
            nx = (x + 0.5) / size
            # Signed distance to rounded rectangle
            cx = min(max(x + 0.5, inner_min + radius), inner_max - radius)
            cy = min(max(y + 0.5, inner_min + radius), inner_max - radius)
            dx = (x + 0.5) - cx
            dy = (y + 0.5) - cy
            dist = (dx * dx + dy * dy) ** 0.5 - radius
            if dist > 1.0:
                continue
            alpha = 255 if dist <= -0.5 else int(max(0.0, min(1.0, 0.5 - dist)) * 255)

            # Deep navy to cyan/indigo diagonal gradient
            g = (nx * 0.6 + ny * 0.4)
            r = int(14 + g * 46)
            gr = int(32 + g * 128)
            b = int(76 + g * 158)

            # Subtle inner highlight ring
            if -size * 0.018 < dist < 0.0:
                r = min(255, r + 35)
                gr = min(255, gr + 45)
                b = min(255, b + 55)

            if in_m_glyph(nx, ny):
                r, gr, b = 248, 252, 255

            idx = row_off + x * 4
            buf[idx] = r
            buf[idx + 1] = gr
            buf[idx + 2] = b
            buf[idx + 3] = alpha

    _write_png(dest, size, bytes(buf))
    print(f"[build] Generated master icon: {dest}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build sidecars for Muse2API Desktop")
    parser.add_argument("--target", default="", help="Rust target triple override")
    parser.add_argument("--python", default=sys.executable, help="Python interpreter with PyInstaller installed")
    parser.add_argument("--skip-rust", action="store_true", help="Skip building muse-noise-worker")
    parser.add_argument("--skip-wiremux", "--skip-wireproxy", dest="skip_wiremux", action="store_true", help="Skip building wiremux")
    parser.add_argument("--skip-python", action="store_true", help="Skip PyInstaller backend bundle")
    parser.add_argument("--gen-master-icon", action="store_true", help="Only render desktop/src-tauri/icons/app-icon.png")
    args = parser.parse_args()

    if args.gen_master_icon:
        render_master_icon_png(ICONS_DIR / "app-icon.png")
        return 0

    explicit_target = bool(args.target.strip())
    target = args.target.strip() or detect_rust_target()
    print(f"[build] Host={platform.system()}/{platform.machine()} Target={target}", flush=True)
    BINARIES_DIR.mkdir(parents=True, exist_ok=True)

    tasks: list[tuple[str, object]] = []
    if not args.skip_rust:
        tasks.append(("rust-worker", lambda: build_rust_worker(target, explicit_target)))
    if not args.skip_wiremux:
        tasks.append(("wiremux", lambda: build_wiremux(target, explicit_target)))
    if not args.skip_python:
        tasks.append(("python-server", lambda: build_python_server(args.python)))

    if len(tasks) <= 1:
        for _, fn in tasks:
            fn()
    else:
        with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
            futs = {pool.submit(fn): name for name, fn in tasks}
            for fut in as_completed(futs):
                fut.result()

    print("[build] All requested sidecars are ready.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

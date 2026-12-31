#!/usr/bin/env python3
"""Standardized PR-first release workflow for Muse2API (version sync, QA gate, release PR, local macOS + CI Windows, GitHub Release).

Usage:
  python3 tools/release.py bump patch    # Bug fixes / UI polish (X.Y.Z -> X.Y.Z+1)
  python3 tools/release.py bump minor    # Backward-compatible features (X.Y.Z -> X.Y+1.0)
  python3 tools/release.py bump major    # Breaking data/API/architecture changes (X.Y.Z -> X+1.0.0)
  python3 tools/release.py bump 2.1.0    # Or pass an explicit X.Y.Z version
  python3 tools/release.py check --version 2.1.0
  python3 tools/release.py pr 2.1.0
  python3 tools/release.py publish 2.1.0
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = "HadesDev99/muse2api"
DEFAULT_SIGNING_KEY = Path.home() / ".config" / "muse2api" / "tauri-updater.key"
MAC_TARGET = "aarch64-apple-darwin"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
FORBIDDEN_PUNCT_RE = re.compile(r"[\u00b7\u2014\u2013]| - ")
DOC_FORBIDDEN_CHAR_RE = re.compile(r"[\u00b7\u2014\u2013]")
DOC_SYNC_FILES = (
    "README.md",
    "README_EN.md",
    "skills/muse2api/SKILL.md",
    "desktop/README.md",
    "CONTRIBUTING.md",
    "docs/GENERATION_QUEUE.md",
    "docs/VERSION_REPORTING.md",
)
README_BADGE_RE = re.compile(r"(badge/Version-)(\d+\.\d+\.\d+)(-brightgreen)")
README_ALT_RE = re.compile(r'(alt="Version )(\d+\.\d+\.\d+)(")')
README_HEADING_RE = re.compile(r"(## Tính năng nổi bật \(v)(\d+\.\d+\.\d+)(\))")
README_EN_HEADING_RE = re.compile(r"(## Key Features \(v)(\d+\.\d+\.\d+)(\))")
ENV_HEADER_RE = re.compile(r"(# Mẫu cấu hình biến môi trường MUSE2API v)(\d+\.\d+\.\d+)")
FEATURE_CODE_PREFIXES = (
    "src/muse2api/app.py",
    "src/muse2api/config.py",
    "src/muse2api/mcp_server.py",
    "src/muse2api/store.py",
    "web/src/components/tabs/",
    "rust-worker/src/",
)
CJK_RE = re.compile(r"[\u3400-\u9fff]")

VERSION_JSON = ROOT / "version.json"
PYPROJECT_TOML = ROOT / "pyproject.toml"
WEB_PKG_JSON = ROOT / "web" / "package.json"
RUST_CARGO_TOML = ROOT / "rust-worker" / "Cargo.toml"
TAURI_CONF_JSON = ROOT / "desktop" / "src-tauri" / "tauri.conf.json"
TAURI_CARGO_TOML = ROOT / "desktop" / "src-tauri" / "Cargo.toml"
BUILD_VENV_DIR = ROOT / "desktop" / ".build" / "venv"

RELEASE_PYTHON_TESTS = (
    "test_cross_platform_packaging.py",
    "test_audit_fixes.py",
    "test_version_reporting.py",
    "test_store_durability.py",
    "test_store_scale.py",
    "test_quota_localization.py",
    "test_quota_http_and_messages.py",
    "test_quota_account_binding.py",
    "test_session_health.py",
    "test_account_block_detection.py",
    "test_onetap_renewal.py",
    "test_keepalive_scheduling.py",
    "test_video_rolling_cooldown.py",
    "test_timeout_failover.py",
    "test_auth_failover_and_pool_health.py",
    "test_browser_header_consistency.py",
    "test_busy_retry.py",
    "test_refusal_rotation.py",
    "test_proxy_pool.py",
    "test_vpn_providers.py",
    "test_guided_login.py",
    "test_proxy_resilience.py",
    "test_high_concurrency_scaling.py",
    "test_10k_concurrency.py",
    "test_tunnel.py",
    "test_reset_vm.py",
    "test_admin_password_auth.py",
    "test_backup_restore.py",
    "test_recover_admin_script.py",
    "test_auto_import.py",
    "test_thread_cache.py",
    "test_multimodal_chat_files.py",
    "test_mcp_server.py",
    "test_agent_compat.py",
    "test_runtime_settings.py",
    "test_admin_tasks_pagination.py",
    "test_release_integration.py",
    "test_release_tooling.py",
)


def run(
    cmd: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    print(f"[release] $ {' '.join(cmd)}", flush=True)
    return subprocess.run(
        cmd,
        cwd=str(cwd or ROOT),
        env=env,
        check=True,
        text=True,
        capture_output=capture,
    )


def _read_toml_version(path: Path, section: str = "[package]") -> str:
    in_sec = False
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_sec = stripped == section
            continue
        if in_sec:
            m = re.match(r'^version\s*=\s*"([^"]+)"', stripped)
            if m:
                return m.group(1)
    raise ValueError(f"Could not find {section} version in {path}")


def _write_toml_version(path: Path, version: str, section: str = "[package]") -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_sec = False
    replaced = False
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_sec = stripped == section
        elif in_sec and not replaced and re.match(r'^version\s*=\s*"[^"]+"', stripped):
            line = re.sub(r'^(version\s*=\s*")[^"]+(")', rf"\g<1>{version}\g<2>", line, count=1)
            replaced = True
        out.append(line)
    if not replaced:
        raise ValueError(f"Could not update {section} version in {path}")
    path.write_text("".join(out), encoding="utf-8")


def read_versions(root: Path = ROOT) -> dict[str, str]:
    return {
        "version.json": json.loads((root / "version.json").read_text(encoding="utf-8"))["version"],
        "pyproject.toml": _read_toml_version(root / "pyproject.toml", "[project]"),
        "web/package.json": json.loads((root / "web" / "package.json").read_text(encoding="utf-8"))["version"],
        "rust-worker/Cargo.toml": _read_toml_version(root / "rust-worker" / "Cargo.toml", "[package]"),
        "desktop/src-tauri/tauri.conf.json": json.loads(
            (root / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
        )["version"],
        "desktop/src-tauri/Cargo.toml": _read_toml_version(root / "desktop" / "src-tauri" / "Cargo.toml", "[package]"),
    }


def check_versions(expected: str | None = None, root: Path = ROOT) -> str:
    versions = read_versions(root)
    unique = set(versions.values())
    if len(unique) != 1:
        detail = ", ".join(f"{k}={v}" for k, v in versions.items())
        raise SystemExit(f"Version mismatch across project files: {detail}")
    current = next(iter(unique))
    if not SEMVER_RE.match(current):
        raise SystemExit(f"Invalid version format (expected X.Y.Z): {current}")
    if expected and current != expected:
        raise SystemExit(f"Expected version {expected}, found {current}")
    return current


def check_version_highlights(version: str, root: Path = ROOT) -> None:
    data = json.loads((root / "version.json").read_text(encoding="utf-8"))
    for key in ("highlights", "highlights_en", "highlights_vi"):
        items = data.get(key)
        if not isinstance(items, list) or not items:
            raise SystemExit(f"version.json missing non-empty list: {key}")
        first = str(items[0])
        if not first.startswith(version):
            raise SystemExit(f"version.json {key}[0] must start with '{version}', got: {first[:40]}")
        if FORBIDDEN_PUNCT_RE.search(first):
            raise SystemExit(f"version.json {key}[0] contains forbidden middot or dash punctuation")
        for item in items:
            if CJK_RE.search(str(item)):
                raise SystemExit(f"version.json {key} must not contain Chinese characters")


def resolve_bump_target(spec: str, root: Path = ROOT) -> str:
    """Resolve 'patch' | 'minor' | 'major' or an explicit X.Y.Z version string."""
    raw = spec.strip().lower()
    if raw in ("patch", "minor", "major"):
        current = check_versions(root=root)
        major, minor, patch = (int(part) for part in current.split("."))
        if raw == "patch":
            return f"{major}.{minor}.{patch + 1}"
        if raw == "minor":
            return f"{major}.{minor + 1}.0"
        return f"{major + 1}.0.0"
    clean = spec.strip().lstrip("vV")
    if not SEMVER_RE.match(clean):
        raise SystemExit(
            f"Invalid version '{spec}', expected patch, minor, major, or X.Y.Z (for example 2.1.0)"
        )
    return clean


def sync_doc_versions(version: str, root: Path = ROOT) -> list[str]:
    """Keep version markers in README.md, README_EN.md, and .env.example aligned with bumped version."""
    updated: list[str] = []
    for rel, heading_re in (("README.md", README_HEADING_RE), ("README_EN.md", README_EN_HEADING_RE)):
        readme = root / rel
        if readme.is_file():
            orig = readme.read_text(encoding="utf-8")
            txt = README_BADGE_RE.sub(rf"\g<1>{version}\g<3>", orig, count=1)
            txt = README_ALT_RE.sub(rf"\g<1>{version}\g<3>", txt, count=1)
            txt = heading_re.sub(rf"\g<1>{version}\g<3>", txt, count=1)
            if txt != orig:
                readme.write_text(txt, encoding="utf-8")
                updated.append(rel)
    env_ex = root / ".env.example"
    if env_ex.is_file():
        orig = env_ex.read_text(encoding="utf-8")
        txt = ENV_HEADER_RE.sub(rf"\g<1>{version}", orig, count=1)
        if txt != orig:
            env_ex.write_text(txt, encoding="utf-8")
            updated.append(".env.example")
    return updated


def check_docs_sync(version: str, root: Path = ROOT) -> None:
    """Verify docs version markers stay synced and free of CJK or forbidden punctuation."""
    for rel, heading_re in (("README.md", README_HEADING_RE), ("README_EN.md", README_EN_HEADING_RE)):
        readme = root / rel
        if readme.is_file():
            txt = readme.read_text(encoding="utf-8")
            for label, pat in (
                (f"{rel} badge", README_BADGE_RE),
                (f"{rel} badge alt", README_ALT_RE),
                (f"{rel} feature heading", heading_re),
            ):
                m = pat.search(txt)
                if m and m.group(2) != version:
                    raise SystemExit(
                        f"{label} version mismatch: found {m.group(2)}, expected {version} "
                        f"(run tools/release.py bump or sync {rel})"
                    )
    env_ex = root / ".env.example"
    if env_ex.is_file():
        m = ENV_HEADER_RE.search(env_ex.read_text(encoding="utf-8"))
        if m and m.group(2) != version:
            raise SystemExit(
                f".env.example header version mismatch: found {m.group(2)}, expected {version}"
            )
    skill = root / "skills" / "muse2api" / "SKILL.md"
    if (root / "skills" / "muse2api").is_dir() and (not skill.is_file() or not skill.read_text(encoding="utf-8").strip()):
        raise SystemExit("skills/muse2api/SKILL.md is missing or empty")

    for rel in DOC_SYNC_FILES:
        p = root / rel
        if not p.is_file():
            continue
        in_fence = False
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            if CJK_RE.search(line):
                raise SystemExit(f"{rel}:{lineno} contains Chinese characters")
            if DOC_FORBIDDEN_CHAR_RE.search(line):
                raise SystemExit(f"{rel}:{lineno} contains forbidden middot or dash punctuation")
            # Strip leading Markdown list marker before checking for spaced prose dash separators.
            body = re.sub(r"^\s*[-*]\s+", "", line)
            if " - " in body:
                raise SystemExit(f"{rel}:{lineno} contains forbidden spaced dash separator")


def _readme_has_non_version_changes(diff_text: str) -> bool:
    for line in diff_text.splitlines():
        if not line or line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if line[0] not in ("+", "-"):
            continue
        content = line[1:]
        if (
            README_BADGE_RE.search(content)
            or README_ALT_RE.search(content)
            or README_HEADING_RE.search(content)
            or README_EN_HEADING_RE.search(content)
        ):
            continue
        if content.strip():
            return True
    return False


def check_release_docs_coverage(
    changed_files: list[str],
    version: str,
    *,
    readme_content_changed: bool = False,
    skip_gate: bool = False,
) -> None:
    """Require doc/skill updates on minor/major feature releases; remind on patch releases."""
    feature_changes = [
        f for f in changed_files
        if any(f == pref or f.startswith(pref) for pref in FEATURE_CODE_PREFIXES)
    ]
    if not feature_changes:
        return
    substantive_docs = [
        f for f in changed_files
        if f in ("skills/muse2api/SKILL.md", "desktop/README.md", "CONTRIBUTING.md")
        or f.startswith("docs/")
    ]
    if readme_content_changed:
        substantive_docs.append("README.md")
    if substantive_docs:
        return

    is_minor_or_major = version.endswith(".0")
    msg = (
        f"Release {version} changes core code ({', '.join(feature_changes[:4])}) "
        "without updating README.md content, skills/muse2api/SKILL.md, or docs/. "
        "Review and sync docs + SKILL.md (and rebuild admin.html if SKILL.md changes), "
        "or pass --skip-docs-gate if docs need no update."
    )
    if is_minor_or_major and not skip_gate:
        raise SystemExit(msg)
    print(f"[release] Reminder: {msg}", flush=True)


def bump_versions(version: str, root: Path = ROOT, rebuild_admin: bool = True) -> str:
    version = resolve_bump_target(version, root=root)

    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    v_path = root / "version.json"
    v_data = json.loads(v_path.read_text(encoding="utf-8"))
    v_data["version"] = version
    v_data["updated_at"] = today
    v_path.write_text(json.dumps(v_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    pkg_path = root / "web" / "package.json"
    pkg_data = json.loads(pkg_path.read_text(encoding="utf-8"))
    pkg_data["version"] = version
    pkg_path.write_text(json.dumps(pkg_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    tc_path = root / "desktop" / "src-tauri" / "tauri.conf.json"
    tc_data = json.loads(tc_path.read_text(encoding="utf-8"))
    tc_data["version"] = version
    tc_path.write_text(json.dumps(tc_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    _write_toml_version(root / "pyproject.toml", version, "[project]")
    _write_toml_version(root / "rust-worker" / "Cargo.toml", version, "[package]")
    _write_toml_version(root / "desktop" / "src-tauri" / "Cargo.toml", version, "[package]")
    doc_updates = sync_doc_versions(version, root=root)

    cargo = shutil.which("cargo")
    if cargo and rebuild_admin:
        for crate_dir in (root / "rust-worker", root / "desktop" / "src-tauri"):
            if (crate_dir / "Cargo.lock").is_file():
                subprocess.run(
                    [cargo, "metadata", "--format-version", "1"],
                    cwd=str(crate_dir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )

    extra_docs = f" + {', '.join(doc_updates)}" if doc_updates else ""
    print(f"[release] Synced all 6 version files{extra_docs} to {version} (updated_at={today})", flush=True)
    if rebuild_admin:
        run([sys.executable, str(root / "tools" / "build_admin.py")], cwd=root)

    first_vi = (v_data.get("highlights_vi") or [""])[0]
    if not str(first_vi).startswith(version):
        print(
            f"[release] Reminder: add {version} entries to version.json (highlights, highlights_en, highlights_vi) before publishing.",
            flush=True,
        )
    return version


def ensure_build_python() -> Path:
    """Ensure a cached Python 3.11 venv with requirements.txt + PyInstaller exists for builds and tests."""
    py_exe = BUILD_VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    stamp_file = BUILD_VENV_DIR / ".req-sha256"
    req_hash = hashlib.sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()

    if py_exe.is_file() and stamp_file.is_file() and stamp_file.read_text(encoding="utf-8").strip() == req_hash:
        return py_exe

    BUILD_VENV_DIR.parent.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    if uv:
        run([uv, "venv", "--python", "3.11", "--clear", str(BUILD_VENV_DIR)])
        run([uv, "pip", "install", "--python", str(py_exe), "-r", str(ROOT / "requirements.txt"), "pyinstaller"])
    else:
        run([sys.executable, "-m", "venv", "--clear", str(BUILD_VENV_DIR)])
        run([str(py_exe), "-m", "pip", "install", "--upgrade", "pip"])
        run([str(py_exe), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt"), "pyinstaller"])

    stamp_file.write_text(req_hash + "\n", encoding="utf-8")
    return py_exe


def check_no_tracked_secrets(root: Path = ROOT) -> None:
    tracked = subprocess.check_output(["git", "ls-files"], cwd=str(root), text=True).splitlines()
    bad = [
        p for p in tracked
        if p.endswith((".accounts.backup.json", ".db", ".db-wal", ".db-shm", ".key", ".pem"))
        or Path(p).name in (".env", "accounts.json", "proxies.json", "proxy-settings.json", "vpn-accounts.json", "runtime-settings.json", "admin_auth.json", "tunnel.json", "credentials.json")
        or p.startswith(("data/tunnel-cf/", "data/bin/", "data/vpn-profiles/", "data/ref_spool/"))
    ]
    if bad:
        raise SystemExit(f"Refusing release: sensitive runtime files tracked in git: {', '.join(bad)}")


def _run_parallel_checks(
    tasks: list[tuple[str, list[str], Path | None, dict[str, str] | None]],
    max_workers: int,
) -> None:
    def _exec(task: tuple[str, list[str], Path | None, dict[str, str] | None]) -> tuple[str, list[str], float, int, str, str]:
        label, cmd, cwd, env = task
        t0 = time.monotonic()
        proc = subprocess.run(
            cmd,
            cwd=str(cwd or ROOT),
            env=env,
            text=True,
            capture_output=True,
        )
        return label, cmd, time.monotonic() - t0, proc.returncode, proc.stdout, proc.stderr

    failures: list[tuple[str, list[str], int, str, str]] = []
    with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        futs = [pool.submit(_exec, t) for t in tasks]
        for fut in as_completed(futs):
            label, cmd, elapsed, rc, out, err = fut.result()
            if rc == 0:
                print(f"[release] PASS {label} ({elapsed:.1f}s)", flush=True)
            else:
                print(f"[release] FAIL {label} (exit {rc}, {elapsed:.1f}s)", flush=True)
                failures.append((label, cmd, rc, out, err))
    if failures:
        for label, cmd, rc, out, err in failures:
            print(f"\n=== FAILED: {label} (exit {rc}) ===", file=sys.stderr)
            print(f"$ {' '.join(cmd)}", file=sys.stderr)
            if out.strip():
                print(out.rstrip(), file=sys.stderr)
            if err.strip():
                print(err.rstrip(), file=sys.stderr)
        raise SystemExit(f"Release QA failed ({len(failures)} check(s) failed)")


def run_checks(
    expected_version: str | None = None,
    skip_layout: bool = False,
    use_current_python: bool = False,
) -> str:
    check_no_tracked_secrets()
    version = check_versions(expected_version)
    check_version_highlights(version)
    check_docs_sync(version)
    print(f"[release] Version files, highlights, and docs verified for {version}", flush=True)

    run([sys.executable, "tools/build_admin.py", "--check"])

    py_bin = Path(sys.executable) if use_current_python else ensure_build_python()
    base_env = os.environ.copy()
    base_env["PYTHONPATH"] = f"{ROOT / 'src'}{os.pathsep}{ROOT}{os.pathsep}{ROOT / 'tests'}"

    # Schedule longest tests first so the parallel pool avoids a tail bottleneck.
    slow_first = ("test_auto_import.py", "test_10k_concurrency.py")
    ordered_py = [n for n in slow_first if n in RELEASE_PYTHON_TESTS] + [
        n for n in RELEASE_PYTHON_TESTS if n not in slow_first
    ]
    tasks: list[tuple[str, list[str], Path | None, dict[str, str] | None]] = [
        (f"python:{ordered_py[0]}", [str(py_bin), str(ROOT / "tests" / ordered_py[0])], ROOT, base_env),
        ("cargo:rust-worker", ["cargo", "test"], ROOT / "rust-worker", None),
        *(
            (f"python:{name}", [str(py_bin), str(ROOT / "tests" / name)], ROOT, base_env)
            for name in ordered_py[1:]
        ),
        ("node:test_vi_localization.mjs", ["node", "tests/test_vi_localization.mjs"], ROOT, None),
        ("node:test_admin_api_error_messages.mjs", ["node", "tests/test_admin_api_error_messages.mjs"], ROOT, None),
        ("node:test_studio_poll.mjs", ["node", "tests/test_studio_poll.mjs"], ROOT, None),
    ]
    workers = min(4, max(2, os.cpu_count() or 2))
    print(f"[release] Running {len(tasks)} QA checks across {workers} workers...", flush=True)
    _run_parallel_checks(tasks, max_workers=workers)

    if not skip_layout:
        run([str(py_bin), str(ROOT / "tests" / "test_admin_layout.py")], env=base_env)

    print(f"[release] All release QA checks passed for {version}", flush=True)
    return version


def build_macos_local(version: str, signing_key_path: Path, staging_dir: Path) -> list[Path]:
    if sys.platform != "darwin":
        raise SystemExit("Local macOS build must run on macOS (pass --skip-mac on other OSes)")
    if not signing_key_path.is_file():
        raise SystemExit(f"Tauri updater signing key missing: {signing_key_path}")

    py_bin = ensure_build_python()
    run([str(py_bin), "desktop/build_sidecars.py", "--target", MAC_TARGET])

    tauri_env = os.environ.copy()
    tauri_env["TAURI_SIGNING_PRIVATE_KEY"] = signing_key_path.read_text(encoding="utf-8").strip()
    tauri_env.setdefault("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "")
    run(
        ["npx", "--yes", "@tauri-apps/cli@2", "build", "--target", MAC_TARGET],
        cwd=ROOT / "desktop" / "src-tauri",
        env=tauri_env,
    )

    bundle_root = ROOT / "desktop" / "src-tauri" / "target" / MAC_TARGET / "release" / "bundle"
    expected = [
        bundle_root / "dmg" / f"Muse2API_{version}_aarch64.dmg",
        bundle_root / "macos" / "Muse2API.app.tar.gz",
        bundle_root / "macos" / "Muse2API.app.tar.gz.sig",
    ]
    copied: list[Path] = []
    for src in expected:
        if not src.is_file():
            raise SystemExit(f"Expected macOS artifact missing: {src}")
        dst = staging_dir / src.name
        shutil.copy2(src, dst)
        copied.append(dst)
    print(f"[release] Staged macOS artifacts: {[p.name for p in copied]}", flush=True)
    return copied


def release_branch_name(version: str) -> str:
    clean = version.lstrip("v")
    if not SEMVER_RE.match(clean):
        raise SystemExit(f"Invalid version '{version}', expected X.Y.Z (for example 2.0.7)")
    return f"release/v{clean}"


def verify_main_synced(local_head: str, origin_main: str) -> None:
    if not origin_main or local_head != origin_main:
        raise SystemExit(
            f"Local main ({local_head[:8]}) does not match origin/main ({(origin_main or 'missing')[:8]}). "
            "Merge your release PR on GitHub and run 'git pull --ff-only origin main' before publishing."
        )


def verify_merged_release_pr(
    merged_prs: list[dict],
    version: str,
    head_sha: str,
) -> dict:
    branch = release_branch_name(version)
    for pr in merged_prs:
        if pr.get("headRefName") == branch:
            return pr
        merge_commit = pr.get("mergeCommit") or {}
        if isinstance(merge_commit, dict) and merge_commit.get("oid") == head_sha:
            return pr
    raise SystemExit(
        f"Refusing direct release: no merged PR found for '{branch}' or commit {head_sha[:8]} on main. "
        f"Run 'python3 tools/release.py pr {version}' and merge the PR first (or pass --allow-direct for emergencies)."
    )


def assert_clean_main_git(allow_direct: bool = False) -> str:
    dirty = run(["git", "status", "--porcelain"], capture=True).stdout.strip()
    if dirty:
        raise SystemExit(f"Git working tree is not clean. Commit or stash changes first:\n{dirty}")

    branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture=True).stdout.strip()
    if branch != "main":
        raise SystemExit(f"Expected branch 'main' for release, currently on '{branch}'")

    head_sha = run(["git", "rev-parse", "HEAD"], capture=True).stdout.strip()
    if not allow_direct:
        run(["git", "fetch", "origin", "main"])
        origin_main = run(["git", "rev-parse", "origin/main"], capture=True).stdout.strip()
        verify_main_synced(head_sha, origin_main)
    return head_sha


def assert_release_pr_merged(repo: str, version: str, head_sha: str) -> dict:
    raw = run(
        [
            "gh", "pr", "list",
            "-R", repo,
            "--state", "merged",
            "--base", "main",
            "--limit", "30",
            "--json", "number,url,headRefName,mergeCommit",
        ],
        capture=True,
    ).stdout
    merged_prs = json.loads(raw or "[]")
    pr = verify_merged_release_pr(merged_prs, version, head_sha)
    print(
        f"[release] Verified merged release PR #{pr.get('number')} ({pr.get('headRefName')}): {pr.get('url')}",
        flush=True,
    )
    return pr


def create_release_pr(args: argparse.Namespace) -> None:
    version = args.version.lstrip("v")
    expected_branch = args.branch or release_branch_name(version)
    dirty = run(["git", "status", "--porcelain"], capture=True).stdout.strip()
    if dirty:
        raise SystemExit(f"Git working tree is not clean. Commit changes on '{expected_branch}' first:\n{dirty}")

    current_branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], capture=True).stdout.strip()
    if current_branch == "main":
        exists = subprocess.run(
            ["git", "rev-parse", "-q", "--verify", f"refs/heads/{expected_branch}"],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode == 0
        if exists:
            run(["git", "checkout", expected_branch])
        else:
            run(["git", "checkout", "-b", expected_branch])
        current_branch = expected_branch
    elif current_branch != expected_branch:
        raise SystemExit(
            f"Expected branch '{expected_branch}' (or 'main' to branch from), currently on '{current_branch}'."
        )

    run(["git", "fetch", "origin", "main"])
    ahead = run(["git", "rev-list", "--count", f"origin/main..{current_branch}"], capture=True).stdout.strip()
    if ahead == "0":
        raise SystemExit(f"Branch '{current_branch}' has no commits ahead of origin/main.")

    changed_files = [
        line.strip()
        for line in run(["git", "diff", "--name-only", f"origin/main..{current_branch}"], capture=True).stdout.splitlines()
        if line.strip()
    ]
    readme_diff = ""
    if "README.md" in changed_files:
        readme_diff = run(
            ["git", "diff", "-U0", f"origin/main..{current_branch}", "--", "README.md"],
            capture=True,
        ).stdout
    check_release_docs_coverage(
        changed_files,
        version,
        readme_content_changed=_readme_has_non_version_changes(readme_diff),
        skip_gate=getattr(args, "skip_docs_gate", False),
    )

    run_checks(version, skip_layout=args.skip_layout)
    run(["git", "push", "-u", "origin", current_branch])

    title = args.title or f"release: v{version}"
    notes = render_release_notes(version)
    existing = json.loads(
        run(
            [
                "gh", "pr", "list",
                "-R", args.repo,
                "--state", "open",
                "--base", "main",
                "--head", current_branch,
                "--json", "number,url",
            ],
            capture=True,
        ).stdout
        or "[]"
    )

    if existing:
        pr_num = str(existing[0]["number"])
        edit_cmd = ["gh", "pr", "edit", pr_num, "-R", args.repo, "--body", notes]
        if args.title:
            edit_cmd.extend(["--title", args.title])
        run(edit_cmd)
        print(f"[release] Updated release PR #{pr_num}: {existing[0].get('url')}", flush=True)
    else:
        pr_url = run(
            [
                "gh", "pr", "create",
                "-R", args.repo,
                "--base", "main",
                "--head", current_branch,
                "--title", title,
                "--body", notes,
            ],
            capture=True,
        ).stdout.strip()
        print(f"[release] Created release PR: {pr_url}", flush=True)


def push_and_tag_release(version: str, head_sha: str, push_main: bool = False) -> str:
    if push_main:
        run(["git", "push", "origin", "main"])

    tag = f"v{version}"
    existing = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
    )
    if existing.returncode == 0:
        tag_sha = existing.stdout.strip()
        if tag_sha != head_sha:
            raise SystemExit(f"Tag {tag} already points to {tag_sha[:8]}, not HEAD {head_sha[:8]}")
    else:
        run(["git", "tag", tag])
    run(["git", "push", "origin", tag])
    return tag


def build_windows_ci(repo: str, tag: str, head_sha: str, staging_dir: Path) -> list[Path]:
    before_ids = {
        r["databaseId"]
        for r in json.loads(
            run(
                [
                    "gh", "run", "list", "-R", repo,
                    "--workflow", "build-desktop.yml",
                    "--limit", "10",
                    "--json", "databaseId",
                ],
                capture=True,
            ).stdout
            or "[]"
        )
    }

    # Dispatch on main so GitHub Actions scopes Rust/pip caches to refs/heads/main across tags.
    run([
        "gh", "workflow", "run", "build-desktop.yml",
        "-R", repo,
        "--ref", "main",
        "-f", f"ref={tag}",
        "-f", "platforms=windows",
        "-f", "publish_release=false",
    ])

    run_id: int | None = None
    deadline = time.monotonic() + 90.0
    while time.monotonic() < deadline:
        runs = json.loads(
            run(
                [
                    "gh", "run", "list", "-R", repo,
                    "--workflow", "build-desktop.yml",
                    "--event", "workflow_dispatch",
                    "--limit", "10",
                    "--json", "databaseId,headSha,headBranch,status",
                ],
                capture=True,
            ).stdout
            or "[]"
        )
        for item in runs:
            rid = item.get("databaseId")
            if rid not in before_ids and (
                item.get("headSha") == head_sha or item.get("headBranch") in ("main", tag)
            ):
                run_id = int(rid)
                break
        if run_id is not None:
            break
        time.sleep(3)

    if run_id is None:
        raise SystemExit(f"Could not find triggered GitHub Actions run for {tag}")

    print(f"[release] Watching Windows CI run {run_id}...", flush=True)
    run(["gh", "run", "watch", str(run_id), "-R", repo, "--exit-status"])

    dl_dir = staging_dir / "_win_dl"
    if dl_dir.exists():
        shutil.rmtree(dl_dir)
    dl_dir.mkdir(parents=True, exist_ok=True)
    run(["gh", "run", "download", str(run_id), "-R", repo, "-n", "muse2api-windows-x64", "-D", str(dl_dir)])

    copied: list[Path] = []
    for p in sorted(dl_dir.rglob("*")):
        if p.is_file():
            dst = staging_dir / p.name
            shutil.copy2(p, dst)
            copied.append(dst)
    shutil.rmtree(dl_dir, ignore_errors=True)
    if not any(p.name.endswith(".exe.sig") for p in copied):
        raise SystemExit(f"Windows signed updater artifact (.exe.sig) missing in {[p.name for p in copied]}")
    print(f"[release] Staged Windows artifacts: {[p.name for p in copied]}", flush=True)
    return copied


_RELEASE_CODE_TOKEN_RE = re.compile(
    r"(?<![`\w/])("
    r"(?:(?:GET|POST|PUT|PATCH|DELETE)(?:/(?:GET|POST|PUT|PATCH|DELETE))*\s+)?/(?:v1(?:beta)?|admin|mcp|healthz|readyz|api|access|health)(?:[A-Za-z0-9_./:{}-]*[A-Za-z0-9_/:{}-])?\*?"
    r"|MUSE2API_[A-Z0-9_]+(?:=[A-Za-z0-9_]+)?"
    r"|(?:data|scripts|tools|docs|skills|src)/[A-Za-z0-9_./{}-]*[A-Za-z0-9_/{}-]"
    r"|(?:README(?:_EN)?\.md|SKILL\.md|CONTRIBUTING\.md|SECURITY\.md|version\.json|latest\.json|admin\.html|pyproject\.toml|app\.py|mcp_server\.py)"
    r")(?![`\w/])"
)


def _split_top_level_semicolons(text: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    paren = 0
    bracket = 0
    for ch in text:
        if ch == "(":
            paren += 1
        elif ch == ")" and paren > 0:
            paren -= 1
        elif ch == "[":
            bracket += 1
        elif ch == "]" and bracket > 0:
            bracket -= 1
        if ch == ";" and paren == 0 and bracket == 0:
            item = "".join(cur).strip()
            if item:
                parts.append(item)
            cur = []
            continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _capitalize_clause(text: str) -> str:
    if not text:
        return text
    first = text.split()[0]
    if (
        all(ch.isalpha() or ch == "-" for ch in first)
        and any(ch.isalpha() for ch in first)
        and first == first.lower()
    ):
        return text[0].upper() + text[1:]
    return text


def _split_trailing_detail(raw: str) -> tuple[str, str]:
    clean = raw.rstrip(".; ").strip()
    if not clean.endswith(")"):
        return clean, ""
    depth = 0
    open_idx = -1
    for i in range(len(clean) - 1, -1, -1):
        if clean[i] == ")":
            depth += 1
        elif clean[i] == "(":
            depth -= 1
            if depth == 0:
                open_idx = i
                break
    if open_idx <= 0:
        return clean, ""
    main = clean[:open_idx].rstrip(".;: ").strip()
    detail = clean[open_idx + 1 : -1].rstrip(".; ").strip()
    if len(detail) < 50 or "," not in detail or len(main) < 14:
        return clean, ""
    return main, _capitalize_clause(detail)


def _format_highlight_bullets(raw: str) -> str:
    body = re.sub(r"^v?\d+(?:\.\d+)+\s*[:\uff1a]\s*", "", raw.strip())
    clauses = _split_top_level_semicolons(body) or ([body] if body else [])
    lines: list[str] = []
    for clause in clauses:
        main, detail = _split_trailing_detail(_capitalize_clause(clause))
        if not main:
            continue
        main_md = _RELEASE_CODE_TOKEN_RE.sub(r"`\1`", main)
        if detail:
            detail_md = _RELEASE_CODE_TOKEN_RE.sub(r"`\1`", detail)
            lines.append(f"- {main_md}:\n  - {detail_md}.")
        else:
            lines.append(f"- {main_md}.")
    return "\n".join(lines)


def _find_version_highlight(items: list[str], version: str) -> str:
    pat = re.compile(rf"^v?{re.escape(version)}\s*[:\uff1a]")
    for item in items:
        s = str(item)
        if pat.match(s.strip()):
            return s
    return str(items[0]) if items else ""


def _previous_release_tag(version: str, root: Path = ROOT) -> str | None:
    clean = version.lstrip("vV")
    cur_tag = f"v{clean}"
    try:
        out = subprocess.check_output(
            ["git", "tag", "-l", "v*", "--sort=-v:refname"],
            cwd=str(root),
            text=True,
            stderr=subprocess.DEVNULL,
        )
        tags = [t.strip() for t in out.splitlines() if t.strip()]
        if cur_tag in tags:
            idx = tags.index(cur_tag)
            return tags[idx + 1] if idx + 1 < len(tags) else None
        if tags:
            return tags[0]
    except Exception:
        pass
    return None


def render_release_notes(
    version: str,
    *,
    root: Path = ROOT,
    prev_tag: str | None = None,
    repo: str | None = None,
) -> str:
    clean_ver = version.lstrip("vV")
    data = json.loads((root / "version.json").read_text(encoding="utf-8"))
    hi_vi = _format_highlight_bullets(_find_version_highlight(data.get("highlights_vi") or [], clean_ver))
    hi_en = _format_highlight_bullets(_find_version_highlight(data.get("highlights_en") or [], clean_ver))
    sections = [f"## Muse2API v{clean_ver}"]
    if hi_vi:
        sections.append(f"### Tiếng Việt\n\n{hi_vi}")
    if hi_en:
        sections.append(f"### English\n\n{hi_en}")
    if prev_tag:
        repo_slug = (repo or str(data.get("repo") or DEFAULT_REPO)).strip().rstrip("/")
        if repo_slug.startswith("https://github.com/"):
            repo_slug = repo_slug[len("https://github.com/") :]
        sections.append(f"**Full Changelog**: https://github.com/{repo_slug}/compare/{prev_tag}...v{clean_ver}")
    return "\n\n".join(sections) + "\n"


def publish_release(args: argparse.Namespace) -> None:
    version = args.version.lstrip("v")
    head_sha = assert_clean_main_git(allow_direct=args.allow_direct)
    if not args.allow_direct:
        assert_release_pr_merged(args.repo, version, head_sha)
    run_checks(version, skip_layout=args.skip_layout)

    tag = f"v{version}"
    staging_dir = ROOT / "desktop" / ".build" / f"release-{tag}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    expected_platforms: set[str] = set()
    if not args.skip_mac:
        build_macos_local(version, args.signing_key, staging_dir)
        expected_platforms.add("darwin-aarch64")

    # Push tag (never direct-push main unless --allow-direct) after all checks and local macOS build succeed.
    push_and_tag_release(version, head_sha, push_main=args.allow_direct)

    if not args.skip_win:
        build_windows_ci(args.repo, tag, head_sha, staging_dir)
        expected_platforms.add("windows-x86_64")
    if not expected_platforms:
        raise SystemExit("Nothing to release: cannot combine --skip-mac and --skip-win")

    manifest_path = staging_dir / "latest.json"
    notes_text = render_release_notes(
        version,
        prev_tag=_previous_release_tag(version),
        repo=args.repo,
    )
    run([
        sys.executable, "tools/build_updater_manifest.py",
        "--version", version,
        "--repo", args.repo,
        "--tag", tag,
        "--artifacts-dir", str(staging_dir),
        "--output", str(manifest_path),
        "--notes", f"Muse2API {tag}",
    ])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    got_platforms = set((manifest.get("platforms") or {}).keys())
    if not expected_platforms.issubset(got_platforms):
        raise SystemExit(f"latest.json missing platforms: expected {sorted(expected_platforms)}, got {sorted(got_platforms)}")

    notes_file = staging_dir / "_release_notes.md"
    notes_file.write_text(notes_text, encoding="utf-8")
    upload_files = sorted(p for p in staging_dir.iterdir() if p.is_file() and not p.name.startswith("_"))

    rel_exists = subprocess.run(
        ["gh", "release", "view", tag, "-R", args.repo],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0

    if rel_exists:
        run(["gh", "release", "upload", tag, "-R", args.repo, "--clobber", *[str(p) for p in upload_files]])
        run(["gh", "release", "edit", tag, "-R", args.repo, "--title", f"Muse2API {tag}", "--notes-file", str(notes_file)])
    else:
        run([
            "gh", "release", "create", tag,
            "-R", args.repo,
            "--title", f"Muse2API {tag}",
            "--notes-file", str(notes_file),
            *[str(p) for p in upload_files],
        ])

    # Post-release verification against GitHub
    remote = json.loads(
        run(["gh", "release", "view", tag, "-R", args.repo, "--json", "url,assets"], capture=True).stdout
    )
    remote_names = {a["name"] for a in remote.get("assets") or []}
    local_names = {p.name for p in upload_files}
    missing = sorted(local_names - remote_names)
    if missing:
        raise SystemExit(f"Release verification failed, missing remote assets: {missing}")

    print(f"[release] Published {tag}: {remote.get('url')}", flush=True)
    print(f"[release] Verified assets ({len(remote_names)}): {', '.join(sorted(remote_names))}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Standardized Muse2API release tool")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bump = sub.add_parser("bump", help="Sync all 6 version files and rebuild admin.html")
    p_bump.add_argument("version", help="Bump kind (patch, minor, major) or explicit semver X.Y.Z (for example 2.1.0)")
    p_bump.add_argument("--no-admin", action="store_true", help="Skip rebuilding admin.html")

    p_check = sub.add_parser("check", help="Run version sync checks, localization checks, and test suites")
    p_check.add_argument("--version", default=None, help="Assert all version files equal this version")
    p_check.add_argument("--skip-layout", action="store_true", help="Skip headless Chromium UI layout check")
    p_check.add_argument("--use-current-python", action="store_true", help="Use current python interpreter instead of desktop/.build/venv")

    p_pr = sub.add_parser("pr", help="Run QA checks, push release/vX.Y.Z branch, and open or update release PR")
    p_pr.add_argument("version", help="Release semver version (for example 2.0.7)")
    p_pr.add_argument("--repo", default=DEFAULT_REPO)
    p_pr.add_argument("--branch", default=None, help="Override release branch name (default release/vX.Y.Z)")
    p_pr.add_argument("--title", default=None, help="Override PR title")
    p_pr.add_argument("--skip-layout", action="store_true", help="Skip headless Chromium UI layout check")
    p_pr.add_argument("--skip-docs-gate", action="store_true", help="Bypass minor/major release docs coverage gate")

    p_pub = sub.add_parser("publish", help="Verify merged release PR on main, build local macOS + CI Windows, and publish GitHub Release")
    p_pub.add_argument("version", help="Release semver version (for example 2.0.7)")
    p_pub.add_argument("--repo", default=DEFAULT_REPO)
    p_pub.add_argument("--signing-key", type=Path, default=DEFAULT_SIGNING_KEY)
    p_pub.add_argument("--skip-mac", action="store_true", help="Skip local macOS build")
    p_pub.add_argument("--skip-win", action="store_true", help="Skip GitHub Actions Windows build")
    p_pub.add_argument("--skip-layout", action="store_true", help="Skip headless Chromium UI layout check")
    p_pub.add_argument("--allow-direct", action="store_true", help="Emergency bypass for merged release PR check")

    args = parser.parse_args()
    if args.cmd == "bump":
        bump_versions(args.version, rebuild_admin=not args.no_admin)
    elif args.cmd == "check":
        run_checks(
            args.version.lstrip("v") if args.version else None,
            skip_layout=args.skip_layout,
            use_current_python=args.use_current_python,
        )
    elif args.cmd == "pr":
        create_release_pr(args)
    elif args.cmd == "publish":
        publish_release(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Cross-platform and desktop bundle compatibility tests."""
from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from muse2api import guided_login
from muse2api import proxy_pool
from muse2api import rust_bridge


class _FakeProc:
    def __init__(self, pid: int = 12345, timeout_once: bool = False):
        self.pid = pid
        self.terminated = False
        self.killed = False
        self._timeout_once = timeout_once
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        if not self._timeout_once:
            self._alive = False

    def kill(self):
        self.killed = True
        self._alive = False

    def wait(self, timeout=None):
        if self._timeout_once:
            self._timeout_once = False
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout or 1)
        self._alive = False
        return 0


class CrossPlatformPackagingTests(unittest.TestCase):
    def test_rust_bridge_finds_windows_exe(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "muse-noise-worker.exe"
            exe.write_bytes(b"MZ")
            cfg = SimpleNamespace(rust_worker_bin=str(exe))
            with mock.patch.object(rust_bridge.os, "name", "nt"):
                self.assertEqual(rust_bridge._find_binary(cfg), str(exe))

    def test_proxy_pool_stop_wiremux_windows_uses_terminate_and_kill(self):
        with TemporaryDirectory() as tmp:
            cfg = SimpleNamespace(
                data_dir=tmp,
                proxies_file=os.path.join(tmp, "proxies.json"),
                wireguard_dir=os.path.join(tmp, "wireguard"),
                wiremux_bin=os.path.join(tmp, "wiremux.exe"),
            )
            mgr = proxy_pool.ProxyPoolManager(cfg)
            proc = _FakeProc(timeout_once=True)
            proc.stdin = None
            mgr._wiremux_proc = proc
            mgr._active_wg_ids.add("wg1")
            with mock.patch.object(proxy_pool.os, "name", "nt"):
                mgr.stop_all()
            self.assertTrue(proc.terminated)
            self.assertTrue(proc.killed)
            self.assertIsNone(mgr._wiremux_proc)
            self.assertEqual(mgr._active_wg_ids, set())

    def test_guided_login_terminate_windows_uses_terminate_and_kill(self):
        proc = _FakeProc(timeout_once=True)
        with mock.patch.object(guided_login.os, "name", "nt"):
            guided_login._terminate_process(proc)
        self.assertTrue(proc.terminated)
        self.assertTrue(proc.killed)

    def test_wiremux_available_windows_checks_file(self):
        with TemporaryDirectory() as tmp:
            exe = Path(tmp) / "wiremux.exe"
            exe.write_bytes(b"MZ")
            cfg = SimpleNamespace(
                data_dir=tmp,
                proxies_file=os.path.join(tmp, "proxies.json"),
                wireguard_dir=os.path.join(tmp, "wireguard"),
                wiremux_bin=str(exe),
            )
            mgr = proxy_pool.ProxyPoolManager(cfg)
            with mock.patch.object(proxy_pool.os, "name", "nt"):
                self.assertTrue(mgr.wiremux_available())
                self.assertTrue(mgr.wireproxy_available())

    def test_updater_manifest_builder_maps_mac_and_windows(self):
        from tools.build_updater_manifest import build_manifest

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Muse2API_aarch64.app.tar.gz").write_bytes(b"mac")
            (root / "Muse2API_aarch64.app.tar.gz.sig").write_text("MAC_SIG\n", encoding="utf-8")
            (root / "Muse2API_2.0.1_x64-setup.exe").write_bytes(b"win")
            (root / "Muse2API_2.0.1_x64-setup.exe.sig").write_text("WIN_SIG\n", encoding="utf-8")
            manifest = build_manifest("v2.0.1", "HadesDev99/muse2api", "v2.0.1", root)
            self.assertEqual(manifest["version"], "2.0.1")
            self.assertEqual(manifest["platforms"]["darwin-aarch64"]["signature"], "MAC_SIG")
            self.assertEqual(manifest["platforms"]["windows-x86_64"]["signature"], "WIN_SIG")
            self.assertTrue(
                manifest["platforms"]["windows-x86_64"]["url"].endswith(
                    "/v2.0.1/Muse2API_2.0.1_x64-setup.exe"
                )
            )

    def test_desktop_local_admin_capability_allows_opener_and_updater(self):
        cap_path = (
            Path(__file__).resolve().parents[1]
            / "desktop"
            / "src-tauri"
            / "capabilities"
            / "local-admin.json"
        )
        cap = json.loads(cap_path.read_text(encoding="utf-8"))
        perms = set(cap.get("permissions") or [])
        self.assertIn("opener:allow-open-url", perms)
        self.assertIn("opener:allow-default-urls", perms)
        self.assertIn("allow-desktop-check-update", perms)
        self.assertIn("allow-desktop-install-update", perms)
        urls = set((cap.get("remote") or {}).get("urls") or [])
        self.assertIn("http://127.0.0.1:*/*", urls)
        self.assertIn("http://localhost:*/*", urls)

    def test_prebuilt_wiremux_sha256_verification_and_fallback(self):
        import hashlib
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "build_sidecars",
            Path(__file__).resolve().parents[1] / "desktop" / "build_sidecars.py",
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        payload = b"MZ-fake-wiremux-binary"
        good_sha = hashlib.sha256(payload).hexdigest()
        sums_text = f"{good_sha}  wiremux-windows-x86_64.exe\n"
        self.assertEqual(mod._parse_sha256sums(sums_text)["wiremux-windows-x86_64.exe"], good_sha)

        class _Resp:
            def __init__(self, data: bytes):
                self._data = data
            def read(self) -> bytes:
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        def _fake_open(good: bool):
            def _open(req, timeout=20):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if url.endswith("/SHA256SUMS"):
                    return _Resp(sums_text.encode("utf-8"))
                return _Resp(payload if good else b"tampered-binary")
            return _open

        with TemporaryDirectory() as tmp:
            dst = Path(tmp) / "wiremux-x86_64-pc-windows-msvc.exe"
            with mock.patch.object(mod.urllib.request, "urlopen", side_effect=_fake_open(True)):
                got = mod._try_download_prebuilt_wiremux("x86_64-pc-windows-msvc", dst)
            self.assertEqual(got, dst)
            self.assertEqual(dst.read_bytes(), payload)

            bad_dst = Path(tmp) / "wiremux-bad.exe"
            with mock.patch.object(mod.urllib.request, "urlopen", side_effect=_fake_open(False)):
                got_bad = mod._try_download_prebuilt_wiremux("x86_64-pc-windows-msvc", bad_dst)
            self.assertIsNone(got_bad)
            self.assertFalse(bad_dst.exists())


if __name__ == "__main__":
    unittest.main()

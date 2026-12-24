"""Offline tests for built-in Cloudflare Tunnel (Quick DNS watcher, CF Login auto-DNS, ASGI guard)."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from muse2api import tunnel  # noqa: E402


def _make_fake_cert_pem(zone_id: str = "z1234567890", account_id: str = "a1234567890") -> str:
    payload = base64.b64encode(
        json.dumps({"zoneID": zone_id, "accountID": account_id, "apiToken": "secret-token"}).encode("utf-8")
    ).decode("ascii")
    return f"-----BEGIN ARGO TUNNEL TOKEN-----\n{payload}\n-----END ARGO TUNNEL TOKEN-----\n"


class _FakeDownloadResponse:
    def __init__(self, payload: bytes):
        self._buf = io.BytesIO(payload)
        self.headers = {"Content-Length": str(len(payload))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeCloudflaredProc:
    def __init__(self, lines: list[str], keep_alive: bool = True, returncode: int = 0, on_finish=None):
        self.pid = 43210
        self._lines = list(lines)
        self._keep_alive = keep_alive
        self._rc = returncode
        self._on_finish = on_finish
        self._stopped = False
        self.terminated = False
        self.killed = False
        self.stdout = self._iter_lines()

    def _iter_lines(self):
        for line in self._lines:
            if self._stopped:
                break
            yield line + "\n"
        while self._keep_alive and not self._stopped:
            time.sleep(0.02)
        if self._on_finish:
            self._on_finish()

    def poll(self):
        return None if (self._keep_alive and not self._stopped) else self._rc

    def terminate(self):
        self.terminated = True
        self._stopped = True

    def kill(self):
        self.killed = True
        self._stopped = True

    def wait(self, timeout=None):
        self._stopped = True
        return self._rc


async def _asgi_http(app, method: str, path: str, headers: dict[str, str] | None = None, body: bytes = b""):
    hdr = dict(headers or {})
    if body:
        hdr.setdefault("content-type", "application/json")
        hdr["content-length"] = str(len(body))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in hdr.items()],
        "server": ("127.0.0.1", 18610),
        "client": ("127.0.0.1", 51234),
    }
    sent = False
    messages = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    async def send(msg):
        messages.append(msg)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], payload


async def _asgi_ws(app, path: str, headers: dict[str, str] | None = None):
    hdr = dict(headers or {})
    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in hdr.items()],
        "server": ("127.0.0.1", 18610),
        "client": ("127.0.0.1", 51234),
    }
    messages = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(msg):
        messages.append(msg)

    await app(scope, receive, send)
    return messages


class TunnelUnitTests(unittest.TestCase):
    def test_normalize_hostname(self):
        self.assertEqual(tunnel.normalize_hostname(""), "")
        self.assertEqual(tunnel.normalize_hostname("muse.example.com"), "muse.example.com")
        self.assertEqual(tunnel.normalize_hostname("https://MUSE.example.com/v1/"), "muse.example.com")
        self.assertEqual(tunnel.normalize_hostname("http://api.sub.example.dev:443/"), "api.sub.example.dev")
        for bad in ("localhost", "127.0.0.1", "not a domain", "onlylabel", "*.example.com", "bad\nhost.com"):
            with self.assertRaises(ValueError):
                tunnel.normalize_hostname(bad)

    def test_parse_cert_pem_info(self):
        with tempfile.TemporaryDirectory(prefix="muse-cert-") as tmp:
            p = os.path.join(tmp, "cert.pem")
            Path(p).write_text(_make_fake_cert_pem("zone99", "acct77"), encoding="utf-8")
            info = tunnel.parse_cert_pem_info(p)
            self.assertEqual(info, {"zone_id": "zone99", "account_id": "acct77"})

            bad = os.path.join(tmp, "bad.pem")
            Path(bad).write_text("garbage", encoding="utf-8")
            self.assertIsNone(tunnel.parse_cert_pem_info(bad))

    def test_cloudflared_asset_spec_platforms(self):
        self.assertEqual(
            tunnel.cloudflared_asset_spec("Darwin", "arm64"),
            ("cloudflared-darwin-arm64.tgz", "tgz", "cloudflared"),
        )
        self.assertEqual(
            tunnel.cloudflared_asset_spec("Darwin", "x86_64"),
            ("cloudflared-darwin-amd64.tgz", "tgz", "cloudflared"),
        )
        self.assertEqual(
            tunnel.cloudflared_asset_spec("Windows", "AMD64"),
            ("cloudflared-windows-amd64.exe", "raw", "cloudflared.exe"),
        )
        self.assertEqual(
            tunnel.cloudflared_asset_spec("Linux", "aarch64"),
            ("cloudflared-linux-arm64", "raw", "cloudflared"),
        )

    def test_ensure_binary_extracts_tgz_safely(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-dl-") as tmp:
            cfg = SimpleNamespace(data_dir=tmp, port=18610, cloudflared_bin="")
            mgr = tunnel.TunnelManager(cfg)

            buf = io.BytesIO()
            fake_bin = b"\x7fELF" + b"0" * (tunnel.MIN_BINARY_BYTES + 128)
            with tarfile.open(fileobj=buf, mode="w:gz") as tf:
                bad_info = tarfile.TarInfo("../evil.txt")
                bad_data = b"nope"
                bad_info.size = len(bad_data)
                tf.addfile(bad_info, io.BytesIO(bad_data))

                bin_info = tarfile.TarInfo("cloudflared")
                bin_info.size = len(fake_bin)
                tf.addfile(bin_info, io.BytesIO(fake_bin))

            tgz_bytes = buf.getvalue()
            with mock.patch.object(tunnel.shutil, "which", return_value=None), \
                 mock.patch.object(tunnel, "cloudflared_asset_spec", return_value=("cloudflared-darwin-arm64.tgz", "tgz", "cloudflared")), \
                 mock.patch.object(tunnel.urllib.request, "urlopen", return_value=_FakeDownloadResponse(tgz_bytes)):
                installed = mgr.ensure_binary()

            self.assertEqual(installed, mgr.managed_bin_path)
            self.assertTrue(os.path.isfile(installed))
            self.assertFalse(os.path.exists(os.path.join(tmp, "evil.txt")))
            if os.name != "nt":
                self.assertTrue(bool(os.stat(installed).st_mode & stat.S_IXUSR))

    def test_quick_tunnel_waits_for_edge_and_dns(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-quick-") as tmp:
            fake_exe = os.path.join(tmp, "cloudflared")
            Path(fake_exe).write_bytes(b"#!/bin/sh\n")
            cfg = SimpleNamespace(data_dir=tmp, port=18610, cloudflared_bin=fake_exe)
            mgr = tunnel.TunnelManager(cfg)

            # 1. Banner URL without Registered tunnel connection stays starting
            pending_proc = _FakeCloudflaredProc([
                "INF |  https://not-registered-yet.trycloudflare.com  |",
            ])
            with mock.patch.object(tunnel.subprocess, "Popen", return_value=pending_proc):
                mgr.start(mode="quick")
                time.sleep(0.15)
                self.assertEqual(mgr.status()["status"], "starting")
                self.assertEqual(mgr.active_public_url(), "")
            mgr.stop()

            # 2. Edge registered transitions to waiting_dns, then running once DNS resolves
            dns_checks = {"ready": False}
            quick_proc = _FakeCloudflaredProc([
                "INF |  https://quiet-river-42.trycloudflare.com  |",
                "INF Registered tunnel connection connIndex=0 location=sin19 protocol=http2",
            ])
            with mock.patch.object(tunnel.subprocess, "Popen", return_value=quick_proc) as popen_mock, \
                 mock.patch.object(tunnel, "DNS_CHECK_INTERVAL_SECS", 0.05), \
                 mock.patch.object(tunnel, "check_hostname_dns_ready", side_effect=lambda _h: dns_checks["ready"]):
                mgr.start(mode="quick")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and mgr.status()["status"] != "waiting_dns":
                    time.sleep(0.02)
                st_wait = mgr.status()
                self.assertEqual(st_wait["status"], "waiting_dns")
                self.assertEqual(st_wait["public_url"], "https://quiet-river-42.trycloudflare.com")
                self.assertFalse(st_wait["dns_ready"])
                self.assertTrue(mgr.should_block_remote_admin())
                self.assertEqual(mgr.active_public_url(), "")

                # Now DNS resolves -> flips to running
                dns_checks["ready"] = True
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and mgr.status()["status"] != "running":
                    time.sleep(0.02)
                st_ok = mgr.status()
                self.assertEqual(st_ok["status"], "running")
                self.assertTrue(st_ok["dns_ready"])
                self.assertEqual(mgr.active_public_url(), "https://quiet-river-42.trycloudflare.com")
                cmd = popen_mock.call_args[0][0]
                env = popen_mock.call_args[1]["env"]
                self.assertIn("http2", cmd)
                self.assertEqual(env.get("TUNNEL_NO_PRECHECKS"), "true")
            mgr.stop()
            self.assertEqual(mgr.status()["status"], "stopped")

    def test_cf_login_and_auto_domain_tunnel_flow(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-domain-") as tmp:
            fake_exe = os.path.join(tmp, "cloudflared")
            Path(fake_exe).write_bytes(b"#!/bin/sh\n")
            cfg = SimpleNamespace(data_dir=tmp, port=18610, cloudflared_bin=fake_exe)
            mgr = tunnel.TunnelManager(cfg)

            # Domain start blocked before Cloudflare login
            with self.assertRaises(ValueError):
                mgr.start(mode="domain", hostname="muse.example.com")

            # 1. Start Cloudflare OAuth login and simulate browser Authorize writing cert.pem
            oauth_url = "https://dash.cloudflare.com/argotunnel?aud=&callback=https%3A%2F%2Flogin.cloudflareaccess.org%2Fabc"

            def fake_login_popen(cmd, **kwargs):
                staged_home = kwargs["env"]["HOME"]

                def write_cert():
                    dot = os.path.join(staged_home, ".cloudflared")
                    os.makedirs(dot, exist_ok=True)
                    Path(os.path.join(dot, "cert.pem")).write_text(_make_fake_cert_pem(), encoding="utf-8")

                return _FakeCloudflaredProc(
                    ["A browser window should have opened at the following URL:", oauth_url],
                    keep_alive=False,
                    returncode=0,
                    on_finish=write_cert,
                )

            with mock.patch.object(tunnel.subprocess, "Popen", side_effect=fake_login_popen):
                mgr.start_cf_login()
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and not mgr.status()["cf_authenticated"]:
                    time.sleep(0.02)
                st = mgr.status()
                self.assertTrue(st["cf_authenticated"])
                self.assertEqual(st["cf_login_status"], "idle")
                self.assertTrue(os.path.isfile(mgr.cert_path))
                if os.name != "nt":
                    self.assertEqual(stat.S_IMODE(os.stat(mgr.cert_path).st_mode), 0o600)

            # 2. Start custom domain mode -> auto create + auto route dns + run
            cli_calls: list[list[str]] = []

            def fake_run_cli(cmd, env, timeout=30.0):
                cli_calls.append(cmd)
                if "create" in cmd:
                    cred_idx = cmd.index("--cred-file") + 1
                    Path(cmd[cred_idx]).write_text(
                        json.dumps({"AccountTag": "a1", "TunnelSecret": "sec", "TunnelID": "11111111-2222-3333-4444-555555555555"}),
                        encoding="utf-8",
                    )
                    return 0, '{"id":"11111111-2222-3333-4444-555555555555"}'
                if "route" in cmd:
                    return 0, "Added CNAME muse.example.com"
                return 1, "unexpected command"

            run_proc = _FakeCloudflaredProc([
                "INF Registered tunnel connection connIndex=0 location=sin19 protocol=http2",
            ])
            with mock.patch.object(mgr, "_run_cf_cli", side_effect=fake_run_cli), \
                 mock.patch.object(tunnel.subprocess, "Popen", return_value=run_proc) as popen_mock:
                mgr.start(mode="domain", hostname="https://MUSE.example.com/v1")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and mgr.status()["status"] != "running":
                    time.sleep(0.02)
                st = mgr.status()
                self.assertEqual(st["status"], "running")
                self.assertTrue(st["dns_ready"])
                self.assertEqual(st["hostname"], "muse.example.com")
                self.assertEqual(st["public_url"], "https://muse.example.com")
                self.assertEqual(st["api_base_url"], "https://muse.example.com/v1")
                self.assertTrue(any("create" in c for c in cli_calls))
                self.assertTrue(any("route" in c and "muse.example.com" in c for c in cli_calls))
                run_cmd = popen_mock.call_args[0][0]
                self.assertIn("--origincert", run_cmd)
                self.assertIn("--cred-file", run_cmd)
                self.assertIn("http://127.0.0.1:18610", run_cmd)
                self.assertIn("11111111-2222-3333-4444-555555555555", run_cmd)

            # 3. Logout stops domain tunnel and deletes cert/credentials
            st_out = mgr.logout_cf()
            self.assertEqual(st_out["status"], "stopped")
            self.assertFalse(st_out["cf_authenticated"])
            self.assertFalse(os.path.exists(mgr.cert_path))
            self.assertFalse(os.path.exists(mgr.cred_path))

    def test_active_quick_tunnel_unaffected_by_cf_login_config_and_logout(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-live-") as tmp:
            fake_exe = os.path.join(tmp, "cloudflared")
            Path(fake_exe).write_bytes(b"#!/bin/sh\n")
            cfg = SimpleNamespace(data_dir=tmp, port=18610, cloudflared_bin=fake_exe)
            mgr = tunnel.TunnelManager(cfg)

            quick_proc = _FakeCloudflaredProc([
                "INF |  https://steady-wave-7.trycloudflare.com  |",
                "INF Registered tunnel connection connIndex=0 location=sin19 protocol=http2",
            ])
            with mock.patch.object(tunnel.subprocess, "Popen", return_value=quick_proc), \
                 mock.patch.object(tunnel, "DNS_CHECK_INTERVAL_SECS", 0.02), \
                 mock.patch.object(tunnel, "check_hostname_dns_ready", return_value=True):
                mgr.start(mode="quick")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and mgr.status()["status"] != "running":
                    time.sleep(0.02)
                self.assertEqual(mgr.active_public_url(), "https://steady-wave-7.trycloudflare.com")

                # Editing draft config to domain mode must not corrupt the running Quick Tunnel URL
                mgr.update_config(mode="domain", hostname="future.example.com")
                self.assertEqual(mgr.active_public_url(), "https://steady-wave-7.trycloudflare.com")
                self.assertEqual(mgr.status()["public_url"], "https://steady-wave-7.trycloudflare.com")

                # Completing CF login and then logging out must not kill or hide the running Quick Tunnel
                def fake_login_popen(cmd, **kwargs):
                    staged_home = kwargs["env"]["HOME"]

                    def write_cert():
                        dot = os.path.join(staged_home, ".cloudflared")
                        os.makedirs(dot, exist_ok=True)
                        Path(os.path.join(dot, "cert.pem")).write_text(_make_fake_cert_pem(), encoding="utf-8")

                    return _FakeCloudflaredProc([], keep_alive=False, returncode=0, on_finish=write_cert)

                with mock.patch.object(tunnel.subprocess, "Popen", side_effect=fake_login_popen):
                    mgr.start_cf_login()
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline and not mgr.status()["cf_authenticated"]:
                        time.sleep(0.02)
                self.assertEqual(mgr.active_public_url(), "https://steady-wave-7.trycloudflare.com")

                st_after_logout = mgr.logout_cf()
                self.assertEqual(st_after_logout["status"], "running")
                self.assertEqual(mgr.active_public_url(), "https://steady-wave-7.trycloudflare.com")
            mgr.stop()

    def test_dns_wait_loop_exits_on_crash_and_times_out(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-dns-") as tmp:
            fake_exe = os.path.join(tmp, "cloudflared")
            Path(fake_exe).write_bytes(b"#!/bin/sh\n")
            cfg = SimpleNamespace(data_dir=tmp, port=18610, cloudflared_bin=fake_exe)
            mgr = tunnel.TunnelManager(cfg)

            # 1. Early exit during waiting_dns stops the DNS watcher cleanly without flipping dns_ready
            calls = 0

            def count_dns(_h):
                nonlocal calls
                calls += 1
                return False

            crash_proc = _FakeCloudflaredProc(
                [
                    "INF |  https://short-lived-1.trycloudflare.com  |",
                    "INF Registered tunnel connection connIndex=0 location=sin19 protocol=http2",
                ],
                keep_alive=False,
                returncode=1,
            )
            with mock.patch.object(tunnel.subprocess, "Popen", return_value=crash_proc), \
                 mock.patch.object(tunnel, "DNS_CHECK_INTERVAL_SECS", 0.02), \
                 mock.patch.object(tunnel, "check_hostname_dns_ready", side_effect=count_dns):
                mgr.start(mode="quick")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and mgr.status()["status"] != "error":
                    time.sleep(0.02)
                self.assertEqual(mgr.status()["status"], "error")
                time.sleep(0.08)
                snap = calls
                time.sleep(0.08)
                self.assertEqual(calls, snap, "DNS watcher kept polling after tunnel crashed")

            # 2. Hanging DNS resolution times out and terminates cloudflared
            stuck_proc = _FakeCloudflaredProc([
                "INF |  https://stuck-dns-2.trycloudflare.com  |",
                "INF Registered tunnel connection connIndex=0 location=sin19 protocol=http2",
            ])
            with mock.patch.object(tunnel.subprocess, "Popen", return_value=stuck_proc), \
                 mock.patch.object(tunnel, "DNS_CHECK_INTERVAL_SECS", 0.02), \
                 mock.patch.object(tunnel, "DNS_WAIT_TIMEOUT_SECS", 0.12), \
                 mock.patch.object(tunnel, "check_hostname_dns_ready", return_value=False):
                mgr.start(mode="quick")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and mgr.status()["status"] != "error":
                    time.sleep(0.02)
                self.assertEqual(mgr.status()["status"], "error")
                self.assertTrue(stuck_proc.terminated or stuck_proc.killed)

    def test_logout_cancels_inflight_named_tunnel_creation(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-cancel-") as tmp:
            fake_exe = os.path.join(tmp, "cloudflared")
            Path(fake_exe).write_bytes(b"#!/bin/sh\n")
            cfg = SimpleNamespace(data_dir=tmp, port=18610, cloudflared_bin=fake_exe)
            mgr = tunnel.TunnelManager(cfg)
            os.makedirs(mgr.cf_dir, exist_ok=True)
            Path(mgr.cert_path).write_text(_make_fake_cert_pem(), encoding="utf-8")

            def slow_create(cmd, env, timeout=30.0):
                if "create" in cmd:
                    cred_idx = cmd.index("--cred-file") + 1
                    Path(cmd[cred_idx]).write_text(
                        json.dumps({"TunnelID": "22222222-3333-4444-5555-666666666666"}),
                        encoding="utf-8",
                    )
                    # User logs out while CLI create is in flight
                    mgr.logout_cf()
                    return 0, '{"id":"22222222-3333-4444-5555-666666666666"}'
                raise AssertionError("route dns should not run after logout")

            with mock.patch.object(mgr, "_run_cf_cli", side_effect=slow_create):
                mgr.start(mode="domain", hostname="cancel.example.com")
                time.sleep(0.15)
            self.assertEqual(mgr.status()["status"], "stopped")
            self.assertFalse(os.path.exists(mgr.cred_path))
            self.assertEqual(mgr._tunnel_id, "")


class TunnelAsgiGuardTests(unittest.TestCase):
    def test_asgi_admin_guard_and_public_base(self):
        asyncio.run(self._run_asgi_checks())

    async def _run_asgi_checks(self):
        with tempfile.TemporaryDirectory(prefix="muse-tunnel-asgi-") as home:
            prev_env = {
                k: os.environ.get(k)
                for k in ("MUSE2API_HOME", "MUSE2API_PROFILE_ROOT", "MUSE2API_KEY", "MUSE2API_PUBLIC_BASE")
            }
            os.environ.update(
                MUSE2API_HOME=home,
                MUSE2API_PROFILE_ROOT=home,
                MUSE2API_KEY="m2a_tunnel_test_key",
                MUSE2API_PUBLIC_BASE="",
            )
            try:
                for name in ("muse2api.config", "muse2api.store", "muse2api.engine", "muse2api.cdp", "muse2api.tunnel"):
                    sys.modules.pop(name, None)
                spec = importlib.util.spec_from_file_location("tunnel_asgi_target", ROOT / "src" / "muse2api" / "app.py")
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)
                app = mod.app
                auth_hdr = {"Authorization": "Bearer m2a_tunnel_test_key"}

                # 1. Tunnel OFF: CF-Connecting-IP is NOT blocked by built-in tunnel guard
                st, _ = await _asgi_http(
                    app,
                    "GET",
                    "/admin/status",
                    headers={**auth_hdr, "cf-connecting-ip": "203.0.113.9"},
                )
                self.assertEqual(st, 200)

                # 2. Tunnel in waiting_dns already blocks remote /admin
                with mod.tunnel_mgr._lock:
                    mod.tunnel_mgr._status = "waiting_dns"
                    mod.tunnel_mgr._mode = "quick"
                    mod.tunnel_mgr._quick_url = "https://bright-fox-9.trycloudflare.com"
                    mod.tunnel_mgr._allow_remote_admin = False

                cf_hdr = {**auth_hdr, "cf-connecting-ip": "198.51.100.22", "host": "bright-fox-9.trycloudflare.com"}
                st, _ = await _asgi_http(app, "GET", "/admin", headers=cf_hdr)
                self.assertEqual(st, 403)

                # 3. Tunnel running: feeds /admin/apikey and media_url(), blocks /admin & WS, allows /v1/*
                with mod.tunnel_mgr._lock:
                    mod.tunnel_mgr._status = "running"
                    mod.tunnel_mgr._dns_ready = True

                st, body = await _asgi_http(app, "GET", "/admin/apikey", headers=auth_hdr)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body)["base_url"], "https://bright-fox-9.trycloudflare.com/v1")
                self.assertEqual(
                    mod.media_url("clip.mp4"),
                    "https://bright-fox-9.trycloudflare.com/v1/media/clip.mp4",
                )

                for blocked_path in ("/", "/admin", "/admin/status", "/admin/apikey", "/admin/tunnel", "/v1/../admin", "/mcp/../admin", "/mcp/extra", "//admin", "/guided-login/abc"):
                    st, _ = await _asgi_http(app, "GET", blocked_path, headers=cf_hdr)
                    self.assertEqual(st, 403, f"Expected 403 for tunneled {blocked_path}, got {st}")

                ws_msgs = await _asgi_ws(app, "/admin/guided-login/ws/abc", headers=cf_hdr)
                self.assertEqual(ws_msgs, [{"type": "websocket.close", "code": 1008}])

                for ok_path in ("/healthz", "/readyz", "/v1/models"):
                    st, _ = await _asgi_http(app, "GET", ok_path, headers=cf_hdr)
                    self.assertEqual(st, 200, f"Expected 200 for tunneled {ok_path}, got {st}")

                mcp_payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
                st, body = await _asgi_http(app, "POST", "/mcp", headers=cf_hdr, body=mcp_payload)
                self.assertEqual(st, 200, f"Expected 200 for authenticated tunneled /mcp, got {st}")
                self.assertIn("muse_generate_image", body.decode("utf-8"))

                st, _ = await _asgi_http(
                    app,
                    "POST",
                    "/mcp",
                    headers={"cf-connecting-ip": "198.51.100.22", "host": "bright-fox-9.trycloudflare.com"},
                    body=mcp_payload,
                )
                self.assertEqual(st, 401, f"Expected 401 for unauthenticated tunneled /mcp, got {st}")

                st, _ = await _asgi_http(app, "GET", "/admin/tunnel", headers={**auth_hdr, "host": "127.0.0.1:18610"})
                self.assertEqual(st, 200)

                # 4. Enabling allow_remote_admin permits /admin over tunnel immediately
                st, _ = await _asgi_http(
                    app,
                    "PUT",
                    "/admin/tunnel/config",
                    headers=auth_hdr,
                    body=json.dumps({"allow_remote_admin": True}).encode(),
                )
                self.assertEqual(st, 200)
                st, _ = await _asgi_http(app, "GET", "/admin/status", headers=cf_hdr)
                self.assertEqual(st, 200)

                # 4b. Remote brute-force over tunnel rate-limits that CF IP without locking out localhost admin
                for _ in range(10):
                    st, _ = await _asgi_http(
                        app,
                        "POST",
                        "/admin/auth/login",
                        headers={"cf-connecting-ip": "198.51.100.77", "host": "bright-fox-9.trycloudflare.com"},
                        body=json.dumps({"secret": "wrong"}).encode(),
                    )
                    self.assertEqual(st, 401)
                st_remote_locked, _ = await _asgi_http(
                    app,
                    "POST",
                    "/admin/auth/login",
                    headers={"cf-connecting-ip": "198.51.100.77", "host": "bright-fox-9.trycloudflare.com"},
                    body=json.dumps({"secret": "m2a_tunnel_test_key"}).encode(),
                )
                self.assertEqual(st_remote_locked, 429)
                st_local_ok, _ = await _asgi_http(
                    app,
                    "POST",
                    "/admin/auth/login",
                    headers={"host": "127.0.0.1:18610"},
                    body=json.dumps({"secret": "m2a_tunnel_test_key"}).encode(),
                )
                self.assertEqual(st_local_ok, 200)

                # 5. Stopping tunnel clears active base_url
                st, _ = await _asgi_http(app, "POST", "/admin/tunnel/stop", headers=auth_hdr)
                self.assertEqual(st, 200)
                st, body = await _asgi_http(app, "GET", "/admin/apikey", headers=auth_hdr)
                self.assertEqual(st, 200)
                self.assertEqual(json.loads(body)["base_url"], "")
            finally:
                for k, v in prev_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v


if __name__ == "__main__":
    unittest.main()

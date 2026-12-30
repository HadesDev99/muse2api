"""Unit tests for GET/PUT /admin/runtime-settings persistence and live effect."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
HOME = tempfile.TemporaryDirectory(prefix="muse-runtime-settings-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="runtime-test-key",
    MUSE2API_AUTO_UPDATE="0",
)
from muse2api import app  # noqa: E402


async def _asgi_req(method: str, path: str, payload: dict | None = None, key: str = "runtime-test-key"):
    raw_headers = [(b"content-type", b"application/json")]
    if key:
        raw_headers.append((b"authorization", f"Bearer {key}".encode("utf-8")))
    body = json.dumps(payload).encode("utf-8") if payload is not None else b""
    sent = False
    status = 500
    out_chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            out_chunks.append(msg.get("body", b""))

    await app.app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 18610),
        },
        receive,
        send,
    )
    return status, b"".join(out_chunks).decode("utf-8", "replace")


class RuntimeSettingsTests(unittest.TestCase):
    def test_auth_required_and_live_persistence(self):
        st_unauth, _ = asyncio.run(_asgi_req("GET", "/admin/runtime-settings", key="wrong"))
        self.assertEqual(st_unauth, 401)

        st0, b0 = asyncio.run(_asgi_req("GET", "/admin/runtime-settings"))
        self.assertEqual(st0, 200, b0)
        initial = json.loads(b0)["settings"]
        self.assertIn("tool_protocol", initial)
        self.assertIn("mcp_enabled", initial)

        st_put, b_put = asyncio.run(
            _asgi_req(
                "PUT",
                "/admin/runtime-settings",
                {
                    "tool_protocol": True,
                    "stream_reasoning": False,
                    "thread_cache_enabled": False,
                    "auto_delete_threads": False,
                    "mcp_enabled": False,
                    "estimate_usage": True,
                    "max_concurrency": 12,
                    "queue_timeout": 1800,
                    "image_timeout": 180,
                    "video_timeout": 720,
                    "chat_timeout": 240,
                    "video_hedge": False,
                    "busy_retries": 5,
                    "keepalive_disabled_accounts": True,
                    "keepalive_interval_min": 10,
                    "auto_relogin_batch_size": 8,
                    "auto_relogin_concurrency": 6,
                    "auto_relogin_cooldown_hours": 3,
                    "save_media": False,
                    "media_retention_days": 7,
                    "max_tasks": 1200,
                    "public_base": "https://api.example.com/v1/",
                },
            )
        )
        self.assertEqual(st_put, 200, b_put)
        data = json.loads(b_put)
        self.assertTrue(data["ok"])
        self.assertEqual(data["base_url"], "https://api.example.com/v1")
        s = data["settings"]
        self.assertTrue(s["tool_protocol"])
        self.assertTrue(app.CFG.tool_protocol)
        self.assertFalse(app.CFG.stream_reasoning)
        self.assertFalse(app.CFG.mcp_enabled)
        self.assertTrue(app.CFG.estimate_usage)
        self.assertEqual(s["max_concurrency"], 12)
        self.assertEqual(app.CFG.max_concurrency, 12)
        self.assertEqual(app.GEN_LOCK.limit, 12)
        self.assertEqual(app.QUEUE_POLICY.settings()["queue_timeout"], 1800)
        self.assertEqual(app.CFG.image_timeout, 180)
        self.assertEqual(app.CFG.video_timeout, 720)
        self.assertEqual(app.CFG.chat_timeout, 240)
        self.assertFalse(app.VIDEO_HEDGE)
        self.assertEqual(app.BUSY_RETRIES, 5)
        self.assertTrue(app.CFG.keepalive_disabled_accounts)
        self.assertEqual(s["keepalive_interval_min"], 10)
        self.assertEqual(app.CFG.keepalive_interval_min, 10)
        self.assertEqual(app._keepalive_interval_sec(), 600)
        self.assertEqual(s["auto_relogin_batch_size"], 8)
        self.assertEqual(app.CFG.auto_relogin_batch_size, 8)
        self.assertEqual(app._auto_relogin_batch_size(), 8)
        self.assertEqual(s["auto_relogin_concurrency"], 6)
        self.assertEqual(app.CFG.auto_relogin_concurrency, 6)
        self.assertEqual(app._auto_relogin_concurrency(), 6)
        self.assertEqual(s["auto_relogin_cooldown_hours"], 3)
        self.assertEqual(app.CFG.auto_relogin_cooldown_hours, 3)
        self.assertEqual(app._auto_relogin_cooldown_sec(), 10800)
        self.assertFalse(s["save_media"])
        self.assertFalse(app.CFG.save_media)
        self.assertEqual(app.CFG.media_retention_days, 7)
        self.assertEqual(app.CFG.max_tasks, 1200)
        self.assertEqual(app.CFG.public_base, "https://api.example.com")

        # Verify MCP gate responds immediately when mcp_enabled=False
        st_mcp, _ = asyncio.run(
            _asgi_req("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        )
        self.assertEqual(st_mcp, 404)

        # Verify live tool_protocol=True takes effect on /v1/chat/completions without custom header
        app.store.accounts = []
        app.store.add_account({"hatch_sess": "s1"}, "acct-rt")

        def fake_stream(cookies, prompt, expires, timeout, account_id=None,
                        reference_images=None, session_id=None, turn_meta=None):
            if "Available operations for the downstream app" in prompt:
                yield json.dumps({"mode": "op", "ops": [{"name": "ping", "args": {}}]})
            else:
                yield "plain"

        with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            st_chat, b_chat = asyncio.run(
                _asgi_req(
                    "POST",
                    "/v1/chat/completions",
                    {
                        "model": "muse-spark",
                        "messages": [{"role": "user", "content": "Ping"}],
                        "tools": [{"type": "function", "function": {"name": "ping", "parameters": {"type": "object"}}}],
                    },
                )
            )
        self.assertEqual(st_chat, 200, b_chat)
        self.assertEqual(json.loads(b_chat)["choices"][0]["finish_reason"], "tool_calls")

        # Verify disk persistence reloads into a fresh RuntimeSettingsManager instance
        app.CFG.tool_protocol = False
        app.CFG.max_concurrency = 2
        app.GEN_LOCK.set_limit(2)
        reloaded = app.RuntimeSettingsManager(app.RUNTIME_SETTINGS.path)
        self.assertTrue(reloaded.snapshot()["tool_protocol"])
        self.assertTrue(app.CFG.tool_protocol)
        self.assertEqual(reloaded.snapshot()["max_concurrency"], 12)
        self.assertEqual(app.CFG.max_concurrency, 12)
        self.assertEqual(app.GEN_LOCK.limit, 12)
        self.assertEqual(reloaded.snapshot()["keepalive_interval_min"], 10)
        self.assertEqual(reloaded.snapshot()["auto_relogin_batch_size"], 8)
        self.assertEqual(reloaded.snapshot()["auto_relogin_concurrency"], 6)
        self.assertEqual(reloaded.snapshot()["auto_relogin_cooldown_hours"], 3)

        for field_name, bad_vals in (
            ("keepalive_interval_min", (0, 1441)),
            ("auto_relogin_batch_size", (0, 51)),
            ("auto_relogin_concurrency", (0, 11)),
            ("auto_relogin_cooldown_hours", (0, 169)),
        ):
            for bad_val in bad_vals:
                st_bad_ka, _ = asyncio.run(
                    _asgi_req("PUT", "/admin/runtime-settings", {field_name: bad_val})
                )
                self.assertEqual(st_bad_ka, 422, f"Expected 422 for {field_name}={bad_val}")

        st_hi_c, b_hi_c = asyncio.run(
            _asgi_req("PUT", "/admin/runtime-settings", {"max_concurrency": 2000})
        )
        self.assertEqual(st_hi_c, 200, b_hi_c)
        self.assertEqual(app.CFG.max_concurrency, 2000)
        self.assertEqual(app.GEN_LOCK.limit, 2000)
        asyncio.run(_asgi_req("PUT", "/admin/runtime-settings", {"max_concurrency": 12}))

        for bad_conc in (0, 10001):
            st_bad_c, _ = asyncio.run(
                _asgi_req("PUT", "/admin/runtime-settings", {"max_concurrency": bad_conc})
            )
            self.assertEqual(st_bad_c, 422, f"Expected 422 for max_concurrency={bad_conc}")

        # Reject invalid URL, invalid port, embedded credentials, or query strings
        for bad_url in (
            "ftp://bad.host",
            "https://api.example.com:99999",
            "https://user:pass@api.example.com",
            "https://api.example.com?x=1",
        ):
            st_bad, _ = asyncio.run(
                _asgi_req("PUT", "/admin/runtime-settings", {"public_base": bad_url})
            )
            self.assertEqual(st_bad, 422, f"Expected 422 for {bad_url}")

        # Verify failed disk write leaves in-memory CFG unchanged (no split-brain state)
        prev_timeout = app.CFG.chat_timeout
        with patch.object(app.RUNTIME_SETTINGS, "_write_locked", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                app.RUNTIME_SETTINGS.update(app.RuntimeSettingsPatch(chat_timeout=111))
        self.assertEqual(app.CFG.chat_timeout, prev_timeout)

        # Verify queue_timeout persists only in runtime-settings.json (no duplicate generation-queue.json)
        self.assertFalse(os.path.exists(str(app.QUEUE_POLICY.path)))
        st_q, b_q = asyncio.run(_asgi_req("PUT", "/admin/generation-queue", {"queue_timeout": 900}))
        self.assertEqual(st_q, 200, b_q)
        self.assertEqual(json.loads(b_q)["queue_timeout"], 900)
        self.assertFalse(os.path.exists(str(app.QUEUE_POLICY.path)))
        self.assertEqual(app.RUNTIME_SETTINGS.snapshot()["queue_timeout"], 900)

        # Verify overrides list + POST /admin/runtime-settings/reset restores defaults and removes JSON file
        st_g, b_g = asyncio.run(_asgi_req("GET", "/admin/runtime-settings"))
        self.assertEqual(st_g, 200)
        self.assertIn("queue_timeout", json.loads(b_g)["overrides"])
        self.assertIn("max_tasks", json.loads(b_g)["overrides"])

        st_rst, b_rst = asyncio.run(_asgi_req("POST", "/admin/runtime-settings/reset"))
        self.assertEqual(st_rst, 200, b_rst)
        rst_data = json.loads(b_rst)
        self.assertTrue(rst_data["ok"])
        self.assertEqual(rst_data["overrides"], [])
        self.assertFalse(os.path.exists(app.RUNTIME_SETTINGS.path))
        self.assertEqual(app.QUEUE_POLICY.settings()["queue_timeout"], 3600)
        self.assertFalse(hasattr(app.CFG, "keep_threads"))

    def test_save_media_disabled_prunes_ephemeral_and_sync_b64(self):
        import time

        os.makedirs(app.CFG.media_dir, exist_ok=True)
        old_file = os.path.join(app.CFG.media_dir, "old_relay.mp4")
        fresh_file = os.path.join(app.CFG.media_dir, "fresh_relay.mp4")
        b64_file = os.path.join(app.CFG.media_dir, "sync_b64.webp")
        for path in (old_file, fresh_file, b64_file):
            with open(path, "wb") as f:
                f.write(b"media-bytes")
        old_ts = time.time() - (app._EPHEMERAL_MEDIA_TTL + 120)
        os.utime(old_file, (old_ts, old_ts))

        prev_save = app.CFG.save_media
        prev_ret = app.CFG.media_retention_days
        try:
            # Keep-forever (save_media=True, media_retention_days=0) must not delete old files
            app.CFG.save_media = True
            app.CFG.media_retention_days = 0
            self.assertEqual(app._cleanup_ephemeral_media_sync(), 0)
            app._cleanup_storage_sync()
            self.assertTrue(os.path.isfile(old_file))

            # Sync b64_json keeps local file while save_media=True
            res_keep = app._image_response(
                app.ImageRequest(prompt="test", response_format="b64_json"),
                {"filename": "sync_b64.webp", "path": b64_file, "size": 11, "kind": "image"},
                cleanup_b64=True,
            )
            self.assertIn("b64_json", res_keep["data"][0])
            self.assertTrue(os.path.isfile(b64_file))

            # Turning save_media off prunes files older than ephemeral TTL even when retention_days=0
            app.CFG.save_media = False
            removed = app._cleanup_ephemeral_media_sync()
            self.assertGreaterEqual(removed, 1)
            self.assertFalse(os.path.isfile(old_file))
            self.assertTrue(os.path.isfile(fresh_file))

            # Sync b64_json removes the temp file immediately when save_media=False
            res_drop = app._image_response(
                app.ImageRequest(prompt="test", response_format="b64_json"),
                {"filename": "sync_b64.webp", "path": b64_file, "size": 11, "kind": "image"},
                cleanup_b64=True,
            )
            self.assertIn("b64_json", res_drop["data"][0])
            self.assertFalse(os.path.isfile(b64_file))
        finally:
            app.CFG.save_media = prev_save
            app.CFG.media_retention_days = prev_ret
            for path in (old_file, fresh_file, b64_file):
                if os.path.exists(path):
                    os.remove(path)


if __name__ == "__main__":
    unittest.main()

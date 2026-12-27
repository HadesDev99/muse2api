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


if __name__ == "__main__":
    unittest.main()

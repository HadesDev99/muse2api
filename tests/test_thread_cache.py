import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO_ROOT, "src"))
sys.path.insert(0, _REPO_ROOT)

os.environ["MUSE2API_DATA_DIR"] = tempfile.mkdtemp(prefix="muse2api_tc_")
os.environ["MUSE2API_KEY"] = "tc-test-key"

from muse2api import app
from muse2api import noise_client
from muse2api.thread_cache import ThreadCache


async def _asgi_post(path: str, payload: dict, headers: dict[str, str] | None = None):
    raw_headers = [(b"content-type", b"application/json"), (b"x-api-key", b"tc-test-key")]
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), v.encode()))
    body = json.dumps(payload).encode("utf-8")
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
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8000),
        },
        receive,
        send,
    )
    return status, b"".join(out_chunks).decode("utf-8", "replace")


class ThreadCacheUnitTests(unittest.TestCase):
    def test_prefix_match_resync_ttl_and_eviction(self):
        clock = [1000.0]
        cache = ThreadCache(max_entries=2, ttl_seconds=60, now_fn=lambda: clock[0])

        m1 = [{"role": "user", "content": "hi"}]
        m2 = m1 + [{"role": "assistant", "content": "hello"}, {"role": "user", "content": "next"}]
        self.assertEqual(cache.remember("s1", "a1", m1, "chat:muse-spark", baseline_seq=2, session_key="conv-1"), [])

        hit, resync, expired = cache.find(m2, "chat:muse-spark", session_key="conv-1")
        self.assertIsNotNone(hit)
        self.assertFalse(resync)
        self.assertEqual(expired, [])
        self.assertEqual(hit.session_id, "s1")
        self.assertEqual(hit.messages_count, 1)

        # In-flight lock prevents concurrent callers from sharing one session
        locked_hit, _, _ = cache.find(m2, "chat:muse-spark", mark_in_flight=True)
        self.assertIsNotNone(locked_hit)
        concurrent_hit, _, _ = cache.find(m2, "chat:muse-spark", mark_in_flight=True)
        self.assertIsNone(concurrent_hit)
        cache.release(locked_hit.session_id)
        unlocked_hit, _, _ = cache.find(m2, "chat:muse-spark")
        self.assertIsNotNone(unlocked_hit)

        # Rewound/diverged history with same session_key triggers resync
        rewound = [{"role": "user", "content": "different branch"}]
        hit2, resync2, _ = cache.find(rewound, "chat:muse-spark", session_key="conv-1")
        self.assertIsNotNone(hit2)
        self.assertTrue(resync2)
        self.assertEqual(hit2.session_id, "s1")

        # LRU eviction when max_entries=2 exceeded
        clock[0] += 5
        cache.remember("s2", "a1", [{"role": "user", "content": "two"}], "chat:muse-spark", baseline_seq=1)
        clock[0] += 5
        evicted = cache.remember("s3", "a2", [{"role": "user", "content": "three"}], "chat:muse-spark", baseline_seq=1)
        self.assertEqual([e.session_id for e in evicted], ["s1"])

        # TTL expiration
        clock[0] += 120
        hit3, _, expired3 = cache.find(m2, "chat:muse-spark")
        self.assertIsNone(hit3)
        self.assertEqual({e.session_id for e in expired3}, {"s2", "s3"})


class NoiseClientSessionTests(unittest.TestCase):
    def test_delete_session_retries_on_409(self):
        client = noise_client.NoiseClient(app.engine, {"hatch_sess": "x"})
        calls = []

        def fake_req(verb, path, json_body=None, timeout=15.0):
            calls.append((verb, path, json_body))
            if len(calls) == 1:
                return 409, [], b'{"error":"busy"}'
            return 200, [], b'{"ok":true}'

        with patch("muse2api.rust_bridge.is_running", return_value=False), \
             patch.object(noise_client.time, "sleep", return_value=None), \
             patch.object(client, "connect", return_value=None), \
             patch.object(client, "request", side_effect=fake_req), \
             patch.object(client, "release_to_pool", return_value=None), \
             patch.object(client, "close", return_value=None):
            self.assertTrue(client.delete_session("sess-409"))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], "/api/session/delete")

    def test_delete_session_returns_rust_false_without_python_retry(self):
        client = noise_client.NoiseClient(app.engine, {"hatch_sess": "x"})
        with patch("muse2api.rust_bridge.is_running", return_value=True), \
             patch.object(client, "_fetch_credentials", return_value={"vm_id": "v", "token": "t"}), \
             patch("muse2api.rust_bridge.delete_session_via_rust", return_value=False) as mock_rust, \
             patch.object(client, "connect") as mock_conn:
            self.assertFalse(client.delete_session("sess-false"))
        mock_rust.assert_called_once()
        mock_conn.assert_not_called()

    def test_prefix_digest_matches_model_dump_and_dict(self):
        class FakeMessage:
            def __init__(self, **fields):
                self._fields = fields

            def model_dump(self, exclude_none=True):
                if exclude_none:
                    return {k: v for k, v in self._fields.items() if v is not None}
                return dict(self._fields)

        cache = ThreadCache(max_entries=4, ttl_seconds=60)
        stored = [
            FakeMessage(role="user", content="Hello", name=None, tool_calls=None, tool_call_id=None),
            {"role": "assistant", "content": "ok-1"},
        ]
        lookup = [
            FakeMessage(role="user", content="Hello", name=None, tool_calls=None, tool_call_id=None),
            FakeMessage(role="assistant", content="ok-1", name=None, tool_calls=None, tool_call_id=None),
            FakeMessage(role="user", content="Follow up", name=None, tool_calls=None, tool_call_id=None),
        ]
        cache.remember("s-norm", "a1", stored, "chat:muse-spark:tp=0:st=0", baseline_seq=2)
        hit, is_resync, _ = cache.find(lookup, "chat:muse-spark:tp=0:st=0")
        self.assertIsNotNone(hit)
        self.assertFalse(is_resync)
        self.assertEqual(hit.session_id, "s-norm")

    def test_generate_handles_seq_events_without_name_error(self):
        client = noise_client.NoiseClient(app.engine, {"hatch_sess": "x"})
        nd = json.dumps({"seq": 5, "event": "delta.presentation", "payload": {"data": {"images": [{"path": "workspace/out.png"}]}}}) + "\n"
        with patch("muse2api.rust_bridge.is_running", return_value=False), \
             patch.object(client, "connect", return_value=None), \
             patch.object(client, "_prepare_items", return_value=([{"type": "text", "text": "draw a cat"}], set(), [])), \
             patch.object(client, "_post_chat_stream", return_value="sess-img"), \
             patch.object(client, "_open_subscribe", return_value=(3, nd)), \
             patch.object(client, "_send_reset", return_value=None), \
             patch.object(client, "_download_candidate", return_value={"path": "/tmp/out.png", "kind": "image"}), \
             patch.object(client, "release_to_pool", return_value=None), \
             patch.object(client, "close", return_value=None):
            res = client.generate("draw a cat", expect="image", timeout=5.0)
        self.assertEqual(res["path"], "/tmp/out.png")

    def test_chat_stream_filters_baseline_seq_and_populates_turn_meta(self):
        client = noise_client.NoiseClient(app.engine, {"hatch_sess": "x"})
        nd_lines = [
            json.dumps({"seq": 1, "event": "delta.text_append", "payload": {"text": "old", "message_id": "m1"}}),
            json.dumps({"seq": 2, "event": "delta.text_append", "payload": {"text": "old reply", "message_id": "m1"}}),
            json.dumps({"seq": 3, "event": "delta.text_append", "payload": {"text": "fresh ", "message_id": "m2"}}),
            json.dumps({"seq": 4, "event": "delta.text_append", "payload": {"text": "answer", "message_id": "m2"}}),
            json.dumps({"seq": 4, "event": "task.status", "payload": {"status": "completed", "active_subagent_count": 0}}),
        ]
        nd_body = "\n".join(nd_lines) + "\n"
        meta = {}

        with patch("muse2api.rust_bridge.is_running", return_value=False), \
             patch.object(client, "connect", return_value=None), \
             patch.object(client, "_prepare_items", return_value=([{"type": "text", "text": "new prompt"}], set(), [])), \
             patch.object(client, "_post_chat_stream", return_value="sess-existing"), \
             patch.object(client, "_open_subscribe", return_value=(7, nd_body)), \
             patch.object(client, "_send_reset", return_value=None), \
             patch.object(client, "release_to_pool", return_value=None), \
             patch.object(client, "close", return_value=None):
            chunks = list(client.chat_stream(
                "new prompt",
                session_id="sess-existing",
                baseline_seq=2,
                turn_meta=meta,
            ))

        self.assertEqual("".join(chunks), "fresh answer")
        self.assertEqual(meta, {"session_id": "sess-existing", "seq": 4})


class AppThreadCacheIntegrationTests(unittest.TestCase):
    def setUp(self):
        app.THREAD_CACHE.clear()
        app.store.accounts = []
        app.store.tasks = {}
        self.a1 = app.store.add_account({"hatch_sess": "s1"}, "acct-1")
        self.a2 = app.store.add_account({"hatch_sess": "s2"}, "acct-2")

    def test_multiturn_reuse_and_session_gone_retry(self):
        recorded: list[dict] = []

        def fake_chat_stream(cookies, prompt, expires, timeout, account_id=None,
                             reference_images=None, session_id=None, baseline_seq=0,
                             turn_meta=None):
            recorded.append({
                "account_id": account_id,
                "prompt": prompt,
                "session_id": session_id,
                "baseline_seq": baseline_seq,
            })
            if session_id == "sess-1" and len(recorded) == 3:
                raise app.MuseGenerationError("session gone")
            if turn_meta is not None:
                turn_meta["session_id"] = session_id or f"sess-{len(recorded)}"
                turn_meta["seq"] = (baseline_seq or 0) + 2
            yield "ok-" + str(len(recorded))

        with patch.object(app, "safe_chat_stream", side_effect=fake_chat_stream), \
             patch.object(app, "_pick_chat_account", side_effect=lambda preferred_id=None: self.a1), \
             patch.object(app.CFG, "thread_cache_enabled", True), \
             patch.object(app.CFG, "auto_delete_threads", True), \
             patch.object(app.CFG, "keep_threads", False):
            # Turn 1
            st1, body1 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Hello"}],
            }))
            self.assertEqual(st1, 200, body1)
            self.assertIsNone(recorded[0]["session_id"])

            # Turn 2: reuses sess-1 with [CONVERSATION UPDATE]
            st2, body2 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [
                    {"role": "user", "content": "Hello"},
                    {"role": "assistant", "content": "ok-1"},
                    {"role": "user", "content": "Follow up"},
                ],
            }))
            self.assertEqual(st2, 200, body2)
            self.assertEqual(recorded[1]["session_id"], "sess-1")
            self.assertEqual(recorded[1]["baseline_seq"], 2)
            self.assertIn("[CONVERSATION UPDATE]", recorded[1]["prompt"])

            # Turn 3: cached sess-1 fails before yielding -> invalidates and retries fresh
            st3, body3 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [
                    {"role": "user", "content": "Hello"},
                    {"role": "assistant", "content": "ok-1"},
                    {"role": "user", "content": "Follow up"},
                    {"role": "assistant", "content": "ok-2"},
                    {"role": "user", "content": "Third"},
                ],
            }))
            self.assertEqual(st3, 200, body3)
            self.assertEqual(recorded[2]["session_id"], "sess-1")
            self.assertIsNone(recorded[3]["session_id"])
            self.assertNotIn("[CONVERSATION UPDATE]", recorded[3]["prompt"])

    def test_account_mismatch_falls_back_to_full_prompt_and_ephemeral_deletes(self):
        recorded: list[dict] = []
        deleted: list[tuple[str, str]] = []

        def fake_chat_stream(cookies, prompt, expires, timeout, account_id=None,
                             reference_images=None, session_id=None, baseline_seq=0,
                             turn_meta=None):
            recorded.append({"account_id": account_id, "prompt": prompt, "session_id": session_id})
            if turn_meta is not None:
                turn_meta["session_id"] = "sess-eph"
                turn_meta["seq"] = 2
            yield "reply"

        def fake_delete(cookies, sid, expires=None, account_id=None):
            deleted.append((account_id, sid))
            return True

        # Account mismatch fallback: cached on a1, but _pick_chat_account returns a2
        app.THREAD_CACHE.remember(
            "sess-a1", self.a1["id"],
            [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}],
            "chat:muse-spark:tp=0:st=0", baseline_seq=2,
        )
        with patch.object(app, "safe_chat_stream", side_effect=fake_chat_stream), \
             patch.object(app, "_pick_chat_account", return_value=self.a2), \
             patch.object(app.CFG, "thread_cache_enabled", True):
            st_mm, body_mm = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [
                    {"role": "user", "content": "Hi"},
                    {"role": "assistant", "content": "Hello"},
                    {"role": "user", "content": "Next"},
                ],
            }))
            self.assertEqual(st_mm, 200, body_mm)
        self.assertIsNone(recorded[0]["session_id"])
        self.assertNotIn("[CONVERSATION UPDATE]", recorded[0]["prompt"])
        self.assertIn("Next", recorded[0]["prompt"])

        recorded.clear()
        with patch.object(app, "safe_chat_stream", side_effect=fake_chat_stream), \
             patch.object(app.engine, "delete_chat_session", side_effect=fake_delete), \
             patch.object(app.CFG, "thread_cache_enabled", False), \
             patch.object(app.CFG, "auto_delete_threads", True), \
             patch.object(app.CFG, "keep_threads", False):
            st, body = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Ephemeral"}],
            }))
            self.assertEqual(st, 200, body)
        # Wait briefly for daemon delete thread
        import time
        for _ in range(20):
            if deleted:
                break
            time.sleep(0.02)
        self.assertEqual(len(deleted), 1)
        self.assertEqual(deleted[0][1], "sess-eph")


if __name__ == "__main__":
    unittest.main()

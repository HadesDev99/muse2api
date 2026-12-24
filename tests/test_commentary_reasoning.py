"""Tests for filtering Muse commentary and agent.status into reasoning_content / thinking."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="m2a-commentary-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="test-key",
    MUSE2API_AUTO_UPDATE="0",
    MUSE2API_RUST_WORKER="0",
)

from muse2api import app  # noqa: E402
from muse2api.engine import MuseEngine  # noqa: E402
from muse2api.noise_client import NoiseClient  # noqa: E402
from muse2api import rust_bridge  # noqa: E402

AUTH = {"Authorization": "Bearer test-key"}


class _FakeNoiseClient(NoiseClient):
    def __init__(self, ndjson_lines: list[str] | None = None, history_events: list[dict] | None = None):
        super().__init__(MuseEngine(app.CFG), {"hatch_sess": "s"}, account_id="acc1")
        self._nd_bytes = ("\n".join(ndjson_lines or []) + "\n").encode("utf-8") if ndjson_lines else b""
        self._history_events = history_events or []
        self._recv_called = False

    def connect(self, reuse_pool: bool = True):
        return None

    def release_to_pool(self):
        return None

    def close(self):
        return None

    def _send_reset(self, stream_id: int, code: int = 0, reason: str = "done"):
        return None

    def _post_chat_stream(self, items: list[dict], session_id: str, timeout: float = 30.0) -> str:
        return session_id

    def _open_subscribe(self, session_id: str, timeout: float = 15.0):
        if not self._nd_bytes:
            return None
        return 7, self._nd_bytes.decode("utf-8")

    def _recv_frame(self, timeout: float = 30.0):
        if not self._recv_called:
            self._recv_called = True
            return {
                "stream_id": 7,
                "kind": "body_chunk",
                "body_chunk": {"data": self._nd_bytes, "end_body": True},
            }
        raise TimeoutError("eof")

    def request(self, verb: str, path: str, json_body: dict | None = None, timeout: float = 30.0):
        if path.startswith("/chat/history"):
            body = json.dumps({"result": {"chat_events": self._history_events}}).encode("utf-8")
            return 200, [], body
        return 200, [], b"{}"

    def _is_daemon_turn_idle(self) -> bool:
        return True


class CommentaryFilteringTests(unittest.TestCase):
    def test_noise_client_filters_commentary_and_emits_reasoning(self):
        lines = [
            json.dumps({"event": "agent.status", "payload": {"activity_text": "is working", "activity_code": "working"}}),
            json.dumps({"event": "agent.status", "payload": {"activity_text": "Checking memory first", "activity_code": "search"}}),
            json.dumps({"event": "delta.message_start", "payload": {"message_id": "m_comm", "metadata": {"message_kind": "commentary"}}}),
            json.dumps({"event": "delta.text_append", "payload": {"message_id": "m_comm", "text": "Checking memory...", "metadata": {"message_kind": "commentary"}}}),
            json.dumps({"event": "delta.message_done", "payload": {"message_id": "m_comm", "display_text": "Checking memory...", "metadata": {"recipient": "commentary"}}}),
            json.dumps({"event": "delta.message_start", "payload": {"message_id": "m_ans", "role": "assistant"}}),
            json.dumps({"event": "delta.text_append", "payload": {"message_id": "m_ans", "text": "Final "}}),
            json.dumps({"event": "delta.text_append", "payload": {"message_id": "m_ans", "text": "answer."}}),
            json.dumps({"event": "task.status", "payload": {"status": "completed", "active_subagent_count": 0}}),
        ]

        client_plain = _FakeNoiseClient(lines)
        plain_out = "".join(client_plain.chat_stream("hi", timeout=10))
        self.assertEqual(plain_out, "Final answer.")

        client_events = _FakeNoiseClient(lines)
        events = list(client_events.chat_stream("hi", timeout=10, emit_events=True))
        self.assertEqual(
            events,
            [
                ("reasoning", "Checking memory first"),
                ("reasoning", "Checking memory..."),
                ("text", "Final "),
                ("text", "answer."),
            ],
        )

    def test_history_fallback_skips_commentary(self):
        history = [
            {
                "event_name": "message.assistant",
                "display_text": "Checking memory first...",
                "display_text_ready": True,
                "payload": {"metadata": {"message_kind": "commentary"}},
            },
            {
                "event_name": "message.assistant",
                "display_text": "Clean answer",
                "display_text_ready": True,
                "payload": {"metadata": {"message_kind": "assistant"}},
            },
        ]
        client = _FakeNoiseClient(ndjson_lines=None, history_events=history)
        out = "".join(client.chat_stream("hi", timeout=10))
        self.assertEqual(out, "Clean answer")

    def test_rust_bridge_handles_reasoning_events(self):
        nd = (
            json.dumps({"type": "reasoning", "text": "Searching web"}) + "\n"
            + json.dumps({"type": "delta", "text": "Hello"}) + "\n"
            + json.dumps({"type": "done"}) + "\n"
        )

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                return None

            def iter_lines(self, decode_unicode=True):
                return iter(nd.splitlines())

        class _FakeSession:
            def post(self, *args, **kwargs):
                return _FakeResp()

        fake_client = _FakeNoiseClient()
        with patch.object(rust_bridge, "_get_session", return_value=_FakeSession()):
            plain = list(rust_bridge.chat_stream_via_rust(
                fake_client, {"vm_id": "v", "token": "t"}, "hi", 10, [], emit_events=False,
            ))
            self.assertEqual(plain, ["Hello"])
            events = list(rust_bridge.chat_stream_via_rust(
                fake_client, {"vm_id": "v", "token": "t"}, "hi", 10, [], emit_events=True,
            ))
            self.assertEqual(events, [("reasoning", "Searching web"), ("text", "Hello")])


class EndpointReasoningTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app.app)
        self.acc = {"id": "acc1", "cookies": {"hatch_sess": "s"}, "cookies_exp": {}}

    def test_chat_completions_reasoning_content_and_suppression(self):
        def fake_stream(*args, emit_events=False, **kwargs):
            if emit_events:
                yield ("reasoning", "Checking memory...")
                yield ("text", "42")
            else:
                yield "42"

        with patch.object(app, "_pick_chat_account", return_value=self.acc), \
             patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            r = self.client.post(
                "/v1/chat/completions",
                headers=AUTH,
                json={"model": "muse-spark", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r.status_code, 200)
            msg = r.json()["choices"][0]["message"]
            self.assertEqual(msg["content"], "42")
            self.assertEqual(msg["reasoning_content"], "Checking memory...")

            r_none = self.client.post(
                "/v1/chat/completions",
                headers=AUTH,
                json={
                    "model": "muse-spark",
                    "reasoning_effort": "none",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            self.assertEqual(r_none.status_code, 200)
            msg_none = r_none.json()["choices"][0]["message"]
            self.assertEqual(msg_none["content"], "42")
            self.assertNotIn("reasoning_content", msg_none)

            r_stream = self.client.post(
                "/v1/chat/completions",
                headers=AUTH,
                json={"model": "muse-spark", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r_stream.status_code, 200)
            body = r_stream.text
            self.assertIn("reasoning_content", body)
            self.assertIn('"content": "42"', body)

    def test_anthropic_messages_thinking_blocks(self):
        def fake_stream(*args, emit_events=False, **kwargs):
            yield ("reasoning", "Checking notes")
            yield ("text", "Done")

        with patch.object(app, "_pick_chat_account", return_value=self.acc), \
             patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            r = self.client.post(
                "/v1/messages",
                headers=AUTH,
                json={"model": "claude-3-5-sonnet-20241022", "messages": [{"role": "user", "content": "hi"}]},
            )
            self.assertEqual(r.status_code, 200)
            content = r.json()["content"]
            self.assertEqual(content[0], {"type": "thinking", "thinking": "Checking notes"})
            self.assertEqual(content[1], {"type": "text", "text": "Done"})

            r_s = self.client.post(
                "/v1/messages",
                headers=AUTH,
                json={
                    "model": "claude-3-5-sonnet-20241022",
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            self.assertEqual(r_s.status_code, 200)
            self.assertIn("thinking_delta", r_s.text)
            self.assertIn("text_delta", r_s.text)

    def test_responses_api_filters_commentary(self):
        def fake_stream(*args, emit_events=False, **kwargs):
            yield ("reasoning", "Working...")
            yield ("text", "Result")

        with patch.object(app, "_pick_chat_account", return_value=self.acc), \
             patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            r = self.client.post(
                "/v1/responses",
                headers=AUTH,
                json={"model": "muse-spark", "input": "hi"},
            )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["output"][0]["content"][0]["text"], "Result")

            r_s = self.client.post(
                "/v1/responses",
                headers=AUTH,
                json={"model": "muse-spark", "input": "hi", "stream": True},
            )
            self.assertEqual(r_s.status_code, 200)
            self.assertIn("response.reasoning_summary_text.delta", r_s.text)
            self.assertIn("response.output_text.delta", r_s.text)


if __name__ == "__main__":
    unittest.main()

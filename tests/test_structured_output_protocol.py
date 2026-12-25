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

os.environ["MUSE2API_DATA_DIR"] = tempfile.mkdtemp(prefix="muse2api_so_")
os.environ["MUSE2API_KEY"] = "so-test-key"

from muse2api import app
from muse2api.schema_validator import validate_json_schema


async def _asgi_post(path: str, payload: dict):
    raw_headers = [(b"content-type", b"application/json"), (b"x-api-key", b"so-test-key")]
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


class SchemaValidatorTests(unittest.TestCase):
    def test_bool_distinguished_from_int_and_nested_validation(self):
        schema = {
            "type": "object",
            "required": ["count", "tags", "status"],
            "additionalProperties": False,
            "properties": {
                "count": {"type": "integer", "minimum": 1},
                "score": {"type": "number"},
                "status": {"type": "string", "enum": ["ok", "fail"]},
                "tags": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                "meta": {"anyOf": [{"type": "null"}, {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}]},
            },
        }
        ok, errs = validate_json_schema({"count": True, "tags": ["a"], "status": "ok"}, schema)
        self.assertFalse(ok)
        self.assertTrue(any("integer" in e for e in errs))

        ok2, errs2 = validate_json_schema({"count": 2, "score": False, "tags": ["a"], "status": "ok"}, schema)
        self.assertFalse(ok2)
        self.assertTrue(any("number" in e for e in errs2))

        ok3, errs3 = validate_json_schema({"count": 2, "tags": ["a"], "status": "ok", "extra": 1}, schema)
        self.assertFalse(ok3)
        self.assertTrue(any("additional" in e for e in errs3))

        ok4, errs4 = validate_json_schema({"count": 2, "score": 1.5, "tags": ["a"], "status": "ok", "meta": {"id": "x"}}, schema)
        self.assertTrue(ok4, errs4)


class StructuredOutputAndToolProtocolTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.tasks = {}
        app.store.add_account({"hatch_sess": "s1"}, "acct-1")

    def test_structured_output_repair_loop_on_same_session(self):
        calls: list[dict] = []

        def fake_stream(cookies, prompt, expires, timeout, account_id=None,
                        reference_images=None, session_id=None, turn_meta=None):
            calls.append({"prompt": prompt, "session_id": session_id})
            if turn_meta is not None:
                turn_meta["session_id"] = session_id or "sess-struct-1"
            if len(calls) == 1:
                yield '{"name": "Alice", "age": "not-an-int"}'
            else:
                yield '{"name": "Alice", "age": 30}'

        payload = {
            "model": "muse-spark",
            "messages": [{"role": "user", "content": "Extract user"}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "person",
                    "schema": {
                        "type": "object",
                        "required": ["name", "age"],
                        "properties": {
                            "name": {"type": "string"},
                            "age": {"type": "integer"},
                        },
                    },
                },
            },
        }
        with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            st, body = asyncio.run(_asgi_post("/v1/chat/completions", payload))
        self.assertEqual(st, 200, body)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["session_id"], "sess-struct-1")
        self.assertIn("[REPAIR 1/2]", calls[1]["prompt"])
        data = json.loads(body)
        self.assertEqual(json.loads(data["choices"][0]["message"]["content"]), {"name": "Alice", "age": 30})

    def test_responses_text_format_json_object(self):
        def fake_stream(cookies, prompt, expires, timeout, account_id=None,
                        reference_images=None, session_id=None, turn_meta=None):
            yield '```json\n{"ok": true}\n```'

        with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            st, body = asyncio.run(_asgi_post("/v1/responses", {
                "model": "muse-spark",
                "input": "Return ok",
                "text": {"format": {"type": "json_object"}},
            }))
        self.assertEqual(st, 200, body)
        resp = json.loads(body)
        self.assertEqual(json.loads(resp["output"][0]["content"][0]["text"]), {"ok": True})

    def test_upgraded_tool_protocol_opt_in_and_default_off(self):
        tools = [
            {"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}},
            {"type": "function", "function": {"name": "get_time", "parameters": {"type": "object", "properties": {"tz": {"type": "string"}}}}},
        ]

        # Default tool_protocol=0 leaves normal chat untouched
        prompts_off: list[str] = []

        def fake_off(cookies, prompt, expires, timeout, account_id=None,
                     reference_images=None, session_id=None, turn_meta=None):
            prompts_off.append(prompt)
            yield "plain answer"

        with patch.object(app.CFG, "tool_protocol", False), \
             patch.object(app, "safe_chat_stream", side_effect=fake_off):
            st0, b0 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": tools,
            }))
        self.assertEqual(st0, 200, b0)
        self.assertNotIn("UPGRADED TOOL PROTOCOL", prompts_off[0])
        self.assertNotIn("Available operations for the downstream app", prompts_off[0])
        self.assertEqual(json.loads(b0)["choices"][0]["finish_reason"], "stop")

        # Opt-in tool_protocol=1 with parallel_tool_calls=False
        def fake_parallel(cookies, prompt, expires, timeout, account_id=None,
                          reference_images=None, session_id=None, turn_meta=None):
            yield json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"name": "get_weather", "arguments": {"city": "Tokyo"}},
                    {"name": "get_time", "arguments": {"tz": "Asia/Tokyo"}},
                ],
            })

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_parallel):
            st1, b1 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Weather & time"}],
                "tools": tools,
                "parallel_tool_calls": False,
            }))
        self.assertEqual(st1, 200, b1)
        d1 = json.loads(b1)
        self.assertEqual(d1["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(len(d1["choices"][0]["message"]["tool_calls"]), 1)
        self.assertEqual(d1["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "get_weather")

        # Malformed envelope never leaks raw broken JSON
        def fake_malformed(cookies, prompt, expires, timeout, account_id=None,
                           reference_images=None, session_id=None, turn_meta=None):
            yield '{"type": "tool_call", "name": "broken'

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_malformed):
            st_m, b_m = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": tools,
            }))
        self.assertEqual(st_m, 200, b_m)
        dm = json.loads(b_m)
        self.assertEqual(dm["choices"][0]["message"]["content"], "")

        # Anthropic /v1/messages returns tool_use + stop_reason: "tool_use"
        def fake_anth(cookies, prompt, expires, timeout, account_id=None,
                      session_id=None, turn_meta=None):
            yield json.dumps({"type": "tool_call", "name": "get_weather", "arguments": {"city": "Paris"}})

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_anth):
            st_a, b_a = asyncio.run(_asgi_post("/v1/messages", {
                "model": "claude-3-5-sonnet",
                "messages": [{"role": "user", "content": "Weather in Paris"}],
                "tools": [{"name": "get_weather", "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}}}],
            }))
        self.assertEqual(st_a, 200, b_a)
        da = json.loads(b_a)
        self.assertEqual(da["stop_reason"], "tool_use")
        self.assertEqual(da["content"][0]["type"], "tool_use")
        self.assertEqual(da["content"][0]["name"], "get_weather")
        self.assertEqual(da["content"][0]["input"], {"city": "Paris"})

    def test_schema_validator_allof_and_not(self):
        from muse2api.schema_validator import validate_json_schema
        schema = {
            "allOf": [
                {"type": "string", "minLength": 2},
                {"not": {"const": "forbidden"}},
            ]
        }
        ok1, _ = validate_json_schema("hello", schema)
        self.assertTrue(ok1)
        ok2, errs2 = validate_json_schema("forbidden", schema)
        self.assertFalse(ok2)
        self.assertTrue(any("not" in e for e in errs2))

    def test_tool_protocol_header_override(self):
        tools = [{"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object"}}}]

        def fake_stream(cookies, prompt, expires, timeout, account_id=None,
                        reference_images=None, session_id=None, turn_meta=None):
            if "Available operations for the downstream app" in prompt:
                yield json.dumps({"mode": "op", "ops": [{"name": "get_weather", "args": {"city": "Tokyo"}}]})
            else:
                yield "plain text"

        async def _post_with_hdr(path, payload, hdr_val):
            import httpx
            transport = httpx.ASGITransport(app=app.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
                r = await c.post(
                    path,
                    json=payload,
                    headers={"Authorization": f"Bearer {app.CFG.api_key}", "X-Muse2api-Tool-Protocol": hdr_val},
                )
            return r.status_code, r.json()

        with patch.object(app.CFG, "tool_protocol", False), \
             patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            st1, d1 = asyncio.run(_post_with_hdr("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Weather"}],
                "tools": tools,
            }, "1"))
            self.assertEqual(st1, 200)
            self.assertEqual(d1["choices"][0]["finish_reason"], "tool_calls")

            st2, d2 = asyncio.run(_post_with_hdr("/v1/messages", {
                "model": "claude-3-5-sonnet",
                "messages": [{"role": "user", "content": "Weather"}],
                "tools": [{"name": "get_weather", "input_schema": {"type": "object"}}],
            }, "1"))
            self.assertEqual(st2, 200)
            self.assertEqual(d2["stop_reason"], "tool_use")

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            st3, d3 = asyncio.run(_post_with_hdr("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Weather"}],
                "tools": tools,
            }, "0"))
            self.assertEqual(st3, 200)
            self.assertEqual(d3["choices"][0]["finish_reason"], "stop")
            self.assertEqual(d3["choices"][0]["message"]["content"], "plain text")

    def test_auto_tool_choice_preserves_normal_prose_with_brackets(self):
        from muse2api.chat_protocol import parse_upgraded_tool_response
        prose = "In Python, [1, 2, 3] is mutable and {a: 1} is not valid JSON."
        calls, text, malformed = parse_upgraded_tool_response(
            prose, allowed_names=["get_weather"], tool_choice="auto",
        )
        self.assertIsNone(calls)
        self.assertEqual(text, prose)
        self.assertFalse(malformed)

        # Still scans past non-JSON brackets to find a valid tool call envelope
        mixed = 'Result note [draft]: {"type":"tool_call","name":"get_weather","arguments":{"city":"Paris"}}'
        calls2, text2, malformed2 = parse_upgraded_tool_response(
            mixed, allowed_names=["get_weather"], tool_choice="auto",
        )
        self.assertFalse(malformed2)
        self.assertEqual(text2, "")
        self.assertEqual(calls2[0]["function"]["name"], "get_weather")

    def test_op_routing_protocol_modes_and_multiturn_serialization(self):
        tools = [
            {"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
            {"type": "function", "function": {"name": "git_status", "parameters": {"type": "object"}}},
        ]

        # 1. Parallel ops + parallel_tool_calls=False cap
        def fake_ops(cookies, prompt, expires, timeout, account_id=None,
                     reference_images=None, session_id=None, turn_meta=None):
            yield json.dumps({
                "mode": "op",
                "ops": [
                    {"name": "read_file", "args": {"path": "README.md"}},
                    {"name": "git_status", "args": {}},
                ],
            })

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_ops):
            st_p, b_p = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Read README and check git status"}],
                "tools": tools,
            }))
            self.assertEqual(st_p, 200, b_p)
            dp = json.loads(b_p)
            self.assertEqual(dp["choices"][0]["finish_reason"], "tool_calls")
            self.assertEqual([c["function"]["name"] for c in dp["choices"][0]["message"]["tool_calls"]], ["read_file", "git_status"])

            st_s, b_s = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Read README and check git status"}],
                "tools": tools,
                "parallel_tool_calls": False,
            }))
            self.assertEqual(st_s, 200, b_s)
            ds = json.loads(b_s)
            self.assertEqual(len(ds["choices"][0]["message"]["tool_calls"]), 1)

        # 2. Direct reply envelope {"mode": "reply", "text": "..."}
        def fake_reply(cookies, prompt, expires, timeout, account_id=None,
                       reference_images=None, session_id=None, turn_meta=None):
            yield json.dumps({"mode": "reply", "text": "4"})

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_reply):
            st_r, b_r = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "What is 2+2?"}],
                "tools": tools,
            }))
            self.assertEqual(st_r, 200, b_r)
            dr = json.loads(b_r)
            self.assertEqual(dr["choices"][0]["finish_reason"], "stop")
            self.assertEqual(dr["choices"][0]["message"]["content"], "4")

        # 3. tool_choice="required" rejects {"mode": "reply"} and triggers repair, then accepts named op
        repair_prompts: list[str] = []

        def fake_required(cookies, prompt, expires, timeout, account_id=None,
                          reference_images=None, session_id=None, turn_meta=None):
            repair_prompts.append(prompt)
            if turn_meta is not None:
                turn_meta["session_id"] = session_id or "sess-req-1"
            if len(repair_prompts) == 1:
                yield json.dumps({"mode": "reply", "text": "not allowed"})
            else:
                yield json.dumps({"mode": "op", "ops": [{"name": "git_status", "args": {}}]})

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_required):
            st_req, b_req = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{"role": "user", "content": "Check repo"}],
                "tools": tools,
                "tool_choice": {"type": "function", "function": {"name": "git_status"}},
            }))
            self.assertEqual(st_req, 200, b_req)
            self.assertEqual(len(repair_prompts), 2)
            self.assertIn("[REPAIR 1/1]", repair_prompts[1])
            dreq = json.loads(b_req)
            self.assertEqual(dreq["choices"][0]["finish_reason"], "tool_calls")
            self.assertEqual(dreq["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "git_status")

        # 4. Multi-turn OpenAI & Anthropic serialization uses op/Operation result without Chinese tool markers
        seen_openai: list[str] = []

        def fake_mt_openai(cookies, prompt, expires, timeout, account_id=None,
                           reference_images=None, session_id=None, turn_meta=None):
            seen_openai.append(prompt)
            yield json.dumps({"mode": "reply", "text": "Done"})

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_mt_openai):
            st_mt, b_mt = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [
                    {"role": "user", "content": "Read README"},
                    {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\":\"README.md\"}"}}]},
                    {"role": "tool", "tool_call_id": "c1", "content": "# Hello"},
                ],
                "tools": tools,
            }))
            self.assertEqual(st_mt, 200, b_mt)
            self.assertIn('{"mode": "op", "ops": [{"name": "read_file", "args": {"path": "README.md"}}]}', seen_openai[0])
            self.assertIn("Operation result (read_file):\n# Hello", seen_openai[0])
            self.assertNotIn("[Tool Output]", seen_openai[0])
            self.assertNotIn("[Tool Call]", seen_openai[0])

        seen_anth: list[str] = []

        def fake_mt_anth(cookies, prompt, expires, timeout, account_id=None,
                         session_id=None, turn_meta=None):
            seen_anth.append(prompt)
            yield json.dumps({"mode": "reply", "text": "Done"})

        with patch.object(app.CFG, "tool_protocol", True), \
             patch.object(app, "safe_chat_stream", side_effect=fake_mt_anth):
            st_ma, b_ma = asyncio.run(_asgi_post("/v1/messages", {
                "model": "claude-3-5-sonnet",
                "messages": [
                    {"role": "user", "content": "Read README"},
                    {"role": "assistant", "content": [{"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "README.md"}}]},
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "# Hello"}]},
                ],
                "tools": [{"name": "read_file", "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}}}],
            }))
            self.assertEqual(st_ma, 200, b_ma)
            self.assertIn('{"mode": "op", "ops": [{"name": "read_file", "args": {"path": "README.md"}}]}', seen_anth[0])
            self.assertIn("Operation result (read_file):\n# Hello", seen_anth[0])
            self.assertNotIn("[Tool Call ", seen_anth[0])
            self.assertNotIn("[Tool Result]", seen_anth[0])


if __name__ == "__main__":
    unittest.main()

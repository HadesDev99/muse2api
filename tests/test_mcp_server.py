import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO_ROOT, "src"))
sys.path.insert(0, _REPO_ROOT)

os.environ["MUSE2API_DATA_DIR"] = tempfile.mkdtemp(prefix="muse2api_mcp_")
os.environ["MUSE2API_KEY"] = "mcp-test-key"

from muse2api import app
from muse2api import mcp_server


async def _asgi_post(path: str, payload: dict, api_key: str | None = "mcp-test-key"):
    raw_headers = [(b"content-type", b"application/json")]
    if api_key is not None:
        raw_headers.append((b"x-api-key", api_key.encode()))
    body = json.dumps(payload).encode("utf-8")
    sent = False
    done_ev = asyncio.Event()
    status = 500
    out_chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await done_ev.wait()
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            out_chunks.append(msg.get("body", b""))
            if not msg.get("more_body", False):
                done_ev.set()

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


class McpServerTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.tasks = {}
        app.store.add_account({"hatch_sess": "s1"}, "acct-1")

    def test_auth_and_disabled_gate(self):
        st401, _ = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, api_key=None))
        self.assertEqual(st401, 401)

        with patch.object(app.CFG, "mcp_enabled", False):
            st404, _ = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}))
        self.assertEqual(st404, 404)

    def test_initialize_notification_ping_and_tools_list(self):
        st_init, b_init = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize"}))
        self.assertEqual(st_init, 200)
        d_init = json.loads(b_init)
        self.assertEqual(d_init["result"]["serverInfo"]["name"], "muse2api")

        st_notif, b_notif = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(st_notif, 202)
        self.assertEqual(b_notif, "")

        st_ping, b_ping = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "id": 2, "method": "ping"}))
        self.assertEqual(st_ping, 200)
        self.assertEqual(json.loads(b_ping)["result"], {})

        st_list, b_list = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}))
        self.assertEqual(st_list, 200)
        names = [t["name"] for t in json.loads(b_list)["result"]["tools"]]
        self.assertEqual(names, ["ask_muse", "muse_generate_image", "muse_edit_image", "muse_generate_video", "muse_quota"])

    def test_tools_call_and_jsonrpc_errors(self):
        with patch.object(app, "safe_chat_stream", return_value=iter(["hello from muse"])):
            st1, b1 = asyncio.run(_asgi_post("/mcp", {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "ask_muse", "arguments": {"prompt": "hi"}},
            }))
        self.assertEqual(st1, 200)
        self.assertEqual(json.loads(b1)["result"]["content"][0]["text"], "hello from muse")

        async def fake_img_gen(req):
            return {"created": 1, "data": [{"url": "https://example.test/out.png", "prompt": req.prompt}]}

        with patch.object(app, "images_generations", side_effect=fake_img_gen):
            st2, b2 = asyncio.run(_asgi_post("/mcp", {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "muse_generate_image", "arguments": {"prompt": "a cat"}},
            }))
            st3, b3 = asyncio.run(_asgi_post("/mcp", {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "muse_edit_image",
                    "arguments": {"prompt": "make blue", "reference_images": ["https://example.test/in.png"]},
                },
            }))
        self.assertEqual(st2, 200)
        self.assertIn("out.png", json.loads(b2)["result"]["content"][0]["text"])
        self.assertEqual(st3, 200)
        self.assertIn("make blue", json.loads(b3)["result"]["content"][0]["text"])

        with patch.object(app, "_run_generation", return_value=({"filename": "clip.mp4", "size": 2097152, "kind": "video"}, "acct-1")):
            st_vid, b_vid = asyncio.run(_asgi_post("/mcp", {
                "jsonrpc": "2.0",
                "id": 120,
                "method": "tools/call",
                "params": {"name": "muse_generate_video", "arguments": {"prompt": "flying duck", "duration": 5}},
            }))
        self.assertEqual(st_vid, 200)
        vid_payload = json.loads(json.loads(b_vid)["result"]["content"][0]["text"])
        self.assertEqual(vid_payload["url"], "http://127.0.0.1:8000/v1/media/clip.mp4")
        self.assertEqual(vid_payload["duration"], 5)

        st4, b4 = asyncio.run(_asgi_post("/mcp", {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "muse_quota", "arguments": {}},
        }))
        self.assertEqual(st4, 200)
        qdata = json.loads(json.loads(b4)["result"]["content"][0]["text"])
        self.assertEqual(qdata["total"], 1)

        st_m, b_m = asyncio.run(_asgi_post("/mcp", {"jsonrpc": "2.0", "id": 14, "method": "unknown/method"}))
        self.assertEqual(st_m, 200)
        self.assertEqual(json.loads(b_m)["error"]["code"], -32601)

        st_t, b_t = asyncio.run(_asgi_post("/mcp", {
            "jsonrpc": "2.0",
            "id": 15,
            "method": "tools/call",
            "params": {"name": "no_such_tool", "arguments": {}},
        }))
        self.assertEqual(st_t, 200)
        self.assertEqual(json.loads(b_t)["error"]["code"], -32602)

        st_bad, b_bad = asyncio.run(_asgi_post("/mcp", {
            "jsonrpc": "2.0",
            "id": 16,
            "method": "tools/call",
            "params": {"name": "ask_muse", "arguments": "not-a-dict"},
        }))
        self.assertEqual(st_bad, 200)
        self.assertEqual(json.loads(b_bad)["error"]["code"], -32602)
        self.assertIn("object", json.loads(b_bad)["error"]["message"])

    def test_stdio_forwarder_framing(self):
        class _FakeResp:
            def __init__(self, status, body):
                self.status = status
                self._body = body

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        responses = [
            _FakeResp(200, b'{"jsonrpc":"2.0","id":1,"result":{}}'),
            _FakeResp(202, b""),
        ]
        with patch("urllib.request.urlopen", side_effect=responses):
            out1 = mcp_server.forward_mcp_http('{"jsonrpc":"2.0","id":1,"method":"ping"}', url="http://127.0.0.1:8000", api_key="k")
            out2 = mcp_server.forward_mcp_http('{"jsonrpc":"2.0","method":"notifications/initialized"}', url="http://127.0.0.1:8000", api_key="k")
        self.assertEqual(out1, '{"jsonrpc":"2.0","id":1,"result":{}}')
        self.assertIsNone(out2)

    def test_stdio_forwarder_errors_and_default_port(self):
        import urllib.error
        captured_urls = []

        def fake_urlopen(req, timeout=300.0):
            captured_urls.append(req.full_url)
            raise urllib.error.URLError("connection refused")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MUSE2API_URL", None)
            os.environ.pop("MUSE2API_BASE_URL", None)
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                out = mcp_server.forward_mcp_http('{"jsonrpc":"2.0","id":7,"method":"ping"}', api_key="k")
        self.assertEqual(captured_urls, ["http://127.0.0.1:18610/mcp"])
        with patch.dict(os.environ, {"MUSE2API_BASE_URL": "http://127.0.0.1:19999"}, clear=False):
            os.environ.pop("MUSE2API_URL", None)
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                mcp_server.forward_mcp_http('{"jsonrpc":"2.0","id":8,"method":"ping"}', api_key="k")
        self.assertEqual(captured_urls[-1], "http://127.0.0.1:19999/mcp")
        parsed = json.loads(out)
        self.assertEqual(parsed["id"], 7)
        self.assertEqual(parsed["error"]["code"], -32000)

        http_err = urllib.error.HTTPError(
            "http://127.0.0.1:18610/mcp", 401, "Unauthorized", {}, io.BytesIO(b'{"detail":"Invalid API key"}'),
        )
        with patch("urllib.request.urlopen", side_effect=http_err):
            out_err = mcp_server.forward_mcp_http('{"jsonrpc":"2.0","id":9,"method":"ping"}', api_key="bad")
        parsed_err = json.loads(out_err)
        self.assertEqual(parsed_err["id"], 9)
        self.assertEqual(parsed_err["error"]["code"], -32000)
        self.assertIn("Invalid API key", parsed_err["error"]["message"])


    def test_chat_completions_delivers_generated_media_with_and_without_tools(self):
        # Plain chat stream with generated image returns absolute Markdown URL (fixes DeepSeek Harness / OpenWebUI).
        events = [
            ("text", "Xong rồi, con bò đang gặm cỏ đây nhé."),
            ("media", {"filename": "cow.webp", "kind": "image", "mime": "image/webp", "size": 123456}),
        ]
        with patch.object(app, "_iter_chat_stream_events", return_value=iter(events)):
            st, body = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-image",
                "stream": False,
                "messages": [{"role": "user", "content": "tạo ảnh 1 con bò"}],
            }))
        self.assertEqual(st, 200)
        content = json.loads(body)["choices"][0]["message"]["content"]
        self.assertIn("![Generated image](http://127.0.0.1:8000/v1/media/cow.webp)", content)

        # Agent chat with tools enabled (upgraded tool protocol) preserves JSON reply parsing AND appends media markdown.
        tool_events = [
            ("text", '{"mode":"reply","text":"Video đã xong.\\n\\n![clip](sandbox://workspace/out.mp4)"}'),
            ("media", {"filename": "chicken.mp4", "kind": "video", "mime": "video/mp4", "size": 3145728}),
        ]
        with patch.object(app.CFG, "tool_protocol", True), \
                patch.object(app, "_iter_chat_stream_events", return_value=iter(tool_events)):
            st2, body2 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-video",
                "stream": False,
                "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object"}}}],
                "messages": [{"role": "user", "content": "tạo video 5 giây"}],
            }))
        self.assertEqual(st2, 200)
        msg2 = json.loads(body2)["choices"][0]["message"]
        self.assertIn("Video đã xong.", msg2["content"])
        self.assertNotIn("sandbox://", msg2["content"])
        self.assertIn("[Generated video (3.0 MB)](http://127.0.0.1:8000/v1/media/chicken.mp4)", msg2["content"])

    def test_responses_api_function_tool_calling_for_codex(self):
        captured_prompts = []

        def fake_iter(_cookies, prompt, *_a, **_kw):
            captured_prompts.append(prompt)
            return iter([("text", '{"mode":"op","ops":[{"name":"exec_command","args":{"cmd":"cat hello.txt"}}]}')])

        tools = [
            {"type": "function", "name": "exec_command", "description": "Run shell", "parameters": {"type": "object"}},
            {"type": "namespace", "name": "goals", "description": "Namespace container", "tools": []},
            {"type": "web_search", "external_web_access": True},
        ]
        with patch.object(app.CFG, "tool_protocol", True), \
                patch.object(app, "_iter_chat_stream_events", side_effect=fake_iter):
            st, body = asyncio.run(_asgi_post("/v1/responses", {
                "model": "muse-spark",
                "stream": False,
                "tools": tools,
                "input": [{"role": "user", "content": "Read hello.txt"}],
            }))
        self.assertEqual(st, 200)
        out = json.loads(body)["output"]
        fc = [x for x in out if x.get("type") == "function_call"]
        self.assertEqual(len(fc), 1)
        self.assertEqual(fc[0]["name"], "exec_command")
        self.assertEqual(json.loads(fc[0]["arguments"]), {"cmd": "cat hello.txt"})
        self.assertIn("exec_command", captured_prompts[0])
        self.assertNotIn('"goals"', captured_prompts[0])

        # Streaming SSE emits function_call_arguments events and completed response output.
        with patch.object(app.CFG, "tool_protocol", True), \
                patch.object(app, "_iter_chat_stream_events", side_effect=fake_iter):
            st_s, body_s = asyncio.run(_asgi_post("/v1/responses", {
                "model": "muse-spark",
                "stream": True,
                "tools": tools,
                "input": [{"role": "user", "content": "Read hello.txt"}],
            }))
        self.assertEqual(st_s, 200)
        txt_s = body_s if isinstance(body_s, str) else body_s.decode("utf-8")
        self.assertIn("event: response.function_call_arguments.delta", txt_s)
        self.assertIn("event: response.function_call_arguments.done", txt_s)
        self.assertIn('"type": "function_call"', txt_s)
        self.assertIn('"name": "exec_command"', txt_s)


if __name__ == "__main__":
    unittest.main()

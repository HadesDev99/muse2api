import asyncio
import base64
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO_ROOT, "src"))
sys.path.insert(0, _REPO_ROOT)

os.environ["MUSE2API_DATA_DIR"] = tempfile.mkdtemp(prefix="muse2api_mm_")
os.environ["MUSE2API_KEY"] = "mm-test-key"

from muse2api import app
from muse2api import engine
from muse2api import noise_client


async def _asgi_post(path: str, payload: dict):
    raw_headers = [(b"content-type", b"application/json"), (b"x-api-key", b"mm-test-key")]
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


class MultimodalUnitTests(unittest.TestCase):
    def test_sniff_mime_pdf_audio_video(self):
        self.assertEqual(engine._sniff_mime(b"%PDF-1.7\n"), "application/pdf")
        self.assertEqual(engine._sniff_mime(b"ID3\x03\x00"), "audio/mpeg")
        self.assertEqual(engine._sniff_mime(b"RIFF\x00\x00\x00\x00WAVE"), "audio/wav")
        self.assertEqual(engine._sniff_mime(b"OggS\x00"), "audio/ogg")
        self.assertEqual(engine._sniff_mime(b"fLaC\x00"), "audio/flac")
        self.assertEqual(engine._sniff_mime(b"\x1a\x45\xdf\xa3\x9f"), "video/webm")
        self.assertEqual(engine._sniff_mime(b"\x00\x00\x00\x18ftypisom"), "video/mp4")

    def test_normalize_chat_attachment_and_ssrf_guard(self):
        pdf_bytes = b"%PDF-1.4\nhello"
        pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")
        norm = app.engine.normalize_chat_attachment({
            "source": f"data:application/octet-stream;base64,{pdf_b64}",
            "filename": "../../evil path/report?.pdf",
        })
        self.assertEqual(norm["mime"], "application/pdf")
        self.assertEqual(norm["kind"], "document")
        self.assertEqual(norm["filename"], "report_.pdf")
        self.assertEqual(norm["size"], len(pdf_bytes))

        txt_b64 = base64.b64encode(b"hello world").decode("ascii")
        norm_txt = app.engine.normalize_chat_attachment({
            "source": f"data:text/plain;base64,{txt_b64}",
            "filename": "notes.txt",
        })
        self.assertEqual(norm_txt["mime"], "text/plain")
        self.assertEqual(norm_txt["kind"], "document")

        with self.assertRaises(engine.RefImageSafetyError):
            app.engine.normalize_chat_attachment("http://127.0.0.1/secret.pdf")
        with self.assertRaises(engine.RefImageSafetyError):
            app.engine.normalize_chat_attachment("http://169.254.169.254/latest/meta-data/")

    def test_noise_prepare_items_uploads_non_image_attachments_as_file_ref(self):
        client = noise_client.NoiseClient(app.engine, {"hatch_sess": "x"})
        pdf_b64 = base64.b64encode(b"%PDF-1.7\ncontent").decode("ascii")
        att = app.engine.normalize_chat_attachment({
            "source": f"data:application/pdf;base64,{pdf_b64}",
            "filename": "spec.pdf",
        })
        uploaded = []

        def fake_upload(rel_path, raw, timeout=60.0):
            uploaded.append((rel_path, raw))

        with patch.object(client, "upload_file_chunked", side_effect=fake_upload):
            items, hashes, paths = client._prepare_items("summarize", [], attachments=[att])

        self.assertEqual(len(uploaded), 1)
        self.assertEqual(len(paths), 1)
        self.assertEqual(len(hashes), 1)
        self.assertEqual(items[0]["type"], "file_ref")
        self.assertEqual(items[0]["mime_type"], "application/pdf")
        self.assertEqual(items[0]["filename"], "spec.pdf")
        self.assertEqual(items[1], {"type": "text", "text": "summarize"})


class MultimodalEndpointTests(unittest.TestCase):
    def setUp(self):
        app.store.accounts = []
        app.store.tasks = {}
        app.store.add_account({"hatch_sess": "s1"}, "acct-1")

    def test_chat_completions_responses_and_anthropic_extract_attachments(self):
        captured: list[list[dict]] = []

        def fake_stream(cookies, prompt, expires, timeout, account_id=None,
                        reference_images=None, attachments=None):
            captured.append(list(attachments or []))
            yield "ok"

        pdf_b64 = base64.b64encode(b"%PDF-1.7\n1").decode("ascii")
        wav_b64 = base64.b64encode(b"RIFF\x00\x00\x00\x00WAVEfmt ").decode("ascii")

        with patch.object(app, "safe_chat_stream", side_effect=fake_stream):
            st1, b1 = asyncio.run(_asgi_post("/v1/chat/completions", {
                "model": "muse-spark",
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Check these"},
                        {"type": "file", "file": {"file_data": f"data:application/pdf;base64,{pdf_b64}", "filename": "a.pdf"}},
                        {"type": "input_audio", "input_audio": {"data": wav_b64, "format": "wav"}},
                    ],
                }],
            }))
            self.assertEqual(st1, 200, b1)

            st2, b2 = asyncio.run(_asgi_post("/v1/responses", {
                "model": "muse-spark",
                "input": [{
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "Read pdf"},
                        {"type": "input_file", "file_data": f"data:application/pdf;base64,{pdf_b64}", "filename": "r.pdf"},
                    ],
                }],
            }))
            self.assertEqual(st2, 200, b2)

            st3, b3 = asyncio.run(_asgi_post("/v1/messages", {
                "model": "claude-3-5-sonnet",
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "document", "title": "doc.pdf", "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64}},
                    ],
                }],
            }))
            self.assertEqual(st3, 200, b3)

        self.assertEqual(len(captured[0]), 2)
        self.assertEqual(captured[0][0]["mime"], "application/pdf")
        self.assertEqual(captured[0][1]["mime"], "audio/wav")
        self.assertEqual(len(captured[1]), 1)
        self.assertEqual(captured[1][0]["filename"], "r.pdf")
        self.assertEqual(len(captured[2]), 1)
        self.assertEqual(captured[2][0]["filename"], "doc.pdf")


if __name__ == "__main__":
    unittest.main()

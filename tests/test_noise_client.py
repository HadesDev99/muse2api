"""Unit tests for zero-Chromium Noise transport, 7-day quota detection, task pruning, and wiremux single-process pool."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

HOME = tempfile.TemporaryDirectory(prefix="m2a-noise-test-")
os.environ.update(
    MUSE2API_HOME=HOME.name,
    MUSE2API_PROFILE_ROOT=HOME.name,
    MUSE2API_KEY="noise-test-key",
    MUSE2API_AUTO_UPDATE="0",
)

from muse2api.config import Config  # noqa: E402
from muse2api.engine import (  # noqa: E402
    MuseAuthError,
    MuseEngine,
    MuseGenerationError,
    MuseModelRefusalError,
    MuseProxyError,
    MuseQuotaExhaustedError,
    MuseServiceBusyError,
)
from muse2api import noise_client as nc  # noqa: E402
from muse2api.proxy_pool import ProxyPoolManager  # noqa: E402
from muse2api.store import Store  # noqa: E402


class _MockNoiseResponder:
    """Reference Noise_XX_25519_AESGCM_SHA256 responder to verify initiator crypto."""

    def __init__(self):
        proto = b"Noise_XX_25519_AESGCM_SHA256"
        h = proto + b"\x00" * (32 - len(proto))
        self.ck = h
        self.h = hashlib.sha256(h).digest()
        self.cs = nc.CipherState(None)
        self.s_priv, self.s_pub = nc.x25519_keypair()
        self.e_priv = self.e_pub = None
        self.re = self.rs = None

    def _mix_hash(self, data: bytes):
        self.h = hashlib.sha256(self.h + data).digest()

    def _mix_key(self, ikm: bytes):
        self.ck, k = nc._hkdf(self.ck, ikm)
        self.cs = nc.CipherState(k)

    def _enc(self, pt: bytes) -> bytes:
        ct = self.cs.encrypt_with_ad(self.h, pt)
        self._mix_hash(ct)
        return ct

    def _dec(self, ct: bytes) -> bytes:
        pt = self.cs.decrypt_with_ad(self.h, ct)
        self._mix_hash(ct)
        return pt

    def read_msg1(self, msg: bytes) -> bytes:
        self.re = msg[:32]
        self._mix_hash(self.re)
        return self._dec(msg[32:])

    def write_msg2(self, payload: bytes = b"") -> bytes:
        self.e_priv, self.e_pub = nc.x25519_keypair()
        self._mix_hash(self.e_pub)
        self._mix_key(nc.x25519_dh(self.e_priv, self.re))
        enc_s = self._enc(self.s_pub)
        self._mix_key(nc.x25519_dh(self.s_priv, self.re))
        return self.e_pub + enc_s + self._enc(payload)

    def read_msg3(self, msg: bytes) -> bytes:
        self.rs = self._dec(msg[:48])
        self._mix_key(nc.x25519_dh(self.e_priv, self.rs))
        return self._dec(msg[48:])

    def split(self):
        k1, k2 = nc._hkdf(self.ck, b"")
        # Responder receives on k1 and sends on k2.
        return nc.CipherState(k2), nc.CipherState(k1)


class NoiseCryptoAndCodecTests(unittest.TestCase):
    def test_x25519_and_aes_gcm_roundtrip_and_tamper_rejection(self):
        if not nc.NOISE_AVAILABLE:
            self.skipTest("OpenSSL libcrypto unavailable")
        a_priv, a_pub = nc.x25519_keypair()
        b_priv, b_pub = nc.x25519_keypair()
        self.assertEqual(len(a_pub), 32)
        self.assertEqual(nc.x25519_dh(a_priv, b_pub), nc.x25519_dh(b_priv, a_pub))

        key = os.urandom(32)
        nonce = b"\x00\x00\x00\x00" + (7).to_bytes(8, "big")
        ct = nc.aes_gcm_encrypt(key, nonce, b"ad-header", b"hello noise")
        self.assertEqual(nc.aes_gcm_decrypt(key, nonce, b"ad-header", ct), b"hello noise")
        with self.assertRaises(ValueError):
            nc.aes_gcm_decrypt(key, nonce, b"wrong-ad", ct)
        tampered = bytearray(ct)
        tampered[-1] ^= 0x01
        with self.assertRaises(ValueError):
            nc.aes_gcm_decrypt(key, nonce, b"ad-header", bytes(tampered))

    def test_noise_xx_full_handshake_and_transport_ciphers(self):
        if not nc.NOISE_AVAILABLE:
            self.skipTest("OpenSSL libcrypto unavailable")
        client = nc.NoiseXX()
        server = _MockNoiseResponder()

        m1 = client.write_msg1(nc._pb_bytes(1, b"x" * 32))
        self.assertEqual(server.read_msg1(m1), nc._pb_bytes(1, b"x" * 32))

        m2 = server.write_msg2(b"server-meta")
        self.assertEqual(client.read_msg2(m2), b"server-meta")
        self.assertEqual(client.rs, server.s_pub)

        m3 = client.write_msg3(b"")
        self.assertEqual(server.read_msg3(m3), b"")
        self.assertEqual(server.rs, client.s_pub)

        c_send, c_recv = client.split()
        s_send, s_recv = server.split()
        for i in range(5):
            msg = f"ping-{i}".encode()
            self.assertEqual(s_recv.decrypt_with_ad(b"", c_send.encrypt_with_ad(b"", msg)), msg)
            reply = f"pong-{i}".encode()
            self.assertEqual(c_recv.decrypt_with_ad(b"", s_send.encrypt_with_ad(b"", reply)), reply)

    def test_protobuf_chunking_and_response_decoding(self):
        big_body = b"A" * 140_000
        req = nc.encode_http_request(9, "POST", "/fs/write", [("Content-Type", "application/json")], body=big_body)
        frames = nc.encode_transport_frames(req)
        self.assertEqual(len(frames), 3)

        app_resp = (
            nc._pb_varint(1, 200)
            + nc._pb_bytes(2, nc._pb_bytes(1, b"Content-Type") + nc._pb_bytes(2, b"image/webp"))
            + nc._pb_bytes(3, b"WEBPBYTES")
            + nc._pb_varint(4, 1)
        )
        svc_resp = nc._pb_bytes(1, nc._pb_varint(1, 42) + nc._pb_bytes(3, app_resp))
        dec = nc.decode_service_response(svc_resp)
        self.assertEqual(dec["stream_id"], 42)
        self.assertEqual(dec["kind"], "response")
        self.assertEqual(dec["response"]["status"], 200)
        self.assertEqual(dec["response"]["headers"], [("Content-Type", "image/webp")])
        self.assertEqual(dec["response"]["body"], b"WEBPBYTES")
        self.assertTrue(dec["response"]["end_body"])

        bc_resp = nc._pb_bytes(1, nc._pb_varint(1, 42) + nc._pb_bytes(4, nc._pb_bytes(1, b"PART2") + nc._pb_varint(2, 1)))
        dec_bc = nc.decode_service_response(bc_resp)
        self.assertEqual(dec_bc["kind"], "body_chunk")
        self.assertEqual(dec_bc["body_chunk"]["data"], b"PART2")
        self.assertTrue(dec_bc["body_chunk"]["end_body"])

    def test_extract_presentation_candidates_strict_types_and_full_res(self):
        events = [
            {
                "event_name": "delta.presentation",
                "payload": {
                    "data": {
                        "images": [
                            {
                                "path": "sandbox://workspace/imagine_media/out_2k.webp",
                                "mime": "image/webp",
                                "width": 2048,
                                "height": 1152,
                                "variants": {"thumbnail": "sandbox://workspace/imagine_media/out_thumb.webp"},
                            },
                            {
                                "path": "sandbox://workspace/user/media_library/uploaded_ref.png",
                                "mime": "image/png",
                            },
                        ],
                        "videos": [
                            {
                                "path": "sandbox://workspace/imagine_media/clip.mp4",
                                "poster": "sandbox://workspace/imagine_media/clip_poster.jpg",
                                "mime": "video/mp4",
                                "width": 1280,
                                "height": 720,
                            }
                        ],
                    }
                },
            }
        ]
        imgs = nc._extract_presentation_candidates(events, "image")
        self.assertEqual([c["path"] for c in imgs], ["workspace/imagine_media/out_2k.webp"])
        self.assertEqual((imgs[0]["w"], imgs[0]["h"]), (2048, 1152))

        vids = nc._extract_presentation_candidates(events, "video")
        self.assertEqual([c["path"] for c in vids], ["workspace/imagine_media/clip.mp4"])

        poster_only = [
            {
                "event_name": "delta.presentation",
                "payload": {"data": {"images": [{"path": "sandbox://workspace/imagine_media/only_img.webp"}]}},
            }
        ]
        self.assertEqual(nc._extract_presentation_candidates(poster_only, "video"), [])


class EngineNoiseRoutingAndQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="m2a-eng-test-")
        self.cfg = Config(base_dir=self.tmp.name, profile_root=self.tmp.name)
        self.cfg.transport = "auto"
        self.engine = MuseEngine(self.cfg)

    def tearDown(self):
        self.tmp.cleanup()

    def test_should_use_noise_gates(self):
        if not nc.NOISE_AVAILABLE:
            self.skipTest("OpenSSL libcrypto unavailable")
        self.assertTrue(self.engine._should_use_noise({"hatch_sess": "abc"}))
        self.assertFalse(self.engine._should_use_noise({}))
        self.cfg.transport = "browser"
        self.assertFalse(self.engine._should_use_noise({"hatch_sess": "abc"}))
        self.cfg.transport = "auto"
        with patch.object(self.engine, "ensure_page"):
            self.assertFalse(self.engine._should_use_noise({"hatch_sess": "abc"}))

    def test_generate_auto_fallback_only_on_protocol_error(self):
        if not nc.NOISE_AVAILABLE:
            self.skipTest("OpenSSL libcrypto unavailable")
        # Protocol fallback error triggers browser path in auto mode.
        with patch("muse2api.engine.NoiseClient") as mock_nc, \
                patch.object(self.engine, "_should_use_noise", return_value=True), \
                patch.object(self.engine, "start") as mock_start, \
                patch.object(self.engine, "ensure_page") as mock_ep, \
                patch.object(self.engine, "reset_thread"), \
                patch.object(self.engine, "_scroll_bottom"), \
                patch.object(self.engine, "_clear_attachments"), \
                patch.object(self.engine, "_generate_attached", return_value={"filename": "fb.png", "via": "blob"}):
            mock_nc.return_value.generate.side_effect = nc.NoiseFallbackError("ws handshake failed")
            res = self.engine.generate({"hatch_sess": "tok"}, "a cat", expect="image", timeout=60)
            self.assertEqual(res["filename"], "fb.png")
            mock_start.assert_called_once()
            mock_ep.assert_called_once()

        # Domain errors must NEVER trigger Chromium fallback.
        for domain_err in (
            MuseAuthError("401"),
            MuseProxyError("407"),
            MuseQuotaExhaustedError("quota"),
            MuseModelRefusalError("refused"),
            MuseServiceBusyError("503"),
        ):
            with patch("muse2api.engine.NoiseClient") as mock_nc, \
                    patch.object(self.engine, "start") as mock_start:
                mock_nc.return_value.generate.side_effect = domain_err
                with self.assertRaises(type(domain_err)):
                    self.engine.generate({"hatch_sess": "tok"}, "a cat", expect="image", timeout=60)
                mock_start.assert_not_called()

        # transport="noise" never falls back to Chromium.
        self.cfg.transport = "noise"
        with patch("muse2api.engine.NoiseClient") as mock_nc, patch.object(self.engine, "start") as mock_start:
            mock_nc.return_value.generate.side_effect = nc.NoiseFallbackError("ws down")
            with self.assertRaises(MuseGenerationError):
                self.engine.generate({"hatch_sess": "tok"}, "a cat", expect="image", timeout=60)
            mock_start.assert_not_called()

    def test_7_day_rolling_video_quota_regex(self):
        for txt in (
            "这条仍未生成成功：近 7 天的视频额度已达上限，暂无可播放文件，整条 5 秒镜头缺失。",
            "Your video limit for the last 7 days has been reached.",
            "7-day video quota exhausted.",
            "本周视频额度已用完，请等待恢复。",
        ):
            self.assertTrue(MuseEngine._media_quota_exhausted(txt), f"missed: {txt}")
            self.assertFalse(MuseEngine._media_status_pending(txt), f"pending false positive: {txt}")
        self.assertFalse(MuseEngine._media_quota_exhausted("近 7 天内已成功生成 3 条视频。"))
        self.assertTrue(MuseEngine._media_status_pending(
            "已按你刚上传的这张图作为第一帧，开始生成了：16:9 横屏、5 秒。生成完成后我会直接把成品视频发到这里。"
        ))

    def test_multilingual_error_classification_tags_and_tool_signals(self):
        # Explicit [MUSE_ERR:...] tags (single code matches; echoed tag list does not)
        self.assertTrue(MuseEngine._media_quota_exhausted("[MUSE_ERR:QUOTA_7D] Hết lượt."))
        self.assertEqual(MuseEngine._summarize_model_error("[MUSE_ERR:QUOTA_7D] Hết lượt", "quota"), "7-day video limit reached")
        self.assertEqual(MuseEngine._summarize_model_error("[MUSE_ERR:QUOTA_24H] Hết lượt", "quota"), "24h video limit reached")
        self.assertTrue(MuseEngine._media_region_blocked("[MUSE_ERR:REGION] Không hỗ trợ."))
        self.assertEqual(MuseEngine._summarize_model_error("[MUSE_ERR:REGION] Không hỗ trợ.", "refusal"), "Region or IP not supported by Muse")
        self.assertTrue(MuseEngine._media_service_busy("[MUSE_ERR:BUSY] Đang bận."))
        self.assertFalse(MuseEngine._media_quota_exhausted("Use [MUSE_ERR:QUOTA] or [MUSE_ERR:REGION]"))

        # Vietnamese and other languages
        for txt, expected in (
            ("Mình đã thử tạo ngay bằng kênh tích hợp nhưng tài khoản đã hết hạn mức video trong 7 ngày qua.", "7-day video limit reached"),
            ("Tài khoản đã chạm giới hạn tạo video trong 24 giờ, vui lòng thử lại sau.", "24h video limit reached"),
            ("Trong khung này sợi yến còn nằm gần đáy lọ. Khi hạn mức hồi lại mình sẽ tạo video.", "Video quota reached"),
            ("過去7日間の動画生成枠の上限に達しました。", "7-day video limit reached"),
            ("24시간 동영상 생성 한도에 도달했습니다.", "24h video limit reached"),
            ("Has alcanzado el límite semanal de cuota de video.", "7-day video limit reached"),
            ("Votre quota quotidien de 24 heures est épuisé.", "24h video limit reached"),
            ("Das wöchentliche Kontingent für 7 Tage wurde erreicht.", "7-day video limit reached"),
            ("Лимит генерации видео за 7 дней исчерпан.", "7-day video limit reached"),
            ("Kuota pembuatan video 24 jam Anda sudah habis.", "24h video limit reached"),
            ("โควต้าสร้างวิดีโอ 7 วันของคุณหมดแล้ว", "7-day video limit reached"),
        ):
            self.assertTrue(MuseEngine._media_quota_exhausted(txt), f"missed quota: {txt}")
            self.assertFalse(MuseEngine._media_status_pending(txt), f"pending false positive: {txt}")
            self.assertEqual(MuseEngine._summarize_model_error(txt, "quota"), expected)

        vi_region = "Mình đã thử tạo ngay bằng kênh tích hợp nhưng khu vực của bạn hiện không hỗ trợ tạo video."
        self.assertTrue(MuseEngine._media_region_blocked(vi_region))
        self.assertTrue(bool(MuseEngine._media_refusal_text(vi_region, "video")))
        self.assertEqual(MuseEngine._summarize_model_error(vi_region, "refusal"), "Region or IP not supported by Muse")
        self.assertIsNone(nc._BUILTIN_PROMPT_RE.search(vi_region))

        self.assertTrue(MuseEngine._media_service_busy("Dịch vụ tạo video đang quá tải, tạm thời không khả dụng."))
        self.assertTrue(MuseEngine._media_policy_rejected("Yêu cầu này vi phạm chính sách nội dung của Muse."))
        self.assertFalse(MuseEngine._media_quota_exhausted("Image height is 429px on a sunny table."))
        self.assertFalse(MuseEngine._media_region_blocked("Settings\nRegion: US\nVideo"))

        # Raw non-user tool error fallback in history events
        hist_quota = [
            {"event_name": "message.user", "display_text": "prompt text"},
            {"event_name": "tool.result", "payload": {"role": "tool", "error": "7-day video quota exceeded"}},
            {"event_name": "message.assistant", "display_text": "Chưa có file video để giao."},
        ]
        with self.assertRaises(MuseQuotaExhaustedError) as ctx:
            nc._raise_classified_failure(self.engine, "Chưa có file video để giao.", hist_quota, "video")
        self.assertEqual(str(ctx.exception), "7-day video limit reached")

        # User prompt alone must not trigger tool-error fallback
        hist_user_only = [
            {"event_name": "message.user", "display_text": "A poster about 7-day video quota exceeded"},
            {"event_name": "message.assistant", "display_text": "Chưa có file video để giao."},
        ]
        with self.assertRaises(MuseGenerationError) as ctx2:
            nc._raise_classified_failure(self.engine, "Chưa có file video để giao.", hist_user_only, "video")
        self.assertTrue(str(ctx2.exception).startswith("Muse returned text only:"))

        # Tagged refusals must survive _media_refusal_text -> _summarize_model_error with verbatim reason
        tagged_policy = "[MUSE_ERR:POLICY] 生成失败，未产出可播放的 MP4。这条镜头被视频生成服务拦截了。"
        refusal_p = MuseEngine._media_refusal_text(tagged_policy, "video")
        self.assertEqual(
            MuseEngine._summarize_model_error(refusal_p, "refusal"),
            "Prompt rejected by Muse content policy: 生成失败，未产出可播放的 MP4。这条镜头被视频生成服务拦截了。",
        )
        self.assertFalse(MuseEngine._media_status_pending(tagged_policy))

        tagged_region = "[MUSE_ERR:REGION] 视频无法生成。"
        refusal_r = MuseEngine._media_refusal_text(tagged_region, "video")
        self.assertEqual(MuseEngine._summarize_model_error(refusal_r, "refusal"), "Region or IP not supported by Muse")

        untagged_block = "生成失败，未产出可播放的 MP4。这条镜头被视频生成服务拦截了。"
        self.assertTrue(MuseEngine._media_policy_rejected(untagged_block))
        self.assertEqual(
            MuseEngine._summarize_model_error(untagged_block, "refusal"),
            f"Prompt rejected by Muse content policy: {untagged_block}",
        )
        self.assertTrue(
            MuseEngine._summarize_model_error("甲" * 700 + " safety filter triggered", "refusal").startswith(
                "Prompt rejected by Muse content policy: "
            )
        )
        # Verbatim CJK text-only replies and safety-check blocks are preserved
        self.assertEqual(
            MuseEngine._summarize_model_error("该请求包含敏感画面，未生成图片。", "text_only"),
            "Muse returned text only: 该请求包含敏感画面，未生成图片。",
        )
        safety_check = "Generation was blocked by a safety check, so no image was produced for this shot."
        self.assertTrue(MuseEngine._media_policy_rejected(safety_check))
        self.assertEqual(
            MuseEngine._summarize_model_error(safety_check, "refusal"),
            f"Prompt rejected by Muse content policy: {safety_check}",
        )
        self.assertTrue(
            MuseEngine._media_status_pending(
                "Generating your 5-second clip from that first frame, survivor, crowbar, flickering headlights."
            )
        )


class StorePruneAndWireproxyEnvTests(unittest.TestCase):
    def test_store_prunes_old_finished_tasks_keeps_active_and_writes_compact(self):
        with tempfile.TemporaryDirectory(prefix="m2a-store-prune-") as td:
            cfg = Config(base_dir=td, profile_root=td)
            cfg.max_tasks = 50
            seed = {}
            for i in range(70):
                seed[f"done_{i}"] = {
                    "id": f"done_{i}", "kind": "image", "prompt": "p",
                    "status": "completed", "created_at": 1000 + i, "updated_at": 1000 + i,
                }
            seed["active_q"] = {
                "id": "active_q", "kind": "video", "prompt": "q",
                "status": "queued", "created_at": 10, "updated_at": 10,
            }
            seed["active_p"] = {
                "id": "active_p", "kind": "video", "prompt": "p",
                "status": "processing", "created_at": 11, "updated_at": 11,
            }
            os.makedirs(cfg.data_dir, exist_ok=True)
            with open(cfg.tasks_file, "w", encoding="utf-8") as f:
                json.dump(seed, f, indent=1)

            st = Store(cfg)
            self.assertEqual(len(st.tasks), 52)
            self.assertIn("active_q", st.tasks)
            self.assertIn("active_p", st.tasks)
            self.assertIn("done_69", st.tasks)
            self.assertNotIn("done_0", st.tasks)
            self.assertTrue(Path(st._db_path).is_file())
            # Reload from SQLite WAL without touching tasks.json
            os.unlink(cfg.tasks_file)
            st2 = Store(cfg)
            self.assertEqual(len(st2.tasks), 52)
            self.assertIn("active_q", st2.tasks)
            self.assertIn("done_69", st2.tasks)

    def test_wiremux_spawns_single_process_with_stdin_pipe(self):
        with tempfile.TemporaryDirectory(prefix="m2a-wm-env-") as td:
            cfg = Config(base_dir=td, profile_root=td)
            cfg.ensure_dirs()
            mgr = ProxyPoolManager(cfg)
            entry = {
                "id": "wg_envtest", "kind": "wireguard", "name": "t",
                "server": "http://127.0.0.1:18819", "local_port": 18819, "enabled": True,
            }
            mgr.entries = [entry]
            Path(mgr._wg_file("wg_envtest")).write_text("[Interface]\n", encoding="utf-8")

            fake_proc = MagicMock()
            fake_proc.pid = 99999
            fake_proc.poll.return_value = None
            fake_proc.stdin = MagicMock()
            with patch.object(mgr, "wiremux_available", return_value=True), \
                    patch("muse2api.proxy_pool.subprocess.Popen", return_value=fake_proc) as popen_mock, \
                    patch("muse2api.proxy_pool.socket.create_connection") as sock_mock:
                sock_mock.return_value.__enter__.return_value = MagicMock()
                mgr.start_entry("wg_envtest")
                cmd = popen_mock.call_args.args[0]
                self.assertEqual(cmd[1], "serve")
                self.assertEqual(popen_mock.call_args.kwargs["stdin"], subprocess.PIPE)
            mgr.stop_all()
            fake_proc.stdin.close.assert_called_once()

    def test_warm_connection_pool_and_session_seed(self):
        nc.invalidate_token_cache()
        nc.seed_session_vm("acc_seed", {"server": "http://127.0.0.1:18801"}, "vm-123")
        with nc._TOKEN_CACHE_LOCK:
            cached = nc._TOKEN_CACHE.get(("acc_seed", "http://127.0.0.1:18801"))
        self.assertIsNotNone(cached)
        self.assertEqual(cached["vm_id"], "vm-123")

        fake_ws = MagicMock()
        nc._checkin_warm_conn(("acc_seed", "http://127.0.0.1:18801"), {
            "ws": fake_ws, "relay": None, "send_cs": object(), "recv_cs": object(), "stream_id": 5, "vm_id": "vm-123",
        })
        self.assertEqual(nc.warm_pool_count(), 1)
        got = nc._checkout_warm_conn(("acc_seed", "http://127.0.0.1:18801"))
        self.assertIsNotNone(got)
        self.assertIs(got["ws"], fake_ws)
        self.assertEqual(nc.warm_pool_count(), 0)
        nc.invalidate_token_cache("acc_seed")

    def test_extract_done_text_from_transcript(self):
        pl = {
            "transcript": {
                "messages": [{
                    "role": "assistant",
                    "content": [{"type": "text", "text": "HELLO "}, {"type": "text", "text": "PUSH"}],
                }]
            }
        }
        self.assertEqual(nc.NoiseClient._extract_done_text(pl), "HELLO PUSH")

    def test_daemon_idle_checks_nested_runtime_work(self):
        self.assertFalse(nc.NoiseClient._is_health_payload_idle({
            "active_turn_count": 0,
            "active_subagent_count": None,
            "runtime_work": {
                "active_count": 2,
                "active_internal": 2,
                "active_children": {"subagent": 1, "tool_call": 1},
                "items": [{"class": "subagent"}],
            },
        }))
        self.assertTrue(nc.NoiseClient._is_health_payload_idle({
            "active_turn_count": 0,
            "active_subagent_count": None,
            "runtime_work": {
                "active_count": 0,
                "active_internal": 0,
                "active_user_facing": 0,
                "active_children": {"subagent": 0, "tool_call": 0},
                "items": [],
            },
        }))

    def test_idle_nudge_recovers_lazy_ack_and_skips_refusal(self):
        with tempfile.TemporaryDirectory(prefix="m2a-nudge-") as td:
            eng = MuseEngine(Config(base_dir=td, profile_root=td))
            client = nc.NoiseClient(eng, {"hatch_sess": "tok"}, account_id="acc1")
            clock = [100.0]

            def fake_mono():
                return clock[0]

            def fake_sleep(sec, stop_event=None):
                clock[0] += sec
                return False

            # 1. Lazy ack with idle VM triggers 1 execution nudge and delivers recovered video
            nudges = []
            def req_lazy(verb, path, body=None, timeout=10.0):
                if path == "/chat/stream":
                    if len(nudges) == 0 and isinstance(body, dict) and "No media file was produced yet" in str(body):
                        nudges.append(body)
                    return 200, {}, b'{"session_id":"sess-lazy"}'
                if path.startswith("/chat/history"):
                    if nudges:
                        evs = [{"event_name": "delta.presentation", "payload": {"data": {"videos": [
                            {"path": "sandbox://workspace/out.mp4", "mime": "video/mp4"}
                        ]}}}]
                    else:
                        evs = [{"event_name": "message.assistant", "message_id": "m1",
                                "display_text": "Generating your 5-second clip from that first frame.",
                                "display_text_ready": True}]
                    return 200, {}, json.dumps({"result": {"chat_events": evs}}).encode("utf-8")
                return 200, {}, b'{"ok":true}'

            with patch.object(nc.time, "monotonic", side_effect=fake_mono), \
                 patch.object(client, "connect", return_value="vm1"), \
                 patch.object(client, "_schedule_falco_sync"), \
                 patch.object(client, "_open_subscribe", return_value=None), \
                 patch.object(client, "_sleep_cancelable", side_effect=fake_sleep), \
                 patch.object(client, "_is_daemon_turn_idle", return_value=True), \
                 patch.object(client, "_download_candidate", return_value={"filename": "ok.mp4", "kind": "video", "size": 10}), \
                 patch.object(client, "request", side_effect=req_lazy), \
                 patch.object(client, "release_to_pool"), \
                 patch.object(client, "close"):
                out = client.generate("action", expect="video", timeout=120.0, _use_rust=False)
            self.assertEqual(out["filename"], "ok.mp4")
            self.assertEqual(len(nudges), 1)

            # 2. Verbatim CJK negative refusal fails fast with 0 nudges and preserves raw Chinese text
            refusal_nudges = []
            cjk_err = "该请求包含敏感内容，无法生成图片。"
            def req_refusal(verb, path, body=None, timeout=10.0):
                if path == "/chat/stream":
                    if isinstance(body, dict) and "No media file was produced yet" in str(body):
                        refusal_nudges.append(body)
                    return 200, {}, b'{"session_id":"sess-ref"}'
                if path.startswith("/chat/history"):
                    evs = [{"event_name": "message.assistant", "message_id": "m2",
                            "display_text": cjk_err, "display_text_ready": True}]
                    return 200, {}, json.dumps({"result": {"chat_events": evs}}).encode("utf-8")
                return 200, {}, b'{"ok":true}'

            with patch.object(nc.time, "monotonic", side_effect=fake_mono), \
                 patch.object(client, "connect", return_value="vm1"), \
                 patch.object(client, "_schedule_falco_sync"), \
                 patch.object(client, "_open_subscribe", return_value=None), \
                 patch.object(client, "_sleep_cancelable", side_effect=fake_sleep), \
                 patch.object(client, "_is_daemon_turn_idle", return_value=True), \
                 patch.object(client, "request", side_effect=req_refusal), \
                 patch.object(client, "release_to_pool"), \
                 patch.object(client, "close"):
                with self.assertRaises(MuseGenerationError) as ctx:
                    client.generate("draw", expect="image", timeout=120.0, _use_rust=False)
            self.assertEqual(len(refusal_nudges), 0)
            self.assertEqual(str(ctx.exception), f"Muse returned text only: {cjk_err}")

            # 3. Non-2xx HTTP status on nudge POST fails immediately without extra idle wait
            hist_calls = [0]
            def req_nudge_500(verb, path, body=None, timeout=10.0):
                if path == "/chat/stream":
                    if isinstance(body, dict) and "No media file was produced yet" in str(body):
                        return 500, {}, b"internal error"
                    return 200, {}, b'{"session_id":"sess-500"}'
                if path.startswith("/chat/history"):
                    hist_calls[0] += 1
                    evs = [{"event_name": "message.assistant", "message_id": "m3",
                            "display_text": "Should I generate this in 16:9?", "display_text_ready": True}]
                    return 200, {}, json.dumps({"result": {"chat_events": evs}}).encode("utf-8")
                return 200, {}, b'{"ok":true}'

            t_before = clock[0]
            with patch.object(nc.time, "monotonic", side_effect=fake_mono), \
                 patch.object(client, "connect", return_value="vm1"), \
                 patch.object(client, "_schedule_falco_sync"), \
                 patch.object(client, "_open_subscribe", return_value=None), \
                 patch.object(client, "_sleep_cancelable", side_effect=fake_sleep), \
                 patch.object(client, "_is_daemon_turn_idle", return_value=True), \
                 patch.object(client, "request", side_effect=req_nudge_500), \
                 patch.object(client, "release_to_pool"), \
                 patch.object(client, "close"):
                with self.assertRaises(MuseGenerationError) as ctx500:
                    client.generate("draw", expect="image", timeout=120.0, _use_rust=False)
            self.assertIn("Should I generate this in 16:9?", str(ctx500.exception))
            self.assertLess(clock[0] - t_before, 20.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

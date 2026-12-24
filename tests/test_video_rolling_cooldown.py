"""Rolling 24h video quota tracking, cooldown, load-balancing, and automatic failover."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory() as home:
    os.environ.update(MUSE2API_HOME=home, MUSE2API_PROFILE_ROOT=home,
                      MUSE2API_KEY="test-only")
    spec = importlib.util.spec_from_file_location("video_rolling_cooldown_candidate", ROOT / "src" / "muse2api" / "app.py")
    app = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = app
    spec.loader.exec_module(app)

    # 1. Quota reply classification & _media_status_pending guard.
    is_quota = app.MuseEngine._media_quota_exhausted
    is_pending = app.MuseEngine._media_status_pending
    for text in (
        "这条现在还是生成不了：内置视频通道的滚动 24 小时额度仍在耗尽周期内，我没有重复探额度。",
        "这条这次没生成出来——是 Muse 内置视频通道的滚动 24 小时额度已经用完了，系统直接返回了限额。",
        "通道仍返回滚动 24 小时视频额度已耗尽，没有成片文件返回。",
        "当前视频额度已用完，额度恢复后自动生成并交付这一版。",
        "Sorry, your rolling 24h video quota is exhausted.",
        "Daily video limit reached. Please try again later.",
    ):
        assert is_quota(text), f"should detect quota exhaustion: {text}"
        assert not is_pending(text), f"quota reply must not be treated as pending: {text}"

    for text in (
        "已开始使用内置视频通道生成，预计需要 2 分钟。",
        "滚动 24 小时视频额度已恢复，视频已生成，等待附件加载。",
        "视频已生成，规格正好：720x1280 竖屏、时长 6 秒。",
        "",
    ):
        assert not is_quota(text), f"false positive on non-quota text: {text}"
    print("PASS: rolling 24h quota exhaustion replies are classified cleanly")

    # 2. Load balancing by lowest 24h video count & video-only cooldown isolation.
    a1 = app.store.add_account({"hatch_sess": "one", "hatch_vml": "one",
                                "hatch_native_auth_device": "one"}, "one")
    a2 = app.store.add_account({"hatch_sess": "two", "hatch_vml": "two",
                                "hatch_native_auth_device": "two"}, "two")
    a3 = app.store.add_account({"hatch_sess": "three", "hatch_vml": "three",
                                "hatch_native_auth_device": "three"}, "three")

    now = int(time.time())
    for a in app.store.accounts:
        a["ok"] = True
        if a["id"] == a1["id"]:
            # 35 videos; oldest was 22.5h ago -> rolls off in ~1.5h.
            a["video_timestamps"] = [now - int(22.5 * 3600) + i * 60 for i in range(35)]
            a["last_used"] = now - 600
        elif a["id"] == a2["id"]:
            a["video_timestamps"] = [now - 7200, now - 3600, now - 1800]
            a["last_used"] = now - 500
        elif a["id"] == a3["id"]:
            a["video_timestamps"] = [now - 3600]
            a["last_used"] = now - 10  # Most recently used, yet lowest 24h count.

    picked = app.store.pick_account(kind="video", record_use=False)
    assert picked["id"] == a3["id"], f"expected lowest-24h-count account {a3['id']}, got {picked['id']}"
    print("PASS: video scheduler prefers lowest 24h completed video count")

    # 3. Rolling cooldown duration calculation & escalation.
    until1 = app.store.mark_video_cooldown(a1["id"], "滚动 24 小时视频额度已耗尽", mode="quota")
    delta1 = until1 - int(time.time())
    assert 5400 <= delta1 <= 6000, f"expected ~1.5h+5m rolling cooldown, got {delta1}s"

    until2 = app.store.mark_video_cooldown(a1["id"], "仍在耗尽周期内", mode="quota")
    delta2 = until2 - int(time.time())
    assert delta2 >= 7100, f"expected >=2h escalated cooldown on streak=2, got {delta2}s"

    # Cooling account is skipped for video, yet still usable for image & chat.
    assert app.store.pick_account(kind="video", exclude_ids={a2["id"], a3["id"]}, record_use=False) is None
    img_acc = app.store.pick_account(kind="image", exclude_ids={a2["id"], a3["id"]}, record_use=False)
    assert img_acc and img_acc["id"] == a1["id"], "video cooldown must not block image generation"
    chat_acc = app.store.pick_account(kind="chat", exclude_ids={a2["id"], a3["id"]}, record_use=False)
    assert chat_acc and chat_acc["id"] == a1["id"], "video cooldown must not block chat"
    print("PASS: rolling cooldown calculation, escalation, and video-only isolation")

    # 4. Timeout cooldown distinguishes fresh accounts (20m) vs high-usage accounts (>=1h).
    u_short = app.store.mark_video_cooldown(a2["id"], "等待生成超时，未出现新的生成结果", mode="timeout")
    assert 1100 <= (u_short - int(time.time())) <= 1300, u_short - int(time.time())
    assert app.store.clear_video_cooldown(a2["id"]) is True
    assert app.store.clear_video_cooldown(a1["id"]) is True
    # Reset a1 timestamps to 0 so we can test intra-task failover deterministically.
    for a in app.store.accounts:
        a["video_timestamps"] = []
        a["last_used"] = 0.0
    a1_ref = app.store.get_account(a1["id"])
    a2_ref = app.store.get_account(a2["id"])
    a3_ref = app.store.get_account(a3["id"])
    a1_ref["last_used"] = 1.0
    a2_ref["last_used"] = 2.0
    a3_ref["last_used"] = 3.0

    # 5. Intra-task automatic failover on MuseQuotaExhaustedError.
    calls = []

    def quota_then_ok(cookies, prompt, **kwargs):
        sess = cookies["hatch_sess"]
        calls.append(sess)
        if sess == "one":
            raise app.MuseQuotaExhaustedError("账号视频/媒体额度已耗尽: 滚动 24 小时视频额度已用完")
        return {"filename": f"{sess}.mp4", "size": 42, "kind": "video"}

    with patch.object(app, "_renew_and_persist", side_effect=lambda ident, **_: app.store.get_account(ident)), \
         patch.object(app.engine, "start"), patch.object(app.engine, "reset_thread"), \
         patch.object(app.engine, "close_current_page"), \
         patch.object(app.engine, "generate", side_effect=quota_then_ok):
        res, used_id = app._run_generation_locked("video prompt", "video", 120,
                                                  deadline=app.time.monotonic() + 120)
    assert res["filename"] == "two.mp4" and used_id == a2["id"], (res, used_id)
    assert calls == ["one", "two"], calls
    assert app.store.is_video_cooling(app.store.get_account(a1["id"])), "exhausted account must be cooled"
    assert len(app.store.get_account(a2["id"])["video_timestamps"]) == 1, "winning account must record video timestamp"
    print("PASS: quota exhaustion cools the exhausted account and fails over within the same task")

    # 6. Fast-fail when ALL enabled accounts are cooling.
    app.store.mark_video_cooldown(a2["id"], "quota", mode="quota")
    app.store.mark_video_cooldown(a3["id"], "quota", mode="quota")
    t0 = time.monotonic()
    try:
        app.ACCOUNT_POOL.acquire(kind="video", timeout=10.0)
    except app.MuseQuotaExhaustedError as exc:
        assert time.monotonic() - t0 < 1.0, "all-cooling acquire must fail fast"
        assert "cooling down" in str(exc), str(exc)
    else:
        raise AssertionError("all-cooling acquire did not raise MuseQuotaExhaustedError")
    print("PASS: all-cooling pool fails fast with earliest recovery message")

    # 7. Startup seeding ignores restart-interrupted tasks and restores cooldown from real failures.
    app.store.clear_video_cooldown(a1["id"])
    a1_obj = app.store.get_account(a1["id"])
    a1_obj["video_cooldown_cleared_at"] = 0
    a1_obj["video_timestamps"] = []
    app.store.tasks = {
        "t_ok_1": {"kind": "video", "account": a1["id"], "status": "completed",
                   "created_at": now - int(22 * 3600), "updated_at": now - int(22 * 3600) + 90},
        "t_quota": {"kind": "video", "account": a1["id"], "status": "failed",
                    "created_at": now - 1800, "updated_at": now - 1700,
                    "error": "模型未生成媒体，仅返回文本: 滚动 24 小时视频额度已耗尽"},
        "t_restart": {"kind": "video", "account": a1["id"], "status": "failed",
                      "created_at": now - 60, "updated_at": now - 30,
                      "error": "服务重启中断了任务，请重新提交"},
    }
    app.store.seed_video_history_from_tasks()
    assert len(a1_obj["video_timestamps"]) == 1, a1_obj["video_timestamps"]
    assert app.store.is_video_cooling(a1_obj), "restart-interrupted task must not mask prior quota failure"
    print("PASS: startup seeding ignores restart interruptions and restores rolling cooldown")

    # 8. 7-day video limit cooldown escalates 6h -> 12h -> 24h AND woken streak>=1 accounts stay behind healthy streak=0 accounts.
    app.store.clear_video_cooldown(a1["id"])
    app.store.clear_video_cooldown(a2["id"])
    app.store.clear_video_cooldown(a3["id"])
    now = int(time.time())
    u7_1 = app.store.mark_video_cooldown(a1["id"], "近 7 天视频额度已达上限", mode="quota")
    assert 6 * 3600 - 30 <= (u7_1 - now) <= 6 * 3600 + 30, f"1st 7d hit must cool 6h, got {u7_1 - now}s"
    u7_2 = app.store.mark_video_cooldown(a1["id"], "last 7 days limit reached", mode="quota")
    assert 12 * 3600 - 30 <= (u7_2 - now) <= 12 * 3600 + 30, f"2nd 7d hit must cool 12h, got {u7_2 - now}s"
    u7_3 = app.store.mark_video_cooldown(a1["id"], "7-day video limit reached", mode="quota")
    assert 24 * 3600 - 30 <= (u7_3 - now) <= 24 * 3600 + 30, f"3rd 7d hit must cool 24h, got {u7_3 - now}s"

    # Simulate a1 waking from 7d cooldown with 0 recent videos and ancient last_used,
    # while healthy a2/a3 already generated 6 videos today (streak=0).
    a1_ref = app.store.get_account(a1["id"])
    a2_ref = app.store.get_account(a2["id"])
    a3_ref = app.store.get_account(a3["id"])
    a1_ref["video_cooldown_until"] = now - 60
    a1_ref["video_timestamps"] = []
    a1_ref["last_used"] = 1.0
    a2_ref["video_timestamps"] = [now - 600] * 6
    a2_ref["last_used"] = float(now - 5)
    a3_ref["video_timestamps"] = [now - 600] * 4
    a3_ref["last_used"] = float(now - 5)
    picked_healthy = app.store.pick_account(kind="video", record_use=False)
    assert picked_healthy["id"] == a3["id"], f"woken streak>=1 zombie cut ahead of healthy account: {picked_healthy}"
    # Only when all healthy accounts are excluded should the woken streak>=1 account be probed.
    picked_probe = app.store.pick_account(kind="video", exclude_ids={a2["id"], a3["id"]}, record_use=False)
    assert picked_probe["id"] == a1["id"], f"expected fallback probe of a1, got {picked_probe}"
    # If the probe succeeds, streak resets to 0 and a1 rejoins the healthy pool ahead of busier accounts.
    app.store.record_video_success(a1["id"])
    picked_recovered = app.store.pick_account(kind="video", record_use=False)
    assert picked_recovered["id"] == a1["id"], f"recovered account should rejoin healthy pool, got {picked_recovered}"

    # 9. Streaming fail-fast quota readiness waits for window phrase before cancelling.
    assert not app.MuseEngine._streaming_quota_ready("未生成 MP4，视频额度已达上限")
    assert app.MuseEngine._streaming_quota_ready("未生成 MP4，视频额度已达上限（last 7 days limit）")
    assert app.MuseEngine._streaming_quota_ready("当前视频额度已用完，请稍后再试。")
    print("PASS: 7d escalation (6h/12h/24h), anti-inversion scheduling, and streaming fail-fast")

    # 10. Separate schedulers: Image/Chat uses weekly token quota, Video uses rolling 7d + 24h video counts.
    app.store.clear_video_cooldown(a1["id"])
    app.store.clear_video_cooldown(a2["id"])
    app.store.clear_video_cooldown(a3["id"])
    a4 = app.store.add_account({"hatch_sess": "four", "hatch_vml": "four",
                                "hatch_native_auth_device": "four"}, "four")
    now = int(time.time())
    for a in app.store.accounts:
        a["ok"] = True
        a["video_timestamps"] = []
        a["video_quota_streak"] = 0
        a["last_used"] = 10.0

    # a1: token week expiring in 6h (65% used), 6 videos 3d ago (v7d=6, v24=0)
    # a2: token week resets in 5d (0% used), 12 videos 3d ago (v7d=12, v24=0)
    # a3: token week resets in 5d (70% used, oldest last_used), 0 videos (v7d=0, v24=0)
    # a4: token week resets in 4d (95% used), 3 videos 2d ago (v7d=3, v24=0)
    app.store.update_account(a1["id"], quota={"found": True, "weekly_used_pct": 65, "weekly_reset_at": now + 6 * 3600})
    app.store.update_account(a2["id"], quota={"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 5 * 86400})
    app.store.update_account(a3["id"], quota={"found": True, "weekly_used_pct": 70, "weekly_reset_at": now + 5 * 86400})
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 95, "weekly_reset_at": now + 4 * 86400})
    app.store.get_account(a1["id"])["video_timestamps"] = [now - 3 * 86400 + i * 60 for i in range(6)]
    app.store.get_account(a2["id"])["video_timestamps"] = [now - 3 * 86400 + i * 60 for i in range(12)]
    app.store.get_account(a3["id"])["video_timestamps"] = []
    app.store.get_account(a4["id"])["video_timestamps"] = [now - 2 * 86400 + i * 60 for i in range(3)]
    app.store.get_account(a3["id"])["last_used"] = 1.0

    # Image drains token-expiring-soon a1 first, then lowest weekly % (a2 0% > a3 70% > a4 95%).
    p_img_exp = app.store.pick_account(kind="image", record_use=False)
    assert p_img_exp["id"] == a1["id"], f"expected expiring-soon a1 first for image, got {p_img_exp['id']}"
    p_img_low = app.store.pick_account(kind="image", exclude_ids={a1["id"]}, record_use=False)
    assert p_img_low["id"] == a2["id"], f"expected 0%-weekly a2 for image, got {p_img_low['id']}"
    p_img_mid = app.store.pick_account(kind="image", exclude_ids={a1["id"], a2["id"]}, record_use=False)
    assert p_img_mid["id"] == a3["id"], f"expected 70%-weekly a3 ahead of 95% a4, got {p_img_mid['id']}"

    # Image ranks >=98% WITH extra_left (tier 1) ahead of >=98% WITHOUT extra_left (tier 2),
    # and treats exhausted extra_left (extra_used_pct=100 or "0 tokens left") as tier 2.
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 100, "weekly_reset_at": now + 4 * 86400, "extra_left": "2B tokens left"})
    app.store.update_account(a3["id"], quota={"found": True, "weekly_used_pct": 100, "weekly_reset_at": now + 4 * 86400})
    p_img_extra = app.store.pick_account(kind="image", exclude_ids={a1["id"], a2["id"]}, record_use=False)
    assert p_img_extra["id"] == a4["id"], f"extra_left account a4 must beat exhausted a3, got {p_img_extra['id']}"
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 100, "weekly_reset_at": now + 4 * 86400, "extra_used_pct": 100, "extra_left": "0 tokens left"})
    app.store.update_account(a3["id"], quota={"found": True, "weekly_used_pct": 95, "weekly_reset_at": now + 4 * 86400})
    p_img_dry_extra = app.store.pick_account(kind="image", exclude_ids={a1["id"], a2["id"]}, record_use=False)
    assert p_img_dry_extra["id"] == a3["id"], f"95% a3 (tier 1) must beat dry 100%/0-left a4 (tier 2), got {p_img_dry_extra['id']}"
    app.store.update_account(a3["id"], quota={"found": True, "weekly_used_pct": 70, "weekly_reset_at": now + 5 * 86400})
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 95, "weekly_reset_at": now + 4 * 86400})

    # Stale weekly_reset_at in the past treats a4 (cached 99%) as freshly reset 0% for image.
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 99, "weekly_reset_at": now - 60})
    app.store.get_account(a4["id"])["last_used"] = 0.5
    p_fresh = app.store.pick_account(kind="image", exclude_ids={a1["id"]}, record_use=False)
    assert p_fresh["id"] == a4["id"], f"past weekly_reset_at must treat a4 as 0% fresh, got {p_fresh['id']}"
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 95, "weekly_reset_at": now + 4 * 86400})

    # Video ignores token weekly_reset_at and strictly balances by rolling (v7d, v24): a3 (0) < a4 (3) < a1 (6) < a2 (12).
    p_v1 = app.store.pick_account(kind="video", record_use=False)
    assert p_v1["id"] == a3["id"], f"video must pick lowest v7d (a3=0), not token-expiring a1: got {p_v1['id']}"
    p_v2 = app.store.pick_account(kind="video", exclude_ids={a3["id"]}, record_use=False)
    assert p_v2["id"] == a4["id"], f"video must pick next lowest v7d (a4=3), got {p_v2['id']}"
    p_v3 = app.store.pick_account(kind="video", exclude_ids={a3["id"], a4["id"]}, record_use=False)
    assert p_v3["id"] == a1["id"], f"video must pick a1 (v7d=6) ahead of a2 (v7d=12), got {p_v3['id']}"

    # Video v24 tie-break: equal v7d=5 prefers fewer 24h videos (a1 v24=0 beats a3 v24=5).
    app.store.get_account(a1["id"])["video_timestamps"] = [now - 3 * 86400 + i * 60 for i in range(5)]
    app.store.get_account(a3["id"])["video_timestamps"] = [now - 600 + i * 10 for i in range(5)]
    app.store.get_account(a4["id"])["video_timestamps"] = [now - 3 * 86400 + i * 60 for i in range(10)]
    p_tie = app.store.pick_account(kind="video", record_use=False)
    assert p_tie["id"] == a1["id"], f"equal v7d=5 must prefer v24=0 (a1) over v24=5 (a3), got {p_tie['id']}"

    # Video 24h soft cap: a3 at 18 videos today (high_24h=1) yields to a2 with v7d=20, v24=0 (high_24h=0).
    app.store.get_account(a3["id"])["video_timestamps"] = [now - 1800 + i * 30 for i in range(app.store.VIDEO_24H_EXPIRING_CAP)]
    app.store.get_account(a2["id"])["video_timestamps"] = [now - 4 * 86400 + i * 60 for i in range(20)]
    p_cap = app.store.pick_account(kind="video", exclude_ids={a1["id"], a4["id"]}, record_use=False)
    assert p_cap["id"] == a2["id"], f"high_24h=1 a3 must yield to v24=0 a2, got {p_cap['id']}"

    # Zero cross-blocking: Image/Chat 100% weekly token (even without extra_left) NEVER blocks or penalizes Video.
    app.store.get_account(a3["id"])["video_timestamps"] = []
    app.store.update_account(a3["id"], quota={"found": True, "weekly_used_pct": 100, "weekly_reset_at": now + 3 * 86400})
    p_vid_no_cross = app.store.pick_account(kind="video", record_use=False)
    assert p_vid_no_cross["id"] == a3["id"], f"100% weekly token on a3 must not cross-block video (v7d=0), got {p_vid_no_cross['id']}"
    # Meanwhile Image still avoids 100% a3 and picks low-% a2/a1 instead.
    p_img_skips_100 = app.store.pick_account(kind="image", record_use=False)
    assert p_img_skips_100["id"] != a3["id"], f"image must still avoid 100% a3, got {p_img_skips_100['id']}"

    # Zero cross-blocking: active video cooldown NEVER blocks Image/Chat, and Image/Chat success preserves video cooldown note.
    app.store.mark_video_cooldown(a1["id"], "7-day video limit reached", mode="quota")
    cool_note_before = app.store.get_account(a1["id"])["note"]
    p_img_while_cool = app.store.pick_account(kind="image", record_use=False)
    assert p_img_while_cool["id"] == a1["id"], f"video cooldown on a1 must not block image, got {p_img_while_cool['id']}"
    app.store.mark(a1["id"], True, "")
    assert app.store.is_video_cooling(app.store.get_account(a1["id"])), "image success must not clear video cooldown"
    assert app.store.get_account(a1["id"])["note"] == cool_note_before, "image success must preserve video cooldown note"
    app.store.clear_video_cooldown(a1["id"])

    # Zero cross-blocking: Chat never blocks behind an account busy running a video.
    app.ACCOUNT_POOL.busy_accounts.add(a1["id"])
    try:
        picked_chat = app._pick_chat_account()
        assert picked_chat and picked_chat["id"] != a1["id"], f"chat pre-pick must skip busy video account a1, got {picked_chat}"
        used_chat_acc: list[str] = []
        with (
            patch.object(app, "_renew_and_persist", return_value=None),
            patch.object(app, "_sync_cookies"),
            patch.object(app.engine, "start"),
            patch.object(app.engine, "close_current_page"),
            patch.object(
                app.engine,
                "chat_stream",
                side_effect=lambda ck, p, exp, to, account_id=None, **kw: (used_chat_acc.append(account_id) or iter(["ok"])),
            ),
        ):
            chunks = list(app.safe_chat_stream(app.store.get_account(a1["id"])["cookies"], "hi", None, 2, a1["id"]))
        assert chunks == ["ok"] and used_chat_acc and used_chat_acc[0] != a1["id"], (chunks, used_chat_acc)
    finally:
        app.ACCOUNT_POOL.busy_accounts.discard(a1["id"])
    print("PASS: zero cross-blocking between image/chat and video (quota, cooldown, busy accounts)")

    # 11. 7-day timestamp retention, list_accounts video_7d_count, and 7d task history backfill.
    app.store.get_account(a1["id"])["video_timestamps"] = [now - 8 * 86400, now - 3 * 86400, now - 1200]
    app.store.record_video_success(a1["id"])
    ts_after = app.store.get_account(a1["id"])["video_timestamps"]
    assert len(ts_after) == 3 and ts_after[0] == now - 3 * 86400, f"expected 7d retention pruning >7d only, got {ts_after}"
    listed = {x["id"]: x for x in app.store.list_accounts()}
    assert listed[a1["id"]]["video_7d_count"] == 3 and listed[a1["id"]]["video_24h_count"] == 2, listed[a1["id"]]

    # seed_video_history_from_tasks backfills completed videos from 4 days ago into 7d count without inflating 24h count.
    app.store.tasks = {
        "vid_4d_ago": {
            "id": "vid_4d_ago",
            "kind": "video",
            "status": "completed",
            "account": a1["id"],
            "created_at": now - 4 * 86400,
            "updated_at": now - 4 * 86400 + 60,
        }
    }
    app.store.seed_video_history_from_tasks()
    listed2 = {x["id"]: x for x in app.store.list_accounts()}
    assert listed2[a1["id"]]["video_7d_count"] == 4 and listed2[a1["id"]]["video_24h_count"] == 2, listed2[a1["id"]]
    print("PASS: 7-day video timestamp retention, video_7d_count, and 7d task backfill")

    # 12. Rolling 7-day video cooldown (independent of token weekly_reset_at) and async HTTP quota refresh.
    # Case A: oldest video in 7d rolls off in 2h (<6h) -> early unlock in 2h+5m even if token week resets in 5d.
    app.store.clear_video_cooldown(a2["id"])
    app.store.update_account(a2["id"], quota={"found": True, "weekly_used_pct": 40, "weekly_reset_at": now + 5 * 86400})
    oldest_2h_left = now - (7 * 86400 - 2 * 3600)
    app.store.get_account(a2["id"])["video_timestamps"] = [oldest_2h_left, now - 3 * 86400, now - 1800]
    u_early = app.store.mark_video_cooldown(a2["id"], "7-day video limit reached", mode="quota")
    assert abs((u_early - now) - (2 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_early - now)

    # Case B: >=15 tracked 7d videos whose oldest rolls off in 18h -> wakes at 18h+5m (not 6h probe, not token weekly_reset_at).
    app.store.clear_video_cooldown(a3["id"])
    app.store.update_account(a3["id"], quota={"found": True, "weekly_used_pct": 10, "weekly_reset_at": now + 5 * 86400})
    oldest_18h_left = now - (7 * 86400 - 18 * 3600)
    app.store.get_account(a3["id"])["video_timestamps"] = [oldest_18h_left + i * 60 for i in range(app.store.VIDEO_7D_TRACKED_MIN)]
    u_tracked = app.store.mark_video_cooldown(a3["id"], "7-day video limit reached", mode="quota")
    assert abs((u_tracked - now) - (18 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_tracked - now)

    # Case C: <15 tracked 7d videos with oldest far away -> escalates 6h -> 12h -> 24h regardless of token weekly_reset_at.
    app.store.clear_video_cooldown(a4["id"])
    app.store.update_account(a4["id"], quota={"found": True, "weekly_used_pct": 20, "weekly_reset_at": now + 4 * 86400})
    app.store.get_account(a4["id"])["video_timestamps"] = [now - 2 * 86400, now - 86400]
    u_s1 = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    u_s2 = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    u_s3 = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    assert 6 * 3600 - 30 <= (u_s1 - now) <= 6 * 3600 + 30, (u_s1 - now)
    assert 12 * 3600 - 30 <= (u_s2 - now) <= 12 * 3600 + 30, (u_s2 - now)
    assert 24 * 3600 - 30 <= (u_s3 - now) <= 24 * 3600 + 30, (u_s3 - now)

    # Async HTTP quota refresh updates quota without disturbing an active 7d video cooldown,
    # avoids rewriting the full accounts backup JSON, and never clobbers newer cookies.
    threads = []
    orig_thread = app.threading.Thread

    def _cap_thread(*args, **kwargs):
        t = orig_thread(*args, **kwargs)
        threads.append(t)
        return t

    exact_reset_3d = now + 3 * 86400
    a4_before_ck = dict(app.store.get_account(a4["id"])["cookies"])

    def _fake_quota_with_concurrent_rotation(cookies_snap, exp_snap, proxy=None, timeout=8.0):
        # Simulate another flow rotating hatch_sess while HTTP quota check is in flight
        app.store.update_account(a4["id"], cookies={**a4_before_ck, "hatch_sess": "newer_sess"})
        return {
            "quota": {"found": True, "weekly_used_pct": 88, "weekly_reset_at": exact_reset_3d, "checked_at": now},
            "rotated": True,
            "cookies": {**cookies_snap, "hatch_vml": "rotated_vml"},
            "cookies_exp": {"hatch_vml": now + 86400},
        }

    backup_calls = [0]
    orig_backup = app.store._write_accounts_backup

    def _count_backup():
        backup_calls[0] += 1
        return orig_backup()

    with (
        patch.object(app.threading, "Thread", side_effect=_cap_thread),
        patch.object(app.engine, "fetch_quota_http", side_effect=_fake_quota_with_concurrent_rotation),
    ):
        app._schedule_quota_refresh(a4["id"], min_interval=0.0)
        for t in threads:
            t.join(timeout=5)
    a4_after = app.store.get_account(a4["id"])
    assert a4_after["quota"]["weekly_used_pct"] == 88, a4_after["quota"]
    assert a4_after["video_cooldown_until"] == u_s3, "token quota refresh must not overwrite rolling 7d video cooldown"
    assert a4_after["cookies"]["hatch_sess"] == "newer_sess", "stale quota snapshot must not clobber newer hatch_sess"
    assert a4_after["cookies"]["hatch_vml"] == "rotated_vml", "rotated cookie delta must still be merged"

    # Quota-only refresh (no cookie rotation) must not rewrite full JSON backup on the hot path.
    threads.clear()
    with (
        patch.object(app.threading, "Thread", side_effect=_cap_thread),
        patch.object(app.store, "_write_accounts_backup", side_effect=_count_backup),
        patch.object(
            app.engine,
            "fetch_quota_http",
            return_value={
                "quota": {"found": True, "weekly_used_pct": 89, "weekly_reset_at": exact_reset_3d, "checked_at": now + 1},
                "rotated": False,
            },
        ),
    ):
        app._schedule_quota_refresh(a4["id"], min_interval=0.0)
        for t in threads:
            t.join(timeout=5)
    assert backup_calls[0] == 0, f"quota-only refresh rewrote full backup {backup_calls[0]} times"
    assert app.store.get_account(a4["id"])["quota"]["weekly_used_pct"] == 89

    # Idle chat path (_pick_chat_account + safe_chat_stream) counts use_count exactly once.
    pre_acc = app._pick_chat_account()
    assert pre_acc is not None
    uses_before = int(pre_acc.get("use_count") or 0)
    with (
        patch.object(app, "_renew_and_persist", return_value=None),
        patch.object(app, "_sync_cookies"),
        patch.object(app, "_schedule_quota_refresh") as mock_chat_q,
        patch.object(app.engine, "start"),
        patch.object(app.engine, "close_current_page"),
        patch.object(app.engine, "chat_stream", return_value=iter(["hi"])),
    ):
        out_chunks = list(app.safe_chat_stream(pre_acc["cookies"], "hello", None, 2, pre_acc["id"]))
    assert out_chunks == ["hi"]
    assert int(app.store.get_account(pre_acc["id"]).get("use_count") or 0) == uses_before + 1
    mock_chat_q.assert_called_once()
    print("PASS: rolling 7d video cooldown, single-counted chat, and non-interfering async HTTP quota refresh")

    # 13. Per-account video_enabled=False excludes account from Video while keeping Image & Chat active.
    app.store.update_account(a1["id"], video_enabled=False)
    app.store.update_account(a2["id"], video_enabled=False)
    app.store.update_account(a3["id"], video_enabled=False)
    app.store.update_account(a4["id"], video_enabled=False)
    assert app.store.pick_account(kind="video", record_use=False) is None
    assert not app.store.has_non_cooling_video_account()
    assert app.store.pick_account(kind="image", record_use=False) is not None
    assert app.store.pick_account(kind="chat", record_use=False) is not None
    app.store.update_account(a2["id"], video_enabled=True)
    app.store.clear_video_cooldown(a2["id"])
    picked_vid = app.store.pick_account(kind="video", record_use=False)
    assert picked_vid and picked_vid["id"] == a2["id"]
    print("PASS: per-account video_enabled=False isolates Video without blocking Image/Chat")

    # 14. Multilingual pending-media detection + fail-safe language-agnostic daemon active probe.
    for ptxt in (
        "5秒の動画を生成しています。",
        "5초 영상을 생성 중입니다.",
        "Estoy generando el video de 5 segundos.",
        "กำลังสร้างวิดีโอ 5 วินาทีอยู่ครับ",
        "Sedang membuat video 5 detik.",
    ):
        assert app.engine._media_status_pending(ptxt), f"missed pending: {ptxt}"
    from muse2api.noise_client import NoiseClient
    ns = NoiseClient.__new__(NoiseClient)
    ns.request = lambda *_a, **_kw: (200, {}, b'{"active_turn_count":0,"runtime_work":{"active_count":1}}')
    assert ns._is_daemon_actively_working() is True
    ns.request = lambda *_a, **_kw: (200, {}, b'{"active_turn_count":0,"runtime_work":{"active_count":0}}')
    assert ns._is_daemon_actively_working() is False
    ns.request = lambda *_a, **_kw: (502, {}, b"bad gateway")
    assert ns._is_daemon_actively_working() is False
    print("PASS: multilingual pending-media and fail-safe daemon active probe")

print("ALL VIDEO ROLLING COOLDOWN TESTS PASSED!")

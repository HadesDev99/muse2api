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
         patch.object(app, "_schedule_quota_refresh"), \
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
    app.store.get_account(a2["id"])["video_timestamps"] = [now - 1 * 86400 + i * 60 for i in range(12)]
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

    # Video 24h soft cap: a3 at 18 videos today (high_24h=1) yields to a2 with v7d=20 in current cycle, v24=0 (high_24h=0).
    app.store.get_account(a3["id"])["video_timestamps"] = [now - 1800 + i * 30 for i in range(app.store.VIDEO_24H_EXPIRING_CAP)]
    app.store.get_account(a2["id"])["video_timestamps"] = [now - int(1.5 * 86400) + i * 60 for i in range(20)]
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

    # 12. 7-day video cooldown: rolling 7d fallback when weekly_reset_at is absent, exact weekly_reset_at when present.
    # Case A (no weekly_reset_at): oldest video in 7d rolls off in 2h (<6h) -> early unlock in 2h+5m.
    app.store.clear_video_cooldown(a2["id"])
    app.store.get_account(a2["id"])["quota"] = None
    oldest_2h_left = now - (7 * 86400 - 2 * 3600)
    app.store.get_account(a2["id"])["video_timestamps"] = [oldest_2h_left, now - 3 * 86400, now - 1800]
    u_early = app.store.mark_video_cooldown(a2["id"], "7-day video limit reached", mode="quota")
    assert abs((u_early - now) - (2 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_early - now)

    # Case B (no weekly_reset_at): >=15 tracked 7d videos whose oldest rolls off in 18h -> wakes at 18h+5m.
    app.store.clear_video_cooldown(a3["id"])
    app.store.get_account(a3["id"])["quota"] = None
    oldest_18h_left = now - (7 * 86400 - 18 * 3600)
    app.store.get_account(a3["id"])["video_timestamps"] = [oldest_18h_left + i * 60 for i in range(app.store.VIDEO_7D_TRACKED_MIN)]
    u_tracked = app.store.mark_video_cooldown(a3["id"], "7-day video limit reached", mode="quota")
    assert abs((u_tracked - now) - (18 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_tracked - now)

    # Case C (no weekly_reset_at): <15 tracked 7d videos with oldest far away -> escalates 6h -> 12h -> 24h.
    app.store.clear_video_cooldown(a4["id"])
    app.store.get_account(a4["id"])["quota"] = None
    app.store.get_account(a4["id"])["video_timestamps"] = [now - 2 * 86400, now - 86400]
    u_s1 = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    u_s2 = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    u_s3 = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    assert 6 * 3600 - 30 <= (u_s1 - now) <= 6 * 3600 + 30, (u_s1 - now)
    assert 12 * 3600 - 30 <= (u_s2 - now) <= 12 * 3600 + 30, (u_s2 - now)
    assert 24 * 3600 - 30 <= (u_s3 - now) <= 24 * 3600 + 30, (u_s3 - now)

    # Async HTTP quota refresh updates token quota without clobbering active video cooldown
    # (token weekly_reset_at is decoupled from the independent 7-day video cycle),
    # avoids rewriting the full accounts backup JSON, and never clobbers newer cookies.
    threads = []
    orig_thread = app.threading.Thread

    def _cap_thread(*args, **kwargs):
        t = orig_thread(*args, **kwargs)
        threads.append(t)
        return t

    exact_reset_3d = now + 3 * 86400
    a4_cd_before = app.store.get_account(a4["id"])["video_cooldown_until"]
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
    assert a4_after["video_cooldown_until"] == a4_cd_before, (
        "token weekly_reset_at discovery must not overwrite independent 7d video cooldown"
    )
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

    # 15. Second-based video tracking, scheduling (fewest 7d seconds first), 24h recovery stats, and duration backfill.
    for acc_x in (a1, a2, a3, a4):
        app.store.update_account(acc_x["id"], video_enabled=True, ok=True)
        app.store.clear_video_cooldown(acc_x["id"])
        ref = app.store.get_account(acc_x["id"])
        ref["quota"] = None
        ref["video_cycle_floor_ts"] = 0
        ref["video_timestamps"] = []
        ref["video_events"] = []
        ref["last_used"] = 10.0
        app.store._index_account(ref)

    # a1: 1 video of 30s (v7d_sec=30, count=1)
    # a2: 3 videos of 5s (v7d_sec=15, count=3) -> MUST beat a1 despite higher count!
    # a3: 2 videos of 20s (v7d_sec=40, count=2)
    # a4: 1 video of 20s from 6.5 days ago (v7d_sec=20, recovering_24h_sec=20)
    app.store.record_video_success(a1["id"], duration_sec=30)
    app.store.record_video_success(a2["id"], duration_sec=5)
    app.store.record_video_success(a2["id"], duration_sec=5)
    app.store.record_video_success(a2["id"], duration_sec=5)
    app.store.record_video_success(a3["id"], duration_sec=20)
    app.store.record_video_success(a3["id"], duration_sec=20)
    now = int(time.time())
    ts_old = now - int(6.5 * 86400)
    a4_ref = app.store.get_account(a4["id"])
    a4_ref["video_timestamps"] = [ts_old]
    a4_ref["video_events"] = [[ts_old, 20]]
    app.store._index_account(a4_ref, now=now)

    p_sec_1 = app.store.pick_account(kind="video", record_use=False)
    assert p_sec_1["id"] == a2["id"], f"expected lowest 7d seconds a2 (15s, 3 vids) ahead of a1 (30s, 1 vid), got {p_sec_1['id']}"
    p_sec_2 = app.store.pick_account(kind="video", exclude_ids={a2["id"]}, record_use=False)
    assert p_sec_2["id"] == a4["id"], f"expected next lowest 7d seconds a4 (20s), got {p_sec_2['id']}"
    p_sec_3 = app.store.pick_account(kind="video", exclude_ids={a2["id"], a4["id"]}, record_use=False)
    assert p_sec_3["id"] == a1["id"], f"expected a1 (30s) ahead of a3 (40s), got {p_sec_3['id']}"

    listed_sec = {x["id"]: x for x in app.store.list_accounts()}
    assert listed_sec[a1["id"]]["video_7d_sec"] == 30 and listed_sec[a1["id"]]["video_7d_count"] == 1
    assert listed_sec[a2["id"]]["video_7d_sec"] == 15 and listed_sec[a2["id"]]["video_7d_count"] == 3
    assert listed_sec[a4["id"]]["video_7d_sec"] == 20 and listed_sec[a4["id"]]["video_recovering_24h_sec"] == 20
    assert "video_events" not in listed_sec[a1["id"]], "internal video_events should stay stripped from public_account"

    # Restart seeding matches updated_at completion time without double-counting, and upgrades legacy durations.
    a3_ref = app.store.get_account(a3["id"])
    t_created = now - 2 * 86400
    t_finished = t_created + 95  # Typical 95s render gap between created_at and record_video_success()
    a3_ref["video_timestamps"] = [t_finished]
    a3_ref.pop("video_events", None)
    app.store.tasks = {
        "vid_20s": {
            "id": "vid_20s",
            "kind": "video",
            "status": "completed",
            "account": a3["id"],
            "created_at": t_created,
            "updated_at": t_finished,
            "duration": 20,
        },
        "vid_15s_prompt": {
            "id": "vid_15s_prompt",
            "kind": "video",
            "status": "completed",
            "account": a3["id"],
            "created_at": now - 86400,
            "updated_at": now - 86400 + 40,
            "prompt": "A cinematic 15 seconds sunrise shot",
        },
    }
    app.store.seed_video_history_from_tasks()
    # Second restart seed must remain strictly idempotent (no duplicate entries).
    app.store.seed_video_history_from_tasks()
    listed_bf = {x["id"]: x for x in app.store.list_accounts()}
    assert listed_bf[a3["id"]]["video_7d_sec"] == 35 and listed_bf[a3["id"]]["video_7d_count"] == 2, listed_bf[a3["id"]]

    # Prompt/duration edge cases: decades ("1980s"), overflow, huge digits, and CJK units without punctuation.
    assert app.store._extract_task_duration_sec({"prompt": "1980s neon Tokyo street"}) == 5
    assert app.store._extract_task_duration_sec({"prompt": f"{'9' * 5000}s of stars"}) == 5
    assert app.store._extract_task_duration_sec({"prompt": "生成视频，时长严格为 20 秒"}) == 20
    assert app.store._extract_task_duration_sec({"prompt": "生成20秒视频"}) == 20
    assert app.store._parse_duration_sec(float("inf")) == 5
    assert app.store._parse_duration_sec(-10) == 5

    # _resolve_video_duration_sec reads MP4 moov/mvhd header via seek without loading full file.
    import struct as _struct
    mvhd_body = bytes([0, 0, 0, 0]) + _struct.pack(">IIII", 0, 0, 1000, 18000) + b"\x00" * 80
    mvhd_box = _struct.pack(">I4s", 8 + len(mvhd_body), b"mvhd") + mvhd_body
    moov_box = _struct.pack(">I4s", 8 + len(mvhd_box), b"moov") + mvhd_box
    ftyp_box = _struct.pack(">I4s4sI", 16, b"ftyp", b"isom", 0)
    mdat_box = _struct.pack(">I4s", 8 + 4096, b"mdat") + b"\x00" * 4096
    synth_mp4 = os.path.join(home, "synth-18s.mp4")
    with open(synth_mp4, "wb") as _mf:
        _mf.write(ftyp_box + mdat_box + moov_box)
    assert app._resolve_video_duration_sec({"path": synth_mp4}, requested=5) == 18
    assert app._resolve_video_duration_sec({}, requested=20) == 20
    assert app._resolve_video_duration_sec({}, requested=None, prompt="1980s retro city") == 5

    # _advance_time expires 7d video seconds in O(1) and re-ranks the newly freed account ahead of busier ones.
    a1_ref = app.store.get_account(a1["id"])
    a2_ref = app.store.get_account(a2["id"])
    ts_exp = now - 7 * 86400 + 2
    a1_ref["video_timestamps"] = [ts_exp]
    a1_ref["video_events"] = [[ts_exp, 30]]
    a2_ref["video_timestamps"] = [now - 600]
    a2_ref["video_events"] = [[now - 600, 15]]
    app.store._index_account(a1_ref, now=now)
    app.store._index_account(a2_ref, now=now)
    app.store._advance_time(now + 5)
    assert app.store._video_7d_sec.get(a1["id"]) == 0, app.store._video_7d_sec.get(a1["id"])
    p_after_exp = app.store.pick_account(kind="video", exclude_ids={a3["id"], a4["id"]}, record_use=False)
    assert p_after_exp["id"] == a1["id"], f"expired 30s a1 (now 0s) should beat a2 (15s), got {p_after_exp['id']}"

    # 7d cooldown trusts rolling 7d unlock when >=90s tracked even with only 5 videos (5 x 20s = 100s).
    oldest_16h_left = now - (7 * 86400 - 16 * 3600)
    a3_ref = app.store.get_account(a3["id"])
    a3_ref["video_timestamps"] = [oldest_16h_left + i * 120 for i in range(5)]
    a3_ref["video_events"] = [[oldest_16h_left + i * 120, 20] for i in range(5)]
    app.store.clear_video_cooldown(a3["id"])
    u_sec_tracked = app.store.mark_video_cooldown(a3["id"], "7-day video limit reached", mode="quota")
    assert abs((u_sec_tracked - now) - (16 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_sec_tracked - now)
    print("PASS: second-based video tracking, scheduling, 24h recovery, backfill, and 90s rolling unlock")

    # 16. Independent 7-day video cycle (first-video anchored), offline rollover, token-rollover isolation,
    # mid-cycle early server-reset detection, and exact video-cycle cooldowns.
    now = int(time.time())
    for acc_x in (a1, a2, a3, a4):
        app.store.update_account(acc_x["id"], video_enabled=True, ok=True)
        app.store.clear_video_cooldown(acc_x["id"])
        ref = app.store.get_account(acc_x["id"])
        ref["quota"] = None
        ref["video_cycle_start"] = 0
        ref["video_cycle_anchored"] = False
        ref["video_cycle_floor_ts"] = 0
        ref["video_timestamps"] = []
        ref["video_events"] = []
        ref["last_used"] = 10.0
        app.store._index_account(ref, now=now)

    # 16A: Account with video_cycle_start = now - 2d (reset = now + 5d) ignores 55s from 4d ago (prior cycle)
    # and only counts 20s generated inside the current video cycle, regardless of token weekly_reset_at.
    a1_ref = app.store.get_account(a1["id"])
    a2_ref = app.store.get_account(a2["id"])
    a1_ref["video_cycle_start"] = now - 2 * 86400
    a1_ref["video_cycle_anchored"] = True
    a1_ref["video_timestamps"] = [now - 4 * 86400, now - 4 * 86400 + 60, now - 3600]
    a1_ref["video_events"] = [[now - 4 * 86400, 30], [now - 4 * 86400 + 60, 25], [now - 3600, 20]]
    app.store.update_quota(a1["id"], {"found": True, "weekly_used_pct": 12, "weekly_reset_at": now + 1 * 86400, "checked_at": now})
    a2_ref["video_cycle_start"] = now - (7 * 86400 - 12 * 3600)
    a2_ref["video_cycle_anchored"] = True
    a2_ref["video_timestamps"] = [now - (7 * 86400 - 12 * 3600), now - 3600]
    a2_ref["video_events"] = [[now - (7 * 86400 - 12 * 3600), 15], [now - 3600, 20]]
    app.store.update_quota(a2["id"], {"found": True, "weekly_used_pct": 20, "weekly_reset_at": now + 6 * 86400, "checked_at": now})
    listed_cyc = {x["id"]: x for x in app.store.list_accounts()}
    assert listed_cyc[a1["id"]]["video_7d_sec"] == 20 and listed_cyc[a1["id"]]["video_7d_count"] == 1, listed_cyc[a1["id"]]
    assert listed_cyc[a1["id"]]["video_recovering_24h_sec"] == 0, "video cycle resets in 5d so 0s recovering in 24h"
    assert listed_cyc[a1["id"]]["video_cycle_reset_at"] == now + 5 * 86400
    assert listed_cyc[a2["id"]]["video_7d_sec"] == 35 and listed_cyc[a2["id"]]["video_recovering_24h_sec"] == 35, (
        "video cycle resets in 12h so full 35s recovers within 24h"
    )
    assert "video_cycle_start" not in listed_cyc[a1["id"]] and "video_cycle_anchored" not in listed_cyc[a1["id"]]
    assert "video_cycle_floor_ts" not in listed_cyc[a1["id"]] and "video_quota_hit_at" not in listed_cyc[a1["id"]]
    p_cyc = app.store.pick_account(kind="video", exclude_ids={a3["id"], a4["id"]}, record_use=False)
    assert p_cyc["id"] == a1["id"], f"a1 (20s in current video cycle) must beat a2 (35s), got {p_cyc['id']}"

    # 16B: Offline rollover when video_cycle_start + 7d is already in the past:
    # wipes all prior-cycle clips (even clips from 3d ago), reports 0s fresh, and clears old-cycle streak.
    a3_ref = app.store.get_account(a3["id"])
    a3_ref["video_cycle_start"] = now - 9 * 86400
    a3_ref["video_cycle_anchored"] = True
    a3_ref["quota"] = {"found": True, "weekly_used_pct": 65, "weekly_reset_at": now + 3 * 86400, "checked_at": now - 3 * 86400}
    a3_ref["video_timestamps"] = [now - 3 * 86400]
    a3_ref["video_events"] = [[now - 3 * 86400, 120]]
    a3_ref["video_quota_streak"] = 4
    a3_ref["video_quota_hit_at"] = now - 3 * 86400
    a3_ref["video_cooldown_until"] = now - 2 * 86400
    app.store._index_account(a3_ref, now=now)
    listed_off = {x["id"]: x for x in app.store.list_accounts()}
    assert listed_off[a3["id"]]["video_7d_sec"] == 0 and listed_off[a3["id"]]["video_cycle_reset_at"] is None
    assert app.store._effective_video_quota_streak(a3_ref, now) == 0
    p_off = app.store.pick_account(kind="video", exclude_ids={a4["id"]}, record_use=False)
    assert p_off["id"] == a3["id"], f"offline-rolled fresh a3 (0s, streak 0) must beat a1 (20s), got {p_off['id']}"

    # 16C: Unannounced mid-cycle server reset (weekly_used_pct drops 63% -> 0% while token week is still active):
    # zeroes cycle usage, clears 7d cooldown and streak, while keeping region cooldown intact.
    a4_ref = app.store.get_account(a4["id"])
    a4_ref["video_cycle_start"] = now - 3 * 86400
    a4_ref["video_cycle_anchored"] = True
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 63, "weekly_reset_at": now + 4 * 86400, "checked_at": now - 1800}
    a4_ref["video_timestamps"] = [now - 3600, now - 2400]
    a4_ref["video_events"] = [[now - 3600, 60], [now - 2400, 60]]
    app.store._index_account(a4_ref, now=now)
    u_wk = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    assert abs((u_wk - now) - (4 * 86400 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_wk - now)
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 4 * 86400, "checked_at": now})
    assert not app.store.is_video_cooling(a4_ref), "early mid-cycle server reset must wake account from 7d cooldown"
    assert int(a4_ref.get("video_quota_streak") or 0) == 0
    listed_early = {x["id"]: x for x in app.store.list_accounts()}
    assert listed_early[a4["id"]]["video_7d_sec"] == 0, listed_early[a4["id"]]

    # Region cooldown must NOT be cleared by an early quota reset.
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 50, "weekly_reset_at": now + 4 * 86400, "checked_at": now - 600}
    app.store.mark_video_cooldown(a4["id"], "Region or IP not supported by Muse", mode="region")
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 4 * 86400, "checked_at": now})
    assert app.store.is_video_cooling(a4_ref), "region cooldown must survive quota reset"
    app.store.clear_video_cooldown(a4["id"])

    # 16D: Post-reset brand-new clip preservation when mid-cycle pct drops (63% at t-300 -> 5% at t after a new 10s clip at t-5).
    a4_ref["video_cycle_start"] = 0
    a4_ref["video_cycle_anchored"] = False
    a4_ref["video_cycle_floor_ts"] = 0
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 63, "weekly_reset_at": now + 4 * 86400, "checked_at": now - 300}
    a4_ref["video_timestamps"] = [now - 1000, now - 5]
    a4_ref["video_events"] = [[now - 1000, 100], [now - 5, 10]]
    app.store._index_account(a4_ref, now=now)
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 5, "weekly_reset_at": now + 4 * 86400, "checked_at": now})
    listed_keep = {x["id"]: x for x in app.store.list_accounts()}
    assert listed_keep[a4["id"]]["video_7d_sec"] == 10 and listed_keep[a4["id"]]["video_7d_count"] == 1, listed_keep[a4["id"]]

    # 16E: _advance_time automatically resets video-cycle seconds to 0 when video_cycle_end passes
    # (even when clips from mid-cycle are still <7d old) and re-ranks the account ahead of busier ones.
    a2_ref = app.store.get_account(a2["id"])
    a2_ref["video_cycle_start"] = now - 7 * 86400 + 3
    a2_ref["video_cycle_anchored"] = True
    a2_ref["video_timestamps"] = [now - 7 * 86400 + 3, now - 3600]
    a2_ref["video_events"] = [[now - 7 * 86400 + 3, 20], [now - 3600, 100]]
    app.store.update_quota(a2["id"], {"found": True, "weekly_used_pct": 60, "weekly_reset_at": now + 5 * 86400, "checked_at": now})
    assert app.store._video_7d_sec.get(a2["id"]) == 120
    with patch("muse2api.store.time.time", return_value=float(now + 5)):
        p_adv = app.store.pick_account(kind="video", exclude_ids={a3["id"], a4["id"]}, record_use=False)
        assert app.store._video_7d_sec.get(a2["id"]) == 0, app.store._video_7d_sec.get(a2["id"])
        assert p_adv["id"] == a2["id"], f"cycle-reset a2 (now 0s) must beat a1 (20s), got {p_adv['id']}"

    # 16F: Regression tests (zero_pct_stale safety, video-cycle clock skew, token rollover isolation,
    # timeout/24h cooldown preservation, restart after early reset, legacy streak fallback, 15s backfill, bulk_update).
    # (i) Repeated 0% readings or 0% right after a live quota hit must NOT wipe usage or cancel cooldown.
    a4_ref = app.store.get_account(a4["id"])
    app.store.clear_video_cooldown(a4["id"])
    a4_ref["video_cycle_start"] = 0
    a4_ref["video_cycle_anchored"] = False
    a4_ref["video_cycle_floor_ts"] = 0
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 4 * 86400, "checked_at": now - 1200}
    a4_ref["video_timestamps"] = [now - 1800]
    a4_ref["video_events"] = [[now - 1800, 40]]
    app.store._index_account(a4_ref, now=now)
    app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 4 * 86400, "checked_at": now})
    assert app.store.is_video_cooling(a4_ref), "0% refresh right after quota hit must not cancel cooldown"
    assert {x["id"]: x for x in app.store.list_accounts()}[a4["id"]]["video_7d_sec"] == 40
    # Even without a recent quota hit, repeating 0% when old_pct was already 0% after the clips must not wipe usage.
    app.store.clear_video_cooldown(a4["id"])
    a4_ref["video_quota_hit_at"] = 0
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 4 * 86400, "checked_at": now})
    assert {x["id"]: x for x in app.store.list_accounts()}[a4["id"]]["video_7d_sec"] == 40

    # (ii) Normal token rollover (reset_rolled) BEFORE video_cycle_end must NOT wipe video seconds,
    # must NOT clear 7d video cooldown, and must NOT re-lock cooldown for +7d on the new token reset.
    app.store.clear_video_cooldown(a4["id"])
    v_start = now - (7 * 86400 - 3 * 3600)  # Video cycle still has 3h left
    a4_ref["video_cycle_start"] = v_start
    a4_ref["video_cycle_anchored"] = True
    a4_ref["video_cycle_floor_ts"] = 0
    a4_ref["video_timestamps"] = [v_start, v_start + 3600]
    a4_ref["video_events"] = [[v_start, 60], [v_start + 3600, 60]]
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 90, "weekly_reset_at": now - 60, "checked_at": now - 3600}
    app.store._index_account(a4_ref, now=now)
    u_vid_3h = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    assert abs((u_vid_3h - now) - (3 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5, (u_vid_3h - now)
    # Token quota rolls over to +7d and drops to 2% while video cycle still has 3h left:
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 2, "weekly_reset_at": now + 7 * 86400, "checked_at": now})
    assert app.store.is_video_cooling(a4_ref), "token rollover must NOT prematurely clear 7d video cooldown"
    assert abs((a4_ref["video_cooldown_until"] - now) - (3 * 3600 + app.store.VIDEO_QUOTA_BUFFER_SEC)) <= 5
    listed_tok_roll = {x["id"]: x for x in app.store.list_accounts()}[a4["id"]]
    assert listed_tok_roll["video_7d_sec"] == 120, "token rollover must NOT hide active 7d video usage"
    assert listed_tok_roll["video_cycle_reset_at"] == v_start + 7 * 86400
    # Self-calibration: once a probe succeeds after 7d limit, video_cycle_start re-anchors to now and drops prior cycle.
    app.store.record_video_success(a4["id"], duration_sec=15)
    listed_recal = {x["id"]: x for x in app.store.list_accounts()}[a4["id"]]
    assert listed_recal["video_7d_sec"] == 15 and listed_recal["video_7d_count"] == 1, listed_recal
    assert abs(listed_recal["video_cycle_reset_at"] - (now + 7 * 86400)) <= 5
    # Clock-skew guard: hitting 7d limit 10s after video_cycle_end cools 30m instead of 6h.
    a4_ref["video_cycle_start"] = now - 7 * 86400 - 10
    a4_ref["video_cycle_anchored"] = True
    a4_ref["video_timestamps"] = []
    a4_ref["video_events"] = []
    u_skew_vid = app.store.mark_video_cooldown(a4["id"], "7-day video limit reached", mode="quota")
    assert 1700 <= (u_skew_vid - now) <= 1900, f"expected 30m clock-skew cooldown, got {u_skew_vid - now}s"
    app.store.clear_video_cooldown(a4["id"])

    # (iii) Timeout and 24h cooldowns survive mid-cycle quota reset untouched; only weekly/generic quota cooldown clears.
    app.store.mark_video_cooldown(a4["id"], "等待生成超时，未出现新的生成结果", mode="timeout")
    timeout_note = a4_ref["note"]
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 50, "weekly_reset_at": now + 3 * 86400, "checked_at": now - 600}
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 3 * 86400, "checked_at": now})
    assert app.store.is_video_cooling(a4_ref) and a4_ref["note"] == timeout_note, "timeout cooldown must survive quota reset"
    app.store.clear_video_cooldown(a4["id"])
    app.store.mark_video_cooldown(a4["id"], "滚动 24 小时视频额度已耗尽", mode="quota")
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 50, "weekly_reset_at": now + 3 * 86400, "checked_at": now - 600}
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 3 * 86400, "checked_at": now})
    assert app.store.is_video_cooling(a4_ref), "rolling 24h cooldown must survive weekly quota reset"
    app.store.clear_video_cooldown(a4["id"])

    # (iv) Early reset sets video_cooldown_cleared_at so restart seeding does not resurrect cooldown,
    # and two backfilled tasks completed within 15s of each other are both preserved.
    a4_ref["video_cycle_start"] = 0
    a4_ref["video_cycle_anchored"] = False
    a4_ref["video_timestamps"] = []
    a4_ref["video_events"] = []
    a4_ref["video_cycle_floor_ts"] = 0
    a4_ref["video_cooldown_cleared_at"] = 0
    a4_ref["quota"] = {"found": True, "weekly_used_pct": 60, "weekly_reset_at": 0, "checked_at": now - 600}
    app.store.mark_video_cooldown(a4["id"], "Video quota reached", mode="quota")
    app.store.update_quota(a4["id"], {"found": True, "weekly_used_pct": 0, "weekly_reset_at": 0, "checked_at": now + 60})
    assert not app.store.is_video_cooling(a4_ref)
    assert int(a4_ref.get("video_cycle_floor_ts") or 0) <= int(time.time()), "future checked_at must be clamped to now"
    # Browser-quota (no weekly_reset_at) clip finished at the exact same second as floor_ts must be kept (inclusive).
    app.store.record_video_success(a4["id"], duration_sec=10)
    assert {x["id"]: x for x in app.store.list_accounts()}[a4["id"]]["video_7d_sec"] == 10
    app.store.tasks = {
        "t_fail_old": {
            "id": "t_fail_old",
            "kind": "video",
            "status": "failed",
            "account": a4["id"],
            "created_at": now - 600,
            "updated_at": now - 500,
            "error": "Video quota reached",
        },
        "t_close_1": {
            "id": "t_close_1",
            "kind": "video",
            "status": "completed",
            "account": a1["id"],
            "created_at": now - 200,
            "updated_at": now - 100,
            "duration": 10,
        },
        "t_close_2": {
            "id": "t_close_2",
            "kind": "video",
            "status": "completed",
            "account": a1["id"],
            "created_at": now - 190,
            "updated_at": now - 95,
            "duration": 15,
        },
    }
    a1_ref = app.store.get_account(a1["id"])
    a1_ref["video_timestamps"] = []
    a1_ref["video_events"] = []
    app.store.seed_video_history_from_tasks()
    assert not app.store.is_video_cooling(a4_ref), "restart seed must not resurrect cooldown cleared by server reset"
    assert {x["id"]: x for x in app.store.list_accounts()}[a1["id"]]["video_7d_sec"] == 25, "both close backfilled clips must be kept"

    # (v) Legacy account lacking video_quota_hit_at whose cooldown_until = cycle_start + 300 resets streak to 0.
    a3_ref = app.store.get_account(a3["id"])
    a3_ref["video_cycle_start"] = now - 86400
    a3_ref["video_cycle_anchored"] = True
    a3_ref["video_timestamps"] = [now - 86400]
    a3_ref["video_events"] = [[now - 86400, 10]]
    a3_ref["video_quota_streak"] = 3
    a3_ref.pop("video_quota_hit_at", None)
    a3_ref["video_cooldown_until"] = (now - 86400) + app.store.VIDEO_QUOTA_BUFFER_SEC
    assert app.store._effective_video_quota_streak(a3_ref, now) == 0

    # (v2) Startup seeding deduplicates legacy created_at+updated_at pairs for the same task,
    # normalizes Chinese cooldown reasons, and tightens stale token-aligned 7d locks to video cycle end.
    a1_ref = app.store.get_account(a1["id"])
    a1_ref["video_cycle_start"] = now - 3 * 86400
    a1_ref["video_cycle_anchored"] = True
    a1_ref["video_timestamps"] = [now - 3 * 86400, now - 3 * 86400 + 90, now - 2 * 86400]
    a1_ref["video_events"] = [[now - 3 * 86400, 5], [now - 3 * 86400 + 90, 5], [now - 2 * 86400, 100]]
    a1_ref["video_cooldown_until"] = now + 6 * 86400  # Over-locked to a later token reset
    a1_ref["video_cooldown_reason"] = "近7天视频额度已达上限"
    app.store.tasks = {
        "t_dup_pair": {
            "id": "t_dup_pair",
            "kind": "video",
            "status": "completed",
            "account": a1["id"],
            "created_at": now - 3 * 86400,
            "updated_at": now - 3 * 86400 + 90,
            "duration": 5,
        }
    }
    app.store.seed_video_history_from_tasks()
    assert len(a1_ref["video_events"]) == 2 and sum(d for _, d in a1_ref["video_events"]) == 105, a1_ref["video_events"]
    assert a1_ref["video_cooldown_reason"] == "7-day video limit reached", a1_ref["video_cooldown_reason"]
    assert a1_ref["video_cooldown_until"] == (now - 3 * 86400) + 7 * 86400 + app.store.VIDEO_QUOTA_BUFFER_SEC, a1_ref["video_cooldown_until"]

    # (vi) bulk_update_accounts with quota triggers reset signals too.
    a3_ref["quota"] = {"found": True, "weekly_used_pct": 65, "weekly_reset_at": now + 4 * 86400, "checked_at": now - 600}
    app.store.mark_video_cooldown(a3["id"], "7-day video limit reached", mode="quota")
    app.store.bulk_update_accounts([
        (a3["id"], {"quota": {"found": True, "weekly_used_pct": 0, "weekly_reset_at": now + 4 * 86400, "checked_at": now}})
    ])
    assert not app.store.is_video_cooling(a3_ref), "bulk_update_accounts must run quota reset detection"

    # (vii) Keep-alive skip branch schedules hourly lightweight HTTP quota probe ONLY for weekly-cooling accounts,
    # and ignores non-cooling, region-cooling, timeout-cooling, and 24h-cooling accounts.
    import asyncio as _asyncio
    import threading as _threading
    now = int(time.time())
    a5 = app.store.add_account({"hatch_sess": "five", "hatch_vml": "five",
                                "hatch_native_auth_device": "five"}, "five")
    for acc_x in (a1, a2, a3, a4, a5):
        app.store.clear_video_cooldown(acc_x["id"])
        ref = app.store.get_account(acc_x["id"])
        ref["enabled"] = True
        ref["ok"] = True
        ref["last_keepalive"] = now - 300
        ref["expires_at"] = now + 48 * 3600
        ref["cookies_exp"] = {"hatch_vml": now + 48 * 3600}
        ref["quota"] = {"found": True, "weekly_used_pct": 63, "weekly_reset_at": now + 4 * 86400, "checked_at": now - 7200}
    app.store.mark_video_cooldown(a1["id"], "7-day video limit reached", mode="quota")
    app.store.mark_video_cooldown(a2["id"], "Region or IP not supported by Muse", mode="region")
    app.store.mark_video_cooldown(a3["id"], "Generation timed out", mode="timeout")
    app.store.mark_video_cooldown(a5["id"], "24h video limit reached", mode="quota")
    # a4 remains healthy and non-cooling.
    scheduled_q: list[tuple[str, float]] = []
    with patch.object(app, "_schedule_quota_refresh", side_effect=lambda aid, min_interval=60.0: scheduled_q.append((aid, min_interval))):
        _asyncio.run(app.run_keepalive_all(force=False))
    assert scheduled_q == [(a1["id"], 3600.0)], f"expected hourly quota probe only for weekly-cooling a1, got {scheduled_q}"

    # (viii) Real _schedule_quota_refresh fairness and failure backoff with >8 weekly-cooling accounts:
    # 8 failing probes back off via _QUOTA_REFRESH_LAST_TRY so accounts #9 and #10 get probed on the next tick
    # and wake up automatically when an early server-side reset (weekly_used_pct=0) arrives.
    for acc_x in (a1, a2, a3, a4, a5):
        app.store.clear_video_cooldown(acc_x["id"])
    with app._QUOTA_REFRESH_LOCK:
        app._QUOTA_REFRESH_LAST_TRY.clear()
    pool10 = []
    for i in range(10):
        c = app.store.add_account({"hatch_sess": f"cool_{i}", "hatch_vml": f"cool_{i}",
                                   "hatch_native_auth_device": f"cool_{i}"}, f"cool_{i}")
        ref = app.store.get_account(c["id"])
        ref["enabled"] = True
        ref["ok"] = True
        ref["last_keepalive"] = now - 300
        ref["expires_at"] = now + 48 * 3600
        ref["cookies_exp"] = {"hatch_vml": now + 48 * 3600}
        # First 8 have older checked_at so they fill the 8-slot semaphore on Tick 1.
        ref["quota"] = {
            "found": True,
            "weekly_used_pct": 80,
            "weekly_reset_at": now + 4 * 86400,
            "checked_at": (now - 7200) if i < 8 else (now - 7100),
        }
        app.store.mark_video_cooldown(c["id"], "7-day video limit reached", mode="quota")
        pool10.append(c)

    probe_counts: dict[str, int] = {}
    probe_gate = _threading.Event()
    probe_lock = _threading.Lock()

    def _fake_pool_fetch(cookies_snap, exp_snap, proxy=None, timeout=8.0):
        sess = cookies_snap.get("hatch_sess", "")
        with probe_lock:
            probe_counts[sess] = probe_counts.get(sess, 0) + 1
        idx = int(sess.split("_")[1])
        if idx < 8:
            # Hold all 8 slots briefly during Tick 1 so #8 and #9 hit the busy semaphore.
            probe_gate.wait(timeout=2.0)
            if idx < 4:
                raise RuntimeError("simulated proxy timeout")
            return {"quota": {"found": False}, "rotated": False}
        return {
            "quota": {
                "found": True,
                "weekly_used_pct": 0,
                "weekly_reset_at": now + 7 * 86400,
                "checked_at": now,
            },
            "rotated": False,
        }

    threads.clear()
    with (
        patch.object(app, "_QUOTA_REFRESH_SEM", _threading.Semaphore(8)),
        patch.object(app.threading, "Thread", side_effect=_cap_thread),
        patch.object(app.engine, "fetch_quota_http", side_effect=_fake_pool_fetch),
    ):
        # Tick 1: first 8 grab all 8 slots and fail; #8 and #9 wait for next tick without burning last_try.
        _asyncio.run(app.run_keepalive_all(force=False))
        assert len(threads) == 8, f"expected 8 concurrent probes on Tick 1, got {len(threads)}"
        probe_gate.set()
        for t in threads:
            t.join(timeout=5)
        assert set(probe_counts.keys()) == {f"cool_{i}" for i in range(8)}, probe_counts
        assert app.store.is_video_cooling(app.store.get_account(pool10[8]["id"]))
        assert app.store.is_video_cooling(app.store.get_account(pool10[9]["id"]))
        with app._QUOTA_REFRESH_LOCK:
            assert pool10[8]["id"] not in app._QUOTA_REFRESH_LAST_TRY
            assert pool10[9]["id"] not in app._QUOTA_REFRESH_LAST_TRY

        # Tick 2: failing 0..7 back off for 1h so #8 and #9 run immediately and recover from early reset.
        threads.clear()
        _asyncio.run(app.run_keepalive_all(force=False))
        for t in threads:
            t.join(timeout=5)
        assert len(threads) == 2, f"expected only #8 and #9 to run on Tick 2, got {len(threads)}"

    assert all(probe_counts.get(f"cool_{i}") == 1 for i in range(10)), f"each account must be probed once: {probe_counts}"
    assert not app.store.is_video_cooling(app.store.get_account(pool10[8]["id"])), "cool_8 must wake on early reset"
    assert not app.store.is_video_cooling(app.store.get_account(pool10[9]["id"])), "cool_9 must wake on early reset"
    print("PASS: weekly-cycle tracking, offline rollover, early server-reset detection, fair hourly probes, and exact reset cooldowns")

    # 17. Broken 0-second account demotion: non-cooldown video failures push the failing account
    # behind healthy accounts (even those with >0s usage), stay usable as fallback (no 503 lockout),
    # reset immediately on success, and auto-decay after VIDEO_FAIL_DECAY_SEC.
    for acc_x in list(app.store.accounts):
        if acc_x["id"] not in (a1["id"], a2["id"]):
            app.store.delete_account(acc_x["id"])
    for acc_x in (a1, a2):
        app.store.clear_video_cooldown(acc_x["id"])
        ref = app.store.get_account(acc_x["id"])
        ref["enabled"] = True
        ref["ok"] = True
        ref["video_timestamps"] = []
        ref["video_events"] = []
        ref["video_cycle_start"] = 0
        ref["video_cycle_anchored"] = False
        ref["video_cycle_floor_ts"] = 0
        ref["video_quota_streak"] = 0
        ref["video_fail_streak"] = 0
        ref["video_fail_at"] = 0
        ref["last_used"] = 0.0
    now = int(time.time())
    a1_ref = app.store.get_account(a1["id"])
    a2_ref = app.store.get_account(a2["id"])
    # a1 has 0s completed, a2 already completed 60s -> a1 is picked first initially.
    a2_ref["video_timestamps"] = [now - 600]
    a2_ref["video_events"] = [[now - 600, 60]]
    app.store._index_account(a1_ref, now=now)
    app.store._index_account(a2_ref, now=now)
    assert app.store.pick_account(kind="video", record_use=False)["id"] == a1["id"]
    # a1 fails with a non-policy text-only error -> demoted behind healthy a2 despite a1 having 0s.
    app._record_generation_failure(a1_ref, app.MuseModelRefusalError("Muse returned text only: sorry"), kind="video")
    assert app.store.pick_account(kind="video", record_use=False)["id"] == a2["id"], "failing 0s account must yield to healthy account"
    # Policy refusal on a2 must NOT penalize a2.
    app._record_generation_failure(a2_ref, app.MuseModelRefusalError("Prompt rejected by Muse content policy"), kind="video")
    assert int(a2_ref.get("video_fail_streak") or 0) == 0
    assert app.store.pick_account(kind="video", record_use=False)["id"] == a2["id"]
    # a1 is still selectable when a2 is busy (no lockout / 503).
    assert app.store.pick_account(kind="video", exclude_ids={a2["id"]}, record_use=False)["id"] == a1["id"]
    # After VIDEO_FAIL_DECAY_SEC elapses, _advance_time restores a1 to the healthy tier automatically.
    with patch("muse2api.store.time.time", return_value=float(now + app.store.VIDEO_FAIL_DECAY_SEC + 5)):
        assert app.store.pick_account(kind="video", record_use=False)["id"] == a1["id"]
    # Immediate recovery on video success also clears fail_streak.
    app.store.record_video_failure(a1["id"])
    assert app.store.pick_account(kind="video", record_use=False)["id"] == a2["id"]
    app.store.record_video_success(a1["id"], duration_sec=10)
    assert int(a1_ref.get("video_fail_streak") or 0) == 0
    assert app.store.pick_account(kind="video", record_use=False)["id"] == a1["id"]
    print("PASS: broken 0-second account demotion, policy exemption, decay, and recovery")

    # 18. Underscore budget_exhausted codes, formatting-load display error, and proxy-change region unlock.
    assert app.MuseEngine._media_quota_exhausted("video_daily_budget_exhausted")
    assert app.MuseEngine._summarize_model_error("video_daily_budget_exhausted", kind="quota") == "24h video limit reached"
    assert app.MuseEngine._summarize_model_error("video_daily_budget_exhausted (past 7 days)", kind="quota") == "7-day video limit reached"
    assert app.MuseEngine._media_quota_exhausted("video_weekly_budget_exhausted")
    assert app.MuseEngine._summarize_model_error("video_weekly_budget_exhausted", kind="quota") == "7-day video limit reached"
    assert not app.MuseEngine._media_status_pending("Generating video... Message formatting couldn't load")
    assert app.MuseEngine._DISPLAY_ERROR_RE.search("Message formatting couldn't load")

    # Changing proxy clears region cooldown via both update_account and bulk_update_accounts,
    # while leaving 24h/7d quota cooldowns untouched and ignoring no-op identical proxy updates.
    app.store.update_account(a1["id"], proxy={"server": "http://bad-region:8080"})
    app.store.mark_video_cooldown(a1["id"], "Region or IP not supported by Muse", mode="region")
    assert app.store.is_video_cooling(app.store.get_account(a1["id"]))
    # Same proxy must NOT clear region cooldown.
    app.store.update_account(a1["id"], proxy={"server": "http://bad-region:8080"})
    assert app.store.is_video_cooling(app.store.get_account(a1["id"]))
    # Different proxy immediately clears region cooldown and restores video readiness.
    app.store.update_account(a1["id"], proxy={"server": "http://us-clean:8080"})
    assert not app.store.is_video_cooling(app.store.get_account(a1["id"]))
    assert a1["id"] in app.store._video_ready_ids
    # bulk_update_accounts also clears region cooldown on proxy change.
    app.store.mark_video_cooldown(a1["id"], "Region or IP not supported by Muse", mode="region")
    assert app.store.is_video_cooling(app.store.get_account(a1["id"]))
    app.store.bulk_update_accounts([(a1["id"], {"proxy": {"server": "http://jp-clean:8080"}})])
    assert not app.store.is_video_cooling(app.store.get_account(a1["id"]))
    # Quota cooldown MUST survive proxy change.
    app.store.mark_video_cooldown(a1["id"], "7-day video limit reached", mode="quota")
    app.store.update_account(a1["id"], proxy={"server": "http://uk-clean:8080"})
    assert app.store.is_video_cooling(app.store.get_account(a1["id"])), "proxy change must not clear quota cooldown"
    app.store.clear_video_cooldown(a1["id"])
    print("PASS: budget_exhausted detection, formatting-load guard, and auto region unlock on proxy change")

print("ALL VIDEO ROLLING COOLDOWN TESTS PASSED!")

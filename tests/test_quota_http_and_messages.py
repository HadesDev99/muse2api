"""Offline regression tests for HTTP quota resetsAt fetcher and clean account notes."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

FLIGHT_OK = (
    '0:{"a":"$@1","q":"","i":false}\n'
    '1:{"success":true,"subscription":{"subscriptionType":"FREE",'
    '"tier":{"tierId":"hatch_free","name":"Muse Free","isPaid":false},'
    '"usage":{"state":"METERED","percentUsed":0,"resetsAt":1798566242,"quotaStatus":"SUFFICIENT"},'
    '"statusSubtitle":"Weekly limit resets on Dec 29",'
    '"usageRowLabel":"Free plan","usageRowValueLabel":"0% used",'
    '"topupBalance":27416446,"topupTotal":40000000,'
    '"topupRowLabel":"Additional tokens","topupRowValueLabel":"31% used (685M tokens left)"}}\n'
)

with tempfile.TemporaryDirectory() as home:
    os.environ.update(MUSE2API_HOME=home, MUSE2API_PROFILE_ROOT=home, MUSE2API_KEY="test-only")
    spec = importlib.util.spec_from_file_location("quota_http_candidate", ROOT / "src" / "muse2api" / "app.py")
    app = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = app
    spec.loader.exec_module(app)

    # 1. Flight response parsing (including 0% used integer preservation and exact resetsAt)
    parsed = app.MuseEngine._parse_subscription_quota(FLIGHT_OK)
    assert parsed and parsed["found"] is True, parsed
    assert parsed["plan"] == "Free plan"
    assert parsed["weekly_used_pct"] == 0 and type(parsed["weekly_used_pct"]) is int
    assert parsed["weekly_reset"] == "Dec 29"
    assert parsed["weekly_reset_at"] == 1798566242
    assert parsed["quota_status"] == "SUFFICIENT"
    assert parsed["extra_used_pct"] == 31
    assert parsed["extra_left"] == "685M tokens left"
    assert parsed["extra_expires"] == "never"
    assert parsed["source"] == "http"
    print("PASS: _parse_subscription_quota parses exact resetsAt and 0% used")

    # 2. HTTP quota fetch + automatic action ID rediscovery on stale hash
    calls = []
    def fake_http(method, url, headers=None, **kw):
        calls.append((method, url, (headers or {}).get("Next-Action")))
        if method == "POST":
            if (headers or {}).get("Next-Action") == "deadbeef":
                return SimpleNamespace(status_code=404, text="not found", cookies={}, raw=None)
            return SimpleNamespace(status_code=200, text=FLIGHT_OK, cookies={}, raw=None)
        if url == "https://muse.ai/":
            return SimpleNamespace(status_code=200, text='<script src="/_next/static/immutable/chunks/sub.js"></script>')
        return SimpleNamespace(
            status_code=200,
            text='(0,t.createServerReference)("11223344556677889900aabbccddeeff00112233",t.callServer,void 0,t.findSourceMapURL,"fetchSubscriptionAction")',
        )

    app.MuseEngine._SUBSCRIPTION_ACTION_ID = "deadbeef"
    app.MuseEngine._SUBSCRIPTION_ACTION_DISCOVERED_AT = None
    with patch.object(app.engine_mod if hasattr(app, "engine_mod") else sys.modules["muse2api.engine"],
                      "_muse_http_request", side_effect=fake_http):
        res = app.MuseEngine.fetch_quota_http({"hatch_sess": "fixture"})
    assert res["ok"] is True and res["quota"]["weekly_reset_at"] == 1798566242
    assert app.MuseEngine._SUBSCRIPTION_ACTION_ID == "11223344556677889900aabbccddeeff00112233"
    print("PASS: fetch_quota_http auto-discovers rotated Next-Action ID and succeeds")

    # 3. Clean English keepalive notes (no raw VM: UNKNOWN, no middot, no CJK)
    n_run = app._format_keepalive_note("RUNNING", one_tap_renewed=False, auto=True)
    n_unk = app._format_keepalive_note("UNKNOWN", one_tap_renewed=False, auto=True)
    n_ot = app._format_keepalive_note("UNKNOWN", one_tap_renewed=True, auto=True)
    assert "UNKNOWN" not in n_unk and "\u00b7" not in n_unk and "VM standby" in n_unk, n_unk
    assert "VM" not in n_run and "\u00b7" not in n_run, n_run
    assert "One-Tap 30d renewed" in n_ot and "VM standby" in n_ot and "\u00b7" not in n_ot, n_ot
    print("PASS: keepalive notes hide noisy VM: UNKNOWN and middots")

    # 4. Cooldown reason summarization & widget tag stripping (clean English, zero CJK)
    acc = app.store.add_account({"hatch_sess": "s1"}, "acc-1")
    noisy = (
        "账号视频/媒体额度已耗尽: 这次生成失败，没有产出视频文件：近 7 天的视频生成额度已达上限。"
        "我没有改动规格或绕过限制重试 [[hatch_widget:foo_bar]]"
    )
    app.store.mark_video_cooldown(acc["id"], noisy, mode="quota")
    saved = app.store.get_account(acc["id"])
    assert saved["video_cooldown_reason"] == "7-day video limit reached", saved["video_cooldown_reason"]
    assert "hatch_widget" not in saved["note"] and len(saved["note"]) < 80, saved["note"]
    assert app.store.clear_video_cooldown(acc["id"]) is True
    assert app.store.get_account(acc["id"])["note"] == "Video cooldown cleared"

    cleaned = app.MuseEngine._clean_model_text("abc [[hatch_widget:123]] def [[hatch_widge")
    assert cleaned == "abc def", cleaned
    print("PASS: cooldown notes and model text strip verbose prose and widget tags")

print("ALL HTTP QUOTA AND MESSAGE TESTS PASSED!")

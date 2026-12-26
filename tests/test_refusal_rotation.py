"""A model refusal is terminal and must not consume a second account."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory() as home:
    os.environ.update(MUSE2API_HOME=home, MUSE2API_PROFILE_ROOT=home,
                      MUSE2API_KEY="test-only")
    spec = importlib.util.spec_from_file_location("refusal_rotation_candidate", ROOT / "src" / "muse2api" / "app.py")
    app = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = app
    spec.loader.exec_module(app)
    first = app.store.add_account({"hatch_sess": "one", "hatch_vml": "one",
                                   "hatch_native_auth_device": "one"}, "one")
    app.store.add_account({"hatch_sess": "two", "hatch_vml": "two",
                           "hatch_native_auth_device": "two"}, "two")
    calls = []
    def refuse(cookies, prompt, **kwargs):
        calls.append(cookies["hatch_sess"])
        raise app.MuseModelRefusalError("模型未生成媒体，仅返回文本: 地区不可用")
    with patch.object(app, "_renew_and_persist", side_effect=lambda ident, **_: app.store.get_account(ident)), \
         patch.object(app.engine, "start"), patch.object(app.engine, "generate", side_effect=refuse), \
         patch.object(app.engine, "reset_thread"), patch.object(app.engine, "close_current_page"):
        try:
            app._run_generation_locked("video", "video", 30, account_id=first["id"],
                                       deadline=app.time.monotonic() + 30)
        except app.MuseModelRefusalError:
            pass
        else:
            raise AssertionError("refusal was not propagated")
    assert calls == ["one"], calls

    # In pool mode, video content policy refusal gets 1 retry on a fresh account
    # to absorb stochastic filter false positives, then stops if the retry also refuses.
    app.store.add_account({"hatch_sess": "three", "hatch_vml": "three",
                           "hatch_native_auth_device": "three"}, "three")
    policy_calls = []
    def policy_then_ok(cookies, prompt, **kwargs):
        policy_calls.append(cookies["hatch_sess"])
        if len(policy_calls) == 1:
            raise app.MuseModelRefusalError("Prompt rejected by Muse content policy")
        return {"filename": "ok.mp4", "size": 1, "kind": "video"}
    with patch.object(app, "_renew_and_persist", side_effect=lambda ident, **_: app.store.get_account(ident)), \
         patch.object(app.engine, "start"), patch.object(app.engine, "generate", side_effect=policy_then_ok), \
         patch.object(app.engine, "reset_thread"), patch.object(app.engine, "close_current_page"):
        res, _acc = app._run_generation_locked("video", "video", 180, deadline=app.time.monotonic() + 180)
    assert res["filename"] == "ok.mp4" and len(policy_calls) == 2 and len(set(policy_calls)) == 2, policy_calls

    always_policy_calls = []
    def always_policy(cookies, prompt, **kwargs):
        always_policy_calls.append(cookies["hatch_sess"])
        raise app.MuseModelRefusalError("Prompt rejected by Muse content policy")
    with patch.object(app, "_renew_and_persist", side_effect=lambda ident, **_: app.store.get_account(ident)), \
         patch.object(app.engine, "start"), patch.object(app.engine, "generate", side_effect=always_policy), \
         patch.object(app.engine, "reset_thread"), patch.object(app.engine, "close_current_page"):
        try:
            app._run_generation_locked("video", "video", 180, deadline=app.time.monotonic() + 180)
        except app.MuseModelRefusalError:
            pass
        else:
            raise AssertionError("persistent policy refusal was not propagated")
    assert len(always_policy_calls) == 2 and len(set(always_policy_calls)) == 2, always_policy_calls
print("PASS: model refusal is propagated without rotating to another account, and video policy retries once")

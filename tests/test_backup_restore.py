"""Offline unit and ASGI API tests for Backup & Restore (plain zip, encrypted .m2abak, hot-reload, rollback)."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import io
import json
import os
import secrets
import shutil
import socket
import sqlite3
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
APP_SOURCE = SRC / "muse2api" / "app.py"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from muse2api import backup as bak  # noqa: E402


def _make_multipart(file_bytes: bytes, filename: str = "backup.zip", password: str = "") -> tuple[bytes, str]:
    boundary = f"----MuseTestBoundary{uuid.uuid4().hex[:12]}"
    parts: list[bytes] = []
    if password:
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="password"\r\n\r\n'
                f"{password}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


async def _asgi_call(app, method: str, path: str, headers=None, body: bytes = b"", client_host: str = "127.0.0.1"):
    hdr = dict(headers or {})
    if body:
        hdr.setdefault("content-type", "application/json")
        hdr["content-length"] = str(len(body))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in hdr.items()],
        "server": ("127.0.0.1", 18610),
        "client": (client_host, 54321),
    }
    sent = False
    messages = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.Event().wait()

    async def send(msg):
        messages.append(msg)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    raw_headers = [(k.decode().lower(), v.decode()) for k, v in start.get("headers", [])]
    payload = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], raw_headers, payload


def _header(headers, name: str) -> str:
    low = name.lower()
    for k, v in headers:
        if k == low:
            return v
    return ""


def test_backup_unit_roundtrip_and_crypto():
    big_note = "A" * (140 * 1024)  # > 2x XOR chunk size to exercise multi-chunk keystream
    zip_bytes, built = bak.build_backup_zip(
        app_version="2.4.0",
        accounts=[{"id": "acc1", "label": "One", "note": big_note}],
        proxies=[{"id": "px1", "name": "US1", "kind": "wireguard", "local_port": 18801}],
        proxy_settings={"max_accounts_per_proxy": 6, "sweep_interval_minutes": 15},
        wireguard_files={"px1.wg.conf": "[Interface]\nPrivateKey = abc\n"},
        vpn_accounts=[{"id": "vpn1", "provider": "surfshark", "label": "SS"}],
        runtime_settings={"tool_protocol": True, "max_concurrency": 12},
        queue_settings={"queue_timeout": 900},
        tunnel_config={"mode": "domain", "hostname": "api.example.com", "tunnel_id": "tid1"},
        tunnel_cf_files={"cert.pem": b"CERT", "credentials.json": b'{"AccountTag":"x"}'},
    )
    assert built.counts()["accounts"] == 1
    assert built.counts()["wireguard_configs"] == 1
    assert not bak.is_encrypted_backup(zip_bytes)

    # Plain zip parse
    parsed, was_enc = bak.parse_backup_bytes(zip_bytes, current_app_version="2.4.0")
    assert was_enc is False
    assert parsed.accounts[0]["note"] == big_note
    assert parsed.wireguard_files["px1.wg.conf"].startswith("[Interface]")
    assert parsed.tunnel_cf_files["cert.pem"] == b"CERT"
    assert parsed.compatibility["status"] == "compatible"
    assert parsed.compatibility["integrity_verified"] is True
    assert parsed.compatibility["warnings"] == []

    # Encrypted round-trip
    enc = bak.encrypt_backup(zip_bytes, "super-secret")
    assert bak.is_encrypted_backup(enc)
    parsed2, was_enc2 = bak.parse_backup_bytes(enc, "super-secret")
    assert was_enc2 is True
    assert parsed2.accounts[0]["note"] == big_note

    # Missing password
    try:
        bak.parse_backup_bytes(enc, "")
        raise AssertionError("Expected BackupPasswordRequiredError")
    except bak.BackupPasswordRequiredError:
        pass

    # Wrong password
    try:
        bak.parse_backup_bytes(enc, "wrong-secret")
        raise AssertionError("Expected BackupPasswordError")
    except bak.BackupPasswordError:
        pass

    # Single-bit tamper in ciphertext and tag
    for idx in (len(enc) - 1, bak.ENC_HEADER_SIZE + 5, 10):
        tampered = bytearray(enc)
        tampered[idx] ^= 0x01
        try:
            bak.decrypt_backup(bytes(tampered), "super-secret")
            raise AssertionError(f"Tampered byte at {idx} was not rejected")
        except (bak.BackupPasswordError, bak.BackupValidationError):
            pass

    # Short password rejected
    try:
        bak.encrypt_backup(zip_bytes, "123")
        raise AssertionError("Short password should fail")
    except bak.BackupValidationError:
        pass


def test_backup_security_guards():
    # Path traversal in zip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bak.BACKUP_FORMAT, "schema_version": 1}))
        zf.writestr("../escape.txt", "boom")
    try:
        bak.parse_backup_bytes(buf.getvalue())
        raise AssertionError("Traversal entry should be rejected")
    except bak.BackupValidationError:
        pass

    # Symlink entry in zip
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bak.BACKUP_FORMAT, "schema_version": 1}))
        zi = zipfile.ZipInfo("wireguard/link.wg.conf")
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "/etc/passwd")
    try:
        bak.parse_backup_bytes(buf.getvalue())
        raise AssertionError("Symlink entry should be rejected")
    except bak.BackupValidationError:
        pass

    # Unexpected file in tunnel-cf
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bak.BACKUP_FORMAT, "schema_version": 1}))
        zf.writestr("tunnel-cf/evil.sh", "rm -rf /")
    try:
        bak.parse_backup_bytes(buf.getvalue())
        raise AssertionError("Unexpected tunnel-cf file should be rejected")
    except bak.BackupValidationError:
        pass

    # Duplicate account IDs rejected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bak.BACKUP_FORMAT, "schema_version": 1}))
        zf.writestr("accounts.json", json.dumps([{"id": "dup"}, {"id": "dup"}]))
    try:
        bak.parse_backup_bytes(buf.getvalue())
        raise AssertionError("Duplicate ids should be rejected")
    except bak.BackupValidationError:
        pass

    # Zip-bomb uncompressed limit guard
    orig_max = bak.MAX_UNCOMPRESSED_BYTES
    try:
        bak.MAX_UNCOMPRESSED_BYTES = 1024
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps({"format": bak.BACKUP_FORMAT, "schema_version": 1}))
            zf.writestr("accounts.json", json.dumps([{"id": "a", "pad": "0" * 5000}]))
        try:
            bak.parse_backup_bytes(buf.getvalue())
            raise AssertionError("Oversized uncompressed archive should be rejected")
        except bak.BackupValidationError:
            pass
    finally:
        bak.MAX_UNCOMPRESSED_BYTES = orig_max

    # Safety backup pruning and path validation
    with tempfile.TemporaryDirectory(prefix="muse-bak-prune-") as d:
        names = [bak.save_safety_backup(d, b"PK\x05\x06" + b"\x00" * 18, keep=3) for _ in range(5)]
        listed = bak.list_safety_backups(d)
        assert len(listed) == 3
        assert {item["name"] for item in listed} == set(names[-3:])
        try:
            bak.resolve_safety_backup_path(d, "../muse2api.db")
            raise AssertionError("Traversal safety name should fail")
        except bak.BackupValidationError:
            pass


def test_backup_version_compatibility_and_migrations():
    # 1. Manifest SHA-256 tamper detection on plain zip
    good_zip, _ = bak.build_backup_zip(
        app_version="2.4.0",
        accounts=[{"id": "a1", "label": "One", "cookies": {"hatch_sess": "s1"}}],
        proxies=[{"id": "wg1", "name": "WG", "kind": "wireguard", "local_port": 18801}],
        proxy_settings={"max_accounts_per_proxy": 5, "sweep_interval_minutes": 15},
        wireguard_files={"wg1.wg.conf": "[Interface]\nPrivateKey = k1\n"},
        vpn_accounts=[],
        runtime_settings={"max_concurrency": 10},
        queue_settings={"queue_timeout": 1200},
        tunnel_config={"mode": "quick"},
        tunnel_cf_files={},
    )
    tampered_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(good_zip), "r") as zin, zipfile.ZipFile(tampered_buf, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "accounts.json":
                data = json.dumps([{"id": "evil", "label": "Tampered"}]).encode("utf-8")
            zout.writestr(info.filename, data)
    try:
        bak.parse_backup_bytes(tampered_buf.getvalue())
        raise AssertionError("Tampered plain zip should fail SHA-256 verification")
    except bak.BackupValidationError as exc:
        assert "integrity check failed" in str(exc).lower()

    # 2. Future schema version is rejected with upgrade guidance
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "format": bak.BACKUP_FORMAT,
            "schema_version": 99,
            "app_version": "9.0.0",
        }))
    try:
        bak.parse_backup_bytes(buf.getvalue(), current_app_version="2.4.0")
        raise AssertionError("Future schema_version should be rejected")
    except bak.BackupValidationError as exc:
        assert "requires a newer Muse2API version" in str(exc)

    # 3. Too-old schema version rejected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "format": bak.BACKUP_FORMAT,
            "schema_version": 0,
            "app_version": "0.1.0",
        }))
    try:
        bak.parse_backup_bytes(buf.getvalue())
        raise AssertionError("Schema v0 should be rejected")
    except bak.BackupValidationError as exc:
        assert "no longer supported" in str(exc)

    # 4. Missing WireGuard config file for a wireguard proxy entry rejected
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": bak.BACKUP_FORMAT, "schema_version": 1}))
        zf.writestr("proxies.json", json.dumps([{"id": "wg_missing", "kind": "wireguard", "local_port": 18802}]))
    try:
        bak.parse_backup_bytes(buf.getvalue())
        raise AssertionError("WireGuard proxy without .wg.conf should fail validation")
    except bak.BackupValidationError as exc:
        assert "wg_missing" in str(exc)

    # 5. Newer minor app_version with unknown future fields + extra file degrades gracefully with warning
    future_buf = io.BytesIO()
    files_map = {
        "accounts.json": json.dumps([{"id": "legacy_acc", "label": "Minimal"}]).encode("utf-8"),
        "proxies.json": b"[]",
        "proxy-settings.json": json.dumps({"max_accounts_per_proxy": 5, "future_px_opt": True}).encode("utf-8"),
        "vpn-accounts.json": b"[]",
        "runtime-settings.json": json.dumps({"max_concurrency": 12, "future_rt_opt": "abc"}).encode("utf-8"),
        "generation-queue.json": json.dumps({"queue_timeout": 900, "future_q_opt": 42}).encode("utf-8"),
        "tunnel.json": b"{}",
        "future-feature.json": b'{"hello":1}',
    }
    checksums = {k: bak._sha256_hex(v) for k, v in files_map.items()}
    with zipfile.ZipFile(future_buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({
            "format": bak.BACKUP_FORMAT,
            "schema_version": 1,
            "app_version": "9.9.9",
            "checksums": checksums,
        }))
        for name, blob in files_map.items():
            zf.writestr(name, blob)
    parsed, _ = bak.parse_backup_bytes(
        future_buf.getvalue(),
        current_app_version="2.4.0",
        known_runtime_fields=frozenset({"max_concurrency"}),
        known_queue_fields=frozenset({"queue_timeout"}),
    )
    assert parsed.compatibility["status"] == "warning"
    assert parsed.compatibility["integrity_verified"] is True
    assert "runtime-settings.future_rt_opt" in parsed.compatibility["skipped_fields"]
    assert "generation-queue.future_q_opt" in parsed.compatibility["skipped_fields"]
    assert "proxy-settings.future_px_opt" in parsed.compatibility["skipped_fields"]
    assert "future-feature.json" in parsed.compatibility["unknown_files"]
    assert parsed.runtime_settings == {"max_concurrency": 12}
    assert parsed.queue_settings == {"queue_timeout": 900}
    # Minimal legacy account normalized safely with defaults
    assert parsed.accounts[0]["cookies"] == {}
    assert parsed.accounts[0]["enabled"] is True

    # 6. Sequential schema migration pipeline (simulate upgrading app to schema v2 and restoring v1 backup)
    orig_schema = bak.SCHEMA_VERSION
    orig_migrations = dict(bak.SCHEMA_MIGRATIONS)
    try:
        bak.SCHEMA_VERSION = 2

        def _mig_1_to_2(bundle):
            for a in bundle["accounts"]:
                a["migrated_flag"] = True
            return ["Upgraded account schema from v1 to v2"]

        bak.SCHEMA_MIGRATIONS[1] = _mig_1_to_2
        migrated, _ = bak.parse_backup_bytes(good_zip, current_app_version="3.0.0")
        assert migrated.compatibility["status"] == "migrated"
        assert migrated.compatibility["migrated_from"] == 1
        assert migrated.compatibility["current_schema_version"] == 2
        assert migrated.accounts[0]["migrated_flag"] is True
        assert any("Upgraded account schema" in w for w in migrated.compatibility["warnings"])
    finally:
        bak.SCHEMA_VERSION = orig_schema
        bak.SCHEMA_MIGRATIONS.clear()
        bak.SCHEMA_MIGRATIONS.update(orig_migrations)


def test_backup_restore_api_end_to_end():
    asyncio.run(_run_api_e2e())


async def _run_api_e2e():
    with tempfile.TemporaryDirectory(prefix="muse-backup-e2e-") as home:
        env_backup = {k: os.environ.get(k) for k in (
            "MUSE2API_HOME", "MUSE2API_DATA_DIR", "MUSE2API_DB_PATH",
            "MUSE2API_PROFILE_ROOT", "MUSE2API_KEY", "MUSE2API_ADMIN_PASSWORD",
            "MUSE2API_ADMIN_NO_AUTH", "MUSE2API_WIREMUX_BIN",
        )}
        os.environ.update(
            MUSE2API_HOME=home,
            MUSE2API_DATA_DIR=os.path.join(home, "data"),
            MUSE2API_DB_PATH="",
            MUSE2API_PROFILE_ROOT=home,
            MUSE2API_KEY="m2a_backup_test_key",
            MUSE2API_ADMIN_PASSWORD="",
            MUSE2API_ADMIN_NO_AUTH="0",
            MUSE2API_WIREMUX_BIN="/nonexistent/wiremux-for-test",
        )
        try:
            for name in (
                "muse2api.config",
                "muse2api.store",
                "muse2api.proxy_pool",
                "muse2api.vpn_providers",
                "muse2api.tunnel",
                "muse2api.engine",
                "muse2api.cdp",
            ):
                sys.modules.pop(name, None)
            spec = importlib.util.spec_from_file_location("backup_e2e_app", APP_SOURCE)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            app = mod.app
            auth_hdr = {"Authorization": "Bearer m2a_backup_test_key"}

            # 1. Unauthenticated requests rejected
            st, _, _ = await _asgi_call(app, "GET", "/admin/backup/info")
            assert st == 401
            st, _, _ = await _asgi_call(app, "POST", "/admin/backup/export", body=b"{}")
            assert st == 401

            # 2. Seed rich operational state + excluded state (media, tasks, admin_auth)
            acc1 = mod.store.add_account({"hatch_sess": "sess_one"}, label="Alpha")
            acc2 = mod.store.add_account({"hatch_sess": "sess_two"}, label="Beta")
            done_task = mod.store.create_task("image", "keep this finished task")
            mod.store.update_task(done_task["id"], status="succeeded")
            media_file = Path(mod.CFG.media_dir) / "sample.png"
            media_file.write_bytes(b"PNGDATA")
            mod._save_admin_password("2468")

            mod.proxy_pool.replace_state(
                entries=[
                    {"id": "px_http", "name": "HTTP1", "kind": "http", "server": "http://1.2.3.4:8080", "enabled": True},
                    {"id": "px_wg", "name": "WG1", "kind": "wireguard", "server": "socks5://127.0.0.1:18801", "local_port": 18801, "enabled": True},
                ],
                settings={"max_accounts_per_proxy": 7, "sweep_interval_minutes": 20, "auto_switch_proxy": False},
                wg_files={"px_wg.wg.conf": "[Interface]\nPrivateKey = privkey1\n"},
                sync_tunnels=False,
            )
            mod.vpn_accounts.replace_all([
                {"id": "vpn_ss", "provider": "surfshark", "label": "SS-Main", "cookies": {"tok": "abc"}}
            ])
            mod.RUNTIME_SETTINGS.update(
                mod.RuntimeSettingsPatch(
                    tool_protocol=True,
                    max_concurrency=16,
                    public_base="https://api.example.com",
                    queue_timeout=1800,
                )
            )
            mod.tunnel_mgr.replace_state(
                {"mode": "domain", "hostname": "api.example.com", "tunnel_id": "tid-1", "tunnel_name": "m2a", "allow_remote_admin": True, "auto_start": False},
                {"cert.pem": b"CERT-ORIG", "credentials.json": b'{"TunnelID":"tid-1"}'},
            )

            # 3. Check /admin/backup/info
            st, _, body = await _asgi_call(app, "GET", "/admin/backup/info", headers=auth_hdr)
            assert st == 200
            info = json.loads(body)
            assert info["counts"] == {
                "accounts": 2,
                "proxies": 2,
                "wireguard_configs": 1,
                "vpn_accounts": 1,
                "has_runtime_settings": True,
                "has_tunnel_config": True,
            }

            # 4. Export plain zip and encrypted .m2abak
            st, hdrs, plain_zip = await _asgi_call(
                app, "POST", "/admin/backup/export", headers=auth_hdr, body=b"{}"
            )
            assert st == 200
            assert _header(hdrs, "x-backup-encrypted") == "0"
            assert ".zip" in _header(hdrs, "content-disposition")
            with zipfile.ZipFile(io.BytesIO(plain_zip), "r") as zf:
                names = set(zf.namelist())
                assert "manifest.json" in names
                assert "accounts.json" in names
                assert "wireguard/px_wg.wg.conf" in names
                assert "tunnel-cf/cert.pem" in names
                assert not any("media" in n or "admin_auth" in n or "tasks" in n for n in names)

            st, hdrs, enc_bak = await _asgi_call(
                app,
                "POST",
                "/admin/backup/export",
                headers=auth_hdr,
                body=json.dumps({"password": "my-vault-pass"}).encode(),
            )
            assert st == 200
            assert _header(hdrs, "x-backup-encrypted") == "1"
            assert ".m2abak" in _header(hdrs, "content-disposition")
            assert bak.is_encrypted_backup(enc_bak)

            # 5. Inspect encrypted archive: without password -> needs_password, wrong -> 400, right -> preview
            mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak")
            st, _, body = await _asgi_call(
                app, "POST", "/admin/backup/inspect",
                headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
            )
            assert st == 200
            assert json.loads(body) == {"ok": True, "encrypted": True, "needs_password": True}

            mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak", password="wrong")
            st, _, _ = await _asgi_call(
                app, "POST", "/admin/backup/inspect",
                headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
            )
            assert st == 400

            mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak", password="my-vault-pass")
            st, _, body = await _asgi_call(
                app, "POST", "/admin/backup/inspect",
                headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
            )
            assert st == 200
            inspected = json.loads(body)
            assert inspected["needs_password"] is False
            assert inspected["counts"]["accounts"] == 2
            assert inspected["counts"]["wireguard_configs"] == 1

            # 6. Mutate live state completely so restore has real work to do
            mod.store.replace_all_accounts([{"id": "mutated_only", "label": "Temp", "cookies": {"hatch_sess": "tmp"}}])
            mod.proxy_pool.replace_state(
                entries=[],
                settings={"max_accounts_per_proxy": 3, "sweep_interval_minutes": 10},
                wg_files={"stale.wg.conf": "[Interface]\n"},
                sync_tunnels=False,
            )
            mod.vpn_accounts.replace_all([])
            mod.RUNTIME_SETTINGS.update(
                mod.RuntimeSettingsPatch(tool_protocol=False, max_concurrency=4, busy_retries=9, public_base="")
            )
            mod.tunnel_mgr.replace_state({"mode": "quick", "hostname": ""}, {})

            # 7. Busy guards block restore with 409 (both leased account and active task)
            mod.ACCOUNT_POOL.busy_accounts.add("mutated_only")
            try:
                mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak", password="my-vault-pass")
                st, _, _ = await _asgi_call(
                    app, "POST", "/admin/backup/restore",
                    headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
                )
                assert st == 409
            finally:
                mod.ACCOUNT_POOL.busy_accounts.discard("mutated_only")

            active_task = mod.store.create_task("video", "active task blocks restore")
            try:
                mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak", password="my-vault-pass")
                st, _, _ = await _asgi_call(
                    app, "POST", "/admin/backup/restore",
                    headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
                )
                assert st == 409
            finally:
                mod.store.delete_task(active_task["id"])

            # 8. Rollback test when mid-restore exception happens
            orig_replace_accs = mod.store.replace_all_accounts

            def _boom(_accounts):
                raise RuntimeError("simulated sqlite disk full")

            mod.store.replace_all_accounts = _boom
            try:
                mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak", password="my-vault-pass")
                st, _, body = await _asgi_call(
                    app, "POST", "/admin/backup/restore",
                    headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
                )
                assert st == 500
                assert "rolled back" in json.loads(body)["detail"]
                # Verify proxy_pool, vpn_accounts, runtime_settings, and tunnel_mgr rolled back cleanly
                # and ACCOUNT_POOL.restore_paused was cleared even after error.
                assert mod.ACCOUNT_POOL.restore_paused is False
                assert mod.proxy_pool.entries == []
                assert mod.proxy_pool.max_accounts_per_proxy == 3
                assert mod.vpn_accounts.accounts == []
                assert mod.CFG.max_concurrency == 4
                rb_tcfg, rb_tcf = mod.tunnel_mgr.export_state()
                assert rb_tcfg["hostname"] == ""
                assert rb_tcf == {}
            finally:
                mod.store.replace_all_accounts = orig_replace_accs

            # 9. Real restore from encrypted archive succeeds and hot-reloads everything
            mp_body, mp_ct = _make_multipart(enc_bak, filename="test.m2abak", password="my-vault-pass")
            st, _, body = await _asgi_call(
                app, "POST", "/admin/backup/restore",
                headers={**auth_hdr, "content-type": mp_ct}, body=mp_body,
            )
            assert st == 200, body.decode("utf-8", errors="replace")
            res = json.loads(body)
            assert res["ok"] is True
            assert res["encrypted"] is True
            assert res["safety_backup"].startswith("pre-restore-")
            assert res["restored"]["accounts"] == 2
            assert any("wiremux" in w for w in res["warnings"])  # wiremux binary absent in test env

            # Verify live state + disk persistence
            assert {a["id"] for a in mod.store.accounts} == {acc1["id"], acc2["id"]}
            assert "auto_switch_proxy" not in mod.store.public_account(mod.store.get_account(acc1["id"]))
            assert os.path.isfile(os.path.join(mod.CFG.wireguard_dir, "px_wg.wg.conf"))
            assert not os.path.exists(os.path.join(mod.CFG.wireguard_dir, "stale.wg.conf"))
            assert mod.proxy_pool.max_accounts_per_proxy == 7
            assert mod.proxy_pool.sweep_interval_minutes == 20
            assert mod.proxy_pool.auto_switch_proxy is False
            assert len(mod.vpn_accounts.accounts) == 1
            assert mod.vpn_accounts.accounts[0]["id"] == "vpn_ss"
            assert mod.CFG.tool_protocol is True
            assert mod.CFG.max_concurrency == 16
            assert mod.CFG.public_base == "https://api.example.com"
            assert mod.BUSY_RETRIES == 3  # reverted extra mutated override back to default!
            assert mod.QUEUE_POLICY.settings()["queue_timeout"] == 1800
            tcfg, tcf = mod.tunnel_mgr.export_state()
            assert tcfg["hostname"] == "api.example.com"
            assert tcf["cert.pem"] == b"CERT-ORIG"

            # Verify excluded data was NOT touched
            assert mod.CFG.api_key == "m2a_backup_test_key"
            assert mod._has_admin_password() is True
            assert media_file.read_bytes() == b"PNGDATA"
            assert len(mod.store.tasks) == 1

            # Verify SQLite persistence directly
            conn = sqlite3.connect(mod.CFG.sqlite_path)
            try:
                db_ids = {r[0] for r in conn.execute("SELECT id FROM accounts").fetchall()}
            finally:
                conn.close()
            assert db_ids == {acc1["id"], acc2["id"]}

            # 10. Download automatic pre-restore safety backup and verify it holds pre-restore state
            safety_name = res["safety_backup"]
            st, _, safety_zip = await _asgi_call(
                app, "GET", f"/admin/backup/safety/{safety_name}", headers=auth_hdr
            )
            assert st == 200
            safety_parsed, _ = bak.parse_backup_bytes(safety_zip)
            assert [a["id"] for a in safety_parsed.accounts] == ["mutated_only"]

            # Invalid safety backup name rejected
            st, _, _ = await _asgi_call(
                app, "GET", "/admin/backup/safety/not-a-valid-name.zip", headers=auth_hdr
            )
            assert st == 400

            # 11. Cookie-session auth (no Bearer API key) + CSRF protection
            st, login_hdrs, _ = await _asgi_call(
                app,
                "POST",
                "/admin/auth/login",
                body=json.dumps({"secret": "2468"}).encode(),
            )
            assert st == 200
            cookie = ""
            for k, v in login_hdrs:
                if k == "set-cookie" and v.startswith("m2a_admin_session="):
                    cookie = v.split(";", 1)[0]
                    break
            assert cookie.startswith("m2a_admin_session=")

            same_origin_cookie_hdr = {
                "cookie": cookie,
                "host": "127.0.0.1:18610",
                "origin": "http://127.0.0.1:18610",
                "sec-fetch-site": "same-origin",
            }
            st, _, _ = await _asgi_call(app, "GET", "/admin/backup/info", headers=same_origin_cookie_hdr)
            assert st == 200
            st, _, cookie_export_zip = await _asgi_call(
                app, "POST", "/admin/backup/export", headers=same_origin_cookie_hdr, body=b"{}"
            )
            assert st == 200

            # Cross-site POST with session cookie must be rejected
            cross_site_hdr = {
                "cookie": cookie,
                "host": "127.0.0.1:18610",
                "origin": "https://evil.example",
                "sec-fetch-site": "cross-site",
            }
            st, _, _ = await _asgi_call(
                app, "POST", "/admin/backup/export", headers=cross_site_hdr, body=b"{}"
            )
            assert st == 401

            # 12. Restore an EMPTY backup, verify cold Store reload does NOT resurrect old accounts,
            #     then restore cookie_export_zip and verify cold Store reload recovers all accounts!
            empty_zip, _ = bak.build_backup_zip(
                app_version=app.version,
                accounts=[],
                proxies=[],
                proxy_settings={},
                wireguard_files={},
                vpn_accounts=[],
                runtime_settings={},
                queue_settings={"queue_timeout": 3600},
                tunnel_config={"mode": "quick"},
                tunnel_cf_files={},
            )
            mp_body, mp_ct = _make_multipart(empty_zip, filename="empty.zip")
            st, _, body = await _asgi_call(
                app,
                "POST",
                "/admin/backup/restore",
                headers={**same_origin_cookie_hdr, "content-type": mp_ct},
                body=mp_body,
            )
            assert st == 200, body.decode("utf-8", errors="replace")
            assert mod.store.accounts == []
            reloaded_empty = mod.Store(mod.CFG)
            assert reloaded_empty.accounts == []

            mp_body, mp_ct = _make_multipart(cookie_export_zip, filename="restored.zip")
            st, _, body = await _asgi_call(
                app,
                "POST",
                "/admin/backup/restore",
                headers={**same_origin_cookie_hdr, "content-type": mp_ct},
                body=mp_body,
            )
            assert st == 200, body.decode("utf-8", errors="replace")
            reloaded_full = mod.Store(mod.CFG)
            assert {a["id"] for a in reloaded_full.accounts} == {acc1["id"], acc2["id"]}
        finally:
            for k, v in env_backup.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def _find_real_wiremux_bin() -> str | None:
    candidates = [
        os.environ.get("MUSE2API_WIREMUX_BIN", "").strip(),
        shutil.which("wiremux") or "",
        "/usr/local/bin/wiremux",
    ]
    bins_dir = ROOT / "desktop" / "src-tauri" / "binaries"
    if bins_dir.is_dir():
        for p in sorted(bins_dir.glob("wiremux*")):
            candidates.append(str(p))
    for cand in candidates:
        if cand and os.path.isfile(cand) and (os.name == "nt" or os.access(cand, os.X_OK)):
            return cand
    return None


def _pick_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_backup_restore_real_wiremux_hot_reload():
    wiremux_bin = _find_real_wiremux_bin()
    if not wiremux_bin:
        print("SKIP real wiremux hot-reload test (wiremux binary not found)")
        return

    from muse2api.config import Config
    from muse2api.proxy_pool import ProxyPoolManager

    port = _pick_free_local_port()
    priv_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    pub_b64 = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    wg_conf = (
        "[Interface]\n"
        f"PrivateKey = {priv_b64}\n"
        "Address = 10.14.0.2/16\n"
        "DNS = 1.1.1.1\n\n"
        "[Peer]\n"
        f"PublicKey = {pub_b64}\n"
        "AllowedIPs = 0.0.0.0/0\n"
        "Endpoint = 198.51.100.1:51820\n"
    )

    with tempfile.TemporaryDirectory(prefix="muse-real-wg-") as home:
        cfg = Config(
            base_dir=home,
            wiremux_bin=wiremux_bin,
            wg_port_start=port,
            wg_port_end=port + 5,
            max_concurrency=8,
        )
        cfg.ensure_dirs()
        pool = ProxyPoolManager(cfg)
        try:
            # 1. Restore a backup containing a real WireGuard tunnel -> wiremux launches and binds local TCP port
            warnings = pool.replace_state(
                entries=[
                    {
                        "id": "px_real_wg",
                        "name": "RealWG",
                        "kind": "wireguard",
                        "server": f"socks5://127.0.0.1:{port}",
                        "local_port": port,
                        "enabled": True,
                    }
                ],
                settings={"max_accounts_per_proxy": 5, "sweep_interval_minutes": 15},
                wg_files={"px_real_wg.wg.conf": wg_conf},
                sync_tunnels=True,
            )
            assert warnings == [], f"Unexpected wiremux warnings: {warnings}"
            assert pool.is_running("px_real_wg") is True
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as conn:
                conn.sendall(b"\x05\x01\x00")
                reply = conn.recv(2)
                assert reply == b"\x05\x00", f"Expected SOCKS5 no-auth reply, got {reply!r}"

            # 2. Restore an empty backup -> wiremux stops cleanly and releases the TCP port
            warnings2 = pool.replace_state(
                entries=[],
                settings={"max_accounts_per_proxy": 5, "sweep_interval_minutes": 15},
                wg_files={},
                sync_tunnels=True,
            )
            assert warnings2 == []
            assert pool.is_running("px_real_wg") is False
            assert pool._wiremux_proc is None
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.5)
                assert probe.connect_ex(("127.0.0.1", port)) != 0
        finally:
            pool.stop_all()


if __name__ == "__main__":
    test_backup_unit_roundtrip_and_crypto()
    test_backup_security_guards()
    test_backup_version_compatibility_and_migrations()
    test_backup_restore_api_end_to_end()
    test_backup_restore_real_wiremux_hot_reload()
    print("ALL BACKUP & RESTORE TESTS PASSED")

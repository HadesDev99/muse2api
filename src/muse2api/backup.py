"""Backup and restore archive packing, optional password encryption, and validation.

Uses only the Python standard library so Docker, Desktop (PyInstaller), and local
installs work with zero extra dependencies.

Encrypted archive envelope (Encrypt-then-MAC):
  [8B magic "M2ABAK01"]
  [4B PBKDF2 iterations, big-endian uint32]
  [16B random salt]
  [16B random nonce]
  [NB ciphertext = plaintext XOR CTR(HMAC-SHA256(enc_key, nonce || uint64_be(block)))]
  [32B HMAC-SHA256(mac_key, header || ciphertext)]
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import struct
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from typing import Any, Callable

BACKUP_FORMAT = "muse2api-backup"
MIN_SUPPORTED_SCHEMA_VERSION = 1
SCHEMA_VERSION = 1
SCHEMA_MIGRATIONS: dict[int, Callable[[dict[str, Any]], list[str] | None]] = {}
KNOWN_ARCHIVE_FILES = frozenset(
    {
        "manifest.json",
        "accounts.json",
        "proxies.json",
        "proxy-settings.json",
        "vpn-accounts.json",
        "runtime-settings.json",
        "generation-queue.json",
        "tunnel.json",
    }
)
KNOWN_PROXY_SETTINGS_KEYS = frozenset({"max_accounts_per_proxy", "sweep_interval_minutes", "auto_switch_proxy"})
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")

ENC_MAGIC = b"M2ABAK01"
ENC_HEADER_FMT = ">8sI16s16s"
ENC_HEADER_SIZE = struct.calcsize(ENC_HEADER_FMT)
ENC_TAG_SIZE = 32
ENC_MIN_SIZE = ENC_HEADER_SIZE + ENC_TAG_SIZE
ENC_KDF_ITERATIONS = 310_000
ENC_MIN_ITERATIONS = 100_000
ENC_MAX_ITERATIONS = 2_000_000
ENC_MIN_PASSWORD_LEN = 4

MAX_BACKUP_BYTES = 50 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_FILES = 10_000
SAFETY_BACKUP_KEEP = 5

SAFE_WG_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.wg\.conf$")
SAFETY_NAME_RE = re.compile(r"^pre-restore-\d{8}-\d{6}(?:-\d+)?\.zip$")
ALLOWED_CF_FILES = frozenset({"cert.pem", "credentials.json"})
EXCLUDED_ITEMS = (
    "media",
    "downloads",
    "thumbnails",
    "tasks",
    "admin_auth",
    "api_key",
    "vpn_profiles",
)

_U64_PACK = struct.Struct(">Q").pack
_XOR_CHUNK_BYTES = 64 * 1024
_READ_CHUNK_BYTES = 64 * 1024


class BackupError(ValueError):
    """Base error for backup and restore failures."""


class BackupPasswordRequiredError(BackupError):
    """Raised when an encrypted backup is inspected or restored without a password."""


class BackupPasswordError(BackupError):
    """Raised when backup decryption or authentication fails."""


class BackupValidationError(BackupError):
    """Raised when a backup archive fails structural or schema validation."""


@dataclass
class BackupPayload:
    manifest: dict[str, Any]
    accounts: list[dict[str, Any]] = field(default_factory=list)
    proxies: list[dict[str, Any]] = field(default_factory=list)
    proxy_settings: dict[str, Any] = field(default_factory=dict)
    wireguard_files: dict[str, str] = field(default_factory=dict)
    vpn_accounts: list[dict[str, Any]] = field(default_factory=list)
    runtime_settings: dict[str, Any] = field(default_factory=dict)
    queue_settings: dict[str, Any] = field(default_factory=dict)
    tunnel_config: dict[str, Any] = field(default_factory=dict)
    tunnel_cf_files: dict[str, bytes] = field(default_factory=dict)
    compatibility: dict[str, Any] = field(default_factory=dict)

    def counts(self) -> dict[str, Any]:
        tunnel_configured = bool(
            self.tunnel_config.get("hostname")
            or self.tunnel_config.get("tunnel_id")
            or self.tunnel_config.get("auto_start")
            or self.tunnel_cf_files
        )
        return {
            "accounts": len(self.accounts),
            "proxies": len(self.proxies),
            "wireguard_configs": len(self.wireguard_files),
            "vpn_accounts": len(self.vpn_accounts),
            "has_runtime_settings": bool(self.runtime_settings or self.queue_settings),
            "has_tunnel_config": tunnel_configured,
        }


def is_encrypted_backup(raw: bytes) -> bool:
    return raw.startswith(ENC_MAGIC)


def _derive_keys(password: str, salt: bytes, iterations: int) -> tuple[bytes, bytes]:
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
        dklen=64,
    )
    return dk[:32], dk[32:]


def _xor_keystream(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    if not data:
        return b""
    base_mac = hmac.new(enc_key, nonce, hashlib.sha256)
    out = bytearray(len(data))
    block_idx = 0
    pos = 0
    total = len(data)
    while pos < total:
        end = min(total, pos + _XOR_CHUNK_BYTES)
        chunk = data[pos:end]
        need = len(chunk)
        n_blocks = (need + 31) // 32
        ks = bytearray()
        for _ in range(n_blocks):
            m = base_mac.copy()
            m.update(_U64_PACK(block_idx))
            ks.extend(m.digest())
            block_idx += 1
        xored = (
            int.from_bytes(chunk, "big") ^ int.from_bytes(ks[:need], "big")
        ).to_bytes(need, "big")
        out[pos:end] = xored
        pos = end
    return bytes(out)


def encrypt_backup(zip_bytes: bytes, password: str) -> bytes:
    if len(password) < ENC_MIN_PASSWORD_LEN:
        raise BackupValidationError(
            f"Backup password must be at least {ENC_MIN_PASSWORD_LEN} characters"
        )
    salt = secrets.token_bytes(16)
    nonce = secrets.token_bytes(16)
    enc_key, mac_key = _derive_keys(password, salt, ENC_KDF_ITERATIONS)
    header = struct.pack(ENC_HEADER_FMT, ENC_MAGIC, ENC_KDF_ITERATIONS, salt, nonce)
    ciphertext = _xor_keystream(enc_key, nonce, zip_bytes)
    mac = hmac.new(mac_key, header, hashlib.sha256)
    mac.update(ciphertext)
    return header + ciphertext + mac.digest()


def decrypt_backup(raw: bytes, password: str) -> bytes:
    if len(raw) < ENC_MIN_SIZE or not raw.startswith(ENC_MAGIC):
        raise BackupValidationError("Invalid encrypted backup file")
    magic, iterations, salt, nonce = struct.unpack_from(ENC_HEADER_FMT, raw, 0)
    if magic != ENC_MAGIC or not (ENC_MIN_ITERATIONS <= iterations <= ENC_MAX_ITERATIONS):
        raise BackupValidationError("Unsupported or corrupted encrypted backup header")
    if not password:
        raise BackupPasswordRequiredError("Backup password is required")
    ciphertext = raw[ENC_HEADER_SIZE:-ENC_TAG_SIZE]
    tag = raw[-ENC_TAG_SIZE:]
    enc_key, mac_key = _derive_keys(password, salt, iterations)
    mac = hmac.new(mac_key, raw[:ENC_HEADER_SIZE], hashlib.sha256)
    mac.update(ciphertext)
    if not hmac.compare_digest(mac.digest(), tag):
        raise BackupPasswordError("Incorrect backup password or corrupted file")
    return _xor_keystream(enc_key, nonce, ciphertext)


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def parse_semver(version: str) -> tuple[int, int, int] | None:
    m = _SEMVER_RE.search(str(version or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_backup_zip(
    *,
    app_version: str,
    accounts: list[dict[str, Any]],
    proxies: list[dict[str, Any]],
    proxy_settings: dict[str, Any],
    wireguard_files: dict[str, str],
    vpn_accounts: list[dict[str, Any]],
    runtime_settings: dict[str, Any],
    queue_settings: dict[str, Any],
    tunnel_config: dict[str, Any],
    tunnel_cf_files: dict[str, bytes],
) -> tuple[bytes, BackupPayload]:
    safe_wg = {
        name: text
        for name, text in sorted(wireguard_files.items())
        if SAFE_WG_NAME_RE.fullmatch(name) and isinstance(text, str)
    }
    safe_cf = {
        name: data
        for name, data in sorted(tunnel_cf_files.items())
        if name in ALLOWED_CF_FILES and isinstance(data, (bytes, bytearray))
    }
    payload = BackupPayload(
        manifest={},
        accounts=copy.deepcopy(accounts),
        proxies=copy.deepcopy(proxies),
        proxy_settings=copy.deepcopy(proxy_settings),
        wireguard_files=safe_wg,
        vpn_accounts=copy.deepcopy(vpn_accounts),
        runtime_settings=copy.deepcopy(runtime_settings),
        queue_settings=copy.deepcopy(queue_settings),
        tunnel_config=copy.deepcopy(tunnel_config),
        tunnel_cf_files={k: bytes(v) for k, v in safe_cf.items()},
    )
    file_blobs: dict[str, bytes] = {
        "accounts.json": _json_bytes(payload.accounts),
        "proxies.json": _json_bytes(payload.proxies),
        "proxy-settings.json": _json_bytes(payload.proxy_settings),
        "vpn-accounts.json": _json_bytes(payload.vpn_accounts),
        "runtime-settings.json": _json_bytes(payload.runtime_settings),
        "generation-queue.json": _json_bytes(payload.queue_settings),
        "tunnel.json": _json_bytes(payload.tunnel_config),
    }
    for name, text in safe_wg.items():
        file_blobs[f"wireguard/{name}"] = text.encode("utf-8")
    for name, data in safe_cf.items():
        file_blobs[f"tunnel-cf/{name}"] = bytes(data)

    checksums = {name: _sha256_hex(blob) for name, blob in sorted(file_blobs.items())}
    manifest = {
        "format": BACKUP_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "min_schema_version": MIN_SUPPORTED_SCHEMA_VERSION,
        "app_version": str(app_version or ""),
        "created_at": int(time.time()),
        "excludes": list(EXCLUDED_ITEMS),
        "counts": payload.counts(),
        "checksums": checksums,
    }
    payload.manifest = manifest

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("manifest.json", _json_bytes(manifest))
        for name, blob in file_blobs.items():
            zf.writestr(name, blob)
    return buf.getvalue(), payload


def _read_zip_entries_safely(zip_bytes: bytes) -> dict[str, bytes]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile:
        raise BackupValidationError("File is not a valid Muse2API backup archive") from None

    entries: dict[str, bytes] = {}
    total_read = 0
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_FILES:
            raise BackupValidationError("Backup archive contains too many entries")
        for info in infos:
            name = info.filename
            if info.is_dir():
                continue
            if not name or name.startswith("/") or "\\" in name:
                raise BackupValidationError(f"Unsafe path in backup archive: {name}")
            parts = name.split("/")
            if any(p in ("", ".", "..") for p in parts):
                raise BackupValidationError(f"Unsafe path in backup archive: {name}")
            # Reject symlinks encoded in POSIX external attributes.
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                raise BackupValidationError(f"Symlink entry not allowed in backup archive: {name}")
            if name in entries:
                raise BackupValidationError(f"Duplicate entry in backup archive: {name}")

            buf = bytearray()
            try:
                with zf.open(info, "r") as fh:
                    while True:
                        chunk = fh.read(_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        total_read += len(chunk)
                        if total_read > MAX_UNCOMPRESSED_BYTES:
                            raise BackupValidationError("Backup archive exceeds maximum uncompressed size")
                        buf.extend(chunk)
            except (zipfile.BadZipFile, RuntimeError, EOFError, ValueError) as exc:
                raise BackupValidationError(f"Corrupted backup archive entry: {name}") from exc
            entries[name] = bytes(buf)
    return entries


def _parse_json_entry(entries: dict[str, bytes], name: str, expected_type: type, default: Any) -> Any:
    raw = entries.get(name)
    if raw is None:
        return copy.deepcopy(default)
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupValidationError(f"Invalid JSON in {name}") from exc
    if not isinstance(parsed, expected_type):
        raise BackupValidationError(f"Unexpected data type in {name}")
    return parsed


def _validate_record_list(items: list[Any], label: str) -> list[dict[str, Any]]:
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise BackupValidationError(f"Invalid item at {label}[{idx}]")
        rec_id = item.get("id")
        if not isinstance(rec_id, str) or not rec_id.strip():
            raise BackupValidationError(f"Missing id at {label}[{idx}]")
        if rec_id in seen:
            raise BackupValidationError(f"Duplicate id '{rec_id}' in {label}")
        seen.add(rec_id)
        cleaned.append(item)
    return cleaned


def _verify_manifest_checksums(entries: dict[str, bytes], manifest: dict[str, Any]) -> bool:
    checksums = manifest.get("checksums")
    if checksums is None:
        return False
    if not isinstance(checksums, dict):
        raise BackupValidationError("Invalid checksums table in manifest.json")
    payload_names = {name for name in entries if name != "manifest.json"}
    expected_names = set(checksums.keys())
    missing = sorted(expected_names - payload_names)
    if missing:
        raise BackupValidationError(f"Backup integrity check failed: missing {missing[0]}")
    extra = sorted(payload_names - expected_names)
    if extra:
        raise BackupValidationError(f"Backup integrity check failed: unverified file {extra[0]}")
    for name, expected_hex in checksums.items():
        if not isinstance(expected_hex, str) or len(expected_hex) != 64:
            raise BackupValidationError(f"Invalid checksum format for {name}")
        actual_hex = _sha256_hex(entries[name])
        if not hmac.compare_digest(actual_hex, expected_hex.lower()):
            raise BackupValidationError(f"Backup integrity check failed for {name}")
    return True


def _normalize_accounts_for_compat(accounts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    now = int(time.time())
    out: list[dict[str, Any]] = []
    for idx, acc in enumerate(accounts):
        item = copy.deepcopy(acc)
        cookies = item.get("cookies")
        if cookies is None:
            item["cookies"] = {}
        elif not isinstance(cookies, dict):
            raise BackupValidationError(f"Invalid cookies object at accounts.json[{idx}]")
        cookies_exp = item.get("cookies_exp")
        if cookies_exp is None:
            item["cookies_exp"] = {}
        elif not isinstance(cookies_exp, dict):
            raise BackupValidationError(f"Invalid cookies_exp object at accounts.json[{idx}]")
        if "enabled" not in item:
            item["enabled"] = True
        if "created_at" not in item or not isinstance(item.get("created_at"), (int, float)):
            item["created_at"] = now
        out.append(item)
    return out


def parse_backup_bytes(
    raw: bytes,
    password: str = "",
    *,
    current_app_version: str = "",
    runtime_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    known_runtime_fields: frozenset[str] | set[str] | None = None,
    queue_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    known_queue_fields: frozenset[str] | set[str] | None = None,
    proxy_settings_validator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[BackupPayload, bool]:
    if not raw:
        raise BackupValidationError("Uploaded backup file is empty")
    if len(raw) > MAX_BACKUP_BYTES:
        raise BackupValidationError("Backup file exceeds 50 MB size limit")

    was_encrypted = is_encrypted_backup(raw)
    zip_bytes = decrypt_backup(raw, password) if was_encrypted else raw
    entries = _read_zip_entries_safely(zip_bytes)

    if "manifest.json" not in entries:
        raise BackupValidationError("Backup archive is missing manifest.json")
    manifest = _parse_json_entry(entries, "manifest.json", dict, {})
    if manifest.get("format") != BACKUP_FORMAT:
        raise BackupValidationError("Unsupported backup format")

    raw_schema = manifest.get("schema_version")
    if isinstance(raw_schema, bool) or not isinstance(raw_schema, int):
        raise BackupValidationError("Invalid backup schema_version in manifest.json")
    if raw_schema > SCHEMA_VERSION:
        app_hint = str(manifest.get("app_version") or "").strip()
        ver_note = f" (app {app_hint})" if app_hint else ""
        raise BackupValidationError(
            f"Backup schema v{raw_schema}{ver_note} requires a newer Muse2API version "
            f"(this version supports up to v{SCHEMA_VERSION}). Please upgrade before restoring."
        )
    if raw_schema < MIN_SUPPORTED_SCHEMA_VERSION:
        raise BackupValidationError(
            f"Backup schema v{raw_schema} is no longer supported (minimum v{MIN_SUPPORTED_SCHEMA_VERSION})"
        )

    integrity_verified = _verify_manifest_checksums(entries, manifest)

    accounts = _validate_record_list(
        _parse_json_entry(entries, "accounts.json", list, []),
        "accounts.json",
    )
    proxies = _validate_record_list(
        _parse_json_entry(entries, "proxies.json", list, []),
        "proxies.json",
    )
    proxy_settings_raw = _parse_json_entry(entries, "proxy-settings.json", dict, {})
    vpn_accounts = _validate_record_list(
        _parse_json_entry(entries, "vpn-accounts.json", list, []),
        "vpn-accounts.json",
    )
    runtime_settings_raw = _parse_json_entry(entries, "runtime-settings.json", dict, {})
    queue_settings_raw = _parse_json_entry(entries, "generation-queue.json", dict, {})
    tunnel_config = _parse_json_entry(entries, "tunnel.json", dict, {})

    wireguard_files: dict[str, str] = {}
    tunnel_cf_files: dict[str, bytes] = {}
    unknown_files: list[str] = []
    for name, content in entries.items():
        if name in KNOWN_ARCHIVE_FILES:
            continue
        if name.startswith("wireguard/"):
            base = name[len("wireguard/"):]
            if not SAFE_WG_NAME_RE.fullmatch(base):
                raise BackupValidationError(f"Invalid WireGuard config filename: {base}")
            try:
                wireguard_files[base] = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise BackupValidationError(f"Invalid UTF-8 in wireguard/{base}") from exc
        elif name.startswith("tunnel-cf/"):
            base = name[len("tunnel-cf/"):]
            if base not in ALLOWED_CF_FILES:
                raise BackupValidationError(f"Unexpected file in tunnel-cf/: {base}")
            tunnel_cf_files[base] = content
        else:
            unknown_files.append(name)

    # Sequential schema migration pipeline for older supported backups.
    bundle: dict[str, Any] = {
        "accounts": accounts,
        "proxies": proxies,
        "proxy_settings": proxy_settings_raw,
        "wireguard_files": wireguard_files,
        "vpn_accounts": vpn_accounts,
        "runtime_settings": runtime_settings_raw,
        "queue_settings": queue_settings_raw,
        "tunnel_config": tunnel_config,
        "tunnel_cf_files": tunnel_cf_files,
    }
    compat_warnings: list[str] = []
    migrated_from: int | None = None
    cur_schema = raw_schema
    if cur_schema < SCHEMA_VERSION:
        migrated_from = raw_schema
        while cur_schema < SCHEMA_VERSION:
            migrator = SCHEMA_MIGRATIONS.get(cur_schema)
            if migrator is None:
                raise BackupValidationError(
                    f"No migration path available from backup schema v{cur_schema} to v{cur_schema + 1}"
                )
            notes = migrator(bundle)
            if notes:
                compat_warnings.extend(str(n) for n in notes)
            cur_schema += 1

    accounts = _normalize_accounts_for_compat(
        _validate_record_list(bundle["accounts"], "accounts.json")
    )
    proxies = _validate_record_list(bundle["proxies"], "proxies.json")
    vpn_accounts = _validate_record_list(bundle["vpn_accounts"], "vpn-accounts.json")
    wireguard_files = bundle["wireguard_files"]
    tunnel_cf_files = bundle["tunnel_cf_files"]
    tunnel_config = bundle["tunnel_config"]
    if not isinstance(tunnel_config, dict):
        raise BackupValidationError("Invalid tunnel.json after migration")

    # Referential integrity: every WireGuard proxy entry must have its matching .wg.conf file.
    for entry in proxies:
        if entry.get("kind") == "wireguard":
            expected_wg = f"{entry['id']}.wg.conf"
            if expected_wg not in wireguard_files:
                raise BackupValidationError(
                    f"Missing WireGuard config file for proxy '{entry['id']}'"
                )

    skipped_fields: list[str] = []

    proxy_settings_in = bundle["proxy_settings"]
    if not isinstance(proxy_settings_in, dict):
        raise BackupValidationError("Unexpected data type in proxy-settings.json")
    unknown_px_keys = sorted(set(proxy_settings_in.keys()) - KNOWN_PROXY_SETTINGS_KEYS)
    if unknown_px_keys:
        skipped_fields.extend(f"proxy-settings.{k}" for k in unknown_px_keys)
    proxy_settings = {k: v for k, v in proxy_settings_in.items() if k in KNOWN_PROXY_SETTINGS_KEYS}
    if proxy_settings_validator is not None:
        try:
            proxy_settings = proxy_settings_validator(proxy_settings)
        except Exception as exc:
            raise BackupValidationError(f"Invalid proxy-settings.json: {exc}") from exc

    runtime_in = bundle["runtime_settings"]
    if not isinstance(runtime_in, dict):
        raise BackupValidationError("Unexpected data type in runtime-settings.json")
    if known_runtime_fields is not None:
        unknown_rt = sorted(set(runtime_in.keys()) - set(known_runtime_fields))
        if unknown_rt:
            skipped_fields.extend(f"runtime-settings.{k}" for k in unknown_rt)
        runtime_in = {k: v for k, v in runtime_in.items() if k in known_runtime_fields}
    runtime_settings = runtime_in
    if runtime_validator is not None:
        try:
            runtime_settings = runtime_validator(runtime_settings)
        except Exception as exc:
            raise BackupValidationError(f"Invalid runtime-settings.json: {exc}") from exc

    queue_in = bundle["queue_settings"]
    if not isinstance(queue_in, dict):
        raise BackupValidationError("Unexpected data type in generation-queue.json")
    if known_queue_fields is not None:
        unknown_q = sorted(set(queue_in.keys()) - set(known_queue_fields))
        if unknown_q:
            skipped_fields.extend(f"generation-queue.{k}" for k in unknown_q)
        queue_in = {k: v for k, v in queue_in.items() if k in known_queue_fields}
    queue_settings = queue_in
    if queue_settings and queue_validator is not None:
        try:
            queue_settings = queue_validator(queue_settings)
        except Exception as exc:
            raise BackupValidationError(f"Invalid generation-queue.json: {exc}") from exc

    backup_app_ver = str(manifest.get("app_version") or "").strip()
    cur_app_ver = str(current_app_version or "").strip()
    backup_sv = parse_semver(backup_app_ver)
    cur_sv = parse_semver(cur_app_ver)
    newer_app = bool(backup_sv and cur_sv and backup_sv > cur_sv)
    if newer_app:
        compat_warnings.append(
            f"Backup was created by a newer app version ({backup_app_ver} vs current {cur_app_ver}); "
            "newer fields not supported by this version will be skipped"
        )
    if skipped_fields:
        compat_warnings.append(
            f"Skipped {len(skipped_fields)} unsupported setting field(s): {', '.join(skipped_fields[:5])}"
        )
    if unknown_files:
        compat_warnings.append(
            f"Ignored {len(unknown_files)} unrecognized archive file(s): {', '.join(sorted(unknown_files)[:5])}"
        )

    status = "compatible"
    if newer_app or skipped_fields or unknown_files:
        status = "warning"
    elif migrated_from is not None:
        status = "migrated"

    compatibility = {
        "status": status,
        "backup_schema_version": raw_schema,
        "current_schema_version": SCHEMA_VERSION,
        "migrated_from": migrated_from,
        "backup_app_version": backup_app_ver,
        "current_app_version": cur_app_ver,
        "integrity_verified": integrity_verified,
        "skipped_fields": skipped_fields,
        "unknown_files": sorted(unknown_files),
        "warnings": compat_warnings,
    }

    payload = BackupPayload(
        manifest=manifest,
        accounts=accounts,
        proxies=proxies,
        proxy_settings=proxy_settings,
        wireguard_files=wireguard_files,
        vpn_accounts=vpn_accounts,
        runtime_settings=runtime_settings,
        queue_settings=queue_settings,
        tunnel_config=tunnel_config,
        tunnel_cf_files=tunnel_cf_files,
        compatibility=compatibility,
    )
    return payload, was_encrypted


def backups_dir_for(data_dir: str) -> str:
    return os.path.join(data_dir, "backups")


def save_safety_backup(data_dir: str, zip_bytes: bytes, *, keep: int = SAFETY_BACKUP_KEEP) -> str:
    bdir = backups_dir_for(data_dir)
    os.makedirs(bdir, exist_ok=True)
    try:
        os.chmod(bdir, 0o700)
    except OSError:
        pass

    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    name = f"pre-restore-{stamp}.zip"
    target = os.path.join(bdir, name)
    idx = 1
    while os.path.exists(target):
        name = f"pre-restore-{stamp}-{idx}.zip"
        target = os.path.join(bdir, name)
        idx += 1

    fd, tmp = tempfile.mkstemp(prefix=".pre-restore-", dir=bdir)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(zip_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass

    _prune_safety_backups(bdir, keep=keep)
    return name


def _prune_safety_backups(bdir: str, *, keep: int = SAFETY_BACKUP_KEEP) -> None:
    if keep < 1 or not os.path.isdir(bdir):
        return
    rows: list[tuple[float, str]] = []
    for entry in os.listdir(bdir):
        if not SAFETY_NAME_RE.fullmatch(entry):
            continue
        full = os.path.join(bdir, entry)
        if not os.path.isfile(full):
            continue
        try:
            rows.append((os.path.getmtime(full), full))
        except OSError:
            continue
    rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    for _, stale in rows[keep:]:
        try:
            os.unlink(stale)
        except OSError:
            pass


def list_safety_backups(data_dir: str) -> list[dict[str, Any]]:
    bdir = backups_dir_for(data_dir)
    if not os.path.isdir(bdir):
        return []
    rows: list[dict[str, Any]] = []
    for entry in os.listdir(bdir):
        if not SAFETY_NAME_RE.fullmatch(entry):
            continue
        full = os.path.join(bdir, entry)
        if not os.path.isfile(full):
            continue
        try:
            st = os.stat(full)
        except OSError:
            continue
        rows.append(
            {
                "name": entry,
                "size": int(st.st_size),
                "created_at": int(st.st_mtime),
            }
        )
    rows.sort(key=lambda r: (r["created_at"], r["name"]), reverse=True)
    return rows


def resolve_safety_backup_path(data_dir: str, name: str) -> str:
    clean = str(name or "").strip()
    if not SAFETY_NAME_RE.fullmatch(clean):
        raise BackupValidationError("Invalid safety backup filename")
    bdir = os.path.abspath(backups_dir_for(data_dir))
    full = os.path.abspath(os.path.join(bdir, clean))
    if os.path.dirname(full) != bdir:
        raise BackupValidationError("Invalid safety backup filename")
    return full

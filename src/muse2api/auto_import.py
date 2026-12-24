"""Batch account auto-import (email|pass|2fa) built on GuidedLoginManager.

Credentials (password, TOTP secret, proxy password) stay strictly in memory for
the active row and are cleared immediately on completion, skip, or failure.
Anti-bot checks and CAPTCHAs are detected read-only and paused for manual
completion via the existing Guided Login browser viewer.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import struct
import time
from typing import Any, Awaitable, Callable
import uuid

from muse2api.guided_login import CDPPageBridge, GuidedLoginManager, MUSE_LOGIN_URL
from muse2api.proxy import MAX_ACCOUNTS_PER_PROXY, normalize_server, proxy_capacity_error, public_proxy, split_proxy_url
from muse2api.proxy_pool import is_proxy_quality_eligible

log = logging.getLogger("muse2api.auto_import")

DEFAULT_DEMO_LINE = "demo.user@example.com|DemoPass123!|JBSWY3DPEHPK3PXP"
MAX_IMPORT_ROWS = 200
MAX_RETAINED_JOBS = 10
MAX_ERROR_SCREENSHOTS = 50
MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024
_SAFE_SHOT_RE = re.compile(r"^[0-9]+_[a-f0-9]+_r[0-9]{3}_[a-z0-9_-]+\.jpg$")

# Selector registry with explicit verification provenance.
# All 5 steps below were verified live on https://muse.ai/ on 2026-12-16:
#   1. email_input + submit ("Continue")
#   2. Email OTP prompt -> button "Use password instead" (use_password_labels)
#   3. password_input ("Password") + submit ("Next")
#   4. two_factor_radio (name="two-factor-method", pick "authenticator") + submit ("Next")
#   5. totp_input ("Confirmation code") + submit ("Next")
LOGIN_SELECTORS: dict[str, Any] = {
    "provenance": {
        "verified_date": "2026-12-16",
        "verified_origin": "https://muse.ai/",
        "verified_steps": [
            "email_input",
            "use_password_button",
            "password_input",
            "two_factor_method_radio",
            "totp_input",
            "submit_button",
        ],
        "unverified_steps": [],
    },
    "email_input": (
        'input[aria-label="Mobile number or email"]',
        'input[placeholder="Mobile number or email"]',
        'input[type="email"]',
        'input[name="email"]',
        'input[autocomplete="username"]',
    ),
    "use_password_labels": (
        "use password instead",
        "log in with password",
        "sign in with password",
        "dùng mật khẩu thay thế",
        "đăng nhập bằng mật khẩu",
    ),
    "password_input": (
        'input[type="password"][aria-label="Password"]',
        'input[type="password"][autocomplete="current-password"]',
        'input[type="password"]',
        'input[name="pass"]',
        'input[name="password"]',
    ),
    "two_factor_radio": 'input[type="radio"][name="two-factor-method"]',
    "two_factor_auth_keywords": (
        "authenticator",
        "authentication app",
        "ứng dụng xác thực",
    ),
    "totp_input": (
        'input[aria-label="Confirmation code"]',
        'input[placeholder="Confirmation code"]',
        'input[autocomplete="one-time-code"]',
        'input[name="approvals_code"]',
        'input[name="totpPin"]',
        'input[name="code"]',
        'input[inputmode="numeric"][maxlength="6"]',
    ),
    # Step 2 email OTP input shares autocomplete="one-time-code"; ignore it for TOTP.
    "email_otp_aria_labels": (
        "6-digit security code",
    ),
    "submit_button": (
        'button[type="submit"]',
        'input[type="submit"]',
        'div[role="button"]',
        'button',
    ),
    "submit_labels": (
        "continue",
        "next",
        "log in",
        "login",
        "sign in",
        "submit",
        "verify",
        "confirm",
        "tiếp tục",
        "đăng nhập",
        "xác minh",
        "xác nhận",
        "继续",
        "登录",
    ),
    # Read-only challenge detection. Matching any marker pauses autofill for manual action.
    "challenge_selectors": (
        'iframe[src*="recaptcha"]',
        'iframe[src*="hcaptcha"]',
        'iframe[src*="challenges.cloudflare.com"]',
        'iframe[src*="arkoselabs"]',
        'iframe[src*="funcaptcha"]',
        'div.g-recaptcha',
        'div.h-captcha',
        'div.cf-turnstile',
        '#captcha',
        '[data-testid*="captcha"]',
    ),
    "challenge_text_patterns": (
        "verify you are human",
        "verify you're human",
        "confirm you're human",
        "confirm you are human",
        "i'm not a robot",
        "i am not a robot",
        "security check",
        "complete the captcha",
        "enter the characters",
        "enter your code to sign up",
        "check your email",
        "we sent a code to your email",
        "we sent a code to your phone",
        "enter the code we sent",
        "enter the 6-digit code we sent",
        "approve from another device",
        "try another way",
        "unusual activity",
        "checkpoint",
        "xác minh bạn không phải là robot",
        "kiểm tra bảo mật",
        "kiểm tra email",
    ),
    "error_text_patterns": (
        "incorrect password",
        "wrong password",
        "password you entered is incorrect",
        "invalid code",
        "incorrect code",
        "code is invalid",
        "code has expired",
        "account has been locked",
        "account suspended",
        "too many attempts",
        "couldn't find an account",
        "mật khẩu không đúng",
        "mã không hợp lệ",
        "quá nhiều lần thử",
    ),
}

_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_PHONE_RE = re.compile(r"^\+?[0-9]{7,18}$")
_PROXY_SCHEMES = ("http://", "socks5://", "socks5h://")


@dataclass
class ParsedCredential:
    line: int
    email: str
    password: str
    totp_secret: str = ""
    proxy: dict[str, str] | None = None

    @property
    def has_2fa(self) -> bool:
        return bool(self.totp_secret)

    def wipe(self) -> None:
        self.password = ""
        self.totp_secret = ""
        if self.proxy is not None:
            self.proxy["password"] = ""
            self.proxy = None


def normalize_totp_secret(raw: str) -> bytes:
    """Validate and decode a Base32 TOTP secret (spaces and hyphens allowed)."""
    cleaned = re.sub(r"[\s-]+", "", str(raw or "")).upper()
    if not cleaned:
        raise ValueError("2FA secret is empty")
    pad = (-len(cleaned)) % 8
    try:
        key = base64.b32decode(cleaned + ("=" * pad), casefold=False)
    except (binascii.Error, ValueError):
        raise ValueError("2FA secret is not valid Base32") from None
    if not 10 <= len(key) <= 128:
        raise ValueError("2FA secret length is invalid")
    return key


def generate_totp(
    secret: str,
    *,
    for_time: float | None = None,
    step: int = 30,
    digits: int = 6,
) -> tuple[str, int]:
    """Compute an RFC 6238 HMAC-SHA1 TOTP code and remaining seconds in the window."""
    if step <= 0 or not 4 <= digits <= 10:
        raise ValueError("Invalid TOTP parameters")
    key = normalize_totp_secret(secret)
    now = int(time.time() if for_time is None else for_time)
    if now < 0:
        raise ValueError("Timestamp must be non-negative")
    counter = now // step
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    code = str(binary % (10 ** digits)).zfill(digits)
    remaining = step - (now % step)
    return code, remaining


def parse_credential_proxy(raw: str) -> dict[str, str]:
    """Parse an inline proxy URL using the shared proxy helpers."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("Proxy URL is empty")
    norm = split_proxy_url({"server": text})
    server = normalize_server(str(norm.get("server") or ""))
    return {
        "server": server,
        "username": str(norm.get("username") or ""),
        "password": str(norm.get("password") or ""),
    }


def _valid_identifier(value: str) -> bool:
    if not value or any(ord(c) < 32 or c.isspace() for c in value):
        return False
    return bool(_EMAIL_RE.match(value) or _PHONE_RE.match(value))


def _email_hint(parts: list[str]) -> str:
    head = (parts[0] if parts else "").strip()
    if _valid_identifier(head):
        return head
    return f"prefix({len(head)} chars)" if head else ""


def parse_import_lines(
    text: str,
    *,
    max_rows: int = MAX_IMPORT_ROWS,
) -> tuple[list[ParsedCredential], list[dict[str, Any]]]:
    """Parse `email|pass[|2fa[|proxy]]` lines without echoing secrets in errors."""
    items: list[ParsedCredential] = []
    errors: list[dict[str, Any]] = []
    seen_emails: set[str] = set()

    for line_no, raw in enumerate((text or "").splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if len(items) >= max_rows:
            errors.append({
                "line": line_no,
                "email": "",
                "error": f"Maximum {max_rows} accounts per import",
            })
            break

        parts = raw.rstrip("\r\n").split("|")
        if len(parts) >= 4 and "hatch_sess=" in "|".join(parts[3:]):
            parts = parts[:3]
        if len(parts) < 2 or len(parts) > 4:
            errors.append({
                "line": line_no,
                "email": _email_hint(parts),
                "error": "Expected format: email|pass|2fa (optional 4th column: proxy or cookies)",
            })
            continue

        email = parts[0].strip()
        password = parts[1].strip("\r\n")
        totp_raw = parts[2].strip() if len(parts) >= 3 else ""
        proxy_raw = parts[3].strip() if len(parts) >= 4 else ""

        if not proxy_raw and totp_raw.lower().startswith(_PROXY_SCHEMES):
            proxy_raw = totp_raw
            totp_raw = ""

        if not _valid_identifier(email):
            errors.append({
                "line": line_no,
                "email": _email_hint(parts),
                "error": "Invalid email or phone format",
            })
            continue

        key = email.lower()
        if key in seen_emails:
            errors.append({
                "line": line_no,
                "email": email,
                "error": "Duplicate email in batch",
            })
            continue

        if not password:
            errors.append({
                "line": line_no,
                "email": email,
                "error": "Password cannot be empty",
            })
            continue

        if totp_raw:
            try:
                normalize_totp_secret(totp_raw)
            except ValueError as exc:
                errors.append({
                    "line": line_no,
                    "email": email,
                    "error": str(exc),
                })
                continue

        proxy_cfg: dict[str, str] | None = None
        if proxy_raw:
            try:
                proxy_cfg = parse_credential_proxy(proxy_raw)
            except ValueError:
                errors.append({
                    "line": line_no,
                    "email": email,
                    "error": "Invalid proxy format (use http://, socks5://, or socks5h://)",
                })
                continue

        seen_emails.add(key)
        items.append(ParsedCredential(
            line=line_no,
            email=email,
            password=password,
            totp_secret=re.sub(r"[\s-]+", "", totp_raw).upper(),
            proxy=proxy_cfg,
        ))

    return items, errors


def find_existing_account_by_label(accounts: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    target = str(label or "").strip().lower()
    if not target:
        return None
    for acc in accounts or []:
        if str(acc.get("label") or "").strip().lower() == target:
            return acc
    return None


def _redact(text: str, secrets_list: list[str]) -> str:
    out = str(text or "")
    for sec in secrets_list:
        if sec and len(sec) >= 3:
            out = out.replace(sec, "***")
    return out


_PROBE_JS_TEMPLATE = """(() => {
  const cfg = __CFG__;
  const isVisible = (el) => {
    if (!el) return false;
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') <= 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 4 && r.height > 4;
  };
  const pickInput = (sels, skipArias) => {
    for (const s of sels) {
      let nodes;
      try { nodes = document.querySelectorAll(s); } catch (_) { continue; }
      for (const el of nodes) {
        if (!el.disabled && !el.readOnly && isVisible(el)) {
          const aria = String(el.getAttribute('aria-label') || '').trim().toLowerCase();
          if (skipArias && aria && skipArias.includes(aria)) continue;
          return { selector: s, tag: el.tagName, hasValue: Boolean(el.value) };
        }
      }
    }
    return null;
  };
  const pickButtonByLabels = (labels) => {
    for (const el of document.querySelectorAll('button, a, div[role="button"]')) {
      if (!isVisible(el)) continue;
      const txt = String(el.innerText || el.textContent || '').trim().toLowerCase().replace(/\\s+/g, ' ');
      if (txt && labels.some(lb => txt === lb || txt.includes(lb))) {
        const r = el.getBoundingClientRect();
        return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), text: txt };
      }
    }
    return null;
  };
  const pickAuthRadio = () => {
    const radios = [...document.querySelectorAll(cfg.two_factor_radio)].filter(isVisible);
    if (!radios.length) return null;
    const match = radios.find(el => {
      const box = el.closest('label') || (el.parentElement && el.parentElement.parentElement) || el.parentElement;
      const txt = String((box && box.innerText) || '').toLowerCase();
      return cfg.two_factor_auth_keywords.some(kw => txt.includes(kw));
    });
    if (!match) return { found: false, count: radios.length };
    const r = match.getBoundingClientRect();
    return { found: true, checked: Boolean(match.checked), x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
  };
  const pickSubmit = () => {
    const labels = cfg.submit_labels;
    for (const s of cfg.submit_button) {
      let nodes;
      try { nodes = document.querySelectorAll(s); } catch (_) { continue; }
      for (const el of nodes) {
        if (!isVisible(el)) continue;
        const txt = String(el.innerText || el.textContent || el.value || '').trim().toLowerCase().replace(/\\s+/g, ' ');
        const isSubmitType = (el.getAttribute('type') || '').toLowerCase() === 'submit';
        if (isSubmitType || (txt && labels.some(lb => txt === lb || txt.startsWith(lb + ' ')))) {
          const r = el.getBoundingClientRect();
          const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true');
          return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), disabled, text: txt };
        }
      }
    }
    return null;
  };
  const usePassword = pickButtonByLabels(cfg.use_password_labels);
  const authRadio = pickAuthRadio();
  let challenge = null;
  for (const s of cfg.challenge_selectors) {
    let nodes;
    try { nodes = document.querySelectorAll(s); } catch (_) { continue; }
    for (const el of nodes) {
      if (isVisible(el)) { challenge = s; break; }
    }
    if (challenge) break;
  }
  const bodyText = String((document.body && document.body.innerText) || '').toLowerCase();
  const emailOtpOnly = new Set(['check your email', 'we sent a code to your email', 'enter the code we sent', 'enter the 6-digit code we sent']);
  if (!challenge && bodyText) {
    for (const pat of cfg.challenge_text_patterns) {
      if (usePassword && emailOtpOnly.has(pat)) continue;
      if (bodyText.includes(pat)) { challenge = pat; break; }
    }
  }
  let errorText = null;
  if (bodyText) {
    for (const pat of cfg.error_text_patterns) {
      if (bodyText.includes(pat)) { errorText = pat; break; }
    }
  }
  return {
    readyState: document.readyState,
    url: location.href,
    challenge,
    errorText,
    usePassword,
    authRadio,
    email: pickInput(cfg.email_input, null),
    password: pickInput(cfg.password_input, null),
    totp: usePassword ? null : pickInput(cfg.totp_input, cfg.email_otp_aria_labels),
    submit: pickSubmit(),
  };
})()"""

_PROBE_JS = _PROBE_JS_TEMPLATE.replace(
    "__CFG__",
    json.dumps({
        "email_input": list(LOGIN_SELECTORS["email_input"]),
        "use_password_labels": list(LOGIN_SELECTORS["use_password_labels"]),
        "password_input": list(LOGIN_SELECTORS["password_input"]),
        "two_factor_radio": LOGIN_SELECTORS["two_factor_radio"],
        "two_factor_auth_keywords": list(LOGIN_SELECTORS["two_factor_auth_keywords"]),
        "totp_input": list(LOGIN_SELECTORS["totp_input"]),
        "email_otp_aria_labels": list(LOGIN_SELECTORS["email_otp_aria_labels"]),
        "submit_button": list(LOGIN_SELECTORS["submit_button"]),
        "submit_labels": list(LOGIN_SELECTORS["submit_labels"]),
        "challenge_selectors": list(LOGIN_SELECTORS["challenge_selectors"]),
        "challenge_text_patterns": list(LOGIN_SELECTORS["challenge_text_patterns"]),
        "error_text_patterns": list(LOGIN_SELECTORS["error_text_patterns"]),
    }, ensure_ascii=False),
)


async def _paste_into(bridge: CDPPageBridge, selectors: tuple[str, ...], value: str) -> bool:
    """Focus the first visible matching input and paste text atomically via CDP Input.insertText."""
    sel_json = json.dumps(list(selectors))
    expr = f"""(() => {{
      const sels = {sel_json};
      for (const s of sels) {{
        let nodes;
        try {{ nodes = document.querySelectorAll(s); }} catch (_) {{ continue; }}
        for (const el of nodes) {{
          const st = getComputedStyle(el);
          const r = el.getBoundingClientRect();
          if (el.disabled || el.readOnly || st.display === 'none' || st.visibility === 'hidden'
              || parseFloat(st.opacity || '1') <= 0 || r.width <= 4 || r.height <= 4) continue;
          el.scrollIntoView({{block: 'center', behavior: 'instant'}});
          el.focus();
          if (typeof el.select === 'function') el.select();
          const rect = el.getBoundingClientRect();
          return {{x: Math.round(rect.left + rect.width / 2), y: Math.round(rect.top + rect.height / 2), hadValue: Boolean(el.value)}};
        }}
      }}
      return null;
    }})()"""
    res = await bridge.call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
    info = (res.get("result") or {}).get("value")
    if not isinstance(info, dict):
        return False
    x, y = int(info["x"]), int(info["y"])
    await bridge.call("Input.dispatchMouseEvent", {
        "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1,
    })
    await bridge.call("Input.dispatchMouseEvent", {
        "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1,
    })
    if info.get("hadValue"):
        await bridge.call("Runtime.evaluate", {
            "expression": "document.activeElement && document.activeElement.select && document.activeElement.select()",
        })
        await bridge.call("Input.dispatchKeyEvent", {
            "type": "rawKeyDown", "key": "Backspace", "code": "Backspace",
            "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8,
        })
        await bridge.call("Input.dispatchKeyEvent", {
            "type": "keyUp", "key": "Backspace", "code": "Backspace",
            "windowsVirtualKeyCode": 8, "nativeVirtualKeyCode": 8,
        })
    await bridge.call("Input.insertText", {"text": value})
    return True


_FRESH_SUBMIT_JS = """(() => {
  const sels = __SELS__;
  const labels = __LABELS__;
  for (const s of sels) {
    let nodes;
    try { nodes = document.querySelectorAll(s); } catch (_) { continue; }
    for (const el of nodes) {
      const st = getComputedStyle(el);
      const r0 = el.getBoundingClientRect();
      if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') <= 0
          || r0.width <= 4 || r0.height <= 4) continue;
      const txt = String(el.innerText || el.textContent || el.value || '').trim().toLowerCase().replace(/\\s+/g, ' ');
      const isSubmitType = (el.getAttribute('type') || '').toLowerCase() === 'submit';
      if (isSubmitType || (txt && labels.some(lb => txt === lb || txt.startsWith(lb + ' ')))) {
        el.scrollIntoView({block: 'center', behavior: 'instant'});
        const r = el.getBoundingClientRect();
        const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true');
        return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2), disabled};
      }
    }
  }
  return null;
})()""".replace("__SELS__", json.dumps(list(LOGIN_SELECTORS["submit_button"]), ensure_ascii=False)).replace(
    "__LABELS__", json.dumps(list(LOGIN_SELECTORS["submit_labels"]), ensure_ascii=False)
)


async def _submit_form(bridge: CDPPageBridge, _submit_info: dict[str, Any] | None = None) -> bool:
    """Re-measure the submit button after any paste scroll and click it, or press Enter."""
    res = await bridge.call("Runtime.evaluate", {"expression": _FRESH_SUBMIT_JS, "returnByValue": True})
    fresh = (res.get("result") or {}).get("value")
    if isinstance(fresh, dict):
        if fresh.get("disabled"):
            return False
        x, y = int(fresh["x"]), int(fresh["y"])
        await bridge.call("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1,
        })
        await bridge.call("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1,
        })
        return True
    await bridge.call("Input.dispatchKeyEvent", {
        "type": "rawKeyDown", "key": "Enter", "code": "Enter",
        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
    })
    await bridge.call("Input.dispatchKeyEvent", {
        "type": "keyUp", "key": "Enter", "code": "Enter",
        "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13,
    })
    return True


async def _capture_jpeg(bridge: CDPPageBridge | None, fallback_b64: str = "") -> bytes | None:
    """Capture the active tab as JPEG bytes via CDP, falling back to latest screencast frame."""
    b64_data = ""
    if bridge is not None:
        try:
            res = await bridge.call(
                "Page.captureScreenshot",
                {"format": "jpeg", "quality": 70},
                timeout=6.0,
            )
            if isinstance(res, dict) and isinstance(res.get("data"), str):
                b64_data = res["data"]
        except Exception:  # noqa: BLE001
            b64_data = ""
        if not b64_data and isinstance(bridge.latest_frame, dict):
            b64_data = str(bridge.latest_frame.get("data") or "")
    if not b64_data and fallback_b64:
        b64_data = fallback_b64
    if not b64_data:
        return None
    try:
        raw = base64.b64decode(b64_data, validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(raw) > MAX_SCREENSHOT_BYTES or not raw.startswith(b"\xff\xd8"):
        return None
    return raw


def save_error_screenshot(
    shot_dir: str,
    job_id: str,
    row_index: int,
    stage: str,
    jpg_bytes: bytes,
    *,
    max_files: int = MAX_ERROR_SCREENSHOTS,
) -> tuple[str, str] | None:
    """Persist a JPEG error screenshot with 0600 permissions and prune oldest files."""
    if not shot_dir or not jpg_bytes or not jpg_bytes.startswith(b"\xff\xd8"):
        return None
    safe_job = re.sub(r"[^a-f0-9]", "", str(job_id or "").lower())[:24] or "job"
    safe_stage = re.sub(r"[^a-z0-9_-]", "", str(stage or "").lower())[:24] or "err"
    filename = f"{int(time.time())}_{safe_job}_r{int(row_index) + 1:03d}_{safe_stage}.jpg"
    if not _SAFE_SHOT_RE.match(filename):
        return None
    try:
        os.makedirs(shot_dir, mode=0o700, exist_ok=True)
        full_path = os.path.join(shot_dir, filename)
        fd = os.open(full_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(jpg_bytes)
        entries = sorted(
            Path(shot_dir).glob("*.jpg"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in entries[max(1, int(max_files)):]:
            stale.unlink(missing_ok=True)
        return filename, full_path
    except OSError:
        return None


@dataclass
class AutofillController:
    cred: ParsedCredential
    on_status: Callable[[str, str, str], None]
    on_screenshot: Callable[[str, bytes], None] | None = None
    action_cooldown: float = 1.6
    stall_seconds: float = 30.0
    email_submitted: bool = False
    switched_to_password: bool = False
    password_submitted: bool = False
    two_factor_chosen: bool = False
    totp_submitted: bool = False
    paused_reason: str = ""
    last_action_at: float = 0.0
    stalled_since: float = 0.0
    last_frame_b64: str = ""

    def resume(self) -> None:
        self.paused_reason = ""
        self.stalled_since = 0.0
        self.last_action_at = 0.0
        self.on_status("logging_in", "resumed", "Resumed autofill, checking page...")

    async def _pause(self, bridge: CDPPageBridge | None, stage: str, reason: str) -> None:
        self.paused_reason = reason
        if self.on_screenshot is not None:
            raw = await _capture_jpeg(bridge, self.last_frame_b64)
            if raw:
                self.on_screenshot(stage, raw)
        self.on_status("needs_human", stage, reason)

    async def tick(self, bridge: CDPPageBridge, _session: dict[str, Any]) -> None:
        if isinstance(bridge.latest_frame, dict) and bridge.latest_frame.get("data"):
            self.last_frame_b64 = str(bridge.latest_frame["data"])
        if self.paused_reason:
            return
        now = time.monotonic()
        if self.last_action_at and now - self.last_action_at < self.action_cooldown:
            return

        res = await bridge.call("Runtime.evaluate", {"expression": _PROBE_JS, "returnByValue": True})
        state = (res.get("result") or {}).get("value")
        # Wait for full load so slow proxies finish React hydration before clicking submit.
        if not isinstance(state, dict) or state.get("readyState") != "complete":
            return

        challenge = state.get("challenge")
        if challenge:
            if challenge == "enter your code to sign up":
                await self._pause(bridge, "not_registered", "Email is not registered on muse.ai, please skip")
                return
            await self._pause(bridge, "challenge", f"Human verification required ({challenge}), complete in browser")
            return

        error_text = state.get("errorText")
        if error_text and (self.email_submitted or self.password_submitted or self.totp_submitted):
            await self._pause(bridge, "page_error", f"Page error ({error_text}), paused")
            return

        submit_info = state.get("submit")

        use_pw = state.get("usePassword")
        if isinstance(use_pw, dict) and self.cred.password and not self.switched_to_password and not self.password_submitted:
            self.on_status("logging_in", "use_password", "Switching to password sign-in...")
            x, y = int(use_pw["x"]), int(use_pw["y"])
            await bridge.call("Input.dispatchMouseEvent", {
                "type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1,
            })
            await bridge.call("Input.dispatchMouseEvent", {
                "type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1,
            })
            self.switched_to_password = True
            self.last_action_at = time.monotonic()
            self.stalled_since = 0.0
            return

        auth_radio = state.get("authRadio")
        if isinstance(auth_radio, dict) and not self.two_factor_chosen:
            if not auth_radio.get("found"):
                await self._pause(bridge, "2fa_method", "Authenticator option not found, select it manually in browser")
                return
            self.on_status("logging_in", "2fa_method", "Selecting authenticator 2FA...")
            if not auth_radio.get("checked"):
                rx, ry = int(auth_radio["x"]), int(auth_radio["y"])
                await bridge.call("Input.dispatchMouseEvent", {
                    "type": "mousePressed", "x": rx, "y": ry, "button": "left", "clickCount": 1,
                })
                await bridge.call("Input.dispatchMouseEvent", {
                    "type": "mouseReleased", "x": rx, "y": ry, "button": "left", "clickCount": 1,
                })
                await asyncio.sleep(0.15)
            if await _submit_form(bridge, submit_info):
                self.two_factor_chosen = True
                self.last_action_at = time.monotonic()
                self.stalled_since = 0.0
            return

        if state.get("totp") and not self.totp_submitted:
            if not self.cred.totp_secret:
                await self._pause(bridge, "totp_missing", "2FA code required but no 2FA secret provided for this row")
                return
            code, remaining = generate_totp(self.cred.totp_secret)
            if remaining <= 2:
                self.on_status("logging_in", "totp_wait", "Waiting for next 2FA code window...")
                return
            self.on_status("logging_in", "totp", "Entering 2FA code...")
            if await _paste_into(bridge, LOGIN_SELECTORS["totp_input"], code):
                await asyncio.sleep(0.15)
                if await _submit_form(bridge, submit_info):
                    self.totp_submitted = True
                    self.last_action_at = time.monotonic()
                    self.stalled_since = 0.0
                    self.on_status("logging_in", "totp_sent", "2FA submitted, waiting for session cookies...")
            return

        if state.get("email") and state.get("password") and not self.email_submitted and not self.password_submitted:
            self.on_status("logging_in", "email_password", "Entering email and password...")
            if await _paste_into(bridge, LOGIN_SELECTORS["email_input"], self.cred.email):
                if await _paste_into(bridge, LOGIN_SELECTORS["password_input"], self.cred.password):
                    await asyncio.sleep(0.15)
                    if await _submit_form(bridge, submit_info):
                        self.email_submitted = True
                        self.password_submitted = True
                        self.last_action_at = time.monotonic()
                        self.stalled_since = 0.0
                        self.on_status("logging_in", "password_sent", "Password submitted, waiting for next step...")
            return

        if state.get("password") and not self.password_submitted:
            self.on_status("logging_in", "password", "Entering password...")
            if await _paste_into(bridge, LOGIN_SELECTORS["password_input"], self.cred.password):
                await asyncio.sleep(0.15)
                if await _submit_form(bridge, submit_info):
                    self.password_submitted = True
                    self.last_action_at = time.monotonic()
                    self.stalled_since = 0.0
                    self.on_status("logging_in", "password_sent", "Password submitted, waiting for next step...")
            return

        if state.get("email") and not self.email_submitted:
            self.on_status("logging_in", "email", "Entering email...")
            if await _paste_into(bridge, LOGIN_SELECTORS["email_input"], self.cred.email):
                await asyncio.sleep(0.15)
                if await _submit_form(bridge, submit_info):
                    self.email_submitted = True
                    self.last_action_at = time.monotonic()
                    self.stalled_since = 0.0
                    self.on_status("logging_in", "email_sent", "Email submitted, waiting for next step...")
            return

        if not self.stalled_since:
            self.stalled_since = now
            return
        if now - self.stalled_since >= self.stall_seconds:
            await self._pause(bridge, "unrecognized", "Could not recognize login step, complete manually or skip")


@dataclass
class _JobRuntime:
    job_id: str
    created_at: int
    options: dict[str, Any]
    creds: list[ParsedCredential]
    rows: list[dict[str, Any]]
    status: str = "running"
    finished_at: int | None = None
    cancelled: bool = False
    current_index: int | None = None
    current_session_id: str | None = None
    current_controller: AutofillController | None = None
    skip_index: int | None = None
    task: asyncio.Task | None = None
    error: str | None = None

    def wipe_all_secrets(self) -> None:
        for cred in self.creds:
            cred.wipe()

    def public_dict(self) -> dict[str, Any]:
        counts = {
            "total": len(self.rows),
            "pending": 0,
            "running": 0,
            "needs_human": 0,
            "succeeded": 0,
            "warning": 0,
            "failed": 0,
            "skipped": 0,
            "cancelled": 0,
        }
        for row in self.rows:
            st = row.get("status")
            if st in ("logging_in", "testing_http", "testing_browser"):
                counts["running"] += 1
            elif st in counts:
                counts[st] += 1
        return {
            "job_id": self.job_id,
            "status": self.status,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "current_index": self.current_index,
            "options": dict(self.options),
            "counts": counts,
            "rows": [dict(r) for r in self.rows],
            "error": self.error,
        }


class AutoImportManager:
    """Sequential in-memory queue for bulk credential login and post-import verification."""

    def __init__(self) -> None:
        self._jobs: dict[str, _JobRuntime] = {}
        self._order: list[str] = []

    def _active_job(self) -> _JobRuntime | None:
        for jid in reversed(self._order):
            job = self._jobs.get(jid)
            if job and job.status == "running":
                return job
        return None

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        return job.public_dict() if job else None

    def get_latest_job(self) -> dict[str, Any] | None:
        if not self._order:
            return None
        return self.get_job(self._order[-1])

    def get_screenshot_path(self, job_id: str, index: int, data_dir: str) -> str | None:
        job = self._jobs.get(job_id)
        if not job or not 0 <= int(index) < len(job.rows):
            return None
        filename = str(job.rows[int(index)].get("screenshot_file") or "")
        if not _SAFE_SHOT_RE.match(filename):
            return None
        shot_dir = Path(data_dir) / "auto_import_errors"
        candidate = (shot_dir / filename).resolve()
        if candidate.parent != shot_dir.resolve() or not candidate.is_file():
            return None
        return str(candidate)

    def _prune(self) -> None:
        while len(self._order) > MAX_RETAINED_JOBS:
            oldest = self._order[0]
            job = self._jobs.get(oldest)
            if job and job.status == "running":
                break
            self._order.pop(0)
            self._jobs.pop(oldest, None)

    async def start_job(
        self,
        *,
        creds: list[ParsedCredential],
        store: Any,
        proxy_pool: Any,
        guided_manager: GuidedLoginManager,
        http_test_fn: Callable[[str], Awaitable[dict[str, Any]]],
        browser_test_fn: Callable[[str], Awaitable[dict[str, Any]]],
        configured_chromium: str = "",
        upsert_by_label: bool = True,
        proxy_mode: str = "pool",
        allow_proxy_sharing: bool = True,
        run_http_test: bool = True,
        run_browser_test: bool = True,
        timeout: int = 300,
        start_url: str = MUSE_LOGIN_URL,
        site_host: str = "muse.ai",
        action_cooldown: float = 1.6,
        stall_seconds: float = 30.0,
    ) -> dict[str, Any]:
        if not creds:
            raise ValueError("No valid account lines found")
        if self._active_job() is not None:
            raise RuntimeError("An auto-import job is already running")
        caps = guided_manager.get_capabilities(configured_chromium)
        if not caps.get("available"):
            raise ValueError("Chrome/Chromium not found")

        job_id = uuid.uuid4().hex[:12]
        rows = [
            {
                "index": idx,
                "line": c.line,
                "email": c.email,
                "has_2fa": c.has_2fa,
                "status": "pending",
                "stage": "queued",
                "message": "Queued",
                "proxy": public_proxy(c.proxy),
                "proxy_source": "inline" if c.proxy else None,
                "account_id": None,
                "updated": False,
                "cookie_count": 0,
                "login_url": None,
                "session_id": None,
                "http_test": None,
                "browser_test": None,
                "screenshot_url": None,
                "screenshot_file": None,
                "error": None,
            }
            for idx, c in enumerate(creds)
        ]
        options = {
            "upsert_by_label": bool(upsert_by_label),
            "proxy_mode": "pool" if proxy_mode == "pool" else "default",
            "allow_proxy_sharing": bool(allow_proxy_sharing),
            "run_http_test": bool(run_http_test),
            "run_browser_test": bool(run_browser_test),
            "timeout": max(30, min(900, int(timeout))),
        }
        job = _JobRuntime(
            job_id=job_id,
            created_at=int(time.time()),
            options=options,
            creds=list(creds),
            rows=rows,
        )
        self._jobs[job_id] = job
        self._order.append(job_id)
        self._prune()
        job.task = asyncio.create_task(
            self._run_job(
                job=job,
                store=store,
                proxy_pool=proxy_pool,
                guided_manager=guided_manager,
                http_test_fn=http_test_fn,
                browser_test_fn=browser_test_fn,
                configured_chromium=configured_chromium,
                start_url=start_url,
                site_host=site_host,
                action_cooldown=action_cooldown,
                stall_seconds=stall_seconds,
            )
        )
        return job.public_dict()

    def resume_current(self, job_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if not job or job.status != "running":
            return None
        ctrl = job.current_controller
        if ctrl is not None:
            ctrl.resume()
        return job.public_dict()

    async def skip_current(self, job_id: str, guided_manager: GuidedLoginManager) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if not job or job.status != "running" or job.current_index is None:
            return None
        job.skip_index = job.current_index
        if job.current_session_id:
            await guided_manager.cancel_session(job.current_session_id)
        return job.public_dict()

    async def cancel_job(self, job_id: str, guided_manager: GuidedLoginManager) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if not job:
            return None
        job.cancelled = True
        if job.status == "running":
            job.status = "cancelled"
            job.finished_at = int(time.time())
        if job.current_session_id:
            await guided_manager.cancel_session(job.current_session_id)
        for row in job.rows:
            if row["status"] in ("pending", "logging_in", "needs_human"):
                row["status"] = "cancelled"
                row["message"] = "Cancelled"
                row["login_url"] = None
        job.wipe_all_secrets()
        if job.task and not job.task.done():
            job.task.cancel()
        return job.public_dict()

    async def wait_job(self, job_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if not job:
            return None
        if job.task is not None:
            try:
                await job.task
            except asyncio.CancelledError:
                pass
        return job.public_dict()

    @staticmethod
    def _resolve_proxy(
        cred: ParsedCredential,
        existing: dict[str, Any] | None,
        proxy_pool: Any,
        accounts: list[dict[str, Any]],
        proxy_mode: str,
        allow_sharing: bool,
    ) -> tuple[dict[str, str] | None, bool, str | None, str | None]:
        """Return (proxy_cfg, save_proxy, source_label, error_message)."""
        max_per_proxy = getattr(proxy_pool, "max_accounts_per_proxy", MAX_ACCOUNTS_PER_PROXY)
        if cred.proxy:
            pool_entry = (
                proxy_pool.find_by_server(str(cred.proxy.get("server") or ""))
                if hasattr(proxy_pool, "find_by_server")
                else None
            )
            if pool_entry is not None and not is_proxy_quality_eligible(pool_entry):
                return None, False, "inline", "Selected pool proxy failed IP quality check or is disabled"
            err = proxy_capacity_error(
                accounts,
                cred.proxy,
                exclude_account_id=str(existing["id"]) if existing else None,
                limit=max_per_proxy,
            )
            if err:
                return None, False, "inline", err
            return dict(cred.proxy), True, "inline", None
        existing_proxy = (existing or {}).get("proxy")
        if isinstance(existing_proxy, dict) and existing_proxy.get("server"):
            pool_entry = (
                proxy_pool.find_by_server(str(existing_proxy["server"]))
                if hasattr(proxy_pool, "find_by_server")
                else None
            )
            if pool_entry is None or is_proxy_quality_eligible(pool_entry):
                return dict(existing_proxy), False, "existing", None
            if proxy_mode != "pool":
                return None, False, None, "Selected pool proxy failed IP quality check or is disabled"
        if proxy_mode == "pool":
            picked = proxy_pool.pick_proxy(
                accounts,
                allow_sharing=allow_sharing,
                max_per_proxy=max_per_proxy,
            )
            if not picked:
                msg = (
                    f"All pool proxies are at capacity (max {max_per_proxy} accounts each)"
                    if allow_sharing
                    else "No free proxy slots, stopped"
                )
                return None, False, None, msg
            return dict(picked["config"]), True, f"pool:{picked['name']}", None
        return None, False, "default", None

    async def _run_job(
        self,
        *,
        job: _JobRuntime,
        store: Any,
        proxy_pool: Any,
        guided_manager: GuidedLoginManager,
        http_test_fn: Callable[[str], Awaitable[dict[str, Any]]],
        browser_test_fn: Callable[[str], Awaitable[dict[str, Any]]],
        configured_chromium: str,
        start_url: str,
        site_host: str,
        action_cooldown: float,
        stall_seconds: float,
    ) -> None:
        opts = job.options
        try:
            for idx, cred in enumerate(job.creds):
                row = job.rows[idx]
                if job.cancelled:
                    row["status"] = "cancelled"
                    row["message"] = "Cancelled"
                    cred.wipe()
                    continue

                job.current_index = idx
                job.skip_index = None
                job.current_session_id = None
                job.current_controller = None
                secrets_for_redact = [
                    cred.password,
                    cred.totp_secret,
                    (cred.proxy or {}).get("password", ""),
                ]

                try:
                    existing = (
                        find_existing_account_by_label(store.accounts, cred.email)
                        if opts["upsert_by_label"]
                        else None
                    )
                    target_aid = str(existing["id"]) if existing else ""
                    if existing:
                        row["account_id"] = target_aid

                    proxy_cfg, save_proxy, proxy_source, proxy_err = self._resolve_proxy(
                        cred=cred,
                        existing=existing,
                        proxy_pool=proxy_pool,
                        accounts=list(store.accounts),
                        proxy_mode=opts["proxy_mode"],
                        allow_sharing=opts["allow_proxy_sharing"],
                    )
                    if proxy_cfg and proxy_cfg.get("password"):
                        secrets_for_redact.append(proxy_cfg["password"])
                    row["proxy"] = public_proxy(proxy_cfg)
                    row["proxy_source"] = proxy_source
                    if proxy_err:
                        row["status"] = "failed"
                        row["stage"] = "proxy"
                        row["error"] = proxy_err
                        row["message"] = proxy_err
                        continue

                    row["status"] = "logging_in"
                    row["stage"] = "starting"
                    row["message"] = "Starting temporary browser..."

                    def _on_status(st: str, stage: str, msg: str, _row: dict = row) -> None:
                        if _row["status"] in ("skipped", "cancelled", "succeeded", "warning", "failed"):
                            return
                        _row["status"] = st
                        _row["stage"] = stage
                        _row["message"] = msg

                    shot_dir = os.path.join(store.cfg.data_dir, "auto_import_errors")

                    def _on_screenshot(stage: str, jpg_bytes: bytes, _row: dict = row, _idx: int = idx) -> None:
                        saved = save_error_screenshot(shot_dir, job.job_id, _idx, stage, jpg_bytes)
                        if saved:
                            fname, _ = saved
                            _row["screenshot_file"] = fname
                            _row["screenshot_url"] = f"/admin/auto-import/screenshot/{job.job_id}/{_idx}"

                    ctrl = AutofillController(
                        cred=cred,
                        on_status=_on_status,
                        on_screenshot=_on_screenshot,
                        action_cooldown=action_cooldown,
                        stall_seconds=stall_seconds,
                    )
                    job.current_controller = ctrl

                    session = await guided_manager.start_session(
                        store=store,
                        label=cred.email,
                        account_id=target_aid,
                        timeout=opts["timeout"],
                        headless=True,
                        configured_chromium=configured_chromium,
                        proxy=proxy_cfg,
                        save_proxy=save_proxy,
                        start_url=start_url,
                        site_host=site_host,
                        on_tick=ctrl.tick,
                        max_accounts_per_proxy=getattr(
                            proxy_pool, "max_accounts_per_proxy", MAX_ACCOUNTS_PER_PROXY
                        ),
                    )
                    sid = str(session["session_id"])
                    job.current_session_id = sid
                    row["session_id"] = sid
                    row["login_url"] = session.get("login_url")

                    final = await guided_manager.wait_session(sid) or {}
                    row["login_url"] = None

                    if job.cancelled:
                        row["status"] = "cancelled"
                        row["message"] = "Cancelled"
                        continue
                    if job.skip_index == idx:
                        row["status"] = "skipped"
                        row["stage"] = "skipped"
                        row["message"] = "Skipped"
                        continue
                    if final.get("status") != "succeeded":
                        if not row.get("screenshot_file") and ctrl.last_frame_b64:
                            raw = await _capture_jpeg(None, ctrl.last_frame_b64)
                            if raw:
                                _on_screenshot("login_failed", raw)
                        err = _redact(final.get("error") or final.get("message") or "Login did not complete", secrets_for_redact)
                        row["status"] = "failed"
                        row["stage"] = "login_failed"
                        row["error"] = err
                        row["message"] = err
                        continue

                    aid = str(final.get("account_id") or "")
                    row["account_id"] = aid
                    row["updated"] = bool(final.get("updated"))
                    row["cookie_count"] = int(final.get("cookie_count") or 0)
                    cred.wipe()

                    checks_ok = True
                    if opts["run_http_test"] and aid:
                        row["status"] = "testing_http"
                        row["stage"] = "http_test"
                        row["message"] = "Running HTTP session test..."
                        try:
                            http_res = await http_test_fn(aid)
                        except Exception as exc:  # noqa: BLE001
                            http_res = {"ok": False, "message": _redact(str(exc), secrets_for_redact)}
                        row["http_test"] = http_res
                        if not http_res.get("ok"):
                            checks_ok = False

                    if opts["run_browser_test"] and aid and not job.cancelled:
                        row["status"] = "testing_browser"
                        row["stage"] = "browser_test"
                        row["message"] = "Running browser and quota test..."
                        try:
                            br_res = await browser_test_fn(aid)
                        except Exception as exc:  # noqa: BLE001
                            br_res = {"ok": False, "message": _redact(str(exc), secrets_for_redact)}
                        row["browser_test"] = br_res
                        if not br_res.get("ok"):
                            checks_ok = False

                    if job.cancelled:
                        row["status"] = "cancelled"
                        row["message"] = "Cancelled"
                        continue

                    action_word = "Updated" if row["updated"] else "Imported"
                    if checks_ok:
                        row["status"] = "succeeded"
                        row["stage"] = "done"
                        row["message"] = f"{action_word} and verified" if (opts["run_http_test"] or opts["run_browser_test"]) else action_word
                    else:
                        row["status"] = "warning"
                        row["stage"] = "done_warn"
                        row["message"] = f"{action_word} with warnings"
                except asyncio.CancelledError:
                    row["status"] = "cancelled"
                    row["login_url"] = None
                    row["message"] = "Cancelled"
                    raise
                except Exception as exc:  # noqa: BLE001
                    err = _redact(str(exc) or type(exc).__name__, secrets_for_redact)
                    log.warning("[AUTO_IMPORT] Row %d (%s) failed: %s", idx, cred.email, err)
                    row["status"] = "failed"
                    row["login_url"] = None
                    row["error"] = err
                    row["message"] = err
                finally:
                    cred.wipe()
                    job.current_controller = None
                    job.current_session_id = None
                    job.current_index = None

            if not job.cancelled:
                job.status = "finished"
                job.finished_at = int(time.time())
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.finished_at = int(time.time())
            raise
        except Exception as exc:  # noqa: BLE001
            job.status = "failed"
            job.error = str(exc) or type(exc).__name__
            job.finished_at = int(time.time())
        finally:
            job.wipe_all_secrets()
            job.current_controller = None
            job.current_session_id = None
            job.current_index = None


auto_import_manager = AutoImportManager()

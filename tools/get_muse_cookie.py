#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trợ lý lấy Cookie muse2api —— Nhập cookie đăng nhập muse.ai vào pool tài khoản chỉ với 1 lệnh.

Tại sao cần script này?
    Cookie phiên quan trọng của muse.ai (hatch_sess / hatch_vml) có cờ httpOnly,
    nên document.cookie trong trang web không đọc được. Chỉ có thể đọc từ tầng dưới
    của trình duyệt (Chrome DevTools Protocol). hatch_gw là bộ đệm định tuyến có thể cấp lại.
    Do đó không thể dùng bookmarklet hay một dòng code trong Console, mà cần script điều khiển trình duyệt.

Cách hoạt động:
    1. Mở một cửa sổ Chrome với thư mục hồ sơ tạm tách biệt (không ảnh hưởng trình duyệt hàng ngày)
    2. Bạn đăng nhập muse.ai trong cửa sổ đó (tự nhập email/mật khẩu/OTP hoặc OAuth)
    3. Script tự động kiểm tra định kỳ và tải cookie lên muse2api ngay khi lấy được
    4. Tự động đóng cửa sổ và hoàn tất

Cách dùng:
    python3 tools/get_muse_cookie.py                       # Tự đọc .env (MUSE2API_KEY / PORT)
    python3 tools/get_muse_cookie.py --label acc-01        # Đặt nhãn tài khoản
    python3 tools/get_muse_cookie.py --account-id <id>     # Gia hạn cookie cho tài khoản có sẵn
    python3 tools/get_muse_cookie.py --loop                # Đăng nhập liên tiếp nhiều tài khoản
    python3 tools/get_muse_cookie.py --proxy socks5://user:pass@host:1080  # Dùng proxy khi đăng nhập

Chỉ dùng thư viện chuẩn Python (Python 3.8+), không cần pip install thêm gì.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from proxy import HTTPProxyRelay, normalize_server, split_proxy_url  # noqa: E402

SITE = "https://muse.ai/"
CDP_PORT = 9333
ESSENTIAL = ("hatch_sess",)
DOMAIN_HINT = "muse.ai"


def parse_proxy_arg(raw: str) -> dict[str, str] | None:
    """Parse and validate a proxy URL (http, socks5, socks5h) for guided login."""
    s = str(raw or "").strip()
    if not s:
        return None
    norm = split_proxy_url({"server": s})
    server = normalize_server(norm["server"])
    return {
        "server": server,
        "username": str(norm.get("username") or ""),
        "password": str(norm.get("password") or ""),
    }


# ---------------------------------------------------------------- Đọc .env tự động
def load_local_env() -> dict[str, str]:
    """Đọc cấu hình từ tệp .env cạnh thư mục dự án (nếu có)."""
    out: dict[str, str] = {}
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(os.path.dirname(here), ".env"),
        os.path.join(os.getcwd(), ".env"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#") or "=" not in s:
                        continue
                    k, v = s.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip("'\"")
                    if k and k not in out:
                        out[k] = v
            break
        except OSError:
            continue
    return out


# ---------------------------------------------------------------- Xuất thông báo
def say(msg=""):
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:                     # Console Windows cũ
        print(msg.encode("utf-8", "replace").decode("utf-8", "replace"), flush=True)


def init_console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")   # Python 3.7+
        except Exception:                          # noqa: BLE001
            pass


# ---------------------------------------------------------------- WebSocket tối giản
class WS:
    """Client WebSocket tối giản chỉ phục vụ CDP (RFC6455, khung văn bản)."""

    def __init__(self, url: str, timeout: float = 15.0):
        assert url.startswith("ws://"), url
        rest = url[5:]
        hostport, _, path = rest.partition("/")
        path = "/" + path
        host, _, port = hostport.partition(":")
        port = int(port or 80)

        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {path} HTTP/1.1\r\n"
               f"Host: {host}:{port}\r\n"
               "Upgrade: websocket\r\n"
               "Connection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("Bắt tay WebSocket bị ngắt kết nối")
            buf += chunk
        status = buf.split(b"\r\n", 1)[0]
        if b" 101" not in status:
            raise ConnectionError(f"Bắt tay WebSocket thất bại: {status!r}")
        self._id = 0

    def _frame(self, opcode: int, payload: bytes):
        head = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(head) + masked)

    def send_text(self, text: str):
        self._frame(0x1, text.encode("utf-8"))

    def _read(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("Kết nối đã đóng")
            out += chunk
        return out

    def recv_text(self) -> str:
        while True:
            h = self._read(2)
            opcode = h[0] & 0x0F
            masked = h[1] & 0x80
            ln = h[1] & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read(8))[0]
            mk = self._read(4) if masked else None
            data = self._read(ln) if ln else b""
            if mk:
                data = bytes(b ^ mk[i % 4] for i, b in enumerate(data))
            if opcode == 0x1:
                return data.decode("utf-8", "replace")
            if opcode == 0x9:                       # ping -> pong
                self._frame(0xA, data)
            elif opcode == 0x8:
                raise ConnectionError("Máy chủ đã đóng kết nối")

    def call(self, method: str, params: dict | None = None,
             timeout: float = 20.0) -> dict:
        self._id += 1
        mid = self._id
        self.send_text(json.dumps({"id": mid, "method": method,
                                   "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msg = json.loads(self.recv_text())
            except socket.timeout:
                continue
            except ConnectionError:
                raise
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
        raise TimeoutError(f"CDP {method} quá thời gian chờ")

    def close(self):
        try:
            self.sock.close()
        except Exception:                              # noqa: BLE001
            pass


# ---------------------------------------------------------------- Tìm trình duyệt
CHROME_EXES = ("chrome.exe", "msedge.exe", "brave.exe", "chromium.exe")


def _win_registry_paths() -> list[str]:
    out: list[str] = []
    try:
        import winreg
    except ImportError:
        return out
    sub = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths")
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for exe in CHROME_EXES:
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(root, sub + "\\" + exe, 0,
                                        winreg.KEY_READ | view) as k:
                        val = winreg.QueryValueEx(k, "")[0]
                        if val:
                            out.append(os.path.expandvars(val))
                except OSError:
                    continue
    return out


def _win_common_paths() -> list[str]:
    roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
             os.environ.get("LOCALAPPDATA"), r"C:\Program Files",
             r"C:\Program Files (x86)"]
    rel = [
        r"Google\Chrome\Application\chrome.exe",
        r"Microsoft\Edge\Application\msedge.exe",
        r"BraveSoftware\Brave-Browser\Application\brave.exe",
    ]
    return [os.path.join(r, p) for r in roots if r for p in rel]


def find_chrome() -> str | None:
    if sys.platform == "win32":
        cands = _win_registry_paths() + _win_common_paths()
    elif sys.platform == "darwin":
        cands = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    else:
        cands = ["google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "microsoft-edge", "brave-browser"]
    seen = set()
    for c in cands:
        if not c or c in seen:
            continue
        seen.add(c)
        if os.path.isfile(c):
            return c
        if not os.path.isabs(c):
            w = shutil.which(c)
            if w:
                return w
    return None


def wait_cdp(port: int, timeout: float = 30.0) -> str:
    """Chờ cổng DevTools khởi động và trả về địa chỉ WebSocket cấp trình duyệt."""
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/json/version"
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                return json.load(r)["webSocketDebuggerUrl"]
        except Exception as exc:                       # noqa: BLE001
            last = exc
            time.sleep(0.5)
    raise RuntimeError(f"Cổng debug trình duyệt không khởi động được ({port}): {last}")


def allocate_port(preferred: int) -> int:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", preferred))
            return preferred
    except OSError:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


# ---------------------------------------------------------------- Đọc cookie
def read_cookies(ws: WS) -> dict[str, dict]:
    """Dùng Storage.getCookies cấp trình duyệt để lấy toàn bộ cookie rồi lọc muse.ai.

    Điểm mấu chốt: CDP đọc được cookie httpOnly mà JS trên trang web không đọc được.
    """
    res = ws.call("Storage.getCookies", {}, timeout=20)
    out: dict[str, dict] = {}
    for c in res.get("cookies", []):
        domain = (c.get("domain") or "").lstrip(".")
        if DOMAIN_HINT not in domain:
            continue
        name = c.get("name")
        if not name or name in out:
            continue
        try:
            exp = int(float(c.get("expires", -1)))
        except (TypeError, ValueError):
            exp = -1
        out[name] = {"value": c.get("value", ""), "expires": exp,
                     "httpOnly": bool(c.get("httpOnly"))}
    return out


# ---------------------------------------------------------------- Tải lên
def upload(base: str, key: str, label: str, cookies: dict[str, dict],
           account_id: str = "", proxy_cfg: dict[str, str] | None = None,
           save_proxy: bool = True) -> dict:
    cookies_map = {k: v["value"] for k, v in cookies.items()}
    expires_map = {k: v["expires"] for k, v in cookies.items() if v["expires"] > 0}
    if account_id:
        endpoint = base.rstrip("/") + f"/admin/accounts/{account_id}/cookies"
        payload = {"cookies": cookies_map, "expires": expires_map}
    else:
        endpoint = base.rstrip("/") + "/admin/accounts"
        payload = {"label": label, "cookies": cookies_map, "expires": expires_map}
        if proxy_cfg and save_proxy:
            payload["proxy"] = proxy_cfg

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"Tải lên thất bại HTTP {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Không kết nối được tới {base}: {e.reason}") from None

    if account_id and proxy_cfg and save_proxy:
        patch_req = urllib.request.Request(
            base.rstrip("/") + f"/admin/accounts/{account_id}",
            data=json.dumps({"proxy": proxy_cfg}).encode("utf-8"),
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"},
            method="PATCH")
        try:
            with urllib.request.urlopen(patch_req, timeout=30) as pr:
                json.load(pr)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"Đã lưu cookie nhưng lưu proxy thất bại HTTP {e.code}: {detail}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Đã lưu cookie nhưng không kết nối được để lưu proxy: {e.reason}") from None
    return res


def fmt_ts(ts: int) -> str:
    if ts <= 0:
        return "Theo phiên"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def run_once(chrome: str, base: str, key: str, label: str, account_id: str,
             timeout: int, keep_open: bool, preferred_port: int,
             proxy_cfg: dict[str, str] | None = None, save_proxy: bool = True) -> int:
    port = allocate_port(preferred_port)
    profile = tempfile.mkdtemp(prefix="muse2api-cookie-profile-")
    relay = HTTPProxyRelay(proxy_cfg) if proxy_cfg else None
    args_cmd = [
        chrome,
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
    ]
    if relay is not None:
        args_cmd.extend([
            f"--proxy-server={relay.url}",
            "--proxy-bypass-list=<-loopback>",
        ])
    args_cmd.extend(["--new-window", SITE])
    if sys.platform.startswith("linux"):
        args_cmd.extend(["--no-sandbox", "--disable-gpu"])

    if proxy_cfg:
        user_note = f" (user={proxy_cfg['username']})" if proxy_cfg.get("username") else ""
        say(f"Proxy: {proxy_cfg['server']}{user_note}")
    say("Đang mở một cửa sổ trình duyệt độc lập (không ảnh hưởng trình duyệt hàng ngày)…")
    proc = subprocess.Popen(args_cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

    ws = None
    try:
        try:
            ws_url = wait_cdp(port, 30)
        except RuntimeError as exc:
            say(f"✗ {exc}")
            say("  Gợi ý: Nếu vừa đóng cửa sổ Chrome trước đó chưa kịp tắt hẳn, hãy thử lại sau 1–2 giây.")
            return 4
        ws = WS(ws_url)

        say()
        say("┌" + "─" * 64 + "┐")
        say("│  Hãy đăng nhập muse.ai trong cửa sổ trình duyệt vừa mở         │")
        say("│  Sau khi vào được giao diện chat, script sẽ tự lấy và tải lên. │")
        say("└" + "─" * 64 + "┘")
        say()

        deadline = time.time() + timeout
        got: dict[str, dict] = {}
        last_note = 0.0
        while time.time() < deadline:
            if proc.poll() is not None:
                say("✗ Cửa sổ trình duyệt đã bị đóng trước khi đăng nhập xong.")
                return 5
            try:
                got = read_cookies(ws)
            except Exception as exc:                    # noqa: BLE001
                say(f"  Lỗi khi đọc cookie, đang thử lại… ({exc})")
                time.sleep(1.5)
                continue

            have = [n for n in ESSENTIAL if n in got]
            if len(have) == len(ESSENTIAL):
                # Đợi thêm 2 giây để muse.ai ghi nốt cookie đi kèm (hatch_vml...)
                time.sleep(2.0)
                try:
                    got = read_cookies(ws)
                except Exception:
                    pass
                break

            now = time.time()
            if now - last_note > 5:
                last_note = now
                left = int(deadline - now)
                say(f"  Đang chờ đăng nhập… Đã lấy {len(have)}/{len(ESSENTIAL)} cookie cốt lõi"
                    f" ({', '.join(have) or 'chưa có'}) — còn {left}s")
            time.sleep(1.5)
        else:
            say()
            say("✗ Hết thời gian chờ mà vẫn chưa đăng nhập thành công.")
            say("  Vui lòng chạy lại script và hoàn tất đăng nhập trong cửa sổ trình duyệt.")
            return 5

        say()
        say("✓ Đã lấy đủ cookie phiên:")
        say()
        say(f"  {'Tên cookie':<30}{'httpOnly':<10}{'Thời hạn'}")
        say("  " + "-" * 62)
        for name in ESSENTIAL:
            c = got.get(name, {})
            say(f"  {name:<30}{('Có' if c.get('httpOnly') else 'Không'):<10}"
                f"{fmt_ts(c.get('expires', -1))}")
        say()

        say("Đang tải lên muse2api…")
        try:
            r = upload(base, key, label, got, account_id=account_id,
                       proxy_cfg=proxy_cfg, save_proxy=save_proxy)
        except RuntimeError as exc:
            say(f"✗ {exc}")
            say()
            say("  Đã lấy được cookie nhưng tải lên thất bại. Bạn có thể chép dòng dưới đây")
            say("  và dán vào ô \"Nhập tài khoản\" trên trang quản trị:")
            say()
            say("  " + "; ".join(f"{k}={v['value']}" for k, v in got.items()))
            return 6

        say()
        say("=" * 66)
        if account_id:
            say(f"✓ Gia hạn cookie thành công cho tài khoản ID: {r.get('id', account_id)}")
            say(f"  Tổng cộng {r.get('cookie_count', len(got))} cookie")
        else:
            acc = (r.get("added") or [{}])[0]
            say(f"✓ Nhập thành công! Nhãn tài khoản: {acc.get('label', label)}")
            say(f"  ID tài khoản: {acc.get('id', '?')}")
            say(f"  Tổng cộng {acc.get('cookie_count', len(got))} cookie")
            if r.get("warning"):
                say(f"  ⚠ {r['warning']}")
        say()
        say(f"  Mở {base.rstrip('/')}/admin để xem tài khoản trong Pool.")
        say("=" * 66)
        return 0

    finally:
        if ws:
            ws.close()
        if not keep_open:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:                           # noqa: BLE001
                try:
                    proc.kill()
                except Exception:
                    pass
        shutil.rmtree(profile, ignore_errors=True)
        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass


# ---------------------------------------------------------------- Luồng chính
def main() -> int:
    init_console()
    env_file = load_local_env()
    default_port = os.environ.get("MUSE2API_PORT") or env_file.get("MUSE2API_PORT") or "18610"
    default_base = (
        os.environ.get("MUSE2API_BASE")
        or f"http://127.0.0.1:{default_port}"
    )
    default_key = os.environ.get("MUSE2API_KEY") or env_file.get("MUSE2API_KEY") or ""

    ap = argparse.ArgumentParser(
        description="Nhập cookie đăng nhập muse.ai vào pool tài khoản muse2api chỉ với 1 lệnh")
    ap.add_argument("--base", default=default_base,
                    help=f"Địa chỉ muse2api (mặc định {default_base})")
    ap.add_argument("--key", default=default_key,
                    help="API Key (tự đọc từ .env nếu có)")
    ap.add_argument("--label", default="", help="Nhãn tài khoản, ví dụ acc-01")
    ap.add_argument("--account-id", default="",
                    help="ID tài khoản có sẵn để cập nhật/gia hạn cookie thay vì tạo mới")
    ap.add_argument("--loop", action="store_true",
                    help="Đăng nhập liên tiếp nhiều tài khoản (hỏi tiếp tục sau mỗi lần)")
    ap.add_argument("--timeout", type=int, default=300,
                    help="Thời gian chờ đăng nhập tối đa (giây), mặc định 300")
    ap.add_argument("--keep-open", action="store_true",
                    help="Không đóng cửa sổ trình duyệt sau khi tải lên thành công")
    ap.add_argument("--port", type=int, default=CDP_PORT,
                    help=f"Cổng debug ưu tiên, mặc định {CDP_PORT}")
    ap.add_argument("--chrome", default="", help="Chỉ định thủ công đường dẫn tệp thực thi trình duyệt")
    ap.add_argument("--proxy", default=os.environ.get("MUSE2API_LOGIN_PROXY", ""),
                    help="Proxy khi đăng nhập (http://[user:pass@]host:port hoặc socks5://...)")
    ap.add_argument("--no-save-proxy", action="store_true",
                    help="Chỉ dùng proxy lúc đăng nhập, không lưu proxy vào tài khoản trên muse2api")
    args = ap.parse_args()

    try:
        proxy_cfg = parse_proxy_arg(args.proxy)
    except ValueError as exc:
        say(f"✗ Proxy không hợp lệ: {exc}")
        return 2
    save_proxy = not args.no_save_proxy

    say("=" * 66)
    say("  Trợ lý lấy Cookie muse2api")
    say("=" * 66)
    say()

    if not args.base or not args.key:
        say("✗ Thiếu MUSE2API_BASE hoặc MUSE2API_KEY (không tìm thấy trong .env).")
        say("  Hãy chạy: python3 tools/get_muse_cookie.py --base http://127.0.0.1:18610 --key m2a_xxx")
        return 2

    chrome = args.chrome or find_chrome()
    if not chrome:
        say("✗ Không tìm thấy trình duyệt Chrome / Edge.")
        say("  Hãy cài đặt Chrome trước, hoặc dùng --chrome \"đường-dẫn-đầy-đủ\" để chỉ định.")
        return 3
    say(f"Trình duyệt: {chrome}")
    say(f"Máy chủ:     {args.base}")

    idx = 0
    while True:
        idx += 1
        cur_label = args.label
        if not args.account_id:
            if not cur_label:
                cur_label = "muse-" + time.strftime("%m%d-%H%M") + (f"-{idx}" if args.loop else "")
            elif args.loop and idx > 1:
                cur_label = f"{args.label}-{idx}"

        rc = run_once(
            chrome=chrome,
            base=args.base,
            key=args.key,
            label=cur_label,
            account_id=args.account_id,
            timeout=args.timeout,
            keep_open=args.keep_open,
            preferred_port=args.port,
            proxy_cfg=proxy_cfg,
            save_proxy=save_proxy,
        )
        if not args.loop or args.account_id:
            return rc
        try:
            ans = input("\nĐăng nhập thêm tài khoản khác? [y/N]: ").strip().lower()
        except EOFError:
            return rc
        if ans not in ("y", "yes", "c", "co", "có"):
            return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say()
        say("Đã hủy.")
        sys.exit(130)

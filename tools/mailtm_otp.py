#!/usr/bin/env python3
"""Email tạm thời Mail.tm: Tạo địa chỉ + tự động kiểm tra mã xác minh.

Mục đích: Khi đăng nhập muse.ai yêu cầu mã xác minh qua email, chạy script này
          để lấy một địa chỉ email tạm thời, điền vào trang đăng nhập,
          script sẽ tự động in ra mã xác minh nhận được.

Không cần cài thêm thư viện ngoài (chỉ dùng thư viện chuẩn). Cách dùng:
    python3 mailtm_otp.py                # Tạo địa chỉ mới và bắt đầu chờ mã
    python3 mailtm_otp.py --addr a@b.c --pass xxx   # Dùng lại địa chỉ cũ
    python3 mailtm_otp.py --timeout 600  # Thời gian chờ tối đa (giây), mặc định 900
"""
import argparse, json, random, re, string, sys, time, urllib.request, urllib.error

API = "https://api.mail.tm"


def req(path, method="GET", token=None, body=None):
    """Gửi yêu cầu HTTP và trả về JSON đã giải mã."""
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method)
    r.add_header("Content-Type", "application/json")
    r.add_header("Accept", "application/json")
    if token:
        r.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:300]
        raise SystemExit(f"[!] {method} {path} -> HTTP {e.code}: {detail}")


def new_account():
    """Tạo một địa chỉ email mới, trả về (address, password, token)."""
    d = req("/domains")
    domains = d["hydra:member"] if isinstance(d, dict) else d  # Bản mới trả mảng, bản cũ bọc hydra
    domain = next(x["domain"] for x in domains if x.get("isActive", True))
    user = "".join(random.choices(string.ascii_lowercase + string.digits, k=12))
    addr, pwd = f"{user}@{domain}", "".join(random.choices(string.ascii_letters + string.digits, k=16))
    req("/accounts", "POST", body={"address": addr, "password": pwd})
    token = req("/token", "POST", body={"address": addr, "password": pwd})["token"]
    return addr, pwd, token


def login(addr, pwd):
    return req("/token", "POST", body={"address": addr, "password": pwd})["token"]


CODE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")


def poll(token, timeout):
    """Kiểm tra hộp thư đến định kỳ, in ra khi thấy mã xác minh. Trả về mã hoặc None."""
    seen, deadline = set(), time.time() + timeout
    print(f"[*] Bắt đầu theo dõi hộp thư (tối đa {timeout}s, nhấn Ctrl-C để dừng)\n")
    while time.time() < deadline:
        try:
            r = req("/messages?page=1", token=token)
            msgs = r["hydra:member"] if isinstance(r, dict) else r
        except SystemExit:
            time.sleep(3); continue
        for m in msgs:
            if m["id"] in seen:
                continue
            seen.add(m["id"])
            full = req(f"/messages/{m['id']}", token=token)
            frm = (full.get("from") or {}).get("address", "?")
            subj = full.get("subject", "")
            body = full.get("text") or full.get("intro") or ""
            print(f"[+] Email mới từ {frm}\n    Tiêu đề: {subj}")
            codes = CODE_RE.findall(f"{subj}\n{body}")
            print(f"    Nội dung: {body.strip()[:500]}")
            if codes:
                print(f"\n>>> Mã xác minh: {codes[0]}\n")
                return codes[0]
            print("    (Chưa nhận diện được mã xác minh, tiếp tục chờ…)\n")
        left = int(deadline - time.time())
        print(f"    Đang chờ… còn {left}s", end="\r", flush=True)
        time.sleep(3)
    print("\n[!] Hết thời gian chờ, không nhận được mã xác minh.")
    return None


def main():
    ap = argparse.ArgumentParser(description="Tạo email tạm Mail.tm và chờ mã OTP từ muse.ai")
    ap.add_argument("--addr", help="Địa chỉ email sẵn có để dùng lại")
    ap.add_argument("--pass", dest="pwd", help="Mật khẩu của địa chỉ email sẵn có")
    ap.add_argument("--timeout", type=int, default=900, help="Thời gian chờ tối đa (giây), mặc định 900")
    a = ap.parse_args()
    if a.addr and a.pwd:
        addr, pwd, token = a.addr, a.pwd, login(a.addr, a.pwd)
        print(f"[*] Dùng lại địa chỉ sẵn có: {addr}")
    else:
        addr, pwd, token = new_account()
        print(f"[*] Đã tạo địa chỉ mới: {addr}\n    Mật khẩu: {pwd} (lưu lại nếu muốn dùng lại)")
    print(f"\n=== Điền địa chỉ bên dưới vào trang đăng nhập muse.ai ===\n    {addr}\n")
    code = poll(token, a.timeout)
    sys.exit(0 if code else 1)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[*] Đã dừng.")

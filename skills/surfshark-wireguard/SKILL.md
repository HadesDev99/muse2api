---
name: surfshark-wireguard
description: >-
  Tự động tạo hàng loạt tệp cấu hình WireGuard (.conf) từ tài khoản Surfshark VPN theo số lượng
  khách yêu cầu (khuyên dùng an toàn tối đa 25 đến 30 proxy hoạt động mỗi tài khoản, giới hạn kỹ
  thuật 500 tệp): lấy danh sách cụm máy chủ Surfshark, mở rộng nhiều IP đầu ra khác dải /24 qua
  DNS khi số lượng vượt số thành phố, sinh cặp khóa Curve25519 cục bộ (tối đa 10 tệp mỗi Key Pair),
  đăng ký khóa công khai thời hạn 10 năm (manual: true) qua phiên đăng nhập trình duyệt Surfshark
  và xuất thư mục .conf bảo mật 0600 để nạp thẳng vào tab Proxy tích hợp sẵn của Muse2API (hoặc
  dùng WireMux tùy chọn). Dùng khi người dùng nói "tạo wireguard surfshark", "xuất config surfshark",
  "export wireguard từ surfshark", "tạo N proxy surfshark", hoặc cần sinh nhiều file .conf
  Surfshark tự động chỉ bằng cách nhập số lượng.
---

# Tạo WireGuard từ Surfshark tự động (surfshark-wireguard)

Quy trình khép kín để biến một yêu cầu đơn giản (chỉ cần số lượng `N`, tùy chọn quốc gia) thành đủ `N` tệp WireGuard `.conf` sạch, khóa riêng lưu hoàn toàn cục bộ (`0600`), khóa công khai đăng ký thời hạn 10 năm trên tài khoản Surfshark.

File hướng dẫn chuẩn bị cho khách nằm tại [SETUP.md](./SETUP.md). File prompt độc lập (không cần cài skill) nằm tại [PROMPT.md](./PROMPT.md).

## 0. Tự chuẩn bị môi trường (khi người dùng gửi link `curl` lần đầu)

Nếu người dùng chỉ dán link `curl` tới `SKILL.md` này vào chat (chưa cài thư mục skill hoặc chưa cấu hình MCP trên máy), AI Agent tự xử lý gọn theo thứ tự:

1. **Tự tải script tạo khóa nếu chưa có sẵn trên máy**:
   Kiểm tra xem `scripts/gen_surfshark_wg.py` đã tồn tại cục bộ chưa. Nếu chưa có, tự cài gọn skill vào máy bằng 1 lệnh (chạy được trên macOS/Linux; trên Windows dùng PowerShell tương đương):
   ```bash
   mkdir -p ~/.claude/skills/surfshark-wireguard/scripts && \
   curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/skills/surfshark-wireguard/SKILL.md -o ~/.claude/skills/surfshark-wireguard/SKILL.md && \
   curl -fsSL https://raw.githubusercontent.com/HadesDev99/muse2api/main/skills/surfshark-wireguard/scripts/gen_surfshark_wg.py -o ~/.claude/skills/surfshark-wireguard/scripts/gen_surfshark_wg.py && \
   chmod +x ~/.claude/skills/surfshark-wireguard/scripts/gen_surfshark_wg.py
   ```
   *(Nếu thư mục `~/.agents/skills` tồn tại, tạo thêm symlink `ln -sfn ~/.claude/skills/surfshark-wireguard ~/.agents/skills/surfshark-wireguard` để Antigravity tự nhận diện cho các lần sau.)*
2. **Kiểm tra công cụ sinh khóa cục bộ**: xác nhận có `python3` và một trong ba công cụ `wg`, `openssl` hoặc gói Python `cryptography` (chạy thử `python3 ~/.claude/skills/surfshark-wireguard/scripts/gen_surfshark_wg.py --self-test`).
3. **Kiểm tra kết nối trình duyệt `chrome-devtools` MCP**:
   - Nếu trong phiên hiện tại đã có tool `list_pages` và `evaluate_script`: đi thẳng sang Bước 1.
   - Nếu chưa có: kiểm tra tệp cấu hình MCP của công cụ đang dùng (ví dụ `~/.gemini/config/mcp_config.json` trên Antigravity) xem đã có `"chrome-devtools"` (`npx -y chrome-devtools-mcp@latest --autoConnect`) chưa. Hỏi nhanh người dùng chọn **1 trong 2 cách**:
     - Tự thêm cấu hình `chrome-devtools` (`--autoConnect`), nhắc người dùng bật `chrome://inspect/#remote-debugging` trên Chrome 144+ và Reload MCP để AI tự đăng ký hoàn toàn.
     - Hoặc chạy ngay không cần Reload MCP: sinh luôn toàn bộ tệp `.conf` + tệp `register_keys.js` trên máy, người dùng chỉ dán 1 lần vào DevTools Console (F12) trên tab `my.surfshark.com`.

## 1. Nhận thông số từ người dùng (ít hỏi nhất)

- **Bắt buộc**: Số lượng tệp `.conf` cần tạo (`N`, giới hạn kỹ thuật `1` đến `500` trên 1 tài khoản Surfshark; **khuyên dùng an toàn tối đa `25` đến `30` proxy chạy hoạt động mỗi tài khoản**). Nếu người dùng chưa nêu số lượng, chỉ hỏi đúng 1 câu ngắn xin số lượng (gợi ý 25 đến 30 tệp cho 1 tài khoản, kèm quốc gia mong muốn nếu có).
- **Cổng an toàn tài khoản khi `N > 30`**:
  - Nếu `31 <= N <= 100`: nhắc rõ Surfshark có trần ngầm khoảng 36 phiên đồng thời, nên chỉ bật hoạt động tối đa 25 đến 30 cổng cùng lúc (tắt chờ phần dự phòng hoặc bật `keepalive = 0`).
  - Nếu `N > 100` trên cùng 1 tài khoản: cảnh báo rủi ro Fair Use và hỏi xác nhận 1 lần trước khi đăng ký khóa (khuyên chia đều sang nhiều tài khoản Surfshark, mỗi tài khoản 25 đến 30 cổng).
- **Tùy chọn (có mặc định thông minh, không hỏi thêm nếu người dùng không nhắc)**:
  - Quốc gia (`--countries`): ví dụ `US,CA,GB,AU,JP,SG`. Nếu bỏ trống, script tự ưu tiên các vùng quốc tế sạch, ổn định trước (`US`, `CA`, `GB`, `AU`, `JP`, `SG`, `DE`, `NL`, `FR`, `CH`...) và đẩy `HK` xuống cuối cùng.
  - Thư mục đầu ra (`--out`): mặc định `./surfshark-wg-<N>`.
  - Tiền tố tên Key Pair (`--prefix`): mặc định `wg-MMDD-HHMM` để tránh trùng tên khi chạy nhiều đợt.

## 2. Kiểm tra phiên Surfshark và hạn mức 50 Key Pair

Mỗi tài khoản Surfshark cho tối đa **50 Key Pair** thủ công và mỗi Key Pair nên gắn tối đa **10 cấu hình** (`num_keys = ceil(N / 10)`). Kiểm tra hạn mức trước khi sinh file:

1. **Chọn đường kết nối trình duyệt** (không cần cài extension Chrome Bridge):
   - **Ưu tiên số 1: Chế độ debug mode nối thẳng Chrome thật (MCP `chrome-devtools` với `--autoConnect`)**: khi có tool `list_pages` và `evaluate_script` (người dùng đã bật `chrome://inspect/#remote-debugging` trên Chrome 144+ và bấm Allow), gọi `list_pages` tìm bất kỳ tab `my.surfshark.com` nào đang đăng nhập sẵn (hoạt động ngay cả ở `/home/dashboard`, không cần cướp focus hay đổi trang). Nếu chưa mở tab Surfshark, gọi `new_page` với `url: "https://my.surfshark.com/vpn/manual-setup/main/wireguard"` và `background: true`. Khi gọi `evaluate_script`, truyền trực tiếp nội dung JS vào tham số `function` cùng `format: "script"` và `waitForStableDom: false` (tránh dùng `sourcePath` nếu thư mục đầu ra nằm ngoài workspace root).
   - **Tùy chọn nếu dùng MCP `chrome-bridge`**: gọi `chrome_list_tabs` tìm tab `my.surfshark.com` đang mở; nếu chưa có thì mở tab mới chạy ngầm (`active: false`, không gọi `chrome_focus_tab`) tới `https://my.surfshark.com/vpn/manual-setup/main/wireguard`.
   - **Tùy chọn không cần MCP (trình duyệt tích hợp Antigravity `browser` subagent)**: mở `https://my.surfshark.com/vpn/manual-setup/main/wireguard`, tạm dừng để người dùng đăng nhập nếu chuyển sang `/auth/login`. Lưu ý trình duyệt tích hợp không hỗ trợ chạy `page.evaluate` tùy ý, nên chỉ dùng bấm giao diện thật (`I have a key pair` -> nhập tên và khóa công khai -> lưu) cho số lượng nhỏ (tối đa khoảng 5 Key Pair = 50 tệp `.conf`).
   - **Dự phòng cho công cụ thuần dòng lệnh (không nối trình duyệt)**: bỏ qua bước gọi API trình duyệt ở đây, chạy thẳng Bước 3 để sinh file cục bộ kèm tệp `<out>/.keys/register_keys.js`, rồi hướng dẫn người dùng dán 1 lần vào DevTools Console trên tab `https://my.surfshark.com/vpn/manual-setup/main/wireguard`.
2. **Đếm số Key Pair hiện có** bằng JS chạy trong tab `my.surfshark.com` (bắt buộc cùng origin `/vpn/p_api/...`, không gọi chéo sang `api.surfshark.com`):

```javascript
(async () => {
  const r = await fetch('/vpn/p_api/v1/account/users/public-keys', { credentials: 'include' });
  if (r.status === 401) return { status: 401, error: 'RELOAD_NEEDED' };
  const list = await r.json();
  return { status: r.status, count: Array.isArray(list) ? list.length : -1 };
})()
```

- Nếu nhận `401` (`Invalid JWT Token`): tải lại trang (`reload`), chờ 1 giây rồi gọi lại 1 lần.
- Nếu `existingCount + ceil(N / 10) > 50`: **dừng lại ngay** và báo rõ còn trống `50 - existingCount` suất Key Pair (tối đa `(50 - existingCount) * 10` tệp `.conf` mới). Hỏi người dùng chọn hạ số lượng hay tự xóa bớt khóa cũ. **Tuyệt đối không tự ý xóa Key Pair đang có.**

## 3. Sinh cặp khóa cục bộ và toàn bộ tệp `.conf`

Chạy script chuẩn không cần cài thư viện ngoài (chỉ cần Python 3 và `openssl` hoặc `wg`):

```bash
python3 ~/.claude/skills/surfshark-wireguard/scripts/gen_surfshark_wg.py \
  --count <N> \
  --existing-keys <existingCount> \
  --out <thu_muc_dich>
```

Các cờ bổ sung khi cần:
- `--countries US,CA,GB,AU,JP,SG`: lọc đúng các mã quốc gia yêu cầu (hỗ trợ tự đổi `UK` thành `GB`).
- `--prefix <ten>`: đặt tiền tố tên Key Pair.
- `--overwrite`: ghi đè tệp `.conf` cũ trong `--out` (mặc định script từ chối nếu thư mục đích đã có tệp `.conf` để tránh ghi nhầm pool đang chạy).
- `--list-countries`: xem danh sách quốc gia và số thành phố hiện có từ API công khai của Surfshark.

Script sẽ tự động:
1. Gọi API công khai `https://api.surfshark.com/v4/server/clusters/generic` lấy danh sách cụm máy chủ và `pubKey` mới nhất.
2. Nếu `N` lớn hơn số thành phố được chọn, tự truy vấn DNS song song (`dig` qua 6 máy chủ DNS công khai kết hợp DoH Cloudflare/Google) và rải IP theo từng dải `/24` khác nhau để mọi tệp `.conf` có IP đầu ra riêng biệt.
3. Sinh đủ `ceil(N / 10)` cặp khóa X25519 cục bộ, lưu khóa riêng vào `<out>/.keys/*.json` quyền `0600` (tuyệt đối không in khóa riêng ra màn hình hay gửi đi đâu).
4. Xuất đủ `N` tệp `.conf` quyền `0600` theo chuẩn Surfshark (`Address = 10.14.0.2/16`, `DNS = 162.252.172.57, 149.154.159.92`, cổng `51820`).
5. Xuất sẵn `<out>/.keys/register_keys.js` chỉ chứa khóa công khai (`public_keys`).

## 4. Đăng ký khóa công khai lên tài khoản Surfshark (thời hạn 10 năm)

Đọc nội dung `<out>/.keys/register_keys.js` và chạy trực tiếp trong tab `my.surfshark.com` đang đăng nhập (với MCP `chrome-devtools`: gọi `evaluate_script` truyền nội dung vào `function`, đặt `format: "script"` và `waitForStableDom: false`).

Quy tắc bắt buộc khi đăng ký:
- Payload `POST /vpn/p_api/v1/account/users/public-keys` **luôn phải có `"manual": true`**. Nếu thiếu trường này, Surfshark sẽ tạo khóa tạm hạn 7 ngày và ẩn khỏi danh sách `My key pairs`.
- Script tự giãn nhịp ngẫu nhiên `0,7` đến `1,2` giây giữa mỗi lệnh `POST` và **dừng ngay lập tức** nếu gặp `429` hoặc `403` (`RATE_LIMITED_OR_BLOCKED_STOPPED`), tuyệt đối không cố bắn tiếp tránh bị khóa tạm tài khoản.
- Nếu script trả về `UNAUTHORIZED_RELOAD_NEEDED` (`401`): tải lại trang `https://my.surfshark.com/vpn/manual-setup/main/wireguard`, chờ 1 giây rồi chạy lại đúng đoạn JS đó (script tự bỏ qua các `pubKey` đã tồn tại, chạy lại hoàn toàn an toàn).
- Kiểm tra kết quả trả về có `ok: true`, `failedCount: 0` và `expiresAt` xa khoảng 10 năm (ví dụ `2036-...`).

## 5. Kiểm tra đầu ra và bàn giao

1. Xác nhận đủ đúng `N` tệp `.conf` trong `<out>` và quyền tệp là `0600` (trên macOS/Linux).
2. Báo kết quả gọn gồm: đường dẫn thư mục `.conf`, tổng số tệp theo từng quốc gia, số Key Pair đã đăng ký thời hạn 10 năm.
3. Nhắc rõ cách đưa vào sử dụng và giữ an toàn cho tài khoản Surfshark:
   - **Cách chính (nạp thẳng vào Muse2API)**: Mở **Muse2API > tab Proxy > Thêm proxy > WireGuard (`.conf`)** rồi chọn các tệp `.conf` trong `<out>`. Muse2API đã tích hợp sẵn bộ chạy WireGuard bên trong, không cần cài thêm phần mềm nào khác.
   - **Tùy chọn (Optional, dùng ngoài Muse2API)**: Nếu muốn tách thành proxy HTTP/SOCKS5 cho trình duyệt, tool khác hoặc VPS riêng, kéo thả `<out>` vào **WireMux** (hoặc chạy `wiremux run --confs <out> --keepalive 0 --web 127.0.0.1:18080`).
   - **Mức an toàn khuyến nghị cho 1 tài khoản Surfshark**: chỉ nên chạy hoạt động **tối đa 25 đến 30 proxy trên 1 tài khoản** (trần ngầm của Surfshark là khoảng 36 phiên bắt tay đồng thời; vượt ngưỡng dễ bị thả gói tin hoặc dính Fair Use). Nếu xuất trên 30 tệp làm dự phòng thì chỉ bật từng nhóm dưới 25 đến 30 cổng (đặt `keepalive = 0` và không kiểm tra/probe đồng loạt trên 30 cổng cùng lúc); cần chạy song song nhiều hơn thì chia đều sang nhiều tài khoản Surfshark.
   - **Tránh tạo/xóa khóa liên tục**: mỗi khóa có hạn 10 năm, nên tạo 1 lần dùng lâu dài; sau khi xuất xong có thể tắt công tắc `Allow remote debugging` trên Chrome cho tới lần xuất tiếp theo.

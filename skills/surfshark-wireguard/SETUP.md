# Hướng dẫn chuẩn bị để dùng Skill `surfshark-wireguard`

Bản hướng dẫn gọn cho người mới thiết lập 1 lần duy nhất (không cần cài Chrome Bridge hay extension ngoài). Sau khi cài xong, chỉ cần nhập số lượng là AI tự làm từ đầu đến cuối.

## 1. Những thứ cần có sẵn trên máy

1. **Tài khoản Surfshark VPN** đang còn hạn sử dụng (mỗi tài khoản tạo được tối đa **50 Key Pair**, tương ứng tối đa **500 tệp `.conf`**).
2. **Google Chrome phiên bản 144 trở lên** (vào `chrome://settings/help` để kiểm tra và cập nhật nếu cần).
3. **Node.js bản 20.19+ hoặc 22 LTS** (để chạy `npx chrome-devtools-mcp@latest`). Kiểm tra bằng lệnh `node -v`.
4. **Python 3** kèm **OpenSSL** (macOS và Linux có sẵn; trên Windows nên cài Python 3 + Git for Windows hoặc gói Python `cryptography` bằng `pip install cryptography`).
5. **AI Agent hỗ trợ Skill và MCP**: Google Antigravity, Claude Code, Cursor hoặc Codex.
6. *(Khuyên dùng để chạy tệp `.conf` thành proxy)* **WireMux** (Desktop app hoặc CLI) để biến toàn bộ tệp `.conf` thành cổng proxy HTTP/SOCKS5.

## 2. Thiết lập 1 lần duy nhất (khoảng 2 phút)

### Bước A: Cài đặt Skill vào máy

Copy nguyên thư mục `surfshark-wireguard` (gồm `SKILL.md`, `PROMPT.md`, `SETUP.md` và `scripts/gen_surfshark_wg.py`) vào thư mục skill của công cụ bạn dùng:
- **Antigravity**: `~/.agents/skills/surfshark-wireguard` (hoặc `.agents/skills/surfshark-wireguard` trong thư mục dự án).
- **Claude Code**: `~/.claude/skills/surfshark-wireguard`.

*(Nếu không muốn cài skill, bỏ qua Bước A và chỉ cần copy nội dung trong [PROMPT.md](./PROMPT.md) dán vào chat mỗi lần dùng.)*

### Bước B: Bật MCP `chrome-devtools` chế độ `--autoConnect`

Mở tệp cấu hình MCP của AI Agent (trên Antigravity là `~/.gemini/config/mcp_config.json`) và thêm mục `chrome-devtools`:

```json
{
  "mcpServers": {
    "chrome-devtools": {
      "command": "npx",
      "args": ["-y", "chrome-devtools-mcp@latest", "--autoConnect"],
      "timeoutSeconds": 120
    }
  }
}
```

*(Trên Windows, nếu công cụ báo không tìm thấy `npx`, đổi `"command"` thành `"cmd"` và `"args"` thành `["/c", "npx", "-y", "chrome-devtools-mcp@latest", "--autoConnect"]`.)*

Sau đó bấm **Reload MCP** (hoặc mở lại ứng dụng AI). Trên Antigravity, bạn cũng có thể cài thêm plugin **Chrome DevTools** trong Marketplace để có sẵn bộ skill hỗ trợ sửa lỗi kết nối.

### Bước C: Bật Remote Debugging và đăng nhập Surfshark trên Chrome

1. Mở **Google Chrome** (dùng đúng profile bình thường của bạn), mở tab mới và truy cập:
   `chrome://inspect/#remote-debugging`
2. Tích bật **Allow remote debugging** (hoặc **Enable remote debugging**).
3. Mở thêm 1 tab tới `https://my.surfshark.com` và đăng nhập sẵn tài khoản Surfshark.

## 3. Cách sử dụng hằng ngày

Chỉ cần nhắn cho AI một câu kèm số lượng (và mã quốc gia nếu muốn):
- `"Tạo 50 wireguard surfshark"`
- `"Tạo 100 wireguard surfshark quốc gia US, CA, GB, AU, JP, SG"`
- `"Tạo 20 wireguard surfshark lưu vào ./my-confs"`

Lần đầu tiên AI kết nối vào Chrome, trình duyệt sẽ hiện hộp thoại xác nhận quyền: bấm **Allow** là xong. AI sẽ tự kiểm tra hạn mức khóa, tạo cặp khóa cục bộ (`0600`), mở rộng IP khác dải `/24` nếu cần, đăng ký khóa công khai hạn 10 năm (`manual: true`) lên Surfshark và bàn giao thư mục `.conf`.

## 4. Lưu ý an toàn cho tài khoản Surfshark và máy cá nhân

- **Mức quy mô an toàn trên 1 tài khoản**:
  - **An toàn cao (khuyên dùng)**: `10` đến `50` tệp `.conf` (1 đến 5 Key Pair), lưu lượng chạy thực tế dưới ~20 cổng cùng lúc.
  - **Trung bình (cần cẩn thận)**: `50` đến `100` tệp `.conf` (5 đến 10 Key Pair), bắt buộc dùng `keepalive = 0` và chỉ bật/gán từng cụm nhỏ khi dùng.
  - **Rủi ro cao**: nhồi `150` đến `500` tệp trên duy nhất 1 tài khoản (dễ bị hệ thống chống chia sẻ tài khoản / Fair Use để ý nếu chạy nhiều từ cùng một IP VPS). Nếu cần chạy đồng thời hàng trăm cổng, nên chia đều ra nhiều tài khoản Surfshark.
- **Bắt buộc bật Keepalive = `0` và tránh `Probe All` đồng loạt khi có trên 30 cổng**: Surfshark có ngưỡng giới hạn ngầm khoảng 36 phiên bắt tay đồng thời trên 1 tài khoản. Luôn chọn **Keepalive = `0`** (ngủ khi rảnh) trong WireMux và **tránh bấm `Probe All IPs` một phát trên cả trăm cổng cùng lúc** (hành động đó bắn đồng loạt hàng trăm gói bắt tay trong vài giây từ 1 IP, rất dễ dính siết nhịp hoặc bị đánh dấu bất thường).
- **Không spam tạo rồi xóa khóa liên tục**: Mỗi Key Pair có hạn 10 năm, nên tính trước số lượng, xuất 1 lần và dùng lâu dài. Skill cũng tự giãn nhịp `0,7` đến `1,2` giây giữa mỗi lệnh đăng ký khóa và dừng ngay nếu gặp `429`/`403`.
- **Bảo mật khóa riêng và trình duyệt**:
  - Skill không bao giờ hỏi mật khẩu Surfshark, không đọc hay lưu cookie/JWT ra ổ đĩa; khóa riêng (`PrivateKey`) chỉ nằm cục bộ trong `.conf` và `.keys/` (quyền `0600`, không tải lên GitHub hay ổ đĩa dùng chung).
  - Sau khi xuất xong thư mục `.conf`, bạn có thể vào lại `chrome://inspect/#remote-debugging` **bỏ tích tắt Remote Debugging** cho gọn đến lần sau cần xuất thêm.
- **Không dùng được Chrome 144+ hoặc không muốn bật Remote Debugging**: Script vẫn tự sinh toàn bộ tệp `.conf` và tệp `.keys/register_keys.js`; bạn chỉ cần mở tab `my.surfshark.com`, nhấn `F12` (tab Console), dán nội dung `register_keys.js` rồi nhấn Enter là đăng ký xong toàn bộ khóa trong vài giây.

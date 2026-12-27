# Hướng dẫn chuẩn bị để dùng Skill `surfshark-wireguard`

Bản hướng dẫn gọn cho người mới thiết lập 1 lần duy nhất (không cần cài Chrome Bridge hay extension ngoài). Sau khi cài xong, chỉ cần nhập số lượng là AI tự làm từ đầu đến cuối.

## 1. Những thứ cần có sẵn trên máy

1. **Tài khoản Surfshark VPN** đang còn hạn sử dụng (giới hạn kỹ thuật 50 Key Pair = 500 tệp `.conf`, **khuyên dùng an toàn tối đa 25 đến 30 proxy chạy hoạt động mỗi tài khoản**).
2. **Google Chrome phiên bản 144 trở lên** (vào `chrome://settings/help` để kiểm tra và cập nhật nếu cần).
3. **Node.js bản 20.19+ hoặc 22 LTS** (để chạy `npx chrome-devtools-mcp@latest`). Kiểm tra bằng lệnh `node -v`.
4. **Python 3** kèm **OpenSSL** (macOS và Linux có sẵn; trên Windows nên cài Python 3 + Git for Windows hoặc gói Python `cryptography` bằng `pip install cryptography`).
5. **AI Agent hỗ trợ Skill và MCP**: Google Antigravity, Claude Code, Cursor hoặc Codex.
6. **Muse2API** (đã có sẵn trình chạy WireGuard tích hợp ngay trong tab **Proxy**, không cần cài thêm WireMux). *(Tùy chọn: chỉ cài **WireMux** riêng nếu bạn muốn dùng proxy cho trình duyệt, tool ngoài Muse2API hoặc triển khai VPS riêng.)*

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

Chỉ cần nhắn cho AI một câu kèm số lượng (khuyên dùng **25 đến 30 tệp** trên 1 tài khoản Surfshark):
- `"Tạo 25 wireguard surfshark"`
- `"Tạo 30 wireguard surfshark quốc gia US, CA, GB, AU, JP, SG"`
- `"Tạo 20 wireguard surfshark lưu vào ./my-confs"`

Lần đầu tiên AI kết nối vào Chrome, trình duyệt sẽ hiện hộp thoại xác nhận quyền: bấm **Allow** là xong. AI sẽ tự kiểm tra hạn mức khóa, tạo cặp khóa cục bộ (`0600`), mở rộng IP khác dải `/24` nếu cần, đăng ký khóa công khai hạn 10 năm (`manual: true`) lên Surfshark và bàn giao thư mục `.conf`. Xong chỉ cần mở **Muse2API > tab Proxy > Thêm proxy > WireGuard (`.conf`)** để nạp thẳng vào dùng ngay (WireMux chỉ là tùy chọn nếu dùng ngoài Muse2API).

## 4. Khuyến nghị an toàn cho tài khoản Surfshark và máy cá nhân

- **Tối đa bao nhiêu proxy trên 1 tài khoản Surfshark là an toàn?**
  - **Khuyên dùng an toàn (tối đa 25 đến 30 proxy chạy hoạt động / tài khoản)**: Qua kiểm chứng thực tế, Surfshark có trần ngầm khoảng **36 phiên bắt tay đồng thời** trên 1 tài khoản (cổng thứ 37 trở đi dễ bị thả gói tin). Giữ ở mức **25 đến 30 cổng** vừa đủ khoảng đệm an toàn, vừa giảm rủi ro bị hệ thống chống chia sẻ tài khoản (Fair Use) đánh dấu.
  - **Xuất dự phòng (30 đến 50 tệp / tài khoản)**: Chỉ nên bật hoạt động cùng lúc tối đa 25 đến 30 cổng, các cổng còn lại để tắt chờ (hoặc đặt `keepalive = 0` nếu dùng WireMux tùy chọn).
  - **Cần trên 50 đến 100+ proxy chạy song song**: Hãy **chia đều sang nhiều tài khoản Surfshark** (mỗi tài khoản 25 đến 30 cổng) thay vì nhồi hết vào 1 tài khoản duy nhất.
- **Tránh kiểm tra/probe đồng loạt trên 30 cổng cùng lúc**: Dù dùng trên Muse2API hay WireMux tùy chọn, không nên bấm kiểm tra đồng loạt cả trăm cổng Surfshark trong cùng một giây từ một IP vì sẽ bắn hàng loạt gói bắt tay cùng lúc chạm trần của Surfshark.
- **Không spam tạo rồi xóa khóa liên tục**: Mỗi Key Pair có hạn 10 năm, nên tính trước số lượng, xuất 1 lần và dùng lâu dài. Skill cũng tự giãn nhịp `0,7` đến `1,2` giây giữa mỗi lệnh đăng ký khóa và dừng ngay nếu gặp `429`/`403`.
- **Bảo mật khóa riêng và trình duyệt**:
  - Skill không bao giờ hỏi mật khẩu Surfshark, không đọc hay lưu cookie/JWT ra ổ đĩa; khóa riêng (`PrivateKey`) chỉ nằm cục bộ trong `.conf` và `.keys/` (quyền `0600`, không tải lên GitHub hay ổ đĩa dùng chung).
  - Sau khi xuất xong thư mục `.conf`, bạn có thể vào lại `chrome://inspect/#remote-debugging` **bỏ tích tắt Remote Debugging** cho gọn đến lần sau cần xuất thêm.
- **Không dùng được Chrome 144+ hoặc không muốn bật Remote Debugging**: Script vẫn tự sinh toàn bộ tệp `.conf` và tệp `.keys/register_keys.js`; bạn chỉ cần mở tab `my.surfshark.com`, nhấn `F12` (tab Console), dán nội dung `register_keys.js` rồi nhấn Enter là đăng ký xong toàn bộ khóa trong vài giây.

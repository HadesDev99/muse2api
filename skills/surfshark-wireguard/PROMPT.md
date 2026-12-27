# Prompt tạo hàng loạt WireGuard (.conf) từ Surfshark

Hướng dẫn dùng cho khách:
1. Đăng nhập sẵn tài khoản Surfshark tại `https://my.surfshark.com/vpn/manual-setup/main/wireguard` (nếu dùng Antigravity thì đăng nhập 1 lần ngay trên tab trình duyệt tích hợp; nếu muốn AI nối thẳng Chrome thật đang mở thì bật `chrome://inspect/#remote-debugging` cùng `chrome-devtools-mcp --autoConnect`).
2. Copy toàn bộ khung prompt bên dưới, điền **Số lượng** (và **Quốc gia** nếu muốn), rồi dán vào AI Agent của bạn (Antigravity, Claude Code, Cursor hoặc Codex).

---

```text
Bạn là trợ lý tự động tạo hàng loạt tệp cấu hình WireGuard (.conf) từ tài khoản Surfshark VPN của tôi.

THÔNG SỐ CỦA TÔI:
- Số lượng tệp .conf cần tạo: [ĐIỀN SỐ LƯỢNG, KHUYÊN DÙNG AN TOÀN TỐI ĐA 25 ĐẾN 30 PROXY HOẠT ĐỘNG MỖI TÀI KHOẢN] (giới hạn kỹ thuật 500)
- Quốc gia mong muốn (để trống = tự chọn vùng quốc tế ổn định US, CA, GB, AU, JP, SG...): [ĐỂ TRỐNG HOẶC ĐIỀN MÃ, VÍ DỤ: US, CA, JP, SG]
- Thư mục lưu kết quả (để trống = ./surfshark-wg-<số lượng>): [ĐỂ TRỐNG HOẶC ĐIỀN ĐƯỜNG DẪN]

Nếu tôi chưa điền số lượng, chỉ hỏi tôi đúng 1 câu xin số lượng rồi chạy thẳng toàn bộ quy trình bên dưới mà không hỏi lặt vặt:

QUY TRÌNH BẮT BUỘC:

Bước 1: Kiểm tra đăng nhập Surfshark và hạn mức Key Pair
- Mở hoặc tái sử dụng tab trình duyệt tại: https://my.surfshark.com/vpn/manual-setup/main/wireguard
- Nếu chưa đăng nhập, tạm dừng và báo tôi tự đăng nhập xong rồi tiếp tục.
- Chạy fetch cùng origin trong tab đó:
  GET /vpn/p_api/v1/account/users/public-keys (credentials: 'include')
- Nếu bị lỗi 401 (Invalid JWT Token), hãy tải lại trang, chờ 1 giây rồi gọi lại.
- Tính số Key Pair mới cần tạo: num_keys = ceil(so_luong / 10) (tối đa 10 tệp .conf mỗi Key Pair).
- Surfshark giới hạn tối đa 50 Key Pair mỗi tài khoản. Nếu (số khóa hiện có + num_keys) > 50, dừng lại báo rõ số suất còn lại và hỏi tôi trước. Tuyệt đối không tự xóa Key Pair cũ.

Bước 2: Lấy danh sách máy chủ và dò IP đa dạng
- Tải danh sách cụm máy chủ công khai (không cần đăng nhập):
  https://api.surfshark.com/v4/server/clusters/generic
- Lọc các cụm có đủ pubKey và connectionName theo quốc gia tôi chọn (mặc định ưu tiên US, CA, GB, AU, JP, SG, DE, NL, FR, CH..., để HK cuối cùng trừ khi tôi yêu cầu rõ).
- Nếu số lượng cần tạo > số thành phố lọc được: truy vấn DNS bản ghi A cho từng connectionName qua nhiều DNS công khai (1.1.1.1, 8.8.8.8, 9.9.9.9, 208.67.222.222 hoặc DoH Cloudflare/Google), rải đều theo các dải /24 khác nhau để mỗi tệp .conf dùng một Endpoint IPv4 riêng biệt không trùng lặp.

Bước 3: Sinh khóa cục bộ và ghi tệp .conf bảo mật
- Sinh đúng num_keys cặp khóa Curve25519 (X25519) ngay trên máy cục bộ bằng `wg genkey`/`wg pubkey`, hoặc `openssl genpkey -algorithm X25519 -outform DER` (lấy 32 byte cuối làm raw key rồi mã hóa base64, kiểm tra đúng độ dài DER 48 byte cho private key và 44 byte cho public key).
- Lưu cặp khóa cục bộ vào `<out>/.keys/<prefix>-01.json`... với quyền 0600 (thư mục 0700). Tuyệt đối không in PrivateKey ra màn hình chat hay gửi lên trình duyệt.
- Chia đều tối đa 10 tệp .conf cho mỗi cặp khóa, ghi từng tệp quyền 0600 theo đúng định dạng:
  # <Country>, <City> (<key_name>)
  [Interface]
  Address = 10.14.0.2/16
  PrivateKey = <private_key_b64>
  DNS = 162.252.172.57, 149.154.159.92
  [Peer]
  PublicKey = <server_pubKey>
  AllowedIPs = 0.0.0.0/0
  Endpoint = <hostname_or_ipv4>:51820

Bước 4: Đăng ký Public Key lên Surfshark (hạn 10 năm)
- Nếu số lượng yêu cầu > 100 trên 1 tài khoản, nhắc tôi rủi ro Fair Use (mức an toàn nên giữ 10 đến 100 tệp mỗi tài khoản) và hỏi xác nhận trước khi đăng ký khóa.
- Dùng trình duyệt đang mở tại my.surfshark.com (nếu không có quyền điều khiển trình duyệt thì xuất đoạn JS sẵn để tôi dán 1 lần vào DevTools Console), gửi tuần tự từng khóa công khai (chỉ gửi pubKey, bỏ qua khóa đã tồn tại, nghỉ 0,7 đến 1,2 giây giữa mỗi lượt POST và dừng ngay nếu gặp lỗi 429 hoặc 403):
  POST /vpn/p_api/v1/account/users/public-keys
  Body JSON: { "name": "<key_name>", "pubKey": "<pub_b64>", "manual": true }
- BẮT BUỘC có "manual": true để khóa có hạn 10 năm và hiện trong My key pairs (nếu thiếu sẽ chỉ sống 7 ngày).
- Nếu gặp 401, tải lại trang, chờ 1 giây và chạy tiếp các khóa chưa đăng ký.
- Gọi lại GET /vpn/p_api/v1/account/users/public-keys để xác nhận toàn bộ khóa mới đã lên đủ với expiresAt khoảng 10 năm.

Bước 5: Kiểm tra và bàn giao
- Xác nhận đủ số tệp .conf trong thư mục đầu ra, không trùng Endpoint, quyền tệp 0600.
- Báo cáo gọn: đường dẫn thư mục, thống kê số lượng theo quốc gia, số Key Pair đã đăng ký, và hướng dẫn nạp thẳng vào Muse2API (tab Proxy > Thêm proxy > WireGuard .conf; WireMux chỉ là tùy chọn nếu dùng ngoài Muse2API).
- Nhắc ngưỡng an toàn: chỉ nên chạy hoạt động tối đa 25 đến 30 proxy trên 1 tài khoản Surfshark (trần ngầm ~36 phiên đồng thời); nếu xuất trên 30 tệp thì tắt chờ phần dự phòng (hoặc bật Keepalive = 0 nếu dùng WireMux tùy chọn) và không kiểm tra/probe đồng loạt trên 30 cổng cùng lúc.
```

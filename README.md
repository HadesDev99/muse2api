# MUSE2API

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-blue?logo=python" alt="Python Version" />
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker" alt="Docker" />
  <img src="https://img.shields.io/badge/API-OpenAI%20Compatible-green" alt="OpenAI API Compatible" />
  <img src="https://img.shields.io/badge/License-MIT-orange" alt="License" />
</p>

Đóng gói ngược các khả năng đa phương thức của giao diện web **[muse.ai](https://muse.ai/)** thành **RESTful API tương thích chuẩn OpenAI**. Thông qua giao thức CDP của trình duyệt ẩn (headless Chromium), tái sử dụng kết nối WebSocket giữ ấm và quản lý phiên động, dự án hỗ trợ gốc hội thoại văn bản (phản hồi ký tự đầu tiên theo luồng chỉ 2–3 giây), tạo ảnh từ văn bản, chỉnh sửa ảnh từ ảnh tham chiếu, tạo video từ văn bản và tạo video từ ảnh khung hình đầu; đi kèm xoay vòng pool nhiều tài khoản, tự động gia hạn phiên 48 giờ, đánh thức VM đám mây và tiện ích Chrome nhập Cookie chỉ với 1 click.

> 📌 **Bản Việt hóa đầy đủ** (mặc định Tiếng Việt, hỗ trợ chuyển đổi `Tiếng Việt / English / Tiếng Trung` trên giao diện Web & Extension) được fork từ dự án gốc [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api).

---

## Lưu ý nâng cấp v1.6.14

- **Tạo video nhanh hơn khi muse.ai quá tải**: Khi muse.ai quá tải, một lượt tạo video lỗi phải chờ 6–7 phút mới trả về mã `503` rồi mới đổi tài khoản thử lại. Hiện tại trong vòng 20 phút sau khi gặp phản hồi quá tải, tác vụ video mới sẽ chạy song song trên 2 tài khoản nhàn rỗi; bên nào xong trước sẽ lấy kết quả và hủy ngay luồng còn lại (không tính lỗi tài khoản, không thử lại). Khi muse.ai bình thường thì chạy 1 tài khoản như cũ; tác vụ ảnh và tác vụ chỉ định tài khoản không chạy song song. Có thể tắt bằng `MUSE2API_VIDEO_HEDGE=0` hoặc chỉnh thời lượng bằng `MUSE2API_VIDEO_HEDGE_WINDOW`. Không cần nâng cấp tiện ích trình duyệt.

## Lưu ý nâng cấp v1.6.12

- **Ảnh tạo ra khôi phục kích thước gốc (#62)**: Từ ngày 19/11/2026, muse.ai chỉ hiển thị ảnh thu nhỏ khoảng 498px trong khung chat và chỉ tải ảnh gốc khi mở trình xem ảnh. Tác vụ tạo ảnh hiện sẽ tự động mở trình xem ảnh để lấy ảnh gốc (thực tế 1344x1792); nếu không lấy được sẽ quay về ảnh thu nhỏ và ghi cảnh báo vào log máy chủ. Chỉ cần cập nhật máy chủ, không cần cập nhật tiện ích.

## Lưu ý nâng cấp v1.6.11

- **Cần nâng cấp thủ công tiện ích trình duyệt lên 1.0.3**: Cập nhật máy chủ trước, tải gói tiện ích từ trang quản trị của máy chủ, ghi đè vào thư mục tiện ích cũ rồi nhấn **Tải lại (Reload)** trên trang quản lý tiện ích trình duyệt (làm riêng cho từng hồ sơ trình duyệt). Khi dùng ở chế độ Ẩn danh/InPrivate, cần cấp quyền cho phép tiện ích chạy ở chế độ ẩn danh. Nhập thành công chỉ lưu trạng thái đăng nhập, hãy tiếp tục nhấn **Thử** tài khoản.
- **Kiểm tra cập nhật không tự sửa mã hay khởi động lại**: Bảng quản trị hiển thị riêng phiên bản đã cài và trạng thái từ xa, quản trị viên tự xác nhận khi muốn nâng cấp; từ chối nâng cấp nếu đang có tác vụ chờ hoặc đang chạy. Nếu triển khai bằng Docker image cố định, đặt `MUSE2API_MANAGED_DEPLOYMENT=1` để cập nhật qua build image.
- **Tách riêng thời gian chờ hàng đợi và thời gian tạo**: Trang quản trị cho phép cấu hình giới hạn chờ hàng đợi riêng (mặc định 3600 giây, 0 = không giới hạn); với tác vụ ảnh chạy lâu vẫn khuyến nghị dùng API bất đồng bộ `/v1/images/tasks`.
- **Thư viện media dùng ảnh thu nhỏ video**: Triển khai mã nguồn trực tiếp cần cài đặt `ffmpeg`; người dùng Docker cần build lại image.

---

## 🌟 Tính năng cốt lõi

- 💬 **API hội thoại chuẩn (Chat Completions & Responses API)**
  - Tương thích hoàn toàn với `/v1/chat/completions` và `/v1/responses` (mặc định của Codex bản mới).
  - Hỗ trợ gốc SSE streaming (`stream=True`) và phản hồi đầy đủ đồng bộ, tích hợp tab giữ ấm & tái sử dụng kênh Noise WebSocket giúp **độ trễ ký tự đầu chỉ 2–3 giây**.
  - Hỗ trợ ngữ cảnh hội thoại nhiều lượt và thiết lập `System Prompt`.
  - Tích hợp ánh xạ bí danh model thông minh: `gpt-4o`, `gpt-5`, `claude-sonnet-4`, `deepseek-chat`, v.v. tự động định tuyến.
- 🎨 **Tạo ảnh & Chỉnh sửa ảnh chất lượng cao (Images Generations & Edits)**
  - Tương thích `/v1/images/generations` (tạo ảnh từ văn bản) và `/v1/images/edits` (tạo/sửa ảnh từ ảnh tham chiếu).
  - Hỗ trợ nhiều tỉ lệ khung hình `1:1`, `16:9`, `9:16`, `4:3`, `3:4`, hỗ trợ truyền 1 hoặc nhiều ảnh tham chiếu có thứ tự và xuất ảnh sạch không watermark.
  - Hỗ trợ trả về dạng liên kết `url` hoặc `b64_json`, có bộ phát hiện nhanh khi model từ chối bằng văn bản thuần để tránh kẹt hàng đợi.
  - Chế độ ảnh-sang-ảnh chỉ trả về kết quả mới tạo: loại bỏ bản xem trước khi tải lên và tệp đính kèm cũ; báo lỗi rõ ràng nếu việc tải ảnh tham chiếu hoặc gửi prompt chưa được xác nhận.
- 🎬 **Tạo video từ văn bản / hình ảnh (Videos)**
  - Kết nối trực tiếp mô hình tạo video của Muse, hỗ trợ thời lượng 5s / 6s / 8s / 10s (thời lượng thực tế tùy đầu ra upstream của Muse) và tỉ lệ `9:16` dọc / `16:9` ngang.
  - Hỗ trợ tải 1 ảnh khung hình đầu hoặc mảng `images` gồm nhiều ảnh tham chiếu nội dung & phong cách (chế độ nhiều ảnh lấy ảnh đầu làm khung hình khởi đầu chính).
  - Kiến trúc tác vụ bất đồng bộ (`/v1/videos` tạo tác vụ + `/v1/videos/{task_id}` kiểm tra tiến độ).
  - Tích hợp máy chủ tệp media `/v1/media/{filename}` tự động lưu bền vững tệp MP4 / WebP.
- ⚡ **Chạy song song đa tài khoản thực sự (Multi-Account Parallel Execution)**
  - Dựa trên `Target.createBrowserContext` của Chromium để cách ly từng ngữ cảnh trình duyệt ẩn danh, các tác vụ chạy đồng thời trong sandbox độc lập.
  - Nhiều tài khoản có thể tạo ảnh, tạo video và chat stream cùng lúc không chặn nhau, Cookie & Session cách ly 100%.
  - Bộ điều phối chống xung đột thông minh: khóa loại trừ lẫn nhau trên cùng 1 tài khoản, chạy song song tối đa trên nhiều tài khoản.
  - Có thể tăng giảm giới hạn đồng thời qua biến `MUSE2API_CONCURRENCY` (mặc định 2).
- 🔄 **Pool đa tài khoản & Điều phối giữ ấm kết nối**
  - Nhập không giới hạn số lượng tài khoản Muse.
  - Điều phối thông minh theo kết nối giữ ấm (Warm-Tab Affinity) kết hợp LRU, vừa đạt tốc độ phản hồi ~2 giây vừa phân bổ đều hạn mức.
  - Tự động đánh dấu và chuyển sang tài khoản dự phòng khi một tài khoản hết hạn mức hoặc lỗi phiên.
- 🛡️ **Kiểm tra trạng thái phiên & Giữ sống VM đám mây**
  - Tự động kiểm tra `/api/session` và gọi `/api/hatch/vm/wake` để đánh thức workspace khi cần; nếu tài khoản có gắn proxy thì toàn bộ yêu cầu đều đi qua proxy đó.
  - Chỉ lưu Cookie và thời hạn thực tế do upstream trả về, không tự cộng khống thời hạn. Khi bị thu hồi phiên hoặc hạn chế, vẫn cần đăng nhập lại trên trang chủ và nhập lại.
- 🌐 **Proxy HTTP / SOCKS5 độc lập cho từng tài khoản**
  - Mỗi tài khoản có thể cấu hình riêng proxy HTTP hoặc SOCKS5 kèm xác thực; ngữ cảnh trình duyệt và kiểm tra phiên được cách ly theo tài khoản, lỗi proxy sẽ báo lỗi chứ không tự động chuyển về kết nối trực tiếp.
- 🧩 **Tiện ích Chrome nhập Cookie 1 chạm**
  - Không cần bắt gói tin thủ công trong F12, chỉ cần bấm biểu tượng tiện ích để trích xuất Cookie phiên (bao gồm `HttpOnly` và thời hạn thực) rồi đẩy thẳng vào pool tài khoản.
- 🖥️ **Bảng quản trị nền tối hiện đại & Cập nhật trực tuyến**
  - Giao diện Web UI dùng ngay, theo dõi sức khỏe dịch vụ, hạn mức từng tài khoản, gia hạn toàn bộ pool 1 chạm, xem lịch sử tác vụ, thư viện media và thử nghiệm API trực tiếp.
  - Danh sách video trong thư viện media tải lười ảnh thu nhỏ JPEG (tạo bằng FFmpeg và lưu đệm tại `data/thumbnails/`), chỉ tải tệp video gốc khi bấm mở xem.
  - Kiểm tra phiên bản trên GitHub và hỗ trợ nhấn **「⚡ Nâng cấp & khởi động lại」** để kéo mã nguồn mới từ kho GitHub (tự động giữ nguyên `.env` và `data/`).

---

## 🚀 Triển khai nhanh

### Cách 1: Docker Compose (Khuyên dùng, chạy ngay bằng 1 lệnh)

1. **Clone mã nguồn và vào thư mục dự án**:
   ```bash
   git clone https://github.com/HadesDev99/muse2api.git
   cd muse2api
   ```

2. **Cấu hình biến môi trường (tùy chọn)**:
   ```bash
   cp .env.example .env
   # Chỉnh sửa .env theo nhu cầu, nên đặt MUSE2API_KEY thành khóa quản trị riêng của bạn
   ```

   Docker Compose sẽ đọc `MUSE2API_KEY` từ tệp `.env`.

3. **Khởi chạy container**:
   ```bash
   docker compose up -d
   ```

4. **Mở bảng quản trị**:
   Truy cập trên trình duyệt: `http://<IP-máy-chủ>:18610/admin` và dán `MUSE2API_KEY` vào ô góc trên bên phải.

---

### Cách 2: Triển khai trực tiếp trên VPS (Ubuntu / Debian)

1. **Cài đặt các gói hệ thống & Chromium**:
   ```bash
   sudo apt-get update
   sudo apt-get install -y chromium ffmpeg fonts-wqy-zenhei python3 python3-pip python3-venv
   ```

2. **Thiết lập môi trường ảo Python**:
   ```bash
   cd /opt/muse2api
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```

3. **Cấu hình dịch vụ systemd**:
   ```bash
   sudo cp deploy/muse2api.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now muse2api
   ```

4. **Cấu hình Nginx Reverse Proxy (Quan trọng: tránh lỗi 502 timeout và giật stream)**:
   Khi dùng Nginx / aaPanel / 1Panel, bắt buộc tăng `proxy_read_timeout` lên `600s` và tắt `proxy_buffering` (xem chi tiết tại `deploy/nginx.example.conf`):
   ```nginx
   location / {
       proxy_pass http://127.0.0.1:18610;
       proxy_read_timeout 600s;      # Tránh Nginx báo 502 Bad Gateway khi tạo ảnh/video lâu
       proxy_send_timeout 600s;
       proxy_buffering off;          # Đảm bảo SSE streaming trả chữ ngay lập tức
       client_max_body_size 200M;    # Hỗ trợ tải lên tệp tham chiếu video/âm thanh dung lượng lớn
       proxy_set_header Host $host;
       proxy_set_header X-Real-IP $remote_addr;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
   }
   ```

### Lưu ý triển khai trên VPS RAM nhỏ / Gateway tách Key phía trước

Kinh nghiệm đo thực tế trên VPS 2 vCPU / 2 GB RAM (v1.6.12, systemd):

- **Chỉ lắng nghe `127.0.0.1` và bọc thêm một lớp proxy xác thực bằng key riêng.** Các endpoint `/admin` và `/v1` dùng chung `MUSE2API_KEY`, nếu phát `MUSE2API_KEY` cho bên thứ ba thì họ sẽ có toàn quyền quản trị. Hãy để reverse proxy kiểm tra key phía trước (`MUSE_FRONT_KEY`), đổi sang `MUSE2API_KEY` nội bộ rồi mới chuyển tiếp; chỉ mở `/v1/*` (và `/v1/media/*` miễn key), các đường dẫn khác trả 404. Ví dụ Caddy:
  ```caddyfile
  api.example.com {
    @media {
      method GET HEAD
      path /v1/media/*
    }
    handle @media {
      reverse_proxy 127.0.0.1:18610
    }
    @authed {
      path /v1/*
      header Authorization "Bearer {$MUSE_FRONT_KEY}"
    }
    handle @authed {
      reverse_proxy 127.0.0.1:18610 {
        header_up Authorization "Bearer {$MUSE2API_KEY}"
        flush_interval -1
        transport http {
          read_timeout 720s
        }
      }
    }
    handle {
      respond 404
    }
  }
  ```
  Mở trang quản trị qua SSH tunnel: `ssh -L 18610:127.0.0.1:18610 <máy-chủ>`, sau đó vào `http://127.0.0.1:18610/admin`.
- **Không mở trang quản trị với `?key=` trên URL.** Hãy mở thẳng `/admin` rồi dán key vào ô nhập trên trang (lưu trong `localStorage` của trình duyệt), tránh để `?key=` lọt vào access log hoặc lịch sử trình duyệt.
- **Nếu dùng lại ảnh do chính dịch vụ này tạo làm ảnh tham chiếu, hãy truyền dưới dạng Data URL.** URL ảnh tham chiếu chỉ cho phép địa chỉ công khai (chống SSRF), nên truyền `http://127.0.0.1:18610/v1/media/xxx.webp` hay IP nội bộ sẽ bị từ chối. Hãy tải về rồi chuyển thành `data:image/webp;base64,...` (chỉ bật `MUSE2API_REF_IMAGE_PRIVATE_FETCH=1` nếu triển khai nội bộ tin cậy tuyệt đối).
- **`POST /v1/images/tasks` trả về HTTP 202 là đã tiếp nhận thành công**, hãy dùng `GET /v1/images/tasks/{id}` để lấy kết quả; `POST /v1/videos` trả về 200 với `status: queued`, polling qua `GET /v1/videos/{id}`.
- **Đặt mức đồng thời phù hợp số tài khoản và RAM.** Khi không đặt `MUSE2API_CONCURRENCY`, mặc định trong `config.py` là `8` (trong `.env.example` là `2`). Mỗi lượt chat hoặc tạo media đều chiếm độc quyền 1 tài khoản; nếu chỉ có 1 tài khoản thì dù đặt concurrency cao hơn vẫn chạy tuần tự mà lại tốn RAM. Trên máy 2 GB (Chromium chạy nền tốn ~600 MB, đỉnh ~870 MB), nên đặt `1`, tạo thêm swap và thiết lập `OOMScoreAdjust=600` trong systemd.
- **Đặt `MUSE2API_MANAGED_DEPLOYMENT=1` nếu khóa phiên bản cố định**: nút nâng cấp trực tuyến trên trang quản trị sẽ từ chối (409) để cập nhật thủ công bằng Git hoặc rebuild Docker image.
- **`usage` mặc định bằng 0**: giao diện web muse.ai không trả về số token. Nếu cần đếm lưu lượng, hãy đếm theo lượt gọi ở tầng gateway hoặc xem phần trăm hạn mức tuần qua `POST /admin/accounts/{id}/quota`.

---

## 🧩 Nhập tài khoản (Chrome Extension / Tampermonkey Userscript)

> **Lưu ý nâng cấp tiện ích thủ công: Chrome/Edge Extension tối thiểu 1.0.3, Tampermonkey Userscript tối thiểu 1.1.2.**
> Cập nhật máy chủ không tự động cập nhật tiện ích đã giải nén. Hãy tải gói ZIP mới từ trang quản trị (`/admin/extension`), ghi đè vào thư mục tiện ích cũ rồi nhấn **Tải lại (Reload)** trong `chrome://extensions` / `edge://extensions` (làm riêng cho từng profile trình duyệt). Chỉ `hatch_sess` là cookie bắt buộc; thiếu `hatch_vml` hoặc `hatch_gw` không chặn việc nhập tài khoản. Sau khi nhập hãy nhấn **Thử** tài khoản trên trang quản trị.

### Cách A: Tiện ích Chrome / Edge
Dự án tích hợp sẵn tiện ích Chrome trong thư mục `extension/` giúp bỏ qua bước bắt gói tin F12 rườm rà:

1. Mở Chrome / Edge, truy cập `chrome://extensions`, bật công tắc **Chế độ dành cho nhà phát triển (Developer mode)** ở góc trên bên phải.
2. Nhấn **Tải tiện ích đã giải nén (Load unpacked)** và chọn thư mục `extension` của dự án (hoặc tải file zip từ trang quản trị rồi giải nén).
3. Đăng nhập [muse.ai](https://muse.ai/) trên trình duyệt đó cho tới khi thấy giao diện chat.
4. Nhấn biểu tượng tiện ích trên thanh công cụ, điền địa chỉ dịch vụ (ví dụ `http://1.2.3.4:18610`) và `MUSE2API_KEY`.
5. Nhấn **「Đọc và nhập」** để đồng bộ ngay vào pool tài khoản!

### Cách B: Tampermonkey Userscript (Không cần bật Developer mode)
Phù hợp cho người dùng không muốn cài tiện ích giải nén hoặc dùng Firefox / Safari:

👉 **[⚡ Nhấn để cài đặt nhanh Tampermonkey Script (Raw UserJS)](https://raw.githubusercontent.com/HadesDev99/muse2api/main/tools/muse2api_cookie_importer.user.js)**

1. Cài đặt tiện ích [Tampermonkey](https://www.tampermonkey.net/) trên trình duyệt.
2. Nhấn vào liên kết cài đặt nhanh ở trên, Tampermonkey sẽ tự mở cửa sổ cài đặt — nhấn **Install / Cài đặt**.
3. Mở trang [muse.ai](https://muse.ai/), ở góc dưới bên phải sẽ xuất hiện nút nổi **「⚡」**, nhấn vào để mở bảng cấu hình và đẩy Cookie trực tiếp vào pool (có tự sao chép dự phòng vào clipboard).

---

## 📖 Ví dụ gọi API

### Proxy riêng cho từng tài khoản (Per-account proxy)

Tại danh sách tài khoản trên trang quản trị, nhấn nút **Proxy** bên cạnh tài khoản:

1. Chọn **Dùng proxy riêng**, dán trực tiếp URL đầy đủ, ví dụ `socks5://your-user:your-password@proxy.example.com:1080`. Tên đăng nhập và mật khẩu sẽ tự được tách; hoặc mở mục nhập thủ công để điền rời.
2. Nhấn **Kiểm tra kết nối** ngay mà không cần lưu trước. Kết quả sẽ hiển thị riêng trạng thái kết nối proxy, IP đầu ra và trạng thái phiên Muse. Sau khi kiểm tra ổn định, nhấn **Lưu** để áp dụng cho các yêu cầu tiếp theo.
3. Nhấn thêm nút **Thử** của tài khoản để xác minh trình duyệt mở được ô nhập chat trên muse.ai.

Hỗ trợ proxy HTTP (tùy chọn Basic auth) và SOCKS5 (`http://`, `socks5://`, `socks5h://`). Proxy SOCKS5 phân giải tên miền qua proxy và hỗ trợ trang HTTPS bình thường. **Chưa hỗ trợ trực tiếp proxy HTTPS, VLESS, VMess hay link subscription** — nếu dùng Clash/Mihomo hãy điền cổng HTTP hoặc SOCKS5 mà máy chủ triển khai truy cập được (`127.0.0.1:7890` là localhost của máy chủ chạy muse2api, không phải máy cá nhân). Nếu proxy lỗi hoặc sai xác thực, hệ thống sẽ báo lỗi chứ **không âm thầm chuyển sang kết nối trực tiếp**.

Ví dụ API quản trị proxy (yêu cầu Bearer Key):

```http
PATCH /admin/accounts/{account_id}
Content-Type: application/json
Authorization: Bearer <MUSE2API_KEY>

{
  "proxy": {
    "server": "http://proxy.example.com:8080",
    "username": "your-proxy-user",
    "password": "your-proxy-password"
  }
}
```

Bỏ qua trường `proxy` để giữ nguyên; gửi `{"proxy": null}` để gỡ proxy. `POST /admin/accounts` cũng nhận cùng cấu trúc `proxy`. Mật khẩu được lưu tại `data/accounts.json` và không bao giờ trả ngược ra API hay log.

```http
POST /admin/accounts/{account_id}/proxy/test
Authorization: Bearer <MUSE2API_KEY>
```

Gửi body rỗng để kiểm tra proxy đã lưu; hoặc gửi `{"proxy":{"server":"socks5://your-user:your-password@proxy.example.com:1080"}}` để kiểm tra nháp mà không ghi đè cấu hình đang lưu (`tested_saved_proxy=false`).

---

Tất cả các API được bảo vệ đều cần gửi Header:
```http
Authorization: Bearer <MUSE2API_KEY_CỦA_BẠN>
```

### 1. Hội thoại (Chat Completions)

```bash
curl -X POST "http://localhost:18610/v1/chat/completions" \
  -H "Authorization: Bearer m2a_your_secret_key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [
      {"role": "user", "content": "Viết một đoạn thơ ngắn về thành phố đêm mưa neon cyberpunk"}
    ],
    "stream": false
  }'
```

### 2. Tạo ảnh từ văn bản (Image Generation)

```bash
curl -X POST "http://localhost:18610/v1/images/generations" \
  -H "Authorization: Bearer m2a_your_secret_key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-image",
    "prompt": "Chú chó Shiba mặc đồ phi hành gia phản trọng lực, ánh sáng điện ảnh, 8k",
    "size": "16:9",
    "response_format": "url"
  }'
```

**Ví dụ phản hồi**:
```json
{
  "created": 1790148495,
  "data": [
    {
      "revised_prompt": "Chú chó Shiba mặc đồ phi hành gia phản trọng lực, ánh sáng điện ảnh, 8k",
      "url": "http://localhost:18610/v1/media/img_abc123.webp",
      "kind": "image",
      "bytes": 54210
    }
  ]
}
```

Khi dùng nhiều ảnh tham chiếu, truyền qua mảng `images` (tối đa 10 tệp; mỗi tệp tối đa 40 MiB, tổng tối đa 100 MiB). Không dùng chung `images` với trường đơn ảnh cũ `image` / `reference_image`:

```bash
curl -X POST "http://localhost:18610/v1/images/generations" \
  -H "Authorization: Bearer m2a_your_secret_key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-image",
    "prompt": "Kết hợp chủ thể từ ảnh đầu tiên với bảng màu từ ảnh thứ hai thành poster",
    "images": [
      {"url": "https://example.com/subject.png"},
      {"url": "https://example.com/style.png"}
    ],
    "response_format": "url"
  }'
```

Với `/v1/images/edits` dạng multipart, có thể truyền lặp lại trường `image`:

```bash
curl -X POST "http://localhost:18610/v1/images/edits" \
  -H "Authorization: Bearer m2a_your_secret_key" \
  -F "prompt=Kết hợp hai ảnh tham chiếu để tạo ảnh mới" \
  -F "image=@subject.png" \
  -F "image=@style.png"
```

### 3. Tạo video từ văn bản / hình ảnh (Videos)

- **Bước 1: Tạo tác vụ**
  ```bash
  curl -X POST "http://localhost:18610/v1/videos" \
    -H "Authorization: Bearer m2a_your_secret_key" \
    -H "Content-Type: application/json" \
    -d '{
      "prompt": "Lá phong vàng rơi nhẹ trong gió thu, ánh nắng xuyên qua tán cây",
      "duration": 5,
      "size": "16:9"
    }'
  ```
  Trả về ID tác vụ: `{"id": "task_xyz789", "status": "queued"}`

  Có thể truyền nhiều ảnh tham chiếu có thứ tự qua mảng `images`:
  ```bash
  curl -X POST "http://localhost:18610/v1/videos" \
    -H "Authorization: Bearer m2a_your_secret_key" \
    -H "Content-Type: application/json" \
    -d '{
      "prompt": "Cho chủ thể ở ảnh đầu chuyển động trong bối cảnh và màu sắc của ảnh thứ hai",
      "images": [
        {"url": "https://example.com/start.png"},
        {"url": "https://example.com/style.png"}
      ],
      "duration": 6,
      "size": "16:9"
    }'
  ```

- **Bước 2: Kiểm tra tiến độ tác vụ**
  ```bash
  curl "http://localhost:18610/v1/videos/task_xyz789" \
    -H "Authorization: Bearer m2a_your_secret_key"
  ```
  Khi hoàn tất sẽ trả về:
  ```json
  {
    "id": "task_xyz789",
    "status": "succeeded",
    "progress": 100,
    "result": {
      "url": "http://localhost:18610/v1/media/vid_xyz789.mp4"
    }
  }
  ```

---

## 🎞️ Tư liệu tham chiếu: Ảnh / Video / Âm thanh / Tài liệu

Các endpoint tạo ảnh, chỉnh sửa ảnh, tác vụ ảnh và video đều hỗ trợ đính kèm tư liệu tham chiếu theo đúng giới hạn của trang web muse.ai:

| Hạng mục | Giới hạn |
|---|---|
| Số lượng | Tối đa 10 tệp mỗi lần (tổng mọi trường) |
| Dung lượng | Mỗi tệp tối đa 40 MiB; tổng tối đa 100 MiB |
| Ảnh | jpg / png / gif / webp / heic / heif / avif |
| Video | mp4 / mov / webm / 3gp, thời lượng không quá 120 giây |
| Âm thanh | mp3 / wav / m4a / ogg / flac / aac / opus |
| Tài liệu | pdf / doc / docx |

- Các trường JSON: `images` (có thể trộn nhiều loại tệp), `videos`, `audios`, `files` — được tải lên theo đúng thứ tự; mỗi phần tử có thể là URL, Data URL, Base64 hoặc object `{"url": ...}` / `{"video_url": ...}` / `{"audio_url": ...}`.
- Multipart trên `/v1/images/edits` có thể gửi lặp lại các trường `image`, `video`, `audio`, `file`.
- Với tác vụ video, nếu tệp đầu tiên là ảnh thì nó làm khung hình khởi đầu chính; thành phẩm trả về được lọc theo hash nội dung để không bao giờ trả nhầm lại chính tệp tham chiếu vừa tải lên.

```bash
curl -X POST "http://localhost:18610/v1/videos" \
  -H "Authorization: Bearer m2a_your_secret_key" \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "Tham khảo nhịp chuyển động máy quay của video và cảm xúc âm thanh để tạo cảnh đêm thành phố mới",
    "videos": [{"url": "https://example.com/ref.mp4"}],
    "audios": [{"url": "https://example.com/bgm.mp3"}],
    "duration": 8,
    "size": "16:9"
  }'
```

Khi dùng Nginx reverse proxy, cần tăng `client_max_body_size` lên khoảng `200M` để không bị lỗi 413 khi tải tư liệu lớn.

---

## ⚙️ Danh sách biến môi trường

| Tên biến | Mặc định | Mô tả |
|---|---|---|
| `MUSE2API_KEY` | Tự sinh | Khóa xác thực trang quản trị & API (bắt đầu bằng `m2a_`) |
| `MUSE2API_HOST` | `127.0.0.1` | IP lắng nghe (trong Docker đặt `0.0.0.0`) |
| `MUSE2API_PORT` | `18610` | Cổng chạy dịch vụ |
| `MUSE2API_PUBLIC_BASE` | `Trống` | Tiền tố URL công khai; để trống sẽ tự nhận theo trình duyệt |
| `MUSE2API_CHROMIUM` | `chromium` | Đường dẫn tệp thực thi Chromium/Chrome |
| `MUSE2API_CDP_PORT` | `19210` | Cổng giao tiếp CDP nội bộ |
| `MUSE2API_CONCURRENCY` | `2` | Số tác vụ tạo nội dung đồng thời tối đa |
| `MUSE2API_IMAGE_TIMEOUT` | `240` | Giới hạn thời gian tạo ảnh (giây) |
| `MUSE2API_VIDEO_TIMEOUT` | `600` | Giới hạn thời gian tạo video (giây) |
| `MUSE2API_CHAT_TIMEOUT` | `300` | Giới hạn thời gian hội thoại (giây) |
| `MUSE2API_BUSY_RETRIES` | `3` | Số lần tự động thử lại khi muse.ai báo quá tải / 503 / tạm thời không khả dụng (`0` = tắt) |
| `MUSE2API_BUSY_RETRY_DELAY` | `20` | Số giây chờ trước khi thử lại |
| `MUSE2API_BUSY_RETRY_MIN_REMAINING` | `180` | Nếu thời gian còn lại ít hơn ngưỡng này (+ thời gian chờ) sẽ không thử lại nữa |
| `MUSE2API_VIDEO_HEDGE` | `1` | Khi muse.ai mới gặp lỗi quá tải/503 gần đây, chạy song song video trên 2 tài khoản rảnh (`0` = tắt) |
| `MUSE2API_VIDEO_HEDGE_WINDOW` | `1200` | Thời gian (giây) duy trì chế độ chạy song song sau lần gặp quá tải gần nhất |
| `MUSE2API_VIDEO_HEDGE_LEASE_TIMEOUT` | `5` | Thời gian tối đa chờ tài khoản rảnh thứ 2; quá hạn sẽ chỉ chạy 1 luồng |
| `MUSE2API_REF_IMAGE_LOCAL_FILES` | `0` | Mặc định cấm đọc đường dẫn tệp nội bộ trên máy chủ; chỉ bật `1` ở môi trường tin cậy |
| `MUSE2API_REF_IMAGE_PRIVATE_FETCH` | `0` | Mặc định chỉ cho phép tải URL công khai (chống SSRF/DNS rebinding); chỉ bật `1` nếu cần gọi IP nội bộ |
| `MUSE2API_ESTIMATE_USAGE` | `0` | `usage` mặc định là 0; đặt `1` để ước lượng token theo số ký tự và thêm header `X-Muse2api-Usage: estimated` |
| `MUSE2API_REPOSITORY` | `HadesDev99/muse2api` | Kho GitHub dùng để kiểm tra cập nhật & nâng cấp trực tuyến |
| `MUSE2API_REPO_REF` | `main` | Nhánh GitHub dùng để kiểm tra cập nhật |
| `MUSE2API_MANAGED_DEPLOYMENT` | `0` | Đặt `1` để khóa nút nâng cấp trong container (chỉ cập nhật qua build image) |

Kiểm tra an toàn ảnh tham chiếu (offline, mô phỏng DNS và HTTP):

```bash
python tests/test_ref_image_safety.py
```

---

## 🔒 Cam kết bảo mật & Quyền riêng tư

- **Không rò rỉ dữ liệu**: Toàn bộ dữ liệu (Cookie tài khoản, hàng đợi tác vụ, tệp media) được lưu cục bộ trong thư mục `data/`, không gửi telemetry hay qua bất kỳ máy chủ trung gian nào.
- **Tuân thủ mã nguồn mở**: Dự án chỉ phục vụ mục đích nghiên cứu kỹ thuật, tự động hóa vận hành và kiểm thử. Không sử dụng cho các mục đích vi phạm điều khoản dịch vụ của nền tảng hoặc pháp luật hiện hành.

---

## 👥 Ghi nhận đóng góp (Upstream Contributors)

Cảm ơn các nhà phát triển từ kho gốc [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api):

- 🌟 **[@cpt-kenvie](https://github.com/cpt-kenvie)** (PR [#2](https://github.com/czg86389-hub/muse2api/pull/2)) — Sửa lỗi Docker Compose đọc `.env`
- 🌟 **[@djs-91](https://github.com/djs-91)** (PR [#9](https://github.com/czg86389-hub/muse2api/pull/9)) — Sửa lỗi Base URL khi chưa cấu hình `MUSE2API_PUBLIC_BASE`
- 🌟 **[@toby-bridges](https://github.com/toby-bridges)** (PR [#8](https://github.com/czg86389-hub/muse2api/pull/8)) — Tương thích giao diện tiếng Trung của muse.ai, sửa xác nhận tệp đính kèm & phát hiện Stop
- 🌟 **[@LF2023](https://github.com/LF2023)** (PR [#18](https://github.com/czg86389-hub/muse2api/pull/18)) — Sửa lỗi bắt nhầm ảnh bìa tĩnh thay cho video
- 🌟 **[@wuliaolaozi](https://github.com/wuliaolaozi)** (PR [#27](https://github.com/czg86389-hub/muse2api/pull/27)) — Hỗ trợ đọc hạn mức đa ngôn ngữ (Trung/Anh)
- 🌟 **[@CarloCPP](https://github.com/CarloCPP)** (PR [#6](https://github.com/czg86389-hub/muse2api/pull/6), [#26](https://github.com/czg86389-hub/muse2api/pull/26)) — Đóng góp Tampermonkey userscript và đơn giản hóa cookie bắt buộc
- 🌟 **[@gr219](https://github.com/gr219)** (PR [#31](https://github.com/czg86389-hub/muse2api/pull/31)) — Hỗ trợ đa ngôn ngữ cho trang quản trị và tiện ích Chrome
- 🌟 **[@Yeadon8888](https://github.com/Yeadon8888)** (PR [#32](https://github.com/czg86389-hub/muse2api/pull/32), [#60](https://github.com/czg86389-hub/muse2api/pull/60)) — Hỗ trợ nhiều ảnh tham chiếu có thứ tự và giữ lại cookie xoay vòng
- 🌟 **[@pandalaohe](https://github.com/pandalaohe)** (PR [#24](https://github.com/czg86389-hub/muse2api/pull/24)) — Chính sách bảo mật tệp nội bộ / URL riêng tư và chống DNS rebinding
- 🌟 **[@QuartzWarrior](https://github.com/QuartzWarrior)** (PR [#25](https://github.com/czg86389-hub/muse2api/pull/25)) — Proxy HTTP độc lập cho từng tài khoản và bộ kiểm thử cách ly
- 🌟 **[@Roins-hub](https://github.com/Roins-hub)** (PR [#40](https://github.com/czg86389-hub/muse2api/pull/40)) — Tương thích ô nhập mới của Muse và tư liệu video/âm thanh/tài liệu
- 🌟 **[@WXJJ0520](https://github.com/WXJJ0520)** (PR [#48](https://github.com/czg86389-hub/muse2api/pull/48)) — Khoanh vùng nút gửi trong composer hiện tại và kiểm thử Chromium
- 🌟 **[@ALight777](https://github.com/ALight777)** (PR [#51](https://github.com/czg86389-hub/muse2api/pull/51), [#55](https://github.com/czg86389-hub/muse2api/pull/55), [#57](https://github.com/czg86389-hub/muse2api/pull/57), [#58](https://github.com/czg86389-hub/muse2api/pull/58)) — Cách ly kho cookie theo cửa sổ, hàng đợi riêng, báo cáo phiên bản chính xác, ảnh thu nhỏ video
- 🌟 **[@Aster110](https://github.com/Aster110)** (PR [#66](https://github.com/czg86389-hub/muse2api/pull/66), [#67](https://github.com/czg86389-hub/muse2api/pull/67)) — Hướng dẫn VPS RAM nhỏ và ước lượng usage (`MUSE2API_ESTIMATE_USAGE`)
- 🌟 **[@hikenshi](https://github.com/hikenshi)** (Issue [#68](https://github.com/czg86389-hub/muse2api/issues/68)) — Phát hiện và xử lý triệt để tiến trình zombie Chromium / `chrome_crashpad` trong Docker

---

## 📄 Giấy phép

Dự án phát hành theo giấy phép [MIT License](LICENSE).

---

## Ghi chú kỹ thuật bổ sung

### Kiểm thử hồi quy chọn media
Kiểm tra trường hợp ảnh tham chiếu tải lên bị nhận nhầm là kết quả đầu ra. Chạy offline với DOM giả lập, không tiêu tốn hạn mức:
```bash
python tests/test_media_selection.py
```

### v1.5.2: Tạo ảnh thời gian dài sau Reverse Proxy / CDN
Với môi trường có CDN/proxy dễ ngắt kết nối dài, sử dụng quy trình gửi ngắn + polling:
1. `POST /v1/images/tasks` (có thể kèm header `Idempotency-Key`, hoặc truyền `async=true` cho `/v1/images/generations` & `/v1/images/edits`).
2. Nhận HTTP 202 kèm `id`, gọi `GET /v1/images/tasks/{id}` mỗi 3 giây.
3. Đọc kết quả khi `status=completed`, hoặc lỗi khi `status=failed`. Không gửi lại `POST` chỉ vì một lần `GET` bị timeout.

```bash
python tests/test_async_images.py
python tests/test_vm_wait.py engine.py --assert
```

### v1.5.3: Xử lý sự cố trạng thái tài khoản
- `/api/session HTTP 401`: Phiên bị từ chối xác thực. Đăng nhập lại trên muse.ai rồi nhập lại Cookie.
- `HTTP 403`: Bị chặn truy cập theo IP/khu vực/quyền tài khoản (không hẳn do Cookie hết hạn). Kiểm tra lại mạng/proxy của máy chủ.
- `HTTP 429`, `5xx`, timeout hoặc phản hồi không phải JSON: giữ nguyên trạng thái trước đó của tài khoản và ghi chẩn đoán vào cột Ghi chú.

Kiểm thử hồi quy sức khỏe phiên (offline):
```bash
python tests/test_session_health.py
```

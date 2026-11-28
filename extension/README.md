Tiện ích nhập Cookie Muse2API —— Hướng dẫn cài đặt
=====================================================

Tiện ích này chỉ làm một việc duy nhất: đồng bộ Cookie đăng nhập muse.ai
từ trình duyệt của bạn lên dịch vụ muse2api. Không cần cài Python, không cần mở terminal.


1. Giải nén
-----------
Giải nén tệp muse2api-extension.zip vào một thư mục cố định để không bị xóa nhầm, ví dụ:

    Windows : D:\muse2api-extension
    macOS   : ~/Documents/muse2api-extension

Sau khi giải nén, bên trong phải có các tệp manifest.json, popup.html, popup.js và thư mục _locales.


2. Cài đặt trên Chrome / Edge
-----------------------------
Chrome:
  1. Nhập  chrome://extensions  vào thanh địa chỉ rồi nhấn Enter
  2. Bật công tắc "Chế độ dành cho nhà phát triển" (Developer mode) ở góc trên bên phải
  3. Nhấn "Tải tiện ích đã giải nén" (Load unpacked) ở góc trên bên trái
  4. Chọn thư mục vừa giải nén ở bước 1 (không chọn từng tệp lẻ bên trong)
  5. Biểu tượng mảnh ghép xuất hiện trên thanh công cụ, bạn có thể ghim (pin) lại để tiện sử dụng

Edge:
  1. Nhập  edge://extensions  vào thanh địa chỉ rồi nhấn Enter
  2. Bật "Chế độ nhà phát triển" (Developer mode) ở góc dưới bên trái
  3. Nhấn "Tải giải nén" (Load unpacked)
  4. Các bước còn lại tương tự như trên

Các trình duyệt nhân Chromium khác (Brave / Vivaldi / Cốc Cốc, v.v.) thao tác tương tự.


3. Cách sử dụng
---------------
1. Mở https://muse.ai/ trên trình duyệt này và đăng nhập cho tới khi vào được giao diện chat.
2. Vào trang quản trị muse2api, ở đầu tab "Pool tài khoản", sao chép BASE URL và API Key.
3. Nhấn vào biểu tượng tiện ích trên thanh công cụ trình duyệt và điền 2 thông tin trên (chỉ cần nhập một lần, tiện ích sẽ tự lưu).
4. Trong đúng cửa sổ đang đăng nhập Muse, nhấn "Đọc và nhập". Nếu dùng cửa sổ Ẩn danh/InPrivate, cần bật tùy chọn "Cho phép ở chế độ ẩn danh" trong phần chi tiết của tiện ích.
5. Kiểm tra dòng "Nguồn Cookie" trong kết quả xem có đúng cửa sổ mong muốn không, sau đó vào trang quản trị nhấn "Thử" tài khoản. Nhập thành công chỉ nghĩa là đã lưu phiên, chưa đại diện cho phiên đã được xác minh hợp lệ.


4. Câu hỏi thường gặp (FAQ)
---------------------------
Hỏi: Đã đăng nhập ở cửa sổ Ẩn danh nhưng lại nhập nhầm tài khoản cửa sổ thường, hoặc kiểm tra báo /api/session HTTP 401?
Đáp: Bản 1.0.2 trở về trước chưa chọn kho Cookie theo từng cửa sổ nên có thể đọc nhầm phiên cũ ở cửa sổ thường.
     Hãy tải bản 1.0.3 từ trang quản trị Muse2API, ghi đè vào thư mục tiện ích cũ và nhấn Tải lại; sau đó thử lại ngay tại cửa sổ đang đăng nhập Muse.
     Bản 1.0.3 sẽ dừng lại nếu không tìm thấy kho lưu trữ tương ứng chứ không tự lấy nhầm cửa sổ khác. Phiên đã đăng xuất vẫn cần đăng nhập lại trên trang chủ.

Hỏi: Báo "Không đọc được Cookie của muse.ai"?
Đáp: Nghĩa là trình duyệt này chưa đăng nhập muse.ai. Hãy mở https://muse.ai/ và đăng nhập trước.

Hỏi: Báo "thiếu mục cốt lõi: hatch_sess"?
Đáp: Tương tự trên — quá trình đăng nhập chưa hoàn tất. Đảm bảo đã vào tới giao diện chat rồi mới nhấn.

Hỏi: Báo "API Key không đúng (dịch vụ trả về 401)"?
Đáp: Quay lại trang quản trị sao chép lại API Key. Lưu ý Key bắt đầu bằng m2a_.

Hỏi: Báo lỗi CORS / lỗi mạng?
Đáp: Kiểm tra lại địa chỉ dịch vụ xem có đúng http/https và dịch vụ có đang mở hay không
     (thử mở trực tiếp địa chỉ_dịch_vụ/admin trên trình duyệt).

Hỏi: Tiện ích có gửi Cookie của tôi đi nơi khác không?
Đáp: Không. Tiện ích chỉ dùng quyền cookies, storage và activeTab; toàn bộ mã nguồn nằm trong popup.js,
     bạn có thể tự kiểm tra: nó chỉ gửi một yêu cầu POST tới đúng địa chỉ dịch vụ bạn điền, không gửi đi đâu khác.


5. Gỡ cài đặt
-------------
Vào chrome://extensions → tìm "Muse2API Nhập Cookie" → nhấn Xóa (Remove).

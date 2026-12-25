# Hàng đợi độc lập và giới hạn thời gian tạo nội dung

Ngân sách thời gian tạo ảnh/video chỉ bắt đầu được tính sau khi tác vụ đã giành được cả slot đồng thời lẫn tài khoản. Thời gian chờ slot/tài khoản ban đầu và thời gian chờ đổi tài khoản khi thử lại được tính vào ngân sách hàng đợi riêng, không trừ vào thời gian tạo.

Trong bảng quản trị `/admin`, tab **Cài đặt** cho phép chỉnh nóng `queue_timeout` và `max_concurrency` (`1` đến `1000`) qua `GET/PUT /admin/runtime-settings` (lưu nguyên tử vào `data/runtime-settings.json`, đồng thời vẫn giữ tương thích ngược với `GET/PUT /admin/generation-queue`). Giá trị `queue_timeout: 0` nghĩa là chờ không giới hạn; thay đổi mới áp dụng ngay cho các tác vụ gửi sau đó.

Bản ghi tác vụ lưu lại tài khoản, số lần thử, lỗi gốc, thời gian chờ hàng đợi (`queue_elapsed`), thời gian tạo thực tế và tổng thời gian đã trôi qua. Lỗi gốc từ upstream không bị ghi đè khi hết hạn chờ thử lại.

Trên Studio (`web/src/lib/studioPoll.ts`), bộ polling cũng tách riêng ngân sách chờ hàng đợi (`queue_timeout`) với ngân sách xử lý thực (`video_timeout` / `image_timeout`) để các tác vụ xếp hàng song song lâu không bị cắt sớm ở trình duyệt. Với API bất đồng bộ (`/v1/videos` và `/v1/images/tasks`), hãy tiếp tục kiểm tra định kỳ theo ID tác vụ hiện có thay vì gửi lại yêu cầu mới khi gặp lỗi mạng tạm thời.

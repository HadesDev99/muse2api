# Hàng đợi độc lập và giới hạn thời gian tạo nội dung

Ngân sách thời gian tạo ảnh/video chỉ bắt đầu được tính sau khi tác vụ đã giành được cả slot đồng thời lẫn tài khoản. Thời gian chờ slot/tài khoản ban đầu và thời gian chờ đổi tài khoản khi thử lại sẽ tính vào ngân sách hàng đợi riêng, không trừ vào thời gian tạo.

Bảng quản trị Pool tài khoản cho phép chỉnh thời hạn chờ hàng đợi độc lập. API có xác thực `GET/PUT /admin/generation-queue` đọc hoặc lưu `{ "queue_timeout": 3600 }` vào `data/generation-queue.json`; giá trị `0` nghĩa là chờ không giới hạn. Thay đổi mới sẽ áp dụng cho các tác vụ tạo mới sau đó. Các thiết lập timeout tạo ảnh/video hiện tại vẫn giữ nguyên.

Bản ghi tác vụ lưu lại tài khoản, số lần thử, lỗi gốc, thời gian chờ hàng đợi, thời gian tạo thực tế và tổng thời gian đã trôi qua. Lỗi gốc từ upstream sẽ không bị ghi đè khi hết hạn chờ thử lại. Các bản ghi tác vụ cũ vẫn giữ nguyên cách hiển thị thời gian trước đây.

Tác vụ video chạy bất đồng bộ. Với các tác vụ tạo ảnh có thể phải chờ lâu hơn timeout của HTTP client, hãy dùng `/v1/images/tasks` và kiểm tra định kỳ theo ID tác vụ hiện có; không gửi lại yêu cầu mới chỉ vì một lần polling bị timeout.

# Báo cáo phiên bản đang cài và cập nhật thủ công

Kiểm tra phiên bản sẽ báo cáo riêng rẽ `version.json` đã cài cùng commit cục bộ với trạng thái từ xa đã cấu hình. Thao tác kiểm tra chỉ đọc — không tự động tải mã nguồn, không tự khởi động lại, không đánh dấu bản cài đặt chưa xác minh là mới nhất, và không tự thay SHA cục bộ bằng HEAD từ xa. Nếu kiểm tra thất bại sẽ trả về trạng thái chưa xác nhận (`unknown`).

`MUSE2API_REPOSITORY` mặc định là `HadesDev99/muse2api`; `MUSE2API_REPO_REF` mặc định là `main`. Các bản fork có thể ghi đè cả hai biến này. Khi build Docker image, truyền `--build-arg BUILD_SHA=$(git rev-parse HEAD)` để nhúng thông tin commit cố định (ưu tiên cao hơn tệp `.installed_sha` cũ). Đặt `MUSE2API_MANAGED_DEPLOYMENT=1` cho các môi trường triển khai qua image quản lý tập trung; khi đó nâng cấp trực tiếp trong container sẽ bị từ chối và giao diện sẽ hướng dẫn cập nhật qua build image.

Nâng cấp thủ công từ mã nguồn sẽ ghim đúng một full commit SHA đã xác minh, kiểm tra kết quả lệnh Git, giữ nguyên `.env` và `data/`, và chỉ ghi lại SHA đã cài sau khi thành công. Hệ thống sẽ từ chối nâng cấp khi đang có tác vụ chạy hoặc chờ trong hàng đợi.

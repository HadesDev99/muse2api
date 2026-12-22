import type { Lang } from "./types.ts"
import { sanitizeDisplayText } from "./utils.ts"

const LANG_STORE = "muse2api_lang"

export function loadInitialLang(): Lang {
  try {
    const v = localStorage.getItem(LANG_STORE)
    if (v === "vi" || v === "en" || v === "zh") return v
  } catch {
    // Ignore storage errors
  }
  return "vi"
}

export function persistLang(lang: Lang): void {
  try {
    localStorage.setItem(LANG_STORE, lang)
  } catch {
    // Ignore storage errors
  }
}

const VI = {
  app_title: "muse2api: Quản trị",
  nav_group_core: "Quản lý",
  nav_group_activity: "Hoạt động",
  nav_group_tools: "Công cụ",
  tab_pool: "Tài khoản",
  tab_proxies: "Proxy",
  tab_tasks: "Tác vụ",
  tab_media: "Media",
  tab_play: "Studio",
  tab_docs: "Tài liệu",
  tab_settings: "Cài đặt",

  engine_rust: "Rust",
  engine_rust_browser: "Rust + Trình duyệt",
  engine_browser: "Trình duyệt",
  engine_idle: "Chờ",
  live_on: "Tự làm mới",
  live_paused: "Tạm dừng",

  auth_placeholder: "Dán API Key",
  auth_card_title: "Đăng nhập quản trị",
  auth_card_hint: "Nhập mật khẩu quản trị đã đặt (cũng hỗ trợ MUSE2API_KEY dự phòng).",
  auth_setup_title: "Đặt mật khẩu quản trị",
  auth_setup_hint: "Dùng để đăng nhập trang quản trị thay cho API Key, tự giữ phiên 30 ngày. Tối thiểu 4 ký tự.",
  auth_pin_label: "Mật khẩu",
  auth_pin_placeholder: "Nhập mật khẩu",
  auth_new_pin_label: "Mật khẩu mới",
  auth_confirm_pin_label: "Nhập lại mật khẩu",
  auth_current_pin_label: "Mật khẩu hiện tại",
  auth_login_btn: "Đăng nhập",
  auth_setup_btn: "Lưu và đăng nhập",
  auth_logout_btn: "Đăng xuất",
  auth_change_pw_title: "Mật khẩu quản trị",
  auth_change_pw_btn: "Cập nhật mật khẩu",
  auth_pw_mismatch: "Mật khẩu nhập lại không khớp",
  auth_pw_too_short: "Tối thiểu 4 ký tự",
  auth_pw_saved: "Đã cập nhật mật khẩu quản trị",
  auth_logged_out: "Đã đăng xuất",
  auth_wrong_secret: "Sai mật khẩu",
  boot_conn_error: "Không thể kết nối máy chủ muse2api",
  btn_retry: "Thử lại",
  auth_saved: "Đã đăng nhập",
  auth_verify_failed: "Không thể xác minh đăng nhập",

  stat_total: "Tổng",
  stat_ok: "Khả dụng",
  stat_bad: "Lỗi",
  stat_disabled: "Đã tắt",
  stat_media: "Media",
  stat_proxies: "Tổng proxy",
  stat_wg: "WireGuard",
  stat_bound: "Tài khoản gắn",
  stat_done: "Xong",
  stat_running: "Đang chạy",
  stat_queued: "Đang chờ",
  stat_failed: "Lỗi",

  auto_keepalive: "Tự gia hạn 15p",
  auto_keepalive_hint: "Tự gia hạn ngầm mỗi 15 phút (VM 48h và One-Tap) kết hợp xoay vòng đều (LRU). Nút Thử sẽ mở muse.ai thật để xác minh phiên.",

  btn_login_muse: "Đăng nhập Muse",
  btn_auto_import: "Tự động nhập",
  btn_import_cookie: "Nhập Cookie",
  btn_invites: "Mã mời",
  btn_keepalive_all: "Gia hạn tất cả",
  btn_keepalive_busy: "Đang gia hạn...",
  btn_add_proxy: "Thêm proxy",
  btn_test_all: "Kiểm tra tất cả",
  btn_auto_assign: "Tự gán 1:1",
  btn_refresh: "Làm mới",
  btn_reset: "Đặt lại",
  btn_clear_all: "Xóa tất cả",
  btn_save: "Lưu",
  btn_cancel: "Hủy",
  btn_close: "Đóng",
  btn_copy: "Sao chép",
  btn_delete: "Xóa",
  btn_test: "Thử",
  btn_keepalive: "Gia hạn",
  btn_quota: "Hạn mức",
  btn_proxy: "Proxy",
  btn_rename: "Đổi tên",
  btn_update_cookie: "Cập nhật Cookie",
  btn_clear_cooldown: "Gỡ tạm nghỉ",
  btn_select_all: "Chọn tất cả",
  btn_deselect_all: "Bỏ chọn",
  btn_show: "Hiện",
  btn_hide: "Ẩn",
  btn_rotate: "Tạo mới",
  btn_relogin: "Đăng nhập lại",

  search_accounts: "Tìm nhãn, ID, proxy, ghi chú...",
  search_tasks: "Tìm ID tác vụ, prompt...",
  filter_all: "Tất cả",
  filter_status_all: "Trạng thái: Tất cả",
  filter_kind_all: "Loại: Tất cả",
  status_ok: "Khả dụng",
  status_bad: "Lỗi",
  status_cooldown: "Tạm nghỉ",
  status_disabled: "Đã tắt",
  status_untested: "Chưa kiểm tra",
  status_missing_core: "Thiếu cookie",
  status_succeeded: "Hoàn thành",
  status_processing: "Đang xử lý",
  status_queued: "Đang chờ",
  status_failed: "Thất bại",
  status_running: "Đang chạy",
  status_stopped: "Chưa chạy",
  kind_video: "Video",
  kind_image: "Ảnh",

  col_account: "Tài khoản",
  col_status: "Trạng thái",
  col_expiry: "Hết hạn",
  col_quota: "Hạn mức",
  col_enabled: "Bật",
  col_cookie: "Cookie",
  col_note: "Ghi chú",
  col_actions: "Thao tác",
  col_name: "Tên",
  col_type: "Loại",
  col_address: "Địa chỉ",
  col_egress: "Đầu ra",
  col_bound: "Tài khoản gắn",
  col_task: "Tác vụ",
  col_prompt: "Prompt",
  col_duration: "Thời gian",
  col_created: "Tạo lúc",
  col_result: "Kết quả",

  proxy_default: "Mạng mặc định",
  proxy_untested: "Chưa kiểm tra",
  proxy_reachable: "Đã thông",
  proxy_failed: "Lỗi proxy",
  proxy_unconfirmed: "Chưa xác nhận",

  expiry_unknown: "Chưa rõ",
  expiry_expired: "Hết hạn",
  expiry_days_left: "Còn {n} ngày",
  expiry_hours_left: "Còn {n} giờ",
  expiry_session: "Phiên {n}d",
  expiry_onetap: "One-Tap",
  exp_warn_expired: "{dead} tài khoản đã hết hạn ({names}).",
  exp_warn_soon: "{names} sắp hết hạn dưới 12 giờ.",

  quota_unchecked: "Chưa kiểm tra",
  quota_used: "Đã dùng {pct}%",
  quota_reset: "Reset {t}",
  quota_video_24h: "Video 24h: {n}",

  ago_never: "Chưa dùng",
  ago_s: "{n}s trước",
  ago_m: "{n}p trước",
  ago_h: "{n}h trước",
  ago_d: "{n}d trước",

  empty_accounts: "Chưa có tài khoản nào.",
  empty_filtered: "Không có kết quả khớp bộ lọc.",
  empty_proxies: "Chưa có proxy nào.",
  empty_tasks: "Chưa có tác vụ nào.",
  empty_media: "Chưa có tệp media nào.",

  pager_total: "Tổng {total}",
  pager_filtered: "{shown} / {total}",
  per_page: "{n} / trang",

  // Import Cookie dialog
  dlg_cookie_title: "Nhập Cookie",
  dlg_cookie_hint: "Cookie bắt buộc: hatch_sess. hatch_vml là tùy chọn, thiếu không chặn nhập. Nhập nhiều dòng theo dạng: nhãn | chuỗi cookie.",
  label_cookie_text: "Chuỗi Cookie",
  placeholder_cookie: "hatch_sess=...; hatch_vml=...\nhoặc nhiều dòng:\nacc-01 | hatch_sess=...",
  label_account_label: "Nhãn tài khoản (tùy chọn)",
  placeholder_label: "muse-main",
  btn_import: "Nhập",
  toast_cookie_empty: "Vui lòng dán chuỗi Cookie",
  toast_imported_count: "Đã nhập {n} tài khoản",

  // Guided Login dialog
  dlg_guided_title: "Đăng nhập Muse trực tuyến",
  dlg_guided_hint: "Mở trình duyệt tạm truyền hình trực tiếp để bạn tự đăng nhập và lưu Cookie tự động.",
  label_target_account: "Tài khoản đích",
  opt_new_account: "Thêm tài khoản mới",
  label_login_proxy: "Proxy đăng nhập",
  opt_proxy_default: "Mạng mặc định",
  opt_proxy_account: "Dùng proxy đã lưu của tài khoản",
  opt_proxy_custom: "Chỉ định proxy",
  opt_manual_input: "Nhập thủ công",
  label_pool_pick: "Chọn từ Pool Proxy",
  label_proxy_server: "Địa chỉ Proxy",
  label_proxy_user: "Tên đăng nhập",
  label_proxy_pass: "Mật khẩu",
  label_proxy_auth_more: "Thông tin xác thực (tùy chọn)",
  label_save_proxy_after: "Lưu proxy này vào tài khoản sau khi đăng nhập",
  label_login_url: "Liên kết màn hình đăng nhập",
  btn_open_screen: "Mở màn hình",
  btn_start_guided: "Bắt đầu đăng nhập",
  btn_starting: "Đang khởi động...",
  btn_cancel_session: "Hủy phiên",
  toast_guided_started: "Đã mở phiên đăng nhập",
  toast_guided_ok: "Đăng nhập thành công",
  toast_guided_cancelled: "Đã hủy đăng nhập",

  // Account Proxy dialog
  dlg_proxy_title: "Proxy tài khoản",
  dlg_proxy_hint: "Proxy áp dụng cho trình duyệt, kiểm tra phiên và gia hạn. Nếu lỗi sẽ báo ngay, không tự chuyển sang mạng trực tiếp. Để trống mật khẩu khi địa chỉ và tên đăng nhập không đổi sẽ giữ mật khẩu cũ.",
  label_conn_mode: "Kết nối",
  btn_test_conn: "Kiểm tra kết nối",
  btn_remove_proxy: "Gỡ proxy",
  proxy_testing: "Đang kiểm tra kết nối và phiên Muse...",
  toast_proxy_saved: "Đã lưu proxy",
  toast_proxy_removed: "Đã gỡ proxy",

  // Auto Import dialog
  dlg_ai_title: "Tự động nhập hàng loạt",
  dlg_ai_hint: "Mỗi dòng: email|pass|2fa (cột 4 tùy chọn là proxy http://, socks5://, socks5h://). Mật khẩu và khóa 2FA chỉ lưu trong RAM, tự tạm dừng khi gặp xác minh bot.",
  label_ai_list: "Danh sách tài khoản",
  btn_paste: "Dán",
  btn_demo: "Mẫu",
  btn_validate: "Kiểm tra",
  btn_clear: "Xóa trắng",
  opt_ai_upsert: "Cập nhật nếu trùng nhãn",
  opt_ai_http: "Kiểm tra HTTP",
  opt_ai_browser: "Kiểm tra trình duyệt & hạn mức",
  label_ai_strategy: "Gán proxy",
  opt_ai_pool: "Tự lấy từ Pool (ưu tiên dòng)",
  opt_ai_default: "Chỉ proxy trong dòng / mặc định",
  label_ai_timeout: "Chờ tối đa (s)",
  opt_ai_share: "Dùng chung proxy (tối đa {n} acc)",
  btn_ai_start: "Bắt đầu nhập",
  btn_ai_stop: "Dừng",
  btn_ai_resume: "Tiếp tục",
  btn_ai_skip: "Bỏ qua",
  btn_ai_shot: "Ảnh lỗi",
  col_ai_checks: "Kiểm tra",
  ai_pool_empty: "Pool Proxy đang trống.",
  ai_pool_slots: "Còn {free}/{total} slot (trống 1:1: {idle}/{enabled})",
  ai_validate_ok: "Hợp lệ {ok} dòng, lỗi {err} dòng",
  ai_new: "Mới",
  ai_update: "Cập nhật",
  ai_none: "Không",

  // Invites dialog
  dlg_invite_title: "Mã mời (Invite)",
  btn_fetch_missing: "Lấy tài khoản thiếu",
  btn_force_all: "Làm mới tất cả",
  btn_copy_avail: "Sao chép mã khả dụng",
  btn_export_txt: "TXT",
  btn_export_csv: "CSV",
  opt_only_avail: "Chỉ mã còn lượt",
  col_code: "Mã mời",
  col_remaining: "Còn lại",
  col_redeemed: "Đã nhập mã",
  invite_avail: "Còn lượt",
  invite_exhausted: "Hết lượt",
  invite_unread: "Chưa đọc",
  invite_fetch: "Lấy mã",
  invite_summary: "{total} tài khoản, {avail} khả dụng, tổng còn {rem} lượt",
  yes: "Có",
  no: "Không",

  // Add Proxy dialog
  dlg_add_proxy_title: "Thêm proxy",
  wg_hint: "Tự chuẩn hóa IPv4 và DNS 1.1.1.1, không cho phép trùng PrivateKey. Cổng mở ra máy chủ: 127.0.0.1:{start} đến {end}.",
  url_hint: "Mỗi dòng 1 proxy theo dạng: tên | http://user:pass@host:port (tên tùy chọn).",
  btn_pick_conf: "Chọn tệp .conf",
  wg_files_ready: "{n} tệp đã chọn",
  label_wg_text: "Nội dung .conf",
  label_node_name: "Tên node (tùy chọn)",
  btn_start_wg: "Nhập và bật tunnel",
  label_proxy_urls: "Danh sách liên kết",
  label_proxy_name: "Tên proxy (tùy chọn)",
  btn_import_proxy: "Nhập proxy",
  wg_ready: "wireproxy sẵn sàng",
  wg_missing: "chưa có wireproxy",

  // Tasks
  dur_queue: "Chờ",
  dur_gen: "Tạo",
  dur_total: "Tổng",
  view_result: "Mở",
  confirm_clear_tasks: "Xóa toàn bộ lịch sử tác vụ? Tệp media đã tạo vẫn được giữ nguyên.",
  confirm_delete_account: "Xóa tài khoản \"{name}\"? Thao tác này không thể hoàn tác.",
  confirm_delete_proxy: "Xóa proxy \"{name}\"?",
  confirm_delete_proxy_bound: "Proxy \"{name}\" đang gắn {n} tài khoản. Gỡ liên kết và xóa?",
  confirm_delete_media: "Xóa tệp \"{name}\"?",
  confirm_delete_media_many: "Xóa vĩnh viễn {n} tệp đã chọn?",
  confirm_rotate_key: "Tạo API Key mới? Key cũ sẽ ngừng hoạt động ngay lập tức.",
  confirm_force_invites: "Yêu cầu lại mã mời từ muse.ai cho toàn bộ tài khoản?",
  confirm_upgrade: "Cập nhật và khởi động lại từ {repo} / {ref}?",

  // Playground / Studio
  play_image: "Ảnh 2K",
  play_video: "Video AI",
  label_prompt: "Mô tả (Prompt)",
  label_ratio: "Tỷ lệ khung hình",
  label_duration: "Thời lượng",
  label_refs: "Ảnh tham chiếu",
  label_video_mode: "Chế độ video",
  studio_mode_auto: "Tự động",
  studio_mode_edit: "Chỉnh sửa",
  studio_mode_extend: "Nối tiếp",
  studio_drop_title: "Kéo thả hoặc chọn ảnh mẫu",
  studio_drop_sub: "Tối đa {n} ảnh (PNG, JPG, WebP) dùng sửa ảnh / I2V",
  studio_dur_range: "{s}s (4 đến 30s)",
  studio_clear_refs: "Xóa hết",
  studio_stage_title: "Sân khấu xem trước",
  studio_stage_ready: "Sẵn sàng",
  studio_stage_empty_title: "Thành phẩm sẽ hiển thị tại đây",
  studio_stage_empty_sub: "Nhập mô tả bên trái rồi bấm tạo. Ảnh tạo xong có thể chuyển sang Video chỉ bằng 1 chạm.",
  studio_btn_use_video: "Làm Video từ ảnh này",
  studio_btn_download: "Tải xuống",
  studio_btn_copy_url: "Sao chép link",
  studio_recent_title: "Thư viện gần đây",
  studio_recent_empty: "Chưa có tệp nào. Bấm tạo ảnh hoặc video đầu tiên ở phía trên.",
  studio_toast_attached: "Đã gắn ảnh mẫu sang chế độ Video AI",
  studio_toast_ref_limit: "Tối đa {n} ảnh tham chiếu mỗi lượt",
  studio_toast_ref_size: "Mỗi ảnh tham chiếu tối đa 40 MB",
  studio_toast_ref_total: "Tổng dung lượng ảnh tham chiếu tối đa 100 MB",
  btn_gen_image: "Tạo ảnh ngay",
  btn_gen_video: "Tạo video ngay",
  btn_generating: "Đang tạo...",
  play_default_img: "Chú chó Shiba đội mũ phi hành gia, ánh đèn neon",
  play_default_vid: "Chú mèo cam bước đi trên bãi cỏ dưới ánh nắng",
  play_ok: "Hoàn tất",
  play_fail: "Thất bại",
  play_waiting: "Đang xử lý ({s}s)...",

  // Docs
  docs_quick: "Kết nối nhanh",
  docs_models: "Model hỗ trợ",
  docs_examples: "Ví dụ gọi API",
  docs_compat: "Tương thích ứng dụng",
  docs_admin_api: "Admin API",
  docs_model_hint: "Các tên model phổ biến (gpt-4o, claude-sonnet-4, dall-e-3) tự ánh xạ sang năng lực tương ứng của Muse.",
  docs_auth_header: "Header xác thực",
  docs_tool_calls_hint: "muse.ai từ chối xuất JSON giả lập tool_calls nên Agent tự hành sẽ không dùng được. API tự bỏ qua trường tools và trả lời hội thoại bình thường.",
  docs_supported: "Hỗ trợ",
  docs_unsupported: "Không hỗ trợ",

  // Settings
  settings_conn: "Thông tin kết nối",
  settings_queue: "Hàng đợi & Thời gian chờ",
  label_base_url: "BASE URL",
  label_api_key: "API Key",
  label_queue_timeout: "Thời gian chờ hàng đợi (giây)",
  queue_timeout_hint: "Thời gian xếp hàng không trừ vào thời gian tạo ảnh/video. Nhập 0 để không giới hạn.",
  queue_budget: "Giới hạn thực thi: video {v}s, ảnh {i}s",
  toast_queue_saved: "Đã lưu cấu hình hàng đợi",
  toast_key_rotated: "Đã tạo API Key mới",

  // Updates
  upd_available: "Có bản cập nhật",
  upd_latest: "Mới nhất",
  upd_same_ver: "Cùng phiên bản, khác commit",
  upd_unconfirmed: "Chưa xác nhận",
  upd_dialog_title: "Phiên bản & Cập nhật",
  upd_installed: "Đã cài",
  upd_remote: "Từ xa",
  upd_source: "Nguồn",
  upd_managed_note: "Bản triển khai bằng Docker image: hãy build lại image để cập nhật.",
  upd_highlights: "Thay đổi nổi bật",
  upd_commits: "Commit gần đây",
  upd_btn_check: "Kiểm tra lại",
  upd_btn_upgrade: "Cập nhật và khởi động lại",
  upd_btn_details: "Chi tiết",
  upd_btn_github: "GitHub",
  upd_upgrading: "Đang cập nhật...",
  upd_downloading: "Đang tải bản cập nhật...",
  upd_installing: "Đang cài đặt và khởi động lại...",

  // Misc
  toast_copied: "Đã sao chép",
  toast_copy_fail: "Sao chép thất bại",
  toast_deleted: "Đã xóa",
  toast_updated: "Đã cập nhật",
  toast_enabled: "Đã bật",
  toast_disabled: "Đã tắt",
  toast_cooldown_cleared: "Đã gỡ tạm nghỉ video",
  toast_testing_account: "Đang kiểm tra phiên trên muse.ai...",
  toast_keepalive_one: "Đang gia hạn phiên...",
  toast_keepalive_all_start: "Đang gia hạn tất cả tài khoản...",
  toast_keepalive_busy: "Tác vụ gia hạn đang chạy",
  toast_keepalive_done: "Đã gia hạn {ok} tài khoản, bỏ qua {skip}",
  toast_proxy_test_all: "Đang kiểm tra tất cả proxy...",
  toast_proxy_test_done: "Khả dụng {ok}/{total}",
  toast_auto_assign_done: "Đã gán {assigned} tài khoản, còn {rem} chưa gán",
  dlg_rename_title: "Đổi tên",
  dlg_update_cookie_title: "Cập nhật Cookie",
  label_new_name: "Tên mới",
  confirm_title: "Xác nhận",
  preview_title: "Xem trước",
} as const

export type TextKey = keyof typeof VI

const EN: Record<TextKey, string> = {
  app_title: "muse2api: Admin",
  nav_group_core: "Manage",
  nav_group_activity: "Activity",
  nav_group_tools: "Tools",
  tab_pool: "Accounts",
  tab_proxies: "Proxies",
  tab_tasks: "Tasks",
  tab_media: "Media",
  tab_play: "Studio",
  tab_docs: "Docs",
  tab_settings: "Settings",

  engine_rust: "Rust",
  engine_rust_browser: "Rust + Browser",
  engine_browser: "Browser",
  engine_idle: "Idle",
  live_on: "Live",
  live_paused: "Paused",

  auth_placeholder: "Paste API Key",
  auth_card_title: "Admin Sign In",
  auth_card_hint: "Enter your admin password (MUSE2API_KEY also works as fallback).",
  auth_setup_title: "Set Admin Password",
  auth_setup_hint: "Used to sign in instead of the API Key. Keeps you signed in for 30 days. Minimum 4 characters.",
  auth_pin_label: "Password",
  auth_pin_placeholder: "Enter password",
  auth_new_pin_label: "New password",
  auth_confirm_pin_label: "Confirm password",
  auth_current_pin_label: "Current password",
  auth_login_btn: "Sign in",
  auth_setup_btn: "Save and sign in",
  auth_logout_btn: "Sign out",
  auth_change_pw_title: "Admin Password",
  auth_change_pw_btn: "Update password",
  auth_pw_mismatch: "Passwords do not match",
  auth_pw_too_short: "Minimum 4 characters",
  auth_pw_saved: "Admin password updated",
  auth_logged_out: "Signed out",
  auth_wrong_secret: "Invalid password",
  boot_conn_error: "Cannot reach muse2api server",
  btn_retry: "Retry",
  auth_saved: "Signed in",
  auth_verify_failed: "Unable to verify sign in",

  stat_total: "Total",
  stat_ok: "Available",
  stat_bad: "Errors",
  stat_disabled: "Disabled",
  stat_media: "Media",
  stat_proxies: "Total proxies",
  stat_wg: "WireGuard",
  stat_bound: "Bound accounts",
  stat_done: "Succeeded",
  stat_running: "Processing",
  stat_queued: "Queued",
  stat_failed: "Failed",

  auto_keepalive: "Auto 15m",
  auto_keepalive_hint: "Silent 2-layer keep-alive runs every 15m (48h VM + One-Tap) with LRU rotation. Test opens muse.ai directly to verify session.",

  btn_login_muse: "Login Muse",
  btn_auto_import: "Auto Import",
  btn_import_cookie: "Import Cookie",
  btn_invites: "Invites",
  btn_keepalive_all: "Keep Alive All",
  btn_keepalive_busy: "Running...",
  btn_add_proxy: "Add Proxy",
  btn_test_all: "Test All",
  btn_auto_assign: "Auto Assign 1:1",
  btn_refresh: "Refresh",
  btn_reset: "Reset",
  btn_clear_all: "Clear All",
  btn_save: "Save",
  btn_cancel: "Cancel",
  btn_close: "Close",
  btn_copy: "Copy",
  btn_delete: "Delete",
  btn_test: "Test",
  btn_keepalive: "Keep Alive",
  btn_quota: "Quota",
  btn_proxy: "Proxy",
  btn_rename: "Rename",
  btn_update_cookie: "Update Cookie",
  btn_clear_cooldown: "Clear Cooldown",
  btn_select_all: "Select All",
  btn_deselect_all: "Deselect",
  btn_show: "Show",
  btn_hide: "Hide",
  btn_rotate: "Rotate",
  btn_relogin: "Re-login",

  search_accounts: "Search label, ID, proxy, note...",
  search_tasks: "Search task ID, prompt...",
  filter_all: "All",
  filter_status_all: "Status: All",
  filter_kind_all: "Type: All",
  status_ok: "Available",
  status_bad: "Error",
  status_cooldown: "Cooldown",
  status_disabled: "Disabled",
  status_untested: "Untested",
  status_missing_core: "Missing cookie",
  status_succeeded: "Succeeded",
  status_processing: "Processing",
  status_queued: "Queued",
  status_failed: "Failed",
  status_running: "Running",
  status_stopped: "Stopped",
  kind_video: "Video",
  kind_image: "Image",

  col_account: "Account",
  col_status: "Status",
  col_expiry: "Expiry",
  col_quota: "Quota",
  col_enabled: "On",
  col_cookie: "Cookies",
  col_note: "Note",
  col_actions: "Actions",
  col_name: "Name",
  col_type: "Type",
  col_address: "Address",
  col_egress: "Egress",
  col_bound: "Bound",
  col_task: "Task",
  col_prompt: "Prompt",
  col_duration: "Duration",
  col_created: "Created",
  col_result: "Result",

  proxy_default: "Default network",
  proxy_untested: "Untested",
  proxy_reachable: "Reachable",
  proxy_failed: "Proxy failed",
  proxy_unconfirmed: "Unconfirmed",

  expiry_unknown: "Unknown",
  expiry_expired: "Expired",
  expiry_days_left: "{n}d left",
  expiry_hours_left: "{n}h left",
  expiry_session: "Sess {n}d",
  expiry_onetap: "One-Tap",
  exp_warn_expired: "{dead} expired ({names}).",
  exp_warn_soon: "{names} expiring within 12h.",

  quota_unchecked: "Unchecked",
  quota_used: "{pct}% used",
  quota_reset: "Resets {t}",
  quota_video_24h: "24h video: {n}",

  ago_never: "Never",
  ago_s: "{n}s ago",
  ago_m: "{n}m ago",
  ago_h: "{n}h ago",
  ago_d: "{n}d ago",

  empty_accounts: "No accounts yet.",
  empty_filtered: "No matching records.",
  empty_proxies: "No proxies yet.",
  empty_tasks: "No tasks yet.",
  empty_media: "No media files yet.",

  pager_total: "{total} total",
  pager_filtered: "{shown} / {total}",
  per_page: "{n} / page",

  dlg_cookie_title: "Import Cookies",
  dlg_cookie_hint: "Required cookies: hatch_sess. hatch_vml is optional and does not block import. Batch format: one line per account as label | cookie.",
  label_cookie_text: "Cookie string",
  placeholder_cookie: "hatch_sess=...; hatch_vml=...\nor batch:\nacc-01 | hatch_sess=...",
  label_account_label: "Account label (optional)",
  placeholder_label: "muse-main",
  btn_import: "Import",
  toast_cookie_empty: "Paste a cookie string first",
  toast_imported_count: "Imported {n} accounts",

  dlg_guided_title: "Guided Muse Login",
  dlg_guided_hint: "Starts a streamed browser session so you sign in directly and cookies are saved automatically.",
  label_target_account: "Target account",
  opt_new_account: "Add new account",
  label_login_proxy: "Login proxy",
  opt_proxy_default: "Default network",
  opt_proxy_account: "Use account saved proxy",
  opt_proxy_custom: "Custom proxy",
  opt_manual_input: "Manual input",
  label_pool_pick: "Pick from Proxy Pool",
  label_proxy_server: "Proxy URL",
  label_proxy_user: "Username",
  label_proxy_pass: "Password",
  label_proxy_auth_more: "Credentials (optional)",
  label_save_proxy_after: "Save proxy to account on success",
  label_login_url: "Login session URL",
  btn_open_screen: "Open screen",
  btn_start_guided: "Start login",
  btn_starting: "Starting...",
  btn_cancel_session: "Cancel session",
  toast_guided_started: "Guided login started",
  toast_guided_ok: "Login succeeded",
  toast_guided_cancelled: "Login cancelled",

  dlg_proxy_title: "Account Proxy",
  dlg_proxy_hint: "Applies to browser, session checks, and keep-alive. Failures report errors without falling back to direct network. Leave password blank to keep saved password when host and user are unchanged.",
  label_conn_mode: "Connection",
  btn_test_conn: "Test connection",
  btn_remove_proxy: "Remove proxy",
  proxy_testing: "Testing egress and Muse session...",
  toast_proxy_saved: "Proxy saved",
  toast_proxy_removed: "Proxy removed",

  dlg_ai_title: "Batch Auto Import",
  dlg_ai_hint: "One line per account: email|pass|2fa (optional 4th column proxy: http://, socks5://, socks5h://). Credentials stay in RAM only; pauses automatically for human checks.",
  label_ai_list: "Account list",
  btn_paste: "Paste",
  btn_demo: "Demo",
  btn_validate: "Validate",
  btn_clear: "Clear",
  opt_ai_upsert: "Update matching label",
  opt_ai_http: "HTTP test",
  opt_ai_browser: "Browser & quota test",
  label_ai_strategy: "Proxy strategy",
  opt_ai_pool: "Auto from pool (inline first)",
  opt_ai_default: "Inline proxy or default",
  label_ai_timeout: "Timeout (s)",
  opt_ai_share: "Allow shared proxy (max {n} acc)",
  btn_ai_start: "Start import",
  btn_ai_stop: "Stop",
  btn_ai_resume: "Resume",
  btn_ai_skip: "Skip",
  btn_ai_shot: "Screenshot",
  col_ai_checks: "Checks",
  ai_pool_empty: "Proxy pool is empty.",
  ai_pool_slots: "{free}/{total} slots free (1:1 idle: {idle}/{enabled})",
  ai_validate_ok: "{ok} valid, {err} errors",
  ai_new: "New",
  ai_update: "Update",
  ai_none: "None",

  dlg_invite_title: "Invite Codes",
  btn_fetch_missing: "Fetch missing",
  btn_force_all: "Refresh all",
  btn_copy_avail: "Copy available",
  btn_export_txt: "TXT",
  btn_export_csv: "CSV",
  opt_only_avail: "Available only",
  col_code: "Code",
  col_remaining: "Left",
  col_redeemed: "Redeemed",
  invite_avail: "Available",
  invite_exhausted: "Exhausted",
  invite_unread: "Unread",
  invite_fetch: "Fetch",
  invite_summary: "{total} accounts, {avail} available, {rem} uses left",
  yes: "Yes",
  no: "No",

  dlg_add_proxy_title: "Add Proxy",
  wg_hint: "Normalized to IPv4 with 1.1.1.1 DNS; duplicate PrivateKeys are rejected. Exposed on host: 127.0.0.1:{start} to {end}.",
  url_hint: "One proxy per line: name | http://user:pass@host:port (name optional).",
  btn_pick_conf: "Choose .conf files",
  wg_files_ready: "{n} files selected",
  label_wg_text: "WireGuard .conf",
  label_node_name: "Node name (optional)",
  btn_start_wg: "Import & start",
  label_proxy_urls: "Proxy URLs",
  label_proxy_name: "Proxy name (optional)",
  btn_import_proxy: "Import",
  wg_ready: "wireproxy ready",
  wg_missing: "wireproxy missing",

  dur_queue: "Queue",
  dur_gen: "Generate",
  dur_total: "Total",
  view_result: "Open",
  confirm_clear_tasks: "Clear all task logs? Generated media files are kept.",
  confirm_delete_account: "Delete account \"{name}\"? This cannot be undone.",
  confirm_delete_proxy: "Delete proxy \"{name}\"?",
  confirm_delete_proxy_bound: "Proxy \"{name}\" is bound to {n} accounts. Unbind and delete?",
  confirm_delete_media: "Delete file \"{name}\"?",
  confirm_delete_media_many: "Permanently delete {n} selected files?",
  confirm_rotate_key: "Generate a new API Key? The previous key stops working immediately.",
  confirm_force_invites: "Force refresh invite codes from muse.ai for all accounts?",
  confirm_upgrade: "Update and restart from {repo} / {ref}?",

  play_image: "Image 2K",
  play_video: "AI Video",
  label_prompt: "Prompt",
  label_ratio: "Aspect ratio",
  label_duration: "Duration",
  label_refs: "Reference images",
  label_video_mode: "Video mode",
  studio_mode_auto: "Auto",
  studio_mode_edit: "Edit",
  studio_mode_extend: "Extend",
  studio_drop_title: "Drop or choose reference images",
  studio_drop_sub: "Up to {n} images (PNG, JPG, WebP) for edit / I2V",
  studio_dur_range: "{s}s (4 to 30s)",
  studio_clear_refs: "Clear",
  studio_stage_title: "Preview stage",
  studio_stage_ready: "Ready",
  studio_stage_empty_title: "Your output appears here",
  studio_stage_empty_sub: "Describe a scene on the left and generate. Turn any finished image into a video in one click.",
  studio_btn_use_video: "Animate to video",
  studio_btn_download: "Download",
  studio_btn_copy_url: "Copy link",
  studio_recent_title: "Recent creations",
  studio_recent_empty: "No media yet. Create your first image or video above.",
  studio_toast_attached: "Image attached to AI Video mode",
  studio_toast_ref_limit: "Maximum {n} reference images per request",
  studio_toast_ref_size: "Each reference image must be under 40 MB",
  studio_toast_ref_total: "Total reference images must be under 100 MB",
  btn_gen_image: "Generate image",
  btn_gen_video: "Generate video",
  btn_generating: "Generating...",
  play_default_img: "A Shiba Inu wearing a space helmet, cyberpunk neon lights",
  play_default_vid: "An orange kitten walking across sunny grass",
  play_ok: "Completed",
  play_fail: "Failed",
  play_waiting: "Processing ({s}s)...",

  docs_quick: "Quick Start",
  docs_models: "Models",
  docs_examples: "Examples",
  docs_compat: "Compatibility",
  docs_admin_api: "Admin API",
  docs_model_hint: "Common aliases (gpt-4o, claude-sonnet-4, dall-e-3) map automatically to Muse capabilities.",
  docs_auth_header: "Auth header",
  docs_tool_calls_hint: "muse.ai refuses synthetic tool_calls JSON, so autonomous tool agents are unsupported. Requests containing tools are answered as normal chat.",
  docs_supported: "Supported",
  docs_unsupported: "Unsupported",

  settings_conn: "Connection",
  settings_queue: "Queue & Timeouts",
  label_base_url: "BASE URL",
  label_api_key: "API Key",
  label_queue_timeout: "Queue timeout (seconds)",
  queue_timeout_hint: "Queue wait does not consume image/video execution timeouts. Set 0 for unlimited.",
  queue_budget: "Execution budget: video {v}s, image {i}s",
  toast_queue_saved: "Queue settings saved",
  toast_key_rotated: "New API Key active",

  upd_available: "Update available",
  upd_latest: "Up to date",
  upd_same_ver: "Same version, different commit",
  upd_unconfirmed: "Unconfirmed",
  upd_dialog_title: "Version & Updates",
  upd_installed: "Installed",
  upd_remote: "Remote",
  upd_source: "Source",
  upd_managed_note: "Managed Docker deployment: rebuild and switch container image to update.",
  upd_highlights: "Highlights",
  upd_commits: "Recent commits",
  upd_btn_check: "Check now",
  upd_btn_upgrade: "Update and restart",
  upd_btn_details: "Details",
  upd_btn_github: "GitHub",
  upd_upgrading: "Updating...",
  upd_downloading: "Downloading update...",
  upd_installing: "Installing and restarting...",

  toast_copied: "Copied",
  toast_copy_fail: "Copy failed",
  toast_deleted: "Deleted",
  toast_updated: "Updated",
  toast_enabled: "Enabled",
  toast_disabled: "Disabled",
  toast_cooldown_cleared: "Video cooldown cleared",
  toast_testing_account: "Testing session on muse.ai...",
  toast_keepalive_one: "Refreshing session...",
  toast_keepalive_all_start: "Running keep-alive for all accounts...",
  toast_keepalive_busy: "Keep-alive already running",
  toast_keepalive_done: "Refreshed {ok}, skipped {skip}",
  toast_proxy_test_all: "Testing all proxies...",
  toast_proxy_test_done: "{ok}/{total} reachable",
  toast_auto_assign_done: "Assigned {assigned}, remaining {rem}",
  dlg_rename_title: "Rename",
  dlg_update_cookie_title: "Update Cookie",
  label_new_name: "New name",
  confirm_title: "Confirm",
  preview_title: "Preview",
}

const ZH: Record<TextKey, string> = {
  app_title: "muse2api: 控制台",
  nav_group_core: "管理",
  nav_group_activity: "活动",
  nav_group_tools: "工具",
  tab_pool: "账号池",
  tab_proxies: "代理池",
  tab_tasks: "任务记录",
  tab_media: "媒体库",
  tab_play: "创作台",
  tab_docs: "接入文档",
  tab_settings: "系统设置",

  engine_rust: "Rust",
  engine_rust_browser: "Rust + 浏览器",
  engine_browser: "浏览器",
  engine_idle: "空闲",
  live_on: "自动刷新",
  live_paused: "已暂停",

  auth_placeholder: "粘贴 API Key",
  auth_card_title: "管理员登录",
  auth_card_hint: "输入管理员密码（也可使用 MUSE2API_KEY 作为备用）。",
  auth_setup_title: "设置管理员密码",
  auth_setup_hint: "替代 API Key 用于管理页登录，保持 30 天登录状态，至少 4 位字符。",
  auth_pin_label: "密码",
  auth_pin_placeholder: "输入密码",
  auth_new_pin_label: "新密码",
  auth_confirm_pin_label: "确认密码",
  auth_current_pin_label: "当前密码",
  auth_login_btn: "登录",
  auth_setup_btn: "保存并登录",
  auth_logout_btn: "退出登录",
  auth_change_pw_title: "管理员密码",
  auth_change_pw_btn: "更新密码",
  auth_pw_mismatch: "两次输入不一致",
  auth_pw_too_short: "至少 4 位字符",
  auth_pw_saved: "管理员密码已更新",
  auth_logged_out: "已退出登录",
  auth_wrong_secret: "密码错误",
  boot_conn_error: "无法连接到 muse2api 服务",
  btn_retry: "重试",
  auth_saved: "已登录",
  auth_verify_failed: "无法验证登录",

  stat_total: "总数",
  stat_ok: "可用",
  stat_bad: "异常",
  stat_disabled: "已禁用",
  stat_media: "媒体",
  stat_proxies: "代理总数",
  stat_wg: "WireGuard",
  stat_bound: "已绑定账号",
  stat_done: "已完成",
  stat_running: "处理中",
  stat_queued: "排队中",
  stat_failed: "失败",

  auto_keepalive: "自动保活 15m",
  auto_keepalive_hint: "后台每 15 分钟双层静默保活（48h VM 与 One-Tap）及 LRU 轮转。点击测试将真实访问 muse.ai。",

  btn_login_muse: "登录 Muse",
  btn_auto_import: "批量自动导入",
  btn_import_cookie: "导入 Cookie",
  btn_invites: "邀请码",
  btn_keepalive_all: "全部保活",
  btn_keepalive_busy: "保活中...",
  btn_add_proxy: "添加代理",
  btn_test_all: "全部测速",
  btn_auto_assign: "自动分配 1:1",
  btn_refresh: "刷新",
  btn_reset: "重置",
  btn_clear_all: "清空全部",
  btn_save: "保存",
  btn_cancel: "取消",
  btn_close: "关闭",
  btn_copy: "复制",
  btn_delete: "删除",
  btn_test: "测试",
  btn_keepalive: "保活",
  btn_quota: "额度",
  btn_proxy: "代理",
  btn_rename: "改名",
  btn_update_cookie: "更新 Cookie",
  btn_clear_cooldown: "解除冷却",
  btn_select_all: "全选",
  btn_deselect_all: "取消全选",
  btn_show: "显示",
  btn_hide: "隐藏",
  btn_rotate: "重新生成",
  btn_relogin: "重新登录",

  search_accounts: "搜索标签、ID、代理、备注...",
  search_tasks: "搜索任务 ID、提示词...",
  filter_all: "全部",
  filter_status_all: "状态: 全部",
  filter_kind_all: "类型: 全部",
  status_ok: "可用",
  status_bad: "异常",
  status_cooldown: "冷却中",
  status_disabled: "已禁用",
  status_untested: "未检测",
  status_missing_core: "缺核心",
  status_succeeded: "已完成",
  status_processing: "处理中",
  status_queued: "排队中",
  status_failed: "失败",
  status_running: "运行中",
  status_stopped: "未运行",
  kind_video: "视频",
  kind_image: "图片",

  col_account: "账号",
  col_status: "状态",
  col_expiry: "有效期",
  col_quota: "额度",
  col_enabled: "启用",
  col_cookie: "Cookie",
  col_note: "备注",
  col_actions: "操作",
  col_name: "名称",
  col_type: "类型",
  col_address: "地址",
  col_egress: "出口",
  col_bound: "绑定账号",
  col_task: "任务",
  col_prompt: "提示词",
  col_duration: "耗时",
  col_created: "创建时间",
  col_result: "结果",

  proxy_default: "默认网络",
  proxy_untested: "未测试",
  proxy_reachable: "已连通",
  proxy_failed: "未通过",
  proxy_unconfirmed: "未确认",

  expiry_unknown: "未知",
  expiry_expired: "已过期",
  expiry_days_left: "剩 {n} 天",
  expiry_hours_left: "剩 {n} 小时",
  expiry_session: "会话 {n}d",
  expiry_onetap: "免密",
  exp_warn_expired: "{dead} 个账号已过期（{names}）。",
  exp_warn_soon: "{names} 有效期不足 12 小时。",

  quota_unchecked: "未查",
  quota_used: "已用 {pct}%",
  quota_reset: "重置 {t}",
  quota_video_24h: "24h视频: {n}",

  ago_never: "从未",
  ago_s: "{n}秒前",
  ago_m: "{n}分钟前",
  ago_h: "{n}小时前",
  ago_d: "{n}天前",

  empty_accounts: "暂无账号。",
  empty_filtered: "没有符合条件的记录。",
  empty_proxies: "暂无代理。",
  empty_tasks: "暂无任务记录。",
  empty_media: "暂无媒体文件。",

  pager_total: "共 {total} 条",
  pager_filtered: "{shown} / {total}",
  per_page: "{n} / 页",

  dlg_cookie_title: "导入 Cookie",
  dlg_cookie_hint: "必要 cookie：hatch_sess。hatch_vml 可选，缺少时不阻止导入。批量导入每行一条：标签 | cookie串。",
  label_cookie_text: "Cookie 字符串",
  placeholder_cookie: "hatch_sess=...; hatch_vml=...\n或批量:\nacc-01 | hatch_sess=...",
  label_account_label: "账号标签（可选）",
  placeholder_label: "muse-main",
  btn_import: "导入",
  toast_cookie_empty: "请先粘贴 Cookie",
  toast_imported_count: "已导入 {n} 个账号",

  dlg_guided_title: "网页引导登录",
  dlg_guided_hint: "启动隔离浏览器实时串流画面，登录后自动保存 Cookie。",
  label_target_account: "目标账号",
  opt_new_account: "添加新账号",
  label_login_proxy: "登录代理",
  opt_proxy_default: "默认网络",
  opt_proxy_account: "使用账号已保存代理",
  opt_proxy_custom: "指定代理",
  opt_manual_input: "手动输入",
  label_pool_pick: "从代理池选择",
  label_proxy_server: "代理地址",
  label_proxy_user: "用户名",
  label_proxy_pass: "密码",
  label_proxy_auth_more: "认证信息（可选）",
  label_save_proxy_after: "登录成功后保存代理到账号",
  label_login_url: "登录页面链接",
  btn_open_screen: "打开画面",
  btn_start_guided: "开始登录",
  btn_starting: "启动中...",
  btn_cancel_session: "取消会话",
  toast_guided_started: "已启动引导登录",
  toast_guided_ok: "登录成功",
  toast_guided_cancelled: "已取消登录",

  dlg_proxy_title: "账号代理",
  dlg_proxy_hint: "用于浏览器、检测与保活，失败不会回退直连。地址与用户名不变时，密码留空保留原密码。",
  label_conn_mode: "连接方式",
  btn_test_conn: "测试连通性",
  btn_remove_proxy: "移除代理",
  proxy_testing: "正在检测出口与 Muse 会话...",
  toast_proxy_saved: "代理已保存",
  toast_proxy_removed: "代理已移除",

  dlg_ai_title: "批量自动导入",
  dlg_ai_hint: "每行格式：email|pass|2fa（第 4 列可选 proxy，支持 http://、socks5://、socks5h://）。密码与 2FA 仅在内存中保存，遇验证自动暂停。",
  label_ai_list: "账号列表",
  btn_paste: "粘贴",
  btn_demo: "示例",
  btn_validate: "校验",
  btn_clear: "清空",
  opt_ai_upsert: "按标签更新已有",
  opt_ai_http: "HTTP 检测",
  opt_ai_browser: "浏览器测试与额度",
  label_ai_strategy: "代理策略",
  opt_ai_pool: "从代理池自动分配（优先行内）",
  opt_ai_default: "仅行内代理或默认网络",
  label_ai_timeout: "超时 (秒)",
  opt_ai_share: "允许共享代理（每代理最多 {n} 个）",
  btn_ai_start: "开始导入",
  btn_ai_stop: "停止",
  btn_ai_resume: "继续",
  btn_ai_skip: "跳过",
  btn_ai_shot: "截图",
  col_ai_checks: "检测",
  ai_pool_empty: "代理池当前为空。",
  ai_pool_slots: "剩余 {free}/{total} 槽位（空闲 1:1: {idle}/{enabled}）",
  ai_validate_ok: "有效 {ok} 条，错误 {err} 条",
  ai_new: "新建",
  ai_update: "更新",
  ai_none: "无",

  dlg_invite_title: "邀请码管理",
  btn_fetch_missing: "补齐未获取",
  btn_force_all: "全部刷新",
  btn_copy_avail: "复制可用码",
  btn_export_txt: "TXT",
  btn_export_csv: "CSV",
  opt_only_avail: "仅看可用",
  col_code: "邀请码",
  col_remaining: "剩余",
  col_redeemed: "已兑换",
  invite_avail: "可邀请",
  invite_exhausted: "已用完",
  invite_unread: "未读取",
  invite_fetch: "获取",
  invite_summary: "共 {total} 账号，{avail} 可用，剩余 {rem} 次",
  yes: "是",
  no: "否",

  dlg_add_proxy_title: "添加代理",
  wg_hint: "自动转为纯 IPv4 与 1.1.1.1 DNS，禁止共用 PrivateKey。宿主机端口：127.0.0.1:{start} 至 {end}。",
  url_hint: "每行一条：名称 | http://user:pass@host:port（名称可选）。",
  btn_pick_conf: "选择 .conf 文件",
  wg_files_ready: "已选择 {n} 个文件",
  label_wg_text: "WireGuard .conf 内容",
  label_node_name: "节点名称（可选）",
  btn_start_wg: "导入并启动",
  label_proxy_urls: "代理链接列表",
  label_proxy_name: "代理名称（可选）",
  btn_import_proxy: "导入代理",
  wg_ready: "wireproxy 就绪",
  wg_missing: "未安装 wireproxy",

  dur_queue: "排队",
  dur_gen: "生成",
  dur_total: "总计",
  view_result: "查看",
  confirm_clear_tasks: "确定清空全部任务记录？（媒体文件不会被删除）",
  confirm_delete_account: "确定删除账号「{name}」？此操作不可撤销。",
  confirm_delete_proxy: "确定删除代理「{name}」？",
  confirm_delete_proxy_bound: "代理「{name}」绑定了 {n} 个账号，确定解绑并删除？",
  confirm_delete_media: "确定删除文件「{name}」？",
  confirm_delete_media_many: "确定永久删除选中的 {n} 个文件？",
  confirm_rotate_key: "重新生成 API Key？旧 Key 将立即失效。",
  confirm_force_invites: "确定向 muse.ai 重新请求全部账号邀请码？",
  confirm_upgrade: "确定从 {repo} / {ref} 更新并重启服务？",

  play_image: "图片 2K",
  play_video: "视频生成",
  label_prompt: "提示词",
  label_ratio: "画面比例",
  label_duration: "视频时长",
  label_refs: "参考图",
  label_video_mode: "视频模式",
  studio_mode_auto: "自动",
  studio_mode_edit: "编辑",
  studio_mode_extend: "续拍",
  studio_drop_title: "拖拽或选择参考图",
  studio_drop_sub: "最多 {n} 张图片，用于改图或图生视频",
  studio_dur_range: "{s}s (4 至 30s)",
  studio_clear_refs: "清空",
  studio_stage_title: "预览舞台",
  studio_stage_ready: "就绪",
  studio_stage_empty_title: "作品将在此处展示",
  studio_stage_empty_sub: "在左侧输入描述并开始生成，成品图片可一键转作视频参考图。",
  studio_btn_use_video: "以此图生视频",
  studio_btn_download: "下载",
  studio_btn_copy_url: "复制链接",
  studio_recent_title: "最近作品",
  studio_recent_empty: "暂无作品，请在上方生成首张图片或视频。",
  studio_toast_attached: "已将图片附加到视频生成",
  studio_toast_ref_limit: "单次最多支持 {n} 张参考图",
  studio_toast_ref_size: "单张参考图不可超过 40 MB",
  studio_toast_ref_total: "参考图总大小不可超过 100 MB",
  btn_gen_image: "立即生成图片",
  btn_gen_video: "立即生成视频",
  btn_generating: "生成中...",
  play_default_img: "一只戴宇航头盔的柴犬，赛博朋克霓虹灯背景",
  play_default_vid: "一只橙色小猫在阳光草地上慢慢走动",
  play_ok: "生成成功",
  play_fail: "生成失败",
  play_waiting: "处理中 ({s}s)...",

  docs_quick: "快速接入",
  docs_models: "可用模型",
  docs_examples: "调用示例",
  docs_compat: "客户端兼容",
  docs_admin_api: "管理接口",
  docs_model_hint: "常见模型名（gpt-4o、claude-sonnet-4、dall-e-3）会自动映射至对应能力。",
  docs_auth_header: "鉴权 Header",
  docs_tool_calls_hint: "muse.ai 拒绝伪工具调用 JSON，依赖 tool_calls 的自主 Agent 不可用。传入 tools 时接口会忽略声明并按普通对话返回。",
  docs_supported: "支持",
  docs_unsupported: "不支持",

  settings_conn: "接入信息",
  settings_queue: "排队与时限",
  label_base_url: "BASE URL",
  label_api_key: "API Key",
  label_queue_timeout: "独立排队时限（秒）",
  queue_timeout_hint: "排队不占用图片或视频生成时限，0 为不限。",
  queue_budget: "执行时限: 视频 {v}s，图片 {i}s",
  toast_queue_saved: "排队设置已保存",
  toast_key_rotated: "新 API Key 已生效",

  upd_available: "有更新",
  upd_latest: "已是最新",
  upd_same_ver: "同版本，提交不同",
  upd_unconfirmed: "未确认",
  upd_dialog_title: "版本与更新",
  upd_installed: "当前版本",
  upd_remote: "远端版本",
  upd_source: "更新源",
  upd_managed_note: "此实例通过容器镜像部署，请重建镜像以更新。",
  upd_highlights: "更新内容",
  upd_commits: "最近提交",
  upd_btn_check: "重新检测",
  upd_btn_upgrade: "更新并重启",
  upd_btn_details: "详情",
  upd_btn_github: "GitHub",
  upd_upgrading: "更新中...",
  upd_downloading: "正在下载更新...",
  upd_installing: "正在安装并重启...",

  toast_copied: "已复制",
  toast_copy_fail: "复制失败",
  toast_deleted: "已删除",
  toast_updated: "已更新",
  toast_enabled: "已启用",
  toast_disabled: "已禁用",
  toast_cooldown_cleared: "已解除视频冷却",
  toast_testing_account: "正在 muse.ai 校验会话...",
  toast_keepalive_one: "正在执行会话保活...",
  toast_keepalive_all_start: "正在为所有账号执行保活...",
  toast_keepalive_busy: "保活任务正在运行",
  toast_keepalive_done: "保活成功 {ok} 个，跳过 {skip} 个",
  toast_proxy_test_all: "正在测速全部代理...",
  toast_proxy_test_done: "可用 {ok}/{total}",
  toast_auto_assign_done: "已分配 {assigned} 个，剩余 {rem} 个",
  dlg_rename_title: "重命名",
  dlg_update_cookie_title: "更新 Cookie",
  label_new_name: "新名称",
  confirm_title: "确认操作",
  preview_title: "预览",
}

const DICTS: Record<Lang, Record<TextKey, string>> = { vi: VI, en: EN, zh: ZH }

export function translate(
  lang: Lang,
  key: TextKey,
  vars?: Record<string, string | number>
): string {
  let out = DICTS[lang]?.[key] ?? VI[key] ?? key
  if (vars) {
    for (const [k, v] of Object.entries(vars)) {
      out = out.replaceAll(`{${k}}`, String(v))
    }
  }
  return out
}

export function fmtAgo(ts: number | null | undefined, lang: Lang): string {
  if (!ts) return translate(lang, "ago_never")
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts))
  if (s < 60) return translate(lang, "ago_s", { n: s })
  if (s < 3600) return translate(lang, "ago_m", { n: Math.floor(s / 60) })
  if (s < 86400) return translate(lang, "ago_h", { n: Math.floor(s / 3600) })
  return translate(lang, "ago_d", { n: Math.floor(s / 86400) })
}

const HAN_RE = /[\u3400-\u9fff]/

function stripWidgetMarkup(raw: string): string {
  return raw
    .replace(/\[\[hatch_widget:[^\]]*\]\]/g, "")
    .replace(/\[\[hatch_widge.*$/g, "")
    .replace(/\s+/g, " ")
    .trim()
}

function formatVmTag(stateRaw: string | undefined, lang: Lang): string {
  const st = (stateRaw || "").trim().toUpperCase()
  if (!st || st === "RUNNING") return ""
  if (st === "UNKNOWN" || st === "IDLE" || st === "STOPPED" || st === "SUSPENDED" || st === "PAUSED" || stateRaw === "待机") {
    return lang === "vi" ? " (VM chờ)" : lang === "en" ? " (VM standby)" : "（VM 待机）"
  }
  if (st === "DISABLED" || stateRaw === "已禁用") {
    return lang === "vi" ? " (VM đang tắt)" : lang === "en" ? " (VM disabled)" : "（VM 已禁用）"
  }
  return ` (VM: ${st})`
}

function summarizeModelText(raw: string, lang: Lang): string {
  const txt = stripWidgetMarkup(raw)
  if (!txt) return ""
  const low = txt.toLowerCase()
  if (/近\s*7\s*天|7\s*天|last\s*7\s*days?|7[\s-]*days?|weekly/i.test(txt) && /额度|限额|上限|耗尽|用完|用尽|quota|limit/i.test(txt)) {
    return lang === "vi" ? "Hết hạn mức video 7 ngày" : lang === "en" ? "7-day video limit reached" : "近7天视频额度已达上限"
  }
  if (/滚动\s*24\s*小时|24\s*小时|24h|rolling\s*24|daily/i.test(txt) && /额度|限额|上限|耗尽|用完|用尽|quota|limit/i.test(txt)) {
    return lang === "vi" ? "Hết hạn mức video 24h" : lang === "en" ? "24h video limit reached" : "24h视频额度已达上限"
  }
  if (/视频额度已达上限|视频额度已耗尽|额度已用完|额度已耗尽|已达上限|quota\s*(?:is\s*)?(?:exhausted|reached)|limit\s*reached/i.test(txt)) {
    return lang === "vi" ? "Hết hạn mức video" : lang === "en" ? "Video quota reached" : "视频额度已达上限"
  }
  if (/等待生成超时|生成超时|timed\s*out|timeout/i.test(low) || /等待生成超时|生成超时/.test(txt)) {
    return lang === "vi" ? "Quá thời gian tạo" : lang === "en" ? "Generation timed out" : "生成超时"
  }
  if (/地区不可用|国家.*不支持|地区.*不支持|region.*unavailable|country.*not\s*available/i.test(txt)) {
    return lang === "vi" ? "IP/khu vực không được hỗ trợ" : lang === "en" ? "Region/IP not supported" : "当前地区/IP不可用"
  }
  if (/过载|503|暂时不可用|service\s*unavailable|overloaded/i.test(txt)) {
    return lang === "vi" ? "Máy chủ Muse quá tải (503)" : lang === "en" ? "Muse server overloaded (503)" : "Muse 服务过载 (503)"
  }
  if (/(?:正在|已收到|收到|已开始|已按|我来按|全新文生视频|直接生成中)[^。]{0,60}(?:生成|制作|渲染|视频|brief|首帧)/i.test(txt)) {
    return lang === "vi"
      ? "Muse chỉ phản hồi xác nhận, chưa trả file"
      : lang === "en"
        ? "Muse acknowledged without returning a media file"
        : "模型仅回复确认文本，未产出媒体文件"
  }
  return txt.length > 120 ? `${txt.slice(0, 120)}...` : txt
}

const SERVER_EXACT_VI: Record<string, string> = {
  "代理已修改，请重新测试": "Proxy đã thay đổi, cần kiểm tra lại",
  "代理配置已保存，账号浏览器状态待测试": "Đã lưu proxy, cần kiểm tra trình duyệt",
  "代理已从代理池移除": "Proxy đã bị gỡ khỏi pool",
  "账号不存在": "Tài khoản không tồn tại",
  "该账号没有 cookie": "Tài khoản chưa có Cookie",
  "账号无有效 cookie": "Tài khoản chưa có Cookie hợp lệ",
  "账号正在执行任务或检测，请稍后再试": "Tài khoản đang chạy tác vụ, thử lại sau",
  "账号正在执行任务或检测，请稍后再修改代理": "Tài khoản đang chạy tác vụ, thử lại sau",
  "代理池条目不存在": "Không tìm thấy proxy trong pool",
  "代理条目不存在": "Không tìm thấy proxy",
  "会话有效": "Phiên hợp lệ",
  "会话有效；额度读取失败": "Phiên hợp lệ, chưa đọc được hạn mức",
  "会话有效，可正常生成": "Phiên hợp lệ",
  "已更新 cookie": "Đã cập nhật Cookie",
  "已手动解除视频冷却": "Đã gỡ tạm nghỉ video",
  "Muse 会话认证失败": "Xác thực phiên Muse thất bại",
  "Muse 会话检查通过（未配置代理）": "Phiên Muse hợp lệ (mạng mặc định)",
  "代理出口与 Muse 会话检查通过；生成能力请使用账号测试和实际任务验证": "Proxy và phiên Muse hợp lệ",
  "代理可连接，但 Muse 会话认证失败，请重新导入 Cookie": "Proxy thông nhưng phiên Muse lỗi, hãy nhập lại Cookie",
  "代理出口检测失败，请检查代理地址、认证和网络": "Kiểm tra đầu ra proxy thất bại",
  "代理出口检测未成功，请检查代理连接或认证": "Kiểm tra đầu ra proxy thất bại, kiểm tra kết nối hoặc xác thực",
  "账号代理浏览器连接失败，请检查节点或认证；未回退直连": "Trình duyệt không kết nối được qua proxy, kiểm tra node hoặc xác thực",
  "账号代理认证失败 (HTTP 407)，请检查代理用户名和密码": "Sai tài khoản/mật khẩu proxy (HTTP 407)",
  "账号代理认证失败 (HTTP 407)，未完成 VM 唤醒": "Sai tài khoản/mật khẩu proxy (HTTP 407), chưa đánh thức được VM",
  "账号代理认证失败 (HTTP 407)，未完成 VM 状态确认": "Sai tài khoản/mật khẩu proxy (HTTP 407), chưa kiểm tra được VM",
  "账号代理认证失败 (HTTP 407)，One-Tap 免密续签中止": "Sai tài khoản/mật khẩu proxy (HTTP 407), dừng gia hạn One-Tap",
  "会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie": "Phiên đã hết hạn (HTTP 401), cần đăng nhập lại hoặc cập nhật Cookie",
  "会话认证失败 (/api/hatch/invite HTTP 401)，请在官网确认登录后重新导入 cookie": "Phiên đã hết hạn (HTTP 401), cần đăng nhập lại hoặc cập nhật Cookie",
  "会话认证失败 (HTTP 401)，请在官网确认登录后重新导入 cookie": "Phiên đã hết hạn (HTTP 401), cần đăng nhập lại hoặc cập nhật Cookie",
  "等待生成超时，未出现新的生成结果": "Hết thời gian chờ nhưng chưa có file kết quả",
  "排队时限已到，尚未开始生成；请稍后重试或调整独立排队时限": "Hết thời gian chờ hàng đợi, chưa bắt đầu tạo",
  "生成时限已到（不含排队时间），已停止等待": "Hết thời gian tạo, đã dừng chờ",
  "生成准备超时（不含排队时间），尚未发送本次提示词": "Quá thời gian chuẩn bị, chưa gửi được prompt",
  "等待空闲账号超时，当前所有账号均处于繁忙中": "Tất cả tài khoản đều đang bận, quá thời gian chờ",
  "所有可用账号均已尝试，无更多备用账号": "Đã thử tất cả tài khoản khả dụng, không còn tài khoản dự phòng",
  "没有可用账号": "Chưa có tài khoản khả dụng",
  "没有可用账号，请先在管理页面导入 cookie": "Chưa có tài khoản khả dụng, hãy đăng nhập hoặc nhập Cookie",
  "没有可用的生成账号，请检查账号池": "Không có tài khoản khả dụng, kiểm tra danh sách tài khoản",
  "暂无未冷却的可用视频账号，请稍后再试或导入新账号": "Tất cả tài khoản video đều đang tạm nghỉ, thử lại sau hoặc thêm tài khoản",
  "服务重启中断了任务，请重新提交": "Tác vụ bị ngắt do máy chủ khởi động lại, hãy gửi lại",
  "另一路并行生成已先出片，本路已取消": "Đã hủy vì luồng song song khác hoàn tất trước",
  "客户端已断开连接，终止生成任务": "Kết nối phía gọi đã đóng, đã dừng tác vụ",
  "Muse 未建立生成会话 (history 404)": "Muse chưa tạo được phiên sinh media (404)",
  "Muse 未建立视频任务线程，页面在提交结束后持续无响应（已提前停止等待）": "Muse không khởi tạo được luồng tạo video, đã dừng sớm",
  "页面网关连接超时 (Connecting...)，正在自动切换账号": "Quá thời gian kết nối cổng Muse, đang tự chuyển tài khoản",
  "muse.ai 页面加载超时（未出现聊天输入框），请检查服务器网络后重试；未确认会话失效": "Trang Muse tải quá thời gian chờ, chưa xác nhận lỗi phiên",
  "额度面板未读到有效数据；旧缓存未覆盖": "Không đọc được hạn mức từ Muse, giữ nguyên dữ liệu cũ",
  "额度面板未读到有效用量；旧缓存未覆盖": "Không đọc được hạn mức từ Muse, giữ nguyên dữ liệu cũ",
  "等待助手回复超时": "Quá thời gian chờ Muse phản hồi",
  "正在启动临时浏览器…": "Đang khởi động trình duyệt tạm...",
  "等待用户在浏览器画面中完成 Muse 登录…": "Chờ đăng nhập Muse trên màn hình...",
  "正在保存账号凭证到账号池…": "Đang lưu Cookie...",
  "已导入并通过检测": "Đã nhập và đạt kiểm tra",
  "已更新并通过检测": "Đã cập nhật và đạt kiểm tra",
  "已导入，部分检测未通过": "Đã nhập, một số kiểm tra chưa đạt",
  "已更新，部分检测未通过": "Đã cập nhật, một số kiểm tra chưa đạt",
  "代理池无空闲代理，已停止该行（未回退直连）": "Hết slot proxy trống, đã dừng dòng này",
  "此实例通过镜像部署，请从配置的仓库分支构建并更新容器": "Bản triển khai Docker, hãy build lại image để cập nhật",
  "仍有任务排队或运行，请等待任务完成后更新": "Đang có tác vụ chạy, chờ hoàn tất trước khi cập nhật",
  "远端提交读取失败": "Không đọc được commit từ xa",
  "远端版本文件读取失败": "Không đọc được phiên bản từ xa",
  "未解析到任何 cookie，请检查格式": "Không phân tích được cookie, kiểm tra lại định dạng",
  "未解析到 cookie": "Không phân tích được cookie",
  "已有自动导入任务正在运行，请等待完成或先停止": "Đang có tác vụ tự động nhập chạy",
  "One-Tap 免密卡片不可用或已失效，请在官网重新登录一次": "One-Tap đã hết hiệu lực, hãy đăng nhập lại Muse",
  "One-Tap 免密续签需二次验证 (2FA)": "Gia hạn One-Tap yêu cầu xác minh 2FA",
  "账号需在官网确认重新激活 (reactivation_required)": "Tài khoản cần xác nhận kích hoạt lại trên muse.ai",
  "One-Tap 免密续签未下发新 hatch_sess": "Gia hạn One-Tap không cấp được phiên mới",
  "账号缺少 __Host-hatch_one_tap 免密凭据，无法自动免密续签": "Thiếu cookie One-Tap, không thể tự gia hạn 30 ngày",
}

const SERVER_EXACT_EN: Record<string, string> = {
  "代理已修改，请重新测试": "Proxy changed, retest required",
  "代理配置已保存，账号浏览器状态待测试": "Proxy saved, browser check pending",
  "代理已从代理池移除": "Proxy removed from pool",
  "账号不存在": "Account not found",
  "该账号没有 cookie": "Account has no cookies",
  "账号无有效 cookie": "Account has no valid cookies",
  "账号正在执行任务或检测，请稍后再试": "Account is busy, retry later",
  "账号正在执行任务或检测，请稍后再修改代理": "Account is busy, retry later",
  "代理池条目不存在": "Pool proxy not found",
  "代理条目不存在": "Proxy not found",
  "会话有效": "Session valid",
  "会话有效；额度读取失败": "Session valid, quota read failed",
  "会话有效，可正常生成": "Session valid",
  "已更新 cookie": "Cookies updated",
  "已手动解除视频冷却": "Video cooldown cleared",
  "Muse 会话认证失败": "Muse session authentication failed",
  "Muse 会话检查通过（未配置代理）": "Muse session valid (default network)",
  "代理出口与 Muse 会话检查通过；生成能力请使用账号测试和实际任务验证": "Proxy egress and Muse session verified",
  "代理可连接，但 Muse 会话认证失败，请重新导入 Cookie": "Proxy reachable, Muse session failed",
  "代理出口检测失败，请检查代理地址、认证和网络": "Proxy egress check failed",
  "代理出口检测未成功，请检查代理连接或认证": "Proxy egress check failed, verify proxy and credentials",
  "账号代理浏览器连接失败，请检查节点或认证；未回退直连": "Browser proxy connection failed, check node or auth",
  "账号代理认证失败 (HTTP 407)，请检查代理用户名和密码": "Proxy auth failed (HTTP 407), check username/password",
  "账号代理认证失败 (HTTP 407)，未完成 VM 唤醒": "Proxy auth failed (HTTP 407) during VM wake",
  "账号代理认证失败 (HTTP 407)，未完成 VM 状态确认": "Proxy auth failed (HTTP 407) during VM check",
  "账号代理认证失败 (HTTP 407)，One-Tap 免密续签中止": "Proxy auth failed (HTTP 407), One-Tap renewal stopped",
  "会话认证失败 (/api/session HTTP 401)，请在官网确认登录后重新导入 cookie": "Session expired (HTTP 401), sign in again or update cookies",
  "会话认证失败 (/api/hatch/invite HTTP 401)，请在官网确认登录后重新导入 cookie": "Session expired (HTTP 401), sign in again or update cookies",
  "会话认证失败 (HTTP 401)，请在官网确认登录后重新导入 cookie": "Session expired (HTTP 401), sign in again or update cookies",
  "等待生成超时，未出现新的生成结果": "Generation timed out with no output media",
  "排队时限已到，尚未开始生成；请稍后重试或调整独立排队时限": "Queue timeout reached before generation started",
  "生成时限已到（不含排队时间），已停止等待": "Generation time limit reached",
  "生成准备超时（不含排队时间），尚未发送本次提示词": "Preparation timed out before sending prompt",
  "等待空闲账号超时，当前所有账号均处于繁忙中": "All accounts are busy, wait timed out",
  "所有可用账号均已尝试，无更多备用账号": "All available accounts tried, no fallback left",
  "没有可用账号": "No available accounts",
  "没有可用账号，请先在管理页面导入 cookie": "No available accounts, import cookies first",
  "没有可用的生成账号，请检查账号池": "No accounts available for generation",
  "暂无未冷却的可用视频账号，请稍后再试或导入新账号": "All video accounts are cooling down, retry later or add accounts",
  "服务重启中断了任务，请重新提交": "Interrupted by server restart, please resubmit",
  "另一路并行生成已先出片，本路已取消": "Cancelled because parallel attempt finished first",
  "客户端已断开连接，终止生成任务": "Client disconnected, task stopped",
  "Muse 未建立生成会话 (history 404)": "Muse did not create generation session (404)",
  "Muse 未建立视频任务线程，页面在提交结束后持续无响应（已提前停止等待）": "Muse did not start video thread, aborted early",
  "页面网关连接超时 (Connecting...)，正在自动切换账号": "Muse gateway timed out, switching account",
  "muse.ai 页面加载超时（未出现聊天输入框），请检查服务器网络后重试；未确认会话失效": "Muse page load timed out, session not confirmed invalid",
  "额度面板未读到有效数据；旧缓存未覆盖": "Could not read quota from Muse, kept previous cache",
  "额度面板未读到有效用量；旧缓存未覆盖": "Could not read quota from Muse, kept previous cache",
  "等待助手回复超时": "Timed out waiting for Muse reply",
  "正在启动临时浏览器…": "Starting temporary browser...",
  "等待用户在浏览器画面中完成 Muse 登录…": "Waiting for Muse login...",
  "正在保存账号凭证到账号池…": "Saving cookies...",
  "已导入并通过检测": "Imported and verified",
  "已更新并通过检测": "Updated and verified",
  "已导入，部分检测未通过": "Imported with warnings",
  "已更新，部分检测未通过": "Updated with warnings",
  "代理池无空闲代理，已停止该行（未回退直连）": "No free proxy slots, stopped",
  "此实例通过镜像部署，请从配置的仓库分支构建并更新容器": "Managed image deployment, rebuild container to update",
  "仍有任务排队或运行，请等待任务完成后更新": "Tasks are still running, wait before updating",
  "远端提交读取失败": "Failed to fetch remote commits",
  "远端版本文件读取失败": "Failed to fetch remote version",
  "未解析到任何 cookie，请检查格式": "No cookies parsed, check format",
  "未解析到 cookie": "No cookies parsed",
  "已有自动导入任务正在运行，请等待完成或先停止": "An auto-import job is already running",
  "One-Tap 免密卡片不可用或已失效，请在官网重新登录一次": "One-Tap credential expired, sign in on muse.ai",
  "One-Tap 免密续签需二次验证 (2FA)": "One-Tap renewal requires 2FA",
  "账号需在官网确认重新激活 (reactivation_required)": "Account requires reactivation on muse.ai",
  "One-Tap 免密续签未下发新 hatch_sess": "One-Tap renewal returned no new session",
  "账号缺少 __Host-hatch_one_tap 免密凭据，无法自动免密续签": "Missing One-Tap cookie for 30-day auto renewal",
}

const WRAPPER_PREFIXES: Array<[RegExp, Record<Lang, string>]> = [
  [/^保活未确认（保留账号状态）:\s*(.+)$/, { vi: "Gia hạn chưa xác nhận (giữ trạng thái cũ)", en: "Keep-alive unconfirmed (status kept)", zh: "保活未确认（保留账号状态）" }],
  [/^测试未确认（保留账号状态）:\s*(.+)$/, { vi: "Kiểm tra chưa xác nhận (giữ trạng thái cũ)", en: "Check unconfirmed (status kept)", zh: "测试未确认（保留账号状态）" }],
  [/^保活认证失败:\s*(.+)$/, { vi: "Xác thực gia hạn lỗi", en: "Keep-alive auth failed", zh: "保活认证失败" }],
  [/^额度查询失败:\s*(.+)$/, { vi: "Lỗi kiểm tra hạn mức", en: "Quota check failed", zh: "额度查询失败" }],
  [/^代理异常:\s*(.+)$/, { vi: "Lỗi proxy", en: "Proxy error", zh: "代理异常" }],
  [/^任务异常:\s*(.+)$/, { vi: "Lỗi tác vụ", en: "Task error", zh: "任务异常" }],
  [/^额度受限:\s*(.+)$/, { vi: "Giới hạn hạn mức", en: "Quota limited", zh: "额度受限" }],
  [/^过载期间任务超时:\s*(.+)$/, { vi: "Quá thời gian khi Muse quá tải", en: "Timed out during overload", zh: "过载期间任务超时" }],
  [/^生成失败:\s*(.+)$/, { vi: "Tạo thất bại", en: "Generation failed", zh: "生成失败" }],
]

const SERVER_PATTERNS_VI: Array<[RegExp, string]> = [
  [/^缺少核心 cookie：(.*?)，该账号可能无法生成$/, "Thiếu cookie cốt lõi: $1"],
  [/^已添加账号:\s*(.*)$/, "Đã thêm: $1"],
  [/^已更新账号:\s*(.*)$/, "Đã cập nhật: $1"],
  [/^账号代理请求(?:\s+\S+)?\s*失败\s*\(([^)]+)\).*$/, "Lỗi kết nối qua proxy ($1), kiểm tra node hoặc xác thực"],
  [/^经账号代理唤醒或确认 VM 失败\s*\(([^)]+)\).*$/, "Không đánh thức được VM qua proxy ($1)"],
  [/^(\S+)\s+网络请求失败\s*\(([^)]+)\).*$/, "Lỗi mạng khi gọi $1 ($2)"],
  [/^额度接口未返回有效用量\s*\((HTTP \d+)\)$/, "API hạn mức không trả dữ liệu hợp lệ ($1)"],
  [/^(\/api\/\S+)\s+HTTP\s+(\d+)[：:]\s*.*$/, "Muse trả về $2 tại $1, chưa kết luận lỗi Cookie"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+未返回\s+assigned\s+会话（status=([^）]+)）.*$/, "Muse chưa cấp workspace (status=$2), đã giữ Cookie mới"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+返回非\s*JSON.*$/, "Muse trả phản hồi không hợp lệ tại $1, chưa xác nhận phiên"],
  [/^Noise\s*(?:对话)?轮询断连(?:\s*\(([^)]+)\))?(?::\s*(.*))?$/, "Mất kết nối phiên tới máy chủ Muse"],
  [/^Noise\s*(?:对话)?重连失败:\s*(.*)$/, "Không kết nối lại được tới máy chủ Muse"],
  [/^会话已被 muse\.ai 登出.*$/, "Phiên đã bị Muse đăng xuất, cần đăng nhập lại"],
  [/^全部视频账号均在额度冷却中.*预计最早\s*([^\s，,]+)\s*恢复.*$/, "Tất cả tài khoản video đang tạm nghỉ, sớm nhất hồi lúc $1"],
  [/^指定账号\s*(.*?)\s*不存在或已禁用$/, "Tài khoản $1 không tồn tại hoặc đang tắt"],
  [/^检测到人工验证（(.+)），请打开画面手动完成$/, "Cần xác minh tay ($1)"],
  [/^页面提示错误（(.+)），已暂停避免重复提交$/, "Lỗi trang ($1), đã tạm dừng"],
  [/^代理\s*(.*?)\s*已达上限（(\d+)\/(\d+)\s*个账号），已阻止绑定$/, "Proxy $1 đạt giới hạn ($2/$3)"],
  [/^One-Tap\s+免密续签被拒\s*\((HTTP \d+)\)$/, "Gia hạn One-Tap bị từ chối ($1)"],
  [/^One-Tap\s+免密续签不可用\s*\(([^)]+)\)$/, "Gia hạn One-Tap không khả dụng ($1)"],
]

const SERVER_PATTERNS_EN: Array<[RegExp, string]> = [
  [/^缺少核心 cookie：(.*?)，该账号可能无法生成$/, "Missing required cookie: $1"],
  [/^已添加账号:\s*(.*)$/, "Added: $1"],
  [/^已更新账号:\s*(.*)$/, "Updated: $1"],
  [/^账号代理请求(?:\s+\S+)?\s*失败\s*\(([^)]+)\).*$/, "Proxy request failed ($1), check proxy or auth"],
  [/^经账号代理唤醒或确认 VM 失败\s*\(([^)]+)\).*$/, "Failed to wake/check VM via proxy ($1)"],
  [/^(\S+)\s+网络请求失败\s*\(([^)]+)\).*$/, "Network request to $1 failed ($2)"],
  [/^额度接口未返回有效用量\s*\((HTTP \d+)\)$/, "Quota API returned no valid usage ($1)"],
  [/^(\/api\/\S+)\s+HTTP\s+(\d+)[：:]\s*.*$/, "Muse returned $2 on $1, cookie not confirmed invalid"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+未返回\s+assigned\s+会话（status=([^）]+)）.*$/, "Workspace not assigned yet (status=$2), rotated cookie saved"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+返回非\s*JSON.*$/, "Invalid non-JSON response on $1, session unconfirmed"],
  [/^Noise\s*(?:对话)?轮询断连(?:\s*\(([^)]+)\))?(?::\s*(.*))?$/, "Lost connection to Muse VM session"],
  [/^Noise\s*(?:对话)?重连失败:\s*(.*)$/, "Failed to reconnect to Muse VM session"],
  [/^会话已被 muse\.ai 登出.*$/, "Signed out by Muse, please sign in again"],
  [/^全部视频账号均在额度冷却中.*预计最早\s*([^\s，,]+)\s*恢复.*$/, "All video accounts cooling down, earliest recovery at $1"],
  [/^指定账号\s*(.*?)\s*不存在或已禁用$/, "Account $1 not found or disabled"],
  [/^检测到人工验证（(.+)），请打开画面手动完成$/, "Human verification required ($1)"],
  [/^页面提示错误（(.+)），已暂停避免重复提交$/, "Page error ($1), paused"],
  [/^代理\s*(.*?)\s*已达上限（(\d+)\/(\d+)\s*个账号），已阻止绑定$/, "Proxy $1 at capacity ($2/$3)"],
  [/^One-Tap\s+免密续签被拒\s*\((HTTP \d+)\)$/, "One-Tap renewal rejected ($1)"],
  [/^One-Tap\s+免密续签不可用\s*\(([^)]+)\)$/, "One-Tap renewal unavailable ($1)"],
]

const SERVER_EN_EXACT_VI: Record<string, string> = {
  "Invalid password": "Sai mật khẩu",
  "Invalid API key": "API Key không đúng",
  "Current password is incorrect": "Mật khẩu hiện tại không đúng",
  "Password must be at least 4 characters": "Mật khẩu tối thiểu 4 ký tự",
  "Admin password already configured": "Mật khẩu quản trị đã được thiết lập",
  "Too many failed attempts, try again later": "Thử sai quá nhiều lần, vui lòng thử lại sau",
  "Cross-origin request blocked": "Yêu cầu khác nguồn bị chặn",
  "ws handshake timed out": "Quá thời gian bắt tay kết nối tới máy chủ Muse",
  "chat/stream retries exhausted": "Thử kết nối luồng Muse nhiều lần đều thất bại",
}

const SERVER_EN_EXACT_ZH: Record<string, string> = {
  "Invalid password": "密码错误",
  "Invalid API key": "API Key 无效",
  "Current password is incorrect": "当前密码不正确",
  "Password must be at least 4 characters": "密码至少 4 个字符",
  "Admin password already configured": "管理员密码已设置",
  "Too many failed attempts, try again later": "失败次数过多，请稍后再试",
  "Cross-origin request blocked": "已拦截跨源请求",
  "ws handshake timed out": "WebSocket 握手超时",
  "chat/stream retries exhausted": "流式连接多次重试均失败",
}

const SERVER_EN_EXACT_EN: Record<string, string> = {
  "ws handshake timed out": "Muse WebSocket handshake timed out",
  "chat/stream retries exhausted": "Muse stream retries exhausted",
}

function translateStructuredMessage(trimmed: string, lang: Lang, depth: number): string {
  // 1. Keepalive / session status notes (both legacy VM: UNKNOWN / middot and new clean format)
  const kaAuto = trimmed.match(
    /^会话有效\s*[\u00b7,，]\s*(?:(免密续签30天)\s*[\u00b7,，]\s*)?自动保活(?:\s*(?:\(VM:\s*([^)]+)\)|（VM\s*[:：]?\s*([^）]+)）))?$/
  )
  if (kaAuto) {
    const hasOt = Boolean(kaAuto[1])
    const vmTag = formatVmTag(kaAuto[2] || kaAuto[3], lang)
    if (lang === "vi") {
      return `${hasOt ? "Phiên hợp lệ, gia hạn One-Tap 30d" : "Phiên hợp lệ, tự gia hạn"}${vmTag}`
    }
    if (lang === "en") {
      return `${hasOt ? "Session valid, One-Tap 30d renewed" : "Session valid, auto keep-alive"}${vmTag}`
    }
    return `${hasOt ? "会话有效，免密续签30天，自动保活" : "会话有效，自动保活"}${vmTag}`
  }

  const kaManual = trimmed.match(
    /^会话正常(?:\s*[\u00b7,，]\s*(免密续签30天))?(?:\s*(?:\(VM:\s*([^)]+)\)|（VM\s*[:：]?\s*([^）]+)）))?$/
  )
  if (kaManual) {
    const hasOt = Boolean(kaManual[1])
    const vmTag = formatVmTag(kaManual[2] || kaManual[3], lang)
    if (lang === "vi") {
      return `${hasOt ? "Phiên bình thường, gia hạn One-Tap 30d" : "Phiên bình thường"}${vmTag}`
    }
    if (lang === "en") {
      return `${hasOt ? "Session valid, One-Tap 30d renewed" : "Session valid"}${vmTag}`
    }
    return `${hasOt ? "会话正常，免密续签30天" : "会话正常"}${vmTag}`
  }

  // 2. Video quota / timeout cooldown notes (legacy emoji + raw Chinese prose and new compact form)
  const cool = trimmed.match(
    /^(?:⏳\s*)?视频(额度|超时)冷却至\s*([0-9:]+)\s*（24h已出\s*(\d+)\s*条）(?:\s*[:：]\s*(.+))?$/
  )
  if (cool) {
    const kind = cool[1]
    const wake = cool[2]
    const cnt = cool[3]
    const rawReason = cool[4] || ""
    const reason = rawReason ? summarizeModelText(rawReason, lang) : ""
    if (lang === "vi") {
      const head = kind === "超时"
        ? `Tạm nghỉ timeout đến ${wake} (24h: ${cnt})`
        : `Tạm nghỉ video đến ${wake} (24h: ${cnt})`
      return reason ? `${head}: ${reason}` : head
    }
    if (lang === "en") {
      const head = kind === "超时"
        ? `Timeout cooldown until ${wake} (24h: ${cnt})`
        : `Video cooldown until ${wake} (24h: ${cnt})`
      return reason ? `${head}: ${reason}` : head
    }
    const head = `视频${kind}冷却至 ${wake}（24h已出 ${cnt} 条）`
    return reason ? `${head}: ${reason}` : head
  }

  // 3. Quota exhausted / Service busy / Model returned text only (summarize raw Muse prose cleanly)
  const quotaExh = trimmed.match(/^账号视频\/媒体额度已耗尽[:：]\s*(.+)$/)
  if (quotaExh) {
    return summarizeModelText(quotaExh[1], lang)
  }

  const busy = trimmed.match(/^Muse\s+媒体服务暂时不可用（上游过载\/503）[^:：]*(?:[:：]\s*(.+))?$/)
  if (busy) {
    return lang === "vi"
      ? "Dịch vụ tạo media của Muse đang quá tải (503), thử lại sau"
      : lang === "en"
        ? "Muse media service overloaded (503), retry later"
        : "Muse 媒体服务暂时不可用（上游过载/503）"
  }

  const textOnly = trimmed.match(/^模型未生成媒体，仅返回文本[:：]\s*(.+)$/)
  if (textOnly) {
    const inner = summarizeModelText(textOnly[1], lang)
    if (lang === "vi") {
      if (inner.startsWith("Hết hạn mức") || inner.startsWith("IP/khu vực") || inner.startsWith("Máy chủ Muse") || inner.startsWith("Muse chỉ phản hồi")) {
        return inner
      }
      return `Muse chỉ trả về chữ, không có file: ${inner}`
    }
    if (lang === "en") {
      if (inner.includes("limit reached") || inner.includes("quota reached") || inner.includes("not supported") || inner.includes("overloaded") || inner.startsWith("Muse acknowledged")) {
        return inner
      }
      return `Muse returned text only: ${inner}`
    }
    return `模型未生成媒体，仅返回文本: ${inner}`
  }

  // 4. Outer wrappers with nested inner errors (recursive translation, capped depth)
  if (depth < 2) {
    for (const [re, labels] of WRAPPER_PREFIXES) {
      const m = trimmed.match(re)
      if (m) {
        const inner = translateStructuredMessage(m[1].trim(), lang, depth + 1)
        const label = labels[lang]
        // Avoid redundant "Task error: Muse returned text only..." when inner is already self-explanatory
        if (re.source.startsWith("^任务异常") && inner && !HAN_RE.test(inner) && lang !== "zh") {
          return inner
        }
        return `${label}: ${inner}`
      }
    }
  }

  // 5. Known English exact strings & proxy_err technical codes
  if (lang === "vi" && Object.prototype.hasOwnProperty.call(SERVER_EN_EXACT_VI, trimmed)) {
    return SERVER_EN_EXACT_VI[trimmed]
  }
  if (lang === "zh" && Object.prototype.hasOwnProperty.call(SERVER_EN_EXACT_ZH, trimmed)) {
    return SERVER_EN_EXACT_ZH[trimmed]
  }
  if (lang === "en" && Object.prototype.hasOwnProperty.call(SERVER_EN_EXACT_EN, trimmed)) {
    return SERVER_EN_EXACT_EN[trimmed]
  }
  const pxErr = trimmed.match(/^proxy_err:\s*(.+)$/i)
  if (pxErr) {
    if (lang === "vi") return `Lỗi đường truyền proxy (${pxErr[1].trim()})`
    if (lang === "zh") return `代理链路异常 (${pxErr[1].trim()})`
    return `Proxy transport error (${pxErr[1].trim()})`
  }

  if (lang === "zh" || !HAN_RE.test(trimmed)) {
    return trimmed
  }

  const exact = lang === "vi" ? SERVER_EXACT_VI : SERVER_EXACT_EN
  if (Object.prototype.hasOwnProperty.call(exact, trimmed)) {
    return exact[trimmed]
  }
  const patterns = lang === "vi" ? SERVER_PATTERNS_VI : SERVER_PATTERNS_EN
  for (const [re, rep] of patterns) {
    if (re.test(trimmed)) {
      return trimmed.replace(re, rep)
    }
  }
  return trimmed
}

export function translateServerMessage(raw: string | null | undefined, lang: Lang): string {
  if (!raw) return ""
  const cleaned = stripWidgetMarkup(raw)
  if (!cleaned) return ""
  return sanitizeDisplayText(translateStructuredMessage(cleaned, lang, 0))
}

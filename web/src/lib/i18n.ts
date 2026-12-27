import type { Lang } from "./types.ts"
import { sanitizeDisplayText } from "./utils.ts"

const LANG_STORE = "muse2api_lang"

export function loadInitialLang(): Lang {
  try {
    const v = localStorage.getItem(LANG_STORE)
    if (v === "vi" || v === "en") return v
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
  server_ready: "Máy chủ sẵn sàng",
  server_busy: "Đang xử lý ({n})",
  server_offline: "Mất kết nối",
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
  stat_cooling: "Tạm nghỉ",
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
  btn_auto_assign: "Tự gán proxy",
  btn_auto_assign_hint: "Phân bổ đều tài khoản chưa có proxy, tối đa {n} tài khoản mỗi proxy",
  label_max_acc_per_proxy: "Tối đa acc/proxy",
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
  btn_open_browser: "Mở trình duyệt",
  btn_proxy: "Proxy",
  btn_rename: "Đổi tên",
  btn_update_cookie: "Cập nhật Cookie",
  btn_reset_vm: "Reset VM",
  btn_clear_cooldown: "Gỡ tạm nghỉ",
  btn_disable_video: "Tắt tạo video",
  btn_enable_video: "Bật tạo video",
  btn_select_all: "Chọn tất cả",
  btn_deselect_all: "Bỏ chọn",
  btn_show: "Hiện",
  btn_hide: "Ẩn",
  btn_rotate: "Tạo mới",
  btn_relogin: "Đăng nhập lại",
  btn_auto_relogin: "Tự đăng nhập lại",
  btn_save_creds: "Thông tin đăng nhập",
  dlg_creds_title: "Thông tin đăng nhập (tự vào lại khi hết phiên)",
  label_creds_line: "Nhập email|pass|2fa, email|otp_url hoặc email tempmail.plus (để trống và Lưu để xóa)",
  creds_saved_tip: "Đã lưu thông tin đăng nhập (tự đăng nhập lại khi cookie hết hạn)",
  toast_creds_saved: "Đã lưu thông tin đăng nhập",
  toast_creds_cleared: "Đã xóa thông tin đăng nhập đã lưu",
  toast_auto_relogin_started: "Đã bắt đầu tự đăng nhập lại {n} tài khoản",

  search_accounts: "Tìm nhãn, ID, proxy, ghi chú...",
  search_tasks: "Tìm ID tác vụ, prompt...",
  filter_all: "Tất cả",
  filter_status_all: "Trạng thái: Tất cả",
  filter_near_video_limit: "Sắp chạm trần video",
  pool_sort_default: "Sắp xếp: Mặc định",
  pool_sort_video_7d_desc: "Video 7d (giây): Nhiều nhất",
  pool_sort_video_7d_asc: "Video 7d (giây): Ít nhất",
  pool_cap_title: "Quỹ video khả dụng (ước tính)",
  pool_cap_hint: "Ước tính tổng số giây video còn khả dụng trong chu kỳ tuần của từng tài khoản (bám mốc reset tuần từ Meta, mặc định {limit}s mỗi tài khoản khỏe có bật video; tài khoản tạm nghỉ tính 0s). Con số chỉ mang tính tham khảo dựa trên lịch sử chạy qua Muse2API, không đảm bảo chính xác tuyệt đối nếu tài khoản có dùng ngoài app hoặc Meta thay đổi hạn mức.",
  pool_cap_accounts: "{n} acc sẵn sàng video",
  pool_cap_accounts_cool: "{ready}/{n} sẵn sàng video ({c} tạm nghỉ)",
  pool_cap_used_24h: "24h qua: {s}s",
  pool_cap_recover_24h: "+{s}s trong 24h tới",
  pool_cap_recover_hint: "Số giây ước tính sẽ hồi lại trong 24 giờ tới từ các tài khoản sắp đến giờ reset tuần (hoặc video cũ tròn 7 ngày).",
  pool_next_slot: "Hồi lượt sớm nhất: {t}",
  pool_cap_adjust: "Chỉnh mốc",
  pool_video_limit_label: "Trần/acc",
  pool_near_video_pill: "Sắp trần: {n}",
  bulk_selected: "Đã chọn {n}",
  bulk_enable: "Bật",
  bulk_disable: "Tắt",
  bulk_quota: "Cập nhật hạn mức",
  bulk_clear_cooldown: "Gỡ tạm nghỉ",
  bulk_done: "Đã xử lý {ok}/{total} tài khoản",
  confirm_bulk_delete: "Xóa vĩnh viễn {n} tài khoản đã chọn? Thao tác này không thể hoàn tác.",
  acc_uses_tip: "Đã dùng: {n} lượt",
  btn_view_tasks: "Xem tác vụ",
  proxy_quarantine_warn: "{n} proxy bị tự tắt do lỗi IP ({names}).",
  pool_direct_proxy_warn: "{n} tài khoản đang bật nhưng chưa gắn proxy (đang dùng mạng mặc định của máy).",
  btn_view_proxies: "Xem Proxy",
  status_video_near_limit: "Sắp trần ({s}/{limit}s)",
  status_video_near_limit_tip: "Đã dùng {s}/{limit}s video trong 7 ngày qua ({w} video, còn khoảng {rem}s).",
  filter_kind_all: "Loại: Tất cả",
  status_ok: "Khả dụng",
  status_bad: "Lỗi",
  status_block_checkpoint: "Checkpoint",
  status_block_banned: "Bị khóa / Ban",
  status_block_age_verification: "Xác minh tuổi",
  status_block_vm_disabled: "VM bị tắt",
  status_block_waitlist: "Danh sách chờ",
  status_block_reactivation: "Cần kích hoạt lại",
  status_block_session_expired: "Hết phiên",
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
  badge_muse_ok: "Muse OK",
  badge_auto_disabled: "Tự loại bỏ",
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
  exp_warn_expired: "{dead} tài khoản đã hết phiên đăng nhập ({names}).",
  exp_warn_soon: "{names} sắp hết phiên đăng nhập dưới 3 ngày.",

  quota_unchecked: "Chưa kiểm tra",
  quota_used: "Đã dùng {pct}%",
  quota_reset: "Reset {t}",
  quota_video_sec: "Video 7d: {s}/{limit}s ({w})",
  quota_video_tip_7d: "7 ngày: {s}/{limit}s ({w} video, còn ~{rem}s)",
  quota_video_tip_24h: "24 giờ: {s}s ({n} video)",
  quota_video_tip_recover: "Hồi trong 24h tới: +{s}s",
  status_video_off: "Tắt video",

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
  dlg_cookie_hint: "Cookie bắt buộc: hatch_sess (hatch_vml là tùy chọn). Hỗ trợ nhãn|cookie, email|pass|cookie, email|pass|2fa|cookie, email|pass|invite_code|cookie, email|otp_url|cookie, hoặc email tempmail.plus|cookie (tự lưu thông tin cục bộ để tự vào lại khi hết hạn).",
  label_cookie_text: "Chuỗi Cookie",
  placeholder_cookie: "hatch_sess=...; hatch_vml=...\nhoặc nhiều dòng:\nemail|pass|invite_code|hatch_sess=...\nemail|https://otp.example/read?...|hatch_sess=...",
  label_account_label: "Nhãn tài khoản (tùy chọn)",
  placeholder_label: "muse-main",
  btn_import: "Nhập",
  toast_cookie_empty: "Vui lòng dán chuỗi Cookie",
  toast_imported_count: "Đã nhập {n} tài khoản",
  toast_imported_no_proxy: "Đã nhập {n} tài khoản (chưa gắn proxy, đang dùng mạng mặc định).",
  cookie_no_proxy_warn: "Tài khoản nhập từ cookie sẽ mặc định dùng mạng máy cho đến khi bạn gán proxy trong tab Proxy.",

  // Guided Login dialog
  dlg_guided_title: "Đăng nhập Muse trực tuyến",
  dlg_guided_hint: "Mở trình duyệt tạm truyền hình trực tiếp để bạn tự đăng nhập và lưu Cookie tự động.",
  label_target_account: "Tài khoản đích",
  opt_new_account: "Thêm tài khoản mới",
  label_login_proxy: "Proxy đăng nhập",
  opt_proxy_default: "Mạng mặc định",
  opt_proxy_account: "Dùng proxy đã lưu của tài khoản",
  opt_proxy_custom: "Chỉ định proxy",
  guided_default_proxy_warn: "Đang chọn Mạng mặc định (không qua proxy). Chọn Chỉ định proxy ở trên nếu tài khoản cần đi qua proxy.",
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
  toast_browser_opened: "Đã mở trình duyệt cho {name}",
  toast_browser_popup_blocked: "Trình duyệt chặn mở tab mới, hãy cho phép popup cho trang này",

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
  dlg_ai_hint: "Mỗi dòng một tài khoản: email|pass|2fa, email|pass|invite_code|cookie, email|otp_url (như otp.haiproxy.top), hoặc email|https://tempmail.plus/... (tự đọc mã 6 số, cột cuối tùy chọn là proxy http://, socks5://, socks5h://). Tự lưu thông tin cục bộ để tự đăng nhập lại khi cookie hết hạn.",
  label_ai_list: "Danh sách tài khoản",
  btn_paste: "Dán",
  btn_demo: "Mẫu",
  btn_validate: "Kiểm tra",
  btn_clear: "Xóa trắng",
  opt_ai_upsert: "Cập nhật nếu trùng nhãn",
  opt_ai_save_creds: "Lưu thông tin đăng nhập để tự vào lại",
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
  ai_pool_slots: "Còn {free}/{total} chỗ trên {enabled} proxy",
  ai_validate_ok: "Hợp lệ {ok} dòng, lỗi {err} dòng",
  ai_new: "Mới",
  ai_update: "Cập nhật",
  ai_none: "Không",
  ai_st_pending: "Đang chờ",
  ai_st_logging_in: "Đang đăng nhập",
  ai_st_needs_human: "Cần xác minh tay",
  ai_st_testing_http: "Kiểm tra HTTP",
  ai_st_testing_browser: "Kiểm tra trình duyệt",
  ai_st_succeeded: "Thành công",
  ai_st_warning: "Cảnh báo",
  ai_st_failed: "Thất bại",
  ai_st_skipped: "Đã bỏ qua",
  ai_job_running: "Đang chạy",
  ai_job_finished: "Hoàn tất",
  ai_job_cancelled: "Đã dừng",
  ai_summary_line: "{status}: {ok}/{total} xong, {warn} cảnh báo, {fail} lỗi",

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
  btn_checking_ip: "Đang kiểm tra IP...",
  label_proxy_urls: "Danh sách liên kết",
  label_proxy_name: "Tên proxy (tùy chọn)",
  btn_import_proxy: "Nhập proxy",
  wg_ready: "wiremux sẵn sàng",
  wg_missing: "chưa có wiremux",

  // Tasks
  dur_queue: "Chờ",
  btn_copy_error: "Sao chép lỗi",
  btn_copy_note: "Sao chép ghi chú",
  btn_copy_diagnostics: "Sao chép báo cáo lỗi",
  toast_error_copied: "Đã sao chép chi tiết lỗi",
  toast_note_copied: "Đã sao chép ghi chú tài khoản",
  toast_diagnostics_copied: "Đã sao chép báo cáo chẩn đoán (đã ẩn API Key và mật khẩu)",
  settings_diag_title: "Báo cáo chẩn đoán nhanh",
  settings_diag_desc: "Gom phiên bản, trạng thái worker và danh sách lỗi gần nhất (tự động ẩn API Key, cookie, mật khẩu proxy) để gửi hỗ trợ kỹ thuật.",
  dur_gen: "Tạo",
  dur_total: "Tổng",
  view_result: "Mở",
  tasks_limit_note: "Hiển thị tối đa 200 tác vụ gần nhất.",
  search_media: "Tìm tên tệp...",
  media_total_size: "Tổng {size}",
  studio_pool_video_left: "Quỹ video ~{s}s",
  confirm_clear_tasks: "Xóa toàn bộ lịch sử tác vụ? Tệp media đã tạo vẫn được giữ nguyên.",
  confirm_reset_vm: "Reset VM cho \"{name}\"? Thao tác này xóa sạch lịch sử chat và tệp trong workspace Muse rồi cấp VM mới qua HTTP bằng proxy hiện tại.",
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
  label_refs: "Tệp tham chiếu",
  label_video_mode: "Chế độ video",
  studio_mode_auto: "Tự động",
  studio_mode_edit: "Chỉnh sửa",
  studio_mode_extend: "Nối tiếp",
  studio_mode_need_video: "Gắn ít nhất 1 video mẫu (@Video1) để kích hoạt Chỉnh sửa / Nối tiếp.",
  studio_drop_title: "Kéo thả hoặc chọn tệp tham chiếu",
  studio_drop_sub: "Tối đa {n} tệp (Ảnh, Video, Audio, PDF), tối đa 40 MB/tệp, tổng 100 MB",
  studio_add_url: "Thêm URL",
  studio_url_placeholder: "https://... (ảnh, video, audio hoặc PDF)",
  studio_url_add_btn: "Thêm",
  studio_url_invalid: "URL phải bắt đầu bằng http:// hoặc https://",
  studio_ref_kind_image: "Ảnh",
  studio_ref_kind_video: "Video",
  studio_ref_kind_audio: "Âm thanh",
  studio_ref_kind_doc: "PDF",
  studio_dur_range: "{s}s (4 đến 30s)",
  studio_clear_refs: "Xóa hết",
  studio_advanced: "Tùy chọn API nâng cao",
  studio_label_model: "Model",
  studio_label_resolution: "Độ phân giải",
  studio_res_auto: "Mặc định",
  studio_label_response_format: "Định dạng trả về",
  studio_label_timeout: "Giới hạn chờ (giây)",
  studio_timeout_placeholder: "Mặc định máy chủ (10 đến {max})",
  studio_label_extra: "Chỉ dẫn bổ sung (extra)",
  studio_extra_placeholder: "Ví dụ: phong cách điện ảnh, không phụ đề...",
  studio_stage_title: "Sân khấu xem trước",
  studio_stage_ready: "Sẵn sàng",
  studio_stage_empty_title: "Thành phẩm sẽ hiển thị tại đây",
  studio_stage_empty_sub: "Nhập mô tả bên trái, có thể đính kèm ảnh, video, âm thanh hoặc PDF rồi bấm tạo.",
  studio_btn_use_video: "Làm Video",
  studio_btn_edit_image: "Sửa ảnh",
  studio_btn_edit_video: "Sửa video",
  studio_btn_extend_video: "Nối tiếp",
  studio_btn_download: "Tải xuống",
  studio_btn_copy_url: "Sao chép link",
  studio_recent_title: "Thư viện gần đây",
  studio_recent_empty: "Chưa có tệp nào. Bấm tạo ảnh hoặc video đầu tiên ở phía trên.",
  studio_toast_attached: "Đã gắn ảnh mẫu sang chế độ Video AI",
  studio_toast_attached_edit_img: "Đã gắn ảnh mẫu sang chế độ sửa Ảnh 2K",
  studio_toast_attached_video_edit: "Đã gắn video mẫu (@Video1) ở chế độ Chỉnh sửa",
  studio_toast_attached_video_extend: "Đã gắn video mẫu (@Video1) ở chế độ Nối tiếp",
  studio_toast_ref_type: "Chỉ hỗ trợ Ảnh, Video (MP4/WebM/MOV), Âm thanh (MP3/WAV/M4A/OGG/FLAC) hoặc PDF",
  studio_toast_ref_limit: "Tối đa {n} tệp tham chiếu mỗi lượt",
  studio_toast_ref_size: "Mỗi tệp tham chiếu tối đa 40 MB",
  studio_toast_ref_total: "Tổng dung lượng tệp tham chiếu tối đa 100 MB",
  btn_gen_image: "Tạo ảnh ngay",
  btn_gen_video: "Tạo video ngay",
  studio_btn_gen_image_many: "Tạo {n} ảnh song song",
  studio_btn_gen_video_many: "Tạo {n} video song song",
  studio_batch_lines_label: "Nhiều dòng",
  studio_batch_placeholder: "Mỗi dòng 1 prompt để tạo nhiều ảnh/video song song...",
  studio_batch_hint: "Mỗi dòng không trống sẽ tạo 1 tác vụ riêng.",
  studio_batch_count: "{n} lệnh",
  studio_parallel_label: "Chạy song song",
  studio_parallel_hint: "Số tác vụ chạy cùng lúc từ Hàng đợi Studio (không phải tạo nhiều biến thể). Bạn có thể đổi prompt và bấm tạo tiếp khi tác vụ trước đang chạy. Tốc độ thực tế phụ thuộc số tài khoản sẵn sàng (1 tài khoản xử lý 1 tác vụ cùng lúc).",
  studio_ready_accounts: "{n} acc sẵn sàng",
  studio_parallel_capped: "Trần máy chủ: {cap}",
  studio_parallel_acc_note: "Phần dư sẽ xếp hàng chờ acc",
  studio_queue_title: "Hàng đợi Studio",
  studio_queue_running: "Đang chạy: {n}",
  studio_queue_waiting: "Chờ lượt: {n}",
  studio_queue_clear_done: "Dọn đã xong",
  studio_job_waiting_slot: "Đang chờ luồng trống...",
  studio_job_waiting_short: "Chờ",
  studio_job_queued_short: "Xếp hàng",
  studio_poll_timeout: "Hết thời gian theo dõi ở Studio, hãy kiểm tra thêm ở tab Tác vụ hoặc Media",
  studio_missing_media_url: "Tác vụ hoàn tất nhưng không có đường dẫn tệp media",
  studio_toast_job_done: "{kind} đã xong ({s}s)",
  studio_toast_queued_many: "Đã xếp {n} tác vụ vào hàng đợi Studio",
  studio_toast_batch_limit: "Tối đa {n} dòng prompt mỗi lượt gửi",
  play_default_img: "Chú chó Shiba đội mũ phi hành gia, ánh đèn neon",
  play_default_vid: "Chú mèo cam bước đi trên bãi cỏ dưới ánh nắng",
  play_ok: "Hoàn tất",
  play_fail: "Thất bại",
  play_waiting: "Đang xử lý ({s}s)...",

  // Docs
  docs_skill_title: "Full Docs & Bộ Skill cho AI Agent",
  docs_skill_desc: "Sao chép trọn bộ tài liệu API (đã điền sẵn địa chỉ máy chủ hiện tại) trong 1 lần bấm, hoặc dùng lệnh curl từ GitHub để cài thẳng làm Skill cho Claude Code, Codex, Cursor, Antigravity.",
  docs_btn_copy_full: "Sao chép Full Docs (Skill)",
  docs_btn_preview: "Xem toàn bộ",
  docs_btn_hide_preview: "Ẩn xem trước",
  docs_btn_open_github: "GitHub",
  docs_curl_install_label: "Cài Skill từ GitHub (curl)",
  docs_curl_raw_label: "Lấy nhanh Full Docs từ GitHub (curl)",
  docs_quick: "Kết nối nhanh",
  docs_models: "Model hỗ trợ",
  docs_examples: "Ví dụ gọi API",
  docs_compat: "Tương thích ứng dụng",
  docs_admin_api: "Admin API",
  docs_model_hint: "Các tên model phổ biến (gpt-4o, claude-sonnet-4, dall-e-3) tự ánh xạ sang năng lực tương ứng của Muse.",
  docs_auth_header: "Header xác thực",
  docs_tool_calls_hint: "Hỗ trợ giao thức điều phối JSON cho /v1/chat/completions, /v1/responses, /v1/messages và /v1beta. Bật trong tab Cài đặt hoặc gắn header X-Muse2api-Tool-Protocol: 1.",
  docs_cli_title: "Cài nhanh 1 chạm cho CLI / Agent",
  docs_cli_desc: "Tự động ghi tệp cấu hình cục bộ (có sao lưu tự động và khôi phục 1 chạm) cho Claude Code, Codex CLI, DeepSeek Harness, Hermes Agent, Gemini CLI và OpenCode.",
  docs_cli_docker_note: "Máy chủ đang chạy trong Docker hoặc chế độ từ xa nên tắt ghi tệp cục bộ; bấm Sao chép cấu hình để dán trực tiếp vào máy bạn.",
  docs_cli_installed: "Đã cài",
  docs_cli_connected: "Đã nối",
  docs_cli_apply: "Áp dụng",
  docs_cli_restore: "Khôi phục",
  docs_cli_copy_cfg: "Sao chép cấu hình",
  docs_cli_applied: "Đã áp dụng cấu hình cho {name}",
  docs_cli_restored: "Đã khôi phục cấu hình gốc cho {name}",
  docs_cli_model: "Model mặc định",
  docs_supported: "Hỗ trợ",
  docs_unsupported: "Không hỗ trợ",
  docs_opt_in: "Tắt (Bật ở Cài đặt)",

  // Settings
  badge_on: "Bật",
  badge_off: "Tắt",
  auth_pw_configured: "Đã đặt mật khẩu",
  auth_pw_unset: "Chưa đặt",
  settings_conn: "Thông tin kết nối",
  settings_chat_title: "Hội thoại, Tool Call & MCP",
  settings_chat_hint: "Các công tắc dưới đây có hiệu lực ngay lập tức mà không cần khởi động lại máy chủ.",
  opt_tool_protocol_label: "Giao thức Tool Call (Agent / Function Calling)",
  opt_tool_protocol_desc: "Dịch danh sách tools thành tool_calls (OpenAI), function_call (Responses), tool_use (Anthropic) và functionCall (Gemini). Ghi đè lẻ từng yêu cầu bằng header X-Muse2api-Tool-Protocol.",
  opt_rtk_label: "Nén đầu ra tool thông minh (RTK)",
  opt_rtk_desc: "Tự động lọc gọn kết quả tool quá dài (git diff, grep, pytest, log build, ls) trước khi gửi lên Muse giúp tiết kiệm 20 đến 40% token và giữ ngữ cảnh rõ ràng.",
  opt_reasoning_label: "Tách luồng suy luận (Reasoning / Thinking)",
  opt_reasoning_desc: "Đưa suy nghĩ nội bộ của Muse vào reasoning_content hoặc khối thinking thay vì trộn vào nội dung trả lời.",
  opt_thread_cache_label: "Nhớ ngữ cảnh hội thoại nhiều lượt (Thread Cache)",
  opt_thread_cache_desc: "Tái sử dụng phiên chat Muse qua nhiều lượt để phản hồi nhanh và giữ liền mạch ngữ cảnh.",
  opt_auto_delete_threads_label: "Tự dọn hội thoại tạm trên Muse",
  opt_auto_delete_threads_desc: "Tự xóa các luồng chat tạm khỏi tài khoản Muse sau khi phiên kết thúc.",
  opt_mcp_label: "Máy chủ MCP tích hợp (POST /mcp)",
  opt_mcp_desc: "Mở các công cụ ask_muse, muse_generate_image, muse_edit_image và muse_quota qua JSON-RPC 2.0.",
  opt_estimate_usage_label: "Ước lượng số Token Usage",
  opt_estimate_usage_desc: "Tính xấp xỉ token theo số ký tự và gắn header X-Muse2api-Usage: estimated cho ứng dụng cần thống kê.",
  label_public_base: "URL công khai tùy chọn (PUBLIC BASE)",
  placeholder_public_base: "https://api.tenmien.com (để trống = tự nhận diện)",
  settings_queue: "Hàng đợi, Thời gian chờ & Vận hành",
  label_base_url: "BASE URL",
  label_api_key: "API Key",
  label_max_concurrency: "Số luồng song song tối đa",
  max_concurrency_hint: "Giới hạn số tác vụ ảnh/video máy chủ xử lý cùng lúc (1 đến 10000). Vì chạy bằng Rust Noise rất nhẹ, tốc độ song song thực tế phụ thuộc số tài khoản khỏe đang có (mỗi tài khoản xử lý 1 tác vụ cùng lúc).",
  summary_concurrency: "{n} luồng",
  label_queue_timeout: "Chờ hàng đợi (giây)",
  queue_timeout_hint: "Thời gian xếp hàng không trừ vào thời gian tạo ảnh/video. Nhập 0 để không giới hạn.",
  label_image_timeout: "Giới hạn tạo ảnh (giây)",
  label_video_timeout: "Giới hạn tạo video (giây)",
  label_chat_timeout: "Giới hạn hội thoại (giây)",
  label_media_retention: "Giữ tệp Media (ngày)",
  media_retention_hint: "Nhập 0 để giữ vĩnh viễn; lớn hơn 0 sẽ tự xóa các tệp cũ quá số ngày này.",
  label_max_tasks: "Lịch sử tác vụ tối đa",
  label_busy_retries: "Số lần thử lại khi 503",
  opt_video_hedge_label: "Chạy dự phòng 2 tài khoản video khi quá tải 503",
  opt_video_hedge_desc: "Khi muse.ai vừa báo quá tải 503, tự chạy song song trên 2 tài khoản rảnh và giữ kết quả xong trước.",
  opt_keepalive_disabled_label: "Gia hạn ngầm cả tài khoản đang tạm tắt",
  opt_keepalive_disabled_desc: "Giữ phiên sống cho tài khoản đang gạt tắt mà không đưa chúng vào luồng xử lý API.",
  summary_retention_forever: "Media: Vĩnh viễn",
  summary_retention_days: "Media: {n} ngày",
  summary_timeouts: "Ảnh {i}s, Video {v}s, Chat {c}s",
  queue_budget: "Giới hạn thực thi: video {v}s, ảnh {i}s",
  toast_queue_saved: "Đã lưu cấu hình hàng đợi",
  toast_settings_saved: "Đã lưu cài đặt",
  toast_key_rotated: "Đã tạo API Key mới",

  // Public Tunnel
  tunnel_title: "Truy cập từ xa (Cloudflare Tunnel)",
  tunnel_hint: "Mở địa chỉ HTTPS công khai cho Muse2API mà không cần mở port modem hay cài Nginx. Tự động tải cloudflared trong lần bật đầu tiên.",
  tunnel_status_stopped: "Đang tắt",
  tunnel_status_downloading: "Đang tải cloudflared...",
  tunnel_status_downloading_pct: "Đang tải cloudflared ({pct}%)",
  tunnel_status_starting: "Đang kết nối...",
  tunnel_status_waiting_dns: "Đang chờ phát DNS...",
  tunnel_status_running: "Đang hoạt động",
  tunnel_status_error: "Lỗi kết nối",
  tunnel_btn_start: "Bật Tunnel",
  tunnel_btn_stop: "Tắt Tunnel",
  tunnel_mode_quick: "Link nhanh miễn phí",
  tunnel_mode_domain: "Domain riêng (Cloudflare)",
  tunnel_quick_desc: "Không cần tài khoản Cloudflare. Bấm Bật để nhận link HTTPS gọi API từ xa (link đổi mới mỗi lần bật lại; link mới có thể mất 1 đến vài phút để Cloudflare phát DNS).",
  tunnel_waiting_dns_note: "Đã kết nối tới Cloudflare. Link miễn phí đang chờ Cloudflare phát DNS, hệ thống tự kiểm tra mỗi 3 giây và sẽ chuyển xanh ngay khi truy cập được.",
  tunnel_cf_step1_title: "Bước 1: Kết nối tài khoản Cloudflare",
  tunnel_cf_step1_desc: "Bấm nút bên dưới để mở trang xác nhận chính chủ của Cloudflare, chọn tên miền của bạn rồi bấm Authorize (không cần bật Zero Trust, không cần copy Token hay sửa DNS thủ công).",
  tunnel_cf_login_btn: "Đăng nhập Cloudflare",
  tunnel_cf_relogin_btn: "Đổi domain",
  tunnel_cf_logout_btn: "Đăng xuất",
  tunnel_cf_connected: "Đã kết nối Cloudflare",
  tunnel_cf_waiting_title: "Đang chờ bạn bấm Authorize trên trang Cloudflare...",
  tunnel_cf_open_link: "Mở trang xác nhận Cloudflare",
  tunnel_cf_step2_title: "Bước 2: Nhập tên miền muốn gắn",
  tunnel_hostname_placeholder: "muse.tenmien.com",
  tunnel_hostname_desc: "Hệ thống tự động tạo tunnel, tự gắn bản ghi DNS CNAME trên Cloudflare và trỏ về {target}. Lên sóng chỉ sau khoảng 2 giây.",
  tunnel_live_api_label: "Địa chỉ API công khai (OpenAI / Anthropic BASE URL)",
  tunnel_live_admin_label: "Địa chỉ quản trị từ xa",
  tunnel_allow_admin_label: "Cho phép truy cập trang quản trị (/admin) qua Tunnel",
  tunnel_allow_admin_off: "An toàn: chỉ API (/v1/*) hoạt động qua Tunnel, trang /admin bị chặn từ Internet.",
  tunnel_allow_admin_on: "Trang /admin có thể mở từ Internet (bảo vệ bằng mật khẩu quản trị và API Key).",
  tunnel_allow_admin_no_pw: "Khuyến nghị đặt mật khẩu quản trị ở khung bên dưới trước khi mở /admin từ xa.",
  tunnel_auto_start_label: "Tự động bật Tunnel khi mở lại Muse2API",
  tunnel_auto_start_desc: "Tự kết nối lại ngay khi ứng dụng hoặc máy chủ khởi động.",
  tunnel_logs_toggle: "Nhật ký cloudflared",
  tunnel_bin_ready: "cloudflared sẵn sàng",
  tunnel_bin_auto: "Sẽ tự tải cloudflared khi bật",
  tunnel_sidebar_on: "Tunnel: Đang bật",
  tunnel_sidebar_dns: "Tunnel: Chờ DNS...",
  toast_tunnel_starting: "Đang bật Cloudflare Tunnel...",
  toast_tunnel_stopped: "Đã tắt Tunnel",
  toast_tunnel_saved: "Đã lưu cấu hình Tunnel",
  toast_tunnel_cf_login_started: "Đã tạo link đăng nhập Cloudflare, hãy bấm Mở trang xác nhận",
  toast_tunnel_cf_logged_out: "Đã ngắt kết nối tài khoản Cloudflare",
  toast_tunnel_cf_required: "Hãy đăng nhập Cloudflare ở Bước 1 trước khi bật",
  toast_tunnel_hostname_required: "Vui lòng nhập tên miền muốn gắn (ví dụ muse.tenmien.com)",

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
  upd_tag_new: "Mới",
  upd_tag_installed: "Đang cài",
  upd_change_one: "1 thay đổi",
  upd_changes_count: "{n} thay đổi",
  upd_earlier_versions: "Phiên bản trước ({n})",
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
  toast_video_disabled: "Đã tắt tạo video cho tài khoản này (vẫn dùng cho Ảnh/Chat)",
  toast_video_enabled: "Đã bật lại tạo video cho tài khoản này",
  toast_resetting_vm: "Đang reset VM cho {name}...",
  toast_reset_vm_ok: "Đã cấp VM mới ({id})",
  toast_testing_account: "Đang kiểm tra phiên trên muse.ai...",
  toast_keepalive_one: "Đang gia hạn phiên...",
  toast_keepalive_all_start: "Đang gia hạn tất cả tài khoản...",
  toast_keepalive_busy: "Tác vụ gia hạn đang chạy",
  toast_keepalive_done: "Đã gia hạn {ok} tài khoản, bỏ qua {skip}",
  toast_proxy_test_all: "Đang kiểm tra tất cả proxy...",
  toast_proxy_test_done: "Khả dụng {ok}/{total}",
  toast_proxy_test_done_quarantine: "Khả dụng {ok}/{total}, tự loại bỏ {bad} proxy kém chất lượng",
  toast_proxy_auto_disabled: "Proxy không đạt kiểm tra IP và đã tự tắt: {err}",
  toast_proxy_add_ok: "Đã thêm và đạt kiểm tra IP ({ok}/{total})",
  toast_proxy_add_quarantine: "Đạt kiểm tra {ok}/{total}, tự loại bỏ {bad} proxy kém chất lượng",
  toast_auto_assign_done: "Đã gán {assigned} tài khoản, còn {rem} chưa gán",
  toast_auto_assign_partial: "Đã gán {assigned} tài khoản, còn {rem} tài khoản chưa có proxy (đang dùng mạng mặc định). Hãy thêm proxy hoặc tăng giới hạn mỗi proxy.",
  toast_proxy_limit_saved: "Đã lưu giới hạn tối đa {n} tài khoản mỗi proxy",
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
  server_ready: "Server ready",
  server_busy: "Processing ({n})",
  server_offline: "Offline",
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
  stat_cooling: "Cooling",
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
  btn_auto_assign: "Auto Assign",
  btn_auto_assign_hint: "Distribute unassigned accounts evenly, up to {n} accounts per proxy",
  label_max_acc_per_proxy: "Max acc/proxy",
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
  btn_open_browser: "Open Browser",
  btn_proxy: "Proxy",
  btn_rename: "Rename",
  btn_update_cookie: "Update Cookie",
  btn_reset_vm: "Reset VM",
  btn_clear_cooldown: "Clear Cooldown",
  btn_disable_video: "Disable video",
  btn_enable_video: "Enable video",
  btn_select_all: "Select All",
  btn_deselect_all: "Deselect",
  btn_show: "Show",
  btn_hide: "Hide",
  btn_rotate: "Rotate",
  btn_relogin: "Re-login",
  btn_auto_relogin: "Auto re-login",
  btn_save_creds: "Login credentials",
  dlg_creds_title: "Saved login credentials (auto re-login)",
  label_creds_line: "email|pass|2fa, email|otp_url, or tempmail.plus email (leave blank and Save to clear)",
  creds_saved_tip: "Login credentials saved locally for automatic re-login on expiry",
  toast_creds_saved: "Saved login credentials",
  toast_creds_cleared: "Cleared saved login credentials",
  toast_auto_relogin_started: "Started auto re-login for {n} account(s)",

  search_accounts: "Search label, ID, proxy, note...",
  search_tasks: "Search task ID, prompt...",
  filter_all: "All",
  filter_status_all: "Status: All",
  filter_near_video_limit: "Near video limit",
  pool_sort_default: "Sort: Default",
  pool_sort_video_7d_desc: "7d video (sec): Most first",
  pool_sort_video_7d_asc: "7d video (sec): Least first",
  pool_cap_title: "Available video pool (est.)",
  pool_cap_hint: "Estimated remaining video seconds across each account's weekly reset cycle (synced from Meta weekly reset time, default {limit}s per healthy video-enabled account; cooling accounts count as 0s). Estimate only based on Muse2API history, not guaranteed if accounts generate videos outside the app or Meta changes limits.",
  pool_cap_accounts: "{n} video ready",
  pool_cap_accounts_cool: "{ready}/{n} video ready ({c} cooling)",
  pool_cap_used_24h: "Last 24h: {s}s",
  pool_cap_recover_24h: "+{s}s in next 24h",
  pool_cap_recover_hint: "Estimated seconds returning within the next 24 hours from accounts hitting their weekly reset (or older videos rolling past 7 days).",
  pool_next_slot: "Next slot: {t}",
  pool_cap_adjust: "Cap",
  pool_video_limit_label: "Cap/acc",
  pool_near_video_pill: "Near limit: {n}",
  bulk_selected: "{n} selected",
  bulk_enable: "Enable",
  bulk_disable: "Disable",
  bulk_quota: "Refresh quota",
  bulk_clear_cooldown: "Clear cooldown",
  bulk_done: "Updated {ok}/{total} accounts",
  confirm_bulk_delete: "Permanently delete {n} selected accounts? This cannot be undone.",
  acc_uses_tip: "Used: {n} times",
  btn_view_tasks: "View tasks",
  proxy_quarantine_warn: "{n} proxies auto-disabled due to IP failure ({names}).",
  pool_direct_proxy_warn: "{n} enabled account(s) have no proxy assigned (using the host default network).",
  btn_view_proxies: "View Proxies",
  status_video_near_limit: "Near limit ({s}/{limit}s)",
  status_video_near_limit_tip: "Used {s}/{limit}s of video in the last 7 days ({w} videos, about {rem}s left).",
  filter_kind_all: "Type: All",
  status_ok: "Available",
  status_bad: "Error",
  status_block_checkpoint: "Checkpoint",
  status_block_banned: "Suspended / Banned",
  status_block_age_verification: "Age check",
  status_block_vm_disabled: "VM disabled",
  status_block_waitlist: "Waitlist",
  status_block_reactivation: "Reactivate",
  status_block_session_expired: "Expired",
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
  badge_muse_ok: "Muse OK",
  badge_auto_disabled: "Auto-disabled",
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
  exp_warn_expired: "{dead} sessions expired ({names}).",
  exp_warn_soon: "{names} session expiring within 3d.",

  quota_unchecked: "Unchecked",
  quota_used: "{pct}% used",
  quota_reset: "Resets {t}",
  quota_video_sec: "Video 7d: {s}/{limit}s ({w})",
  quota_video_tip_7d: "7 days: {s}/{limit}s ({w} videos, ~{rem}s left)",
  quota_video_tip_24h: "24 hours: {s}s ({n} videos)",
  quota_video_tip_recover: "Recovering in next 24h: +{s}s",
  status_video_off: "No video",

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
  dlg_cookie_hint: "Required cookie: hatch_sess (hatch_vml is optional). Supports label|cookie, email|pass|cookie, email|pass|2fa|cookie, email|pass|invite_code|cookie, email|otp_url|cookie, or tempmail.plus email|cookie (auto-saves credentials for re-login on expiry).",
  label_cookie_text: "Cookie string",
  placeholder_cookie: "hatch_sess=...; hatch_vml=...\nor batch:\nemail|pass|invite_code|hatch_sess=...\nemail|https://otp.example/read?...|hatch_sess=...",
  label_account_label: "Account label (optional)",
  placeholder_label: "muse-main",
  btn_import: "Import",
  toast_cookie_empty: "Paste a cookie string first",
  toast_imported_count: "Imported {n} accounts",
  toast_imported_no_proxy: "Imported {n} accounts (no proxy assigned, using default network).",
  cookie_no_proxy_warn: "Accounts imported from cookies use the default network until you assign a proxy in the Proxies tab.",

  dlg_guided_title: "Guided Muse Login",
  dlg_guided_hint: "Starts a streamed browser session so you sign in directly and cookies are saved automatically.",
  label_target_account: "Target account",
  opt_new_account: "Add new account",
  label_login_proxy: "Login proxy",
  opt_proxy_default: "Default network",
  opt_proxy_account: "Use account saved proxy",
  opt_proxy_custom: "Custom proxy",
  guided_default_proxy_warn: "Using default network (no proxy). Select Custom proxy above if this account should route through a proxy.",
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
  toast_browser_opened: "Opened browser for {name}",
  toast_browser_popup_blocked: "Browser blocked the new tab, allow popups for this site",

  dlg_proxy_title: "Account Proxy",
  dlg_proxy_hint: "Applies to browser, session checks, and keep-alive. Failures report errors without falling back to direct network. Leave password blank to keep saved password when host and user are unchanged.",
  label_conn_mode: "Connection",
  btn_test_conn: "Test connection",
  btn_remove_proxy: "Remove proxy",
  proxy_testing: "Testing egress and Muse session...",
  toast_proxy_saved: "Proxy saved",
  toast_proxy_removed: "Proxy removed",

  dlg_ai_title: "Batch Auto Import",
  dlg_ai_hint: "One account per line: email|pass|2fa, email|pass|invite_code|cookie, email|otp_url (e.g. otp.haiproxy.top), or email|https://tempmail.plus/... (auto-reads 6-digit codes; optional proxy http://, socks5://, socks5h://). Saves credentials locally for auto re-login on expiry.",
  label_ai_list: "Account list",
  btn_paste: "Paste",
  btn_demo: "Demo",
  btn_validate: "Validate",
  btn_clear: "Clear",
  opt_ai_upsert: "Update matching label",
  opt_ai_save_creds: "Save credentials for auto re-login",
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
  ai_pool_slots: "{free}/{total} slots across {enabled} proxies",
  ai_validate_ok: "{ok} valid, {err} errors",
  ai_new: "New",
  ai_update: "Update",
  ai_none: "None",
  ai_st_pending: "Pending",
  ai_st_logging_in: "Signing in",
  ai_st_needs_human: "Action needed",
  ai_st_testing_http: "Testing HTTP",
  ai_st_testing_browser: "Testing browser",
  ai_st_succeeded: "Succeeded",
  ai_st_warning: "Warning",
  ai_st_failed: "Failed",
  ai_st_skipped: "Skipped",
  ai_job_running: "Running",
  ai_job_finished: "Finished",
  ai_job_cancelled: "Stopped",
  ai_summary_line: "{status}: {ok}/{total} OK, {warn} warnings, {fail} failed",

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
  btn_checking_ip: "Checking IP...",
  label_proxy_urls: "Proxy URLs",
  label_proxy_name: "Proxy name (optional)",
  btn_import_proxy: "Import",
  wg_ready: "wiremux ready",
  wg_missing: "wiremux missing",

  dur_queue: "Queue",
  btn_copy_error: "Copy error",
  btn_copy_note: "Copy note",
  btn_copy_diagnostics: "Copy diagnostic report",
  toast_error_copied: "Error details copied",
  toast_note_copied: "Account note copied",
  toast_diagnostics_copied: "Diagnostic report copied (API keys and secrets redacted)",
  settings_diag_title: "Quick diagnostic report",
  settings_diag_desc: "Bundles app version, worker status, and recent errors (automatically strips API keys, cookies, and proxy passwords) for support.",
  dur_gen: "Generate",
  dur_total: "Total",
  view_result: "Open",
  tasks_limit_note: "Showing up to the latest 200 tasks.",
  search_media: "Search file name...",
  media_total_size: "Total {size}",
  studio_pool_video_left: "Video pool ~{s}s",
  confirm_clear_tasks: "Clear all task logs? Generated media files are kept.",
  confirm_reset_vm: "Reset VM for \"{name}\"? This clears all chats and files in its Muse workspace and leases a fresh VM over HTTP using the current proxy.",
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
  label_refs: "Reference media",
  label_video_mode: "Video mode",
  studio_mode_auto: "Auto",
  studio_mode_edit: "Edit",
  studio_mode_extend: "Extend",
  studio_mode_need_video: "Attach at least 1 reference video (@Video1) to enable Edit / Extend.",
  studio_drop_title: "Drop or choose reference media",
  studio_drop_sub: "Up to {n} files (Image, Video, Audio, PDF), max 40 MB each, 100 MB total",
  studio_add_url: "Add URL",
  studio_url_placeholder: "https://... (image, video, audio, or PDF)",
  studio_url_add_btn: "Add",
  studio_url_invalid: "URL must start with http:// or https://",
  studio_ref_kind_image: "Image",
  studio_ref_kind_video: "Video",
  studio_ref_kind_audio: "Audio",
  studio_ref_kind_doc: "PDF",
  studio_dur_range: "{s}s (4 to 30s)",
  studio_clear_refs: "Clear",
  studio_advanced: "Advanced API options",
  studio_label_model: "Model",
  studio_label_resolution: "Resolution",
  studio_res_auto: "Default",
  studio_label_response_format: "Response format",
  studio_label_timeout: "Timeout (seconds)",
  studio_timeout_placeholder: "Server default (10 to {max})",
  studio_label_extra: "Extra instructions",
  studio_extra_placeholder: "For example: cinematic lighting, no subtitles...",
  studio_stage_title: "Preview stage",
  studio_stage_ready: "Ready",
  studio_stage_empty_title: "Your output appears here",
  studio_stage_empty_sub: "Describe a scene on the left, optionally attach images, videos, audio, or PDFs, and generate.",
  studio_btn_use_video: "Animate to video",
  studio_btn_edit_image: "Edit image",
  studio_btn_edit_video: "Edit video",
  studio_btn_extend_video: "Extend",
  studio_btn_download: "Download",
  studio_btn_copy_url: "Copy link",
  studio_recent_title: "Recent creations",
  studio_recent_empty: "No media yet. Create your first image or video above.",
  studio_toast_attached: "Image attached to AI Video mode",
  studio_toast_attached_edit_img: "Image attached to Image 2K edit mode",
  studio_toast_attached_video_edit: "Video attached (@Video1) in Edit mode",
  studio_toast_attached_video_extend: "Video attached (@Video1) in Extend mode",
  studio_toast_ref_type: "Only Image, Video (MP4/WebM/MOV), Audio (MP3/WAV/M4A/OGG/FLAC), or PDF files are supported",
  studio_toast_ref_limit: "Maximum {n} reference files per request",
  studio_toast_ref_size: "Each reference file must be under 40 MB",
  studio_toast_ref_total: "Total reference files must be under 100 MB",
  btn_gen_image: "Generate image",
  btn_gen_video: "Generate video",
  studio_btn_gen_image_many: "Generate {n} images",
  studio_btn_gen_video_many: "Generate {n} videos",
  studio_batch_lines_label: "Batch lines",
  studio_batch_placeholder: "One prompt per line to generate multiple items in parallel...",
  studio_batch_hint: "Each non-empty line creates a separate task.",
  studio_batch_count: "{n} prompts",
  studio_parallel_label: "Parallel slots",
  studio_parallel_hint: "Max concurrent tasks dispatched from the Studio queue (not variations of one prompt). You can change the prompt and submit again while earlier jobs run. Actual concurrency scales with ready accounts (1 active task per account).",
  studio_ready_accounts: "{n} ready",
  studio_parallel_capped: "Server cap: {cap}",
  studio_parallel_acc_note: "Extra jobs will queue for an account",
  studio_queue_title: "Studio queue",
  studio_queue_running: "Running: {n}",
  studio_queue_waiting: "Waiting: {n}",
  studio_queue_clear_done: "Clear done",
  studio_job_waiting_slot: "Waiting for a parallel slot...",
  studio_job_waiting_short: "Wait",
  studio_job_queued_short: "Queued",
  studio_poll_timeout: "Studio polling timed out, check the Tasks or Media tab for the final result",
  studio_missing_media_url: "Task completed without a media URL",
  studio_toast_job_done: "{kind} finished ({s}s)",
  studio_toast_queued_many: "Queued {n} tasks in Studio",
  studio_toast_batch_limit: "Maximum {n} prompt lines per batch",
  play_default_img: "A Shiba Inu wearing a space helmet, cyberpunk neon lights",
  play_default_vid: "An orange kitten walking across sunny grass",
  play_ok: "Completed",
  play_fail: "Failed",
  play_waiting: "Processing ({s}s)...",

  docs_skill_title: "Full Docs & AI Agent Skill",
  docs_skill_desc: "Copy the complete API guide (pre-filled with your active server URL) in one click, or run the GitHub curl command to install it directly as a Skill for Claude Code, Codex, Cursor, or Antigravity.",
  docs_btn_copy_full: "Copy Full Docs (Skill)",
  docs_btn_preview: "Preview Full",
  docs_btn_hide_preview: "Hide Preview",
  docs_btn_open_github: "GitHub",
  docs_curl_install_label: "Install Agent Skill from GitHub (curl)",
  docs_curl_raw_label: "Fetch Raw Full Docs from GitHub (curl)",
  docs_quick: "Quick Start",
  docs_models: "Models",
  docs_examples: "Examples",
  docs_compat: "Compatibility",
  docs_admin_api: "Admin API",
  docs_model_hint: "Common aliases (gpt-4o, claude-sonnet-4, dall-e-3) map automatically to Muse capabilities.",
  docs_auth_header: "Auth header",
  docs_tool_calls_hint: "Supported via JSON operation routing on /v1/chat/completions, /v1/responses, /v1/messages, and /v1beta. Enable in Settings or pass X-Muse2api-Tool-Protocol: 1 header.",
  docs_cli_title: "One-Click CLI & Agent Setup",
  docs_cli_desc: "Automatically configures Claude Code, Codex CLI, DeepSeek Harness, Hermes Agent, Gemini CLI, and OpenCode on local installations with automatic backup and restore.",
  docs_cli_docker_note: "Server is running in Docker or remote mode so direct local file writes are disabled; use Copy Config to paste into your local machine.",
  docs_cli_installed: "Installed",
  docs_cli_connected: "Connected",
  docs_cli_apply: "Apply",
  docs_cli_restore: "Restore",
  docs_cli_copy_cfg: "Copy Config",
  docs_cli_applied: "Applied config for {name}",
  docs_cli_restored: "Restored original config for {name}",
  docs_cli_model: "Default model",
  docs_supported: "Supported",
  docs_unsupported: "Unsupported",
  docs_opt_in: "Off (Enable in Settings)",

  badge_on: "On",
  badge_off: "Off",
  auth_pw_configured: "Configured",
  auth_pw_unset: "Not set",
  settings_conn: "Connection",
  settings_chat_title: "Chat, Tool Calling & MCP",
  settings_chat_hint: "Toggles below take effect immediately without restarting the server.",
  opt_tool_protocol_label: "Tool Calling Protocol (Agent / Function Calling)",
  opt_tool_protocol_desc: "Translates tools definitions into structured tool_calls (OpenAI), function_call (Responses), tool_use (Anthropic), and functionCall (Gemini). Per-request override via X-Muse2api-Tool-Protocol header.",
  opt_rtk_label: "Smart Tool Output Compression (RTK)",
  opt_rtk_desc: "Deterministically compacts long shell, git diff, grep, pytest, and build tool outputs before sending to Muse, saving 20 to 40% tokens and keeping agent context focused.",
  opt_reasoning_label: "Stream Reasoning & Thinking Blocks",
  opt_reasoning_desc: "Separates internal Muse commentary into reasoning_content or thinking blocks instead of mixing into reply text.",
  opt_thread_cache_label: "Multi-turn Thread Prefix Cache",
  opt_thread_cache_desc: "Reuses Muse side-chat sessions across multi-turn requests for faster responses and context continuity.",
  opt_auto_delete_threads_label: "Auto-clean Temporary Muse Chats",
  opt_auto_delete_threads_desc: "Automatically deletes ephemeral side-chat threads from the Muse workspace when finished.",
  opt_mcp_label: "Built-in MCP Server (POST /mcp)",
  opt_mcp_desc: "Exposes ask_muse, muse_generate_image, muse_edit_image, and muse_quota over JSON-RPC 2.0.",
  opt_estimate_usage_label: "Estimate Chat Token Usage",
  opt_estimate_usage_desc: "Approximates token counts by character length and attaches X-Muse2api-Usage: estimated header.",
  label_public_base: "Custom Public Base URL (Optional)",
  placeholder_public_base: "https://api.example.com (leave empty to auto-detect)",
  settings_queue: "Queue, Timeouts & Operations",
  label_base_url: "BASE URL",
  label_api_key: "API Key",
  label_max_concurrency: "Max parallel tasks",
  max_concurrency_hint: "Maximum image/video tasks the server runs concurrently (1 to 10000). Rust Noise uses minimal CPU/RAM; actual throughput scales with available healthy accounts (1 active task per account).",
  summary_concurrency: "{n} parallel",
  label_queue_timeout: "Queue timeout (seconds)",
  queue_timeout_hint: "Queue wait does not consume image/video execution timeouts. Set 0 for unlimited.",
  label_image_timeout: "Image timeout (seconds)",
  label_video_timeout: "Video timeout (seconds)",
  label_chat_timeout: "Chat timeout (seconds)",
  label_media_retention: "Media retention (days)",
  media_retention_hint: "Set 0 to keep forever; values above 0 auto-clean media older than N days.",
  label_max_tasks: "Max task history",
  label_busy_retries: "503 busy retries",
  opt_video_hedge_label: "Dual-account Video Hedge on 503 Overload",
  opt_video_hedge_desc: "After a recent 503 overload, runs video tasks across two idle accounts in parallel and keeps the first to finish.",
  opt_keepalive_disabled_label: "Keep Alive Disabled Accounts",
  opt_keepalive_disabled_desc: "Refreshes sessions in the background for manually disabled accounts without routing live traffic to them.",
  summary_retention_forever: "Media: Forever",
  summary_retention_days: "Media: {n}d",
  summary_timeouts: "Img {i}s, Vid {v}s, Chat {c}s",
  queue_budget: "Execution budget: video {v}s, image {i}s",
  toast_queue_saved: "Queue settings saved",
  toast_settings_saved: "Settings saved",
  toast_key_rotated: "New API Key active",

  tunnel_title: "Public Tunnel (Cloudflare)",
  tunnel_hint: "Expose Muse2API over a public HTTPS URL with zero port forwarding or Nginx setup. Automatically downloads cloudflared on first start.",
  tunnel_status_stopped: "Stopped",
  tunnel_status_downloading: "Downloading cloudflared...",
  tunnel_status_downloading_pct: "Downloading cloudflared ({pct}%)",
  tunnel_status_starting: "Connecting...",
  tunnel_status_waiting_dns: "Waiting for DNS...",
  tunnel_status_running: "Active",
  tunnel_status_error: "Error",
  tunnel_btn_start: "Start Tunnel",
  tunnel_btn_stop: "Stop Tunnel",
  tunnel_mode_quick: "Free Quick Link",
  tunnel_mode_domain: "Custom Domain (Cloudflare)",
  tunnel_quick_desc: "No Cloudflare account needed. Click Start to get a free HTTPS URL for remote API calls (URL changes on restart; new links may take 1 to a few minutes for Cloudflare DNS propagation).",
  tunnel_waiting_dns_note: "Connected to Cloudflare edge. Waiting for Cloudflare to publish DNS for this quick link; checking every 3s and switching to Active once reachable.",
  tunnel_cf_step1_title: "Step 1: Connect Cloudflare account",
  tunnel_cf_step1_desc: "Click below to open Cloudflare's authorization page, pick your domain, and click Authorize (no Zero Trust setup, no token copying, no manual DNS editing).",
  tunnel_cf_login_btn: "Sign in to Cloudflare",
  tunnel_cf_relogin_btn: "Switch domain",
  tunnel_cf_logout_btn: "Sign out",
  tunnel_cf_connected: "Cloudflare connected",
  tunnel_cf_waiting_title: "Waiting for you to click Authorize on Cloudflare...",
  tunnel_cf_open_link: "Open Cloudflare Authorization",
  tunnel_cf_step2_title: "Step 2: Enter your domain name",
  tunnel_hostname_placeholder: "muse.example.com",
  tunnel_hostname_desc: "Automatically creates the tunnel, configures the Cloudflare DNS CNAME record, and routes to {target}. Goes live in ~2 seconds.",
  tunnel_live_api_label: "Public API URL (OpenAI / Anthropic BASE URL)",
  tunnel_live_admin_label: "Remote Admin URL",
  tunnel_allow_admin_label: "Allow remote /admin access through Tunnel",
  tunnel_allow_admin_off: "Protected: only API (/v1/*) is exposed through the tunnel; /admin is blocked from the Internet.",
  tunnel_allow_admin_on: "/admin is reachable remotely (protected by your Admin password and API Key).",
  tunnel_allow_admin_no_pw: "Tip: set an Admin password below before enabling remote /admin access.",
  tunnel_auto_start_label: "Auto-start Tunnel on launch",
  tunnel_auto_start_desc: "Reconnect automatically whenever Muse2API starts.",
  tunnel_logs_toggle: "cloudflared logs",
  tunnel_bin_ready: "cloudflared ready",
  tunnel_bin_auto: "Downloads cloudflared automatically on start",
  tunnel_sidebar_on: "Tunnel: Active",
  tunnel_sidebar_dns: "Tunnel: Waiting DNS...",
  toast_tunnel_starting: "Starting Cloudflare Tunnel...",
  toast_tunnel_stopped: "Tunnel stopped",
  toast_tunnel_saved: "Tunnel settings saved",
  toast_tunnel_cf_login_started: "Cloudflare login link ready, click Open Cloudflare Authorization",
  toast_tunnel_cf_logged_out: "Disconnected Cloudflare account",
  toast_tunnel_cf_required: "Sign in to Cloudflare in Step 1 before starting",
  toast_tunnel_hostname_required: "Enter a domain name first (e.g. muse.example.com)",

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
  upd_tag_new: "New",
  upd_tag_installed: "Installed",
  upd_change_one: "1 change",
  upd_changes_count: "{n} changes",
  upd_earlier_versions: "Earlier versions ({n})",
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
  toast_video_disabled: "Video generation disabled for this account (Image/Chat still active)",
  toast_video_enabled: "Video generation re-enabled for this account",
  toast_resetting_vm: "Resetting VM for {name}...",
  toast_reset_vm_ok: "Fresh VM ready ({id})",
  toast_testing_account: "Testing session on muse.ai...",
  toast_keepalive_one: "Refreshing session...",
  toast_keepalive_all_start: "Running keep-alive for all accounts...",
  toast_keepalive_busy: "Keep-alive already running",
  toast_keepalive_done: "Refreshed {ok}, skipped {skip}",
  toast_proxy_test_all: "Testing all proxies...",
  toast_proxy_test_done: "{ok}/{total} reachable",
  toast_proxy_test_done_quarantine: "{ok}/{total} healthy, auto-disabled {bad} bad proxies",
  toast_proxy_auto_disabled: "Proxy failed IP check and was auto-disabled: {err}",
  toast_proxy_add_ok: "Added and verified IP quality ({ok}/{total})",
  toast_proxy_add_quarantine: "{ok}/{total} passed IP check, auto-disabled {bad} bad proxies",
  toast_auto_assign_done: "Assigned {assigned}, remaining {rem}",
  toast_auto_assign_partial: "Assigned {assigned}, {rem} still have no proxy (using default network). Add more proxies or raise the limit per proxy.",
  toast_proxy_limit_saved: "Saved limit: max {n} accounts per proxy",
  dlg_rename_title: "Rename",
  dlg_update_cookie_title: "Update Cookie",
  label_new_name: "New name",
  confirm_title: "Confirm",
  preview_title: "Preview",
}

const DICTS: Record<Lang, Record<TextKey, string>> = { vi: VI, en: EN }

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
    .replace(/\[MUSE_ERR:(?:QUOTA_7D|QUOTA_24H|QUOTA|REGION|BUSY|POLICY)\]/gi, "")
    .replace(/\s+/g, " ")
    .trim()
}

function formatVmTag(stateRaw: string | undefined, lang: Lang): string {
  const st = (stateRaw || "").trim().toUpperCase()
  if (!st || st === "RUNNING") return ""
  if (
    st === "UNKNOWN" ||
    st === "IDLE" ||
    st === "STOPPED" ||
    st === "SUSPENDED" ||
    st === "PAUSED" ||
    st === "STANDBY" ||
    stateRaw === "待机"
  ) {
    return lang === "vi" ? " (VM chờ)" : " (VM standby)"
  }
  if (st === "DISABLED" || stateRaw === "已禁用") {
    return lang === "vi" ? " (VM đang tắt)" : " (VM disabled)"
  }
  return ` (VM: ${st})`
}

const QUOTA_7D_RE =
  /近\s*7\s*天|7\s*天|7\s*日|本周|每周|本週|每週|last\s*7\s*days?|past\s*7\s*days?|7[\s-]*days?|weekly|this\s*week|7\s*ngày|7\s*ngay|hàng\s*tuần|tuần\s*này|tuan\s*nay|theo\s*tuần|7日間|週間|7일|주간|7\s*días?|semanal|7\s*jours?|hebdomadaire|7\s*tage|wöchentlich|7\s*дн|недел|7\s*วัน|7\s*hari/i
const QUOTA_24H_RE =
  /滚动\s*24\s*小时|24\s*小时|24\s*小時|今日|今天|每日|每天|24[\s-]*h(?:ours?|rs?)?|rolling\s*24|daily|today|24\s*giờ|24\s*gio|24g|hôm\s*nay|hom\s*nay|hàng\s*ngày|theo\s*ngày|24時間|本日|24시간|오늘|24\s*horas?|diario|24\s*heures?|quotidien|24\s*stunden|täglich|24\s*час|ежеднев|24\s*ชั่วโมง|24\s*jam/i
const QUOTA_NOUN_RE =
  /额度|配额|限额|积分|額度|配額|限額|積分|\b(?:quota|usage|limit|allowance|credits?|cap)\b|hạn\s*mức|han\s*muc|giới\s*hạn|gioi\s*han|hạn\s*ngạch|định\s*mức|mức\s*dùng|tín\s*dụng|lượt\s*(?:tạo|dùng|video|ảnh|miễn\s*phí)|上限|クォータ|クレジット|利用枠|生成枠|한도|할당량|크레딧|사용량|cuota|límite|créditos|limite|crédits|kontingent|лимит|квота|โควต้า|ขีดจำกัด|kuota|batas/i
const QUOTA_STATE_RE =
  /已?耗尽|已?用完|用尽|已?达到?上限|已满|仍在耗尽周期|已耗盡|已用完|達到上限|已滿|\b(?:exhausted|exceeded|depleted|used\s*up|out\s*of|ran\s*out|reached|capped|no\s+(?:remaining|more|left))\b|(?:http|status|error|code)\s*429\b|too\s+many\s+requests|đã\s*hết|da\s*het|hết\s*(?:hạn\s*mức|giới\s*hạn|lượt|quota|usage|credit|tín\s*dụng|rồi)|het\s*(?:han\s*muc|gioi\s*han|luot|quota|usage)|cạn(?:\s*kiệt)?|chạm\s*(?:trần|ngưỡng|giới\s*hạn|hạn\s*mức|mốc)|đạt\s*(?:tới\s*)?(?:giới\s*hạn|hạn\s*mức|mức\s*tối\s*đa)|vượt\s*(?:quá\s*)?(?:giới\s*hạn|hạn\s*mức)|dùng\s*hết|sử\s*dụng\s*hết|không\s*còn\s*(?:lượt|hạn\s*mức|quota|credit|tín\s*dụng)|(?:đợi|chờ|khi)\s*(?:hạn\s*mức|giới\s*hạn|quota|usage)\s*(?:hồi|mở|reset|làm\s*mới|khôi\s*phục)|達し|使い切|枯渇|超過|소진|도달|초과|agotad|alcanzad|excedid|esgotad|atteint|épuisé|erreicht|erschöpft|исчерпан|достигнут|превышен|habis|tercapai|หมด|เต็ม/i
const REGION_NOUN_RE =
  /国家|地区|國家|地區|\b(?:country|region|location|geo[\s-]*block(?:ed)?)\b|quốc\s*gia|quoc\s*gia|khu\s*vực|khu\s*vuc|vùng(?:\s*lãnh\s*thổ)?|địa\s*lý|vị\s*trí|地域|国|국가|지역|país|región|região|pays|région|land|страна|регион|ประเทศ|ภูมิภาค|negara|wilayah/i
const REGION_UNSUP_RE =
  /不支持|不可用|无法|受限|不支援|無法|\b(?:not\s*available|unavailable|not\s*supported|unsupported|restricted|blocked|geo[\s-]*block(?:ed)?)\b|không\s*(?:được\s*)?hỗ\s*trợ|khong\s*(?:duoc\s*)?ho\s*tro|chưa\s*(?:được\s*)?hỗ\s*trợ|không\s*khả\s*dụng|bị\s*chặn|bị\s*hạn\s*chế|非対応|利用できません|サポートされてい|利用不可|지원하지\s*않|이용할\s*수\s*없|no\s*(?:está\s*|esta\s*|se\s*)?(?:disponible|admitid|soportad)|não\s*(?:está\s*|esta\s*)?(?:disponível|suportad)|(?:non|n['’]est\s*pas)\s*(?:disponible|prise?\s*en\s*charge)|nicht\s*(?:verfügbar|unterstützt)|не\s*поддерживается|недоступ|ไม่รองรับ|tidak\s*(?:didukung|tersedia)/i

function summarizeModelText(raw: string, lang: Lang): string {
  const txt = stripWidgetMarkup(raw)
  if (!txt) return ""
  const low = txt.toLowerCase()
  const isQuota =
    (QUOTA_NOUN_RE.test(txt) && QUOTA_STATE_RE.test(txt)) ||
    /视频额度已达上限|视频额度已耗尽|额度已用完|额度已耗尽|已达上限|quota\s*(?:is\s*)?(?:exhausted|reached)|limit\s*reached|video\s*quota\s*reached/i.test(
      txt
    )
  if (isQuota) {
    if (QUOTA_7D_RE.test(txt)) {
      return lang === "vi" ? "Hết hạn mức video 7 ngày" : "7-day video limit reached"
    }
    if (QUOTA_24H_RE.test(txt)) {
      return lang === "vi" ? "Hết hạn mức video 24h" : "24h video limit reached"
    }
    return lang === "vi" ? "Hết hạn mức video" : "Video quota reached"
  }
  if (/等待生成超时|生成超时|timed\s*out|timeout/i.test(low) || /等待生成超时|生成超时/.test(txt)) {
    return lang === "vi" ? "Quá thời gian tạo" : "Generation timed out"
  }
  if (REGION_NOUN_RE.test(txt) && REGION_UNSUP_RE.test(txt)) {
    return lang === "vi" ? "IP/khu vực không được hỗ trợ" : "Region or IP not supported by Muse"
  }
  if (
    /违规|政策|安全策略|content\s*policy|safety\s*(?:policy|filter|guidelines?)|policy\s*violation|不允许|not\s*allowed|vi\s*phạm|chính\s*sách(?:\s*nội\s*dung)?|không\s*được\s*phép|ポリシー違反|정책\s*위반/i.test(
      txt
    )
  ) {
    return lang === "vi" ? "Nội dung bị Muse từ chối theo chính sách" : "Prompt rejected by Muse content policy"
  }
  if (
    /过载|503|暂时不可用|service\s*unavailable|overloaded|quá\s*tải|tạm\s*(?:thời\s*)?(?:không\s*khả\s*dụng|bận|gián\s*đoạn)|過負荷|과부하|sobrecargad|surchargé|überlastet|перегруж/i.test(
      txt
    )
  ) {
    return lang === "vi" ? "Máy chủ Muse quá tải (503)" : "Muse media service overloaded (503)"
  }
  if (/(?:正在|已收到|收到|已开始|已按|我来按|全新文生视频|直接生成中)[^。]{0,60}(?:生成|制作|渲染|视频|brief|首帧)|acknowledged\s+without\s+returning\s+media/i.test(txt)) {
    return lang === "vi"
      ? "Muse chỉ phản hồi xác nhận, chưa trả file"
      : "Muse acknowledged without returning media"
  }
  if (/returned\s+text\s+only\s+without\s+media/i.test(low)) {
    return lang === "vi" ? "Muse chỉ trả về chữ, không có file" : "Muse returned text only without media"
  }
  if (HAN_RE.test(txt)) {
    return lang === "vi" ? "Muse chỉ trả về chữ, không có file" : "Muse returned text only without media"
  }
  return txt.length > 420 ? `${txt.slice(0, 420)}...` : txt
}

function translateQuotaField(trimmed: string, lang: Lang): string | null {
  if (/^(?:Free\s*plan|免費計劃|免费计划|免費方案)$/i.test(trimmed)) {
    return lang === "vi" ? "Gói miễn phí" : "Free plan"
  }
  if (/^(?:Pro\s*plan|專業計劃|专业计划|專業方案)$/i.test(trimmed)) {
    return lang === "vi" ? "Gói Pro" : "Pro plan"
  }
  if (/^(?:Plus\s*plan|進階計劃|进阶计划)$/i.test(trimmed)) {
    return lang === "vi" ? "Gói Plus" : "Plus plan"
  }
  const md = trimmed.match(/^(\d{1,2})\s*月\s*(\d{1,2})\s*日$/)
  if (md) {
    const month = Number(md[1])
    const day = Number(md[2])
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    if (lang === "vi") return `${String(day).padStart(2, "0")}/${String(month).padStart(2, "0")}`
    const mName = months[month - 1]
    return mName ? `${mName} ${day}` : `${month}/${day}`
  }
  const extraZh = trimmed.match(/^(?:剩餘|剩余)\s*([0-9.,]+)\s*(億|亿|萬|万)?\s*(?:個)?(?:憑證|令牌|符元|积分|次)?$/)
  if (extraZh) {
    const rawNum = Number(extraZh[1].replace(/,/g, ""))
    const unit = extraZh[2] || ""
    if (!Number.isNaN(rawNum)) {
      if (unit === "億" || unit === "亿") {
        const billions = rawNum / 10
        const bText = Number.isInteger(billions) ? String(billions) : billions.toFixed(1).replace(/\.0$/, "")
        return lang === "vi" ? `Còn ${bText} tỷ token` : `${bText}B tokens left`
      }
      if (unit === "萬" || unit === "万") {
        const k = rawNum * 10
        return lang === "vi" ? `Còn ${k}K token` : `${k}K tokens left`
      }
      return lang === "vi" ? `Còn ${extraZh[1]} token` : `${extraZh[1]} tokens left`
    }
  }
  const extraEn = trimmed.match(/^([0-9.,]+[KMBT]?)\s+tokens?\s+left$/i)
  if (extraEn && lang === "vi") {
    return `Còn ${extraEn[1]} token`
  }
  return null
}

// Legacy Chinese exact matches kept so existing SQLite databases with old rows still render cleanly in VI/EN.
const SERVER_LEGACY_ZH_EXACT_VI: Record<string, string> = {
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
  "近7天视频额度已达上限": "Hết hạn mức video 7 ngày",
  "24h视频额度已达上限": "Hết hạn mức video 24h",
  "视频额度已达上限": "Hết hạn mức video",
  "生成超时": "Quá thời gian tạo",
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

const SERVER_LEGACY_ZH_EXACT_EN: Record<string, string> = {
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
  "近7天视频额度已达上限": "7-day video limit reached",
  "24h视频额度已达上限": "24h video limit reached",
  "视频额度已达上限": "Video quota reached",
  "生成超时": "Generation timed out",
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

const WRAPPER_PREFIXES: Array<[RegExp, Record<Lang, string>, boolean?]> = [
  [/^(?:Keep-alive unconfirmed \(status kept\)|保活未确认（保留账号状态）):\s*(.+)$/, { vi: "Gia hạn chưa xác nhận (giữ trạng thái cũ)", en: "Keep-alive unconfirmed (status kept)" }],
  [/^(?:Check unconfirmed \(status kept\)|测试未确认（保留账号状态）):\s*(.+)$/, { vi: "Kiểm tra chưa xác nhận (giữ trạng thái cũ)", en: "Check unconfirmed (status kept)" }],
  [/^(?:Keep-alive auth failed|保活认证失败):\s*(.+)$/, { vi: "Xác thực gia hạn lỗi", en: "Keep-alive auth failed" }],
  [/^(?:Quota check failed|额度查询失败):\s*(.+)$/, { vi: "Lỗi kiểm tra hạn mức", en: "Quota check failed" }],
  [/^(?:Proxy error|代理异常):\s*(.+)$/, { vi: "Lỗi proxy", en: "Proxy error" }],
  [/^(?:Task error|任务异常):\s*(.+)$/, { vi: "Lỗi tác vụ", en: "Task error" }, true],
  [/^(?:Quota limited|额度受限):\s*(.+)$/, { vi: "Giới hạn hạn mức", en: "Quota limited" }],
  [/^(?:Timed out during overload|过载期间任务超时):\s*(.+)$/, { vi: "Quá thời gian khi Muse quá tải", en: "Timed out during overload" }],
  [/^(?:Generation failed|生成失败):\s*(.+)$/, { vi: "Tạo thất bại", en: "Generation failed" }],
  [/^(?:Guided login failed|引导登录失败):\s*(.+)$/, { vi: "Đăng nhập thất bại", en: "Guided login failed" }],
  [/^Proxy reachable, account blocked:\s*(.+)$/i, { vi: "Proxy kết nối được, tài khoản bị chặn", en: "Proxy reachable, account blocked" }],
]

const SERVER_LEGACY_ZH_PATTERNS_VI: Array<[RegExp, string]> = [
  [/^缺少核心 cookie：(.*?)，该账号可能无法生成$/, "Thiếu cookie cốt lõi: $1"],
  [/^已添加账号:\s*(.*)$/, "Đã thêm: $1"],
  [/^已更新账号:\s*(.*)$/, "Đã cập nhật: $1"],
  [/^账号代理请求(?:\s+\S+)?\s*失败\s*\(([^)]+)\).*$/, "Lỗi kết nối qua proxy ($1), kiểm tra node hoặc xác thực"],
  [/^经账号代理唤醒或确认 VM 失败\s*\(([^)]+)\).*$/, "Không đánh thức được VM qua proxy ($1)"],
  [/^(\S+)\s+网络请求失败\s*\(([^)]+)\).*$/, "Lỗi mạng khi gọi $1 ($2)"],
  [/^额度接口未返回有效用量\s*\((HTTP \d+)\)$/, "API hạn mức không trả dữ liệu hợp lệ ($1)"],
  [/^([^；;]+)[；;]额度缓存未更新$/, "Chưa cập nhật được hạn mức ($1), giữ dữ liệu cũ"],
  [/^(\/api\/\S+)\s+HTTP\s+(\d+)[：:]\s*.*$/, "Muse trả về $2 tại $1, chưa kết luận lỗi Cookie"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+未返回\s+assigned\s+会话（status=([^）]+)）.*$/, "Muse chưa cấp workspace (status=$2), đã giữ Cookie mới"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+返回非\s*JSON.*$/, "Muse trả phản hồi không hợp lệ tại $1, chưa xác nhận phiên"],
  [/^Noise\s*(?:对话)?轮询断连(?:\s*\(([^)]+)\))?(?::\s*(.*))?$/, "Mất kết nối phiên tới máy chủ Muse"],
  [/^Noise\s*(?:对话)?重连失败:\s*(.*)$/, "Không kết nối lại được tới máy chủ Muse"],
  [/^会话已被 muse\.ai 登出.*$/, "Phiên đã bị Muse đăng xuất, cần đăng nhập lại"],
  [/^全部视频账号均在额度冷却中.*预计最早\s*([^\s，,]+)\s*恢复.*$/, "Tất cả tài khoản video đang tạm nghỉ, sớm nhất hồi lúc $1"],
  [/^当前可用账号的 24 小时视频额度均在冷却中，最早约\s*(\d+)\s*分钟后（([^）]+)）自动恢复$/, "Tất cả tài khoản video đang tạm nghỉ, sớm nhất hồi sau $1 phút ($2)"],
  [/^指定账号\s*(.*?)\s*不存在或已禁用$/, "Tài khoản $1 không tồn tại hoặc đang tắt"],
  [/^检测到人工验证（(.+)），请打开画面手动完成$/, "Cần xác minh tay ($1)"],
  [/^页面提示错误（(.+)），已暂停避免重复提交$/, "Lỗi trang ($1), đã tạm dừng"],
  [/^代理\s*(.*?)\s*已达上限（(\d+)\/(\d+)\s*个账号），已阻止绑定$/, "Proxy $1 đạt giới hạn ($2/$3)"],
  [/^One-Tap\s+免密续签被拒\s*\((HTTP \d+)\)$/, "Gia hạn One-Tap bị từ chối ($1)"],
  [/^One-Tap\s+免密续签不可用\s*\(([^)]+)\)$/, "Gia hạn One-Tap không khả dụng ($1)"],
]

const SERVER_LEGACY_ZH_PATTERNS_EN: Array<[RegExp, string]> = [
  [/^缺少核心 cookie：(.*?)，该账号可能无法生成$/, "Missing required cookie: $1"],
  [/^已添加账号:\s*(.*)$/, "Added: $1"],
  [/^已更新账号:\s*(.*)$/, "Updated: $1"],
  [/^账号代理请求(?:\s+\S+)?\s*失败\s*\(([^)]+)\).*$/, "Proxy request failed ($1), check proxy or auth"],
  [/^经账号代理唤醒或确认 VM 失败\s*\(([^)]+)\).*$/, "Failed to wake/check VM via proxy ($1)"],
  [/^(\S+)\s+网络请求失败\s*\(([^)]+)\).*$/, "Network request to $1 failed ($2)"],
  [/^额度接口未返回有效用量\s*\((HTTP \d+)\)$/, "Quota API returned no valid usage ($1)"],
  [/^([^；;]+)[；;]额度缓存未更新$/, "Quota cache not updated ($1)"],
  [/^(\/api\/\S+)\s+HTTP\s+(\d+)[：:]\s*.*$/, "Muse returned $2 on $1, cookie not confirmed invalid"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+未返回\s+assigned\s+会话（status=([^）]+)）.*$/, "Workspace not assigned yet (status=$2), rotated cookie saved"],
  [/^(\/api\/\S+)\s+HTTP\s+200\s+返回非\s*JSON.*$/, "Invalid non-JSON response on $1, session unconfirmed"],
  [/^Noise\s*(?:对话)?轮询断连(?:\s*\(([^)]+)\))?(?::\s*(.*))?$/, "Lost connection to Muse VM session"],
  [/^Noise\s*(?:对话)?重连失败:\s*(.*)$/, "Failed to reconnect to Muse VM session"],
  [/^会话已被 muse\.ai 登出.*$/, "Signed out by Muse, please sign in again"],
  [/^全部视频账号均在额度冷却中.*预计最早\s*([^\s，,]+)\s*恢复.*$/, "All video accounts cooling down, earliest recovery at $1"],
  [/^当前可用账号的 24 小时视频额度均在冷却中，最早约\s*(\d+)\s*分钟后（([^）]+)）自动恢复$/, "All video accounts cooling down, earliest recovery in ~$1m ($2)"],
  [/^指定账号\s*(.*?)\s*不存在或已禁用$/, "Account $1 not found or disabled"],
  [/^检测到人工验证（(.+)），请打开画面手动完成$/, "Human verification required ($1)"],
  [/^页面提示错误（(.+)），已暂停避免重复提交$/, "Page error ($1), paused"],
  [/^代理\s*(.*?)\s*已达上限（(\d+)\/(\d+)\s*个账号），已阻止绑定$/, "Proxy $1 at capacity ($2/$3)"],
  [/^One-Tap\s+免密续签被拒\s*\((HTTP \d+)\)$/, "One-Tap renewal rejected ($1)"],
  [/^One-Tap\s+免密续签不可用\s*\(([^)]+)\)$/, "One-Tap renewal unavailable ($1)"],
]

// Canonical English backend messages -> Vietnamese UI translations.
const SERVER_EN_EXACT_VI: Record<string, string> = {
  "Invalid password": "Sai mật khẩu",
  "Invalid API key": "API Key không đúng",
  "Invalid or missing API key (provide x-api-key or Authorization: Bearer)": "Thiếu hoặc sai API Key",
  "Current password is incorrect": "Mật khẩu hiện tại không đúng",
  "Password must be at least 4 characters": "Mật khẩu tối thiểu 4 ký tự",
  "Admin password already configured": "Mật khẩu quản trị đã được thiết lập",
  "Too many failed attempts, try again later": "Thử sai quá nhiều lần, vui lòng thử lại sau",
  "Cross-origin request blocked": "Yêu cầu khác nguồn bị chặn",
  "Custom domain contains invalid characters": "Tên miền chứa ký tự không hợp lệ",
  "Invalid domain name, use a hostname like api.example.com": "Tên miền không hợp lệ, hãy nhập dạng như api.tenmien.com",
  "Sign in to Cloudflare first before starting Custom Domain mode": "Hãy đăng nhập Cloudflare trước khi bật chế độ Domain riêng",
  "Enter a domain name such as api.yourdomain.com": "Vui lòng nhập tên miền (ví dụ api.tenmien.com)",
  "Domain does not belong to the Cloudflare zone you authorized, sign in again and select the matching domain": "Tên miền không thuộc domain bạn đã chọn khi đăng nhập Cloudflare, hãy đăng nhập lại và chọn đúng domain",
  "Cloudflare authorization expired or invalid, please sign in to Cloudflare again": "Phiên xác thực Cloudflare đã hết hạn hoặc không hợp lệ, vui lòng đăng nhập lại",
  "A conflicting DNS record already exists on Cloudflare for this hostname": "Tên miền này đang có bản ghi DNS xung đột trên Cloudflare",
  "Cloudflare login timed out, please try again": "Quá thời gian chờ đăng nhập Cloudflare, vui lòng thử lại",
  "Timed out waiting for Cloudflare Tunnel connection": "Quá thời gian chờ kết nối tới Cloudflare Tunnel",
  "Failed to create Cloudflare Quick Tunnel, check network connection": "Không tạo được Cloudflare Quick Tunnel, hãy kiểm tra kết nối mạng",
  "Tunnel mode must be 'quick' or 'domain'": "Chế độ tunnel không hợp lệ",
  "Remote admin access is disabled while tunnel API-only mode is active.": "Truy cập quản trị từ xa đang tắt ở chế độ chỉ mở API qua Tunnel.",
  "ws handshake timed out": "Quá thời gian bắt tay kết nối tới máy chủ Muse",
  "chat/stream retries exhausted": "Thử kết nối luồng Muse nhiều lần đều thất bại",
  "Proxy changed, retest required": "Proxy đã thay đổi, cần kiểm tra lại",
  "Proxy saved, browser check pending": "Đã lưu proxy, cần kiểm tra trình duyệt",
  "Proxy removed from pool": "Proxy đã bị gỡ khỏi pool",
  "Selected pool proxy failed IP quality check or is disabled": "Proxy đã chọn không đạt kiểm tra chất lượng IP hoặc đang bị tắt",
  "Proxy IP blocked by Muse region check": "IP proxy bị Muse chặn theo khu vực",
  "Could not determine proxy country": "Không xác định được quốc gia của IP proxy",
  "muse.ai unreachable through proxy": "Không kết nối được tới muse.ai qua proxy này",
  "Account requires Meta age verification, reset aborted to protect workspace": "Tài khoản bị Meta yêu cầu xác minh độ tuổi, đã hủy reset để bảo vệ workspace",
  "Account requires Meta checkpoint verification": "Tài khoản bị Meta yêu cầu xác minh checkpoint",
  "Account suspended or disabled by Meta": "Tài khoản đã bị Meta tạm khóa hoặc vô hiệu hóa",
  "Account requires Meta age verification": "Tài khoản bị Meta yêu cầu xác minh độ tuổi",
  "Muse VM is disabled on this account, cannot generate or chat": "VM của tài khoản đã bị tắt, không thể chat hoặc tạo ảnh/video",
  "Account is on Muse waitlist, cannot generate": "Tài khoản đang ở danh sách chờ Muse, chưa thể sử dụng",
  "Verifying Muse account usability...": "Đang kiểm tra khả năng dùng tài khoản Muse...",
  "No available accounts, all enabled accounts are blocked or expired": "Không còn tài khoản khả dụng, toàn bộ tài khoản đang bật đều bị khóa hoặc hết phiên",
  "Invalid age-verification response before reset": "Phản hồi kiểm tra độ tuổi không hợp lệ, đã hủy reset",
  "Confidential VM cannot be reset via HTTP, use Open Browser": "Confidential VM không thể reset qua HTTP, hãy dùng Mở trình duyệt",
  "Switch to a healthy supported-region proxy before resetting VM": "Hãy đổi sang proxy khả dụng thuộc vùng được hỗ trợ trước khi reset VM",
  "VM reset acknowledgement missing": "Muse không xác nhận lệnh reset VM",
  "Unexpected /api/session payload before reset": "Phản hồi /api/session không hợp lệ trước khi reset VM",
  "Muse refused VM reset": "Muse từ chối reset VM",
  "New VM lease rejected (HTTP 403): proxy IP blocked by Muse region check": "Muse từ chối cấp VM mới (HTTP 403): IP proxy bị Muse chặn theo khu vực",
  "New VM lease rejected (HTTP 403): Meta age verification required": "Muse từ chối cấp VM mới (HTTP 403): Meta yêu cầu xác minh độ tuổi",
  "New VM lease rejected (HTTP 403): verification or region gate": "Muse từ chối cấp VM mới (HTTP 403): yêu cầu xác minh hoặc chặn khu vực",
  "Account not found": "Tài khoản không tồn tại",
  "Account has no cookies": "Tài khoản chưa có Cookie",
  "Account has no valid cookies": "Tài khoản chưa có Cookie hợp lệ",
  "Account is busy, retry later": "Tài khoản đang chạy tác vụ, thử lại sau",
  "Pool proxy not found": "Không tìm thấy proxy trong pool",
  "Proxy not found": "Không tìm thấy proxy",
  "Proxy name cannot be empty": "Tên proxy không được để trống",
  "Proxy URL is required": "Vui lòng nhập địa chỉ proxy",
  "Proxy URL is empty": "Địa chỉ proxy trống",
  "Provide a proxy URL or save a proxy on this account first": "Nhập địa chỉ proxy hoặc lưu proxy cho tài khoản trước",
  "Provide a proxy URL or batch list": "Vui lòng nhập địa chỉ proxy hoặc danh sách",
  "Provide at least one WireGuard .conf": "Vui lòng cung cấp ít nhất một tệp WireGuard .conf",
  "WireGuard config is empty": "Nội dung cấu hình WireGuard đang trống",
  "WireGuard config must contain [Interface] and [Peer] sections": "Cấu hình WireGuard phải có phần [Interface] và [Peer]",
  "WireGuard [Peer] is missing Endpoint": "Phần [Peer] của WireGuard thiếu Endpoint",
  "wiremux binary not found, cannot start WireGuard tunnel": "Chưa có wiremux, không thể bật tunnel WireGuard",
  "wireproxy binary not found, cannot start WireGuard tunnel": "Chưa có wiremux, không thể bật tunnel WireGuard",
  "WireGuard proxy is disabled, enable it before testing": "Proxy WireGuard đang tắt, hãy bật trước khi kiểm tra",
  "Session valid": "Phiên hợp lệ",
  "Session valid, quota read failed": "Phiên hợp lệ, chưa đọc được hạn mức",
  "Cookies updated": "Đã cập nhật Cookie",
  "Video cooldown cleared": "Đã gỡ tạm nghỉ video",
  "Weekly video quota reset": "Hạn mức video tuần đã làm mới",
  "Weekly video quota reset detected": "Phát hiện server đã làm mới hạn mức video tuần",
  "7-day video limit reached": "Hết hạn mức video 7 ngày",
  "24h video limit reached": "Hết hạn mức video 24h",
  "Video quota reached": "Hết hạn mức video",
  "Account quota exhausted": "Hết hạn mức tài khoản",
  "Generation timed out": "Quá thời gian tạo",
  "Generation timed out with no output media": "Hết thời gian chờ nhưng chưa có file kết quả",
  "Queue timeout reached before generation started": "Hết thời gian chờ hàng đợi, chưa bắt đầu tạo",
  "Generation time limit reached": "Hết thời gian tạo, đã dừng chờ",
  "Preparation timed out before sending prompt": "Quá thời gian chuẩn bị, chưa gửi được prompt",
  "Timed out waiting for chat slot": "Quá thời gian chờ luồng chat",
  "All accounts are busy, wait timed out": "Tất cả tài khoản đều đang bận, quá thời gian chờ",
  "All available accounts tried, no fallback left": "Đã thử tất cả tài khoản khả dụng, không còn tài khoản dự phòng",
  "No available accounts": "Chưa có tài khoản khả dụng",
  "No available accounts, import cookies first": "Chưa có tài khoản khả dụng, hãy đăng nhập hoặc nhập Cookie",
  "No accounts available for generation": "Không có tài khoản khả dụng, kiểm tra danh sách tài khoản",
  "All video accounts are cooling down, retry later or add accounts": "Tất cả tài khoản video đều đang tạm nghỉ, thử lại sau hoặc thêm tài khoản",
  "Interrupted by server restart, please resubmit": "Tác vụ bị ngắt do máy chủ khởi động lại, hãy gửi lại",
  "Cancelled because parallel attempt finished first": "Đã hủy vì luồng song song khác hoàn tất trước",
  "Client disconnected, task stopped": "Kết nối phía gọi đã đóng, đã dừng tác vụ",
  "Task cancelled": "Đã hủy tác vụ",
  "Muse media service overloaded (503)": "Dịch vụ tạo media của Muse đang quá tải (503), thử lại sau",
  "Region or IP not supported by Muse": "IP/khu vực không được Muse hỗ trợ",
  "Prompt rejected by Muse content policy": "Nội dung bị Muse từ chối theo chính sách",
  "Muse acknowledged without returning media": "Muse chỉ phản hồi xác nhận, chưa trả file",
  "Muse returned text only without media": "Muse chỉ trả về chữ, không có file",
  "Muse did not create generation session (404)": "Muse chưa tạo được phiên sinh media (404)",
  "Muse did not start video thread, aborted early": "Muse không khởi tạo được luồng tạo video, đã dừng sớm",
  "Muse gateway timed out, switching account": "Quá thời gian kết nối cổng Muse, đang tự chuyển tài khoản",
  "Muse page load timed out, session not confirmed invalid": "Trang Muse tải quá thời gian chờ, chưa xác nhận lỗi phiên",
  "Could not read quota from Muse, kept previous cache": "Không đọc được hạn mức từ Muse, giữ nguyên dữ liệu cũ",
  "Timed out waiting for Muse reply": "Quá thời gian chờ Muse phản hồi",
  "Timed out waiting for first reply token": "Quá thời gian chờ Muse bắt đầu trả lời",
  "Muse VM connection timed out (Still sending)": "Quá thời gian kết nối VM của Muse",
  "Prompt delivery not confirmed by Muse, retrying": "Prompt chưa gửi tới Muse, đang thử lại",
  "Prompt submission not confirmed": "Chưa xác nhận gửi prompt",
  "Chat input not found on page": "Không tìm thấy ô nhập liệu trên trang Muse",
  "Upload control not found on page": "Không tìm thấy nút tải tệp trên trang Muse",
  "Failed to attach reference media": "Không đính kèm được ảnh/tệp tham chiếu",
  "Media generated but failed to download": "Đã tạo xong nhưng không tải được file về",
  "Muse returned only the uploaded reference media, no new output": "Muse chỉ trả lại ảnh mẫu đã tải lên, chưa có kết quả mới",
  "Muse session authentication failed": "Xác thực phiên Muse thất bại",
  "Muse session valid (default network)": "Phiên Muse hợp lệ (mạng mặc định)",
  "Proxy egress and Muse session verified": "Proxy và phiên Muse hợp lệ",
  "Proxy reachable, Muse session failed": "Proxy thông nhưng phiên Muse lỗi, hãy nhập lại Cookie",
  "Proxy egress check failed": "Kiểm tra đầu ra proxy thất bại",
  "Proxy egress check failed, verify proxy and credentials": "Kiểm tra đầu ra proxy thất bại, kiểm tra kết nối hoặc xác thực",
  "Browser proxy connection failed, check node or auth": "Trình duyệt không kết nối được qua proxy, kiểm tra node hoặc xác thực",
  "Proxy auth failed (HTTP 407), check username/password": "Sai tài khoản/mật khẩu proxy (HTTP 407)",
  "Proxy auth failed (HTTP 407) during VM wake": "Sai tài khoản/mật khẩu proxy (HTTP 407), chưa đánh thức được VM",
  "Proxy auth failed (HTTP 407) during VM check": "Sai tài khoản/mật khẩu proxy (HTTP 407), chưa kiểm tra được VM",
  "Proxy auth failed (HTTP 407), One-Tap renewal stopped": "Sai tài khoản/mật khẩu proxy (HTTP 407), dừng gia hạn One-Tap",
  "Proxy auth failed (HTTP 407)": "Sai tài khoản/mật khẩu proxy (HTTP 407)",
  "Session expired (HTTP 401), sign in again or update cookies": "Phiên đã hết hạn (HTTP 401), cần đăng nhập lại hoặc cập nhật Cookie",
  "Session expired (/api/session HTTP 401)": "Phiên đã hết hạn (HTTP 401)",
  "Session expired (/api/hatch/token HTTP 401)": "Phiên đã hết hạn (HTTP 401)",
  "Signed out by Muse, please sign in again": "Phiên đã bị Muse đăng xuất, cần đăng nhập lại",
  "One-Tap credential expired, sign in on muse.ai": "One-Tap đã hết hiệu lực, hãy đăng nhập lại Muse",
  "One-Tap renewal requires 2FA": "Gia hạn One-Tap yêu cầu xác minh 2FA",
  "Account requires reactivation on muse.ai": "Tài khoản cần xác nhận kích hoạt lại trên muse.ai",
  "One-Tap renewal returned no new session": "Gia hạn One-Tap không cấp được phiên mới",
  "Missing One-Tap cookie for 30-day auto renewal": "Thiếu cookie One-Tap, không thể tự gia hạn 30 ngày",
  "Starting temporary browser...": "Đang khởi động trình duyệt tạm...",
  "Waiting for Muse login in browser...": "Chờ đăng nhập Muse trên màn hình...",
  "Saving account cookies...": "Đang lưu Cookie...",
  "Guided login cancelled": "Đã hủy đăng nhập",
  "Browser window closed before login completed": "Cửa sổ trình duyệt đã đóng trước khi hoàn tất đăng nhập",
  "Chrome/Chromium not found": "Không tìm thấy trình duyệt Chrome/Chromium",
  "Guided login session not found": "Không tìm thấy phiên đăng nhập",
  "Guided login link invalid or expired": "Liên kết đăng nhập không hợp lệ hoặc đã hết hạn",
  "Queued": "Đang chờ xử lý",
  "Cancelled": "Đã hủy",
  "Skipped": "Đã bỏ qua",
  "Login did not complete": "Đăng nhập chưa hoàn tất",
  "Running HTTP session test...": "Đang kiểm tra phiên HTTP...",
  "Running browser and quota test...": "Đang kiểm tra trình duyệt và hạn mức...",
  "Imported": "Đã nhập",
  "Updated": "Đã cập nhật",
  "Imported and verified": "Đã nhập và đạt kiểm tra",
  "Updated and verified": "Đã cập nhật và đạt kiểm tra",
  "Imported with warnings": "Đã nhập, một số kiểm tra chưa đạt",
  "Updated with warnings": "Đã cập nhật, một số kiểm tra chưa đạt",
  "No free proxy slots, stopped": "Hết slot proxy trống, đã dừng dòng này",
  "An auto-import job is already running": "Đang có tác vụ tự động nhập chạy",
  "Auto-import job not found": "Không tìm thấy tác vụ tự động nhập",
  "No valid account lines found": "Không có dòng tài khoản hợp lệ",
  "Resumed autofill, checking page...": "Đã tiếp tục tự điền, đang kiểm tra trang...",
  "Switching to password sign-in...": "Đang chuyển sang đăng nhập mật khẩu...",
  "No email code yet, switching to password sign-in...": "Chưa có mã email, chuyển sang đăng nhập mật khẩu...",
  "Fetching 6-digit code from tempmail.plus...": "Đang lấy mã 6 số từ tempmail.plus...",
  "Fetching 6-digit code from OTP inbox...": "Đang lấy mã 6 số từ liên kết OTP...",
  "Entering email verification code...": "Đang nhập mã xác minh email...",
  "Email verification code submitted, waiting for session cookies...": "Đã gửi mã email, chờ nhận Cookie phiên...",
  "Selecting email verification...": "Đang chọn xác minh qua email...",
  "Timed out waiting for email verification code from tempmail.plus, enter manually or skip": "Quá giờ chờ mã xác minh từ tempmail.plus, hãy nhập tay hoặc bỏ qua",
  "Timed out waiting for email verification code from OTP inbox, enter manually or skip": "Quá giờ chờ mã xác minh từ liên kết OTP, hãy nhập tay hoặc bỏ qua",
  "Selecting authenticator 2FA...": "Đang chọn xác thực 2FA...",
  "Authenticator option not found, select it manually in browser": "Không tìm thấy tùy chọn 2FA, hãy chọn thủ công trên màn hình",
  "2FA code required but no 2FA secret provided for this row": "Trang yêu cầu mã 2FA nhưng dòng này chưa có khóa 2FA",
  "Waiting for next 2FA code window...": "Đang chờ chu kỳ mã 2FA tiếp theo...",
  "Entering 2FA code...": "Đang nhập mã 2FA...",
  "2FA submitted, waiting for session cookies...": "Đã gửi 2FA, chờ nhận Cookie phiên...",
  "Entering email and password...": "Đang nhập email và mật khẩu...",
  "Entering password...": "Đang nhập mật khẩu...",
  "Password submitted, waiting for next step...": "Đã gửi mật khẩu, chờ bước tiếp theo...",
  "Entering email...": "Đang nhập email...",
  "Email submitted, waiting for next step...": "Đã gửi email, chờ bước tiếp theo...",
  "Could not recognize login step, complete manually or skip": "Không nhận diện được bước đăng nhập, hãy thao tác tay hoặc bỏ qua",
  "Email is not registered on muse.ai, please skip": "Email này chưa đăng ký trên muse.ai, hãy bỏ qua",
  "2FA secret is empty": "Khóa 2FA đang trống",
  "2FA secret is not valid Base32": "Khóa 2FA không đúng định dạng Base32",
  "2FA secret length is invalid": "Độ dài khóa 2FA không hợp lệ",
  "Expected format: email|pass|2fa (optional 4th column: proxy or cookies)": "Sai định dạng, cần: email|pass|2fa (cột 4 tùy chọn là proxy)",
  "Invalid email or phone format": "Định dạng email hoặc số điện thoại không hợp lệ",
  "Duplicate email in batch": "Email bị trùng trong danh sách",
  "Password cannot be empty": "Mật khẩu không được để trống",
  "Invalid proxy format (use http://, socks5://, or socks5h://)": "Định dạng proxy không hợp lệ (dùng http://, socks5:// hoặc socks5h://)",
  "No cookies parsed, check format": "Không phân tích được cookie, kiểm tra lại định dạng",
  "No cookies parsed": "Không phân tích được cookie",
  "Managed image deployment, rebuild container to update": "Bản triển khai Docker, hãy build lại image để cập nhật",
  "Tasks are still running, wait before updating": "Đang có tác vụ chạy, chờ hoàn tất trước khi cập nhật",
  "Could not verify remote commit, update aborted": "Không xác minh được commit từ xa, đã hủy cập nhật",
  "Failed to fetch remote commits": "Không đọc được commit từ xa",
  "Failed to fetch remote version": "Không đọc được phiên bản từ xa",
  "Keep-alive is already running": "Tác vụ gia hạn đang chạy",
  "New API key active, previous key invalidated": "API Key mới đã kích hoạt, key cũ đã hết hiệu lực",
  "Selected account has no saved proxy": "Tài khoản này chưa lưu proxy",
  "Payload too large, import in smaller batches": "Nội dung quá lớn, hãy chia nhỏ thành nhiều đợt",
  "Media file expired or not found": "Tệp media đã hết hạn hoặc không tồn tại",
  "Task not found": "Không tìm thấy tác vụ",
  "Image task not found": "Không tìm thấy tác vụ ảnh",
  "File not found": "Không tìm thấy tệp",
  "Invalid filename": "Tên tệp không hợp lệ",
  "Video thumbnail unavailable": "Chưa có ảnh xem trước video",
  "Error screenshot not found": "Không tìm thấy ảnh lỗi",
  "No running job to resume": "Không có tác vụ đang chạy để tiếp tục",
  "No active account row to skip": "Không có dòng tài khoản nào để bỏ qua",
  "Failed to fetch invite code": "Không lấy được mã mời",
  "Committed and pushed to GitHub": "Đã commit và đẩy lên GitHub",
}

const SERVER_EN_EXACT_EN: Record<string, string> = {
  "ws handshake timed out": "Muse WebSocket handshake timed out",
  "chat/stream retries exhausted": "Muse stream retries exhausted",
}

const SERVER_EN_PATTERNS_VI: Array<[RegExp, string]> = [
  [/^Missing required cookie:\s*(.+)$/, "Thiếu cookie cốt lõi: $1"],
  [/^Added account:\s*(.+)$/, "Đã thêm: $1"],
  [/^Updated account:\s*(.+)$/, "Đã cập nhật: $1"],
  [/^Proxy request(?:\s+to\s+\S+)?\s+failed\s*\(([^)]+)\).*$/, "Lỗi kết nối qua proxy ($1), kiểm tra node hoặc xác thực"],
  [/^Failed to wake or check VM via proxy\s*\(([^)]+)\).*$/, "Không đánh thức được VM qua proxy ($1)"],
  [/^Network request to\s+(\S+)\s+failed\s*\(([^)]+)\).*$/, "Lỗi mạng khi gọi $1 ($2)"],
  [/^Quota API returned no valid usage\s*\((HTTP \d+)\)$/, "API hạn mức không trả dữ liệu hợp lệ ($1)"],
  [/^Quota cache not updated\s*\(([^)]+)\)$/, "Chưa cập nhật được hạn mức ($1), giữ dữ liệu cũ"],
  [/^Muse returned HTTP\s+(\d+)\s+on\s+(\S+).*$/, "Muse trả về HTTP $1 tại $2, chưa kết luận lỗi Cookie"],
  [/^Workspace not assigned yet\s*\(status=([^)]+)\).*$/, "Muse chưa cấp workspace (status=$1), đã giữ Cookie mới"],
  [/^Invalid non-JSON response on\s+(\S+).*$/, "Muse trả phản hồi không hợp lệ tại $1, chưa xác nhận phiên"],
  [/^Lost connection to Muse VM session.*$/, "Mất kết nối phiên tới máy chủ Muse"],
  [/^Failed to reconnect to Muse VM session.*$/, "Không kết nối lại được tới máy chủ Muse"],
  [/^All video accounts are cooling down,\s*earliest recovery in\s*~?(\d+)m\s*\(([^)]+)\)$/, "Tất cả tài khoản video đang tạm nghỉ, sớm nhất hồi sau $1 phút ($2)"],
  [/^Account\s+(\S+)\s+not found or disabled$/, "Tài khoản $1 không tồn tại hoặc đang tắt"],
  [/^Account not found:\s*(.+)$/, "Không tìm thấy tài khoản: $1"],
  [/^Human verification required\s*\((.+)\),\s*complete in browser$/, "Cần xác minh tay ($1), hãy mở màn hình xử lý"],
  [/^Page error\s*\((.+)\),\s*paused$/, "Lỗi trang ($1), đã tạm dừng"],
  [/^Proxy\s+(.+?)\s+is at capacity\s*\((\d+)\/(\d+)\)$/, "Proxy $1 đạt giới hạn ($2/$3)"],
  [/^All pool proxies are at capacity\s*\(max\s+(\d+)\s+accounts each\)$/, "Tất cả proxy trong pool đã đầy (tối đa $1 tài khoản mỗi proxy)"],
  [/^Proxy already exists in pool:\s*(.+)$/, "Proxy đã tồn tại trong pool: $1"],
  [/^Duplicate WireGuard PrivateKey\s*\(already used by (.+)\)$/, "Trùng PrivateKey WireGuard (đã dùng ở $1)"],
  [/^WireGuard local ports exhausted\s*\(([^)]+)\)$/, "Hết cổng nội bộ WireGuard ($1)"],
  [/^(\d+)\s+accounts are still bound to this proxy.*$/, "Đang có $1 tài khoản gắn proxy này, hãy gỡ liên kết hoặc xác nhận xóa"],
  [/^Account\s+(.+?)\s+is busy,\s*cannot unbind proxy$/, "Tài khoản $1 đang chạy tác vụ, chưa thể gỡ proxy"],
  [/^Login timed out after\s+(\d+)s$/, "Quá thời gian chờ đăng nhập ($1s)"],
  [/^Line\s+(\d+):\s*(.+)$/, "Dòng $1: $2"],
  [/^One-Tap renewal rejected\s*\((HTTP \d+)\)$/, "Gia hạn One-Tap bị từ chối ($1)"],
  [/^One-Tap renewal unavailable\s*\(([^)]+)\)$/, "Gia hạn One-Tap không khả dụng ($1)"],
  [/^One-Tap\s+(\/\S+)\s+returned\s+(HTTP \d+|non-JSON|no csrf_token)$/, "Gia hạn One-Tap lỗi tại $1 ($2)"],
  [/^Expected video output,\s*got image\s*\(([^)]+)\)$/, "Yêu cầu video nhưng Muse trả về ảnh ($1)"],
  [/^Maximum\s+(\d+)\s+reference files allowed.*$/, "Tối đa $1 tệp tham chiếu mỗi lượt"],
  [/^Reference file exceeds\s+(\d+)\s*MiB limit$/, "Mỗi tệp tham chiếu tối đa $1 MiB"],
  [/^Total reference size exceeds\s+(\d+)\s*MiB limit$/, "Tổng dung lượng tệp tham chiếu tối đa $1 MiB"],
  [/^Unsupported reference file type\s*\(([^)]+)\).*$/, "Định dạng tệp tham chiếu không được hỗ trợ ($1)"],
  [/^Failed to download update package\s*\((HTTP \d+)\)$/, "Tải gói cập nhật thất bại ($1)"],
  [/^Installed version\s+(.+)$/, "Đã cài phiên bản $1"],
  [/^Muse returned text only:\s*(.+)$/, "Muse chỉ trả về chữ, không có file: $1"],
  [/^Unsupported country \(([^)]+)\) for Muse,\s*switch proxy before reset$/, "Quốc gia ($1) không được Muse hỗ trợ, hãy đổi proxy trước khi reset"],
  [/^Unsupported country \(([^)]+)\) for Muse$/, "Quốc gia ($1) không được Muse hỗ trợ"],
  [/^Geo mismatch \(([^)]+) not supported by Muse\)$/, "Lệch vị trí IP ($1 không được Muse hỗ trợ)"],
  [/^muse\.ai unreachable \((HTTP \d+)\)$/, "Không truy cập được muse.ai ($1)"],
  [/^Proxy failed IP quality check before reset:\s*(.+)$/, "Proxy không đạt kiểm tra IP trước khi reset: $1"],
  [/^VM reset \(([^)]+)\)$/, "Đã reset VM ($1)"],
  [/^VM reset failed:\s*(.+)$/, "Reset VM thất bại: $1"],
  [/^VM reset failed \((HTTP \d+)\)$/, "Reset VM thất bại ($1)"],
  [/^Muse refused VM reset \(([^)]+)\)$/, "Muse từ chối reset VM ($1)"],
  [/^Age verification check failed \((HTTP \d+)\),\s*reset aborted$/, "Kiểm tra độ tuổi thất bại ($1), đã hủy reset"],
  [/^New VM lease rejected \(HTTP 403\):\s*(.+)$/, "Muse từ chối cấp VM mới (HTTP 403): $1"],
  [/^Old VM deleted but new VM was not assigned \(([^)]+)\)$/, "Đã xóa VM cũ nhưng chưa cấp được VM mới ($1)"],
  [/^Workspace status (\S+) is not eligible for reset$/, "Trạng thái workspace $1 không thể reset"],
  [/^Auto-switched from blocked proxy (.+)$/, "Đã tự chuyển khỏi proxy lỗi $1"],
  [/^Disabled: proxy (.+) failed IP check, no healthy fallback$/, "Đã tắt: proxy $1 lỗi IP, không còn proxy sạch thay thế"],
  [/^Account blocked by Muse \(([^)]+)\)$/, "Tài khoản bị Muse chặn ($1)"],
]

function translateStructuredMessage(trimmed: string, lang: Lang, depth: number): string {
  // 0. Muse quota labels (Free plan, Chinese dates/token counts from Muse UI)
  const quotaHit = translateQuotaField(trimmed, lang)
  if (quotaHit) return quotaHit

  // 1a. Canonical English keep-alive / session status notes
  const kaAutoEn = trimmed.match(
    /^Session valid,\s*(?:(One-Tap 30d renewed),\s*)?auto keep-alive(?:\s*\(VM(?:\s+(standby|disabled)|:\s*([^)]+))\))?$/i
  )
  if (kaAutoEn) {
    const hasOt = Boolean(kaAutoEn[1])
    const vmTag = formatVmTag(kaAutoEn[2] || kaAutoEn[3], lang)
    if (lang === "vi") {
      return `${hasOt ? "Phiên hợp lệ, gia hạn One-Tap 30d" : "Phiên hợp lệ, tự gia hạn"}${vmTag}`
    }
    return `${hasOt ? "Session valid, One-Tap 30d renewed" : "Session valid, auto keep-alive"}${vmTag}`
  }

  const kaManualEn = trimmed.match(
    /^Session valid(?:,\s*(One-Tap 30d renewed))?(?:\s*\(VM(?:\s+(standby|disabled)|:\s*([^)]+))\))?$/i
  )
  if (kaManualEn) {
    const hasOt = Boolean(kaManualEn[1])
    const vmTag = formatVmTag(kaManualEn[2] || kaManualEn[3], lang)
    if (lang === "vi") {
      return `${hasOt ? "Phiên bình thường, gia hạn One-Tap 30d" : "Phiên hợp lệ"}${vmTag}`
    }
    return `${hasOt ? "Session valid, One-Tap 30d renewed" : "Session valid"}${vmTag}`
  }

  // 1b. Legacy Chinese keep-alive / session status notes (existing DB rows)
  const kaAutoZh = trimmed.match(
    /^会话有效\s*[\u00b7,，]\s*(?:(免密续签30天)\s*[\u00b7,，]\s*)?自动保活(?:\s*(?:\(VM:\s*([^)]+)\)|（VM\s*[:：]?\s*([^）]+)）))?$/
  )
  if (kaAutoZh) {
    const hasOt = Boolean(kaAutoZh[1])
    const vmTag = formatVmTag(kaAutoZh[2] || kaAutoZh[3], lang)
    if (lang === "vi") {
      return `${hasOt ? "Phiên hợp lệ, gia hạn One-Tap 30d" : "Phiên hợp lệ, tự gia hạn"}${vmTag}`
    }
    return `${hasOt ? "Session valid, One-Tap 30d renewed" : "Session valid, auto keep-alive"}${vmTag}`
  }

  const kaManualZh = trimmed.match(
    /^会话正常(?:\s*[\u00b7,，]\s*(免密续签30天))?(?:\s*(?:\(VM:\s*([^)]+)\)|（VM\s*[:：]?\s*([^）]+)）))?$/
  )
  if (kaManualZh) {
    const hasOt = Boolean(kaManualZh[1])
    const vmTag = formatVmTag(kaManualZh[2] || kaManualZh[3], lang)
    if (lang === "vi") {
      return `${hasOt ? "Phiên bình thường, gia hạn One-Tap 30d" : "Phiên bình thường"}${vmTag}`
    }
    return `${hasOt ? "Session valid, One-Tap 30d renewed" : "Session valid"}${vmTag}`
  }

  // 2a. Canonical English cooldown notes (HH:MM or MM-DD HH:MM for 24h+ cooldowns)
  const coolEn = trimmed.match(
    /^(Video|Timeout|Region)\s+cooldown\s+until\s+([0-9:/ -]+)\s*\(24h:\s*(\d+)\)(?:\s*:\s*(.+))?$/i
  )
  if (coolEn) {
    const kind = coolEn[1].toLowerCase()
    const wake = coolEn[2]
    const cnt = coolEn[3]
    const rawReason = coolEn[4] || ""
    const reason = rawReason ? summarizeModelText(rawReason, lang) : ""
    const head = lang === "vi"
      ? (
        kind === "timeout"
          ? `Tạm nghỉ timeout đến ${wake} (24h: ${cnt})`
          : kind === "region"
            ? `Tạm nghỉ vùng/IP đến ${wake} (24h: ${cnt})`
            : `Tạm nghỉ video đến ${wake} (24h: ${cnt})`
      )
      : (
        kind === "timeout"
          ? `Timeout cooldown until ${wake} (24h: ${cnt})`
          : kind === "region"
            ? `Region cooldown until ${wake} (24h: ${cnt})`
            : `Video cooldown until ${wake} (24h: ${cnt})`
      )
    return reason ? `${head}: ${reason}` : head
  }

  // 2b. Legacy Chinese cooldown notes (existing DB rows)
  const coolZh = trimmed.match(
    /^(?:⏳\s*)?视频(额度|超时)冷却至\s*([0-9:]+)\s*（24h已出\s*(\d+)\s*条）(?:\s*[:：]\s*(.+))?$/
  )
  if (coolZh) {
    const isTimeout = coolZh[1] === "超时"
    const wake = coolZh[2]
    const cnt = coolZh[3]
    const rawReason = coolZh[4] || ""
    const reason = rawReason ? summarizeModelText(rawReason, lang) : ""
    const head = lang === "vi"
      ? (isTimeout ? `Tạm nghỉ timeout đến ${wake} (24h: ${cnt})` : `Tạm nghỉ video đến ${wake} (24h: ${cnt})`)
      : (isTimeout ? `Timeout cooldown until ${wake} (24h: ${cnt})` : `Video cooldown until ${wake} (24h: ${cnt})`)
    return reason ? `${head}: ${reason}` : head
  }

  // 3. Quota exhausted / Service busy / Model returned text only (legacy Chinese or English)
  const quotaExh = trimmed.match(/^(?:账号视频\/媒体额度已耗尽|Video quota exhausted)[:：]\s*(.+)$/i)
  if (quotaExh) {
    return summarizeModelText(quotaExh[1], lang)
  }

  const busy = trimmed.match(/^(?:Muse\s+媒体服务暂时不可用（上游过载\/503）|Muse\s+media\s+service\s+overloaded\s*\(503\))[^:：]*(?:[:：]\s*(.+))?$/i)
  if (busy) {
    return lang === "vi"
      ? "Dịch vụ tạo media của Muse đang quá tải (503), thử lại sau"
      : "Muse media service overloaded (503), retry later"
  }

  const textOnly = trimmed.match(/^(?:模型未生成媒体，仅返回文本|Muse returned text only)[:：]\s*(.+)$/i)
  if (textOnly) {
    const inner = summarizeModelText(textOnly[1], lang)
    if (lang === "vi") {
      if (
        inner.startsWith("Hết hạn mức") ||
        inner.startsWith("IP/khu vực") ||
        inner.startsWith("Nội dung bị Muse") ||
        inner.startsWith("Máy chủ Muse") ||
        inner.startsWith("Muse chỉ phản hồi") ||
        inner.startsWith("Muse chỉ trả về chữ")
      ) {
        return inner
      }
      return `Muse chỉ trả về chữ, không có file: ${inner}`
    }
    if (
      inner.includes("limit reached") ||
      inner.includes("quota reached") ||
      inner.includes("not supported") ||
      inner.includes("content policy") ||
      inner.includes("overloaded") ||
      inner.startsWith("Muse acknowledged") ||
      inner.startsWith("Muse returned text only")
    ) {
      return inner
    }
    return `Muse returned text only: ${inner}`
  }

  // 4. Outer wrappers with nested inner errors (recursive translation, capped depth)
  if (depth < 2) {
    for (const [re, labels, unwrapClean] of WRAPPER_PREFIXES) {
      const m = trimmed.match(re)
      if (m) {
        const inner = translateStructuredMessage(m[1].trim(), lang, depth + 1)
        const label = labels[lang]
        if (unwrapClean && inner && !HAN_RE.test(inner)) {
          return inner
        }
        return `${label}: ${inner}`
      }
    }
  }

  // 5. Known English exact strings, patterns, and proxy_err codes
  if (lang === "vi" && Object.prototype.hasOwnProperty.call(SERVER_EN_EXACT_VI, trimmed)) {
    return SERVER_EN_EXACT_VI[trimmed]
  }
  if (lang === "en" && Object.prototype.hasOwnProperty.call(SERVER_EN_EXACT_EN, trimmed)) {
    return SERVER_EN_EXACT_EN[trimmed]
  }
  const pxErr = trimmed.match(/^proxy_err:\s*(.+)$/i)
  if (pxErr) {
    return lang === "vi"
      ? `Lỗi đường truyền proxy (${pxErr[1].trim()})`
      : `Proxy transport error (${pxErr[1].trim()})`
  }

  if (!HAN_RE.test(trimmed)) {
    if (lang === "vi") {
      for (const [re, rep] of SERVER_EN_PATTERNS_VI) {
        if (re.test(trimmed)) {
          return trimmed.replace(re, rep)
        }
      }
    }
    return trimmed
  }

  // 6. Legacy Chinese exact/pattern fallback for old DB rows
  const exact = lang === "vi" ? SERVER_LEGACY_ZH_EXACT_VI : SERVER_LEGACY_ZH_EXACT_EN
  if (Object.prototype.hasOwnProperty.call(exact, trimmed)) {
    return exact[trimmed]
  }
  const patterns = lang === "vi" ? SERVER_LEGACY_ZH_PATTERNS_VI : SERVER_LEGACY_ZH_PATTERNS_EN
  for (const [re, rep] of patterns) {
    if (re.test(trimmed)) {
      const out = trimmed.replace(re, rep)
      if (!HAN_RE.test(out)) return out
    }
  }
  const summarized = summarizeModelText(trimmed, lang)
  if (summarized && !HAN_RE.test(summarized)) {
    return summarized
  }

  // 7. Hard zero-CJK guard: never let raw Chinese characters leak into VI or EN UI.
  const httpCode = trimmed.match(/HTTP\s*\d{3}/i)?.[0]
  if (lang === "vi") {
    return httpCode ? `Lỗi máy chủ Muse (${httpCode})` : "Lỗi máy chủ Muse"
  }
  return httpCode ? `Muse server error (${httpCode})` : "Muse server error"
}

export function translateServerMessage(raw: string | null | undefined, lang: Lang): string {
  if (!raw) return ""
  const cleaned = stripWidgetMarkup(raw)
  if (!cleaned) return ""
  return sanitizeDisplayText(translateStructuredMessage(cleaned, lang, 0))
}

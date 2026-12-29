export type Lang = "vi" | "en"

export type AdminTab =
  | "pool"
  | "proxies"
  | "vpn"
  | "tasks"
  | "media"
  | "play"
  | "docs"
  | "settings"

export interface AccountProxyInfo {
  server: string
  username?: string | null
  has_password?: boolean
}

export interface AccountProxyStatus {
  checked_at?: number | null
  proxy_reachable?: boolean | null
  session_ok?: boolean | null
  exit_ip?: string | null
  workspace_status?: string | null
  message?: string | null
}

export interface AccountQuota {
  found?: boolean
  plan?: string | null
  weekly_used_pct?: number | null
  weekly_reset?: string | null
  weekly_reset_at?: number | null
  quota_status?: string | null
  extra_used_pct?: number | null
  extra_left?: string | null
  source?: string | null
  checked_at?: number | null
}

export interface AccountInviteInfo {
  invite_state?: string | null
  code?: string | null
  uses_remaining?: number | null
  max_uses?: number | null
  has_redeemed_invite_code?: boolean | null
  invite_link?: string | null
  checked_at?: number | null
}

export interface Account {
  id: string
  label: string
  enabled: boolean
  ok?: boolean | null
  block_reason?: string | null
  essential_ok?: boolean
  cookie_count: number
  proxy?: AccountProxyInfo | null
  proxy_status?: AccountProxyStatus | null
  note?: string | null
  last_used?: number | null
  use_count?: number | null
  last_keepalive?: number | null
  expires_at?: number | null
  expires_estimated?: boolean
  vml_expires_at?: number | null
  sess_expires_at?: number | null
  onetap_expires_at?: number | null
  one_tap_ready?: boolean
  has_credentials?: boolean
  has_2fa?: boolean
  cred_email?: string | null
  quota?: AccountQuota | null
  invite?: AccountInviteInfo | null
  video_enabled?: boolean
  video_24h_count?: number | null
  video_7d_count?: number | null
  video_24h_sec?: number | null
  video_7d_sec?: number | null
  video_cycle_reset_at?: number | null
  video_recovering_24h_sec?: number | null
  video_next_slot_at?: number | null
  video_cooldown_until?: number | null
  video_cooldown_left?: number | null
  video_cooldown_reason?: string | null
}

export interface PoolStats {
  total?: number
  healthy?: number
  error?: number
  disabled?: number
}

export interface AccountsResponse {
  accounts: Account[]
  stats: PoolStats
}

export interface GenerationQueueSettings {
  queue_timeout: number
}

export interface RuntimeSettings {
  tool_protocol: boolean
  stream_reasoning: boolean
  thread_cache_enabled: boolean
  auto_delete_threads: boolean
  mcp_enabled: boolean
  rtk_compress_enabled?: boolean
  estimate_usage: boolean
  queue_timeout: number
  max_concurrency?: number
  image_timeout: number
  video_timeout: number
  chat_timeout: number
  video_hedge: boolean
  busy_retries: number
  keepalive_disabled_accounts: boolean
  keepalive_interval_min?: number
  auto_relogin_batch_size?: number
  auto_relogin_concurrency?: number
  auto_relogin_cooldown_hours?: number
  save_media?: boolean
  media_retention_days: number
  max_tasks: number
  public_base: string
}

export interface StatusConfig {
  site?: string
  cdp_port?: number
  image_timeout?: number
  video_timeout?: number
  chat_timeout?: number
  host?: string
  port?: number
  public_base?: string
}

export interface TunnelStatus {
  status: "stopped" | "downloading" | "starting" | "waiting_dns" | "running" | "error" | string
  mode: "quick" | "domain" | string
  public_url?: string
  api_base_url?: string
  hostname?: string
  dns_ready?: boolean
  cf_authenticated?: boolean
  cf_login_status?: "idle" | "downloading" | "waiting" | "error" | string
  cf_login_url?: string
  cf_login_error?: string
  allow_remote_admin?: boolean
  auto_start?: boolean
  local_target?: string
  binary_installed?: boolean
  binary_path?: string
  binary_source?: "env" | "managed" | "system" | "missing" | string
  download_bytes?: number
  download_total?: number
  connected_at?: number | null
  pid?: number | null
  error?: string
  logs?: string[]
}

export interface AdminStatusResponse {
  accounts?: Account[]
  stats?: PoolStats
  generation_queue?: GenerationQueueSettings
  runtime_settings?: RuntimeSettings
  media_count?: number
  browser_running: boolean
  browser_fallback_count?: number
  transport?: string
  noise_available?: boolean
  rust_worker?: boolean
  rust_active_tasks?: number
  warm_noise_conns?: number
  max_concurrency?: number
  base_url?: string
  tunnel?: TunnelStatus
  auto_import?: AutoImportSummary | null
  config?: StatusConfig
}

export interface ProxyPoolStatus {
  ok?: boolean | null
  reachable?: boolean | null
  quality_ok?: boolean | null
  quality_code?: string | null
  exit_ip?: string | null
  city?: string | null
  country?: string | null
  cf_country?: string | null
  muse_reachable?: boolean | null
  muse_geo_ok?: boolean | null
  latency_ms?: number | null
  quality_score?: number | null
  quality_grade?: "A" | "B" | "C" | "D" | "F" | string | null
  recent_fails?: number | null
  error?: string | null
  checked_at?: number | null
  auto_disabled?: boolean | null
}

export interface ProxyPoolEntry {
  id: string
  name: string
  kind: "wireguard" | "http" | "socks5" | string
  server: string
  username?: string | null
  endpoint?: string | null
  enabled?: boolean
  running?: boolean
  vpn_account_id?: string
  vpn_provider?: "surfshark" | "proton" | string
  vpn_key_name?: string
  status?: ProxyPoolStatus | null
  assigned_accounts?: Array<{ id: string; label: string }>
}

export interface VpnAccountEntry {
  id: string
  provider: "surfshark" | "proton"
  label: string
  account_email?: string
  plan?: string
  max_connections: number
  recommended_limit: number
  max_tier: number
  max_keys: number
  remote_keys_count: number
  proxy_count: number
  enabled_proxy_count: number
  healthy_proxy_count: number
  has_profile?: boolean
  proxy?: AccountProxyInfo | null
  proxy_issue?: "pool_deleted" | "pool_disabled" | "pool_unreachable" | "proxy_failed" | null
  subscription_expires_at?: number | null
  subscription_renew?: boolean | null
  subscription_delinquent?: number
  subscription_expires_manual?: boolean
  subscription_note?: string
  status: "connected" | "needs_reauth" | string
  last_error?: string
  created_at?: number | null
  updated_at?: number | null
}

export interface VpnAccountsResponse {
  ok?: boolean
  vpn_accounts: VpnAccountEntry[]
}

export interface VpnConnectStatus {
  session_id?: string
  mode?: string
  provider?: "surfshark" | "proton"
  status?: string
  message?: string
  error?: string
  login_url?: string
  proxy?: AccountProxyInfo | null
  vpn_account_id?: string
  vpn_account?: VpnAccountEntry
  added_count?: number
  ok_count?: number
  auto_disabled_count?: number
  avg_score?: number | null
  grade_counts?: Record<string, number>
  needs_reauth?: boolean
  errors?: string[]
  proxies?: ProxyPoolEntry[]
  vpn_accounts?: VpnAccountEntry[]
  stats?: ProxyPoolResponse["stats"]
}

export interface ProxyPoolResponse {
  proxies: ProxyPoolEntry[]
  vpn_accounts?: VpnAccountEntry[]
  in_docker?: boolean
  vpn_login_available?: boolean
  wireproxy_available?: boolean
  port_range?: [number, number]
  max_accounts_per_proxy?: number
  sweep_interval_minutes?: number
  stats?: {
    total?: number
    enabled?: number
    healthy?: number
    wireguard?: number
    bound_accounts?: number
  }
  added_count?: number
  ok_count?: number
  tested_count?: number
  auto_disabled_count?: number
  auto_disabled?: string[]
  avg_score?: number | null
  grade_counts?: Record<string, number>
  migrated_accounts?: Array<{
    account_id: string
    label: string
    from_proxy: string
    to_proxy: string
  }>
  disabled_accounts?: Array<{
    account_id: string
    label: string
    from_proxy: string
  }>
  assigned_count?: number
  remaining_unassigned?: number
  errors?: string[]
  ok?: boolean
  proxy?: ProxyPoolEntry
  added?: ProxyPoolEntry[]
}

export interface TaskItem {
  id: string
  kind: "image" | "video" | string
  prompt?: string
  status: string
  account?: string | null
  attempt?: number
  created_at?: number | null
  elapsed?: number | null
  queue_elapsed?: number | null
  total_elapsed?: number | null
  error?: string | null
  result?: {
    url?: string
    bytes?: number
  } | null
}

export interface TaskStats {
  total: number
  succeeded: number
  processing: number
  queued: number
  failed: number
}

export interface TasksResponse {
  tasks?: TaskItem[]
  total?: number
  filtered?: number
  offset?: number
  limit?: number
  stats?: TaskStats
}

export interface MediaItem {
  name: string
  kind: "video" | "image" | string
  url: string
  thumbnail_url?: string | null
  bytes?: number
  mtime?: number
}

export interface RepoCommit {
  sha: string
  message: string
  date?: string
  url: string
}

export interface RepoStatus {
  repo_url: string
  repo_ref?: string
  has_git?: boolean
  local_version?: string
  local_sha?: string
  remote_version?: string
  remote_sha?: string
  remote_msg?: string
  has_update?: boolean
  up_to_date?: boolean | null
  local_dirty?: boolean
  check_error?: string
  managed_deployment?: boolean
  highlights?: string[]
  highlights_en?: string[]
  highlights_vi?: string[]
  recent_commits?: RepoCommit[]
}

export interface AutoImportRow {
  index: number
  email: string
  has_2fa?: boolean
  has_email_otp?: boolean
  existing_id?: string | null
  proxy?: { server: string } | null
  proxy_source?: string | null
  status: string
  updated?: boolean
  message?: string | null
  login_url?: string | null
  screenshot_url?: string | null
  http_test?: { ok: boolean; exit_ip?: string } | null
  browser_test?: { ok: boolean; quota_found?: boolean; weekly_used_pct?: number } | null
}

export interface AutoImportCounts {
  total?: number
  pending?: number
  running?: number
  needs_human?: number
  succeeded?: number
  warning?: number
  failed?: number
  skipped?: number
  cancelled?: number
}

export interface AutoImportSummary {
  job_id: string
  status: string
  created_at?: number | null
  finished_at?: number | null
  concurrency?: number
  active_indices?: number[]
  counts?: AutoImportCounts
}

export interface AutoImportJob {
  job_id: string
  status: string
  options?: {
    concurrency?: number
  }
  counts?: AutoImportCounts
  rows?: AutoImportRow[]
}

export interface InviteRow {
  id: string
  label: string
  enabled: boolean
  invite_state?: string | null
  code?: string | null
  uses_remaining?: number | null
  max_uses?: number | null
  has_redeemed_invite_code?: boolean | null
  invite_link?: string | null
  checked_at?: number | null
  error?: string | null
}

export interface CliToolEntry {
  id: string
  name: string
  protocol: string
  config_path: string
  installed: boolean
  connected: boolean
  has_backup: boolean
  snippet: string
}

export interface CliToolsResponse {
  local_supported: boolean
  tools: CliToolEntry[]
}

export interface BackupCounts {
  accounts: number
  proxies: number
  wireguard_configs: number
  vpn_accounts: number
  has_runtime_settings: boolean
  has_tunnel_config: boolean
}

export interface SafetyBackupItem {
  name: string
  size: number
  created_at: number
}

export interface BackupInfo {
  counts: BackupCounts
  excludes: string[]
  safety_backups: SafetyBackupItem[]
}

export interface BackupCompatibility {
  status: "compatible" | "migrated" | "warning" | string
  backup_schema_version: number
  current_schema_version: number
  migrated_from?: number | null
  backup_app_version?: string
  current_app_version?: string
  integrity_verified: boolean
  skipped_fields: string[]
  unknown_files: string[]
  warnings: string[]
}

export interface BackupInspectResponse {
  ok: boolean
  encrypted: boolean
  needs_password: boolean
  manifest?: {
    format?: string
    schema_version?: number
    app_version?: string
    created_at?: number
  }
  counts?: BackupCounts
  compatibility?: BackupCompatibility
}

export interface BackupRestoreResponse {
  ok: boolean
  encrypted: boolean
  safety_backup: string
  restored: BackupCounts
  compatibility?: BackupCompatibility
  warnings: string[]
  safety_backups: SafetyBackupItem[]
}

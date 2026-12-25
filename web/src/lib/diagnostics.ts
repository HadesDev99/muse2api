import type {
  Account,
  Lang,
  PoolStats,
  ProxyPoolEntry,
  ProxyPoolResponse,
  RuntimeSettings,
  TaskItem,
} from "@/lib/types"

/** Remove API keys, session cookies, WireGuard private keys, and proxy credentials before sharing. */
export function sanitizeDiagnosticText(raw: string): string {
  if (!raw) return ""
  return raw
    .replace(/\bm2a_[A-Za-z0-9_-]{6,}\b/g, "m2a_[REDACTED]")
    .replace(/\b(Bearer\s+)[^\s;"',]+/gi, "$1[REDACTED]")
    .replace(/\b(x-api-key\s*:\s*)[^\s;"',]+/gi, "$1[REDACTED]")
    .replace(/\b(hatch_sess|hatch_vml)=[^;\s"'&,]+/gi, "$1=[REDACTED]")
    .replace(/(PrivateKey\s*=\s*)[^\s]+/gi, "$1[REDACTED]")
    .replace(/((?:https?|socks5h?):\/\/)([^/\s@:]+:[^/\s@]+)@/gi, "$1[REDACTED]@")
}

export function formatProxyErrorReport(proxy: ProxyPoolEntry, translatedError: string): string {
  const st = proxy.status || {}
  const rawErr = (st.error || "").trim()
  const lines = [
    `Proxy: ${proxy.name || proxy.id} (${proxy.kind || "http"})`,
    proxy.endpoint ? `Endpoint: ${proxy.endpoint}` : "",
    st.exit_ip ? `Exit IP: ${st.exit_ip} (${st.country || "?"})` : "",
    `Error: ${translatedError}`,
    rawErr && rawErr !== translatedError ? `Raw error: ${rawErr}` : "",
  ].filter(Boolean)
  return sanitizeDiagnosticText(lines.join("\n"))
}

export function formatPlaygroundErrorReport(
  kind: string,
  prompt: string,
  error: string,
  taskId?: string
): string {
  const lines = [
    `Playground Mode: ${kind}`,
    taskId ? `Task: ${taskId}` : "",
    prompt ? `Prompt: ${prompt.slice(0, 160)}` : "",
    `Error: ${error}`,
  ].filter(Boolean)
  return sanitizeDiagnosticText(lines.join("\n"))
}

export interface DiagnosticReportInput {
  version?: string
  lang: Lang
  transport?: string
  rustWorker?: boolean
  noiseAvailable?: boolean
  browserRunning?: boolean
  browserFallbackCount?: number
  poolStats?: PoolStats
  proxyStats?: NonNullable<ProxyPoolResponse["stats"]>
  runtimeSettings?: RuntimeSettings | null
  accounts?: Account[]
  proxies?: ProxyPoolEntry[]
  tasks?: TaskItem[]
}

export function buildDiagnosticReport(input: DiagnosticReportInput): string {
  const now = new Date().toISOString()
  const accounts = input.accounts || []
  const proxies = input.proxies || []
  const tasks = input.tasks || []

  const badAccounts = accounts
    .filter((a) => a.ok === false || a.essential_ok === false || Boolean(a.video_cooldown_until))
    .slice(0, 10)
    .map(
      (a) =>
        `  ${a.label || a.id} (ok=${String(a.ok)}, enabled=${String(a.enabled)}): ${a.note || a.video_cooldown_reason || "no note"}`
    )

  const badProxies = proxies
    .filter((p) => p.status?.ok === false || Boolean(p.status?.error))
    .slice(0, 10)
    .map(
      (p) =>
        `  ${p.name || p.id} (${p.kind || "http"}, ip=${p.status?.exit_ip || "?"}): ${p.status?.error || "failed"}`
    )

  const badTasks = tasks
    .filter((t) => t.status === "failed" || t.status === "error" || Boolean(t.error))
    .slice(0, 8)
    .map((t) => `  ${t.id} [${t.kind || "?"}] acc=${t.account || "?"}: ${t.error || t.status}`)

  const rt = input.runtimeSettings
  const lines = [
    "=== Muse2API Diagnostic Report ===",
    `Generated: ${now}`,
    `Version: ${input.version || "unknown"}`,
    `Language: ${input.lang}`,
    `Transport: ${input.transport || "auto"} | Rust Worker: ${String(Boolean(input.rustWorker))} | Noise: ${String(Boolean(input.noiseAvailable))} | Browser: ${String(Boolean(input.browserRunning))} | Browser Fallbacks: ${input.browserFallbackCount ?? 0}`,
    `Accounts: total=${input.poolStats?.total ?? accounts.length}, healthy=${input.poolStats?.healthy ?? 0}, error=${input.poolStats?.error ?? 0}, disabled=${input.poolStats?.disabled ?? 0}`,
    `Proxies: total=${input.proxyStats?.total ?? proxies.length}, enabled=${input.proxyStats?.enabled ?? 0}, healthy=${input.proxyStats?.healthy ?? 0}, error=${badProxies.length}`,
    rt
      ? `Runtime: tool_protocol=${rt.tool_protocol}, stream_reasoning=${rt.stream_reasoning}, thread_cache=${rt.thread_cache_enabled}, mcp=${rt.mcp_enabled}, video_hedge=${rt.video_hedge}, max_concurrency=${rt.max_concurrency ?? "?"}, queue_timeout=${rt.queue_timeout}s, busy_retries=${rt.busy_retries}`
      : "Runtime: (unavailable)",
    "",
    `Problem Accounts (${badAccounts.length}):`,
    ...(badAccounts.length ? badAccounts : ["  (none)"]),
    "",
    `Problem Proxies (${badProxies.length}):`,
    ...(badProxies.length ? badProxies : ["  (none)"]),
    "",
    `Recent Failed Tasks (${badTasks.length}):`,
    ...(badTasks.length ? badTasks : ["  (none)"]),
  ]

  return sanitizeDiagnosticText(lines.join("\n"))
}

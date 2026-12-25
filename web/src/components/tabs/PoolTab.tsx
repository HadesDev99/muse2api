import { useEffect, useMemo, useState } from "react"
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Cookie,
  Copy,
  Gift,
  Globe,
  Image as ImageIcon,
  LogIn,
  MoreHorizontal,
  PauseCircle,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Shield,
  Sparkles,
  Trash2,
  Upload,
  Users,
  Video,
  VideoOff,
  XCircle,
  Zap,
} from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState, TextPromptState } from "@/components/ConfirmDialog"
import { InfoHint } from "@/components/InfoHint"
import { PaginationBar } from "@/components/PaginationBar"
import { StatCard } from "@/components/StatCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { ApiFn } from "@/lib/api"
import { isDesktopApp, openDesktopUrl } from "@/lib/desktop"
import { fmtAgo, translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Account, Lang, PoolStats } from "@/lib/types"
import { copyToClipboard, fmtCooldownLeft, fmtShortDateTime, fmtTime } from "@/lib/utils"

function accountVideo7dSec(a: Account): number {
  if (typeof a.video_7d_sec === "number") return Math.max(0, a.video_7d_sec)
  return Math.max(0, (a.video_7d_count ?? 0) * 5)
}

function accountVideo24hSec(a: Account): number {
  if (typeof a.video_24h_sec === "number") return Math.max(0, a.video_24h_sec)
  return Math.max(0, (a.video_24h_count ?? 0) * 5)
}

function formatAccountNoteReport(
  a: Account,
  noteText: string,
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
): string {
  const netLabel = a.proxy?.server ? a.proxy.server.replace(/\/\/[^/@]+@/, "//***@") : tr("proxy_default")
  const quotaPct = a.quota?.found && a.quota.weekly_used_pct != null ? `, Quota: ${a.quota.weekly_used_pct}%` : ""
  const hasVid = a.video_7d_sec != null || a.video_7d_count != null || a.video_24h_count != null
  const v24 = hasVid
    ? `, Video 7d: ${accountVideo7dSec(a)}s (${a.video_7d_count ?? 0}), 24h: ${accountVideo24hSec(a)}s (${a.video_24h_count ?? 0})`
    : ""
  const rawNote = (a.note || "").trim()
  const lines = [
    `Account: ${a.label} (${a.id})`,
    `Network: ${netLabel}${quotaPct}${v24}`,
    `Note: ${noteText}`,
  ]
  if (rawNote && rawNote !== noteText) {
    lines.push(`Raw: ${rawNote}`)
  }
  return lines.join("\n")
}

interface PoolTabProps {
  accounts: Account[]
  stats: PoolStats
  mediaCount: number
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onRefresh: () => Promise<void> | void
  onOpenImportCookie: () => void
  onOpenGuidedLogin: (accountId?: string) => void
  onOpenAutoImport: () => void
  onOpenInvites: () => void
  onOpenAccountProxy: (account: Account) => void
  onConfirm: (cfg: ConfirmState) => void
  onPrompt: (cfg: TextPromptState) => void
}

export function getProxyStatusMeta(
  account: Account,
  tr: (key: TextKey) => string
): { label: string; tone: "muted" | "ok" | "bad" } | null {
  if (!account.proxy) return null
  const st = account.proxy_status
  if (!st?.checked_at) return { label: tr("proxy_untested"), tone: "muted" }
  if (st.proxy_reachable === true) return { label: tr("proxy_reachable"), tone: "ok" }
  if (st.proxy_reachable === false) return { label: tr("proxy_failed"), tone: "bad" }
  return { label: tr("proxy_unconfirmed"), tone: "muted" }
}

export function PoolTab({
  accounts,
  stats,
  mediaCount,
  lang,
  api,
  tr,
  onRefresh,
  onOpenImportCookie,
  onOpenGuidedLogin,
  onOpenAutoImport,
  onOpenInvites,
  onOpenAccountProxy,
  onConfirm,
  onPrompt,
}: PoolTabProps) {
  const [search, setSearch] = usePersistedState<string>(
    "muse2api_pool_search",
    "",
    (v): v is string => typeof v === "string"
  )
  const [statusFilter, setStatusFilter] = usePersistedState<string>(
    "muse2api_pool_status",
    "all",
    (v): v is string =>
      typeof v === "string" &&
      ["all", "ok", "bad", "cooldown", "near_video_limit", "disabled", "untested"].includes(v)
  )
  const [sortBy, setSortBy] = usePersistedState<string>(
    "muse2api_pool_sort",
    "default",
    (v): v is string =>
      typeof v === "string" && ["default", "video_7d_desc", "video_7d_asc"].includes(v)
  )
  const [videoLimit7dSec, setVideoLimit7dSec] = usePersistedState<number>(
    "muse2api_pool_video_limit_7d_sec",
    120,
    (v): v is number => typeof v === "number" && Number.isInteger(v) && v >= 10 && v <= 3600
  )
  const [videoLimitInput, setVideoLimitInput] = useState(String(videoLimit7dSec))
  useEffect(() => {
    setVideoLimitInput(String(videoLimit7dSec))
  }, [videoLimit7dSec])
  const videoWarn7dSec = Math.max(1, Math.round((videoLimit7dSec * 2) / 3))
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = usePersistedState<number>(
    "muse2api_pool_page_size",
    50,
    (v): v is number => typeof v === "number" && [20, 50, 100].includes(v)
  )
  const [keepaliveBusy, setKeepaliveBusy] = useState(false)
  const [quotaBusyId, setQuotaBusyId] = useState<string | null>(null)
  const [openBrowserBusyId, setOpenBrowserBusyId] = useState<string | null>(null)
  const [resetVmBusyId, setResetVmBusyId] = useState<string | null>(null)

  const hasFilter = Boolean(search.trim() || statusFilter !== "all" || sortBy !== "default")
  const nowSec = useMemo(() => Math.floor(Date.now() / 1000), [accounts])

  const videoCapacity = useMemo(() => {
    let eligible = 0
    let cooling = 0
    let availableSec = 0
    let used24hSec = 0
    let recovering24hSec = 0
    let nearLimitCount = 0
    for (const a of accounts) {
      used24hSec += accountVideo24hSec(a)
      if (!a.enabled || a.video_enabled === false) continue
      const usedSec = accountVideo7dSec(a)
      if (usedSec >= videoWarn7dSec) {
        nearLimitCount += 1
      }
      if (a.ok === false || a.essential_ok === false || (a.cookie_count ?? 1) <= 0) continue
      eligible += 1
      const coolingLeft = a.video_cooldown_left || 0
      const rec = Math.min(usedSec, Math.max(0, a.video_recovering_24h_sec ?? 0))
      const resetsIn24h = Boolean(a.video_cycle_reset_at && a.video_cycle_reset_at <= nowSec + 86400)
      if (coolingLeft > 0) {
        cooling += 1
        const inPostResetBuffer =
          coolingLeft <= 300 && usedSec === 0 && a.video_cooldown_reason === "7-day video limit reached"
        if ((resetsIn24h && coolingLeft <= 86400 + 300) || inPostResetBuffer) {
          recovering24hSec += videoLimit7dSec
        } else if (coolingLeft <= 86400 && rec > 0) {
          recovering24hSec += Math.max(0, videoLimit7dSec - (usedSec - rec))
        }
      } else {
        availableSec += Math.max(0, videoLimit7dSec - usedSec)
        if (rec > 0) {
          recovering24hSec += Math.min(rec, Math.max(0, videoLimit7dSec - (usedSec - rec)))
        }
      }
    }
    const maxSec = eligible * videoLimit7dSec
    const pct = maxSec > 0 ? Math.round((availableSec / maxSec) * 100) : 0
    return { eligible, cooling, availableSec, maxSec, used24hSec, recovering24hSec, nearLimitCount, pct }
  }, [accounts, videoLimit7dSec, videoWarn7dSec, nowSec])

  const activeVideoWarnSec = statusFilter === "near_video_limit" ? videoWarn7dSec : 0

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    const list = accounts.filter((a) => {
      if (statusFilter === "ok" && !(a.enabled && a.ok === true)) return false
      if (statusFilter === "bad" && !(a.enabled && a.ok === false)) return false
      if (statusFilter === "cooldown" && !(a.enabled && (a.video_cooldown_left || 0) > 0)) return false
      if (
        statusFilter === "near_video_limit" &&
        !(a.enabled && a.video_enabled !== false && accountVideo7dSec(a) >= activeVideoWarnSec)
      ) {
        return false
      }
      if (statusFilter === "disabled" && a.enabled) return false
      if (statusFilter === "untested" && !(a.enabled && a.ok !== true && a.ok !== false)) return false
      if (q) {
        const hay = `${a.label || ""} ${a.id || ""} ${a.proxy?.server || ""} ${a.note || ""} ${translateServerMessage(a.note, lang)}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    if (sortBy === "video_7d_desc") {
      list.sort(
        (a, b) =>
          accountVideo7dSec(b) - accountVideo7dSec(a) ||
          accountVideo24hSec(b) - accountVideo24hSec(a) ||
          (b.video_7d_count ?? 0) - (a.video_7d_count ?? 0)
      )
    } else if (sortBy === "video_7d_asc") {
      list.sort(
        (a, b) =>
          accountVideo7dSec(a) - accountVideo7dSec(b) ||
          accountVideo24hSec(a) - accountVideo24hSec(b) ||
          (a.video_7d_count ?? 0) - (b.video_7d_count ?? 0)
      )
    }
    return list
  }, [accounts, search, statusFilter, sortBy, activeVideoWarnSec, lang])

  const pages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const safePage = Math.min(page, pages)
  const slice = filtered.slice((safePage - 1) * pageSize, safePage * pageSize)

  const expiringAccounts = useMemo(
    () => accounts.filter((a) => a.enabled && a.expires_at && a.expires_at - nowSec < 12 * 3600),
    [accounts, nowSec]
  )
  const expiredCount = expiringAccounts.filter((a) => (a.expires_at || 0) <= nowSec).length
  const expiringNames =
    expiringAccounts
      .slice(0, 4)
      .map((a) => a.label)
      .join(", ") + (expiringAccounts.length > 4 ? ` (+${expiringAccounts.length - 4})` : "")

  const handleToggle = async (a: Account, enabled: boolean) => {
    try {
      await api(`/admin/accounts/${encodeURIComponent(a.id)}`, {
        method: "PATCH",
        body: { enabled },
      })
      toast.success(enabled ? tr("toast_enabled") : tr("toast_disabled"))
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const handleTest = async (a: Account) => {
    toast.info(tr("toast_testing_account"))
    try {
      const r = await api<{
        ok?: boolean
        message?: string
        quota_error?: string
        quota?: { weekly_used_pct?: number | null }
      }>(`/admin/accounts/${encodeURIComponent(a.id)}/test`, { method: "POST" })
      const base = translateServerMessage(r.message || "", lang)
      const qPart = r.quota_error
        ? `, ${translateServerMessage(r.quota_error, lang)}`
        : r.quota
          ? `, ${tr("quota_used", { pct: r.quota.weekly_used_pct ?? "?" })}`
          : ""
      if (r.ok && !r.quota_error) toast.success(`${base}${qPart}`)
      else toast.warning(`${base}${qPart}`)
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const handleKeepaliveOne = async (a: Account) => {
    toast.info(tr("toast_keepalive_one"))
    try {
      const r = await api<{ ok?: boolean; error?: string }>(
        `/admin/accounts/${encodeURIComponent(a.id)}/keepalive`,
        { method: "POST" }
      )
      if (r.ok) toast.success(tr("toast_updated"))
      else toast.error(translateServerMessage(r.error || "Error", lang))
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const handleKeepaliveAll = async () => {
    setKeepaliveBusy(true)
    toast.info(tr("toast_keepalive_all_start"))
    try {
      const r = await api<{ status?: string; refreshed_count?: number; skipped_count?: number }>(
        "/admin/accounts/keepalive?force=true",
        { method: "POST" }
      )
      if (r.status === "busy") {
        toast.warning(tr("toast_keepalive_busy"))
      } else {
        toast.success(
          tr("toast_keepalive_done", { ok: r.refreshed_count || 0, skip: r.skipped_count || 0 })
        )
      }
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setKeepaliveBusy(false)
    }
  }

  const handleQuota = async (a: Account) => {
    setQuotaBusyId(a.id)
    try {
      const q = await api<{
        found?: boolean
        plan?: string
        weekly_used_pct?: number
        weekly_reset?: string
        weekly_reset_at?: number
        extra_left?: string
      }>(`/admin/accounts/${encodeURIComponent(a.id)}/quota`, { method: "POST" })
      if (q.found) {
        const planText = translateServerMessage(q.plan || "", lang) || "Plan"
        const resetLabel = q.weekly_reset_at ? fmtShortDateTime(q.weekly_reset_at) : translateServerMessage(q.weekly_reset || "", lang)
        const resetPart = resetLabel ? `, ${tr("quota_reset", { t: resetLabel })}` : ""
        const extraText = q.extra_left ? translateServerMessage(q.extra_left, lang) : ""
        const extra = extraText ? `, +${extraText}` : ""
        toast.success(`${planText}, ${tr("quota_used", { pct: q.weekly_used_pct ?? "?" })}${resetPart}${extra}`)
      } else {
        toast.warning(tr("quota_unchecked"))
      }
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setQuotaBusyId(null)
    }
  }

  const handleOpenBrowser = async (a: Account) => {
    setOpenBrowserBusyId(a.id)
    const desktop = isDesktopApp()
    const popup = desktop ? null : window.open("about:blank", "_blank")
    try {
      const r = await api<{ login_url: string }>(
        `/admin/accounts/${encodeURIComponent(a.id)}/open-browser`,
        { method: "POST", body: {} }
      )
      const fullUrl = window.location.origin + r.login_url
      if (desktop) {
        const opened = (await openDesktopUrl(fullUrl)) || Boolean(window.open(fullUrl, "_blank", "noopener"))
        if (opened) toast.success(tr("toast_browser_opened", { name: a.label }))
        else toast.warning(tr("toast_browser_popup_blocked"))
      } else if (popup) {
        popup.opener = null
        popup.location.href = fullUrl
        toast.success(tr("toast_browser_opened", { name: a.label }))
      } else {
        const opened = window.open(fullUrl, "_blank", "noopener")
        if (opened) toast.success(tr("toast_browser_opened", { name: a.label }))
        else toast.warning(tr("toast_browser_popup_blocked"))
      }
    } catch (err) {
      if (popup && !popup.closed) popup.close()
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setOpenBrowserBusyId(null)
    }
  }

  const handleClearCooldown = async (a: Account) => {
    try {
      await api(`/admin/accounts/${encodeURIComponent(a.id)}/clear-cooldown`, { method: "POST" })
      toast.success(tr("toast_cooldown_cleared"))
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const handleToggleVideo = async (a: Account) => {
    const next = a.video_enabled === false
    try {
      await api(`/admin/accounts/${encodeURIComponent(a.id)}`, {
        method: "PATCH",
        body: { video_enabled: next },
      })
      toast.success(tr(next ? "toast_video_enabled" : "toast_video_disabled"))
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const handleResetVm = async (a: Account) => {
    setResetVmBusyId(a.id)
    toast.info(tr("toast_resetting_vm", { name: a.label }))
    try {
      const r = await api<{ ok?: boolean; new_vm_id?: string }>(
        `/admin/accounts/${encodeURIComponent(a.id)}/reset-vm`,
        { method: "POST", body: {} }
      )
      toast.success(tr("toast_reset_vm_ok", { id: (r.new_vm_id || "").slice(0, 8) || "OK" }))
      await onRefresh()
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
      await onRefresh()
    } finally {
      setResetVmBusyId(null)
    }
  }

  const renderExpiry = (a: Account) => {
    const ts = a.expires_at
    if (!ts) {
      return <Badge variant="secondary">{tr("expiry_unknown")}</Badge>
    }
    const left = ts - nowSec
    const days = left / 86400
    const badgeVariant =
      left <= 0 ? "destructive" : days < 1 ? "destructive" : days < 1.5 && !a.one_tap_ready ? "warning" : "success"
    const label =
      left <= 0
        ? tr("expiry_expired")
        : days >= 1
          ? tr("expiry_days_left", { n: days >= 10 ? Math.round(days) : days.toFixed(1) })
          : tr("expiry_hours_left", { n: Math.max(1, Math.floor(left / 3600)) })

    const tipLines = [`VM: ${fmtTime(ts)}`]
    if (a.sess_expires_at) tipLines.push(`hatch_sess: ${fmtTime(a.sess_expires_at)}`)
    if (a.onetap_expires_at) tipLines.push(`One-Tap: ${fmtTime(a.onetap_expires_at)}`)
    else if (a.one_tap_ready) tipLines.push("One-Tap: OK")

    const sessDays = a.sess_expires_at ? Math.max(0, Math.round((a.sess_expires_at - nowSec) / 86400)) : null

    return (
      <div className="space-y-1">
        <Tooltip>
          <TooltipTrigger asChild>
            <Badge variant={badgeVariant} className="cursor-default">
              {label}
            </Badge>
          </TooltipTrigger>
          <TooltipContent>{tipLines.join("\n")}</TooltipContent>
        </Tooltip>
        {sessDays !== null && (
          <div className="flex items-center gap-1.5 font-mono text-[10px] text-muted-foreground">
            <span>{tr("expiry_session", { n: sessDays })}</span>
            {a.one_tap_ready && (
              <span className="text-emerald-600 dark:text-emerald-400">{tr("expiry_onetap")}</span>
            )}
          </div>
        )}
      </div>
    )
  }

  const renderQuota = (a: Account) => {
    const q = a.quota
    const hasVideoStats = a.video_7d_sec != null || a.video_7d_count != null || a.video_24h_count != null
    const vCount = a.video_24h_count ?? 0
    const v7Count = a.video_7d_count ?? 0
    const v24Sec = accountVideo24hSec(a)
    const v7Sec = accountVideo7dSec(a)
    const remSec = Math.max(0, videoLimit7dSec - v7Sec)
    const rec24Sec = Math.max(0, a.video_recovering_24h_sec ?? 0)
    const vCls =
      v7Sec >= videoLimit7dSec || vCount >= 30
        ? "text-red-500 font-medium"
        : v7Sec >= videoWarn7dSec || vCount >= 20
          ? "text-amber-600 dark:text-amber-400 font-medium"
          : "text-muted-foreground"

    const vTipLines = [
      tr("quota_video_tip_7d", { s: v7Sec, limit: videoLimit7dSec, w: v7Count, rem: remSec }),
      tr("quota_video_tip_24h", { s: v24Sec, n: vCount }),
    ]
    if (a.video_cycle_reset_at) {
      vTipLines.push(tr("quota_reset", { t: fmtTime(a.video_cycle_reset_at) }))
    }
    if (rec24Sec > 0) {
      vTipLines.push(tr("quota_video_tip_recover", { s: rec24Sec }))
    }

    const vLine = hasVideoStats ? (
      <Tooltip>
        <TooltipTrigger asChild>
          <div className={`font-mono text-[10px] whitespace-nowrap cursor-default ${vCls}`}>
            {tr("quota_video_sec", { s: v7Sec, limit: videoLimit7dSec, w: v7Count })}
          </div>
        </TooltipTrigger>
        <TooltipContent>{vTipLines.join("\n")}</TooltipContent>
      </Tooltip>
    ) : null

    if (!q || !q.found) {
      return (
        <div className="space-y-1">
          <Badge variant="secondary">{tr("quota_unchecked")}</Badge>
          {vLine}
        </div>
      )
    }

    const pct = q.weekly_used_pct ?? null
    const variant = pct == null ? "info" : pct < 50 ? "success" : pct < 80 ? "warning" : "destructive"
    const planRaw = translateServerMessage(q.plan || "", lang)
    const plan = planRaw.replace(/\s*plan\s*$/i, "").trim() || "Plan"
    const label = pct != null ? `${plan} ${pct}%` : plan
    const extraLeft = q.extra_left ? translateServerMessage(q.extra_left, lang) : ""

    const resetShort = q.weekly_reset_at ? fmtShortDateTime(q.weekly_reset_at) : translateServerMessage(q.weekly_reset || "", lang)
    const resetFull = q.weekly_reset_at ? fmtTime(q.weekly_reset_at) : translateServerMessage(q.weekly_reset || "", lang)

    const tipLines = [`${planRaw || plan}`]
    if (pct != null) tipLines.push(tr("quota_used", { pct }))
    if (resetFull) tipLines.push(tr("quota_reset", { t: resetFull }))
    if (extraLeft) tipLines.push(`Extra: ${extraLeft}`)
    if (q.checked_at) tipLines.push(fmtTime(q.checked_at))

    return (
      <div className="space-y-1">
        <Tooltip>
          <TooltipTrigger asChild>
            <Badge variant={variant} className="cursor-default">
              {label}
            </Badge>
          </TooltipTrigger>
          <TooltipContent>{tipLines.join("\n")}</TooltipContent>
        </Tooltip>
        {resetShort && (
          <div className="font-mono text-[10px] text-muted-foreground whitespace-nowrap" title={resetFull}>
            {tr("quota_reset", { t: resetShort })}
          </div>
        )}
        {extraLeft && (
          <div className="font-mono text-[10px] text-muted-foreground">+{extraLeft}</div>
        )}
        {vLine}
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {expiringAccounts.length > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-700 dark:text-amber-300">
          <div className="flex items-center gap-2">
            <AlertTriangle className="size-4 shrink-0" />
            <span>
              {expiredCount > 0
                ? tr("exp_warn_expired", { dead: expiredCount, names: expiringNames })
                : tr("exp_warn_soon", { names: expiringNames })}
            </span>
          </div>
          <Button type="button" variant="outline" size="xs" onClick={() => onOpenGuidedLogin()}>
            {tr("btn_relogin")}
          </Button>
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <StatCard label={tr("stat_total")} value={stats.total ?? accounts.length} icon={Users} tone="info" />
        <StatCard label={tr("stat_ok")} value={stats.healthy ?? 0} icon={CheckCircle2} tone="success" />
        <StatCard label={tr("stat_bad")} value={stats.error ?? 0} icon={XCircle} tone="danger" />
        <StatCard label={tr("stat_disabled")} value={stats.disabled ?? 0} icon={PauseCircle} tone="warning" />
        <StatCard label={tr("stat_media")} value={mediaCount} icon={ImageIcon} tone="purple" />
      </div>

      <div
        data-testid="pool-video-capacity"
        className="rounded-xl border bg-card px-4 py-3 shadow-xs space-y-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <Video className="size-4 text-muted-foreground shrink-0" />
            <span className="text-xs font-medium text-foreground">{tr("pool_cap_title")}</span>
            <InfoHint text={tr("pool_cap_hint", { limit: videoLimit7dSec })} />
            <span
              data-testid="pool-capacity-sec"
              className="font-mono text-sm font-semibold tabular-nums text-foreground"
            >
              {`~${videoCapacity.availableSec.toLocaleString()}s / ${videoCapacity.maxSec.toLocaleString()}s`}
            </span>
            <Badge
              variant={
                videoCapacity.maxSec === 0
                  ? "secondary"
                  : videoCapacity.pct <= 20
                    ? "destructive"
                    : videoCapacity.pct <= 45
                      ? "warning"
                      : "success"
              }
              className="font-mono text-[10px] tabular-nums"
            >
              {`${videoCapacity.pct}%`}
            </Badge>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span className="text-muted-foreground font-mono text-[11px] tabular-nums">
              {videoCapacity.cooling > 0
                ? tr("pool_cap_accounts_cool", { n: videoCapacity.eligible, c: videoCapacity.cooling })
                : tr("pool_cap_accounts", { n: videoCapacity.eligible })}
            </span>

            {videoCapacity.used24hSec > 0 && (
              <Badge
                variant="secondary"
                data-testid="pool-capacity-used-24h"
                className="font-mono text-[10px] tabular-nums font-normal"
              >
                {tr("pool_cap_used_24h", { s: videoCapacity.used24hSec.toLocaleString() })}
              </Badge>
            )}

            {videoCapacity.recovering24hSec > 0 && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Badge
                    variant="outline"
                    data-testid="pool-capacity-recovering"
                    className="font-mono text-[10px] tabular-nums border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 cursor-default"
                  >
                    {tr("pool_cap_recover_24h", { s: videoCapacity.recovering24hSec.toLocaleString() })}
                  </Badge>
                </TooltipTrigger>
                <TooltipContent>{tr("pool_cap_recover_hint")}</TooltipContent>
              </Tooltip>
            )}

            <div className="flex items-center gap-1 rounded-md border bg-background px-2 h-7 text-xs">
              <span className="text-muted-foreground whitespace-nowrap text-[11px]">
                {tr("pool_video_limit_label")}
              </span>
              <Input
                type="number"
                min={10}
                max={3600}
                value={videoLimitInput}
                onChange={(e) => {
                  const raw = e.target.value
                  setVideoLimitInput(raw)
                  const n = Number(raw)
                  if (Number.isInteger(n) && n >= 10 && n <= 3600) {
                    setVideoLimit7dSec(n)
                    setPage(1)
                  }
                }}
                onBlur={() => {
                  const raw = videoLimitInput.trim()
                  const parsed = Number(raw)
                  const n =
                    raw !== "" && Number.isFinite(parsed)
                      ? Math.max(10, Math.min(3600, Math.round(parsed)))
                      : 120
                  setVideoLimit7dSec(n)
                  setVideoLimitInput(String(n))
                }}
                aria-label={tr("pool_video_limit_label")}
                data-testid="pool-video-limit-input"
                className="h-5 w-14 border-0 bg-transparent px-1 text-center font-mono text-xs tabular-nums shadow-none focus-visible:ring-0"
              />
              <span className="font-mono text-[11px] text-muted-foreground">s</span>
            </div>
          </div>
        </div>

        <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
          <div
            className={`h-full rounded-full transition-all duration-300 ${
              videoCapacity.pct <= 20
                ? "bg-red-500"
                : videoCapacity.pct <= 45
                  ? "bg-amber-500"
                  : "bg-emerald-500"
            }`}
            style={{ width: `${Math.min(100, Math.max(0, videoCapacity.pct))}%` }}
          />
        </div>
      </div>

      <div className="rounded-xl border bg-card shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b px-4 py-3">
          <div className="flex items-center gap-2">
            <Badge variant="success" className="font-normal">
              <span className="size-1.5 rounded-full bg-emerald-500" />
              {tr("auto_keepalive")}
            </Badge>
            <InfoHint text={tr("auto_keepalive_hint")} />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Button type="button" size="sm" onClick={() => onOpenGuidedLogin()} data-testid="btn-guided-login">
              <LogIn className="size-3.5" />
              {tr("btn_login_muse")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onOpenAutoImport}>
              <Sparkles className="size-3.5" />
              {tr("btn_auto_import")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onOpenImportCookie}>
              <Upload className="size-3.5" />
              {tr("btn_import_cookie")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onOpenInvites} data-testid="btn-invites">
              <Gift className="size-3.5" />
              {tr("btn_invites")}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={keepaliveBusy}
              onClick={() => void handleKeepaliveAll()}
            >
              <Zap className="size-3.5" />
              {keepaliveBusy ? tr("btn_keepalive_busy") : tr("btn_keepalive_all")}
            </Button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 border-b bg-muted/20 px-4 py-2.5">
          <div className="relative flex-1 max-w-xs min-w-[200px]">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(e) => {
                setSearch(e.target.value)
                setPage(1)
              }}
              placeholder={tr("search_accounts")}
              className="h-8 pl-8 text-xs bg-background"
            />
          </div>

          <Select
            value={statusFilter}
            onValueChange={(v) => {
              setStatusFilter(v)
              setPage(1)
            }}
          >
            <SelectTrigger size="sm" className="w-auto min-w-[156px] bg-background" data-testid="pool-status-filter">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{tr("filter_status_all")}</SelectItem>
              <SelectItem value="ok">{tr("status_ok")}</SelectItem>
              <SelectItem value="bad">{tr("status_bad")}</SelectItem>
              <SelectItem value="cooldown">{tr("status_cooldown")}</SelectItem>
              <SelectItem value="near_video_limit">{tr("filter_near_video_limit")}</SelectItem>
              <SelectItem value="disabled">{tr("status_disabled")}</SelectItem>
              <SelectItem value="untested">{tr("status_untested")}</SelectItem>
            </SelectContent>
          </Select>

          <Select
            value={sortBy}
            onValueChange={(v) => {
              setSortBy(v)
              setPage(1)
            }}
          >
            <SelectTrigger size="sm" className="w-auto min-w-[152px] bg-background" data-testid="pool-sort-select">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="default">{tr("pool_sort_default")}</SelectItem>
              <SelectItem value="video_7d_desc">{tr("pool_sort_video_7d_desc")}</SelectItem>
              <SelectItem value="video_7d_asc">{tr("pool_sort_video_7d_asc")}</SelectItem>
            </SelectContent>
          </Select>

          {videoCapacity.nearLimitCount > 0 && (
            <Button
              type="button"
              size="xs"
              variant={statusFilter === "near_video_limit" ? "default" : "outline"}
              data-testid="pool-near-video-pill"
              className={
                statusFilter === "near_video_limit"
                  ? "h-8"
                  : "h-8 border-amber-500/40 bg-amber-500/10 text-amber-700 hover:bg-amber-500/20 dark:text-amber-300"
              }
              onClick={() => {
                setStatusFilter((prev) => (prev === "near_video_limit" ? "all" : "near_video_limit"))
                setPage(1)
              }}
            >
              <AlertTriangle className="size-3" />
              <span>{tr("pool_near_video_pill", { n: videoCapacity.nearLimitCount })}</span>
            </Button>
          )}

          {hasFilter && (
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => {
                setSearch("")
                setStatusFilter("all")
                setSortBy("default")
                setPage(1)
              }}
            >
              <RotateCcw className="size-3" />
              {tr("btn_reset")}
            </Button>
          )}
        </div>

        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{tr("col_account")}</TableHead>
              <TableHead>{tr("col_status")}</TableHead>
              <TableHead>{tr("col_expiry")}</TableHead>
              <TableHead>{tr("col_quota")}</TableHead>
              <TableHead>{tr("col_enabled")}</TableHead>
              <TableHead>{tr("col_cookie")}</TableHead>
              <TableHead>{tr("col_note")}</TableHead>
              <TableHead className="text-right">{tr("col_actions")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody data-testid="pool-tbody">
            {!accounts.length ? (
              <TableRow>
                <TableCell colSpan={8} className="py-12 text-center text-muted-foreground">
                  {tr("empty_accounts")}
                </TableCell>
              </TableRow>
            ) : !slice.length ? (
              <TableRow>
                <TableCell colSpan={8} className="py-12 text-center text-muted-foreground">
                  {tr("empty_filtered")}
                </TableCell>
              </TableRow>
            ) : (
              slice.map((a) => {
                const pxMeta = getProxyStatusMeta(a, tr)
                const noteText = translateServerMessage(a.note, lang)
                return (
                  <TableRow key={a.id} data-account-id={a.id}>
                    <TableCell className="min-w-[165px]">
                      <div className="font-medium text-foreground leading-tight">{a.label}</div>
                      <div className="font-mono text-[11px] text-muted-foreground mt-0.5">{a.id}</div>
                      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                        <span className="font-mono truncate max-w-[155px]" title={a.proxy?.server || tr("proxy_default")}>
                          {a.proxy?.server || tr("proxy_default")}
                        </span>
                        {pxMeta && (
                          <span
                            title={a.proxy_status?.checked_at ? fmtTime(a.proxy_status.checked_at) : ""}
                            className={
                              pxMeta.tone === "ok"
                                ? "text-emerald-600 dark:text-emerald-400 shrink-0"
                                : pxMeta.tone === "bad"
                                  ? "text-red-500 shrink-0"
                                  : "text-muted-foreground shrink-0"
                            }
                          >
                            ({pxMeta.label})
                          </span>
                        )}
                      </div>
                    </TableCell>

                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1">
                        {!a.enabled ? (
                          <Badge variant="secondary">{tr("status_disabled")}</Badge>
                        ) : a.ok === true ? (
                          <Badge variant="success">{tr("status_ok")}</Badge>
                        ) : a.ok === false ? (
                          <Badge variant="destructive">{tr("status_bad")}</Badge>
                        ) : (
                          <Badge variant="warning">{tr("status_untested")}</Badge>
                        )}

                        {a.enabled && (a.video_cooldown_left || 0) > 0 && (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Badge variant="warning" className="cursor-default">
                                {`${tr("status_cooldown")} ${fmtCooldownLeft(a.video_cooldown_left)}`}
                              </Badge>
                            </TooltipTrigger>
                            <TooltipContent>
                              {[
                                a.video_cooldown_until ? fmtTime(a.video_cooldown_until) : "",
                                translateServerMessage(a.video_cooldown_reason, lang),
                              ]
                                .filter(Boolean)
                                .join("\n")}
                            </TooltipContent>
                          </Tooltip>
                        )}

                        {a.enabled &&
                          a.video_enabled !== false &&
                          (a.video_cooldown_left || 0) <= 0 &&
                          accountVideo7dSec(a) >= videoWarn7dSec && (
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <Badge
                                  variant={accountVideo7dSec(a) >= videoLimit7dSec ? "destructive" : "warning"}
                                  className="cursor-default"
                                  data-testid="badge-video-near-limit"
                                >
                                  {tr("status_video_near_limit", {
                                    s: accountVideo7dSec(a),
                                    limit: videoLimit7dSec,
                                  })}
                                </Badge>
                              </TooltipTrigger>
                              <TooltipContent>
                                {tr("status_video_near_limit_tip", {
                                  s: accountVideo7dSec(a),
                                  limit: videoLimit7dSec,
                                  w: a.video_7d_count ?? 0,
                                  rem: Math.max(0, videoLimit7dSec - accountVideo7dSec(a)),
                                })}
                              </TooltipContent>
                            </Tooltip>
                          )}

                        {a.enabled && a.video_enabled === false && (
                          <Badge variant="secondary" className="cursor-default">
                            {tr("status_video_off")}
                          </Badge>
                        )}

                        {a.essential_ok === false && (
                          <Badge variant="destructive">{tr("status_missing_core")}</Badge>
                        )}
                      </div>
                    </TableCell>

                    <TableCell>{renderExpiry(a)}</TableCell>

                    <TableCell>{renderQuota(a)}</TableCell>

                    <TableCell>
                      <Switch
                        checked={a.enabled}
                        onCheckedChange={(checked) => void handleToggle(a, checked)}
                        aria-label={a.label}
                      />
                    </TableCell>

                    <TableCell>
                      <div className="font-mono tabular-nums">{a.cookie_count}</div>
                      <div
                        className="text-[10px] text-muted-foreground mt-0.5 whitespace-nowrap"
                        title={a.last_used ? fmtTime(a.last_used) : ""}
                      >
                        {fmtAgo(a.last_used, lang)}
                      </div>
                    </TableCell>

                    <TableCell
                      data-col="note"
                      className="max-w-[240px] whitespace-normal break-words text-[11px] text-muted-foreground"
                      title={noteText}
                    >
                      {noteText ? (
                        <div className="flex items-start gap-1">
                          <span className="line-clamp-3 flex-1 min-w-0">{noteText}</span>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-xs"
                            className="shrink-0 text-muted-foreground hover:text-foreground"
                            data-testid="btn-copy-account-note"
                            onClick={async () => {
                              try {
                                await copyToClipboard(formatAccountNoteReport(a, noteText, tr))
                                toast.success(tr("toast_note_copied"))
                              } catch {
                                toast.error("Copy failed")
                              }
                            }}
                            title={tr("btn_copy_note")}
                            aria-label={tr("btn_copy_note")}
                          >
                            <Copy className="size-3" />
                          </Button>
                        </div>
                      ) : null}
                    </TableCell>

                    <TableCell className="text-right">
                      <div className="inline-flex items-center justify-end gap-1">
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={() => void handleTest(a)}
                          title={tr("btn_test")}
                        >
                          <Play className="size-3" />
                          <span className="hidden 2xl:inline">{tr("btn_test")}</span>
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={() => void handleKeepaliveOne(a)}
                          title={tr("btn_keepalive")}
                        >
                          <Zap className="size-3" />
                          <span className="hidden 2xl:inline">{tr("btn_keepalive")}</span>
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          disabled={quotaBusyId === a.id}
                          onClick={() => void handleQuota(a)}
                          title={tr("btn_quota")}
                        >
                          <BarChart3 className="size-3" />
                          <span className="hidden 2xl:inline">{tr("btn_quota")}</span>
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          disabled={openBrowserBusyId === a.id}
                          onClick={() => void handleOpenBrowser(a)}
                          title={tr("btn_open_browser")}
                          data-testid="btn-open-browser"
                        >
                          <Globe className="size-3" />
                          <span className="hidden 2xl:inline">{tr("btn_open_browser")}</span>
                        </Button>

                        <DropdownMenu>
                          <DropdownMenuTrigger asChild>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-xs"
                              aria-label={tr("col_actions")}
                              data-testid="row-more-trigger"
                            >
                              <MoreHorizontal className="size-3.5" />
                            </Button>
                          </DropdownMenuTrigger>
                          <DropdownMenuContent align="end">
                            <DropdownMenuItem onSelect={() => onOpenAccountProxy(a)}>
                              <Shield />
                              <span>{tr("btn_proxy")}</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                              onSelect={() =>
                                onPrompt({
                                  title: tr("dlg_rename_title"),
                                  label: tr("label_new_name"),
                                  initialValue: a.label,
                                  submitLabel: tr("btn_save"),
                                  cancelLabel: tr("btn_cancel"),
                                  onSubmit: async (label) => {
                                    await api(`/admin/accounts/${encodeURIComponent(a.id)}`, {
                                      method: "PATCH",
                                      body: { label },
                                    })
                                    toast.success(tr("toast_updated"))
                                    await onRefresh()
                                  },
                                })
                              }
                            >
                              <Pencil />
                              <span>{tr("btn_rename")}</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                              onSelect={() =>
                                onPrompt({
                                  title: tr("dlg_update_cookie_title"),
                                  label: tr("label_cookie_text"),
                                  multiline: true,
                                  placeholder: "hatch_sess=...; hatch_vml=...",
                                  submitLabel: tr("btn_save"),
                                  cancelLabel: tr("btn_cancel"),
                                  onSubmit: async (cookie_header) => {
                                    await api(`/admin/accounts/${encodeURIComponent(a.id)}/cookies`, {
                                      method: "POST",
                                      body: { cookie_header },
                                    })
                                    toast.success(tr("toast_updated"))
                                    await onRefresh()
                                  },
                                })
                              }
                            >
                              <Cookie />
                              <span>{tr("btn_update_cookie")}</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                              disabled={resetVmBusyId === a.id}
                              onSelect={() =>
                                onConfirm({
                                  title: tr("btn_reset_vm"),
                                  message: tr("confirm_reset_vm", { name: a.label }),
                                  confirmLabel: tr("btn_reset_vm"),
                                  cancelLabel: tr("btn_cancel"),
                                  destructive: true,
                                  onConfirm: () => handleResetVm(a),
                                })
                              }
                            >
                              <RefreshCw />
                              <span>{tr("btn_reset_vm")}</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem onSelect={() => void handleToggleVideo(a)}>
                              {a.video_enabled === false ? <Video /> : <VideoOff />}
                              <span>{tr(a.video_enabled === false ? "btn_enable_video" : "btn_disable_video")}</span>
                            </DropdownMenuItem>
                            {(a.video_cooldown_left || 0) > 0 && (
                              <DropdownMenuItem onSelect={() => void handleClearCooldown(a)}>
                                <RotateCcw />
                                <span>{tr("btn_clear_cooldown")}</span>
                              </DropdownMenuItem>
                            )}
                            <DropdownMenuSeparator />
                            <DropdownMenuItem
                              variant="destructive"
                              onSelect={() =>
                                onConfirm({
                                  title: tr("confirm_title"),
                                  message: tr("confirm_delete_account", { name: a.label }),
                                  confirmLabel: tr("btn_delete"),
                                  cancelLabel: tr("btn_cancel"),
                                  destructive: true,
                                  onConfirm: async () => {
                                    await api(`/admin/accounts/${encodeURIComponent(a.id)}`, {
                                      method: "DELETE",
                                    })
                                    toast.success(tr("toast_deleted"))
                                    await onRefresh()
                                  },
                                })
                              }
                            >
                              <Trash2 />
                              <span>{tr("btn_delete")}</span>
                            </DropdownMenuItem>
                          </DropdownMenuContent>
                        </DropdownMenu>
                      </div>
                    </TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>

        {(accounts.length > 20 || hasFilter) && (
          <div className="border-t px-4 py-2.5">
            <PaginationBar
              total={filtered.length}
              allTotal={accounts.length}
              hasFilter={hasFilter}
              page={safePage}
              pageSize={pageSize}
              pageSizes={[50, 100, 200]}
              onPageChange={setPage}
              onPageSizeChange={(s) => {
                setPageSize(s)
                setPage(1)
              }}
              formatTotal={(shown, total, f) =>
                f ? tr("pager_filtered", { shown, total }) : tr("pager_total", { total })
              }
              formatPerPage={(n) => tr("per_page", { n })}
            />
          </div>
        )}
      </div>
    </div>
  )
}

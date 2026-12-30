import { useEffect, useMemo, useState } from "react"
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Clock,
  Cookie,
  Copy,
  Gift,
  Globe,
  KeyRound,
  ListChecks,
  LogIn,
  MoreHorizontal,
  PauseCircle,
  Pencil,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Shield,
  SlidersHorizontal,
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
import { Checkbox } from "@/components/ui/checkbox"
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
import type { Account, Lang, PoolStats, ProxyPoolEntry } from "@/lib/types"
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

function isRoutineHealthyNote(raw: string | null | undefined): boolean {
  const s = (raw || "").trim()
  if (!s) return true
  if (/(?:disabled|fail|error|warn|expired|blocked|missing|limit|quota|\u5931\u8d25|\u5f02\u5e38)/i.test(s)) {
    return false
  }
  return (
    /^Session valid\b/i.test(s) ||
    /^Muse session verified\b/i.test(s) ||
    /^Proxy egress and Muse session verified\b/i.test(s) ||
    /^Video cooldown cleared$/i.test(s) ||
    /^VM reset\b/i.test(s) ||
    /^(?:\u4f1a\u8bdd\u6709\u6548|\u4f1a\u8bdd\u6b63\u5e38|Muse \u4f1a\u8bdd\u68c0\u67e5\u901a\u8fc7)/.test(s)
  )
}

interface PoolTabProps {
  accounts: Account[]
  proxies?: ProxyPoolEntry[]
  stats: PoolStats
  keepaliveIntervalMin?: number
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onRefresh: () => Promise<void> | void
  onOpenImportCookie: () => void
  onOpenGuidedLogin: (accountId?: string) => void
  onOpenAutoImport: () => void
  onOpenInvites: () => void
  onOpenAccountProxy: (account: Account) => void
  onOpenProxies?: () => void
  onViewAccountTasks?: (accountQuery: string) => void
  onConfirm: (cfg: ConfirmState) => void
  onPrompt: (cfg: TextPromptState) => void
}

function accountBlockLabel(
  reason: string | null | undefined,
  tr: (key: TextKey) => string
): string {
  switch (String(reason || "").trim()) {
    case "checkpoint":
      return tr("status_block_checkpoint")
    case "banned":
      return tr("status_block_banned")
    case "age_verification":
      return tr("status_block_age_verification")
    case "vm_disabled":
      return tr("status_block_vm_disabled")
    case "waitlist":
      return tr("status_block_waitlist")
    case "reactivation":
      return tr("status_block_reactivation")
    case "session_expired":
      return tr("status_block_session_expired")
    default:
      return tr("status_bad")
  }
}

export function getProxyStatusMeta(
  account: Account,
  tr: (key: TextKey) => string,
  matchedProxy?: ProxyPoolEntry
): { label: string; tone: "bad"; checkedAt?: number | null } | null {
  if (!account.proxy) return null
  const accSt = account.proxy_status
  const accAt = Number(accSt?.checked_at || 0)
  const poolSt = matchedProxy?.status
  const poolAt = Number(poolSt?.checked_at || 0)

  if (matchedProxy) {
    if (matchedProxy.kind === "wireguard" && matchedProxy.enabled !== false && matchedProxy.running === false) {
      return { label: tr("proxy_failed"), tone: "bad", checkedAt: poolAt || null }
    }
    if (matchedProxy.enabled === false && poolSt?.auto_disabled === true) {
      return { label: tr("proxy_failed"), tone: "bad", checkedAt: poolAt || null }
    }
    const poolBad = poolSt?.ok === false || poolSt?.quality_ok === false
    const poolGood = poolSt?.ok === true && poolSt?.quality_ok !== false
    if (poolBad && (poolAt >= accAt || accSt?.proxy_reachable !== true)) {
      return { label: tr("proxy_failed"), tone: "bad", checkedAt: poolAt || null }
    }
    if (accAt > 0 && accSt?.proxy_reachable === false) {
      if (poolGood && poolAt > accAt) return null
      return { label: tr("proxy_failed"), tone: "bad", checkedAt: accAt }
    }
    return null
  }

  if (accAt > 0 && accSt?.proxy_reachable === false) {
    return { label: tr("proxy_failed"), tone: "bad", checkedAt: accAt }
  }
  return null
}

export function PoolTab({
  accounts,
  proxies = [],
  stats,
  keepaliveIntervalMin = 15,
  lang,
  api,
  tr,
  onRefresh,
  onOpenImportCookie,
  onOpenGuidedLogin,
  onOpenAutoImport,
  onOpenInvites,
  onOpenAccountProxy,
  onOpenProxies,
  onViewAccountTasks,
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
    (v): v is number => typeof v === "number" && [50, 100, 200].includes(v)
  )
  const [capEditOpen, setCapEditOpen] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [bulkBusy, setBulkBusy] = useState(false)
  const [keepaliveBusy, setKeepaliveBusy] = useState(false)
  const [quotaBusyId, setQuotaBusyId] = useState<string | null>(null)
  const [openBrowserBusyId, setOpenBrowserBusyId] = useState<string | null>(null)
  const [resetVmBusyId, setResetVmBusyId] = useState<string | null>(null)

  const hasFilter = Boolean(search.trim() || statusFilter !== "all" || sortBy !== "default")
  const isNarrowFiltered = Boolean(search.trim() || statusFilter !== "all")
  const nowSec = useMemo(() => Math.floor(Date.now() / 1000), [accounts])

  const proxyByServer = useMemo(() => {
    const map = new Map<string, ProxyPoolEntry>()
    for (const p of proxies) {
      if (p.server) map.set(p.server, p)
    }
    return map
  }, [proxies])

  const autoDisabledProxies = useMemo(
    () => proxies.filter((p) => p.enabled === false && p.status?.auto_disabled === true),
    [proxies]
  )

  const directEnabledAccounts = useMemo(
    () => accounts.filter((a) => a.enabled !== false && !a.proxy?.server),
    [accounts]
  )

  const videoCapacity = useMemo(() => {
    let eligible = 0
    let cooling = 0
    let availableSec = 0
    let used24hSec = 0
    let recovering24hSec = 0
    let nearLimitCount = 0
    let nextSlotAt: number | null = null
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
        const candTs = a.video_cooldown_until || a.video_cycle_reset_at || a.video_next_slot_at || (nowSec + coolingLeft)
        if (candTs > nowSec && (nextSlotAt === null || candTs < nextSlotAt)) {
          nextSlotAt = candTs
        }
      } else {
        availableSec += Math.max(0, videoLimit7dSec - usedSec)
        if (rec > 0) {
          recovering24hSec += Math.min(rec, Math.max(0, videoLimit7dSec - (usedSec - rec)))
        }
        if (usedSec >= videoLimit7dSec) {
          const candTs = a.video_cycle_reset_at || a.video_next_slot_at || null
          if (candTs && candTs > nowSec && (nextSlotAt === null || candTs < nextSlotAt)) {
            nextSlotAt = candTs
          }
        }
      }
    }
    const readyVideo = Math.max(0, eligible - cooling)
    const maxSec = eligible * videoLimit7dSec
    const pct = maxSec > 0 ? Math.round((availableSec / maxSec) * 100) : 0
    return {
      eligible,
      readyVideo,
      cooling,
      availableSec,
      maxSec,
      used24hSec,
      recovering24hSec,
      nearLimitCount,
      nextSlotAt,
      pct,
    }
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
        const blockTxt = a.ok === false && a.block_reason ? `${a.block_reason} ${accountBlockLabel(a.block_reason, tr)}` : ""
        const matchedPx = a.proxy?.server ? proxyByServer.get(a.proxy.server) : undefined
        const pxTxt = matchedPx ? `${matchedPx.name} ${matchedPx.status?.country || ""}` : ""
        const hay = `${a.label || ""} ${a.id || ""} ${a.proxy?.server || ""} ${pxTxt} ${a.note || ""} ${blockTxt} ${translateServerMessage(a.note, lang)}`.toLowerCase()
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
  }, [accounts, search, statusFilter, sortBy, activeVideoWarnSec, lang, proxyByServer, tr])

  const pages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const safePage = Math.min(page, pages)
  const slice = filtered.slice((safePage - 1) * pageSize, safePage * pageSize)

  const validSelected = useMemo(() => {
    const existing = new Set(accounts.map((a) => a.id))
    const out = new Set<string>()
    for (const id of selectedIds) {
      if (existing.has(id)) out.add(id)
    }
    return out
  }, [accounts, selectedIds])

  const allSliceSelected = slice.length > 0 && slice.every((a) => validSelected.has(a.id))

  const toggleSelectOne = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleSelectSlice = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (allSliceSelected) slice.forEach((a) => next.delete(a.id))
      else slice.forEach((a) => next.add(a.id))
      return next
    })
  }

  const selectedAccounts = useMemo(
    () => accounts.filter((a) => validSelected.has(a.id)),
    [accounts, validSelected]
  )
  const selectedHasCooldown = selectedAccounts.some((a) => (a.video_cooldown_left || 0) > 0)
  const selectedReloginIds = selectedAccounts.filter((a) => a.has_credentials).map((a) => a.id)

  const handleAutoRelogin = async (ids: string[]) => {
    if (!ids.length) return
    try {
      await api("/admin/accounts/auto-relogin", {
        method: "POST",
        body: { account_ids: ids },
      })
      toast.success(tr("toast_auto_relogin_started", { n: ids.length }))
      onOpenAutoImport()
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    }
  }

  const runBulkAction = async (
    ids: string[],
    worker: (id: string) => Promise<unknown>,
    clearSelection = false
  ) => {
    if (!ids.length || bulkBusy) return
    setBulkBusy(true)
    let ok = 0
    try {
      for (const id of ids) {
        try {
          await worker(id)
          ok += 1
        } catch {
          // Continue remaining selected accounts
        }
      }
      if (clearSelection) setSelectedIds(new Set())
      toast.success(tr("bulk_done", { ok, total: ids.length }))
      await onRefresh()
    } finally {
      setBulkBusy(false)
    }
  }

  const expiringAccounts = useMemo(
    () =>
      accounts.filter(
        (a) =>
          a.enabled &&
          a.sess_expires_at &&
          a.sess_expires_at - nowSec < 3 * 86400
      ),
    [accounts, nowSec]
  )
  const expiredCount = expiringAccounts.filter((a) => (a.sess_expires_at || 0) <= nowSec).length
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
    const sessTs = a.sess_expires_at
    const vmlTs = a.vml_expires_at || a.expires_at

    const tipLines: string[] = []
    if (sessTs) tipLines.push(`hatch_sess: ${fmtTime(sessTs)}`)
    if (a.onetap_expires_at) tipLines.push(`One-Tap: ${fmtTime(a.onetap_expires_at)}`)
    else if (a.one_tap_ready) tipLines.push("One-Tap: OK")
    if (a.has_credentials) tipLines.push(tr("creds_saved_tip"))
    if (vmlTs) tipLines.push(`VM: ${fmtTime(vmlTs)}`)

    if (!sessTs) {
      return (
        <div className="space-y-1">
          <Tooltip>
            <TooltipTrigger asChild>
              <Badge variant="secondary" className="cursor-default gap-1" data-testid="expiry-badge">
                <span>{tr("expiry_unknown")}</span>
                {a.has_credentials && <KeyRound className="size-3 opacity-80" />}
              </Badge>
            </TooltipTrigger>
            {tipLines.length > 0 && <TooltipContent>{tipLines.join("\n")}</TooltipContent>}
          </Tooltip>
          {a.one_tap_ready && (
            <div className="font-mono text-[10px] text-emerald-600 dark:text-emerald-400">
              {tr("expiry_onetap")}
            </div>
          )}
        </div>
      )
    }

    const left = sessTs - nowSec
    const days = left / 86400
    const badgeVariant = left <= 0 ? "destructive" : days < 3 ? "warning" : "success"
    const label =
      left <= 0
        ? tr("expiry_expired")
        : days >= 1
          ? tr("expiry_days_left", { n: Math.round(days) })
          : tr("expiry_hours_left", { n: Math.max(1, Math.floor(left / 3600)) })

    return (
      <div className="space-y-1">
        <Tooltip>
          <TooltipTrigger asChild>
            <Badge variant={badgeVariant} className="cursor-default gap-1" data-testid="expiry-badge">
              <span>{label}</span>
              {a.has_credentials && <KeyRound className="size-3 opacity-80" />}
            </Badge>
          </TooltipTrigger>
          <TooltipContent>{tipLines.join("\n")}</TooltipContent>
        </Tooltip>
        {a.one_tap_ready && (
          <div className="font-mono text-[10px] text-emerald-600 dark:text-emerald-400">
            {tr("expiry_onetap")}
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
        <div
          data-testid="pool-expiry-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-700 dark:text-amber-300"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="size-4 shrink-0" />
            <span>
              {expiredCount > 0
                ? tr("exp_warn_expired", { dead: expiredCount, names: expiringNames })
                : tr("exp_warn_soon", { names: expiringNames })}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            {expiringAccounts.some((a) => a.has_credentials) && (
              <Button
                type="button"
                size="xs"
                onClick={() =>
                  void handleAutoRelogin(
                    expiringAccounts.filter((a) => a.has_credentials).map((a) => a.id)
                  )
                }
              >
                <Sparkles className="size-3" />
                {tr("btn_auto_relogin")}
              </Button>
            )}
            <Button type="button" variant="outline" size="xs" onClick={() => onOpenGuidedLogin()}>
              {tr("btn_relogin")}
            </Button>
          </div>
        </div>
      )}

      {autoDisabledProxies.length > 0 && (
        <div
          data-testid="pool-proxy-quarantine-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-700 dark:text-amber-300"
        >
          <div className="flex items-center gap-2">
            <Shield className="size-4 shrink-0" />
            <span>
              {tr("proxy_quarantine_warn", {
                n: autoDisabledProxies.length,
                names:
                  autoDisabledProxies
                    .slice(0, 4)
                    .map((p) => p.name)
                    .join(", ") +
                  (autoDisabledProxies.length > 4 ? ` (+${autoDisabledProxies.length - 4})` : ""),
              })}
            </span>
          </div>
          {onOpenProxies && (
            <Button type="button" variant="outline" size="xs" onClick={onOpenProxies}>
              {tr("btn_view_proxies")}
            </Button>
          )}
        </div>
      )}

      {proxies.length > 0 && directEnabledAccounts.length > 0 && (
        <div
          data-testid="pool-direct-proxy-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-700 dark:text-amber-300"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="size-4 shrink-0" />
            <span>{tr("pool_direct_proxy_warn", { n: directEnabledAccounts.length })}</span>
          </div>
          {onOpenProxies && (
            <Button type="button" variant="outline" size="xs" onClick={onOpenProxies}>
              {tr("btn_view_proxies")}
            </Button>
          )}
        </div>
      )}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <StatCard label={tr("stat_total")} value={stats.total ?? accounts.length} icon={Users} tone="info" />
        <StatCard label={tr("stat_ok")} value={stats.healthy ?? 0} icon={CheckCircle2} tone="success" />
        <StatCard label={tr("stat_cooling")} value={videoCapacity.cooling} icon={Clock} tone="purple" />
        <StatCard label={tr("stat_bad")} value={stats.error ?? 0} icon={XCircle} tone="danger" />
        <StatCard label={tr("stat_disabled")} value={stats.disabled ?? 0} icon={PauseCircle} tone="warning" />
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
                ? tr("pool_cap_accounts_cool", {
                    ready: videoCapacity.readyVideo,
                    n: videoCapacity.eligible,
                    c: videoCapacity.cooling,
                  })
                : tr("pool_cap_accounts", { n: videoCapacity.readyVideo })}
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

            {videoCapacity.nextSlotAt && (videoCapacity.cooling > 0 || videoCapacity.nearLimitCount > 0) && (
              <Badge
                variant="outline"
                data-testid="pool-next-slot"
                className="font-mono text-[10px] tabular-nums font-normal text-muted-foreground"
                title={fmtTime(videoCapacity.nextSlotAt)}
              >
                {tr("pool_next_slot", { t: fmtCooldownLeft(videoCapacity.nextSlotAt - nowSec) })}
              </Badge>
            )}

            {capEditOpen ? (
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
            ) : (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                data-testid="pool-cap-adjust-btn"
                onClick={() => setCapEditOpen(true)}
                className="h-7 gap-1 text-[11px] text-muted-foreground"
              >
                <SlidersHorizontal className="size-3" />
                <span>{`${tr("pool_cap_adjust")} (${videoLimit7dSec}s)`}</span>
              </Button>
            )}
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
            <Badge variant="success" className="font-normal" data-testid="pool-keepalive-badge">
              <span className="size-1.5 rounded-full bg-emerald-500" />
              {tr("auto_keepalive", { n: keepaliveIntervalMin })}
            </Badge>
            <InfoHint text={tr("auto_keepalive_hint", { n: keepaliveIntervalMin })} />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Button type="button" size="sm" onClick={() => onOpenGuidedLogin()} data-testid="btn-guided-login">
              <LogIn className="size-3.5" />
              {tr("btn_login_muse")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onOpenAutoImport} data-testid="btn-auto-import">
              <Sparkles className="size-3.5" />
              {tr("btn_auto_import")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={onOpenImportCookie} data-testid="btn-import-cookie">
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

          <Badge
            variant="secondary"
            data-testid="pool-filter-count"
            className="ml-auto tabular-nums"
          >
            {isNarrowFiltered
              ? tr("pager_filtered", { shown: filtered.length, total: accounts.length })
              : tr("pager_total", { total: accounts.length })}
          </Badge>
        </div>

        {validSelected.size > 0 && (
          <div
            data-testid="pool-bulk-bar"
            className="flex flex-wrap items-center justify-between gap-2 border-b bg-accent/50 px-4 py-2 text-xs"
          >
            <div className="flex items-center gap-2 font-medium">
              <span>{tr("bulk_selected", { n: validSelected.size })}</span>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={bulkBusy}
                onClick={() =>
                  void runBulkAction(Array.from(validSelected), (id) =>
                    api(`/admin/accounts/${encodeURIComponent(id)}`, {
                      method: "PATCH",
                      body: { enabled: true },
                    })
                  )
                }
              >
                {tr("bulk_enable")}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={bulkBusy}
                onClick={() =>
                  void runBulkAction(Array.from(validSelected), (id) =>
                    api(`/admin/accounts/${encodeURIComponent(id)}`, {
                      method: "PATCH",
                      body: { enabled: false },
                    })
                  )
                }
              >
                {tr("bulk_disable")}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={bulkBusy}
                onClick={() =>
                  void runBulkAction(Array.from(validSelected), (id) =>
                    api(`/admin/accounts/${encodeURIComponent(id)}/quota`, { method: "POST" })
                  )
                }
              >
                <BarChart3 className="size-3" />
                {tr("bulk_quota")}
              </Button>
              {selectedReloginIds.length > 0 && (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={bulkBusy}
                  onClick={() => void handleAutoRelogin(selectedReloginIds)}
                >
                  <Sparkles className="size-3" />
                  {tr("btn_auto_relogin")}
                </Button>
              )}
              {selectedHasCooldown && (
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={bulkBusy}
                  onClick={() =>
                    void runBulkAction(
                      selectedAccounts.filter((a) => (a.video_cooldown_left || 0) > 0).map((a) => a.id),
                      (id) => api(`/admin/accounts/${encodeURIComponent(id)}/clear-cooldown`, { method: "POST" })
                    )
                  }
                >
                  <RotateCcw className="size-3" />
                  {tr("bulk_clear_cooldown")}
                </Button>
              )}
              <Button
                type="button"
                variant="destructive"
                size="xs"
                disabled={bulkBusy}
                onClick={() => {
                  const ids = Array.from(validSelected)
                  onConfirm({
                    title: tr("confirm_title"),
                    message: tr("confirm_bulk_delete", { n: ids.length }),
                    confirmLabel: tr("btn_delete"),
                    cancelLabel: tr("btn_cancel"),
                    destructive: true,
                    onConfirm: () =>
                      runBulkAction(
                        ids,
                        (id) => api(`/admin/accounts/${encodeURIComponent(id)}`, { method: "DELETE" }),
                        true
                      ),
                  })
                }}
              >
                <Trash2 className="size-3" />
                {tr("btn_delete")}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                disabled={bulkBusy}
                onClick={() => setSelectedIds(new Set())}
              >
                {tr("btn_deselect_all")}
              </Button>
            </div>
          </div>
        )}

        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-9 pr-0">
                <Checkbox
                  checked={allSliceSelected}
                  onCheckedChange={toggleSelectSlice}
                  aria-label={tr("btn_select_all")}
                  data-testid="pool-select-all"
                />
              </TableHead>
              <TableHead>{tr("col_account")}</TableHead>
              <TableHead>{tr("col_status")}</TableHead>
              <TableHead>{tr("col_expiry")}</TableHead>
              <TableHead>{tr("col_quota")}</TableHead>
              <TableHead>{tr("col_enabled")}</TableHead>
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
                const matchedProxy = a.proxy?.server ? proxyByServer.get(a.proxy.server) : undefined
                const pxMeta = getProxyStatusMeta(a, tr, matchedProxy)
                const proxyDisplay = matchedProxy
                  ? `${matchedProxy.name}${matchedProxy.status?.country ? ` (${matchedProxy.status.country})` : ""}`
                  : a.proxy?.server || tr("proxy_default")
                const proxyTip = matchedProxy
                  ? [
                      matchedProxy.server,
                      matchedProxy.status?.exit_ip ? `IP: ${matchedProxy.status.exit_ip}` : "",
                    ]
                      .filter(Boolean)
                      .join("\n")
                  : a.proxy?.server || tr("proxy_default")
                const noteText = translateServerMessage(a.note, lang)
                const showNote = Boolean(noteText) && !isRoutineHealthyNote(a.note)
                const labelTip = [
                  `ID: ${a.id}`,
                  typeof a.use_count === "number" ? tr("acc_uses_tip", { n: a.use_count }) : "",
                ]
                  .filter(Boolean)
                  .join("\n")
                const lastUsedTip = [
                  a.last_used ? fmtTime(a.last_used) : "",
                  typeof a.use_count === "number" ? tr("acc_uses_tip", { n: a.use_count }) : "",
                ]
                  .filter(Boolean)
                  .join("\n")

                return (
                  <TableRow key={a.id} data-account-id={a.id}>
                    <TableCell className="w-9 pr-0">
                      <Checkbox
                        checked={validSelected.has(a.id)}
                        onCheckedChange={() => toggleSelectOne(a.id)}
                        aria-label={a.label}
                      />
                    </TableCell>

                    <TableCell className="min-w-[165px]">
                      <div className="font-medium text-foreground leading-tight" title={labelTip}>
                        {a.label}
                      </div>
                      <div className="mt-1 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                        <span className="font-mono truncate max-w-[170px]" title={proxyTip}>
                          {proxyDisplay}
                        </span>
                        {pxMeta && (
                          <span
                            title={pxMeta.checkedAt ? fmtTime(pxMeta.checkedAt) : ""}
                            className="text-red-500 shrink-0"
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
                          <Badge variant="destructive" data-block-reason={a.block_reason || undefined}>
                            {accountBlockLabel(a.block_reason, tr)}
                          </Badge>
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

                        {a.enabled && a.video_enabled === false && (
                          <Badge variant="secondary" className="cursor-default">
                            {tr("status_video_off")}
                          </Badge>
                        )}

                        {a.essential_ok === false && (
                          <Badge variant="destructive">{tr("status_missing_core")}</Badge>
                        )}
                      </div>
                      <div
                        className="text-[10px] text-muted-foreground mt-1 whitespace-nowrap"
                        title={lastUsedTip}
                      >
                        {fmtAgo(a.last_used, lang)}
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

                    <TableCell
                      data-col="note"
                      className="max-w-[240px] whitespace-normal break-words text-[11px] text-muted-foreground"
                      title={noteText}
                    >
                      {showNote ? (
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
                            <DropdownMenuItem onSelect={() => void handleKeepaliveOne(a)}>
                              <Zap />
                              <span>{tr("btn_keepalive")}</span>
                            </DropdownMenuItem>
                            <DropdownMenuItem
                              disabled={quotaBusyId === a.id}
                              onSelect={() => void handleQuota(a)}
                            >
                              <BarChart3 />
                              <span>{tr("btn_quota")}</span>
                            </DropdownMenuItem>
                            {onViewAccountTasks && (
                              <DropdownMenuItem onSelect={() => onViewAccountTasks(a.id)}>
                                <ListChecks />
                                <span>{tr("btn_view_tasks")}</span>
                              </DropdownMenuItem>
                            )}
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
                            {a.has_credentials && (
                              <DropdownMenuItem onSelect={() => void handleAutoRelogin([a.id])}>
                                <Sparkles />
                                <span>{tr("btn_auto_relogin")}</span>
                              </DropdownMenuItem>
                            )}
                            <DropdownMenuItem
                              onSelect={() =>
                                onPrompt({
                                  title: tr("dlg_creds_title"),
                                  label: tr("label_creds_line"),
                                  initialValue: a.cred_email ? `${a.cred_email}|` : "",
                                  placeholder: "email|pass|2fa",
                                  allowEmpty: true,
                                  submitLabel: tr("btn_save"),
                                  cancelLabel: tr("btn_cancel"),
                                  onSubmit: async (line) => {
                                    const r = await api<{ cleared?: boolean }>(
                                      `/admin/accounts/${encodeURIComponent(a.id)}/credentials`,
                                      {
                                        method: "POST",
                                        body: { line },
                                      }
                                    )
                                    toast.success(r.cleared ? tr("toast_creds_cleared") : tr("toast_creds_saved"))
                                    await onRefresh()
                                  },
                                })
                              }
                            >
                              <KeyRound />
                              <span>{tr("btn_save_creds")}</span>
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

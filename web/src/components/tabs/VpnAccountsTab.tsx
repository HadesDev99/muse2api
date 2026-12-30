import { useEffect, useMemo, useState } from "react"
import {
  AlertTriangle,
  ArrowUpRight,
  CalendarClock,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Gauge,
  KeyRound,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
} from "lucide-react"
import { toast } from "sonner"
import { PaginationBar } from "@/components/PaginationBar"
import { StatCard } from "@/components/StatCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import type { ApiFn } from "@/lib/api"
import { fmtAgo, translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Lang, ProxyPoolEntry, ProxyPoolResponse, VpnAccountEntry } from "@/lib/types"
import { getVpnPoolProxies } from "@/lib/utils"

interface VpnAccountsTabProps {
  vpnAccounts: VpnAccountEntry[]
  proxies?: ProxyPoolEntry[]
  vpnLoginAvailable?: boolean
  autoSwitchProxy?: boolean
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenAddProxy?: () => void
  onOpenConnectVpn: (provider?: "surfshark" | "proton", account?: VpnAccountEntry) => void
  onOpenGenerateVpn: (account: VpnAccountEntry) => void
  onViewAccountProxies: (accountId: string) => void
  onApplied: (payload: ProxyPoolResponse) => void
  onRefresh: () => Promise<void> | void
  onRefreshPool: () => Promise<void> | void
}

const PAGE_SIZES = [20, 50, 100]
const EXPIRING_SOON_SECS = 7 * 86400

function formatSubDate(ts: number, lang: Lang): string {
  const d = new Date(ts * 1000)
  const dd = String(d.getDate()).padStart(2, "0")
  const mm = String(d.getMonth() + 1).padStart(2, "0")
  const yyyy = d.getFullYear()
  return lang === "vi" ? `${dd}/${mm}/${yyyy}` : `${yyyy}-${mm}-${dd}`
}

function toDateInputValue(ts?: number | null): string {
  if (!ts) return ""
  const d = new Date(ts * 1000)
  const dd = String(d.getDate()).padStart(2, "0")
  const mm = String(d.getMonth() + 1).padStart(2, "0")
  return `${d.getFullYear()}-${mm}-${dd}`
}

function addMonthsToToday(months: number): string {
  const d = new Date()
  d.setMonth(d.getMonth() + months)
  const dd = String(d.getDate()).padStart(2, "0")
  const mm = String(d.getMonth() + 1).padStart(2, "0")
  return `${d.getFullYear()}-${mm}-${dd}`
}

function isExpiredAccount(acc: VpnAccountEntry, nowSec: number): boolean {
  const exp = acc.subscription_expires_at
  return typeof exp === "number" && exp > 0 && exp <= nowSec
}

function isExpiringOrExpired(acc: VpnAccountEntry, nowSec: number): boolean {
  if ((acc.subscription_delinquent || 0) > 0) return true
  const exp = acc.subscription_expires_at
  return typeof exp === "number" && exp > 0 && exp <= nowSec + EXPIRING_SOON_SECS
}

function getVpnProxyIssueKeys(
  issue?: VpnAccountEntry["proxy_issue"]
): { badge: TextKey; desc: TextKey } | null {
  switch (issue) {
    case "pool_deleted":
      return { badge: "vpn_proxy_issue_deleted", desc: "vpn_proxy_issue_deleted_desc" }
    case "pool_disabled":
      return { badge: "vpn_proxy_issue_disabled", desc: "vpn_proxy_issue_disabled_desc" }
    case "pool_unreachable":
      return { badge: "vpn_proxy_issue_unreachable", desc: "vpn_proxy_issue_unreachable_desc" }
    case "proxy_failed":
      return { badge: "vpn_proxy_issue_failed", desc: "vpn_proxy_issue_failed_desc" }
    default:
      return null
  }
}

export function VpnAccountsTab({
  vpnAccounts,
  proxies = [],
  vpnLoginAvailable = true,
  autoSwitchProxy = true,
  lang,
  api,
  tr,
  onOpenAddProxy,
  onOpenConnectVpn,
  onOpenGenerateVpn,
  onViewAccountProxies,
  onApplied,
  onRefresh,
  onRefreshPool,
}: VpnAccountsTabProps) {
  const [search, setSearch] = useState("")
  const [providerFilter, setProviderFilter] = useState<"all" | "surfshark" | "proton">("all")
  const [statusFilter, setStatusFilter] = useState<"all" | "connected" | "needs_reauth" | "expiring" | "has_err">("all")
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = usePersistedState<number>(
    "muse2api_vpn_page_size",
    20,
    (v): v is number => typeof v === "number" && PAGE_SIZES.includes(v)
  )
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [syncingId, setSyncingId] = useState<string | null>(null)
  const [syncingBulk, setSyncingBulk] = useState(false)

  const [editTarget, setEditTarget] = useState<VpnAccountEntry | null>(null)
  const [editLabel, setEditLabel] = useState("")
  const [editExpiryDate, setEditExpiryDate] = useState("")
  const [editNote, setEditNote] = useState("")
  const [editProxyMode, setEditProxyMode] = useState<"default" | "proxy">("default")
  const [editPoolId, setEditPoolId] = useState("__manual__")
  const [editProxyServer, setEditProxyServer] = useState("")
  const [editProxyUser, setEditProxyUser] = useState("")
  const [editProxyPass, setEditProxyPass] = useState("")
  const [editShowAuth, setEditShowAuth] = useState(false)
  const [editProxyTouched, setEditProxyTouched] = useState(false)
  const [savingEdit, setSavingEdit] = useState(false)

  const [deleteTargets, setDeleteTargets] = useState<VpnAccountEntry[]>([])
  const [deleting, setDeleting] = useState(false)

  const nowSec = Math.floor(Date.now() / 1000)

  const summary = useMemo(() => {
    let totalProxies = 0
    let totalHealthy = 0
    let headroom = 0
    let reauthCount = 0
    let expiringCount = 0
    const expiredAccounts: VpnAccountEntry[] = []
    for (const acc of vpnAccounts) {
      totalProxies += acc.proxy_count
      totalHealthy += acc.healthy_proxy_count
      headroom += Math.max(0, acc.recommended_limit - acc.proxy_count)
      if (acc.status === "needs_reauth") reauthCount += 1
      if (isExpiringOrExpired(acc, nowSec)) expiringCount += 1
      if (isExpiredAccount(acc, nowSec)) expiredAccounts.push(acc)
    }
    return { totalProxies, totalHealthy, headroom, reauthCount, expiringCount, expiredAccounts }
  }, [vpnAccounts, nowSec])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return vpnAccounts.filter((acc) => {
      if (providerFilter !== "all" && acc.provider !== providerFilter) return false
      if (statusFilter === "connected" && acc.status === "needs_reauth") return false
      if (statusFilter === "needs_reauth" && acc.status !== "needs_reauth") return false
      if (statusFilter === "expiring" && !isExpiringOrExpired(acc, nowSec)) return false
      if (statusFilter === "has_err" && acc.proxy_count - acc.healthy_proxy_count <= 0) return false
      if (q) {
        const hay = [acc.label, acc.account_email, acc.plan, acc.provider, acc.subscription_note, acc.last_error]
          .filter(Boolean)
          .join(" ")
          .toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [vpnAccounts, search, providerFilter, statusFilter, nowSec])

  const hasFilter = Boolean(search.trim() || providerFilter !== "all" || statusFilter !== "all")
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const safePage = Math.min(page, totalPages)
  const paged = useMemo(
    () => filtered.slice((safePage - 1) * pageSize, safePage * pageSize),
    [filtered, safePage, pageSize]
  )

  useEffect(() => {
    setPage(1)
  }, [search, providerFilter, statusFilter, pageSize])

  useEffect(() => {
    const valid = new Set(vpnAccounts.map((a) => a.id))
    setSelectedIds((prev) => {
      if (prev.size === 0) return prev
      const next = new Set<string>()
      for (const id of prev) {
        if (valid.has(id)) next.add(id)
      }
      return next.size === prev.size ? prev : next
    })
  }, [vpnAccounts])

  const allPageSelected = paged.length > 0 && paged.every((a) => selectedIds.has(a.id))

  const toggleSelectPage = (checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      for (const a of paged) {
        if (checked) next.add(a.id)
        else next.delete(a.id)
      }
      return next
    })
  }

  const toggleSelectOne = (id: string, checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  const availablePoolProxies = useMemo(() => getVpnPoolProxies(proxies), [proxies])

  useEffect(() => {
    if (savingEdit || editPoolId === "__manual__") return
    if (availablePoolProxies.some((p) => p.id === editPoolId)) return
    setEditPoolId("__manual__")
  }, [availablePoolProxies, editPoolId, savingEdit])

  const openEditDialog = (acc: VpnAccountEntry) => {
    setEditTarget(acc)
    setEditLabel(acc.label || "")
    setEditExpiryDate(toDateInputValue(acc.subscription_expires_at))
    setEditNote(acc.subscription_note || "")
    setEditProxyMode(acc.proxy?.server ? "proxy" : "default")
    setEditProxyServer(acc.proxy?.server || "")
    setEditProxyUser(acc.proxy?.username || "")
    setEditProxyPass("")
    setEditShowAuth(false)
    setEditProxyTouched(false)
    const match = acc.proxy?.server
      ? availablePoolProxies.find(
          (p) => p.server === acc.proxy?.server && (p.username || "") === (acc.proxy?.username || "")
        )
      : undefined
    setEditPoolId(match ? match.id : "__manual__")
  }

  const handleEditPickPool = (val: string) => {
    setEditPoolId(val)
    setEditProxyTouched(true)
    if (val === "__manual__") return
    const p = proxies.find((x) => x.id === val)
    if (!p) return
    setEditProxyServer(p.server)
    setEditProxyUser(p.username || "")
    setEditProxyPass("")
  }

  const handleRemoveEditProxy = async () => {
    if (!editTarget || savingEdit) return
    setSavingEdit(true)
    try {
      const r = await api<ProxyPoolResponse>(
        `/admin/vpn-accounts/${encodeURIComponent(editTarget.id)}`,
        { method: "PATCH", body: { clear_proxy: true } }
      )
      onApplied(r)
      toast.success(tr("toast_proxy_removed"))
      setEditTarget(null)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingEdit(false)
    }
  }

  const handleSaveEdit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!editTarget || savingEdit) return
    const trimmedDate = editExpiryDate.trim()
    const prevDate = toDateInputValue(editTarget.subscription_expires_at)
    const body: Record<string, unknown> = {
      label: editLabel.trim() || editTarget.label,
      subscription_note: editNote.trim(),
    }
    if (trimmedDate !== prevDate) {
      if (!trimmedDate) {
        body.clear_subscription_expires_at = true
      } else {
        body.subscription_expires_at = trimmedDate
      }
    }
    if (editProxyMode === "default") {
      if (editTarget.proxy?.server) {
        body.clear_proxy = true
      }
    } else {
      const clean = editProxyServer.trim()
      if (!clean) {
        toast.error(tr("label_proxy_server"))
        return
      }
      const relinkingDeletedPool =
        editTarget.proxy_issue === "pool_deleted" && editPoolId !== "__manual__"
      const unchangedSavedProxy =
        !editProxyTouched &&
        !relinkingDeletedPool &&
        Boolean(editTarget.proxy?.server) &&
        clean === (editTarget.proxy?.server || "") &&
        editProxyUser === (editTarget.proxy?.username || "") &&
        !editProxyPass
      if (!unchangedSavedProxy) {
        const poolItem =
          editPoolId !== "__manual__"
            ? proxies.find((x) => x.id === editPoolId && x.server === clean)
            : undefined
        if (poolItem && !editProxyPass) {
          body.proxy_pool_id = editPoolId
        } else {
          const px: { server: string; username: string; password?: string } = {
            server: clean,
            username: editProxyUser,
          }
          if (editProxyPass) px.password = editProxyPass
          body.proxy = px
        }
      }
    }

    setSavingEdit(true)
    try {
      const r = await api<ProxyPoolResponse>(
        `/admin/vpn-accounts/${encodeURIComponent(editTarget.id)}`,
        { method: "PATCH", body }
      )
      onApplied(r)
      toast.success(tr("toast_vpn_updated"))
      setEditTarget(null)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingEdit(false)
    }
  }

  const handleSyncOne = async (acc: VpnAccountEntry) => {
    setSyncingId(acc.id)
    try {
      const r = await api<ProxyPoolResponse & { needs_reauth?: boolean; refreshed?: boolean; error?: string }>(
        `/admin/vpn-accounts/${encodeURIComponent(acc.id)}/sync`,
        { method: "POST" }
      )
      onApplied(r)
      if (r.needs_reauth) {
        toast.warning(translateServerMessage(r.error || tr("vpn_needs_reauth"), lang))
      } else if (r.ok === false) {
        toast.error(translateServerMessage(r.error || "Error", lang))
      } else if (r.refreshed) {
        toast.success(tr("toast_vpn_synced_refreshed"))
      } else {
        toast.success(tr("toast_vpn_synced"))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSyncingId(null)
    }
  }

  const handleSyncBulk = async (ids: string[]) => {
    if (syncingBulk) return
    setSyncingBulk(true)
    try {
      const r = await api<
        ProxyPoolResponse & {
          synced_count?: number
          ok_count?: number
          reauth_count?: number
        }
      >("/admin/vpn-accounts/sync-all", {
        method: "POST",
        body: { ids },
      })
      onApplied(r)
      toast.success(
        tr("toast_vpn_sync_all_done", {
          total: r.synced_count || 0,
          ok: r.ok_count || 0,
          reauth: r.reauth_count || 0,
        })
      )
      if (ids.length > 0) setSelectedIds(new Set())
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSyncingBulk(false)
    }
  }

  const handleConfirmDelete = async () => {
    if (!deleteTargets.length || deleting) return
    setDeleting(true)
    try {
      const totalLinked = deleteTargets.reduce((sum, a) => sum + (a.proxy_count || 0), 0)
      let deletedAccounts = 0
      let deletedProxies = 0
      let migratedCount = 0
      let disabledCount = 0
      let unboundCount = 0
      let skippedCount = 0

      if (deleteTargets.length === 1) {
        const target = deleteTargets[0]
        const r = await api<
          ProxyPoolResponse & {
            deleted_proxies?: number
            migrated_count?: number
            disabled_count?: number
            unbound_count?: number
          }
        >(
          `/admin/vpn-accounts/${encodeURIComponent(target.id)}?delete_proxies=true&migrate_accounts=true&force=true`,
          { method: "DELETE" }
        )
        onApplied(r)
        deletedAccounts = 1
        deletedProxies = Number(r.deleted_proxies || 0)
        migratedCount = Number(r.migrated_count || 0)
        disabledCount = Number(r.disabled_count || 0)
        unboundCount = Number(r.unbound_count || 0)
      } else {
        const r = await api<
          ProxyPoolResponse & {
            deleted_accounts?: number
            deleted_proxies?: number
            migrated_count?: number
            disabled_count?: number
            unbound_count?: number
            skipped_busy?: string[]
          }
        >("/admin/vpn-accounts/batch-delete", {
          method: "POST",
          body: {
            ids: deleteTargets.map((a) => a.id),
            delete_proxies: true,
            migrate_accounts: true,
            force: true,
          },
        })
        onApplied(r)
        deletedAccounts = Number(r.deleted_accounts || 0)
        deletedProxies = Number(r.deleted_proxies || 0)
        migratedCount = Number(r.migrated_count || 0)
        disabledCount = Number(r.disabled_count || 0)
        unboundCount = Number(r.unbound_count || 0)
        skippedCount = Array.isArray(r.skipped_busy) ? r.skipped_busy.length : 0
      }

      if (totalLinked > 0 || migratedCount > 0 || disabledCount > 0 || unboundCount > 0) {
        await onRefreshPool()
      }
      if (disabledCount > 0 && migratedCount > 0) {
        toast.warning(
          tr("toast_vpn_deleted_mixed", {
            accounts: deletedAccounts,
            proxies: deletedProxies,
            migrated: migratedCount,
            disabled: disabledCount,
          })
        )
      } else if (disabledCount > 0) {
        toast.warning(
          tr(autoSwitchProxy ? "toast_vpn_deleted_disabled" : "toast_vpn_deleted_disabled_no_switch", {
            accounts: deletedAccounts,
            proxies: deletedProxies,
            disabled: disabledCount,
          })
        )
      } else if (skippedCount === 0) {
        if (migratedCount > 0) {
          toast.success(
            tr("toast_vpn_deleted_migrated", {
              accounts: deletedAccounts,
              proxies: deletedProxies,
              migrated: migratedCount,
            })
          )
        } else if (unboundCount > 0) {
          toast.success(
            tr("toast_vpn_deleted_unbound", {
              accounts: deletedAccounts,
              proxies: deletedProxies,
              unbound: unboundCount,
            })
          )
        } else {
          toast.success(
            tr("toast_vpn_deleted_summary", {
              accounts: deletedAccounts,
              proxies: deletedProxies,
            })
          )
        }
      }
      if (skippedCount > 0) {
        toast.warning(tr("toast_vpn_deleted_skipped", { accounts: deletedAccounts, skip: skippedCount }))
      }
      setSelectedIds((prev) => {
        if (prev.size === 0) return prev
        const next = new Set(prev)
        for (const t of deleteTargets) next.delete(t.id)
        return next
      })
      setDeleteTargets([])
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div className="space-y-4" data-testid="vpn-accounts-page">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label={tr("vpn_stat_accounts")} value={vpnAccounts.length} icon={ShieldCheck} tone="info" />
        <StatCard
          label={tr("vpn_stat_healthy")}
          value={`${summary.totalHealthy}/${summary.totalProxies}`}
          icon={CheckCircle2}
          tone="success"
        />
        <StatCard label={tr("vpn_stat_headroom")} value={summary.headroom} icon={Gauge} tone="purple" />
        <StatCard
          label={tr("vpn_stat_expiring")}
          value={summary.expiringCount}
          icon={CalendarClock}
          tone={summary.expiringCount > 0 ? "warning" : "default"}
        />
      </div>

      {summary.expiringCount > 0 && (statusFilter !== "expiring" || summary.expiredAccounts.length > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-800 dark:text-amber-300">
          <div className="flex items-center gap-2 min-w-0">
            <CalendarClock className="size-4 shrink-0" />
            <span className="font-medium">
              {tr("vpn_expiring_banner_title", { n: summary.expiringCount })}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            {statusFilter !== "expiring" && (
              <Button type="button" size="xs" variant="outline" onClick={() => setStatusFilter("expiring")}>
                {tr("vpn_expiring_banner_action")}
              </Button>
            )}
            {summary.expiredAccounts.length > 0 && (
              <Button
                type="button"
                size="xs"
                variant="destructive"
                data-testid="vpn-delete-expired-btn"
                onClick={() => setDeleteTargets(summary.expiredAccounts)}
              >
                <Trash2 className="size-3" />
                {tr("btn_vpn_delete_expired", { n: summary.expiredAccounts.length })}
              </Button>
            )}
          </div>
        </div>
      )}

      {!vpnLoginAvailable && (
        <div
          data-testid="vpn-docker-disabled-banner"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-xs text-amber-800 dark:text-amber-300"
        >
          <div className="flex items-start gap-2.5 min-w-0 flex-1">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" />
            <div className="space-y-0.5">
              <div className="font-semibold">{tr("vpn_docker_disabled_title")}</div>
              <div className="text-amber-800/90 dark:text-amber-200/90">{tr("vpn_docker_disabled_desc")}</div>
            </div>
          </div>
          {onOpenAddProxy && (
            <Button type="button" size="xs" variant="outline" onClick={onOpenAddProxy}>
              <Plus className="size-3" />
              {tr("btn_add_proxy")}
            </Button>
          )}
        </div>
      )}

      <div className="rounded-xl border bg-card shadow-xs" data-testid="vpn-accounts-card">
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b px-4 py-3">
          <div className="flex flex-wrap items-center gap-2 flex-1 min-w-[240px]">
            <div className="relative flex-1 min-w-[180px] max-w-xs">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={tr("vpn_search_placeholder")}
                className="h-8 pl-8 text-xs"
              />
            </div>

            <Select
              value={providerFilter}
              onValueChange={(v) => setProviderFilter(v as "all" | "surfshark" | "proton")}
            >
              <SelectTrigger size="sm" className="h-8 w-[138px] text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{tr("vpn_filter_provider_all")}</SelectItem>
                <SelectItem value="surfshark">Surfshark</SelectItem>
                <SelectItem value="proton">Proton VPN</SelectItem>
              </SelectContent>
            </Select>

            <Select
              value={statusFilter}
              onValueChange={(v) => setStatusFilter(v as "all" | "connected" | "needs_reauth" | "expiring" | "has_err")}
            >
              <SelectTrigger size="sm" className="h-8 w-[176px] text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{tr("vpn_filter_status_all")}</SelectItem>
                <SelectItem value="connected">{tr("vpn_status_connected")}</SelectItem>
                <SelectItem value="expiring">{tr("vpn_filter_status_expiring")}</SelectItem>
                <SelectItem value="needs_reauth">{tr("vpn_status_reauth")}</SelectItem>
                <SelectItem value="has_err">{tr("vpn_filter_status_has_err")}</SelectItem>
              </SelectContent>
            </Select>

            {hasFilter && (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => {
                  setSearch("")
                  setProviderFilter("all")
                  setStatusFilter("all")
                }}
              >
                {tr("btn_reset_filters")}
              </Button>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <Button
              type="button"
              size="sm"
              disabled={!vpnLoginAvailable}
              title={!vpnLoginAvailable ? tr("vpn_docker_disabled_short") : undefined}
              onClick={() => onOpenConnectVpn("surfshark")}
            >
              <Plus className="size-3.5" />
              Surfshark
            </Button>
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={!vpnLoginAvailable}
              title={!vpnLoginAvailable ? tr("vpn_docker_disabled_short") : undefined}
              onClick={() => onOpenConnectVpn("proton")}
            >
              <Plus className="size-3.5" />
              Proton VPN
            </Button>
            {vpnAccounts.length > 0 && (
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={syncingBulk}
                onClick={() => void handleSyncBulk([])}
              >
                <RefreshCw className={`size-3.5 ${syncingBulk ? "animate-spin" : ""}`} />
                {tr("btn_vpn_sync_all")}
              </Button>
            )}
            <Button type="button" variant="ghost" size="icon" onClick={() => void onRefresh()} title={tr("btn_refresh")}>
              <RefreshCw className="size-3.5" />
            </Button>
          </div>
        </div>

        {selectedIds.size > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-primary/5 px-4 py-2 text-xs">
            <div className="flex items-center gap-2">
              <span className="font-medium">{tr("bulk_selected", { n: selectedIds.size })}</span>
              {filtered.length > paged.length && selectedIds.size < filtered.length && (
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  onClick={() => setSelectedIds(new Set(filtered.map((a) => a.id)))}
                >
                  {tr("btn_select_all_filtered", { n: filtered.length })}
                </Button>
              )}
            </div>
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                size="xs"
                variant="outline"
                disabled={syncingBulk || deleting}
                onClick={() => void handleSyncBulk(Array.from(selectedIds))}
              >
                <RefreshCw className={`size-3 ${syncingBulk ? "animate-spin" : ""}`} />
                {tr("btn_vpn_sync_selected")}
              </Button>
              <Button
                type="button"
                size="xs"
                variant="destructive"
                disabled={syncingBulk || deleting}
                data-testid="vpn-delete-selected-btn"
                onClick={() => {
                  const picked = vpnAccounts.filter((a) => selectedIds.has(a.id))
                  if (!picked.length) return
                  setDeleteTargets(picked)
                }}
              >
                <Trash2 className="size-3" />
                {tr("btn_vpn_delete_selected")}
              </Button>
              <Button type="button" size="xs" variant="ghost" onClick={() => setSelectedIds(new Set())}>
                {tr("btn_clear_selection")}
              </Button>
            </div>
          </div>
        )}

        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10">
                <Checkbox
                  checked={allPageSelected}
                  onCheckedChange={(v) => toggleSelectPage(v === true)}
                  aria-label="Select page"
                />
              </TableHead>
              <TableHead>{tr("vpn_col_account")}</TableHead>
              <TableHead>{tr("vpn_col_subscription")}</TableHead>
              <TableHead>{tr("vpn_col_health")}</TableHead>
              <TableHead>{tr("vpn_col_quota")}</TableHead>
              <TableHead>{tr("vpn_col_session")}</TableHead>
              <TableHead className="text-right">{tr("col_actions")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {!paged.length ? (
              <TableRow>
                <TableCell colSpan={7} className="py-12 text-center text-muted-foreground">
                  {vpnAccounts.length === 0 ? tr("vpn_empty") : tr("empty_vpn_filtered")}
                </TableCell>
              </TableRow>
            ) : (
              paged.map((acc) => {
                const needsReauth = acc.status === "needs_reauth"
                const unhealthyCount = Math.max(0, acc.proxy_count - acc.healthy_proxy_count)
                const overCap = acc.proxy_count > acc.recommended_limit
                const nearKeyCap = acc.provider === "surfshark" && acc.remote_keys_count >= 40
                const planBits = [
                  acc.plan || "",
                  acc.provider === "proton" ? tr("vpn_tier_tag", { n: acc.max_tier }) : "",
                ].filter(Boolean)
                const delinquentLevel = Number(acc.subscription_delinquent || 0)
                const isDelinquent = delinquentLevel > 0
                const expTs = acc.subscription_expires_at
                const hasExp = typeof expTs === "number" && expTs > 0
                const diffSec = hasExp ? expTs - nowSec : 0
                const daysLeft = hasExp ? Math.ceil(diffSec / 86400) : 0
                const isExpired = hasExp && diffSec <= 0
                const isExpiringSoon = hasExp && !isExpired && daysLeft <= 7
                const leftLabel = !hasExp
                  ? ""
                  : isExpired
                    ? tr("vpn_sub_expired")
                    : daysLeft <= 1
                      ? tr("vpn_sub_today")
                      : daysLeft <= 60
                        ? tr("vpn_sub_days_left", { n: daysLeft })
                        : tr("vpn_sub_months_left", { n: Math.max(2, Math.round(daysLeft / 30)) })

                return (
                  <TableRow key={acc.id}>
                    <TableCell>
                      <Checkbox
                        checked={selectedIds.has(acc.id)}
                        onCheckedChange={(v) => toggleSelectOne(acc.id, v === true)}
                        aria-label={acc.label}
                      />
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium max-w-[200px] truncate" title={acc.label}>
                          {acc.label}
                        </span>
                        <Badge variant={acc.provider === "surfshark" ? "info" : "purple"} className="text-[10px]">
                          {acc.provider === "surfshark" ? "Surfshark" : "Proton VPN"}
                        </Badge>
                      </div>
                      {acc.account_email && (
                        <div className="text-xs text-muted-foreground max-w-[260px] truncate" title={acc.account_email}>
                          {acc.account_email}
                        </div>
                      )}
                      {acc.proxy?.server && (() => {
                        const pxIssue = getVpnProxyIssueKeys(acc.proxy_issue)
                        return (
                          <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => openEditDialog(acc)}
                              className="font-mono text-[11px] text-muted-foreground hover:text-foreground hover:underline max-w-[200px] truncate text-left cursor-pointer"
                              title={acc.proxy.server}
                            >
                              {`Proxy: ${acc.proxy.server}`}
                            </button>
                            {pxIssue && (
                              <button
                                type="button"
                                onClick={() => openEditDialog(acc)}
                                className="cursor-pointer"
                                title={tr(pxIssue.desc)}
                              >
                                <Badge variant="destructive" className="text-[10px]">
                                  {tr(pxIssue.badge)}
                                </Badge>
                              </button>
                            )}
                          </div>
                        )
                      })()}
                      {acc.subscription_note && (
                        <div className="mt-0.5 text-[11px] text-foreground/80 max-w-[260px] truncate" title={acc.subscription_note}>
                          {acc.subscription_note}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        {isDelinquent && (
                          <Badge
                            variant="destructive"
                            title={tr("vpn_sub_delinquent_hint")}
                            className="text-[10px]"
                          >
                            {tr("vpn_sub_delinquent")}
                          </Badge>
                        )}
                        {hasExp ? (
                          <button
                            type="button"
                            onClick={() => openEditDialog(acc)}
                            title={isDelinquent ? tr("vpn_sub_delinquent_hint") : tr("btn_vpn_edit_hint")}
                            className="inline-flex items-center gap-1 cursor-pointer group text-left"
                          >
                            <Badge
                              variant={
                                isExpired || delinquentLevel >= 3
                                  ? "destructive"
                                  : isDelinquent || isExpiringSoon
                                    ? "warning"
                                    : "secondary"
                              }
                              className="font-mono text-[11px] group-hover:underline"
                            >
                              {`${formatSubDate(expTs, lang)} (${leftLabel})`}
                            </Badge>
                          </button>
                        ) : (
                          <Button
                            type="button"
                            size="xs"
                            variant="ghost"
                            className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                            onClick={() => openEditDialog(acc)}
                          >
                            <CalendarClock className="size-3" />
                            {tr("vpn_sub_set_expiry")}
                          </Button>
                        )}
                      </div>
                      {(planBits.length > 0 || isDelinquent || acc.subscription_renew != null || acc.subscription_expires_manual) && (
                        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                          {planBits.length > 0 && <span>{planBits.join(", ")}</span>}
                          {isDelinquent && !acc.subscription_expires_manual && hasExp && (
                            <span className="text-amber-600 dark:text-amber-400">{tr("vpn_sub_grace_tag")}</span>
                          )}
                          {!isDelinquent && acc.subscription_renew === true && (
                            <span className="text-emerald-600 dark:text-emerald-400">{tr("vpn_sub_auto_renew")}</span>
                          )}
                          {!isDelinquent && acc.subscription_renew === false && (
                            <span className="text-amber-600 dark:text-amber-400">{tr("vpn_sub_no_renew")}</span>
                          )}
                          {acc.subscription_expires_manual && hasExp && (
                            <span className="text-muted-foreground/80">({tr("vpn_sub_manual_tag")})</span>
                          )}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() => onViewAccountProxies(acc.id)}
                          title={tr("vpn_view_proxies_hint")}
                          className="inline-flex items-center gap-1 cursor-pointer group"
                        >
                          <Badge
                            variant={
                              acc.proxy_count === 0
                                ? "secondary"
                                : unhealthyCount > 0
                                  ? "warning"
                                  : "success"
                            }
                            className="font-mono text-[11px] group-hover:underline"
                          >
                            {tr("vpn_healthy_ratio", {
                              ok: acc.healthy_proxy_count,
                              total: acc.proxy_count,
                            })}
                            <ArrowUpRight className="size-3" />
                          </Badge>
                        </button>
                        {unhealthyCount > 0 && (
                          <Badge variant="destructive" className="font-mono text-[10px]">
                            {tr("vpn_unhealthy_count", { n: unhealthyCount })}
                          </Badge>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={overCap ? "warning" : "secondary"} className="font-mono text-[11px]">
                          {`${acc.proxy_count}/${acc.recommended_limit} proxy`}
                        </Badge>
                        <Badge variant={nearKeyCap ? "warning" : "outline"} className="font-mono text-[11px]">
                          {acc.provider === "surfshark"
                            ? tr("vpn_surfshark_keys", {
                                n: acc.remote_keys_count,
                                max: acc.max_keys || 50,
                              })
                            : tr("vpn_proton_certs", { n: acc.remote_keys_count })}
                        </Badge>
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant={needsReauth ? "warning" : "success"} className="text-[11px]">
                          {needsReauth ? tr("vpn_status_reauth") : tr("vpn_status_connected")}
                        </Badge>
                        {!needsReauth && acc.has_profile && (
                          <Badge variant="outline" className="text-[10px] text-emerald-600 dark:text-emerald-400">
                            {tr("vpn_session_auto_keep")}
                          </Badge>
                        )}
                        {acc.updated_at && (
                          <span className="text-[11px] text-muted-foreground whitespace-nowrap">
                            {tr("vpn_synced_ago", { ago: fmtAgo(acc.updated_at, lang) })}
                          </span>
                        )}
                      </div>
                      {needsReauth && !acc.has_profile && !acc.last_error && (
                        <div className="mt-0.5 max-w-[260px] text-[11px] text-muted-foreground">
                          {tr("vpn_session_reauth_profile_hint")}
                        </div>
                      )}
                      {acc.last_error && (
                        <div className="mt-0.5 max-w-[260px] text-[11px] text-amber-600 dark:text-amber-400 break-words">
                          {translateServerMessage(acc.last_error, lang)}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        {needsReauth ? (
                          <>
                            <Button
                              type="button"
                              size="xs"
                              variant="default"
                              disabled={!vpnLoginAvailable}
                              title={!vpnLoginAvailable ? tr("vpn_docker_disabled_short") : undefined}
                              onClick={() => onOpenConnectVpn(acc.provider, acc)}
                            >
                              <KeyRound className="size-3" />
                              {tr("btn_vpn_reauth")}
                            </Button>
                            <Button
                              type="button"
                              size="icon-xs"
                              variant="ghost"
                              disabled={syncingId === acc.id}
                              onClick={() => void handleSyncOne(acc)}
                              title={tr("btn_vpn_sync_hint")}
                              aria-label={tr("btn_vpn_sync_hint")}
                            >
                              <RefreshCw className={`size-3.5 ${syncingId === acc.id ? "animate-spin" : ""}`} />
                            </Button>
                          </>
                        ) : (
                          <>
                            <Button
                              type="button"
                              size="xs"
                              variant="secondary"
                              onClick={() => onOpenGenerateVpn(acc)}
                            >
                              <Plus className="size-3" />
                              {tr("btn_vpn_generate")}
                            </Button>
                            <Button
                              type="button"
                              size="icon-xs"
                              variant="ghost"
                              disabled={syncingId === acc.id}
                              onClick={() => void handleSyncOne(acc)}
                              title={tr("btn_vpn_sync_hint")}
                              aria-label={tr("btn_vpn_sync_hint")}
                            >
                              <RefreshCw className={`size-3.5 ${syncingId === acc.id ? "animate-spin" : ""}`} />
                            </Button>
                            <Button
                              type="button"
                              size="icon-xs"
                              variant="ghost"
                              disabled={!vpnLoginAvailable}
                              onClick={() => onOpenConnectVpn(acc.provider, acc)}
                              title={!vpnLoginAvailable ? tr("vpn_docker_disabled_short") : tr("btn_vpn_reauth_hint")}
                              aria-label={tr("btn_vpn_reauth_hint")}
                            >
                              <KeyRound className="size-3.5" />
                            </Button>
                          </>
                        )}
                        <Button
                          type="button"
                          size="icon-xs"
                          variant="ghost"
                          onClick={() => openEditDialog(acc)}
                          title={tr("btn_vpn_edit_hint")}
                          aria-label={tr("btn_vpn_edit_hint")}
                        >
                          <Pencil className="size-3.5" />
                        </Button>
                        <Button
                          type="button"
                          size="icon-xs"
                          variant="ghost"
                          className="text-red-500 hover:bg-red-500/10 hover:text-red-500"
                          onClick={() => setDeleteTargets([acc])}
                          title={tr("btn_delete")}
                          aria-label={tr("btn_delete")}
                        >
                          <Trash2 className="size-3.5" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>

        {filtered.length > 0 && (
          <div className="border-t px-4 py-2.5">
            <PaginationBar
              total={filtered.length}
              allTotal={vpnAccounts.length}
              hasFilter={hasFilter}
              page={safePage}
              pageSize={pageSize}
              pageSizes={PAGE_SIZES}
              onPageChange={setPage}
              onPageSizeChange={setPageSize}
              formatTotal={(shown, total, isFiltered) =>
                isFiltered ? tr("pager_filtered", { shown, total }) : tr("pager_total", { total })
              }
              formatPerPage={(n) => tr("per_page", { n })}
            />
          </div>
        )}
      </div>

      <Dialog
        open={Boolean(editTarget)}
        onOpenChange={(open) => {
          if (!open && !savingEdit) setEditTarget(null)
        }}
      >
        <DialogContent className="sm:max-w-lg max-h-[90vh] overflow-y-auto" data-testid="vpn-edit-dialog">
          <form onSubmit={(e) => void handleSaveEdit(e)} className="grid gap-4">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <CalendarClock className="size-4 text-primary" />
                {tr("dlg_vpn_edit_title")}
              </DialogTitle>
            </DialogHeader>
            <div className="grid gap-1.5">
              <Label htmlFor="vpn-edit-label">{tr("vpn_label_input")}</Label>
              <Input
                id="vpn-edit-label"
                value={editLabel}
                disabled={savingEdit}
                onChange={(e) => setEditLabel(e.target.value)}
              />
            </div>
            <div className="grid gap-1.5">
              <Label>{tr("vpn_login_proxy_label")}</Label>
              {editProxyMode === "proxy" && (() => {
                const pxIssue = getVpnProxyIssueKeys(editTarget?.proxy_issue)
                if (!pxIssue) return null
                return (
                  <div
                    data-testid="vpn-edit-proxy-issue-banner"
                    className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
                  >
                    <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                    <span>{tr(pxIssue.desc)}</span>
                  </div>
                )
              })()}
              <Select
                value={editProxyMode}
                onValueChange={(v) => setEditProxyMode(v as "default" | "proxy")}
                disabled={savingEdit}
              >
                <SelectTrigger className="w-full min-w-0" data-testid="vpn-edit-proxy-mode-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">{tr("opt_proxy_default")}</SelectItem>
                  <SelectItem value="proxy">{tr("opt_proxy_custom")}</SelectItem>
                </SelectContent>
              </Select>
              {editProxyMode === "proxy" && (
                <div className="grid gap-2.5 rounded-lg border bg-muted/25 p-3">
                  {availablePoolProxies.length > 0 && (
                    <div className="grid gap-1.5">
                      <Label>{tr("label_pool_pick")}</Label>
                      <Select value={editPoolId} onValueChange={handleEditPickPool} disabled={savingEdit}>
                        <SelectTrigger className="w-full min-w-0 bg-background" data-testid="vpn-edit-pool-select">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="__manual__">{tr("opt_manual_input")}</SelectItem>
                          {availablePoolProxies.map((p) => {
                            const cc = p.status?.country ? ` [${p.status.country}]` : ""
                            const ip = p.status?.exit_ip ? `, ${p.status.exit_ip}` : ""
                            return (
                              <SelectItem key={p.id} value={p.id}>
                                {`${p.name} (${p.server}${ip})${cc}`}
                              </SelectItem>
                            )
                          })}
                        </SelectContent>
                      </Select>
                    </div>
                  )}

                  <div className="grid gap-1.5">
                    <Label htmlFor="vpn-edit-proxy-server">{tr("label_proxy_server")}</Label>
                    <Input
                      id="vpn-edit-proxy-server"
                      value={editProxyServer}
                      onChange={(e) => {
                        setEditProxyServer(e.target.value)
                        setEditPoolId("__manual__")
                        setEditProxyTouched(true)
                      }}
                      placeholder="socks5://user:pass@host:1080"
                      className="font-mono text-[13px] bg-background"
                      disabled={savingEdit}
                      spellCheck={false}
                      autoComplete="off"
                    />
                  </div>

                  <button
                    type="button"
                    onClick={() => setEditShowAuth((v) => !v)}
                    className="inline-flex w-fit items-center gap-1 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                  >
                    {editShowAuth ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                    {tr("label_proxy_auth_more")}
                  </button>

                  {editShowAuth && (
                    <div className="grid grid-cols-2 gap-2">
                      <Input
                        value={editProxyUser}
                        onChange={(e) => {
                          setEditProxyUser(e.target.value)
                          setEditPoolId("__manual__")
                          setEditProxyTouched(true)
                        }}
                        placeholder={tr("label_proxy_user")}
                        disabled={savingEdit}
                        spellCheck={false}
                        autoComplete="off"
                      />
                      <Input
                        type="password"
                        value={editProxyPass}
                        onChange={(e) => {
                          setEditProxyPass(e.target.value)
                          setEditPoolId("__manual__")
                          setEditProxyTouched(true)
                        }}
                        placeholder={tr("label_proxy_pass")}
                        disabled={savingEdit}
                        autoComplete="new-password"
                      />
                    </div>
                  )}
                </div>
              )}
            </div>
            <div className="grid gap-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Label htmlFor="vpn-edit-expiry">{tr("vpn_edit_expiry_label")}</Label>
                <div className="flex items-center gap-1">
                  <Button type="button" size="xs" variant="outline" disabled={savingEdit} onClick={() => setEditExpiryDate(addMonthsToToday(1))}>
                    {tr("vpn_preset_1m")}
                  </Button>
                  <Button type="button" size="xs" variant="outline" disabled={savingEdit} onClick={() => setEditExpiryDate(addMonthsToToday(3))}>
                    {tr("vpn_preset_3m")}
                  </Button>
                  <Button type="button" size="xs" variant="outline" disabled={savingEdit} onClick={() => setEditExpiryDate(addMonthsToToday(12))}>
                    {tr("vpn_preset_1y")}
                  </Button>
                  {editExpiryDate && (
                    <Button type="button" size="xs" variant="ghost" disabled={savingEdit} onClick={() => setEditExpiryDate("")}>
                      {tr("btn_vpn_clear_expiry")}
                    </Button>
                  )}
                </div>
              </div>
              <Input
                id="vpn-edit-expiry"
                type="date"
                value={editExpiryDate}
                disabled={savingEdit}
                onChange={(e) => setEditExpiryDate(e.target.value)}
              />
              <span className="text-[11px] text-muted-foreground">{tr("vpn_edit_expiry_hint")}</span>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="vpn-edit-note">{tr("vpn_edit_note_label")}</Label>
              <Input
                id="vpn-edit-note"
                value={editNote}
                disabled={savingEdit}
                onChange={(e) => setEditNote(e.target.value)}
                placeholder={tr("vpn_edit_note_placeholder")}
              />
            </div>
            <DialogFooter className="gap-2 sm:justify-between">
              <div>
                {editTarget?.proxy?.server && (
                  <Button
                    type="button"
                    variant="destructive"
                    size="sm"
                    disabled={savingEdit}
                    data-testid="vpn-edit-remove-proxy-btn"
                    onClick={() => void handleRemoveEditProxy()}
                  >
                    {tr("btn_remove_proxy")}
                  </Button>
                )}
              </div>
              <div className="flex items-center gap-2">
                <Button type="button" variant="outline" size="sm" disabled={savingEdit} onClick={() => setEditTarget(null)}>
                  {tr("btn_cancel")}
                </Button>
                <Button type="submit" size="sm" disabled={savingEdit}>
                  {savingEdit && <Loader2 className="size-3.5 animate-spin" />}
                  {tr("btn_save")}
                </Button>
              </div>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog
        open={deleteTargets.length > 0}
        onOpenChange={(open) => {
          if (!open && !deleting) {
            setDeleteTargets([])
          }
        }}
      >
        <DialogContent className="sm:max-w-md" data-testid="vpn-delete-dialog">
          <DialogHeader>
            <DialogTitle>
              {deleteTargets.length > 1
                ? tr("vpn_delete_bulk_title", { n: deleteTargets.length })
                : tr("vpn_delete_title")}
            </DialogTitle>
            <DialogDescription className="pt-1 text-sm text-muted-foreground">
              {deleteTargets.length === 1
                ? tr(autoSwitchProxy ? "confirm_delete_vpn" : "confirm_delete_vpn_no_switch", {
                    name: deleteTargets[0].label,
                    n: deleteTargets[0].proxy_count,
                  })
                : deleteTargets.length > 1
                  ? tr(autoSwitchProxy ? "confirm_delete_vpn_bulk" : "confirm_delete_vpn_bulk_no_switch", {
                      accounts: deleteTargets.length,
                      proxies: deleteTargets.reduce((sum, a) => sum + (a.proxy_count || 0), 0),
                    })
                  : ""}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={deleting}
              onClick={() => setDeleteTargets([])}
            >
              {tr("btn_cancel")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={deleting}
              onClick={() => void handleConfirmDelete()}
            >
              {deleting && <Loader2 className="size-3.5 animate-spin" />}
              {tr("btn_delete")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

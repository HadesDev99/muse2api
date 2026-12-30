import { useEffect, useMemo, useState } from "react"
import {
  CheckCircle2,
  Copy,
  Globe,
  Link2,
  Loader2,
  Pencil,
  Play,
  Plus,
  Power,
  PowerOff,
  RefreshCw,
  Search,
  Shield,
  ShieldCheck,
  Trash2,
  Zap,
} from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState, TextPromptState } from "@/components/ConfirmDialog"
import { PaginationBar } from "@/components/PaginationBar"
import { StatCard } from "@/components/StatCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { ApiFn } from "@/lib/api"
import { formatProxyErrorReport } from "@/lib/diagnostics"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Lang, ProxyPoolEntry, ProxyPoolResponse, VpnAccountEntry } from "@/lib/types"
import { copyToClipboard } from "@/lib/utils"

interface ProxiesTabProps {
  proxies: ProxyPoolEntry[]
  vpnAccounts: VpnAccountEntry[]
  stats: NonNullable<ProxyPoolResponse["stats"]>
  wireproxyAvailable: boolean
  portRange: [number, number]
  maxAccountsPerProxy: number
  sweepIntervalMinutes: number
  autoSwitchProxy: boolean
  sourceFilter: string
  onSourceFilterChange: (val: string) => void
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenAddProxy: () => void
  onOpenVpnTab: () => void
  onApplied: (payload: ProxyPoolResponse) => void
  onRefresh: () => Promise<void> | void
  onRefreshPool: () => Promise<void> | void
  onConfirm: (cfg: ConfirmState) => void
  onPrompt: (cfg: TextPromptState) => void
}

const PAGE_SIZES = [20, 50, 100]

export function ProxiesTab({
  proxies,
  vpnAccounts,
  stats,
  wireproxyAvailable,
  maxAccountsPerProxy,
  sweepIntervalMinutes,
  autoSwitchProxy,
  sourceFilter,
  onSourceFilterChange,
  lang,
  api,
  tr,
  onOpenAddProxy,
  onOpenVpnTab,
  onApplied,
  onRefresh,
  onRefreshPool,
  onConfirm,
  onPrompt,
}: ProxiesTabProps) {
  const [testingAll, setTestingAll] = useState(false)
  const [assigning, setAssigning] = useState(false)
  const [testingId, setTestingId] = useState<string | null>(null)
  const [maxLimitInput, setMaxLimitInput] = useState(String(maxAccountsPerProxy))
  const [savingLimit, setSavingLimit] = useState(false)
  const [sweepIntervalInput, setSweepIntervalInput] = useState(String(sweepIntervalMinutes))
  const [savingSweep, setSavingSweep] = useState(false)
  const [savingAutoSwitch, setSavingAutoSwitch] = useState(false)

  const [search, setSearch] = useState("")
  const [kindFilter, setKindFilter] = useState<"all" | "wireguard" | "http" | "socks5">("all")
  const [statusFilter, setStatusFilter] = useState<"all" | "ok" | "bad" | "disabled" | "untested">("all")
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = usePersistedState<number>(
    "muse2api_proxies_page_size",
    20,
    (v): v is number => typeof v === "number" && PAGE_SIZES.includes(v)
  )
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [bulkBusy, setBulkBusy] = useState(false)

  useEffect(() => {
    setMaxLimitInput(String(maxAccountsPerProxy))
  }, [maxAccountsPerProxy])

  useEffect(() => {
    setSweepIntervalInput(String(sweepIntervalMinutes))
  }, [sweepIntervalMinutes])

  useEffect(() => {
    if (sourceFilter === "all" || sourceFilter === "vpn" || sourceFilter === "manual") return
    if (!vpnAccounts.some((a) => a.id === sourceFilter)) {
      onSourceFilterChange("all")
    }
  }, [vpnAccounts, sourceFilter, onSourceFilterChange])

  useEffect(() => {
    setPage(1)
  }, [search, sourceFilter, kindFilter, statusFilter, pageSize])

  useEffect(() => {
    const valid = new Set(proxies.map((p) => p.id))
    setSelectedIds((prev) => {
      if (prev.size === 0) return prev
      const next = new Set<string>()
      for (const id of prev) {
        if (valid.has(id)) next.add(id)
      }
      return next.size === prev.size ? prev : next
    })
  }, [proxies])

  const vpnAccountById = useMemo(() => {
    const map = new Map<string, VpnAccountEntry>()
    for (const acc of vpnAccounts) map.set(acc.id, acc)
    return map
  }, [vpnAccounts])

  const providerCounts = useMemo(() => {
    const counts: Record<string, number> = {}
    for (const acc of vpnAccounts) {
      counts[acc.provider] = (counts[acc.provider] || 0) + 1
    }
    return counts
  }, [vpnAccounts])

  const vpnLinkedCount = useMemo(
    () => proxies.filter((p) => Boolean(p.vpn_account_id)).length,
    [proxies]
  )
  const manualCount = proxies.length - vpnLinkedCount

  const filteredProxies = useMemo(() => {
    const q = search.trim().toLowerCase()
    return proxies.filter((p) => {
      if (sourceFilter === "vpn" && !p.vpn_account_id) return false
      if (sourceFilter === "manual" && p.vpn_account_id) return false
      if (sourceFilter !== "all" && sourceFilter !== "vpn" && sourceFilter !== "manual") {
        if (p.vpn_account_id !== sourceFilter) return false
      }
      if (kindFilter !== "all" && String(p.kind || "http").toLowerCase() !== kindFilter) return false
      const st = p.status || {}
      if (statusFilter === "ok" && !(p.enabled !== false && st.ok === true)) return false
      if (statusFilter === "bad" && !(st.ok === false || st.auto_disabled === true)) return false
      if (statusFilter === "disabled" && p.enabled !== false) return false
      if (statusFilter === "untested" && st.ok !== undefined && st.ok !== null) return false
      if (q) {
        const linked = p.vpn_account_id ? vpnAccountById.get(p.vpn_account_id) : undefined
        const boundNames = (p.assigned_accounts || []).map((b) => b.label).join(" ")
        const hay = [
          p.name,
          p.server,
          p.endpoint,
          p.vpn_provider,
          linked?.label,
          st.exit_ip,
          st.city,
          st.country,
          st.error,
          boundNames,
        ]
          .filter(Boolean)
          .join(" ")
          .toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
  }, [proxies, search, sourceFilter, kindFilter, statusFilter, vpnAccountById])

  const hasFilter = Boolean(
    search.trim() || sourceFilter !== "all" || kindFilter !== "all" || statusFilter !== "all"
  )
  const totalPages = Math.max(1, Math.ceil(filteredProxies.length / pageSize))
  const safePage = Math.min(page, totalPages)
  const pagedProxies = useMemo(
    () => filteredProxies.slice((safePage - 1) * pageSize, safePage * pageSize),
    [filteredProxies, safePage, pageSize]
  )

  const allPageSelected =
    pagedProxies.length > 0 && pagedProxies.every((p) => selectedIds.has(p.id))

  const toggleSelectPage = (checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      for (const p of pagedProxies) {
        if (checked) next.add(p.id)
        else next.delete(p.id)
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

  const trimmedLimit = maxLimitInput.trim()
  const parsedLimit = /^\d+$/.test(trimmedLimit) ? Number(trimmedLimit) : NaN
  const limitValid = Number.isInteger(parsedLimit) && parsedLimit >= 1 && parsedLimit <= 1000
  const limitDirty = limitValid && parsedLimit !== maxAccountsPerProxy

  const handleSaveMaxLimit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!limitValid || savingLimit) return
    setSavingLimit(true)
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies/settings", {
        method: "PUT",
        body: { max_accounts_per_proxy: parsedLimit },
      })
      onApplied(r)
      toast.success(tr("toast_proxy_limit_saved", { n: r.max_accounts_per_proxy ?? parsedLimit }))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
      setMaxLimitInput(String(maxAccountsPerProxy))
    } finally {
      setSavingLimit(false)
    }
  }

  const trimmedSweep = sweepIntervalInput.trim()
  const parsedSweep = /^\d+$/.test(trimmedSweep) ? Number(trimmedSweep) : NaN
  const sweepValid = Number.isInteger(parsedSweep) && parsedSweep >= 1 && parsedSweep <= 1440
  const sweepDirty = sweepValid && parsedSweep !== sweepIntervalMinutes

  const handleSaveSweepInterval = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!sweepValid || savingSweep) return
    setSavingSweep(true)
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies/settings", {
        method: "PUT",
        body: { sweep_interval_minutes: parsedSweep },
      })
      onApplied(r)
      toast.success(tr("toast_proxy_sweep_saved", { n: r.sweep_interval_minutes ?? parsedSweep }))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
      setSweepIntervalInput(String(sweepIntervalMinutes))
    } finally {
      setSavingSweep(false)
    }
  }

  const handleToggleAutoSwitch = async (checked: boolean) => {
    if (savingAutoSwitch) return
    setSavingAutoSwitch(true)
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies/settings", {
        method: "PUT",
        body: { auto_switch_proxy: checked },
      })
      onApplied(r)
      const nextVal = typeof r.auto_switch_proxy === "boolean" ? r.auto_switch_proxy : checked
      if (
        (r.migrated_accounts?.length || 0) > 0 ||
        (r.restored_accounts?.length || 0) > 0 ||
        (r.disabled_accounts?.length || 0) > 0
      ) {
        await onRefreshPool()
      }
      toast.success(tr(nextVal ? "toast_proxy_auto_switch_on" : "toast_proxy_auto_switch_off"))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingAutoSwitch(false)
    }
  }

  const handleTestAll = async () => {
    setTestingAll(true)
    toast.info(tr("toast_proxy_test_all"))
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies/test-all", { method: "POST" })
      onApplied(r)
      const autoBad = r.auto_disabled_count || 0
      if (autoBad > 0 || (r.migrated_accounts?.length || 0) > 0 || (r.disabled_accounts?.length || 0) > 0) {
        await onRefreshPool()
      }
      if (autoBad > 0) {
        toast.warning(
          tr("toast_proxy_test_done_quarantine", {
            ok: r.ok_count || 0,
            total: r.tested_count || 0,
            bad: autoBad,
          })
        )
      } else {
        toast.success(tr("toast_proxy_test_done", { ok: r.ok_count || 0, total: r.tested_count || 0 }))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setTestingAll(false)
    }
  }

  const handleAutoAssign = async () => {
    setAssigning(true)
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies/auto-assign", {
        method: "POST",
        body: { only_unassigned: true, allow_sharing: true },
      })
      onApplied(r)
      await onRefreshPool()
      const assigned = r.assigned_count || 0
      const rem = r.remaining_unassigned || 0
      if (rem > 0) {
        toast.warning(tr("toast_auto_assign_partial", { assigned, rem }))
      } else {
        toast.success(tr("toast_auto_assign_done", { assigned, rem }))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setAssigning(false)
    }
  }

  const runBatchAction = async (action: "test" | "enable" | "disable" | "delete") => {
    const ids = Array.from(selectedIds)
    if (!ids.length || bulkBusy) return
    setBulkBusy(true)
    try {
      const r = await api<
        ProxyPoolResponse & {
          deleted_count?: number
          migrated_count?: number
          disabled_count?: number
          unbound_count?: number
          updated_count?: number
          skipped_busy?: string[]
        }
      >("/admin/proxies/batch", {
        method: "POST",
        body: { action, ids, force: true },
      })
      onApplied(r)
      setSelectedIds(new Set())
      if (
        (r.migrated_count || 0) > 0 ||
        (r.disabled_count || 0) > 0 ||
        (r.unbound_count || 0) > 0 ||
        (r.migrated_accounts?.length || 0) > 0 ||
        (r.disabled_accounts?.length || 0) > 0 ||
        (r.auto_disabled_count || 0) > 0
      ) {
        await onRefreshPool()
      }
      if (action === "delete") {
        const deleted = r.deleted_count || 0
        const migrated = r.migrated_count || 0
        const disabled = r.disabled_count || 0
        const skip = r.skipped_busy?.length || 0
        if (disabled > 0 && migrated > 0) {
          toast.warning(tr("toast_proxies_deleted_mixed", { deleted, migrated, disabled }))
        } else if (disabled > 0) {
          toast.warning(
            tr(autoSwitchProxy ? "toast_proxies_deleted_disabled" : "toast_proxies_deleted_disabled_no_switch", {
              deleted,
              disabled,
            })
          )
        } else if (skip === 0) {
          if (migrated > 0) {
            toast.success(tr("toast_proxies_deleted_migrated", { deleted, migrated }))
          } else {
            toast.success(
              tr("toast_bulk_proxies_deleted", {
                deleted,
                unbound: r.unbound_count || 0,
              })
            )
          }
        }
        if (skip > 0) {
          toast.warning(tr("toast_bulk_proxies_deleted_skip", { deleted, skip }))
        }
      } else if (action === "test") {
        const autoBad = r.auto_disabled_count || 0
        if (autoBad > 0) {
          toast.warning(
            tr("toast_proxy_test_done_quarantine", {
              ok: r.ok_count || 0,
              total: r.tested_count || 0,
              bad: autoBad,
            })
          )
        } else {
          toast.success(tr("toast_proxy_test_done", { ok: r.ok_count || 0, total: r.tested_count || 0 }))
        }
      } else {
        toast.success(tr("toast_bulk_proxies_updated", { n: r.updated_count || 0 }))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBulkBusy(false)
    }
  }

  const handleToggle = async (p: ProxyPoolEntry, enabled: boolean) => {
    setTestingId(p.id)
    try {
      const r = await api<ProxyPoolResponse>(`/admin/proxies/${encodeURIComponent(p.id)}`, {
        method: "PATCH",
        body: { enabled },
      })
      onApplied(r)
      const st = r.proxy?.status || {}
      if (enabled && st.auto_disabled) {
        if ((r.migrated_accounts?.length || 0) > 0 || (r.disabled_accounts?.length || 0) > 0) {
          await onRefreshPool()
        }
        toast.warning(tr("toast_proxy_auto_disabled", { err: translateServerMessage(st.error || "Error", lang) }))
      } else {
        toast.success(enabled ? tr("toast_enabled") : tr("toast_disabled"))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
      await onRefresh()
    } finally {
      setTestingId((cur) => (cur === p.id ? null : cur))
    }
  }

  const handleTestOne = async (p: ProxyPoolEntry) => {
    setTestingId(p.id)
    try {
      const r = await api<ProxyPoolResponse>(`/admin/proxies/${encodeURIComponent(p.id)}/test`, {
        method: "POST",
      })
      onApplied(r)
      const st = r.proxy?.status || {}
      if (st.auto_disabled || (r.migrated_accounts?.length || 0) > 0 || (r.disabled_accounts?.length || 0) > 0) {
        await onRefreshPool()
      }
      if (r.ok) {
        toast.success(`${st.exit_ip || "OK"} (${st.latency_ms || 0}ms)`)
      } else if (st.auto_disabled) {
        toast.warning(tr("toast_proxy_auto_disabled", { err: translateServerMessage(st.error || "Error", lang) }))
      } else {
        toast.error(translateServerMessage(st.error || "Error", lang))
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setTestingId(null)
    }
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label={tr("stat_proxies")} value={stats.total ?? proxies.length} icon={Globe} tone="info" />
        <StatCard label={tr("stat_ok")} value={stats.healthy ?? 0} icon={CheckCircle2} tone="success" />
        <StatCard label={tr("stat_wg")} value={stats.wireguard ?? 0} icon={Shield} tone="purple" />
        <StatCard label={tr("stat_bound")} value={stats.bound_accounts ?? 0} icon={Link2} tone="warning" />
      </div>

      <div className="rounded-xl border bg-card shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2.5 border-b px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            {!wireproxyAvailable && (
              <Badge variant="destructive" className="font-normal">
                {tr("wg_missing")}
              </Badge>
            )}
            <Button type="button" variant="outline" size="sm" onClick={onOpenVpnTab}>
              <ShieldCheck className="size-3.5 text-primary" />
              {`${tr("tab_vpn_accounts")} (${vpnAccounts.length})`}
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <form
              onSubmit={(e) => void handleSaveMaxLimit(e)}
              className="flex items-center gap-1.5 rounded-md border bg-muted/30 px-2 py-1"
              data-testid="proxy-max-limit-form"
            >
              <label htmlFor="proxy-max-limit-input" className="text-xs text-muted-foreground whitespace-nowrap">
                {tr("label_max_acc_per_proxy")}
              </label>
              <Input
                id="proxy-max-limit-input"
                data-testid="proxy-max-limit-input"
                type="number"
                min={1}
                max={1000}
                step={1}
                value={maxLimitInput}
                onChange={(e) => setMaxLimitInput(e.target.value)}
                className="h-6 w-16 px-1.5 font-mono text-xs text-center"
              />
              <Button
                type="submit"
                variant="secondary"
                size="xs"
                data-testid="proxy-max-limit-save"
                disabled={savingLimit || !limitDirty}
              >
                {tr("btn_save")}
              </Button>
            </form>
            <form
              onSubmit={(e) => void handleSaveSweepInterval(e)}
              className="flex items-center gap-1.5 rounded-md border bg-muted/30 px-2 py-1"
              title={tr("proxy_sweep_interval_hint")}
              data-testid="proxy-sweep-interval-form"
            >
              <label htmlFor="proxy-sweep-interval-input" className="text-xs text-muted-foreground whitespace-nowrap">
                {tr("label_proxy_sweep_interval")}
              </label>
              <Input
                id="proxy-sweep-interval-input"
                data-testid="proxy-sweep-interval-input"
                type="number"
                min={1}
                max={1440}
                step={1}
                value={sweepIntervalInput}
                onChange={(e) => setSweepIntervalInput(e.target.value)}
                className="h-6 w-16 px-1.5 font-mono text-xs text-center"
              />
              <Button
                type="submit"
                variant="secondary"
                size="xs"
                data-testid="proxy-sweep-interval-save"
                disabled={savingSweep || !sweepDirty}
              >
                {tr("btn_save")}
              </Button>
            </form>
            <Tooltip>
              <TooltipTrigger asChild>
                <div
                  className="flex items-center gap-2 rounded-md border bg-muted/30 px-2 py-1 min-h-8"
                  data-testid="proxy-auto-switch-control"
                >
                  <label
                    htmlFor="proxy-auto-switch-toggle"
                    className="text-xs text-muted-foreground whitespace-nowrap cursor-pointer select-none"
                  >
                    {tr("label_proxy_auto_switch")}
                  </label>
                  <Switch
                    id="proxy-auto-switch-toggle"
                    data-testid="proxy-auto-switch-toggle"
                    checked={autoSwitchProxy}
                    disabled={savingAutoSwitch}
                    onCheckedChange={(checked) => void handleToggleAutoSwitch(checked)}
                    aria-label={tr("label_proxy_auto_switch")}
                  />
                </div>
              </TooltipTrigger>
              <TooltipContent className="max-w-xs">{tr("proxy_auto_switch_hint")}</TooltipContent>
            </Tooltip>
            <Button type="button" size="sm" onClick={onOpenAddProxy}>
              <Plus className="size-3.5" />
              {tr("btn_add_proxy")}
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={testingAll} onClick={() => void handleTestAll()}>
              <Zap className="size-3.5" />
              {tr("btn_test_all")}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={assigning}
              onClick={() => void handleAutoAssign()}
              title={tr("btn_auto_assign_hint", { n: maxAccountsPerProxy })}
              data-testid="btn-auto-assign"
            >
              <Link2 className="size-3.5" />
              {tr("btn_auto_assign")}
            </Button>
            <Button type="button" variant="ghost" size="icon" onClick={() => void onRefresh()} title={tr("btn_refresh")}>
              <RefreshCw className="size-3.5" />
            </Button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 border-b bg-muted/20 px-4 py-2.5" data-testid="proxy-filter-bar">
          <div className="relative flex-1 min-w-[200px] max-w-sm">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={tr("proxy_search_placeholder")}
              className="h-8 pl-8 text-xs"
              data-testid="proxy-search-input"
            />
          </div>

          <Select value={sourceFilter} onValueChange={onSourceFilterChange}>
            <SelectTrigger size="sm" className="h-8 w-[180px] text-xs" data-testid="proxy-source-filter">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{tr("proxy_filter_source_all")}</SelectItem>
              {vpnLinkedCount > 0 && (
                <SelectItem value="vpn">{tr("proxy_filter_source_vpn", { n: vpnLinkedCount })}</SelectItem>
              )}
              {vpnAccounts.map((acc) => {
                const cnt = proxies.filter((p) => p.vpn_account_id === acc.id).length
                return (
                  <SelectItem key={acc.id} value={acc.id}>
                    {`${acc.label} (${cnt})`}
                  </SelectItem>
                )
              })}
              {manualCount > 0 && (
                <SelectItem value="manual">{tr("vpn_filter_manual", { n: manualCount })}</SelectItem>
              )}
            </SelectContent>
          </Select>

          <Select
            value={kindFilter}
            onValueChange={(v) => setKindFilter(v as "all" | "wireguard" | "http" | "socks5")}
          >
            <SelectTrigger size="sm" className="h-8 w-[132px] text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{tr("proxy_filter_kind_all")}</SelectItem>
              <SelectItem value="wireguard">WireGuard</SelectItem>
              <SelectItem value="http">HTTP</SelectItem>
              <SelectItem value="socks5">SOCKS5</SelectItem>
            </SelectContent>
          </Select>

          <Select
            value={statusFilter}
            onValueChange={(v) => setStatusFilter(v as "all" | "ok" | "bad" | "disabled" | "untested")}
          >
            <SelectTrigger size="sm" className="h-8 w-[158px] text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{tr("proxy_filter_status_all")}</SelectItem>
              <SelectItem value="ok">{tr("proxy_filter_status_ok")}</SelectItem>
              <SelectItem value="bad">{tr("proxy_filter_status_bad")}</SelectItem>
              <SelectItem value="disabled">{tr("proxy_filter_status_disabled")}</SelectItem>
              <SelectItem value="untested">{tr("proxy_filter_status_untested")}</SelectItem>
            </SelectContent>
          </Select>

          {hasFilter && (
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => {
                setSearch("")
                onSourceFilterChange("all")
                setKindFilter("all")
                setStatusFilter("all")
              }}
            >
              {tr("btn_reset_filters")}
            </Button>
          )}
        </div>

        {selectedIds.size > 0 && (
          <div
            className="flex flex-wrap items-center justify-between gap-2 border-b bg-primary/5 px-4 py-2 text-xs"
            data-testid="proxy-bulk-bar"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{tr("bulk_selected", { n: selectedIds.size })}</span>
              {filteredProxies.length > pagedProxies.length && selectedIds.size < filteredProxies.length && (
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  onClick={() => setSelectedIds(new Set(filteredProxies.map((p) => p.id)))}
                >
                  {tr("btn_select_all_filtered", { n: filteredProxies.length })}
                </Button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                type="button"
                size="xs"
                variant="outline"
                disabled={bulkBusy}
                onClick={() => void runBatchAction("test")}
              >
                {bulkBusy ? <Loader2 className="size-3 animate-spin" /> : <Play className="size-3" />}
                {tr("btn_bulk_test")}
              </Button>
              <Button
                type="button"
                size="xs"
                variant="outline"
                disabled={bulkBusy}
                onClick={() => void runBatchAction("enable")}
              >
                <Power className="size-3" />
                {tr("btn_bulk_enable")}
              </Button>
              <Button
                type="button"
                size="xs"
                variant="outline"
                disabled={bulkBusy}
                onClick={() => void runBatchAction("disable")}
              >
                <PowerOff className="size-3" />
                {tr("btn_bulk_disable")}
              </Button>
              <Button
                type="button"
                size="xs"
                variant="destructive"
                disabled={bulkBusy}
                onClick={() =>
                  onConfirm({
                    title: tr("confirm_title"),
                    message: tr(
                      autoSwitchProxy ? "confirm_bulk_delete_proxies" : "confirm_bulk_delete_proxies_no_switch",
                      { n: selectedIds.size }
                    ),
                    confirmLabel: tr("btn_delete"),
                    cancelLabel: tr("btn_cancel"),
                    destructive: true,
                    onConfirm: () => runBatchAction("delete"),
                  })
                }
              >
                <Trash2 className="size-3" />
                {tr("btn_bulk_delete")}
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
              <TableHead>{tr("col_name")}</TableHead>
              <TableHead>{tr("col_type")}</TableHead>
              <TableHead>{tr("col_address")}</TableHead>
              <TableHead>{tr("col_egress")}</TableHead>
              <TableHead>{tr("col_status")}</TableHead>
              <TableHead>{tr("col_bound")}</TableHead>
              <TableHead>{tr("col_enabled")}</TableHead>
              <TableHead className="text-right">{tr("col_actions")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {!pagedProxies.length ? (
              <TableRow>
                <TableCell colSpan={9} className="py-12 text-center text-muted-foreground">
                  {proxies.length === 0 ? (
                    <div className="flex flex-col items-center gap-2.5">
                      <span>{tr("empty_proxies")}</span>
                      <Button type="button" size="xs" variant="secondary" onClick={onOpenVpnTab}>
                        <ShieldCheck className="size-3.5 text-primary" />
                        {tr("proxy_empty_vpn_cta")}
                      </Button>
                    </div>
                  ) : (
                    tr("empty_proxies_filtered")
                  )}
                </TableCell>
              </TableRow>
            ) : (
              pagedProxies.map((p) => {
                const st = p.status || {}
                const bound = p.assigned_accounts || []
                const loc = [st.city, st.country].filter(Boolean).join(", ")
                const lat = typeof st.latency_ms === "number" ? `${st.latency_ms}ms` : ""
                const metaLine = st.ok === true ? loc : [loc, lat].filter(Boolean).join(", ")
                const kindVariant =
                  p.kind === "wireguard" ? "purple" : p.kind === "socks5" ? "info" : "secondary"
                const linkedVpn = p.vpn_account_id ? vpnAccountById.get(p.vpn_account_id) : undefined
                const showMultiAccountHint =
                  Boolean(p.vpn_provider && linkedVpn && (providerCounts[p.vpn_provider] || 0) > 1)
                const vpnTip = linkedVpn
                  ? p.vpn_key_name
                    ? tr("vpn_proxy_source_tip", { account: linkedVpn.label, key: p.vpn_key_name })
                    : tr("vpn_proxy_source_tip_nokey", { account: linkedVpn.label })
                  : ""
                const isRegionBlocked =
                  st.muse_geo_ok === false ||
                  st.quality_code === "unsupported_region" ||
                  st.quality_code === "geo_mismatch" ||
                  st.quality_code === "muse_geo_blocked"

                let statusBadge = <Badge variant="secondary">{tr("status_untested")}</Badge>
                if (p.kind === "wireguard" && p.enabled && !p.running) {
                  statusBadge = <Badge variant="destructive">{tr("status_stopped")}</Badge>
                } else if (st.ok === true) {
                  statusBadge = (
                    <Badge variant="success">
                      {lat ? `${tr("proxy_status_ok")} (${lat})` : tr("proxy_status_ok")}
                    </Badge>
                  )
                } else if (st.ok === false) {
                  statusBadge = isRegionBlocked ? (
                    <Badge variant="destructive">{tr("proxy_status_region_blocked")}</Badge>
                  ) : (
                    <Badge variant={p.enabled === false ? "destructive" : "warning"}>
                      {tr("proxy_status_temp_error")}
                    </Badge>
                  )
                } else if (p.kind === "wireguard" && p.running) {
                  statusBadge = <Badge variant="info">{tr("status_running")}</Badge>
                }

                return (
                  <TableRow key={p.id}>
                    <TableCell>
                      <Checkbox
                        checked={selectedIds.has(p.id)}
                        onCheckedChange={(v) => toggleSelectOne(p.id, v === true)}
                        aria-label={p.name}
                      />
                    </TableCell>
                    <TableCell>
                      <div
                        className="font-medium whitespace-nowrap max-w-[160px] truncate"
                        title={`${p.name} (ID: ${p.id})`}
                      >
                        {p.name}
                      </div>
                    </TableCell>
                    <TableCell>
                      {p.kind === "wireguard" && p.vpn_provider ? (
                        <div className="flex flex-col gap-0.5">
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Badge
                                variant={p.vpn_provider === "surfshark" ? "info" : "purple"}
                                className="cursor-default"
                              >
                                {p.vpn_provider === "surfshark"
                                  ? "Surfshark"
                                  : p.vpn_provider === "proton"
                                    ? "Proton"
                                    : p.vpn_provider}
                              </Badge>
                            </TooltipTrigger>
                            <TooltipContent>{vpnTip || "WireGuard"}</TooltipContent>
                          </Tooltip>
                          {showMultiAccountHint && linkedVpn && (
                            <span className="text-[10px] text-muted-foreground max-w-[120px] truncate">
                              {linkedVpn.label}
                            </span>
                          )}
                        </div>
                      ) : (
                        <Badge variant={kindVariant}>
                          {p.kind === "wireguard" ? "WireGuard" : String(p.kind || "http").toUpperCase()}
                        </Badge>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1">
                        <span className="font-mono text-xs">{p.server}</span>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-xs"
                          onClick={() => {
                            void copyToClipboard(p.server)
                              .then(() => toast.success(tr("toast_copied")))
                              .catch(() => toast.error(tr("toast_copy_fail")))
                          }}
                          title={tr("btn_copy")}
                        >
                          <Copy className="size-3" />
                        </Button>
                      </div>
                      {p.endpoint && (
                        <div className="font-mono text-[10px] text-muted-foreground mt-0.5">{p.endpoint}</div>
                      )}
                    </TableCell>
                    <TableCell>
                      {st.exit_ip && <div className="font-mono">{st.exit_ip}</div>}
                      {metaLine && <div className="text-[11px] text-muted-foreground">{metaLine}</div>}
                      {!st.ok && st.error && (
                        <div className="flex items-start gap-1 max-w-[220px]">
                          <span className="text-[11px] text-red-500 break-words flex-1 min-w-0">
                            {translateServerMessage(st.error, lang)}
                          </span>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-xs"
                            className="shrink-0 text-muted-foreground hover:text-foreground"
                            data-testid="btn-copy-proxy-error"
                            onClick={async () => {
                              try {
                                await copyToClipboard(
                                  formatProxyErrorReport(p, translateServerMessage(st.error, lang))
                                )
                                toast.success(tr("toast_error_copied"))
                              } catch {
                                toast.error(tr("toast_copy_fail"))
                              }
                            }}
                            title={tr("btn_copy_error")}
                            aria-label={tr("btn_copy_error")}
                          >
                            <Copy className="size-3" />
                          </Button>
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1">
                        {st.ok === true && (st.muse_geo_ok === true || st.muse_reachable === true) ? (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className="inline-flex cursor-default">{statusBadge}</span>
                            </TooltipTrigger>
                            <TooltipContent>{tr("badge_muse_ok")}</TooltipContent>
                          </Tooltip>
                        ) : (
                          statusBadge
                        )}
                        {st.auto_disabled === true && p.enabled === false && (
                          <Badge variant="warning" className="text-[10px] font-normal">
                            {tr("badge_auto_disabled")}
                          </Badge>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1">
                        <Badge variant={bound.length >= maxAccountsPerProxy ? "destructive" : "secondary"}>
                          {bound.length}/{maxAccountsPerProxy}
                        </Badge>
                        {bound.slice(0, 2).map((b) => (
                          <Badge key={b.id} variant="outline" className="font-normal max-w-[140px] truncate">
                            {b.label}
                          </Badge>
                        ))}
                        {bound.length > 2 && (
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Badge variant="outline" className="font-mono text-[10px] cursor-default">
                                {`+${bound.length - 2}`}
                              </Badge>
                            </TooltipTrigger>
                            <TooltipContent>{bound.map((b) => b.label).join("\n")}</TooltipContent>
                          </Tooltip>
                        )}
                      </div>
                    </TableCell>
                    <TableCell>
                      <Switch
                        checked={p.enabled !== false}
                        disabled={testingId === p.id}
                        onCheckedChange={(checked) => void handleToggle(p, checked)}
                        aria-label={p.name}
                      />
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          disabled={testingId === p.id}
                          onClick={() => void handleTestOne(p)}
                          title={tr("btn_test")}
                        >
                          <Play className="size-3" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          onClick={() =>
                            onPrompt({
                              title: tr("dlg_rename_title"),
                              label: tr("label_new_name"),
                              initialValue: p.name,
                              submitLabel: tr("btn_save"),
                              cancelLabel: tr("btn_cancel"),
                              onSubmit: async (name) => {
                                const r = await api<ProxyPoolResponse>(
                                  `/admin/proxies/${encodeURIComponent(p.id)}`,
                                  { method: "PATCH", body: { name } }
                                )
                                onApplied(r)
                                toast.success(tr("toast_updated"))
                              },
                            })
                          }
                          title={tr("btn_rename")}
                        >
                          <Pencil className="size-3" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          className="text-red-500 hover:text-red-500 hover:bg-red-500/10"
                          onClick={() =>
                            onConfirm({
                              title: tr("confirm_title"),
                              message:
                                bound.length > 0
                                  ? tr(
                                      autoSwitchProxy
                                        ? "confirm_delete_proxy_bound"
                                        : "confirm_delete_proxy_bound_no_switch",
                                      { name: p.name, n: bound.length }
                                    )
                                  : tr("confirm_delete_proxy", { name: p.name }),
                              confirmLabel: tr("btn_delete"),
                              cancelLabel: tr("btn_cancel"),
                              destructive: true,
                              onConfirm: async () => {
                                const r = await api<
                                  ProxyPoolResponse & {
                                    migrated_count?: number
                                    disabled_count?: number
                                    unbound_count?: number
                                  }
                                >(
                                  `/admin/proxies/${encodeURIComponent(p.id)}?force=true`,
                                  { method: "DELETE" }
                                )
                                onApplied(r)
                                const migrated = Number(r.migrated_count || 0)
                                const disabled = Number(r.disabled_count || 0)
                                if (bound.length > 0 || migrated > 0 || disabled > 0 || (r.unbound_count || 0) > 0) {
                                  await onRefreshPool()
                                }
                                if (disabled > 0 && migrated > 0) {
                                  toast.warning(tr("toast_proxies_deleted_mixed", { deleted: 1, migrated, disabled }))
                                } else if (disabled > 0) {
                                  toast.warning(
                                    tr(
                                      autoSwitchProxy
                                        ? "toast_proxies_deleted_disabled"
                                        : "toast_proxies_deleted_disabled_no_switch",
                                      { deleted: 1, disabled }
                                    )
                                  )
                                } else if (migrated > 0) {
                                  toast.success(tr("toast_proxies_deleted_migrated", { deleted: 1, migrated }))
                                } else {
                                  toast.success(tr("toast_deleted"))
                                }
                              },
                            })
                          }
                          title={tr("btn_delete")}
                        >
                          <Trash2 className="size-3" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>

        {filteredProxies.length > 0 && (
          <div className="border-t px-4 py-2.5">
            <PaginationBar
              total={filteredProxies.length}
              allTotal={proxies.length}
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
    </div>
  )
}

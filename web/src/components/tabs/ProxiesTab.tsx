import { useEffect, useState } from "react"
import {
  CheckCircle2,
  Copy,
  Globe,
  Link2,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Shield,
  Trash2,
  Zap,
} from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState, TextPromptState } from "@/components/ConfirmDialog"
import { StatCard } from "@/components/StatCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Switch } from "@/components/ui/switch"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { ApiFn } from "@/lib/api"
import { formatProxyErrorReport } from "@/lib/diagnostics"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import type { Lang, ProxyPoolEntry, ProxyPoolResponse } from "@/lib/types"
import { copyToClipboard } from "@/lib/utils"

interface ProxiesTabProps {
  proxies: ProxyPoolEntry[]
  stats: NonNullable<ProxyPoolResponse["stats"]>
  wireproxyAvailable: boolean
  portRange: [number, number]
  maxAccountsPerProxy: number
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenAddProxy: () => void
  onApplied: (payload: ProxyPoolResponse) => void
  onRefresh: () => Promise<void> | void
  onRefreshPool: () => Promise<void> | void
  onConfirm: (cfg: ConfirmState) => void
  onPrompt: (cfg: TextPromptState) => void
}

export function ProxiesTab({
  proxies,
  stats,
  wireproxyAvailable,
  maxAccountsPerProxy,
  lang,
  api,
  tr,
  onOpenAddProxy,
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

  useEffect(() => {
    setMaxLimitInput(String(maxAccountsPerProxy))
  }, [maxAccountsPerProxy])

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

        <Table>
          <TableHeader>
            <TableRow>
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
            {!proxies.length ? (
              <TableRow>
                <TableCell colSpan={8} className="py-12 text-center text-muted-foreground">
                  {tr("empty_proxies")}
                </TableCell>
              </TableRow>
            ) : (
              proxies.map((p) => {
                const st = p.status || {}
                const bound = p.assigned_accounts || []
                const loc = [st.city, st.country].filter(Boolean).join(", ")
                const lat = typeof st.latency_ms === "number" ? `${st.latency_ms}ms` : ""
                const metaLine = [loc, lat].filter(Boolean).join(", ")
                const kindVariant =
                  p.kind === "wireguard" ? "purple" : p.kind === "socks5" ? "info" : "secondary"

                let statusBadge = <Badge variant="secondary">{tr("status_untested")}</Badge>
                if (p.kind === "wireguard" && p.enabled && !p.running) {
                  statusBadge = <Badge variant="destructive">{tr("status_stopped")}</Badge>
                } else if (st.ok === true) {
                  statusBadge = <Badge variant="success">{tr("status_ok")}</Badge>
                } else if (st.ok === false) {
                  statusBadge = <Badge variant="destructive">{tr("status_bad")}</Badge>
                } else if (p.kind === "wireguard" && p.running) {
                  statusBadge = <Badge variant="info">{tr("status_running")}</Badge>
                }

                return (
                  <TableRow key={p.id}>
                    <TableCell>
                      <div className="font-medium" title={`ID: ${p.id}`}>{p.name}</div>
                    </TableCell>
                    <TableCell>
                      <Badge variant={kindVariant}>
                        {p.kind === "wireguard" ? "WireGuard" : String(p.kind || "http").toUpperCase()}
                      </Badge>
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
                                  ? tr("confirm_delete_proxy_bound", { name: p.name, n: bound.length })
                                  : tr("confirm_delete_proxy", { name: p.name }),
                              confirmLabel: tr("btn_delete"),
                              cancelLabel: tr("btn_cancel"),
                              destructive: true,
                              onConfirm: async () => {
                                const r = await api<ProxyPoolResponse>(
                                  `/admin/proxies/${encodeURIComponent(p.id)}?force=true`,
                                  { method: "DELETE" }
                                )
                                onApplied(r)
                                if (bound.length > 0) await onRefreshPool()
                                toast.success(tr("toast_deleted"))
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
      </div>
    </div>
  )
}

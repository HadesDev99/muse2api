import { useEffect, useRef, useState } from "react"
import { Copy, Download, RefreshCw } from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState } from "@/components/ConfirmDialog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Account, InviteRow, Lang } from "@/lib/types"
import { copyToClipboard } from "@/lib/utils"

interface InviteDialogProps {
  open: boolean
  accounts: Account[]
  apiKey: string
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenChange: (open: boolean) => void
  onRefreshPool: () => Promise<void> | void
  onConfirm: (cfg: ConfirmState) => void
}

function isRowAvailable(row: InviteRow): boolean {
  if (!row.code) return false
  if (String(row.invite_state || "").toUpperCase() === "EXHAUSTED") return false
  if (row.uses_remaining != null && Number(row.uses_remaining) <= 0) return false
  return true
}

export function InviteDialog({
  open,
  accounts,
  apiKey,
  lang,
  api,
  tr,
  onOpenChange,
  onRefreshPool,
  onConfirm,
}: InviteDialogProps) {
  const [rows, setRows] = useState<InviteRow[]>([])
  const [onlyAvail, setOnlyAvail] = usePersistedState<boolean>(
    "muse2api_invites_only_avail",
    false,
    (v): v is boolean => typeof v === "boolean"
  )
  const [busyBatch, setBusyBatch] = useState(false)
  const [busyRowId, setBusyRowId] = useState<string | null>(null)

  const accountsRef = useRef(accounts)
  accountsRef.current = accounts

  useEffect(() => {
    if (!open) return
    setRows((prev) => {
      const prevMap = new Map(prev.map((r) => [r.id, r]))
      return accountsRef.current.map((a) => {
        const inv = a.invite || {}
        const old = prevMap.get(a.id)
        return {
          id: a.id,
          label: a.label || a.id,
          enabled: a.enabled !== false,
          invite_state: inv.invite_state ?? old?.invite_state ?? null,
          code: inv.code ?? old?.code ?? null,
          uses_remaining: inv.uses_remaining ?? old?.uses_remaining ?? null,
          max_uses: inv.max_uses ?? old?.max_uses ?? null,
          has_redeemed_invite_code: inv.has_redeemed_invite_code ?? old?.has_redeemed_invite_code ?? null,
          invite_link: inv.invite_link || old?.invite_link || "https://muse.ai/join",
          checked_at: inv.checked_at ?? old?.checked_at ?? null,
          error: old?.error ?? null,
        }
      })
    })
  }, [open])

  const availRows = rows.filter(isRowAvailable)
  const visibleRows = onlyAvail ? availRows : rows
  const totalRem = availRows.reduce((sum, r) => sum + Math.max(0, Number(r.uses_remaining || 0)), 0)

  const runBatch = async (force: boolean) => {
    setBusyBatch(true)
    try {
      const r = await api<{ items?: InviteRow[] }>(`/admin/invites/refresh?force=${force ? "true" : "false"}`, {
        method: "POST",
      })
      if (r.items) setRows(r.items)
      toast.success(tr("toast_updated"))
      await onRefreshPool()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusyBatch(false)
    }
  }

  const fetchOne = async (aid: string, force: boolean) => {
    setBusyRowId(aid)
    try {
      const r = await api<{
        label?: string
        enabled?: boolean
        cached?: boolean
        invite?: Account["invite"]
      }>(`/admin/accounts/${encodeURIComponent(aid)}/invite?force=${force ? "true" : "false"}`, {
        method: "POST",
      })
      const inv = r.invite || {}
      setRows((prev) =>
        prev.map((item) =>
          item.id === aid
            ? {
                ...item,
                label: r.label || item.label,
                enabled: r.enabled !== false,
                invite_state: inv.invite_state || null,
                code: inv.code || null,
                uses_remaining: inv.uses_remaining ?? null,
                max_uses: inv.max_uses ?? null,
                has_redeemed_invite_code: inv.has_redeemed_invite_code ?? null,
                checked_at: inv.checked_at || null,
                error: null,
              }
            : item
        )
      )
      toast.success(tr("toast_updated"))
      if (!r.cached) await onRefreshPool()
    } catch (err) {
      const msg = err instanceof Error ? err.message : "Error"
      setRows((prev) => prev.map((item) => (item.id === aid ? { ...item, error: msg } : item)))
      toast.error(msg)
    } finally {
      setBusyRowId(null)
    }
  }

  const handleExport = async (fmt: "txt" | "csv") => {
    const url = `/admin/invites/export?format=${fmt}&only_available=${onlyAvail ? "true" : "false"}`
    try {
      const resp = await fetch(url, {
        credentials: "same-origin",
        headers: apiKey ? { Authorization: `Bearer ${apiKey}` } : {},
      })
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const blob = await resp.blob()
      const link = document.createElement("a")
      link.href = URL.createObjectURL(blob)
      link.download = fmt === "csv" ? "muse2api-invites.csv" : "muse2api-invites.txt"
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(link.href), 1500)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="flex flex-col sm:max-w-5xl xl:max-w-6xl h-[min(88dvh,56rem)] max-h-[88dvh] overflow-hidden"
        data-testid="invite-dialog"
      >
        <DialogHeader className="shrink-0">
          <DialogTitle className="text-lg">{tr("dlg_invite_title")}</DialogTitle>
        </DialogHeader>

        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Button type="button" size="sm" disabled={busyBatch} onClick={() => void runBatch(false)}>
            <RefreshCw className={`size-3.5 ${busyBatch ? "animate-spin" : ""}`} />
            {tr("btn_fetch_missing")}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busyBatch}
            onClick={() =>
              onConfirm({
                title: tr("confirm_title"),
                message: tr("confirm_force_invites"),
                confirmLabel: tr("btn_force_all"),
                cancelLabel: tr("btn_cancel"),
                onConfirm: () => runBatch(true),
              })
            }
          >
            {tr("btn_force_all")}
          </Button>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => {
              const codes = availRows.map((r) => r.code).filter(Boolean).join("\n")
              if (!codes) return
              void copyToClipboard(codes)
                .then(() => toast.success(tr("toast_copied")))
                .catch(() => toast.error(tr("toast_copy_fail")))
            }}
          >
            <Copy className="size-3.5" />
            {tr("btn_copy_avail")}
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={() => void handleExport("txt")}>
            <Download className="size-3.5" />
            {tr("btn_export_txt")}
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={() => void handleExport("csv")}>
            <Download className="size-3.5" />
            {tr("btn_export_csv")}
          </Button>
          <label className="ml-auto flex items-center gap-2 text-[13px] cursor-pointer">
            <Checkbox checked={onlyAvail} onCheckedChange={(v) => setOnlyAvail(v === true)} />
            <span>{tr("opt_only_avail")}</span>
          </label>
        </div>

        <div className="shrink-0 text-[13px] text-muted-foreground tabular-nums">
          {tr("invite_summary", { total: rows.length, avail: availRows.length, rem: totalRem })}
        </div>

        <div
          data-slot="table-container"
          className="min-h-0 min-w-0 flex-1 overflow-auto rounded-lg border"
        >
          <table data-slot="table" className="w-full caption-bottom text-[13px]">
            <TableHeader className="sticky top-0 z-10 bg-muted [&_tr]:border-b-0 [&_th]:h-10 [&_th]:px-3.5 [&_th]:text-xs [&_th]:shadow-[inset_0_-1px_0_var(--border)]">
              <TableRow className="hover:bg-transparent">
                <TableHead className="min-w-[240px]">{tr("col_account")}</TableHead>
                <TableHead>{tr("col_code")}</TableHead>
                <TableHead>{tr("col_remaining")}</TableHead>
                <TableHead>{tr("col_status")}</TableHead>
                <TableHead>{tr("col_redeemed")}</TableHead>
                <TableHead className="text-right">{tr("col_actions")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {!visibleRows.length ? (
                <TableRow>
                  <TableCell colSpan={6} className="py-12 text-center text-muted-foreground">
                    {tr("empty_filtered")}
                  </TableCell>
                </TableRow>
              ) : (
                visibleRows.map((r) => {
                  const avail = isRowAvailable(r)
                  const cached = Boolean(r.checked_at || r.invite_state || r.code)
                  return (
                    <TableRow key={r.id}>
                      <TableCell className="px-3.5 py-2.5">
                        <div className="max-w-[400px] truncate font-medium text-foreground" title={r.label}>
                          {r.label}
                        </div>
                        <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">{r.id}</div>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono whitespace-nowrap">
                        {r.code ? (
                          <code className="rounded bg-muted px-2 py-0.5 text-[13px] font-semibold tracking-wider text-foreground">
                            {r.code}
                          </code>
                        ) : (
                          <span className="text-muted-foreground">{tr("ai_none")}</span>
                        )}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono tabular-nums whitespace-nowrap">
                        {r.uses_remaining != null && r.max_uses != null
                          ? `${r.uses_remaining}/${r.max_uses}`
                          : ""}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        {r.error ? (
                          <Badge variant="destructive" title={translateServerMessage(r.error, lang)}>
                            {tr("status_bad")}
                          </Badge>
                        ) : avail ? (
                          <Badge variant="success">{tr("invite_avail")}</Badge>
                        ) : String(r.invite_state || "").toUpperCase() === "EXHAUSTED" ? (
                          <Badge variant="destructive">{tr("invite_exhausted")}</Badge>
                        ) : (
                          <Badge variant="warning">{tr("invite_unread")}</Badge>
                        )}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        {r.has_redeemed_invite_code === true
                          ? tr("yes")
                          : r.has_redeemed_invite_code === false
                            ? tr("no")
                            : ""}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        <div className="flex items-center justify-end gap-1.5">
                          {r.code && (
                            <Button
                              type="button"
                              variant="outline"
                              size="xs"
                              onClick={() => {
                                void copyToClipboard(r.code || "")
                                  .then(() => toast.success(tr("toast_copied")))
                                  .catch(() => toast.error(tr("toast_copy_fail")))
                              }}
                            >
                              {tr("btn_copy")}
                            </Button>
                          )}
                          <Button
                            type="button"
                            variant={cached ? "outline" : "default"}
                            size="xs"
                            disabled={busyRowId === r.id}
                            onClick={() => void fetchOne(r.id, cached)}
                          >
                            {cached ? tr("btn_refresh") : tr("invite_fetch")}
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  )
                })
              )}
            </TableBody>
          </table>
        </div>

        <DialogFooter className="shrink-0">
          <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
            {tr("btn_close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

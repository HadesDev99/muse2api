import { useEffect, useRef, useState } from "react"
import { ClipboardPaste, ExternalLink, Image as ImageIcon, Play, SkipForward, Square, Trash2 } from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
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
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { AutoImportJob, AutoImportRow, Lang, ProxyPoolEntry } from "@/lib/types"
import { isProxyEligible } from "@/lib/utils"

const DEMO_LINE = "demo.user@example.com|DemoPass123!|JBSWY3DPEHPK3PXP"

interface AutoImportDialogProps {
  open: boolean
  proxies: ProxyPoolEntry[]
  maxAccountsPerProxy: number
  defaultConcurrency?: number
  apiKey: string
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenChange: (open: boolean) => void
  onRefreshData: () => Promise<void> | void
  onPreviewImage: (title: string, blobUrl: string) => void
  onJobChange?: (job: AutoImportJob | null) => void
}

interface ParsedItem {
  email: string
  has_2fa?: boolean
  has_email_otp?: boolean
  existing_id?: string | null
  proxy?: { server: string } | null
}

export function AutoImportDialog({
  open,
  proxies,
  maxAccountsPerProxy,
  defaultConcurrency = 3,
  apiKey,
  lang,
  api,
  tr,
  onOpenChange,
  onRefreshData,
  onPreviewImage,
  onJobChange,
}: AutoImportDialogProps) {
  const [lines, setLines] = useState("")
  const [upsert, setUpsert] = usePersistedState<boolean>(
    "muse2api_ai_upsert",
    true,
    (v): v is boolean => typeof v === "boolean"
  )
  const [saveCreds, setSaveCreds] = usePersistedState<boolean>(
    "muse2api_ai_save_creds",
    true,
    (v): v is boolean => typeof v === "boolean"
  )
  const [httpTest, setHttpTest] = usePersistedState<boolean>(
    "muse2api_ai_http_test",
    true,
    (v): v is boolean => typeof v === "boolean"
  )
  const [browserTest, setBrowserTest] = usePersistedState<boolean>(
    "muse2api_ai_browser_test",
    true,
    (v): v is boolean => typeof v === "boolean"
  )
  const [proxyMode, setProxyMode] = usePersistedState<"pool" | "default">(
    "muse2api_ai_proxy_mode",
    "pool",
    (v): v is "pool" | "default" => v === "pool" || v === "default"
  )
  const [allowShare, setAllowShare] = usePersistedState<boolean>(
    "muse2api_ai_allow_share",
    true,
    (v): v is boolean => typeof v === "boolean"
  )
  const [timeoutSec, setTimeoutSec] = usePersistedState<string>(
    "muse2api_ai_timeout",
    "300",
    (v): v is string => typeof v === "string"
  )
  const resolvedDefaultConcurrency = Math.max(1, Math.min(10, Math.round(defaultConcurrency || 3)))
  const [concurrency, setConcurrency] = useState<string>(String(resolvedDefaultConcurrency))

  const [error, setError] = useState("")
  const [parsedPreview, setParsedPreview] = useState<ParsedItem[] | null>(null)
  const [summaryText, setSummaryText] = useState("")
  const [job, setJob] = useState<AutoImportJob | null>(null)
  const [starting, setStarting] = useState(false)

  const pollRef = useRef<number | null>(null)
  const lastDoneRef = useRef(0)
  const openRef = useRef(open)
  openRef.current = open
  const onJobChangeRef = useRef(onJobChange)
  onJobChangeRef.current = onJobChange

  const updateJob = (next: AutoImportJob | null) => {
    setJob(next)
    onJobChangeRef.current?.(next)
  }

  const stopPoll = () => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  const startPoll = (jobId: string) => {
    stopPoll()
    pollRef.current = window.setInterval(async () => {
      try {
        const next = await api<AutoImportJob>(`/admin/auto-import/status/${encodeURIComponent(jobId)}`)
        if (!openRef.current) return
        updateJob(next)
        const doneNow = (next.counts?.succeeded || 0) + (next.counts?.warning || 0)
        if (doneNow > lastDoneRef.current) {
          lastDoneRef.current = doneNow
          void onRefreshData()
        }
        if (next.status !== "running") {
          stopPoll()
          void onRefreshData()
          if (next.status === "finished") toast.success(tr("play_ok"))
        }
      } catch {
        // Ignore transient poll errors
      }
    }, 2000)
  }

  useEffect(() => {
    if (!open) {
      setConcurrency(String(resolvedDefaultConcurrency))
    }
  }, [open, resolvedDefaultConcurrency])

  useEffect(() => {
    if (!open) {
      stopPoll()
      return
    }
    setError("")
    void (async () => {
      try {
        const r = await api<{ job?: AutoImportJob }>("/admin/auto-import/latest")
        if (!openRef.current) return
        if (r?.job) {
          updateJob(r.job)
          lastDoneRef.current = (r.job.counts?.succeeded || 0) + (r.job.counts?.warning || 0)
          if (r.job.status === "running") startPoll(r.job.job_id)
        }
      } catch {
        // Ignore
      }
    })()
    return () => stopPoll()
  }, [open])

  const poolSummary = () => {
    const enabled = proxies.filter(isProxyEligible)
    if (!enabled.length) return tr("ai_pool_empty")
    const cap = maxAccountsPerProxy || 5
    const total = enabled.length * cap
    const free = enabled.reduce((acc, p) => acc + Math.max(0, cap - (p.assigned_accounts?.length || 0)), 0)
    return tr("ai_pool_slots", { free, total, enabled: enabled.length })
  }

  const handleValidate = async (rawOverride?: string) => {
    const text = rawOverride ?? lines
    setError("")
    if (!text.trim()) return
    try {
      const r = await api<{
        items?: ParsedItem[]
        errors?: Array<{ line: number; error: string; email?: string }>
      }>("/admin/auto-import/parse", { method: "POST", body: { lines: text } })
      const items = r.items || []
      const errs = r.errors || []
      if (errs.length) {
        setError(
          errs
            .map((e) => `#${e.line}: ${translateServerMessage(e.error, lang)}${e.email ? ` (${e.email})` : ""}`)
            .join("\n")
        )
      }
      if (!job || job.status !== "running") {
        setParsedPreview(items)
        setSummaryText(tr("ai_validate_ok", { ok: items.length, err: errs.length }))
      }
      if (!errs.length) toast.success(tr("ai_validate_ok", { ok: items.length, err: 0 }))
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error")
    }
  }

  const handlePaste = async () => {
    setError("")
    try {
      const txt = await navigator.clipboard.readText()
      if (!txt.trim()) return
      setLines(txt)
      await handleValidate(txt)
    } catch {
      toast.warning("Ctrl/Cmd+V")
    }
  }

  const handleStart = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!lines.trim()) return
    setError("")
    setStarting(true)
    try {
      const parsedConc = Math.max(
        1,
        Math.min(10, Math.round(Number(concurrency) || resolvedDefaultConcurrency))
      )
      const started = await api<AutoImportJob>("/admin/auto-import/start", {
        method: "POST",
        body: {
          lines,
          upsert_by_label: upsert,
          save_credentials: saveCreds,
          proxy_mode: proxyMode,
          allow_proxy_sharing: allowShare,
          run_http_test: httpTest,
          run_browser_test: browserTest,
          timeout: Number(timeoutSec) || 300,
          concurrency: parsedConc,
        },
      })
      updateJob(started)
      setParsedPreview(null)
      lastDoneRef.current = 0
      setLines("")
      if (openRef.current) startPoll(started.job_id)
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error")
    } finally {
      setStarting(false)
    }
  }

  const handleJobAction = async (action: "resume" | "skip" | "cancel", rowIndex?: number) => {
    if (!job) return
    try {
      const qs =
        (action === "resume" || action === "skip") && typeof rowIndex === "number"
          ? `?index=${encodeURIComponent(rowIndex)}`
          : ""
      const updated = await api<AutoImportJob>(
        `/admin/auto-import/${action}/${encodeURIComponent(job.job_id)}${qs}`,
        { method: "POST" }
      )
      updateJob(updated)
      if (action === "cancel") stopPoll()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const handleViewShot = async (row: AutoImportRow) => {
    if (!job) return
    try {
      const resp = await fetch(
        `/admin/auto-import/screenshot/${encodeURIComponent(job.job_id)}/${row.index}`,
        {
          credentials: "same-origin",
          headers: apiKey ? { Authorization: `Bearer ${apiKey}` } : {},
        }
      )
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      onPreviewImage(`${row.email} (#${row.index + 1})`, url)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const running = job?.status === "running"

  const rowStatusLabel = (st: string): string => {
    switch (st) {
      case "pending":
        return tr("ai_st_pending")
      case "logging_in":
        return tr("ai_st_logging_in")
      case "needs_human":
        return tr("ai_st_needs_human")
      case "testing_http":
        return tr("ai_st_testing_http")
      case "testing_browser":
        return tr("ai_st_testing_browser")
      case "succeeded":
        return tr("ai_st_succeeded")
      case "warning":
        return tr("ai_st_warning")
      case "failed":
        return tr("ai_st_failed")
      case "skipped":
        return tr("ai_st_skipped")
      default:
        return st
    }
  }

  const jobStatusLabel = (st: string): string => {
    if (st === "running") return tr("ai_job_running")
    if (st === "finished") return tr("ai_job_finished")
    if (st === "cancelled") return tr("ai_job_cancelled")
    return st
  }

  const renderStatus = (row: AutoImportRow) => {
    const st = row.status
    const variant =
      st === "succeeded"
        ? "success"
        : st === "failed"
          ? "destructive"
          : st === "needs_human" || st === "warning"
            ? "warning"
            : st === "logging_in" || st === "testing_http" || st === "testing_browser"
              ? "info"
              : "secondary"
    return (
      <div className="space-y-1">
        <Badge variant={variant}>{rowStatusLabel(st)}</Badge>
        {row.message && (
          <div className="text-[11px] text-muted-foreground leading-snug max-w-[240px] whitespace-normal">
            {translateServerMessage(row.message, lang)}
          </div>
        )}
      </div>
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        data-testid="auto-import-dialog"
        className="flex flex-col sm:max-w-5xl xl:max-w-6xl h-[min(90dvh,60rem)] max-h-[90dvh] overflow-hidden"
      >
        <form onSubmit={(e) => void handleStart(e)} className="flex min-h-0 flex-1 flex-col gap-3.5">
          <DialogHeader className="shrink-0">
            <DialogTitle>
              <span>{tr("dlg_ai_title")}</span>
              <InfoHint text={tr("dlg_ai_hint")} />
              <Badge variant="outline" className="ml-auto font-normal text-xs">
                {poolSummary()}
              </Badge>
            </DialogTitle>
          </DialogHeader>

          <div className="grid shrink-0 gap-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label htmlFor="ai-lines">{tr("label_ai_list")}</Label>
              <div className="flex items-center gap-1.5">
                <Button type="button" variant="outline" size="xs" onClick={() => void handlePaste()}>
                  <ClipboardPaste className="size-3" />
                  {tr("btn_paste")}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => {
                    setLines(DEMO_LINE)
                    setError("")
                  }}
                >
                  {tr("btn_demo")}
                </Button>
                <Button type="button" variant="outline" size="xs" onClick={() => void handleValidate()}>
                  {tr("btn_validate")}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  onClick={() => {
                    setLines("")
                    setError("")
                  }}
                >
                  <Trash2 className="size-3" />
                  {tr("btn_clear")}
                </Button>
              </div>
            </div>
            <Textarea
              id="ai-lines"
              rows={4}
              value={lines}
              onChange={(e) => setLines(e.target.value)}
              placeholder={"email|pass|2fa\nemail|pass|invite_code|cookie\nemail|https://otp.example/read?...|cookie\nemail|https://tempmail.plus/en/?email"}
              className="max-h-36 font-mono text-[13px] leading-relaxed"
              spellCheck={false}
            />
          </div>

          <div className="grid shrink-0 gap-3 rounded-lg border bg-muted/20 p-3">
            <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-[13px]">
              <label className="flex items-center gap-2 cursor-pointer">
                <Checkbox checked={upsert} onCheckedChange={(v) => setUpsert(v === true)} />
                <span>{tr("opt_ai_upsert")}</span>
              </label>
              <label className="flex items-center gap-2 cursor-pointer">
                <Checkbox
                  checked={saveCreds}
                  onCheckedChange={(v) => setSaveCreds(v === true)}
                  data-testid="ai-save-creds-checkbox"
                />
                <span>{tr("opt_ai_save_creds")}</span>
              </label>
              <label className="flex items-center gap-2 cursor-pointer">
                <Checkbox checked={httpTest} onCheckedChange={(v) => setHttpTest(v === true)} />
                <span>{tr("opt_ai_http")}</span>
              </label>
              <label className="flex items-center gap-2 cursor-pointer">
                <Checkbox checked={browserTest} onCheckedChange={(v) => setBrowserTest(v === true)} />
                <span>{tr("opt_ai_browser")}</span>
              </label>
              {proxyMode === "pool" && (
                <label className="flex items-center gap-2 cursor-pointer">
                  <Checkbox checked={allowShare} onCheckedChange={(v) => setAllowShare(v === true)} />
                  <span>{tr("opt_ai_share", { n: maxAccountsPerProxy || 5 })}</span>
                </label>
              )}
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-[1fr_145px_145px]">
              <div className="grid gap-1.5">
                <Label>{tr("label_ai_strategy")}</Label>
                <Select value={proxyMode} onValueChange={(v) => setProxyMode(v as "pool" | "default")}>
                  <SelectTrigger className="w-full min-w-0 h-8.5 text-[13px] bg-background">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="pool">{tr("opt_ai_pool")}</SelectItem>
                    <SelectItem value="default">{tr("opt_ai_default")}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="ai-concurrency">{tr("label_ai_concurrency")}</Label>
                  <InfoHint text={tr("ai_concurrency_hint")} />
                </div>
                <Input
                  id="ai-concurrency"
                  data-testid="ai-concurrency-input"
                  type="number"
                  min={1}
                  max={10}
                  value={concurrency}
                  onChange={(e) => setConcurrency(e.target.value)}
                  className="h-8.5 text-[13px] font-mono bg-background"
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="ai-timeout">{tr("label_ai_timeout")}</Label>
                <Input
                  id="ai-timeout"
                  type="number"
                  min={30}
                  max={900}
                  value={timeoutSec}
                  onChange={(e) => setTimeoutSec(e.target.value)}
                  className="h-8.5 text-[13px] font-mono bg-background"
                />
              </div>
            </div>
          </div>

          {error && (
            <div role="alert" className="shrink-0 rounded-lg border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-[13px] text-red-500 whitespace-pre-line">
              {error}
            </div>
          )}

          {(job || summaryText) && (
            <div className="shrink-0 text-[13px] text-muted-foreground tabular-nums">
              {job
                ? tr("ai_summary_line", {
                    status: jobStatusLabel(job.status),
                    ok: job.counts?.succeeded || 0,
                    total: job.counts?.total || 0,
                    warn: job.counts?.warning || 0,
                    fail: job.counts?.failed || 0,
                  })
                : summaryText}
            </div>
          )}

          <div
            data-slot="table-container"
            className="min-h-0 min-w-0 flex-1 overflow-auto rounded-lg border"
          >
            <table data-slot="table" className="w-full caption-bottom text-[13px]">
              <TableHeader className="sticky top-0 z-10 bg-muted [&_tr]:border-b-0 [&_th]:h-10 [&_th]:px-3.5 [&_th]:text-xs [&_th]:shadow-[inset_0_-1px_0_var(--border)]">
                <TableRow className="hover:bg-transparent">
                  <TableHead className="w-10">#</TableHead>
                  <TableHead className="min-w-[200px]">{tr("col_account")}</TableHead>
                  <TableHead>2FA</TableHead>
                  <TableHead>{tr("btn_proxy")}</TableHead>
                  <TableHead>{tr("col_status")}</TableHead>
                  <TableHead>{tr("col_ai_checks")}</TableHead>
                  <TableHead className="text-right">{tr("col_actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {job?.rows?.length ? (
                  job.rows.map((row) => (
                    <TableRow key={row.index}>
                      <TableCell className="px-3.5 py-2.5 font-mono text-muted-foreground whitespace-nowrap">
                        {row.index + 1}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono">
                        <div className="max-w-[300px] truncate" title={row.email}>
                          {row.email}
                        </div>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        <Badge variant={row.has_2fa ? "success" : row.has_email_otp ? "info" : "secondary"}>
                          {row.has_2fa ? "TOTP" : row.has_email_otp ? "Email OTP" : tr("ai_none")}
                        </Badge>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono text-xs">
                        <div
                          className="max-w-[210px] truncate"
                          title={row.proxy?.server || ""}
                        >
                          {row.proxy?.server || (row.proxy_source === "default" ? tr("proxy_default") : "")}
                        </div>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5">{renderStatus(row)}</TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono text-xs space-y-0.5 whitespace-nowrap">
                        {row.http_test && (
                          <div className={row.http_test.ok ? "text-emerald-500" : "text-amber-500"}>
                            HTTP: {row.http_test.ok ? "OK" : "FAIL"}
                            {row.http_test.exit_ip ? ` (${row.http_test.exit_ip})` : ""}
                          </div>
                        )}
                        {row.browser_test && (
                          <div className={row.browser_test.ok ? "text-emerald-500" : "text-amber-500"}>
                            Browser: {row.browser_test.ok ? "OK" : "FAIL"}
                            {row.browser_test.quota_found ? ` (${row.browser_test.weekly_used_pct ?? "?"}%)` : ""}
                          </div>
                        )}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        <div className="flex flex-wrap items-center justify-end gap-1.5">
                          {row.login_url && (
                            <Button type="button" size="xs" asChild>
                              <a href={window.location.origin + row.login_url} target="_blank" rel="noopener noreferrer">
                                <ExternalLink className="size-3" />
                                {tr("btn_open_screen")}
                              </a>
                            </Button>
                          )}
                          {row.screenshot_url && (
                            <Button type="button" variant="outline" size="xs" onClick={() => void handleViewShot(row)}>
                              <ImageIcon className="size-3" />
                              {tr("btn_ai_shot")}
                            </Button>
                          )}
                          {running && row.status === "needs_human" && (
                            <Button type="button" variant="secondary" size="xs" onClick={() => void handleJobAction("resume", row.index)}>
                              <Play className="size-3" />
                              {tr("btn_ai_resume")}
                            </Button>
                          )}
                          {running && (row.status === "logging_in" || row.status === "needs_human") && (
                            <Button type="button" variant="outline" size="xs" onClick={() => void handleJobAction("skip", row.index)}>
                              <SkipForward className="size-3" />
                              {tr("btn_ai_skip")}
                            </Button>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))
                ) : parsedPreview?.length ? (
                  parsedPreview.map((it, idx) => (
                    <TableRow key={idx}>
                      <TableCell className="px-3.5 py-2.5 font-mono text-muted-foreground whitespace-nowrap">
                        {idx + 1}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono">
                        <div className="max-w-[300px] truncate" title={it.email}>
                          {it.email}
                        </div>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        <Badge variant={it.has_2fa ? "success" : it.has_email_otp ? "info" : "secondary"}>
                          {it.has_2fa ? "TOTP" : it.has_email_otp ? "Email OTP" : tr("ai_none")}
                        </Badge>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 font-mono text-xs whitespace-nowrap">
                        {it.proxy?.server || tr("opt_ai_pool")}
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5 whitespace-nowrap">
                        <Badge variant={it.existing_id ? "info" : "secondary"}>
                          {it.existing_id ? tr("ai_update") : tr("ai_new")}
                        </Badge>
                      </TableCell>
                      <TableCell className="px-3.5 py-2.5" />
                      <TableCell className="px-3.5 py-2.5" />
                    </TableRow>
                  ))
                ) : (
                  <TableRow>
                    <TableCell colSpan={7} className="py-12 text-center text-muted-foreground">
                      {tr("empty_accounts")}
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </table>
          </div>

          <DialogFooter className="shrink-0">
            {running && (
              <Button type="button" variant="destructive" size="sm" onClick={() => void handleJobAction("cancel")}>
                <Square className="size-3" />
                {tr("btn_ai_stop")}
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              size="sm"
              data-testid={running ? "ai-hide-btn" : "ai-close-btn"}
              onClick={() => onOpenChange(false)}
            >
              {running ? tr("btn_ai_hide") : tr("btn_close")}
            </Button>
            <Button type="submit" size="sm" disabled={running || starting || !lines.trim()}>
              {tr("btn_ai_start")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

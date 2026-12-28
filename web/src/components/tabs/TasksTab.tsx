import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  CheckCircle2,
  Clock,
  Copy,
  Download,
  ExternalLink,
  Eye,
  Layers,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  Trash2,
  XCircle,
} from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState } from "@/components/ConfirmDialog"
import type { MediaPreviewItem } from "@/components/dialogs/MediaPreviewDialog"
import { PaginationBar } from "@/components/PaginationBar"
import { StatCard } from "@/components/StatCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Account, Lang, TaskItem, TasksResponse, TaskStats } from "@/lib/types"
import { copyToClipboard, fmtBytes, fmtTime } from "@/lib/utils"

function maskProxyServer(server?: string | null): string {
  if (!server) return ""
  return server.replace(/\/\/[^/@]+@/, "//***@")
}

function formatTaskErrorReport(
  item: TaskItem,
  acc: Account | undefined,
  lang: Lang,
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
): string {
  const errText = translateServerMessage(item.error, lang)
  const rawErr = (item.error || "").trim()
  const netLabel = acc ? (acc.proxy?.server ? maskProxyServer(acc.proxy.server) : tr("proxy_default")) : "unknown"
  const quotaPct =
    acc?.quota?.found && acc.quota.weekly_used_pct != null ? `, Quota: ${acc.quota.weekly_used_pct}%` : ""
  const elapsed = item.total_elapsed != null ? ` (${Number(item.total_elapsed).toFixed(1)}s)` : ""
  const lines = [
    `Task: ${item.id} (${item.kind || "unknown"})`,
    `Account: ${acc ? `${acc.label} (${acc.id})` : item.account || "unknown"}, #${item.attempt || 1}`,
    `Network: ${netLabel}${quotaPct}`,
    `Time: ${fmtTime(item.created_at)}${elapsed}`,
  ]
  if (item.prompt) {
    const cleanPrompt = item.prompt.replace(/\s+/g, " ").trim()
    lines.push(`Prompt: ${cleanPrompt.length > 180 ? `${cleanPrompt.slice(0, 180)}...` : cleanPrompt}`)
  }
  lines.push(`Error: ${errText}`)
  if (rawErr && rawErr !== errText) {
    lines.push(`Raw: ${rawErr}`)
  }
  return lines.join("\n")
}

interface TasksTabProps {
  accounts: Account[]
  isActive?: boolean
  refreshTick?: number
  searchOverride?: string | null
  onSearchOverrideConsumed?: () => void
  onTasksLoaded?: (items: TaskItem[]) => void
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onPreview?: (item: MediaPreviewItem) => void
  onConfirm: (cfg: ConfirmState) => void
}

function normStatus(st?: string): string {
  if (st === "completed" || st === "succeeded") return "succeeded"
  if (st === "processing" || st === "running") return "processing"
  if (st === "queued" || st === "pending") return "queued"
  if (st === "failed" || st === "error") return "failed"
  return st || ""
}

const EMPTY_STATS: TaskStats = { total: 0, succeeded: 0, processing: 0, queued: 0, failed: 0 }

export function TasksTab({
  accounts,
  isActive = true,
  refreshTick = 0,
  searchOverride,
  onSearchOverrideConsumed,
  onTasksLoaded,
  lang,
  api,
  tr,
  onPreview,
  onConfirm,
}: TasksTabProps) {
  const [search, setSearch] = usePersistedState<string>(
    "muse2api_tasks_search",
    "",
    (v): v is string => typeof v === "string"
  )
  const [debouncedSearch, setDebouncedSearch] = useState(search)
  const [statusFilter, setStatusFilter] = usePersistedState<string>(
    "muse2api_tasks_status",
    "all",
    (v): v is string =>
      typeof v === "string" && ["all", "succeeded", "processing", "queued", "failed"].includes(v)
  )
  const [kindFilter, setKindFilter] = usePersistedState<string>(
    "muse2api_tasks_kind",
    "all",
    (v): v is string => typeof v === "string" && ["all", "video", "image"].includes(v)
  )
  const [dateFrom, setDateFrom] = usePersistedState<string>(
    "muse2api_tasks_from",
    "",
    (v): v is string => typeof v === "string"
  )
  const [dateTo, setDateTo] = usePersistedState<string>(
    "muse2api_tasks_to",
    "",
    (v): v is string => typeof v === "string"
  )
  const [sortDesc, setSortDesc] = usePersistedState<boolean>(
    "muse2api_tasks_sort_desc",
    true,
    (v): v is boolean => typeof v === "boolean"
  )
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = usePersistedState<number>(
    "muse2api_tasks_page_size",
    20,
    (v): v is number => typeof v === "number" && [10, 20, 50, 100].includes(v)
  )
  const [tasks, setTasks] = useState<TaskItem[]>([])
  const [serverPaged, setServerPaged] = useState(false)
  const [serverStats, setServerStats] = useState<TaskStats>(EMPTY_STATS)
  const [serverFiltered, setServerFiltered] = useState(0)
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000)
  const [expandedPrompts, setExpandedPrompts] = useState<Set<string>>(new Set())
  const reqSeqRef = useRef(0)

  useEffect(() => {
    if (searchOverride) {
      setSearch(searchOverride)
      setDebouncedSearch(searchOverride)
      setPage(1)
      onSearchOverrideConsumed?.()
    }
  }, [searchOverride, onSearchOverrideConsumed, setSearch])

  useEffect(() => {
    if (search === debouncedSearch) return
    const id = window.setTimeout(() => {
      setDebouncedSearch(search)
      setPage(1)
    }, 250)
    return () => window.clearTimeout(id)
  }, [search, debouncedSearch])

  const fetchTasks = useCallback(async () => {
    const seq = ++reqSeqRef.current
    const params = new URLSearchParams()
    params.set("limit", String(pageSize))
    params.set("offset", String((page - 1) * pageSize))
    params.set("sort", sortDesc ? "desc" : "asc")
    if (debouncedSearch.trim()) params.set("q", debouncedSearch.trim())
    if (statusFilter !== "all") params.set("status", statusFilter)
    if (kindFilter !== "all") params.set("kind", kindFilter)
    if (dateFrom) {
      const ts = new Date(`${dateFrom}T00:00:00`).getTime() / 1000
      if (Number.isFinite(ts)) params.set("from_ts", String(ts))
    }
    if (dateTo) {
      const ts = new Date(`${dateTo}T23:59:59`).getTime() / 1000
      if (Number.isFinite(ts)) params.set("to_ts", String(ts))
    }
    try {
      const d = await api<TasksResponse>(`/admin/tasks?${params.toString()}`)
      if (seq !== reqSeqRef.current) return
      const list = Array.isArray(d.tasks) ? d.tasks : []
      setTasks(list)
      onTasksLoaded?.(list)
      if (typeof d.total === "number" && d.stats) {
        setServerPaged(true)
        setServerStats(d.stats)
        setServerFiltered(typeof d.filtered === "number" ? d.filtered : d.total)
      } else {
        setServerPaged(false)
      }
    } catch {
      // Ignore
    }
  }, [api, page, pageSize, sortDesc, debouncedSearch, statusFilter, kindFilter, dateFrom, dateTo, onTasksLoaded])

  useEffect(() => {
    if (!isActive || searchOverride) return
    void fetchTasks()
  }, [isActive, searchOverride, refreshTick, fetchTasks])

  const clientStats = useMemo(() => {
    let done = 0, run = 0, queue = 0, fail = 0
    for (const item of tasks) {
      const s = normStatus(item.status)
      if (s === "succeeded") done++
      else if (s === "processing") run++
      else if (s === "queued") queue++
      else if (s === "failed") fail++
    }
    return { total: tasks.length, done, run, queue, fail }
  }, [tasks])

  const stats = serverPaged
    ? {
        total: serverStats.total,
        done: serverStats.succeeded,
        run: serverStats.processing,
        queue: serverStats.queued,
        fail: serverStats.failed,
      }
    : clientStats

  const hasActiveTasks = stats.run + stats.queue > 0
  useEffect(() => {
    if (!hasActiveTasks || !isActive) return
    setNowSec(Date.now() / 1000)
    const id = window.setInterval(() => setNowSec(Date.now() / 1000), 1000)
    return () => window.clearInterval(id)
  }, [hasActiveTasks, isActive])

  const hasFilter = Boolean(search.trim() || statusFilter !== "all" || kindFilter !== "all" || dateFrom || dateTo)
  const hasAppliedFilter = Boolean(
    (serverPaged ? debouncedSearch : search).trim() || statusFilter !== "all" || kindFilter !== "all" || dateFrom || dateTo
  )

  const clientFiltered = useMemo(() => {
    if (serverPaged) return tasks
    const q = search.trim().toLowerCase()
    const fromTs = dateFrom ? new Date(`${dateFrom}T00:00:00`).getTime() / 1000 : 0
    const toTs = dateTo ? new Date(`${dateTo}T23:59:59`).getTime() / 1000 : 0
    const list = tasks.filter((item) => {
      if (statusFilter !== "all" && normStatus(item.status) !== statusFilter) return false
      if (kindFilter !== "all" && item.kind !== kindFilter) return false
      if (fromTs && (item.created_at || 0) < fromTs) return false
      if (toTs && (item.created_at || 0) > toTs) return false
      if (q) {
        const hay = `${item.id || ""} ${item.prompt || ""} ${item.account || ""} ${item.error || ""}`.toLowerCase()
        if (!hay.includes(q)) return false
      }
      return true
    })
    return list.sort((a, b) => (sortDesc ? (b.created_at || 0) - (a.created_at || 0) : (a.created_at || 0) - (b.created_at || 0)))
  }, [serverPaged, tasks, search, statusFilter, kindFilter, dateFrom, dateTo, sortDesc])

  const totalCount = serverPaged ? serverStats.total : tasks.length
  const filteredCount = serverPaged ? serverFiltered : clientFiltered.length
  const pages = Math.max(1, Math.ceil(filteredCount / pageSize))
  const safePage = Math.min(page, pages)
  const slice = serverPaged
    ? tasks
    : clientFiltered.slice((safePage - 1) * pageSize, safePage * pageSize)

  useEffect(() => {
    if (page > pages) setPage(pages)
  }, [page, pages])

  const renderDuration = (task: TaskItem) => {
    if (task.total_elapsed == null && task.queue_elapsed == null) {
      return task.elapsed != null ? <span className="font-mono text-[11px] tabular-nums">{`${task.elapsed}s`}</span> : ""
    }
    const total = task.total_elapsed ?? Math.max(0, nowSec - (task.created_at || 0))
    const queue = task.status === "queued" ? total : task.queue_elapsed || 0
    const gen = task.elapsed ?? (task.status === "processing" ? Math.max(0, total - queue) : 0)
    const tip = [
      `${tr("dur_queue")}: ${queue.toFixed(1)}s`,
      `${tr("dur_gen")}: ${gen.toFixed(1)}s`,
      `${tr("dur_total")}: ${total.toFixed(1)}s`,
    ].join("\n")
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <div className="space-y-0.5 font-mono text-[11px] tabular-nums whitespace-nowrap cursor-default">
            <div>{`${total.toFixed(1)}s`}</div>
            {queue >= 1 && (
              <div className="text-[10px] text-muted-foreground">{`${tr("dur_queue")} ${queue.toFixed(1)}s`}</div>
            )}
          </div>
        </TooltipTrigger>
        <TooltipContent>{tip}</TooltipContent>
      </Tooltip>
    )
  }

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <StatCard label={tr("stat_total")} value={stats.total} icon={Layers} tone="info" />
        <StatCard label={tr("stat_done")} value={stats.done} icon={CheckCircle2} tone="success" />
        <StatCard label={tr("stat_running")} value={stats.run} icon={Play} tone="purple" />
        <StatCard label={tr("stat_queued")} value={stats.queue} icon={Clock} tone="warning" />
        <StatCard label={tr("stat_failed")} value={stats.fail} icon={XCircle} tone="danger" />
      </div>

      <div className="rounded-xl border bg-card shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3">
          <div className="flex flex-wrap items-center gap-2 flex-1">
            <div className="relative flex-1 max-w-xs min-w-[170px]">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={tr("search_tasks")}
                className="h-8 pl-8 text-xs"
              />
            </div>

            <Select value={statusFilter} onValueChange={(v) => { setStatusFilter(v); setPage(1) }}>
              <SelectTrigger size="sm" className="w-auto min-w-[156px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{tr("filter_status_all")}</SelectItem>
                <SelectItem value="succeeded">{tr("status_succeeded")}</SelectItem>
                <SelectItem value="processing">{tr("status_processing")}</SelectItem>
                <SelectItem value="queued">{tr("status_queued")}</SelectItem>
                <SelectItem value="failed">{tr("status_failed")}</SelectItem>
              </SelectContent>
            </Select>

            <Select value={kindFilter} onValueChange={(v) => { setKindFilter(v); setPage(1) }}>
              <SelectTrigger size="sm" className="w-auto min-w-[128px]">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{tr("filter_kind_all")}</SelectItem>
                <SelectItem value="video">{tr("kind_video")}</SelectItem>
                <SelectItem value="image">{tr("kind_image")}</SelectItem>
              </SelectContent>
            </Select>

            <div className="flex items-center gap-1.5">
              <Input
                type="date"
                value={dateFrom}
                onChange={(e) => { setDateFrom(e.target.value); setPage(1) }}
                className="h-8 w-[132px] text-xs"
              />
              <ArrowRight className="size-3.5 text-muted-foreground shrink-0" />
              <Input
                type="date"
                value={dateTo}
                onChange={(e) => { setDateTo(e.target.value); setPage(1) }}
                className="h-8 w-[132px] text-xs"
              />
            </div>

            {hasFilter && (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                onClick={() => {
                  setSearch("")
                  setDebouncedSearch("")
                  setStatusFilter("all")
                  setKindFilter("all")
                  setDateFrom("")
                  setDateTo("")
                  setPage(1)
                }}
              >
                <RotateCcw className="size-3" />
                {tr("btn_reset")}
              </Button>
            )}

            <Badge
              variant="secondary"
              data-testid="tasks-filter-count"
              className="tabular-nums"
            >
              {hasAppliedFilter
                ? tr("pager_filtered", { shown: filteredCount, total: totalCount })
                : tr("pager_total", { total: totalCount })}
            </Badge>
          </div>

          <div className="flex items-center gap-1.5">
            <Button type="button" variant="outline" size="sm" onClick={() => void fetchTasks()}>
              <RefreshCw className="size-3.5" />
              {tr("btn_refresh")}
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              onClick={() =>
                onConfirm({
                  title: tr("confirm_title"),
                  message: tr("confirm_clear_tasks"),
                  confirmLabel: tr("btn_clear_all"),
                  cancelLabel: tr("btn_cancel"),
                  destructive: true,
                  onConfirm: async () => {
                    await api("/admin/tasks/clear", { method: "POST", body: { keep: 0 } })
                    toast.success(tr("toast_deleted"))
                    setPage(1)
                    await fetchTasks()
                  },
                })
              }
            >
              <Trash2 className="size-3.5" />
              {tr("btn_clear_all")}
            </Button>
          </div>
        </div>

        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{tr("col_prompt")}</TableHead>
              <TableHead>{tr("col_type")}</TableHead>
              <TableHead>{tr("col_status")}</TableHead>
              <TableHead>{tr("col_duration")}</TableHead>
              <TableHead>
                <button
                  type="button"
                  onClick={() => {
                    setSortDesc((v) => !v)
                    setPage(1)
                  }}
                  className="inline-flex items-center gap-1 hover:text-foreground cursor-pointer"
                >
                  <span>{tr("col_created")}</span>
                  {sortDesc ? <ArrowDown className="size-3" /> : <ArrowUp className="size-3" />}
                </button>
              </TableHead>
              <TableHead>{tr("col_result")}</TableHead>
              <TableHead className="text-right">{tr("col_actions")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody data-testid="tasks-tbody">
            {!totalCount ? (
              <TableRow>
                <TableCell colSpan={7} className="py-12 text-center text-muted-foreground">
                  {tr("empty_tasks")}
                </TableCell>
              </TableRow>
            ) : !slice.length ? (
              <TableRow>
                <TableCell colSpan={7} className="py-12 text-center text-muted-foreground">
                  {tr("empty_filtered")}
                </TableCell>
              </TableRow>
            ) : (
              slice.map((item) => {
                const norm = normStatus(item.status)
                const variant =
                  norm === "succeeded"
                    ? "success"
                    : norm === "failed"
                      ? "destructive"
                      : norm === "processing"
                        ? "info"
                        : "warning"
                const statusLabel =
                  norm === "succeeded"
                    ? tr("status_succeeded")
                    : norm === "failed"
                      ? tr("status_failed")
                      : norm === "processing"
                        ? tr("status_processing")
                        : norm === "queued"
                          ? tr("status_queued")
                          : item.status
                const accObj = accounts.find((a) => a.id === item.account)
                const accDisplay = accObj?.label || item.account || ""
                const errText = item.error ? translateServerMessage(item.error, lang) : ""
                const isExpanded = expandedPrompts.has(item.id)
                const promptText = item.prompt || item.id
                const toggleExpand = () => {
                  setExpandedPrompts((prev) => {
                    const next = new Set(prev)
                    if (next.has(item.id)) next.delete(item.id)
                    else next.add(item.id)
                    return next
                  })
                }

                return (
                  <TableRow key={item.id} data-task-id={item.id}>
                    <TableCell className="max-w-[340px]">
                      <button
                        type="button"
                        onClick={toggleExpand}
                        className={`block w-full text-left text-foreground hover:text-primary transition-colors cursor-pointer ${
                          isExpanded ? "whitespace-normal break-words" : "truncate"
                        }`}
                        title={`${promptText}\nID: ${item.id}`}
                      >
                        {promptText}
                      </button>
                      {accDisplay && (
                        <div className="font-mono text-[10px] text-muted-foreground mt-0.5 truncate" title={`ID: ${item.id}`}>
                          {item.attempt && item.attempt > 1 ? `${accDisplay}, #${item.attempt}` : accDisplay}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      <Badge variant={item.kind === "video" ? "info" : "purple"}>
                        {item.kind === "video" ? tr("kind_video") : tr("kind_image")}
                      </Badge>
                    </TableCell>
                    <TableCell>
                      <Badge variant={variant}>{statusLabel}</Badge>
                    </TableCell>
                    <TableCell>{renderDuration(item)}</TableCell>
                    <TableCell className="font-mono text-[11px] text-muted-foreground whitespace-nowrap">
                      {fmtTime(item.created_at)}
                    </TableCell>
                    <TableCell className="max-w-[220px]">
                      {item.result?.url ? (
                        <div className="flex items-center gap-1.5">
                          {onPreview ? (
                            <Button
                              type="button"
                              variant="ghost"
                              size="xs"
                              onClick={() =>
                                onPreview({
                                  kind: item.kind === "video" ? "video" : "image",
                                  title: item.prompt || item.id,
                                  url: item.result!.url!,
                                })
                              }
                            >
                              <Eye className="size-3" />
                              {tr("preview_title")}
                            </Button>
                          ) : (
                            <a
                              href={item.result.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 text-blue-500 hover:underline whitespace-nowrap"
                            >
                              {tr("view_result")}
                              <ExternalLink className="size-3" />
                            </a>
                          )}
                          <Button type="button" variant="ghost" size="icon-xs" asChild title={tr("studio_btn_download")}>
                            <a href={item.result.url} download>
                              <Download className="size-3" />
                            </a>
                          </Button>
                          {item.result.bytes ? (
                            <span className="font-mono text-[11px] text-muted-foreground">
                              {fmtBytes(item.result.bytes)}
                            </span>
                          ) : null}
                        </div>
                      ) : item.error ? (
                        <div className="flex items-start gap-1.5">
                          <span className="text-red-500 break-words line-clamp-2 flex-1 min-w-0" title={errText}>
                            {errText}
                          </span>
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-xs"
                            className="shrink-0 text-muted-foreground hover:text-foreground"
                            data-testid="btn-copy-task-error"
                            onClick={async () => {
                              try {
                                await copyToClipboard(formatTaskErrorReport(item, accObj, lang, tr))
                                toast.success(tr("toast_error_copied"))
                              } catch {
                                toast.error("Copy failed")
                              }
                            }}
                            title={tr("btn_copy_error")}
                            aria-label={tr("btn_copy_error")}
                          >
                            <Copy className="size-3.5" />
                          </Button>
                        </div>
                      ) : null}
                    </TableCell>
                    <TableCell className="text-right">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        className="text-red-500 hover:text-red-500 hover:bg-red-500/10"
                        onClick={async () => {
                          try {
                            await api(`/admin/tasks/${encodeURIComponent(item.id)}`, { method: "DELETE" })
                            await fetchTasks()
                          } catch (err) {
                            toast.error(err instanceof Error ? err.message : "Error")
                          }
                        }}
                        title={tr("btn_delete")}
                      >
                        <Trash2 className="size-3.5" />
                      </Button>
                    </TableCell>
                  </TableRow>
                )
              })
            )}
          </TableBody>
        </Table>

        <div className="border-t px-4 py-2.5 space-y-2">
          <PaginationBar
            total={filteredCount}
            allTotal={totalCount}
            hasFilter={hasAppliedFilter}
            page={safePage}
            pageSize={pageSize}
            pageSizes={[10, 20, 50, 100]}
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
      </div>
    </div>
  )
}

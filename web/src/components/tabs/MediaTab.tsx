import { useMemo, useState } from "react"
import { CheckSquare, Download, ExternalLink, Play, RefreshCw, Search, Trash2 } from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState } from "@/components/ConfirmDialog"
import type { MediaPreviewItem } from "@/components/dialogs/MediaPreviewDialog"
import { PaginationBar } from "@/components/PaginationBar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import type { ApiFn } from "@/lib/api"
import type { TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { MediaItem } from "@/lib/types"
import { fmtBytes, fmtTime } from "@/lib/utils"

interface MediaTabProps {
  media: MediaItem[]
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onRefresh: () => Promise<void> | void
  onPreview: (item: MediaPreviewItem) => void
  onConfirm: (cfg: ConfirmState) => void
}

export function MediaTab({ media, api, tr, onRefresh, onPreview, onConfirm }: MediaTabProps) {
  const [kind, setKind] = usePersistedState<"all" | "video" | "image">(
    "muse2api_media_kind",
    "all",
    (v): v is "all" | "video" | "image" => v === "all" || v === "video" || v === "image"
  )
  const [search, setSearch] = useState("")
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = usePersistedState<number>(
    "muse2api_media_page_size",
    24,
    (v): v is number => typeof v === "number" && [12, 24, 48].includes(v)
  )

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return media.filter((m) => {
      if (kind !== "all" && m.kind !== kind) return false
      if (q && !m.name.toLowerCase().includes(q)) return false
      return true
    })
  }, [media, kind, search])

  const totalBytes = useMemo(
    () => filtered.reduce((sum, m) => sum + (m.bytes || 0), 0),
    [filtered]
  )

  const pages = Math.max(1, Math.ceil(filtered.length / pageSize))
  const safePage = Math.min(page, pages)
  const slice = filtered.slice((safePage - 1) * pageSize, safePage * pageSize)

  const validSelected = useMemo(() => {
    const valid = new Set(media.map((m) => m.name))
    const out = new Set<string>()
    for (const name of selected) {
      if (valid.has(name)) out.add(name)
    }
    return out
  }, [media, selected])

  const allSelected = filtered.length > 0 && filtered.every((m) => validSelected.has(m.name))

  const toggleOne = (name: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }

  const toggleAll = () => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (allSelected) filtered.forEach((m) => next.delete(m.name))
      else filtered.forEach((m) => next.add(m.name))
      return next
    })
  }

  const deleteNames = async (names: string[]) => {
    const r = await api<{ removed?: number }>("/admin/media/delete", {
      method: "POST",
      body: { names },
    })
    setSelected((prev) => {
      const next = new Set(prev)
      names.forEach((n) => next.delete(n))
      return next
    })
    toast.success(`${tr("toast_deleted")} (${r.removed || 0})`)
    await onRefresh()
  }

  return (
    <div className="rounded-xl border bg-card shadow-xs">
      <div className="flex flex-wrap items-center justify-between gap-2.5 border-b px-4 py-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <Tabs
            value={kind}
            onValueChange={(v) => {
              setKind(v as "all" | "video" | "image")
              setPage(1)
            }}
          >
            <TabsList>
              <TabsTrigger value="all">{tr("filter_all")}</TabsTrigger>
              <TabsTrigger value="video">{tr("kind_video")}</TabsTrigger>
              <TabsTrigger value="image">{tr("kind_image")}</TabsTrigger>
            </TabsList>
          </Tabs>
          <Badge variant="secondary" className="tabular-nums" data-testid="media-filter-count">
            {kind !== "all" || search.trim()
              ? tr("pager_filtered", { shown: filtered.length, total: media.length })
              : tr("pager_total", { total: media.length })}
          </Badge>
          {totalBytes > 0 && (
            <Badge
              variant="outline"
              data-testid="media-total-size"
              className="font-mono text-[11px] font-normal tabular-nums text-muted-foreground"
            >
              {tr("media_total_size", { size: fmtBytes(totalBytes) })}
            </Badge>
          )}
          <div className="relative min-w-[160px] max-w-[220px]">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(e) => {
                setSearch(e.target.value)
                setPage(1)
              }}
              placeholder={tr("search_media")}
              data-testid="media-search-input"
              className="h-8 pl-8 text-xs bg-background"
            />
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <Button type="button" variant="outline" size="sm" onClick={() => void onRefresh()}>
            <RefreshCw className="size-3.5" />
            {tr("btn_refresh")}
          </Button>
          <Button type="button" variant={allSelected ? "secondary" : "outline"} size="sm" onClick={toggleAll}>
            <CheckSquare className="size-3.5" />
            {allSelected ? tr("btn_deselect_all") : tr("btn_select_all")}
          </Button>
          {validSelected.size > 0 && (
            <Button
              type="button"
              variant="destructive"
              size="sm"
              onClick={() =>
                onConfirm({
                  title: tr("confirm_title"),
                  message: tr("confirm_delete_media_many", { n: validSelected.size }),
                  confirmLabel: tr("btn_delete"),
                  cancelLabel: tr("btn_cancel"),
                  destructive: true,
                  onConfirm: () => deleteNames(Array.from(validSelected)),
                })
              }
            >
              <Trash2 className="size-3.5" />
              <span>{validSelected.size}</span>
            </Button>
          )}
        </div>
      </div>

      <div className="p-4">
        {!slice.length ? (
          <div className="py-14 text-center text-xs text-muted-foreground">
            {media.length ? tr("empty_filtered") : tr("empty_media")}
          </div>
        ) : (
          <div
            className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5"
            data-testid="media-grid"
          >
            {slice.map((m) => {
              const isSel = validSelected.has(m.name)
              const isVideo = m.kind === "video"
              return (
                <div
                  key={m.name}
                  data-tile-name={m.name}
                  className={`group relative overflow-hidden rounded-lg border bg-background transition-colors ${
                    isSel ? "ring-2 ring-primary border-primary" : "hover:border-foreground/25"
                  }`}
                >
                  <div className="relative aspect-video bg-muted/50 overflow-hidden">
                    <div
                      className="absolute top-2 left-2 z-10 rounded bg-background/80 p-0.5 backdrop-blur-xs"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Checkbox checked={isSel} onCheckedChange={() => toggleOne(m.name)} />
                    </div>

                    <Badge
                      variant={isVideo ? "info" : "purple"}
                      className="absolute top-2 right-2 z-10 text-[10px] backdrop-blur-xs"
                    >
                      {isVideo ? tr("kind_video") : tr("kind_image")}
                    </Badge>

                    {isVideo ? (
                      <button
                        type="button"
                        data-play-video
                        onClick={() =>
                          onPreview({
                            kind: "video",
                            title: m.name,
                            url: m.url,
                            onDelete: () =>
                              onConfirm({
                                title: tr("confirm_title"),
                                message: tr("confirm_delete_media", { name: m.name }),
                                confirmLabel: tr("btn_delete"),
                                cancelLabel: tr("btn_cancel"),
                                destructive: true,
                                onConfirm: () => deleteNames([m.name]),
                              }),
                          })
                        }
                        className="relative flex size-full items-center justify-center cursor-pointer"
                        aria-label={m.name}
                      >
                        {m.thumbnail_url && (
                          <img
                            src={m.thumbnail_url}
                            loading="lazy"
                            decoding="async"
                            alt=""
                            className="size-full object-cover"
                            onError={(e) => {
                              e.currentTarget.style.display = "none"
                            }}
                          />
                        )}
                        <span className="absolute flex size-9 items-center justify-center rounded-full bg-black/65 text-white shadow-md transition-transform group-hover:scale-105">
                          <Play className="size-4 fill-current ml-0.5" />
                        </span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() =>
                          onPreview({
                            kind: "image",
                            title: m.name,
                            url: m.url,
                            onDelete: () =>
                              onConfirm({
                                title: tr("confirm_title"),
                                message: tr("confirm_delete_media", { name: m.name }),
                                confirmLabel: tr("btn_delete"),
                                cancelLabel: tr("btn_cancel"),
                                destructive: true,
                                onConfirm: () => deleteNames([m.name]),
                              }),
                          })
                        }
                        className="size-full cursor-pointer"
                      >
                        <img src={m.url} loading="lazy" alt={m.name} className="size-full object-cover" />
                      </button>
                    )}
                  </div>

                  <div className="p-2.5 space-y-1.5">
                    <div className="font-mono text-[11px] font-medium truncate" title={m.name}>
                      {m.name}
                    </div>
                    <div className="flex items-center justify-between gap-2 text-[10px] text-muted-foreground tabular-nums">
                      <span>{fmtBytes(m.bytes)}</span>
                      <span className="truncate">{fmtTime(m.mtime).slice(5, 16)}</span>
                    </div>
                    <div className="flex items-center justify-end gap-1 pt-0.5">
                      {isVideo ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-xs"
                          onClick={() => onPreview({ kind: "video", title: m.name, url: m.url })}
                          title={tr("preview_title")}
                        >
                          <Play className="size-3" />
                        </Button>
                      ) : (
                        <Button type="button" variant="ghost" size="icon-xs" asChild title={tr("view_result")}>
                          <a href={m.url} target="_blank" rel="noopener noreferrer">
                            <ExternalLink className="size-3" />
                          </a>
                        </Button>
                      )}
                      <Button type="button" variant="ghost" size="icon-xs" asChild title="Download">
                        <a href={m.url} download>
                          <Download className="size-3" />
                        </a>
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        className="text-red-500 hover:text-red-500 hover:bg-red-500/10"
                        onClick={() =>
                          onConfirm({
                            title: tr("confirm_title"),
                            message: tr("confirm_delete_media", { name: m.name }),
                            confirmLabel: tr("btn_delete"),
                            cancelLabel: tr("btn_cancel"),
                            destructive: true,
                            onConfirm: () => deleteNames([m.name]),
                          })
                        }
                        title={tr("btn_delete")}
                      >
                        <Trash2 className="size-3" />
                      </Button>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      <div className="border-t px-4 py-2.5">
        <PaginationBar
          total={filtered.length}
          allTotal={media.length}
          hasFilter={kind !== "all" || Boolean(search.trim())}
          page={safePage}
          pageSize={pageSize}
          pageSizes={[12, 24, 48]}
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
  )
}

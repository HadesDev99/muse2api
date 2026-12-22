import { useEffect, useRef, useState } from "react"
import {
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  Film,
  Image as ImageIcon,
  Loader2,
  Play,
  RefreshCw,
  Sparkles,
  Trash2,
  Upload,
  Video,
  X,
} from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Separator } from "@/components/ui/separator"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import type { TextKey } from "@/lib/i18n"
import type { MediaItem } from "@/lib/types"
import { cn, copyToClipboard, fmtBytes, fmtTime } from "@/lib/utils"

interface PlaygroundTabProps {
  api: ApiFn
  media: MediaItem[]
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onMediaCreated: () => Promise<void> | void
  onRefreshMedia: () => Promise<void> | void
}

type StudioMode = "video" | "image"
type VideoMode = "auto" | "edit" | "extend"

interface RefItem {
  id: string
  dataUrl: string
  name: string
  bytes: number
}

interface StageItem {
  kind: StudioMode
  ok: boolean
  url?: string
  elapsedSec?: string
  bytes?: number
  error?: string
  raw?: unknown
  prompt?: string
}

interface PollResponse {
  id?: string
  status?: string
  error?: string
  url?: string
  data?: Array<{ url?: string; bytes?: number }>
  result?: { url?: string; bytes?: number }
}

const MAX_REFS = 10
const MAX_REF_BYTES = 40 * 1024 * 1024
const MAX_REF_TOTAL_BYTES = 100 * 1024 * 1024

const VIDEO_RATIOS = [
  { val: "16:9", box: "w-6 h-3.5" },
  { val: "9:16", box: "w-3.5 h-6" },
  { val: "1:1", box: "w-4.5 h-4.5" },
  { val: "21:9", box: "w-7 h-3" },
  { val: "4:3", box: "w-5 h-4" },
  { val: "3:4", box: "w-4 h-5" },
] as const

const IMAGE_RATIOS = [
  { val: "16:9", box: "w-6 h-3.5" },
  { val: "9:16", box: "w-3.5 h-6" },
  { val: "1:1", box: "w-4.5 h-4.5" },
  { val: "4:3", box: "w-5 h-4" },
  { val: "3:4", box: "w-4 h-5" },
] as const

const DURATION_PRESETS = [5, 10, 15, 30] as const

function useElapsedSeconds(startedAt: number | null): number {
  const [sec, setSec] = useState(0)

  useEffect(() => {
    if (startedAt == null) {
      setSec(0)
      return
    }
    const tick = () => setSec(Math.max(0, Math.floor((Date.now() - startedAt) / 1000)))
    tick()
    const id = window.setInterval(tick, 250)
    return () => window.clearInterval(id)
  }, [startedAt])

  return sec
}

async function fetchMediaAsDataUrl(url: string): Promise<{ dataUrl: string; bytes: number }> {
  const resp = await fetch(url, { credentials: "same-origin" })
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
  const blob = await resp.blob()
  if (blob.size > MAX_REF_BYTES) throw new Error("Reference image exceeds 40 MB")
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ""))
    reader.onerror = () => reject(new Error("Read failed"))
    reader.readAsDataURL(blob)
  })
  return { dataUrl, bytes: blob.size }
}

async function pollTask(
  api: ApiFn,
  path: string,
  intervalMs: number,
  initial: PollResponse | null,
  isMounted: () => boolean,
  onPhase: (status: string) => void
): Promise<PollResponse | null> {
  const deadline = Date.now() + 15 * 60 * 1000
  let failures = 0
  let current = initial

  while (Date.now() < deadline) {
    if (!isMounted()) return null
    if (current) {
      if (current.status === "completed" || current.status === "succeeded") return current
      if (current.status === "failed") throw new Error(current.error || "Failed")
      onPhase(current.status || "processing")
    }
    await new Promise((res) => setTimeout(res, intervalMs))
    if (!isMounted()) return null
    try {
      current = await api<PollResponse>(path)
      failures = 0
    } catch (err) {
      if (++failures >= 6) throw err
      current = null
    }
  }
  throw new Error("Timeout")
}

export function PlaygroundTab({
  api,
  media,
  tr,
  onMediaCreated,
  onRefreshMedia,
}: PlaygroundTabProps) {
  const [mode, setMode] = useState<StudioMode>("video")
  const [prompt, setPrompt] = useState(tr("play_default_vid"))
  const [ratio, setRatio] = useState("16:9")
  const [duration, setDuration] = useState("5")
  const [videoMode, setVideoMode] = useState<VideoMode>("auto")
  const [refs, setRefs] = useState<RefItem[]>([])
  const [dragActive, setDragActive] = useState(false)

  const [busy, setBusy] = useState(false)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [phase, setPhase] = useState("")
  const [stage, setStage] = useState<StageItem | null>(null)
  const [rawOpen, setRawOpen] = useState(false)

  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const mountedRef = useRef(true)
  const elapsed = useElapsedSeconds(startedAt)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const switchMode = (next: StudioMode) => {
    setMode(next)
    const defImg = tr("play_default_img")
    const defVid = tr("play_default_vid")
    if (next === "image" && (!prompt.trim() || prompt === defVid)) {
      setPrompt(defImg)
    } else if (next === "video" && (!prompt.trim() || prompt === defImg)) {
      setPrompt(defVid)
    }
    if (next === "image" && ratio === "21:9") setRatio("16:9")
  }

  const readFiles = (files: FileList | null) => {
    if (!files || !files.length) return
    let slots = Math.max(0, MAX_REFS - refs.length)
    let totalBytes = refs.reduce((sum, item) => sum + item.bytes, 0)
    let warnedLimit = false
    let warnedTotal = false

    Array.from(files).forEach((file) => {
      if (!file.type.startsWith("image/")) return
      if (file.size > MAX_REF_BYTES) {
        toast.error(tr("studio_toast_ref_size"))
        return
      }
      if (slots <= 0) {
        if (!warnedLimit) {
          toast.error(tr("studio_toast_ref_limit", { n: MAX_REFS }))
          warnedLimit = true
        }
        return
      }
      if (totalBytes + file.size > MAX_REF_TOTAL_BYTES) {
        if (!warnedTotal) {
          toast.error(tr("studio_toast_ref_total"))
          warnedTotal = true
        }
        return
      }
      slots -= 1
      totalBytes += file.size
      const reader = new FileReader()
      reader.onload = () => {
        if (typeof reader.result === "string") {
          const dataUrl = reader.result
          setRefs((prev) => {
            const curBytes = prev.reduce((sum, item) => sum + item.bytes, 0)
            if (prev.length >= MAX_REFS || curBytes + file.size > MAX_REF_TOTAL_BYTES) return prev
            return [
              ...prev,
              {
                id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
                dataUrl,
                name: file.name,
                bytes: file.size,
              },
            ]
          })
        }
      }
      reader.readAsDataURL(file)
    })
  }

  const insertRefTag = (index: number) => {
    const tag = `@Image${index + 1}`
    setPrompt((prev) => (prev.includes(tag) ? prev : `${prev.trim()} ${tag}`.trim()))
  }

  const attachMediaToVideo = async (url: string, label: string) => {
    try {
      const { dataUrl, bytes } = url.startsWith("data:")
        ? { dataUrl: url, bytes: Math.ceil((url.length * 3) / 4) }
        : await fetchMediaAsDataUrl(url)
      setRefs([{ id: `${Date.now()}`, dataUrl, name: label, bytes }])
      setMode("video")
      if (!prompt.trim() || prompt === tr("play_default_img")) {
        setPrompt(tr("play_default_vid"))
      }
      toast.success(tr("studio_toast_attached"))
      window.scrollTo({ top: 0, behavior: "smooth" })
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    }
  }

  const formatWait = (ph: string, sec: number) =>
    ph === "queued" || ph === "pending"
      ? `${tr("status_queued")} (${sec}s)...`
      : tr("play_waiting", { s: sec })

  const handleGenerate = async (e?: React.FormEvent) => {
    e?.preventDefault()
    const cleanPrompt = prompt.trim()
    if (!cleanPrompt || busy) return

    const t0 = Date.now()
    const runMode = mode
    const refPayload = refs.map((r) => ({ url: r.dataUrl }))

    setBusy(true)
    setStartedAt(t0)
    setPhase("processing")
    setStage(null)
    setRawOpen(false)

    try {
      let finalRes: PollResponse | null
      if (runMode === "image") {
        const body: Record<string, unknown> = {
          model: "muse-image-2.0",
          prompt: cleanPrompt,
          size: ratio,
        }
        if (refPayload.length) body.images = refPayload
        const created = await api<PollResponse>("/v1/images/tasks", { method: "POST", body })
        if (!created.id) throw new Error("Missing image task ID")
        finalRes = await pollTask(
          api,
          `/v1/images/tasks/${encodeURIComponent(created.id)}`,
          3000,
          created,
          () => mountedRef.current,
          setPhase
        )
      } else {
        const parsedDur = Math.max(4, Math.min(30, Math.round(Number(duration) || 5)))
        const body: Record<string, unknown> = {
          model: "muse-video-2.0",
          prompt: cleanPrompt,
          duration: parsedDur,
          size: ratio,
        }
        if (videoMode !== "auto") body.video_mode = videoMode
        if (refPayload.length) body.images = refPayload
        const created = await api<{ id?: string }>("/v1/videos", { method: "POST", body })
        if (!created.id) throw new Error("Missing video task ID")
        finalRes = await pollTask(
          api,
          `/v1/videos/${encodeURIComponent(created.id)}`,
          4000,
          null,
          () => mountedRef.current,
          setPhase
        )
      }

      if (!finalRes || !mountedRef.current) return
      const item = runMode === "image" ? finalRes.data?.[0] : finalRes.result
      setStage({
        kind: runMode,
        ok: true,
        url: item?.url || finalRes.url,
        bytes: item?.bytes,
        elapsedSec: ((Date.now() - t0) / 1000).toFixed(1),
        raw: finalRes,
        prompt: cleanPrompt,
      })
      void onMediaCreated()
    } catch (err) {
      if (!mountedRef.current) return
      const msg = err instanceof Error ? err.message : "Error"
      setStage({ kind: runMode, ok: false, error: msg, prompt: cleanPrompt })
      toast.error(msg)
    } finally {
      if (mountedRef.current) {
        setBusy(false)
        setStartedAt(null)
        setPhase("")
      }
    }
  }

  const ratios = mode === "video" ? VIDEO_RATIOS : IMAGE_RATIOS
  const recentItems = media.slice(0, 8)
  const durationNum = Math.max(4, Math.min(30, Math.round(Number(duration) || 5)))

  return (
    <div className="space-y-4" data-testid="studio-workspace">
      <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-[400px_minmax(0,1fr)]">
        {/* Left Studio Control Deck */}
        <Card className="flex flex-col">
          <CardContent className="flex-1">
            <form onSubmit={(e) => void handleGenerate(e)} className="space-y-4">
              <Tabs
                value={mode}
                onValueChange={(v) => switchMode(v as StudioMode)}
                className="w-full"
              >
                <TabsList className="grid h-9 w-full grid-cols-2">
                  <TabsTrigger value="video" className="gap-1.5" data-testid="studio-mode-video">
                    <Film className="size-3.5" />
                    <span>{tr("play_video")}</span>
                  </TabsTrigger>
                  <TabsTrigger value="image" className="gap-1.5" data-testid="studio-mode-image">
                    <ImageIcon className="size-3.5" />
                    <span>{tr("play_image")}</span>
                  </TabsTrigger>
                </TabsList>
              </Tabs>

              <div className="space-y-1.5">
                <div className="flex items-center justify-between">
                  <Label htmlFor="studio-prompt">{tr("label_prompt")}</Label>
                  <span className="font-mono text-[10px] text-muted-foreground">
                    {mode === "video" ? "POST /v1/videos" : "POST /v1/images/tasks"}
                  </span>
                </div>
                <Textarea
                  id="studio-prompt"
                  rows={4}
                  value={prompt}
                  onChange={(e) => setPrompt(e.target.value)}
                  onKeyDown={(e) => {
                    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !busy) {
                      e.preventDefault()
                      void handleGenerate()
                    }
                  }}
                  className="resize-none text-xs leading-relaxed"
                />
              </div>

              <div className="space-y-1.5">
                <Label>{tr("label_ratio")}</Label>
                <div className={cn("grid gap-1.5", mode === "video" ? "grid-cols-3" : "grid-cols-5")}>
                  {ratios.map((item) => {
                    const active = ratio === item.val
                    return (
                      <button
                        key={item.val}
                        type="button"
                        onClick={() => setRatio(item.val)}
                        className={cn(
                          "flex flex-col items-center justify-center gap-1 rounded-lg border px-2 py-2 text-[11px] transition-colors cursor-pointer",
                          active
                            ? "border-foreground/70 bg-accent text-foreground font-medium"
                            : "border-border bg-transparent text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                        )}
                      >
                        <span className={cn("rounded-[2px] border-[1.5px] border-current", item.box)} />
                        <span className="font-mono tabular-nums">{item.val}</span>
                      </button>
                    )
                  })}
                </div>
              </div>

              {mode === "video" && (
                <div className="space-y-3">
                  <div className="space-y-1.5">
                    <div className="flex items-center justify-between">
                      <Label htmlFor="studio-dur">{tr("label_duration")}</Label>
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                        {tr("studio_dur_range", { s: durationNum })}
                      </span>
                    </div>
                    <div className="grid grid-cols-[repeat(4,minmax(0,1fr))_72px] gap-1.5">
                      {DURATION_PRESETS.map((sec) => {
                        const active = durationNum === sec
                        return (
                          <button
                            key={sec}
                            type="button"
                            onClick={() => setDuration(String(sec))}
                            className={cn(
                              "h-8 rounded-lg border font-mono text-xs tabular-nums transition-colors cursor-pointer",
                              active
                                ? "border-foreground/70 bg-accent text-foreground font-medium"
                                : "border-border text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                            )}
                          >
                            {`${sec}s`}
                          </button>
                        )
                      })}
                      <Input
                        id="studio-dur"
                        type="number"
                        min={4}
                        max={30}
                        value={duration}
                        onChange={(e) => setDuration(e.target.value)}
                        className="h-8 px-2 text-center font-mono text-xs tabular-nums"
                      />
                    </div>
                  </div>

                  <div className="space-y-1.5">
                    <Label>{tr("label_video_mode")}</Label>
                    <div className="grid grid-cols-3 gap-1.5">
                      {(
                        [
                          { val: "auto" as const, label: tr("studio_mode_auto") },
                          { val: "edit" as const, label: tr("studio_mode_edit") },
                          { val: "extend" as const, label: tr("studio_mode_extend") },
                        ]
                      ).map((m) => (
                        <button
                          key={m.val}
                          type="button"
                          onClick={() => setVideoMode(m.val)}
                          className={cn(
                            "h-8 rounded-lg border text-xs transition-colors cursor-pointer",
                            videoMode === m.val
                              ? "border-foreground/70 bg-accent text-foreground font-medium"
                              : "border-border text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                          )}
                        >
                          {m.label}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {/* Reference Images Dropzone */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-1.5">
                    <Label>{tr("label_refs")}</Label>
                    {refs.length > 0 && (
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                        {`${refs.length}/${MAX_REFS}`}
                      </span>
                    )}
                  </div>
                  {refs.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setRefs([])}
                      className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      <Trash2 className="size-3" />
                      {tr("studio_clear_refs")}
                    </button>
                  )}
                </div>

                <div
                  onClick={() => fileInputRef.current?.click()}
                  onDragOver={(e) => {
                    e.preventDefault()
                    setDragActive(true)
                  }}
                  onDragLeave={() => setDragActive(false)}
                  onDrop={(e) => {
                    e.preventDefault()
                    setDragActive(false)
                    readFiles(e.dataTransfer.files)
                  }}
                  className={cn(
                    "flex items-center gap-2.5 rounded-lg border border-dashed p-2.5 transition-colors cursor-pointer",
                    dragActive
                      ? "border-foreground bg-accent"
                      : "border-border hover:border-foreground/40 hover:bg-muted/40"
                  )}
                >
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/*"
                    multiple
                    className="hidden"
                    onChange={(e) => {
                      readFiles(e.target.files)
                      e.target.value = ""
                    }}
                  />
                  <div className="flex size-8 shrink-0 items-center justify-center rounded-md border bg-background">
                    <Upload className="size-3.5 text-muted-foreground" />
                  </div>
                  <div className="min-w-0">
                    <div className="text-xs font-medium leading-tight">{tr("studio_drop_title")}</div>
                    <div className="text-[11px] text-muted-foreground leading-snug">
                      {tr("studio_drop_sub", { n: MAX_REFS })}
                    </div>
                  </div>
                </div>

                {refs.length > 0 && (
                  <div className="flex flex-wrap gap-2 pt-0.5">
                    {refs.map((item, idx) => (
                      <div
                        key={item.id}
                        className="group relative size-14 overflow-hidden rounded-md border bg-black"
                      >
                        <img src={item.dataUrl} alt={item.name} className="size-full object-cover" />
                        <button
                          type="button"
                          onClick={() => insertRefTag(idx)}
                          title={`@Image${idx + 1}`}
                          className="absolute bottom-0.5 left-0.5 rounded bg-black/80 px-1 py-0.2 font-mono text-[9px] text-zinc-100 hover:bg-primary hover:text-primary-foreground cursor-pointer"
                        >
                          {`@I${idx + 1}`}
                        </button>
                        <button
                          type="button"
                          onClick={() => setRefs((prev) => prev.filter((x) => x.id !== item.id))}
                          aria-label={tr("btn_delete")}
                          className="absolute top-0.5 right-0.5 flex size-4 items-center justify-center rounded-full bg-black/80 text-white hover:bg-destructive cursor-pointer"
                        >
                          <X className="size-2.5" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <Separator />

              <Button
                type="submit"
                size="lg"
                className="w-full justify-between"
                disabled={busy || !prompt.trim()}
                data-testid="studio-generate-btn"
              >
                <span className="inline-flex items-center gap-2">
                  {busy ? <Loader2 className="size-4 animate-spin" /> : <Sparkles className="size-4" />}
                  <span>
                    {busy
                      ? formatWait(phase, elapsed)
                      : mode === "video"
                        ? tr("btn_gen_video")
                        : tr("btn_gen_image")}
                  </span>
                </span>
                <span className="rounded bg-background/15 px-2 py-0.5 font-mono text-[11px] tabular-nums">
                  {mode === "video" ? `${ratio}, ${durationNum}s` : ratio}
                </span>
              </Button>
            </form>
          </CardContent>
        </Card>

        {/* Right Cinema Preview Stage */}
        <Card className="flex min-h-[540px] flex-col">
          <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 border-b pb-3">
            <div className="flex items-center gap-2">
              <CardTitle className="text-sm">{tr("studio_stage_title")}</CardTitle>
              <Badge
                variant={
                  busy
                    ? "warning"
                    : stage?.ok
                      ? "success"
                      : stage && !stage.ok
                        ? "destructive"
                        : "secondary"
                }
              >
                {busy
                  ? formatWait(phase, elapsed)
                  : stage?.ok
                    ? tr("play_ok")
                    : stage && !stage.ok
                      ? tr("play_fail")
                      : tr("studio_stage_ready")}
              </Badge>
              {stage?.ok && stage.elapsedSec && (
                <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                  {`${stage.elapsedSec}s${stage.bytes ? `, ${fmtBytes(stage.bytes)}` : ""}`}
                </span>
              )}
            </div>

            {stage?.ok && stage.url && (
              <div className="flex flex-wrap items-center gap-1.5">
                {stage.kind === "image" && (
                  <Button
                    type="button"
                    size="xs"
                    onClick={() => void attachMediaToVideo(stage.url!, "stage-image")}
                  >
                    <Play className="size-3" />
                    {tr("studio_btn_use_video")}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => {
                    const full = stage.url!.startsWith("http")
                      ? stage.url!
                      : `${window.location.origin}${stage.url!}`
                    void copyToClipboard(full)
                      .then(() => toast.success(tr("toast_copied")))
                      .catch(() => toast.error(tr("toast_copy_fail")))
                  }}
                >
                  <Copy className="size-3" />
                  {tr("studio_btn_copy_url")}
                </Button>
                <Button type="button" variant="outline" size="xs" asChild>
                  <a href={stage.url} download>
                    <Download className="size-3" />
                    {tr("studio_btn_download")}
                  </a>
                </Button>
              </div>
            )}
          </CardHeader>

          <CardContent className="flex flex-1 flex-col gap-3 pt-4">
            <div
              data-testid="studio-stage-canvas"
              className="studio-stage-grid relative flex flex-1 flex-col items-center justify-center gap-3 overflow-hidden rounded-xl border bg-muted/20 p-5 text-center"
            >
              {busy ? (
                <div className="flex flex-col items-center gap-3">
                  <Loader2 className="size-8 animate-spin text-foreground" />
                  <div className="rounded-full border bg-background/90 px-3.5 py-1.5 font-mono text-xs text-muted-foreground tabular-nums">
                    {formatWait(phase, elapsed)}
                  </div>
                </div>
              ) : stage?.ok && stage.url ? (
                stage.kind === "video" ? (
                  <video
                    src={stage.url}
                    controls
                    playsInline
                    className="max-h-[460px] max-w-full rounded-lg border bg-black shadow-md"
                  />
                ) : (
                  <img
                    src={stage.url}
                    alt={stage.prompt || ""}
                    className="max-h-[460px] max-w-full rounded-lg border bg-black/30 object-contain shadow-md"
                  />
                )
              ) : stage && !stage.ok ? (
                <div className="max-w-md rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-500">
                  {stage.error}
                </div>
              ) : (
                <div className="flex max-w-sm flex-col items-center gap-3">
                  <div className="flex size-12 items-center justify-center rounded-xl border bg-background shadow-xs">
                    {mode === "video" ? (
                      <Video className="size-5 text-muted-foreground" />
                    ) : (
                      <ImageIcon className="size-5 text-muted-foreground" />
                    )}
                  </div>
                  <div className="space-y-1">
                    <p className="text-sm font-medium">{tr("studio_stage_empty_title")}</p>
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      {tr("studio_stage_empty_sub")}
                    </p>
                  </div>
                </div>
              )}
            </div>

            {Boolean(stage?.raw) && (
              <div>
                <button
                  type="button"
                  onClick={() => setRawOpen((v) => !v)}
                  className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                >
                  {rawOpen ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                  JSON
                </button>
                {rawOpen && (
                  <pre className="mt-1.5 max-h-48 overflow-auto rounded-lg border bg-muted/30 p-3 font-mono text-[11px]">
                    {JSON.stringify(stage?.raw, null, 2)}
                  </pre>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Bottom Recent Creations Filmstrip */}
      <Card>
        <CardHeader className="flex-row items-center justify-between gap-2 pb-3">
          <div className="flex items-center gap-2">
            <CardTitle className="text-sm">{tr("studio_recent_title")}</CardTitle>
            <Badge variant="secondary" className="font-mono text-[11px] tabular-nums">
              {media.length}
            </Badge>
          </div>
          <Button type="button" variant="outline" size="xs" onClick={() => void onRefreshMedia()}>
            <RefreshCw className="size-3" />
            {tr("btn_refresh")}
          </Button>
        </CardHeader>
        <CardContent>
          {!recentItems.length ? (
            <div className="rounded-lg border border-dashed py-8 text-center text-xs text-muted-foreground">
              {tr("studio_recent_empty")}
            </div>
          ) : (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
              {recentItems.map((m) => {
                const isVideo = m.kind === "video"
                return (
                  <div
                    key={m.name}
                    className="group overflow-hidden rounded-lg border bg-background transition-colors hover:border-foreground/30"
                  >
                    <button
                      type="button"
                      onClick={() => {
                        setStage({
                          kind: isVideo ? "video" : "image",
                          ok: true,
                          url: m.url,
                          bytes: m.bytes,
                          prompt: m.name,
                        })
                        window.scrollTo({ top: 0, behavior: "smooth" })
                      }}
                      className="relative block aspect-video w-full overflow-hidden bg-muted/40 cursor-pointer"
                    >
                      {isVideo ? (
                        <>
                          {m.thumbnail_url && (
                            <img
                              src={m.thumbnail_url}
                              alt={m.name}
                              loading="lazy"
                              className="size-full object-cover"
                            />
                          )}
                          <span className="absolute inset-0 flex items-center justify-center bg-black/20">
                            <span className="flex size-8 items-center justify-center rounded-full bg-black/70 text-white shadow-md transition-transform group-hover:scale-105">
                              <Play className="size-3.5 fill-current ml-0.5" />
                            </span>
                          </span>
                        </>
                      ) : (
                        <img
                          src={m.url}
                          alt={m.name}
                          loading="lazy"
                          className="size-full object-cover transition-transform duration-300 group-hover:scale-[1.03]"
                        />
                      )}
                      <Badge
                        variant={isVideo ? "info" : "purple"}
                        className="absolute top-2 left-2 text-[10px] backdrop-blur-xs"
                      >
                        {isVideo ? tr("kind_video") : tr("kind_image")}
                      </Badge>
                    </button>

                    <div className="flex items-center justify-between gap-2 p-2">
                      <div className="min-w-0">
                        <div className="truncate font-mono text-[11px]" title={m.name}>
                          {m.name}
                        </div>
                        <div className="font-mono text-[10px] text-muted-foreground tabular-nums">
                          {`${fmtBytes(m.bytes)}, ${fmtTime(m.mtime).slice(5, 16)}`}
                        </div>
                      </div>
                      <div className="flex shrink-0 items-center gap-0.5">
                        {!isVideo && (
                          <Button
                            type="button"
                            variant="ghost"
                            size="icon-xs"
                            title={tr("studio_btn_use_video")}
                            onClick={() => void attachMediaToVideo(m.url, m.name)}
                          >
                            <Film className="size-3" />
                          </Button>
                        )}
                        <Button type="button" variant="ghost" size="icon-xs" asChild title={tr("studio_btn_download")}>
                          <a href={m.url} download>
                            <Download className="size-3" />
                          </a>
                        </Button>
                      </div>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

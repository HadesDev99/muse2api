import { useEffect, useMemo, useRef, useState } from "react"
import {
  ChevronDown,
  ChevronRight,
  Copy,
  Download,
  FileText,
  Film,
  Image as ImageIcon,
  Link2,
  Loader2,
  Music,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Upload,
  Video,
  Wand2,
  X,
} from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import { formatPlaygroundErrorReport } from "@/lib/diagnostics"
import { translate, translateServerMessage, type TextKey } from "@/lib/i18n"
import { readPersisted, usePersistedState, writePersisted } from "@/lib/storage"
import type { Lang, MediaItem } from "@/lib/types"
import { cn, copyToClipboard, fmtBytes, fmtTime } from "@/lib/utils"

interface PlaygroundTabProps {
  api: ApiFn
  lang: Lang
  media: MediaItem[]
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onMediaCreated: () => Promise<void> | void
  onRefreshMedia: () => Promise<void> | void
}

type StudioMode = "video" | "image"
type VideoMode = "auto" | "edit" | "extend"
type RefKind = "image" | "video" | "audio" | "document"
type ResponseFormat = "url" | "b64_json"

interface RefItem {
  id: string
  kind: RefKind
  url: string
  previewUrl?: string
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
  request?: Record<string, unknown>
  raw?: unknown
  prompt?: string
}

interface PollResponse {
  id?: string
  status?: string
  error?: string
  url?: string
  data?: Array<{ url?: string; b64_json?: string; bytes?: number }>
  result?: { url?: string; bytes?: number }
}

const MAX_REFS = 10
const MAX_REF_BYTES = 40 * 1024 * 1024
const MAX_REF_TOTAL_BYTES = 100 * 1024 * 1024

const REF_ACCEPT =
  "image/*,video/mp4,video/webm,video/quicktime,.mp4,.webm,.mov,audio/mpeg,audio/wav,audio/mp4,audio/ogg,audio/flac,audio/aac,.mp3,.wav,.m4a,.ogg,.flac,.aac,application/pdf,.pdf"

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
const VIDEO_MODELS = ["muse-video-2.0", "muse-video"] as const
const IMAGE_MODELS = ["muse-image-2.0", "muse-image"] as const
const VIDEO_RESOLUTIONS = ["auto", "720p", "1080p"] as const

function detectRefKindFromMimeOrName(mime: string, name: string): RefKind | null {
  const m = (mime || "").toLowerCase()
  const lower = (name || "").toLowerCase().split("?", 1)[0]
  if (m.startsWith("image/") || /\.(png|jpe?g|webp|gif|heic|heif)$/.test(lower)) return "image"
  if (m.startsWith("video/") || /\.(mp4|webm|mov|m4v)$/.test(lower)) return "video"
  if (m.startsWith("audio/") || /\.(mp3|wav|m4a|ogg|flac|aac)$/.test(lower)) return "audio"
  if (m === "application/pdf" || lower.endsWith(".pdf")) return "document"
  return null
}

function b64ToImageDataUrl(b64: string): string {
  const clean = b64.trim()
  if (clean.startsWith("data:")) return clean
  let mime = "image/png"
  if (clean.startsWith("/9j/")) mime = "image/jpeg"
  else if (clean.startsWith("UklGR")) mime = "image/webp"
  else if (clean.startsWith("R0lGOD")) mime = "image/gif"
  return `data:${mime};base64,${clean}`
}

function summarizeJsonValue(val: unknown): unknown {
  if (typeof val === "string") {
    if (val.startsWith("data:") && val.length > 140) {
      const head = val.slice(0, val.indexOf(",") + 1) || "data:...,"
      const kb = Math.round((val.length * 3) / 4 / 1024)
      return `${head}<base64 ${kb} KB>`
    }
    if (val.length > 600 && /^[A-Za-z0-9+/=\s]+$/.test(val.slice(0, 200))) {
      const kb = Math.round((val.length * 3) / 4 / 1024)
      return `<base64 ${kb} KB>`
    }
    return val
  }
  if (Array.isArray(val)) return val.map(summarizeJsonValue)
  if (val && typeof val === "object") {
    const out: Record<string, unknown> = {}
    for (const [k, v] of Object.entries(val as Record<string, unknown>)) {
      out[k] = summarizeJsonValue(v)
    }
    return out
  }
  return val
}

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

async function fetchMediaAsDataUrl(url: string): Promise<{ dataUrl: string; bytes: number; mime: string }> {
  const resp = await fetch(url, { credentials: "same-origin" })
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
  const blob = await resp.blob()
  if (blob.size > MAX_REF_BYTES) throw new Error("Reference file exceeds 40 MB")
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ""))
    reader.onerror = () => reject(new Error("Read failed"))
    reader.readAsDataURL(blob)
  })
  return { dataUrl, bytes: blob.size, mime: blob.type }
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
  lang,
  media,
  tr,
  onMediaCreated,
  onRefreshMedia,
}: PlaygroundTabProps) {
  const [mode, setMode] = usePersistedState<StudioMode>(
    "muse2api_studio_mode",
    "video",
    (v): v is StudioMode => v === "video" || v === "image"
  )
  const [prompt, setPrompt] = usePersistedState<string>(
    "muse2api_studio_prompt",
    () => tr("play_default_vid"),
    (v): v is string => typeof v === "string"
  )
  const [ratio, setRatio] = usePersistedState<string>(
    "muse2api_studio_ratio",
    "16:9",
    (v): v is string => typeof v === "string" && ["16:9", "9:16", "1:1", "21:9", "4:3", "3:4"].includes(v)
  )
  const [duration, setDuration] = usePersistedState<string>(
    "muse2api_studio_duration",
    "5",
    (v): v is string => typeof v === "string"
  )
  const [videoMode, setVideoMode] = usePersistedState<VideoMode>(
    "muse2api_studio_vmode",
    "auto",
    (v): v is VideoMode => v === "auto" || v === "edit" || v === "extend"
  )
  const [refs, setRefs] = useState<RefItem[]>(() =>
    readPersisted<RefItem[]>(
      "muse2api_studio_remote_refs",
      [],
      (v): v is RefItem[] =>
        Array.isArray(v) &&
        v.every(
          (it) =>
            Boolean(it) &&
            typeof it === "object" &&
            typeof (it as RefItem).url === "string" &&
            /^https?:\/\//i.test((it as RefItem).url)
        )
    )
  )
  const [dragActive, setDragActive] = useState(false)

  // Remote URL input toggle
  const [urlOpen, setUrlOpen] = useState(false)
  const [urlInput, setUrlInput] = useState("")
  const [urlKind, setUrlKind] = useState<RefKind>("image")

  // Advanced API options (persisted across reloads)
  const [advOpen, setAdvOpen] = usePersistedState<boolean>(
    "muse2api_studio_adv_open",
    false,
    (v): v is boolean => typeof v === "boolean"
  )
  const [videoModel, setVideoModel] = usePersistedState<string>(
    "muse2api_studio_vid_model",
    "muse-video-2.0",
    (v): v is string => typeof v === "string"
  )
  const [imageModel, setImageModel] = usePersistedState<string>(
    "muse2api_studio_img_model",
    "muse-image-2.0",
    (v): v is string => typeof v === "string"
  )
  const [resolution, setResolution] = usePersistedState<string>(
    "muse2api_studio_resolution",
    "auto",
    (v): v is string => typeof v === "string"
  )
  const [responseFormat, setResponseFormat] = usePersistedState<ResponseFormat>(
    "muse2api_studio_resp_fmt",
    "url",
    (v): v is ResponseFormat => v === "url" || v === "b64_json"
  )
  const [timeoutSec, setTimeoutSec] = usePersistedState<string>(
    "muse2api_studio_timeout",
    "",
    (v): v is string => typeof v === "string"
  )
  const [extraText, setExtraText] = usePersistedState<string>(
    "muse2api_studio_extra",
    "",
    (v): v is string => typeof v === "string"
  )

  useEffect(() => {
    const remoteOnly = refs.filter((r) => /^https?:\/\//i.test(r.url))
    writePersisted("muse2api_studio_remote_refs", remoteOnly)
  }, [refs])

  useEffect(() => {
    const defaults = [
      translate("vi", "play_default_vid"),
      translate("en", "play_default_vid"),
      translate("vi", "play_default_img"),
      translate("en", "play_default_img"),
    ]
    if (defaults.includes(prompt)) {
      const target = tr(mode === "image" ? "play_default_img" : "play_default_vid")
      if (prompt !== target) setPrompt(target)
    }
  }, [lang, mode, prompt, setPrompt, tr])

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

  // Compute per-kind indices (@Image1, @Video1, @Audio1) matching backend _reference_legend order.
  const taggedRefs = useMemo(() => {
    const counts: Record<RefKind, number> = { image: 0, video: 0, audio: 0, document: 0 }
    return refs.map((item) => {
      counts[item.kind] += 1
      const num = counts[item.kind]
      const fullTag =
        item.kind === "image"
          ? `@Image${num}`
          : item.kind === "video"
            ? `@Video${num}`
            : item.kind === "audio"
              ? `@Audio${num}`
              : ""
      const shortTag =
        item.kind === "image"
          ? `@I${num}`
          : item.kind === "video"
            ? `@V${num}`
            : item.kind === "audio"
              ? `@A${num}`
              : `PDF${num}`
      return { item, num, fullTag, shortTag }
    })
  }, [refs])

  const hasRefVideo = refs.some((r) => r.kind === "video")

  const activeAdvCount = useMemo(() => {
    let n = 0
    if (mode === "video") {
      if (videoModel !== "muse-video-2.0") n += 1
      if (resolution !== "auto") n += 1
    } else {
      if (imageModel !== "muse-image-2.0") n += 1
      if (responseFormat !== "url") n += 1
    }
    if (timeoutSec.trim()) n += 1
    if (extraText.trim()) n += 1
    return n
  }, [mode, videoModel, imageModel, resolution, responseFormat, timeoutSec, extraText])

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
    let warnedType = false

    Array.from(files).forEach((file) => {
      const kind = detectRefKindFromMimeOrName(file.type, file.name)
      if (!kind) {
        if (!warnedType) {
          toast.error(tr("studio_toast_ref_type"))
          warnedType = true
        }
        return
      }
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
                kind,
                url: dataUrl,
                previewUrl: kind === "image" ? dataUrl : undefined,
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

  const handleAddRemoteUrl = () => {
    const clean = urlInput.trim()
    if (!clean) return
    if (!/^https?:\/\/\S+/i.test(clean)) {
      toast.error(tr("studio_url_invalid"))
      return
    }
    if (refs.length >= MAX_REFS) {
      toast.error(tr("studio_toast_ref_limit", { n: MAX_REFS }))
      return
    }
    const guessed = detectRefKindFromMimeOrName("", clean) || urlKind
    const label = clean.split("/").pop()?.split("?", 1)[0] || clean
    setRefs((prev) => [
      ...prev,
      {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        kind: guessed,
        url: clean,
        previewUrl: guessed === "image" ? clean : undefined,
        name: label,
        bytes: 0,
      },
    ])
    setUrlInput("")
    setUrlOpen(false)
  }

  const insertTag = (tag: string) => {
    if (!tag) return
    setPrompt((prev) => (prev.includes(tag) ? prev : `${prev.trim()} ${tag}`.trim()))
  }

  const attachMediaRef = async (
    url: string,
    label: string,
    refKind: "image" | "video",
    targetMode: StudioMode,
    nextVideoMode?: VideoMode,
    previewUrl?: string
  ) => {
    try {
      const { dataUrl, bytes } = url.startsWith("data:")
        ? { dataUrl: url, bytes: Math.ceil((url.length * 3) / 4) }
        : await fetchMediaAsDataUrl(url)
      setRefs([
        {
          id: `${Date.now()}`,
          kind: refKind,
          url: dataUrl,
          previewUrl: refKind === "image" ? dataUrl : previewUrl,
          name: label,
          bytes,
        },
      ])
      setMode(targetMode)
      if (targetMode === "video" && nextVideoMode) {
        setVideoMode(nextVideoMode)
      }
      if (targetMode === "image" && ratio === "21:9") {
        setRatio("16:9")
      }
      if (refKind === "video" && targetMode === "video") {
        setPrompt((prev) => (prev.includes("@Video1") ? prev : `@Video1 ${prev.trim()}`.trim()))
      } else if (targetMode === "video" && (!prompt.trim() || prompt === tr("play_default_img"))) {
        setPrompt(tr("play_default_vid"))
      } else if (targetMode === "image" && (!prompt.trim() || prompt === tr("play_default_vid"))) {
        setPrompt(tr("play_default_img"))
      }

      if (targetMode === "image") {
        toast.success(tr("studio_toast_attached_edit_img"))
      } else if (refKind === "video" && nextVideoMode === "edit") {
        toast.success(tr("studio_toast_attached_video_edit"))
      } else if (refKind === "video" && nextVideoMode === "extend") {
        toast.success(tr("studio_toast_attached_video_extend"))
      } else {
        toast.success(tr("studio_toast_attached"))
      }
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
    const imagesPayload = refs.filter((r) => r.kind === "image").map((r) => ({ url: r.url }))
    const videosPayload = refs.filter((r) => r.kind === "video").map((r) => ({ url: r.url }))
    const audiosPayload = refs.filter((r) => r.kind === "audio").map((r) => ({ url: r.url }))
    const filesPayload = refs.filter((r) => r.kind === "document").map((r) => ({ url: r.url }))

    const parsedTimeout = timeoutSec.trim()
      ? Math.max(10, Math.min(600, Math.round(Number(timeoutSec))))
      : null
    const cleanExtra = extraText.trim()

    setBusy(true)
    setStartedAt(t0)
    setPhase("processing")
    setStage(null)
    setRawOpen(false)

    let requestBody: Record<string, unknown> = {}
    try {
      let finalRes: PollResponse | null
      if (runMode === "image") {
        requestBody = {
          model: imageModel,
          prompt: cleanPrompt,
          size: ratio,
          response_format: responseFormat,
        }
        if (imagesPayload.length) requestBody.images = imagesPayload
        if (videosPayload.length) requestBody.videos = videosPayload
        if (audiosPayload.length) requestBody.audios = audiosPayload
        if (filesPayload.length) requestBody.files = filesPayload
        if (parsedTimeout && !Number.isNaN(parsedTimeout)) requestBody.timeout = parsedTimeout
        if (cleanExtra) requestBody.extra = cleanExtra

        const created = await api<PollResponse>("/v1/images/tasks", { method: "POST", body: requestBody })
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
        requestBody = {
          model: videoModel,
          prompt: cleanPrompt,
          duration: parsedDur,
          size: ratio,
        }
        if (videoMode !== "auto") requestBody.video_mode = videoMode
        if (resolution !== "auto") requestBody.resolution = resolution
        if (imagesPayload.length) requestBody.images = imagesPayload
        if (videosPayload.length) requestBody.videos = videosPayload
        if (audiosPayload.length) requestBody.audios = audiosPayload
        if (filesPayload.length) requestBody.files = filesPayload
        if (parsedTimeout && !Number.isNaN(parsedTimeout)) requestBody.timeout = parsedTimeout
        if (cleanExtra) requestBody.extra = cleanExtra

        const created = await api<{ id?: string }>("/v1/videos", { method: "POST", body: requestBody })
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
      const imgItem = runMode === "image" ? finalRes.data?.[0] : undefined
      const vidItem = runMode === "video" ? finalRes.result : undefined
      const resolvedUrl =
        runMode === "image"
          ? imgItem?.url || (imgItem?.b64_json ? b64ToImageDataUrl(imgItem.b64_json) : finalRes.url)
          : vidItem?.url || finalRes.url
      setStage({
        kind: runMode,
        ok: true,
        url: resolvedUrl,
        bytes: runMode === "image" ? imgItem?.bytes : vidItem?.bytes,
        elapsedSec: ((Date.now() - t0) / 1000).toFixed(1),
        request: requestBody,
        raw: finalRes,
        prompt: cleanPrompt,
      })
      void onMediaCreated()
    } catch (err) {
      if (!mountedRef.current) return
      const rawMsg = err instanceof Error ? err.message : "Error"
      const msg = translateServerMessage(rawMsg, lang) || rawMsg
      setStage({ kind: runMode, ok: false, error: msg, request: requestBody, prompt: cleanPrompt })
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
                          data-testid={`studio-vmode-${m.val}`}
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
                    {videoMode !== "auto" && !hasRefVideo && (
                      <p className="text-[11px] text-amber-600 dark:text-amber-400">
                        {tr("studio_mode_need_video")}
                      </p>
                    )}
                  </div>
                </div>
              )}

              {/* Multimodal Reference Media Dropzone (Image, Video, Audio, PDF + Remote URL) */}
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5">
                    <Label>{tr("label_refs")}</Label>
                    {refs.length > 0 && (
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                        {`${refs.length}/${MAX_REFS}`}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      data-testid="studio-add-url-toggle"
                      onClick={() => setUrlOpen((v) => !v)}
                      className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      <Link2 className="size-3" />
                      {tr("studio_add_url")}
                    </button>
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
                </div>

                {urlOpen && (
                  <div className="flex items-center gap-1.5" data-testid="studio-url-bar">
                    <Select value={urlKind} onValueChange={(v) => setUrlKind(v as RefKind)}>
                      <SelectTrigger size="sm" className="h-8 w-[88px] shrink-0 text-xs">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="image">{tr("studio_ref_kind_image")}</SelectItem>
                        <SelectItem value="video">{tr("studio_ref_kind_video")}</SelectItem>
                        <SelectItem value="audio">{tr("studio_ref_kind_audio")}</SelectItem>
                        <SelectItem value="document">{tr("studio_ref_kind_doc")}</SelectItem>
                      </SelectContent>
                    </Select>
                    <Input
                      value={urlInput}
                      onChange={(e) => setUrlInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault()
                          handleAddRemoteUrl()
                        }
                      }}
                      placeholder={tr("studio_url_placeholder")}
                      className="h-8 text-xs font-mono"
                      data-testid="studio-url-input"
                    />
                    <Button
                      type="button"
                      size="xs"
                      variant="outline"
                      onClick={handleAddRemoteUrl}
                      data-testid="studio-url-add-btn"
                    >
                      <Plus className="size-3" />
                      {tr("studio_url_add_btn")}
                    </Button>
                  </div>
                )}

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
                    accept={REF_ACCEPT}
                    multiple
                    className="hidden"
                    data-testid="studio-ref-file-input"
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

                {taggedRefs.length > 0 && (
                  <div className="flex flex-wrap gap-2 pt-0.5" data-testid="studio-ref-list">
                    {taggedRefs.map(({ item, fullTag, shortTag }) => (
                      <div
                        key={item.id}
                        title={item.name}
                        className="group relative flex size-14 items-center justify-center overflow-hidden rounded-md border bg-muted/60"
                      >
                        {item.kind === "image" && item.previewUrl ? (
                          <img src={item.previewUrl} alt={item.name} className="size-full object-cover" />
                        ) : item.kind === "video" && item.previewUrl ? (
                          <>
                            <img src={item.previewUrl} alt={item.name} className="size-full object-cover opacity-80" />
                            <Video className="absolute size-4 text-white drop-shadow" />
                          </>
                        ) : item.kind === "video" ? (
                          <div className="flex flex-col items-center gap-0.5 text-muted-foreground">
                            <Video className="size-4" />
                            <span className="max-w-12 truncate px-0.5 text-[9px]">{item.name}</span>
                          </div>
                        ) : item.kind === "audio" ? (
                          <div className="flex flex-col items-center gap-0.5 text-muted-foreground">
                            <Music className="size-4" />
                            <span className="max-w-12 truncate px-0.5 text-[9px]">{item.name}</span>
                          </div>
                        ) : (
                          <div className="flex flex-col items-center gap-0.5 text-muted-foreground">
                            <FileText className="size-4" />
                            <span className="max-w-12 truncate px-0.5 text-[9px]">{item.name}</span>
                          </div>
                        )}
                        <button
                          type="button"
                          disabled={!fullTag}
                          onClick={() => insertTag(fullTag)}
                          title={fullTag || item.name}
                          className="absolute bottom-0.5 left-0.5 rounded bg-black/80 px-1 py-0.2 font-mono text-[9px] text-zinc-100 hover:bg-primary hover:text-primary-foreground cursor-pointer disabled:cursor-default"
                        >
                          {shortTag}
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

              {/* Advanced API Options (Model, Resolution, Response Format, Timeout, Extra) */}
              <div className="rounded-lg border bg-muted/20">
                <button
                  type="button"
                  data-testid="studio-advanced-toggle"
                  onClick={() => setAdvOpen((v) => !v)}
                  className="flex w-full items-center justify-between px-3 py-2 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                >
                  <span className="inline-flex items-center gap-1.5 font-medium">
                    <SlidersHorizontal className="size-3.5" />
                    <span>{tr("studio_advanced")}</span>
                    {activeAdvCount > 0 && (
                      <Badge variant="info" className="h-4 px-1.5 text-[10px]">
                        {activeAdvCount}
                      </Badge>
                    )}
                  </span>
                  {advOpen ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                </button>

                {advOpen && (
                  <div className="space-y-3 border-t px-3 py-3" data-testid="studio-advanced-panel">
                    <div className="grid grid-cols-2 gap-2">
                      <div className="space-y-1">
                        <Label className="text-[11px]">{tr("studio_label_model")}</Label>
                        {mode === "video" ? (
                          <Select value={videoModel} onValueChange={setVideoModel}>
                            <SelectTrigger size="sm" className="h-8 text-xs font-mono bg-background">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {VIDEO_MODELS.map((m) => (
                                <SelectItem key={m} value={m} className="font-mono text-xs">
                                  {m}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        ) : (
                          <Select value={imageModel} onValueChange={setImageModel}>
                            <SelectTrigger size="sm" className="h-8 text-xs font-mono bg-background">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {IMAGE_MODELS.map((m) => (
                                <SelectItem key={m} value={m} className="font-mono text-xs">
                                  {m}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        )}
                      </div>

                      {mode === "video" ? (
                        <div className="space-y-1">
                          <Label className="text-[11px]">{tr("studio_label_resolution")}</Label>
                          <Select value={resolution} onValueChange={setResolution}>
                            <SelectTrigger size="sm" className="h-8 text-xs font-mono bg-background">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {VIDEO_RESOLUTIONS.map((r) => (
                                <SelectItem key={r} value={r} className="font-mono text-xs">
                                  {r === "auto" ? tr("studio_res_auto") : r}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        </div>
                      ) : (
                        <div className="space-y-1">
                          <Label className="text-[11px]">{tr("studio_label_response_format")}</Label>
                          <Select
                            value={responseFormat}
                            onValueChange={(v) => setResponseFormat(v as ResponseFormat)}
                          >
                            <SelectTrigger size="sm" className="h-8 text-xs font-mono bg-background">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="url" className="font-mono text-xs">
                                url
                              </SelectItem>
                              <SelectItem value="b64_json" className="font-mono text-xs">
                                b64_json
                              </SelectItem>
                            </SelectContent>
                          </Select>
                        </div>
                      )}
                    </div>

                    <div className="space-y-1">
                      <Label htmlFor="studio-timeout" className="text-[11px]">
                        {tr("studio_label_timeout")}
                      </Label>
                      <Input
                        id="studio-timeout"
                        type="number"
                        min={10}
                        max={600}
                        value={timeoutSec}
                        onChange={(e) => setTimeoutSec(e.target.value)}
                        placeholder={tr("studio_timeout_placeholder")}
                        className="h-8 text-xs font-mono bg-background"
                      />
                    </div>

                    <div className="space-y-1">
                      <Label htmlFor="studio-extra" className="text-[11px]">
                        {tr("studio_label_extra")}
                      </Label>
                      <Input
                        id="studio-extra"
                        value={extraText}
                        onChange={(e) => setExtraText(e.target.value)}
                        placeholder={tr("studio_extra_placeholder")}
                        className="h-8 text-xs bg-background"
                      />
                    </div>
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
                {stage.kind === "image" ? (
                  <>
                    <Button
                      type="button"
                      size="xs"
                      onClick={() => void attachMediaRef(stage.url!, "stage-image.png", "image", "video")}
                    >
                      <Play className="size-3" />
                      {tr("studio_btn_use_video")}
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => void attachMediaRef(stage.url!, "stage-image.png", "image", "image")}
                    >
                      <Pencil className="size-3" />
                      {tr("studio_btn_edit_image")}
                    </Button>
                  </>
                ) : (
                  <>
                    <Button
                      type="button"
                      size="xs"
                      onClick={() => void attachMediaRef(stage.url!, "stage-video.mp4", "video", "video", "edit")}
                    >
                      <Wand2 className="size-3" />
                      {tr("studio_btn_edit_video")}
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => void attachMediaRef(stage.url!, "stage-video.mp4", "video", "video", "extend")}
                    >
                      <Play className="size-3" />
                      {tr("studio_btn_extend_video")}
                    </Button>
                  </>
                )}
                {!stage.url.startsWith("data:") && (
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
                )}
                <Button type="button" variant="outline" size="xs" asChild>
                  <a
                    href={stage.url}
                    download={
                      stage.url.startsWith("data:")
                        ? stage.kind === "image"
                          ? `muse-image.${stage.url.startsWith("data:image/jpeg") ? "jpg" : stage.url.startsWith("data:image/webp") ? "webp" : "png"}`
                          : "muse-video.mp4"
                        : true
                    }
                  >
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
                <div className="max-w-md rounded-lg border border-red-500/30 bg-red-500/10 px-4 py-3 text-xs text-red-500 flex flex-col gap-2">
                  <div className="break-words">{stage.error}</div>
                  <div className="flex justify-end">
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      data-testid="btn-copy-playground-error"
                      onClick={async () => {
                        try {
                          await copyToClipboard(
                            formatPlaygroundErrorReport(
                              stage.kind,
                              stage.prompt || "",
                              stage.error || ""
                            )
                          )
                          toast.success(tr("toast_error_copied"))
                        } catch {
                          toast.error(tr("toast_copy_fail"))
                        }
                      }}
                    >
                      <Copy className="size-3" />
                      {tr("btn_copy_error")}
                    </Button>
                  </div>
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

            {Boolean(stage?.raw || stage?.request) && (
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
                    {JSON.stringify(
                      summarizeJsonValue(
                        stage?.raw ? { request: stage.request, response: stage.raw } : { request: stage?.request }
                      ),
                      null,
                      2
                    )}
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
                        {isVideo ? (
                          <>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-xs"
                              title={tr("studio_btn_edit_video")}
                              onClick={() =>
                                void attachMediaRef(
                                  m.url,
                                  m.name,
                                  "video",
                                  "video",
                                  "edit",
                                  m.thumbnail_url || undefined
                                )
                              }
                            >
                              <Wand2 className="size-3" />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-xs"
                              title={tr("studio_btn_extend_video")}
                              onClick={() =>
                                void attachMediaRef(
                                  m.url,
                                  m.name,
                                  "video",
                                  "video",
                                  "extend",
                                  m.thumbnail_url || undefined
                                )
                              }
                            >
                              <Play className="size-3" />
                            </Button>
                          </>
                        ) : (
                          <>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-xs"
                              title={tr("studio_btn_use_video")}
                              onClick={() => void attachMediaRef(m.url, m.name, "image", "video")}
                            >
                              <Film className="size-3" />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="icon-xs"
                              title={tr("studio_btn_edit_image")}
                              onClick={() => void attachMediaRef(m.url, m.name, "image", "image")}
                            >
                              <Pencil className="size-3" />
                            </Button>
                          </>
                        )}
                        <Button type="button" variant="ghost" size="icon-xs" asChild title={tr("studio_btn_download")}>
                          <a href={m.url} download={m.name}>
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

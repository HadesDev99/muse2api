import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  FileText,
  Film,
  Image as ImageIcon,
  Layers,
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
  XCircle,
} from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Switch } from "@/components/ui/switch"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import { formatPlaygroundErrorReport } from "@/lib/diagnostics"
import { translate, translateServerMessage, type TextKey } from "@/lib/i18n"
import { readPersisted, usePersistedState, writePersisted } from "@/lib/storage"
import { pollTask, type PollResponse } from "@/lib/studioPoll"
import type { Account, Lang, MediaItem } from "@/lib/types"
import { cn, copyToClipboard, fmtBytes, fmtTime } from "@/lib/utils"

interface PlaygroundTabProps {
  api: ApiFn
  lang: Lang
  media: MediaItem[]
  accounts: Account[]
  serverMaxConcurrency?: number
  serverQueueTimeout?: number
  serverVideoTimeout?: number
  serverImageTimeout?: number
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onMediaCreated: () => Promise<void> | void
  onRefreshMedia: () => Promise<void> | void
}

type StudioMode = "video" | "image"
type VideoMode = "auto" | "edit" | "extend"
type RefKind = "image" | "video" | "audio" | "document"
type ResponseFormat = "url" | "b64_json"
type StudioJobStatus = "waiting" | "queued" | "processing" | "completed" | "failed"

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
  taskId?: string
  url?: string
  elapsedSec?: string
  bytes?: number
  error?: string
  request?: Record<string, unknown>
  raw?: unknown
  prompt?: string
}

interface StudioJob {
  id: string
  seq: number
  kind: StudioMode
  prompt: string
  status: StudioJobStatus
  taskId?: string
  accountId?: string
  startedAt?: number
  elapsedSec?: string
  url?: string
  bytes?: number
  error?: string
  request?: Record<string, unknown>
  raw?: unknown
}

const MAX_REFS = 10
const MAX_REF_BYTES = 40 * 1024 * 1024
const MAX_REF_TOTAL_BYTES = 100 * 1024 * 1024
const MAX_STUDIO_PARALLEL = 20
const MAX_BATCH_PROMPTS = 50
const MAX_SESSION_JOBS = 30
const IMAGE_429_RETRY_MS = 2500
const MAX_IMAGE_429_RETRIES = 60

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

function trimSessionJobs(list: StudioJob[]): StudioJob[] {
  if (list.length <= MAX_SESSION_JOBS) return list
  const out: StudioJob[] = []
  let finishedKept = 0
  const maxFinished = Math.max(8, MAX_SESSION_JOBS - list.filter((j) => j.status === "waiting" || j.status === "queued" || j.status === "processing").length)
  for (const job of list) {
    const active = job.status === "waiting" || job.status === "queued" || job.status === "processing"
    if (active) {
      out.push(job)
    } else if (finishedKept < maxFinished) {
      out.push(job)
      finishedKept += 1
    }
  }
  return out
}

async function fetchMediaAsDataUrl(url: string): Promise<{ dataUrl: string; bytes: number; mime: string }> {
  const resp = await fetch(url, { credentials: "same-origin" })
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
  const blob = await resp.blob()
  if (blob.size > MAX_REF_BYTES) throw new Error("STUDIO_REF_SIZE")
  const dataUrl = await new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ""))
    reader.onerror = () => reject(new Error("Read failed"))
    reader.readAsDataURL(blob)
  })
  return { dataUrl, bytes: blob.size, mime: blob.type }
}

export function PlaygroundTab({
  api,
  lang,
  media,
  accounts,
  serverMaxConcurrency,
  serverQueueTimeout,
  serverVideoTimeout,
  serverImageTimeout,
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
  const [parallelLimit, setParallelLimit] = usePersistedState<number>(
    "muse2api_studio_parallel",
    3,
    (v): v is number =>
      typeof v === "number" && Number.isInteger(v) && v >= 1 && v <= MAX_STUDIO_PARALLEL
  )
  const [parallelInput, setParallelInput] = useState(String(parallelLimit))
  const [batchLines, setBatchLines] = usePersistedState<boolean>(
    "muse2api_studio_batch_lines",
    false,
    (v): v is boolean => typeof v === "boolean"
  )

  useEffect(() => {
    setParallelInput(String(parallelLimit))
  }, [parallelLimit])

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

  const [jobs, setJobs] = useState<StudioJob[]>([])
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null)
  const [previewStage, setPreviewStage] = useState<StageItem | null>(null)
  const [rawOpen, setRawOpen] = useState(false)
  const [nowMs, setNowMs] = useState(() => Date.now())

  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const mountedRef = useRef(true)
  const jobsRef = useRef<StudioJob[]>([])
  const pendingPayloadsRef = useRef<Map<string, { payload: Record<string, unknown>; retries: number }>>(
    new Map()
  )
  const inFlightIdsRef = useRef<Set<string>>(new Set())
  const retryTimerRef = useRef<number | null>(null)
  const backoffUntilRef = useRef<number>(0)
  const jobSeqRef = useRef(0)
  const selectedJobIdRef = useRef<string | null>(null)
  const langRef = useRef(lang)
  const onMediaCreatedRef = useRef(onMediaCreated)
  const effectiveParallelRef = useRef(parallelLimit)
  const serverTimeoutsRef = useRef({ queue: 3600, video: 600, image: 240 })

  selectedJobIdRef.current = selectedJobId
  langRef.current = lang
  onMediaCreatedRef.current = onMediaCreated
  serverTimeoutsRef.current = {
    queue: typeof serverQueueTimeout === "number" && serverQueueTimeout >= 0 ? serverQueueTimeout : 3600,
    video: typeof serverVideoTimeout === "number" && serverVideoTimeout > 0 ? serverVideoTimeout : 600,
    image: typeof serverImageTimeout === "number" && serverImageTimeout > 0 ? serverImageTimeout : 240,
  }

  const effectiveParallel = useMemo(() => {
    if (typeof serverMaxConcurrency === "number" && serverMaxConcurrency > 0) {
      return Math.max(1, Math.min(parallelLimit, serverMaxConcurrency))
    }
    return parallelLimit
  }, [parallelLimit, serverMaxConcurrency])
  effectiveParallelRef.current = effectiveParallel

  const readyAccounts = useMemo(() => {
    let count = 0
    if (mode === "video") {
      for (const a of accounts) {
        if (
          a.enabled &&
          a.ok !== false &&
          a.essential_ok !== false &&
          (a.cookie_count ?? 1) > 0 &&
          a.video_enabled !== false &&
          (a.video_cooldown_left || 0) <= 0
        ) {
          count += 1
        }
      }
      return count
    }
    for (const a of accounts) {
      if (a.enabled && a.ok !== false && a.essential_ok !== false && (a.cookie_count ?? 1) > 0) {
        count += 1
      }
    }
    return count
  }, [accounts, mode])

  const accountLabels = useMemo(() => {
    const map = new Map<string, string>()
    for (const a of accounts) {
      if (a.id) map.set(a.id, a.label || a.id)
    }
    return map
  }, [accounts])

  const promptItems = useMemo(() => {
    if (!batchLines) {
      const single = prompt.trim()
      return single ? [single] : []
    }
    return prompt
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
  }, [prompt, batchLines])

  const hasActiveJobs = useMemo(
    () => jobs.some((j) => j.status === "queued" || j.status === "processing"),
    [jobs]
  )

  useEffect(() => {
    if (!hasActiveJobs) return
    setNowMs(Date.now())
    const id = window.setInterval(() => setNowMs(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [hasActiveJobs])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      if (retryTimerRef.current !== null) {
        window.clearTimeout(retryTimerRef.current)
        retryTimerRef.current = null
      }
    }
  }, [])

  const setJobsSync = useCallback((updater: (prev: StudioJob[]) => StudioJob[]) => {
    const next = updater(jobsRef.current)
    jobsRef.current = next
    setJobs(next)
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
    if (next === "image" && timeoutSec.trim()) {
      const n = Number(timeoutSec)
      if (Number.isFinite(n) && n > 600) setTimeoutSec("600")
    }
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
    if (!/^https?:\/\/\S+$/i.test(clean)) {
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
      if (targetMode === "video") {
        setVideoMode(nextVideoMode ?? "auto")
      }
      if (targetMode === "image" && ratio === "21:9") {
        setRatio("16:9")
      }
      if (targetMode === "image" && timeoutSec.trim()) {
        const n = Number(timeoutSec)
        if (Number.isFinite(n) && n > 600) setTimeoutSec("600")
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
      const msg = err instanceof Error ? err.message : "Error"
      toast.error(msg === "STUDIO_REF_SIZE" ? tr("studio_toast_ref_size") : msg)
    }
  }

  const formatWait = (ph: string, sec: number) => {
    if (ph === "waiting") return tr("studio_job_waiting_slot")
    return ph === "queued" || ph === "pending"
      ? `${tr("status_queued")} (${sec}s)...`
      : tr("play_waiting", { s: sec })
  }

  const runJobRef = useRef<
    (job: StudioJob, payload: Record<string, unknown>, retries: number) => Promise<void>
  >(async () => {})

  const drainQueue = useCallback(() => {
    if (!mountedRef.current) return
    const cap = effectiveParallelRef.current
    if (inFlightIdsRef.current.size >= cap) return

    const waitMs = backoffUntilRef.current - Date.now()
    if (waitMs > 0) {
      if (retryTimerRef.current === null) {
        retryTimerRef.current = window.setTimeout(() => {
          retryTimerRef.current = null
          drainQueue()
        }, waitMs)
      }
      return
    }

    const waiting = jobsRef.current
      .filter((j) => j.status === "waiting" && !inFlightIdsRef.current.has(j.id))
      .sort((a, b) => a.seq - b.seq)

    if (!waiting.length) return

    const toLaunch: Array<{ job: StudioJob; payload: Record<string, unknown>; retries: number }> = []
    const launchedIds = new Set<string>()
    const startedAtMap = new Map<string, number>()

    for (const job of waiting) {
      if (inFlightIdsRef.current.size >= cap) break
      const entry = pendingPayloadsRef.current.get(job.id)
      pendingPayloadsRef.current.delete(job.id)
      if (!entry) continue
      inFlightIdsRef.current.add(job.id)
      launchedIds.add(job.id)
      startedAtMap.set(job.id, Date.now())
      toLaunch.push({ job, payload: entry.payload, retries: entry.retries })
    }

    if (!toLaunch.length) return

    setJobsSync((prev) =>
      prev.map((j) =>
        launchedIds.has(j.id)
          ? { ...j, status: "queued", startedAt: startedAtMap.get(j.id) ?? Date.now() }
          : j
      )
    )

    for (const item of toLaunch) {
      void runJobRef.current(item.job, item.payload, item.retries)
    }
  }, [setJobsSync])

  runJobRef.current = async (job: StudioJob, payload: Record<string, unknown>, retries: number) => {
    const t0 = Date.now()
    const runMode = job.kind
    let taskCreated = false
    const updateFromPoll = (res: PollResponse) => {
      if (!mountedRef.current) return
      const ph = res.status || "processing"
      const nextStatus: StudioJobStatus =
        ph === "queued" || ph === "pending" ? "queued" : "processing"
      setJobsSync((prev) =>
        prev.map((j) =>
          j.id === job.id && (j.status === "queued" || j.status === "processing")
            ? {
                ...j,
                status: nextStatus,
                taskId: res.id || j.taskId,
                accountId: res.account || j.accountId,
              }
            : j
        )
      )
    }

    const reqTimeout = typeof payload.timeout === "number" && payload.timeout > 0 ? payload.timeout : null
    const timeouts = serverTimeoutsRef.current
    const execTimeoutSec = reqTimeout ?? (runMode === "video" ? timeouts.video : timeouts.image)

    try {
      let finalRes: PollResponse | null
      if (runMode === "image") {
        const created = await api<PollResponse>("/v1/images/tasks", {
          method: "POST",
          body: payload,
        })
        if (!created.id) throw new Error("Missing image task ID")
        taskCreated = true
        setJobsSync((prev) =>
          prev.map((j) => (j.id === job.id ? { ...j, taskId: created.id } : j))
        )
        finalRes = await pollTask({
          api,
          path: `/v1/images/tasks/${encodeURIComponent(created.id)}`,
          intervalMs: 3000,
          initial: created,
          queueTimeoutSec: timeouts.queue,
          execTimeoutSec,
          isMounted: () => mountedRef.current,
          onUpdate: updateFromPoll,
        })
      } else {
        const created = await api<{ id?: string }>("/v1/videos", {
          method: "POST",
          body: payload,
        })
        if (!created.id) throw new Error("Missing video task ID")
        taskCreated = true
        setJobsSync((prev) =>
          prev.map((j) => (j.id === job.id ? { ...j, taskId: created.id } : j))
        )
        finalRes = await pollTask({
          api,
          path: `/v1/videos/${encodeURIComponent(created.id)}`,
          intervalMs: 4000,
          initial: null,
          queueTimeoutSec: timeouts.queue,
          execTimeoutSec,
          isMounted: () => mountedRef.current,
          onUpdate: updateFromPoll,
        })
      }

      if (!finalRes || !mountedRef.current) return
      const imgItem = runMode === "image" ? finalRes.data?.[0] : undefined
      const vidItem = runMode === "video" ? finalRes.result : undefined
      const resolvedUrl =
        runMode === "image"
          ? imgItem?.url || (imgItem?.b64_json ? b64ToImageDataUrl(imgItem.b64_json) : finalRes.url)
          : vidItem?.url || finalRes.video?.url || finalRes.url
      if (!resolvedUrl) throw new Error("STUDIO_MISSING_MEDIA_URL")
      const elapsedSec = ((Date.now() - t0) / 1000).toFixed(1)
      const bytes = runMode === "image" ? imgItem?.bytes : vidItem?.bytes
      const summarizedRaw = summarizeJsonValue(finalRes)

      setJobsSync((prev) =>
        prev.map((j) =>
          j.id === job.id
            ? {
                ...j,
                status: "completed",
                taskId: finalRes.id || j.taskId,
                accountId: finalRes.account || j.accountId,
                url: resolvedUrl,
                bytes,
                elapsedSec,
                raw: summarizedRaw,
              }
            : j
        )
      )
      if (selectedJobIdRef.current !== job.id) {
        toast.success(
          translate(langRef.current, "studio_toast_job_done", {
            kind: translate(langRef.current, runMode === "video" ? "kind_video" : "kind_image"),
            s: elapsedSec,
          })
        )
      }
      void onMediaCreatedRef.current()
    } catch (err) {
      if (!mountedRef.current) return
      const errStatus = (err as { status?: number })?.status
      if (runMode === "image" && !taskCreated && errStatus === 429 && retries < MAX_IMAGE_429_RETRIES) {
        if (jobsRef.current.some((j) => j.id === job.id)) {
          pendingPayloadsRef.current.set(job.id, { payload, retries: retries + 1 })
          setJobsSync((prev) =>
            prev.map((j) =>
              j.id === job.id ? { ...j, status: "waiting", startedAt: undefined } : j
            )
          )
          backoffUntilRef.current = Date.now() + IMAGE_429_RETRY_MS
        }
        return
      }
      const rawMsg = err instanceof Error ? err.message : "Error"
      const msg =
        rawMsg === "STUDIO_POLL_TIMEOUT"
          ? translate(langRef.current, "studio_poll_timeout")
          : rawMsg === "STUDIO_MISSING_MEDIA_URL"
            ? translate(langRef.current, "studio_missing_media_url")
            : translateServerMessage(rawMsg, langRef.current) || rawMsg
      const elapsedSec = ((Date.now() - t0) / 1000).toFixed(1)
      setJobsSync((prev) =>
        prev.map((j) =>
          j.id === job.id
            ? {
                ...j,
                status: "failed",
                error: msg,
                elapsedSec,
              }
            : j
        )
      )
      toast.error(msg)
    } finally {
      inFlightIdsRef.current.delete(job.id)
      if (mountedRef.current) {
        drainQueue()
      }
    }
  }

  useEffect(() => {
    drainQueue()
  }, [effectiveParallel, drainQueue])

  const handleGenerate = (e?: React.FormEvent) => {
    e?.preventDefault()
    if (!promptItems.length) return
    if (promptItems.length > MAX_BATCH_PROMPTS) {
      toast.error(tr("studio_toast_batch_limit", { n: MAX_BATCH_PROMPTS }))
      return
    }

    const runMode = mode
    const imagesPayload = refs.filter((r) => r.kind === "image").map((r) => ({ url: r.url }))
    const videosPayload = refs.filter((r) => r.kind === "video").map((r) => ({ url: r.url }))
    const audiosPayload = refs.filter((r) => r.kind === "audio").map((r) => ({ url: r.url }))
    const filesPayload = refs.filter((r) => r.kind === "document").map((r) => ({ url: r.url }))

    const maxTimeout = runMode === "video" ? 1800 : 600
    const parsedTimeout = timeoutSec.trim()
      ? Math.max(10, Math.min(maxTimeout, Math.round(Number(timeoutSec))))
      : null
    const cleanExtra = extraText.trim()
    const parsedDur = Math.max(4, Math.min(30, Math.round(Number(duration) || 5)))
    const now = Date.now()

    const newJobs: StudioJob[] = promptItems.map((itemPrompt) => {
      const seq = ++jobSeqRef.current
      const id = `job-${now}-${seq}`
      let requestBody: Record<string, unknown>
      if (runMode === "image") {
        requestBody = {
          model: imageModel,
          prompt: itemPrompt,
          size: ratio,
          response_format: responseFormat,
        }
      } else {
        requestBody = {
          model: videoModel,
          prompt: itemPrompt,
          duration: parsedDur,
          size: ratio,
        }
        if (videoMode !== "auto" && videosPayload.length > 0) requestBody.video_mode = videoMode
        if (resolution !== "auto") requestBody.resolution = resolution
      }
      if (imagesPayload.length) requestBody.images = imagesPayload
      if (videosPayload.length) requestBody.videos = videosPayload
      if (audiosPayload.length) requestBody.audios = audiosPayload
      if (filesPayload.length) requestBody.files = filesPayload
      if (parsedTimeout && !Number.isNaN(parsedTimeout)) requestBody.timeout = parsedTimeout
      if (cleanExtra) requestBody.extra = cleanExtra

      pendingPayloadsRef.current.set(id, { payload: requestBody, retries: 0 })
      return {
        id,
        seq,
        kind: runMode,
        prompt: itemPrompt,
        status: "waiting",
        request: summarizeJsonValue(requestBody) as Record<string, unknown>,
      }
    })

    // Place the new batch at the top in submission order, matching FIFO execution via seq.
    setJobsSync((prev) => trimSessionJobs([...newJobs, ...prev]))
    setPreviewStage(null)
    setSelectedJobId(newJobs[0].id)
    setRawOpen(false)
    drainQueue()

    if (newJobs.length > 1) {
      toast.info(tr("studio_toast_queued_many", { n: newJobs.length }))
    }
  }

  const handleRemoveJob = (jobId: string) => {
    if (inFlightIdsRef.current.has(jobId)) return
    pendingPayloadsRef.current.delete(jobId)
    let fallbackId: string | null = null
    setJobsSync((prev) => {
      const next = prev.filter((j) => j.id !== jobId)
      if (selectedJobIdRef.current === jobId) {
        fallbackId = next[0]?.id ?? null
      }
      return next
    })
    if (selectedJobIdRef.current === jobId) {
      setSelectedJobId(fallbackId)
    }
  }

  const handleClearFinished = () => {
    let keepSelected = true
    let fallbackId: string | null = null
    setJobsSync((prev) => {
      const next = prev.filter(
        (j) => j.status === "waiting" || j.status === "queued" || j.status === "processing"
      )
      if (selectedJobIdRef.current && !next.some((j) => j.id === selectedJobIdRef.current)) {
        keepSelected = false
        fallbackId = next[0]?.id ?? null
      }
      return next
    })
    if (!keepSelected) {
      setSelectedJobId(fallbackId)
    }
  }

  const selectedJob = useMemo(
    () => (selectedJobId ? jobs.find((j) => j.id === selectedJobId) ?? null : null),
    [jobs, selectedJobId]
  )

  const runningCount = useMemo(
    () => jobs.filter((j) => j.status === "queued" || j.status === "processing").length,
    [jobs]
  )
  const waitingCount = useMemo(() => jobs.filter((j) => j.status === "waiting").length, [jobs])
  const finishedCount = useMemo(
    () => jobs.filter((j) => j.status === "completed" || j.status === "failed").length,
    [jobs]
  )

  const stageBusy =
    !previewStage &&
    Boolean(
      selectedJob &&
        (selectedJob.status === "waiting" ||
          selectedJob.status === "queued" ||
          selectedJob.status === "processing")
    )

  const stagePhase = !previewStage && selectedJob ? selectedJob.status : ""
  const stageElapsed =
    !previewStage && selectedJob && selectedJob.startedAt
      ? Math.max(0, Math.floor((nowMs - selectedJob.startedAt) / 1000))
      : 0

  const stage: StageItem | null = useMemo(() => {
    if (previewStage) return previewStage
    if (!selectedJob) return null
    if (selectedJob.status === "completed") {
      return {
        kind: selectedJob.kind,
        ok: true,
        taskId: selectedJob.taskId,
        url: selectedJob.url,
        elapsedSec: selectedJob.elapsedSec,
        bytes: selectedJob.bytes,
        request: selectedJob.request,
        raw: selectedJob.raw,
        prompt: selectedJob.prompt,
      }
    }
    if (selectedJob.status === "failed") {
      return {
        kind: selectedJob.kind,
        ok: false,
        taskId: selectedJob.taskId,
        error: selectedJob.error,
        elapsedSec: selectedJob.elapsedSec,
        request: selectedJob.request,
        prompt: selectedJob.prompt,
      }
    }
    return null
  }, [previewStage, selectedJob])

  const stageJsonText = useMemo(() => {
    if (!rawOpen || (!stage?.raw && !stage?.request)) return ""
    return JSON.stringify(
      stage.raw ? { request: stage.request, response: stage.raw } : { request: stage.request },
      null,
      2
    )
  }, [rawOpen, stage])

  const ratios = mode === "video" ? VIDEO_RATIOS : IMAGE_RATIOS
  const recentItems = media.slice(0, 8)
  const durationNum = Math.max(4, Math.min(30, Math.round(Number(duration) || 5)))
  const maxTimeoutSec = mode === "video" ? 1800 : 600
  const activeAccountId = !previewStage ? selectedJob?.accountId : undefined
  const activeAccountLabel = activeAccountId ? accountLabels.get(activeAccountId) || activeAccountId : ""

  const poolVideoLeftSec = useMemo(() => {
    let cap = 120
    try {
      const saved = Number(localStorage.getItem("muse2api_pool_video_limit_7d_sec"))
      if (Number.isInteger(saved) && saved >= 10 && saved <= 3600) cap = saved
    } catch {
      // Ignore storage errors
    }
    let avail = 0
    for (const a of accounts) {
      if (!a.enabled || a.video_enabled === false) continue
      if (a.ok === false || a.essential_ok === false || (a.cookie_count ?? 1) <= 0) continue
      if ((a.video_cooldown_left || 0) > 0) continue
      const used = typeof a.video_7d_sec === "number" ? Math.max(0, a.video_7d_sec) : Math.max(0, (a.video_7d_count ?? 0) * 5)
      avail += Math.max(0, cap - used)
    }
    return avail
  }, [accounts])

  const showParallelRow = batchLines || advOpen || jobs.length > 0

  return (
    <div className="space-y-4" data-testid="studio-workspace" data-studio-mode={mode}>
      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[400px_minmax(0,1fr)]">
        {/* Left Studio Control Deck */}
        <Card className="flex flex-col">
          <CardContent className="flex-1">
            <form onSubmit={handleGenerate} className="space-y-4">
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
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Label htmlFor="studio-prompt">{tr("label_prompt")}</Label>
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-muted-foreground cursor-pointer select-none">
                      <Switch
                        checked={batchLines}
                        onCheckedChange={setBatchLines}
                        data-testid="studio-batch-toggle"
                        aria-label={tr("studio_batch_lines_label")}
                        className="scale-75 origin-left"
                      />
                      <span>{tr("studio_batch_lines_label")}</span>
                    </label>
                  </div>
                  {mode === "video" && accounts.length > 0 && (
                    <span
                      data-testid="studio-video-pool-left"
                      className="font-mono text-[10px] text-muted-foreground tabular-nums"
                    >
                      {tr("studio_pool_video_left", { s: poolVideoLeftSec.toLocaleString() })}
                    </span>
                  )}
                </div>
                <Textarea
                  id="studio-prompt"
                  rows={batchLines ? 5 : 4}
                  value={prompt}
                  placeholder={batchLines ? tr("studio_batch_placeholder") : undefined}
                  onChange={(e) => setPrompt(e.target.value)}
                  onKeyDown={(e) => {
                    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && promptItems.length > 0) {
                      e.preventDefault()
                      handleGenerate()
                    }
                  }}
                  className="max-h-56 overflow-y-auto resize-none text-xs leading-relaxed"
                />
                {batchLines && (
                  <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                    <span>{tr("studio_batch_hint")}</span>
                    <span className="font-mono tabular-nums">
                      {tr("studio_batch_count", { n: promptItems.length })}
                    </span>
                  </div>
                )}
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
                        onBlur={() => setDuration(String(durationNum))}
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
                        max={maxTimeoutSec}
                        value={timeoutSec}
                        onChange={(e) => setTimeoutSec(e.target.value)}
                        onBlur={() => {
                          const raw = timeoutSec.trim()
                          if (!raw) return
                          const n = Number(raw)
                          if (Number.isFinite(n)) {
                            setTimeoutSec(String(Math.max(10, Math.min(maxTimeoutSec, Math.round(n)))))
                          } else {
                            setTimeoutSec("")
                          }
                        }}
                        placeholder={tr("studio_timeout_placeholder", { max: maxTimeoutSec })}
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

              {showParallelRow && (
                <>
                  <Separator />
                  <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/20 px-3 py-2">
                    <div className="flex items-center gap-1.5 text-xs">
                      <Layers className="size-3.5 text-muted-foreground shrink-0" />
                      <Label htmlFor="studio-parallel" className="text-xs font-medium cursor-pointer">
                        {tr("studio_parallel_label")}
                      </Label>
                      <InfoHint text={tr("studio_parallel_hint")} />
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                        {tr("studio_ready_accounts", { n: readyAccounts })}
                      </span>
                      {typeof serverMaxConcurrency === "number" &&
                        serverMaxConcurrency > 0 &&
                        parallelLimit > serverMaxConcurrency && (
                          <span
                            data-testid="studio-server-cap-note"
                            className="font-mono text-[10px] text-amber-600 dark:text-amber-400 tabular-nums"
                          >
                            {tr("studio_parallel_capped", { cap: serverMaxConcurrency })}
                          </span>
                        )}
                      {readyAccounts > 0 && effectiveParallel > readyAccounts && (
                        <span
                          data-testid="studio-account-queue-note"
                          className="text-[10px] text-amber-600 dark:text-amber-400"
                        >
                          {tr("studio_parallel_acc_note")}
                        </span>
                      )}
                      <Input
                        id="studio-parallel"
                        data-testid="studio-parallel-input"
                        type="number"
                        min={1}
                        max={MAX_STUDIO_PARALLEL}
                        value={parallelInput}
                        onChange={(e) => {
                          const raw = e.target.value
                          setParallelInput(raw)
                          const n = Number(raw)
                          if (Number.isInteger(n) && n >= 1 && n <= MAX_STUDIO_PARALLEL) {
                            setParallelLimit(n)
                          }
                        }}
                        onBlur={() => {
                          const raw = parallelInput.trim()
                          const parsed = Number(raw)
                          const n =
                            raw !== "" && Number.isFinite(parsed)
                              ? Math.max(1, Math.min(MAX_STUDIO_PARALLEL, Math.round(parsed)))
                              : 3
                          setParallelLimit(n)
                          setParallelInput(String(n))
                        }}
                        className="h-7 w-14 bg-background px-1.5 text-center font-mono text-xs tabular-nums"
                      />
                    </div>
                  </div>
                </>
              )}

              <Button
                type="submit"
                size="lg"
                className="w-full justify-between"
                disabled={promptItems.length === 0}
                data-testid="studio-generate-btn"
              >
                <span className="inline-flex items-center gap-2">
                  <Sparkles className="size-4" />
                  <span>
                    {promptItems.length > 1
                      ? tr(mode === "video" ? "studio_btn_gen_video_many" : "studio_btn_gen_image_many", {
                          n: promptItems.length,
                        })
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
                  stageBusy
                    ? "warning"
                    : stage?.ok
                      ? "success"
                      : stage && !stage.ok
                        ? "destructive"
                        : "secondary"
                }
              >
                {stageBusy
                  ? formatWait(stagePhase, stageElapsed)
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
              {activeAccountLabel && (
                <span className="font-mono text-[11px] text-muted-foreground">
                  {activeAccountLabel}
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
            {jobs.length > 0 && (
              <div
                data-testid="studio-job-queue"
                className="rounded-lg border bg-muted/20 p-2.5 space-y-2"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="font-medium text-foreground">{tr("studio_queue_title")}</span>
                    {runningCount > 0 && (
                      <Badge variant="warning" className="h-5 px-1.5 font-mono text-[10px] tabular-nums">
                        {tr("studio_queue_running", { n: runningCount })}
                      </Badge>
                    )}
                    {waitingCount > 0 && (
                      <Badge variant="secondary" className="h-5 px-1.5 font-mono text-[10px] tabular-nums">
                        {tr("studio_queue_waiting", { n: waitingCount })}
                      </Badge>
                    )}
                  </div>
                  {finishedCount > 0 && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      data-testid="studio-clear-finished"
                      onClick={handleClearFinished}
                    >
                      {tr("studio_queue_clear_done")}
                    </Button>
                  )}
                </div>

                <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 max-h-[136px] overflow-y-auto pr-0.5">
                  {jobs.map((job) => {
                    const isSelected = !previewStage && selectedJobId === job.id
                    const isRunning = job.status === "queued" || job.status === "processing"
                    const isWaiting = job.status === "waiting"
                    const canDismiss = isWaiting || job.status === "completed" || job.status === "failed"
                    const liveSec =
                      isRunning && job.startedAt
                        ? Math.max(0, Math.floor((nowMs - job.startedAt) / 1000))
                        : null

                    return (
                      <div
                        key={job.id}
                        data-testid="studio-job-item"
                        data-job-status={job.status}
                        className={cn(
                          "flex items-center gap-1.5 rounded-md border px-2 py-1.5 text-xs transition-colors",
                          isSelected
                            ? "border-foreground/70 bg-accent text-foreground"
                            : "border-border bg-background/80 text-muted-foreground hover:border-foreground/30 hover:text-foreground"
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => {
                            setPreviewStage(null)
                            setSelectedJobId(job.id)
                            setRawOpen(false)
                          }}
                          className="flex min-w-0 flex-1 items-center gap-1.5 text-left cursor-pointer"
                        >
                          {job.status === "processing" ? (
                            <Loader2 className="size-3.5 shrink-0 animate-spin text-amber-500" />
                          ) : job.status === "queued" ? (
                            <Clock className="size-3.5 shrink-0 text-amber-500" />
                          ) : isWaiting ? (
                            <Clock className="size-3.5 shrink-0 text-muted-foreground" />
                          ) : job.status === "completed" ? (
                            <CheckCircle2 className="size-3.5 shrink-0 text-emerald-500" />
                          ) : (
                            <XCircle className="size-3.5 shrink-0 text-red-500" />
                          )}
                          {job.kind === "video" ? (
                            <Film className="size-3 shrink-0 opacity-70" />
                          ) : (
                            <ImageIcon className="size-3 shrink-0 opacity-70" />
                          )}
                          <span className="min-w-0 flex-1 truncate text-[11px] font-medium">
                            {job.prompt}
                          </span>
                          <span className="shrink-0 font-mono text-[10px] opacity-80 tabular-nums">
                            {liveSec !== null
                              ? job.status === "queued"
                                ? `${tr("studio_job_queued_short")} ${liveSec}s`
                                : `${liveSec}s`
                              : isWaiting
                                ? tr("studio_job_waiting_short")
                                : job.elapsedSec
                                  ? `${job.elapsedSec}s`
                                  : ""}
                          </span>
                        </button>
                        {canDismiss && (
                          <button
                            type="button"
                            data-testid="studio-job-remove"
                            onClick={() => handleRemoveJob(job.id)}
                            title={isWaiting ? tr("btn_cancel") : tr("btn_close")}
                            aria-label={isWaiting ? tr("btn_cancel") : tr("btn_close")}
                            className="flex size-4 shrink-0 items-center justify-center rounded hover:bg-muted text-muted-foreground hover:text-foreground cursor-pointer"
                          >
                            <X className="size-2.5" />
                          </button>
                        )}
                      </div>
                    )
                  })}
                </div>
              </div>
            )}

            <div
              data-testid="studio-stage-canvas"
              className="studio-stage-grid relative flex flex-1 flex-col items-center justify-center gap-3 overflow-hidden rounded-xl border bg-muted/20 p-5 text-center"
            >
              {stageBusy ? (
                <div className="flex flex-col items-center gap-3">
                  <Loader2 className="size-8 animate-spin text-foreground" />
                  <div className="rounded-full border bg-background/90 px-3.5 py-1.5 font-mono text-xs text-muted-foreground tabular-nums">
                    {formatWait(stagePhase, stageElapsed)}
                  </div>
                </div>
              ) : stage?.ok && stage.url ? (
                stage.kind === "video" ? (
                  <video
                    key={stage.url}
                    src={stage.url}
                    controls
                    playsInline
                    className="max-h-[460px] max-w-full rounded-lg border bg-black shadow-md"
                  />
                ) : (
                  <img
                    key={stage.url}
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
                              stage.error || "",
                              stage.taskId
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

            {(advOpen || (stage && !stage.ok)) && Boolean(stage?.raw || stage?.request) && (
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
                    {stageJsonText}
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
                        setSelectedJobId(null)
                        setPreviewStage({
                          kind: isVideo ? "video" : "image",
                          ok: true,
                          url: m.url,
                          bytes: m.bytes,
                          prompt: m.name,
                        })
                        setRawOpen(false)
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

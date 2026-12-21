import { useEffect, useRef, useState } from "react"
import { ChevronDown, ChevronRight, Film, Image as ImageIcon, Loader2 } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import type { TextKey } from "@/lib/i18n"
import { fmtBytes } from "@/lib/utils"

interface PlaygroundTabProps {
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onMediaCreated: () => Promise<void> | void
}

interface RunResult {
  ok: boolean
  url?: string
  elapsedSec?: string
  bytes?: number
  error?: string
  raw?: unknown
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

export function PlaygroundTab({ api, tr, onMediaCreated }: PlaygroundTabProps) {
  const [imgPrompt, setImgPrompt] = useState(tr("play_default_img"))
  const [imgSize, setImgSize] = useState("1:1")
  const [imgBusy, setImgBusy] = useState(false)
  const [imgStartedAt, setImgStartedAt] = useState<number | null>(null)
  const [imgPhase, setImgPhase] = useState("")
  const [imgResult, setImgResult] = useState<RunResult | null>(null)
  const [imgRawOpen, setImgRawOpen] = useState(false)

  const [vidPrompt, setVidPrompt] = useState(tr("play_default_vid"))
  const [vidSize, setVidSize] = useState("16:9")
  const [vidDur, setVidDur] = useState("5")
  const [vidBusy, setVidBusy] = useState(false)
  const [vidStartedAt, setVidStartedAt] = useState<number | null>(null)
  const [vidPhase, setVidPhase] = useState("")
  const [vidResult, setVidResult] = useState<RunResult | null>(null)
  const [vidRawOpen, setVidRawOpen] = useState(false)
  const mountedRef = useRef(true)

  const imgElapsed = useElapsedSeconds(imgStartedAt)
  const vidElapsed = useElapsedSeconds(vidStartedAt)

  const formatWait = (phase: string, sec: number) =>
    phase === "queued" || phase === "pending"
      ? `${tr("status_queued")} (${sec}s)...`
      : tr("play_waiting", { s: sec })

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const runImage = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!imgPrompt.trim()) return
    const t0 = Date.now()
    setImgBusy(true)
    setImgStartedAt(t0)
    setImgPhase("processing")
    setImgResult(null)
    try {
      let r = await api<{ id: string; status: string; error?: string; data?: Array<{ url: string; bytes?: number }> }>(
        "/v1/images/tasks",
        { method: "POST", body: { prompt: imgPrompt.trim(), size: imgSize } }
      )
      const deadline = Date.now() + 15 * 60 * 1000
      let failures = 0
      while (r.status !== "completed") {
        if (!mountedRef.current) return
        if (Date.now() >= deadline) throw new Error("Timeout")
        if (r.status === "failed") throw new Error(r.error || "Failed")
        setImgPhase(r.status || "processing")
        await new Promise((res) => setTimeout(res, 3000))
        if (!mountedRef.current) return
        try {
          r = await api(`/v1/images/tasks/${encodeURIComponent(r.id)}`)
          failures = 0
        } catch (err) {
          if (++failures >= 6) throw err
        }
      }
      if (!mountedRef.current) return
      const item = r.data?.[0]
      setImgResult({
        ok: true,
        url: item?.url,
        bytes: item?.bytes,
        elapsedSec: ((Date.now() - t0) / 1000).toFixed(1),
        raw: r,
      })
      void onMediaCreated()
    } catch (err) {
      if (!mountedRef.current) return
      const msg = err instanceof Error ? err.message : "Error"
      setImgResult({ ok: false, error: msg })
      toast.error(msg)
    } finally {
      if (mountedRef.current) {
        setImgBusy(false)
        setImgStartedAt(null)
        setImgPhase("")
      }
    }
  }

  const runVideo = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!vidPrompt.trim()) return
    const t0 = Date.now()
    setVidBusy(true)
    setVidStartedAt(t0)
    setVidPhase("processing")
    setVidResult(null)
    try {
      const created = await api<{ id: string }>("/v1/videos", {
        method: "POST",
        body: { prompt: vidPrompt.trim(), duration: Number(vidDur) || 5, size: vidSize },
      })
      const deadline = Date.now() + 15 * 60 * 1000
      while (Date.now() < deadline) {
        await new Promise((res) => setTimeout(res, 4000))
        if (!mountedRef.current) return
        const s = await api<{
          status: string
          error?: string
          url?: string
          result?: { url?: string; bytes?: number }
        }>(`/v1/videos/${encodeURIComponent(created.id)}`)
        if (!mountedRef.current) return
        if (s.status === "succeeded" || s.status === "completed") {
          setVidResult({
            ok: true,
            url: s.result?.url || s.url,
            bytes: s.result?.bytes,
            elapsedSec: ((Date.now() - t0) / 1000).toFixed(1),
            raw: s,
          })
          void onMediaCreated()
          return
        }
        if (s.status === "failed") {
          throw new Error(s.error || "Failed")
        }
        setVidPhase(s.status || "processing")
      }
      throw new Error("Timeout")
    } catch (err) {
      if (!mountedRef.current) return
      const msg = err instanceof Error ? err.message : "Error"
      setVidResult({ ok: false, error: msg })
      toast.error(msg)
    } finally {
      if (mountedRef.current) {
        setVidBusy(false)
        setVidStartedAt(null)
        setVidPhase("")
      }
    }
  }

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader className="flex-row items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2">
            <ImageIcon className="size-4 text-muted-foreground" />
            <span>{tr("play_image")}</span>
          </CardTitle>
          <Badge variant="outline" className="font-mono text-[11px] font-normal">
            POST /v1/images/tasks
          </Badge>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void runImage(e)} className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="play-img-prompt">{tr("label_prompt")}</Label>
              <Textarea
                id="play-img-prompt"
                rows={3}
                value={imgPrompt}
                onChange={(e) => setImgPrompt(e.target.value)}
              />
            </div>

            <div className="flex flex-wrap items-end gap-2">
              <div className="grid gap-1.5 w-28">
                <Label>{tr("label_ratio")}</Label>
                <Select value={imgSize} onValueChange={setImgSize}>
                  <SelectTrigger className="w-full h-9">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {["1:1", "16:9", "9:16", "4:3", "3:4"].map((r) => (
                      <SelectItem key={r} value={r}>
                        {r}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <Button type="submit" disabled={imgBusy || !imgPrompt.trim()}>
                {imgBusy && <Loader2 className="size-4 animate-spin" />}
                {imgBusy ? tr("btn_generating") : tr("btn_gen_image")}
              </Button>

              {imgBusy && (
                <span className="inline-flex h-9 items-center whitespace-nowrap text-xs text-muted-foreground tabular-nums">
                  {formatWait(imgPhase, imgElapsed)}
                </span>
              )}
            </div>

            {imgResult && (
              <div className="space-y-2.5 rounded-lg border bg-muted/25 p-3">
                <div className="flex items-center justify-between gap-2 text-xs">
                  <Badge variant={imgResult.ok ? "success" : "destructive"}>
                    {imgResult.ok ? tr("play_ok") : tr("play_fail")}
                  </Badge>
                  {imgResult.ok && (
                    <span className="font-mono text-muted-foreground">
                      {`${imgResult.elapsedSec}s, ${fmtBytes(imgResult.bytes)}`}
                    </span>
                  )}
                </div>
                {imgResult.url && (
                  <img src={imgResult.url} alt="" className="max-h-80 w-full rounded-md object-contain bg-black/20" />
                )}
                {imgResult.error && <div className="text-xs text-red-500">{imgResult.error}</div>}
                {Boolean(imgResult.raw) && (
                  <div>
                    <button
                      type="button"
                      onClick={() => setImgRawOpen((v) => !v)}
                      className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      {imgRawOpen ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                      JSON
                    </button>
                    {imgRawOpen && (
                      <pre className="mt-1.5 max-h-48 overflow-auto rounded-md bg-background p-2.5 font-mono text-[11px]">
                        {JSON.stringify(imgResult.raw, null, 2)}
                      </pre>
                    )}
                  </div>
                )}
              </div>
            )}
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex-row items-center justify-between gap-2">
          <CardTitle className="flex items-center gap-2">
            <Film className="size-4 text-muted-foreground" />
            <span>{tr("play_video")}</span>
          </CardTitle>
          <Badge variant="outline" className="font-mono text-[11px] font-normal">
            POST /v1/videos
          </Badge>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void runVideo(e)} className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="play-vid-prompt">{tr("label_prompt")}</Label>
              <Textarea
                id="play-vid-prompt"
                rows={3}
                value={vidPrompt}
                onChange={(e) => setVidPrompt(e.target.value)}
              />
            </div>

            <div className="flex flex-wrap items-end gap-2">
              <div className="grid gap-1.5 w-28">
                <Label>{tr("label_ratio")}</Label>
                <Select value={vidSize} onValueChange={setVidSize}>
                  <SelectTrigger className="w-full h-9">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {["16:9", "9:16", "1:1"].map((r) => (
                      <SelectItem key={r} value={r}>
                        {r}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>

              <div className="grid gap-1.5 w-24">
                <Label htmlFor="play-vid-dur">{tr("label_duration")}</Label>
                <Input
                  id="play-vid-dur"
                  type="number"
                  min={1}
                  max={30}
                  value={vidDur}
                  onChange={(e) => setVidDur(e.target.value)}
                  className="font-mono"
                />
              </div>

              <Button type="submit" disabled={vidBusy || !vidPrompt.trim()}>
                {vidBusy && <Loader2 className="size-4 animate-spin" />}
                {vidBusy ? tr("btn_generating") : tr("btn_gen_video")}
              </Button>

              {vidBusy && (
                <span className="inline-flex h-9 items-center whitespace-nowrap text-xs text-muted-foreground tabular-nums">
                  {formatWait(vidPhase, vidElapsed)}
                </span>
              )}
            </div>

            {vidResult && (
              <div className="space-y-2.5 rounded-lg border bg-muted/25 p-3">
                <div className="flex items-center justify-between gap-2 text-xs">
                  <Badge variant={vidResult.ok ? "success" : "destructive"}>
                    {vidResult.ok ? tr("play_ok") : tr("play_fail")}
                  </Badge>
                  {vidResult.ok && (
                    <span className="font-mono text-muted-foreground">
                      {`${vidResult.elapsedSec}s, ${fmtBytes(vidResult.bytes)}`}
                    </span>
                  )}
                </div>
                {vidResult.url && (
                  <video src={vidResult.url} controls playsInline className="max-h-80 w-full rounded-md bg-black" />
                )}
                {vidResult.error && <div className="text-xs text-red-500">{vidResult.error}</div>}
                {Boolean(vidResult.raw) && (
                  <div>
                    <button
                      type="button"
                      onClick={() => setVidRawOpen((v) => !v)}
                      className="inline-flex items-center gap-1 text-[11px] text-muted-foreground hover:text-foreground cursor-pointer"
                    >
                      {vidRawOpen ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                      JSON
                    </button>
                    {vidRawOpen && (
                      <pre className="mt-1.5 max-h-48 overflow-auto rounded-md bg-background p-2.5 font-mono text-[11px]">
                        {JSON.stringify(vidResult.raw, null, 2)}
                      </pre>
                    )}
                  </div>
                )}
              </div>
            )}
          </form>
        </CardContent>
      </Card>
    </div>
  )
}

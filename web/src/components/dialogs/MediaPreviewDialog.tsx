import { useEffect, useRef } from "react"
import { Download, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import type { TextKey } from "@/lib/i18n"

export interface MediaPreviewItem {
  kind: "video" | "image"
  title: string
  url: string
  revokeOnClose?: boolean
  onDelete?: () => void
}

interface MediaPreviewDialogProps {
  item: MediaPreviewItem | null
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onClose: () => void
}

export function MediaPreviewDialog({ item, tr, onClose }: MediaPreviewDialogProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null)
  const prevUrlRef = useRef<{ url: string; revoke?: boolean } | null>(null)

  useEffect(() => {
    if (prevUrlRef.current?.revoke && prevUrlRef.current.url !== item?.url) {
      URL.revokeObjectURL(prevUrlRef.current.url)
    }
    prevUrlRef.current = item ? { url: item.url, revoke: item.revokeOnClose } : null

    if (item?.kind === "video") {
      videoRef.current?.play().catch(() => {})
    }

    return () => {
      const v = videoRef.current
      if (v) {
        v.pause()
        v.removeAttribute("src")
        v.load()
      }
    }
  }, [item])

  useEffect(() => {
    return () => {
      if (prevUrlRef.current?.revoke) {
        URL.revokeObjectURL(prevUrlRef.current.url)
      }
    }
  }, [])

  return (
    <Dialog open={Boolean(item)} onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent
        className="flex flex-col sm:max-w-5xl xl:max-w-6xl max-h-[92dvh] overflow-hidden"
        data-testid="media-preview-dialog"
      >
        <DialogHeader className="shrink-0">
          <DialogTitle className="font-mono text-sm truncate" title={item?.title || tr("preview_title")}>
            {item?.title || tr("preview_title")}
          </DialogTitle>
        </DialogHeader>

        <div
          className="flex min-h-[300px] flex-1 items-center justify-center overflow-hidden rounded-lg border bg-black/60 p-3"
          data-testid="media-player"
        >
          {item?.kind === "video" ? (
            <video
              ref={videoRef}
              key={item.url}
              src={item.url}
              controls
              playsInline
              preload="auto"
              autoPlay
              className="max-h-[76dvh] max-w-full rounded-md"
            />
          ) : item?.kind === "image" ? (
            <img
              src={item.url}
              alt={item.title}
              className="max-h-[76dvh] max-w-full rounded-md object-contain"
            />
          ) : null}
        </div>

        <DialogFooter className="shrink-0 gap-2 sm:justify-between">
          <div className="flex items-center gap-1.5">
            {item?.url && (
              <Button type="button" variant="outline" size="sm" asChild>
                <a href={item.url} download>
                  <Download className="size-3.5" />
                  {tr("studio_btn_download")}
                </a>
              </Button>
            )}
            {item?.onDelete && (
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={() => {
                  const del = item.onDelete
                  onClose()
                  del?.()
                }}
              >
                <Trash2 className="size-3.5" />
                {tr("btn_delete")}
              </Button>
            )}
          </div>
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            {tr("btn_close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

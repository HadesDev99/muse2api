import { useState } from "react"
import { AlertTriangle } from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import type { Lang } from "@/lib/types"

interface ImportCookieDialogProps {
  open: boolean
  hasProxies?: boolean
  onOpenChange: (open: boolean) => void
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onImported: () => Promise<void> | void
}

export function ImportCookieDialog({
  open,
  hasProxies = false,
  onOpenChange,
  lang,
  api,
  tr,
  onImported,
}: ImportCookieDialogProps) {
  const [raw, setRaw] = useState("")
  const [label, setLabel] = useState("")
  const [busy, setBusy] = useState(false)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = raw.trim()
    if (!clean) {
      toast.warning(tr("toast_cookie_empty"))
      return
    }
    const lines = clean.split("\n").map((s) => s.trim()).filter(Boolean)
    const body = lines.length > 1 ? { batch: clean } : { label: label.trim(), cookie_header: clean }

    setBusy(true)
    try {
      const r = await api<{ count?: number; warning?: string }>("/admin/accounts", {
        method: "POST",
        body,
      })
      if (r.warning) toast.warning(translateServerMessage(r.warning, lang))
      else if (hasProxies) toast.warning(tr("toast_imported_no_proxy", { n: r.count || 1 }))
      else toast.success(tr("toast_imported_count", { n: r.count || 1 }))
      setRaw("")
      setLabel("")
      onOpenChange(false)
      await onImported()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <form onSubmit={(e) => void handleSubmit(e)} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>
              <span>{tr("dlg_cookie_title")}</span>
              <InfoHint text={tr("dlg_cookie_hint")} />
            </DialogTitle>
          </DialogHeader>

          <div className="grid gap-3.5">
            <div className="grid gap-1.5">
              <Label htmlFor="import-cookie-text">{tr("label_cookie_text")}</Label>
              <Textarea
                id="import-cookie-text"
                rows={7}
                value={raw}
                onChange={(e) => setRaw(e.target.value)}
                placeholder={tr("placeholder_cookie")}
                className="font-mono text-[13px] leading-relaxed break-all"
                autoFocus
              />
            </div>

            <div className="grid gap-1.5">
              <Label htmlFor="import-cookie-label">{tr("label_account_label")}</Label>
              <Input
                id="import-cookie-label"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder={tr("placeholder_label")}
              />
            </div>

            {hasProxies && (
              <div
                data-testid="import-cookie-no-proxy-warn"
                className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
              >
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                <span>{tr("cookie_no_proxy_warn")}</span>
              </div>
            )}
          </div>

          <DialogFooter className="pt-1">
            <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
              {tr("btn_cancel")}
            </Button>
            <Button type="submit" size="sm" disabled={busy || !raw.trim()}>
              {tr("btn_import")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

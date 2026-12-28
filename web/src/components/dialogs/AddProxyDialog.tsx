import { useRef, useState } from "react"
import { ShieldCheck, Upload } from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
import { Badge } from "@/components/ui/badge"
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Textarea } from "@/components/ui/textarea"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Lang, ProxyPoolResponse } from "@/lib/types"

interface AddProxyDialogProps {
  open: boolean
  wireproxyAvailable: boolean
  portRange: [number, number]
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenChange: (open: boolean) => void
  onApplied: (payload: ProxyPoolResponse) => void
  onOpenVpnConnect?: (provider?: "surfshark" | "proton") => void
}

export function AddProxyDialog({
  open,
  wireproxyAvailable,
  portRange,
  lang,
  api,
  tr,
  onOpenChange,
  onApplied,
  onOpenVpnConnect,
}: AddProxyDialogProps) {
  const [tab, setTab] = usePersistedState<"wg" | "url">(
    "muse2api_add_proxy_tab",
    "wg",
    (v): v is "wg" | "url" => v === "wg" || v === "url"
  )
  const [wgFiles, setWgFiles] = useState<File[]>([])
  const [wgText, setWgText] = useState("")
  const [wgName, setWgName] = useState("")
  const [urlText, setUrlText] = useState("")
  const [urlName, setUrlName] = useState("")
  const [busy, setBusy] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  const reportImportResult = (r: ProxyPoolResponse) => {
    const autoBad = r.auto_disabled_count || 0
    const tested = r.tested_count || 0
    const ok = r.ok_count || 0
    if (autoBad > 0) {
      const singleProxy = r.proxy || r.added?.[0]
      const singleErr =
        tested === 1 && singleProxy?.status?.error
          ? translateServerMessage(singleProxy.status.error, lang)
          : ""
      if (singleErr) {
        toast.warning(tr("toast_proxy_auto_disabled", { err: singleErr }))
      } else {
        toast.warning(tr("toast_proxy_add_quarantine", { ok, total: tested, bad: autoBad }))
      }
      return
    }
    if (r.errors?.length) {
      toast.warning(`${r.added_count || ok || 0} OK, ${translateServerMessage(r.errors[0], lang)}`)
      return
    }
    if (tested > 0) {
      toast.success(tr("toast_proxy_add_ok", { ok, total: tested }))
    } else {
      toast.success(tr("toast_updated"))
    }
  }

  const handleAddWg = async (e: React.FormEvent) => {
    e.preventDefault()
    const items: Array<{ name: string; config: string }> = []
    if (wgFiles.length) {
      for (const f of wgFiles) {
        const txt = await f.text()
        items.push({ name: f.name.replace(/\.(conf|txt)$/i, ""), config: txt })
      }
    } else if (wgText.trim()) {
      items.push({ name: wgName.trim(), config: wgText.trim() })
    } else {
      return
    }
    setBusy(true)
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies/wireguard", {
        method: "POST",
        body: { items },
      })
      onApplied(r)
      setWgFiles([])
      setWgText("")
      setWgName("")
      if (fileRef.current) fileRef.current.value = ""
      reportImportResult(r)
      onOpenChange(false)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  const handleAddUrls = async (e: React.FormEvent) => {
    e.preventDefault()
    const clean = urlText.trim()
    if (!clean) return
    const lines = clean.split("\n").map((s) => s.trim()).filter(Boolean)
    const body =
      lines.length === 1 && !lines[0].includes("|")
        ? { name: urlName.trim(), server: lines[0] }
        : { batch: clean }
    setBusy(true)
    try {
      const r = await api<ProxyPoolResponse>("/admin/proxies", { method: "POST", body })
      onApplied(r)
      setUrlText("")
      setUrlName("")
      reportImportResult(r)
      onOpenChange(false)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>
            <span>{tr("dlg_add_proxy_title")}</span>
            <Badge variant={wireproxyAvailable ? "success" : "destructive"} className="ml-auto font-normal">
              {wireproxyAvailable ? tr("wg_ready") : tr("wg_missing")}
            </Badge>
          </DialogTitle>
        </DialogHeader>

        <Tabs value={tab} onValueChange={(v) => setTab(v as "wg" | "url")}>
          <TabsList className="w-full">
            <TabsTrigger value="wg" className="flex-1">
              WireGuard (.conf)
            </TabsTrigger>
            <TabsTrigger value="url" className="flex-1">
              HTTP / SOCKS5
            </TabsTrigger>
          </TabsList>

          <TabsContent value="wg">
            <form onSubmit={(e) => void handleAddWg(e)} className="grid gap-4 pt-2">
              {onOpenVpnConnect && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/25 bg-primary/5 px-3 py-2 text-xs">
                  <div className="flex items-center gap-2 text-muted-foreground">
                    <ShieldCheck className="size-4 text-primary shrink-0" />
                    <span>{tr("wg_vpn_callout")}</span>
                  </div>
                  <Button
                    type="button"
                    size="xs"
                    variant="secondary"
                    onClick={() => {
                      onOpenChange(false)
                      onOpenVpnConnect("surfshark")
                    }}
                  >
                    {tr("btn_connect_vpn_short")}
                  </Button>
                </div>
              )}
              <div className="flex items-center gap-2">
                <input
                  ref={fileRef}
                  type="file"
                  multiple
                  accept=".conf,.txt"
                  className="hidden"
                  onChange={(e) => setWgFiles(e.target.files ? Array.from(e.target.files) : [])}
                />
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => fileRef.current?.click()}
                >
                  <Upload className="size-3.5" />
                  {tr("btn_pick_conf")}
                </Button>
                {wgFiles.length > 0 && (
                  <Badge variant="info">{tr("wg_files_ready", { n: wgFiles.length })}</Badge>
                )}
                <InfoHint
                  text={tr("wg_hint", { start: portRange[0], end: portRange[1] })}
                  className="ml-auto"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="wg-conf-text">{tr("label_wg_text")}</Label>
                <Textarea
                  id="wg-conf-text"
                  rows={8}
                  value={wgText}
                  onChange={(e) => setWgText(e.target.value)}
                  placeholder={"[Interface]\nPrivateKey = ...\nAddress = 10.2.0.2/32\n\n[Peer]\nPublicKey = ...\nEndpoint = 1.2.3.4:51820"}
                  className="font-mono text-[13px] leading-relaxed"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="wg-node-name">{tr("label_node_name")}</Label>
                <Input
                  id="wg-node-name"
                  value={wgName}
                  onChange={(e) => setWgName(e.target.value)}
                  placeholder="us-wg-1"
                />
              </div>

              <DialogFooter>
                <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
                  {tr("btn_cancel")}
                </Button>
                <Button type="submit" size="sm" disabled={busy || (!wgFiles.length && !wgText.trim())}>
                  {busy ? tr("btn_checking_ip") : tr("btn_start_wg")}
                </Button>
              </DialogFooter>
            </form>
          </TabsContent>

          <TabsContent value="url">
            <form onSubmit={(e) => void handleAddUrls(e)} className="grid gap-4 pt-2">
              <div className="grid gap-1.5">
                <div className="flex items-center gap-1.5">
                  <Label htmlFor="proxy-urls">{tr("label_proxy_urls")}</Label>
                  <InfoHint text={tr("url_hint")} />
                </div>
                <Textarea
                  id="proxy-urls"
                  rows={6}
                  value={urlText}
                  onChange={(e) => setUrlText(e.target.value)}
                  placeholder={"http://127.0.0.1:7890\nus-home | socks5://user:pass@1.2.3.4:1080"}
                  className="font-mono text-[13px] leading-relaxed"
                />
              </div>

              <div className="grid gap-1.5">
                <Label htmlFor="proxy-single-name">{tr("label_proxy_name")}</Label>
                <Input
                  id="proxy-single-name"
                  value={urlName}
                  onChange={(e) => setUrlName(e.target.value)}
                  placeholder="proxy-us-1"
                />
              </div>

              <DialogFooter>
                <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
                  {tr("btn_cancel")}
                </Button>
                <Button type="submit" size="sm" disabled={busy || !urlText.trim()}>
                  {busy ? tr("btn_checking_ip") : tr("btn_import_proxy")}
                </Button>
              </DialogFooter>
            </form>
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  )
}

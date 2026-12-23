import { useEffect, useState } from "react"
import { Copy, Eye, EyeOff, KeyRound, Lock, RefreshCw } from "lucide-react"
import { toast } from "sonner"
import type { ConfirmState } from "@/components/ConfirmDialog"
import { InfoHint } from "@/components/InfoHint"
import { TunnelCard } from "@/components/TunnelCard"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import type { ApiFn } from "@/lib/api"
import type { TextKey } from "@/lib/i18n"
import type { GenerationQueueSettings, Lang, StatusConfig, TunnelStatus } from "@/lib/types"
import { copyToClipboard, maskApiKey } from "@/lib/utils"

interface SettingsTabProps {
  baseUrl: string
  realApiKey: string
  passwordConfigured: boolean
  queueSettings: GenerationQueueSettings | null
  statusConfig: StatusConfig | null
  tunnel: TunnelStatus | null
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onKeyRotated: (newKey: string) => void
  onPasswordChanged: () => void
  onQueueSaved: () => Promise<void> | void
  onTunnelChange: (next: TunnelStatus) => void
  onConfirm: (cfg: ConfirmState) => void
}

export function SettingsTab({
  baseUrl,
  realApiKey,
  passwordConfigured,
  queueSettings,
  statusConfig,
  tunnel,
  lang,
  api,
  tr,
  onKeyRotated,
  onPasswordChanged,
  onQueueSaved,
  onTunnelChange,
  onConfirm,
}: SettingsTabProps) {
  const [showKey, setShowKey] = useState(false)
  const [queueTimeout, setQueueTimeout] = useState("3600")
  const [savingQueue, setSavingQueue] = useState(false)

  const [currentPw, setCurrentPw] = useState("")
  const [newPw, setNewPw] = useState("")
  const [confirmPw, setConfirmPw] = useState("")
  const [savingPw, setSavingPw] = useState(false)

  useEffect(() => {
    if (queueSettings && typeof queueSettings.queue_timeout === "number") {
      setQueueTimeout(String(queueSettings.queue_timeout))
    }
  }, [queueSettings?.queue_timeout])

  const effectiveBase = baseUrl || `${window.location.origin}/v1`

  const copy = (val: string) => {
    void copyToClipboard(val)
      .then(() => toast.success(tr("toast_copied")))
      .catch(() => toast.error(tr("toast_copy_fail")))
  }

  const handleSaveQueue = async (e: React.FormEvent) => {
    e.preventDefault()
    setSavingQueue(true)
    try {
      await api("/admin/generation-queue", {
        method: "PUT",
        body: { queue_timeout: Number(queueTimeout) },
      })
      toast.success(tr("toast_queue_saved"))
      await onQueueSaved()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingQueue(false)
    }
  }

  const handleChangePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    const cleanNew = newPw.trim()
    if (cleanNew.length < 4) {
      toast.error(tr("auth_pw_too_short"))
      return
    }
    if (cleanNew !== confirmPw.trim()) {
      toast.error(tr("auth_pw_mismatch"))
      return
    }
    setSavingPw(true)
    try {
      await api("/admin/auth/password", {
        method: "POST",
        body: {
          current_password: currentPw.trim(),
          new_password: cleanNew,
        },
      })
      setCurrentPw("")
      setNewPw("")
      setConfirmPw("")
      onPasswordChanged()
      toast.success(tr("auth_pw_saved"))
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setSavingPw(false)
    }
  }

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
      <TunnelCard
        tunnel={tunnel}
        passwordConfigured={passwordConfigured}
        lang={lang}
        api={api}
        tr={tr}
        onTunnelChange={onTunnelChange}
      />

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <KeyRound className="size-4 text-muted-foreground" />
            <span>{tr("settings_conn")}</span>
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-1.5">
            <Label htmlFor="settings-base-url">{tr("label_base_url")}</Label>
            <div className="flex items-center gap-1.5">
              <Input
                id="settings-base-url"
                value={effectiveBase}
                readOnly
                className="font-mono text-xs"
              />
              <Button type="button" variant="outline" size="sm" onClick={() => copy(effectiveBase)}>
                <Copy className="size-3.5" />
                {tr("btn_copy")}
              </Button>
            </div>
          </div>

          <div className="grid gap-1.5">
            <Label htmlFor="settings-api-key">{tr("label_api_key")}</Label>
            <div className="flex flex-wrap items-center gap-1.5">
              <Input
                id="settings-api-key"
                value={showKey ? realApiKey : maskApiKey(realApiKey)}
                placeholder={tr("auth_placeholder")}
                readOnly
                className="font-mono text-xs flex-1 min-w-[180px]"
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setShowKey((v) => !v)}
                title={showKey ? tr("btn_hide") : tr("btn_show")}
              >
                {showKey ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
              </Button>
              <Button type="button" variant="outline" size="sm" onClick={() => copy(realApiKey)}>
                <Copy className="size-3.5" />
              </Button>
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={() =>
                  onConfirm({
                    title: tr("confirm_title"),
                    message: tr("confirm_rotate_key"),
                    confirmLabel: tr("btn_rotate"),
                    cancelLabel: tr("btn_cancel"),
                    destructive: true,
                    onConfirm: async () => {
                      const r = await api<{ api_key: string }>("/admin/apikey/rotate", { method: "POST" })
                      setShowKey(true)
                      onKeyRotated(r.api_key)
                      toast.success(tr("toast_key_rotated"))
                    },
                  })
                }
              >
                <RefreshCw className="size-3.5" />
                {tr("btn_rotate")}
              </Button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5 pt-1">
            <Badge variant="secondary" className="font-mono font-normal">muse-spark</Badge>
            <Badge variant="secondary" className="font-mono font-normal">muse-image</Badge>
            <Badge variant="secondary" className="font-mono font-normal">muse-video</Badge>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <Lock className="size-4 text-muted-foreground" />
            <span>{tr("auth_change_pw_title")}</span>
            <InfoHint text={tr("auth_setup_hint")} />
          </CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void handleChangePassword(e)} className="space-y-3">
            {passwordConfigured && (
              <div className="grid gap-1.5">
                <Label htmlFor="settings-cur-pw">{tr("auth_current_pin_label")}</Label>
                <Input
                  id="settings-cur-pw"
                  type="password"
                  value={currentPw}
                  onChange={(e) => setCurrentPw(e.target.value)}
                  placeholder={tr("auth_pin_placeholder")}
                  autoComplete="current-password"
                />
              </div>
            )}
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="grid gap-1.5">
                <Label htmlFor="settings-new-pw">{tr("auth_new_pin_label")}</Label>
                <Input
                  id="settings-new-pw"
                  type="password"
                  value={newPw}
                  onChange={(e) => setNewPw(e.target.value)}
                  placeholder={tr("auth_pin_placeholder")}
                  autoComplete="new-password"
                />
              </div>
              <div className="grid gap-1.5">
                <Label htmlFor="settings-confirm-pw">{tr("auth_confirm_pin_label")}</Label>
                <Input
                  id="settings-confirm-pw"
                  type="password"
                  value={confirmPw}
                  onChange={(e) => setConfirmPw(e.target.value)}
                  placeholder={tr("auth_pin_placeholder")}
                  autoComplete="new-password"
                />
              </div>
            </div>
            <Button
              type="submit"
              size="sm"
              disabled={savingPw || !newPw.trim() || !confirmPw.trim() || (passwordConfigured && !currentPw.trim())}
            >
              {tr("auth_change_pw_btn")}
            </Button>
          </form>
        </CardContent>
      </Card>

      <Card className="lg:col-span-2">
        <CardHeader>
          <CardTitle>{tr("settings_queue")}</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={(e) => void handleSaveQueue(e)} className="flex flex-wrap items-end gap-4">
            <div className="grid gap-1.5">
              <div className="flex items-center gap-1.5">
                <Label htmlFor="settings-queue-timeout">{tr("label_queue_timeout")}</Label>
                <InfoHint text={tr("queue_timeout_hint")} />
              </div>
              <Input
                id="settings-queue-timeout"
                type="number"
                min={0}
                max={86400}
                required
                value={queueTimeout}
                onChange={(e) => setQueueTimeout(e.target.value)}
                className="font-mono w-[200px]"
              />
            </div>

            <Button type="submit" size="sm" disabled={savingQueue}>
              {tr("btn_save")}
            </Button>

            {statusConfig && (
              <div className="text-xs text-muted-foreground font-mono pb-2">
                {tr("queue_budget", {
                  v: statusConfig.video_timeout ?? 600,
                  i: statusConfig.image_timeout ?? 240,
                })}
              </div>
            )}
          </form>
        </CardContent>
      </Card>
    </div>
  )
}

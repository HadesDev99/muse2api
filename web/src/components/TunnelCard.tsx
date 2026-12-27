import { useEffect, useRef, useState } from "react"
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Copy,
  ExternalLink,
  Loader2,
  LogIn,
  LogOut,
  Play,
  Radio,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Square,
  X,
} from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Switch } from "@/components/ui/switch"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import { usePersistedState } from "@/lib/storage"
import type { Lang, TunnelStatus } from "@/lib/types"
import { cn, copyToClipboard } from "@/lib/utils"

interface TunnelCardProps {
  tunnel: TunnelStatus | null
  passwordConfigured: boolean
  open: boolean
  onOpenChange: (open: boolean) => void
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onTunnelChange: (next: TunnelStatus) => void
}

export function TunnelCard({
  tunnel,
  passwordConfigured,
  open,
  onOpenChange,
  lang,
  api,
  tr,
  onTunnelChange,
}: TunnelCardProps) {
  const [mode, setMode] = usePersistedState<"quick" | "domain">(
    "muse2api_tunnel_mode",
    () => (tunnel?.mode === "domain" ? "domain" : "quick"),
    (v): v is "quick" | "domain" => v === "quick" || v === "domain"
  )
  const [hostname, setHostname] = useState(tunnel?.hostname || "")
  const [busy, setBusy] = useState(false)
  const [savingConfig, setSavingConfig] = useState(false)
  const [loginBusy, setLoginBusy] = useState(false)
  const [showLogs, setShowLogs] = usePersistedState<boolean>(
    "muse2api_tunnel_logs_open",
    false,
    (v): v is boolean => typeof v === "boolean"
  )
  const syncedInitRef = useRef(false)
  const lastSavedHostRef = useRef(tunnel?.hostname || "")
  const prevAttentionRef = useRef(false)

  useEffect(() => {
    if (!tunnel) return
    if (!syncedInitRef.current) {
      syncedInitRef.current = true
      if (tunnel.mode === "domain" && tunnel.hostname) {
        setMode("domain")
      }
      if (tunnel.hostname) {
        setHostname(tunnel.hostname)
        lastSavedHostRef.current = tunnel.hostname
      }
      return
    }
    if ((tunnel.hostname || "") !== lastSavedHostRef.current) {
      setHostname(tunnel.hostname || "")
      lastSavedHostRef.current = tunnel.hostname || ""
    }
  }, [tunnel, setMode])

  const status = tunnel?.status || "stopped"
  const isWaitingDns = status === "waiting_dns"
  const isBusyState = status === "downloading" || status === "starting" || isWaitingDns
  const isActive = status === "running" || isBusyState

  const cfAuthenticated = Boolean(tunnel?.cf_authenticated)
  const cfLoginStatus = tunnel?.cf_login_status || "idle"
  const cfLoginActive = cfLoginStatus === "downloading" || cfLoginStatus === "waiting"
  const cfLoginUrl = tunnel?.cf_login_url || ""

  const needsAttention = isActive || status === "error" || cfLoginActive
  useEffect(() => {
    if (needsAttention && !prevAttentionRef.current) {
      onOpenChange(true)
    }
    prevAttentionRef.current = needsAttention
  }, [needsAttention, onOpenChange])

  const allowRemoteAdmin = Boolean(tunnel?.allow_remote_admin)
  const autoStart = Boolean(tunnel?.auto_start)
  const localTarget = tunnel?.local_target || "http://127.0.0.1:18610"
  const publicUrl = tunnel?.public_url || ""
  const apiBaseUrl = tunnel?.api_base_url || (publicUrl ? `${publicUrl}/v1` : "")
  const dlBytes = tunnel?.download_bytes || 0
  const dlTotal = tunnel?.download_total || 0
  const dlPct = dlTotal > 0 ? Math.min(99, Math.round((dlBytes / dlTotal) * 100)) : 0

  useEffect(() => {
    if (!isBusyState && !cfLoginActive) return
    const timer = window.setInterval(() => {
      void api<TunnelStatus>("/admin/tunnel")
        .then((next) => {
          if (next && typeof next.mode === "string") onTunnelChange(next)
        })
        .catch(() => {})
    }, 1200)
    return () => window.clearInterval(timer)
  }, [isBusyState, cfLoginActive, api, onTunnelChange])

  const copy = (val: string) => {
    void copyToClipboard(val)
      .then(() => toast.success(tr("toast_copied")))
      .catch(() => toast.error(tr("toast_copy_fail")))
  }

  const handleStart = async () => {
    const cleanHost = hostname.trim()
    if (mode === "domain") {
      if (!cfAuthenticated) {
        onOpenChange(true)
        toast.error(tr("toast_tunnel_cf_required"))
        return
      }
      if (!cleanHost) {
        onOpenChange(true)
        toast.error(tr("toast_tunnel_hostname_required"))
        return
      }
    }
    setBusy(true)
    onOpenChange(true)
    try {
      const body: Record<string, unknown> = {
        mode,
        allow_remote_admin: allowRemoteAdmin,
        auto_start: autoStart,
      }
      if (mode === "domain") {
        body.hostname = cleanHost
      }
      const next = await api<TunnelStatus>("/admin/tunnel/start", {
        method: "POST",
        body,
      })
      if (typeof next.hostname === "string") {
        lastSavedHostRef.current = next.hostname
      }
      onTunnelChange(next)
      toast.info(tr("toast_tunnel_starting"))
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    } finally {
      setBusy(false)
    }
  }

  const handleStop = async () => {
    setBusy(true)
    try {
      const next = await api<TunnelStatus>("/admin/tunnel/stop", { method: "POST" })
      onTunnelChange(next)
      toast.success(tr("toast_tunnel_stopped"))
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    } finally {
      setBusy(false)
    }
  }

  const handleCfLogin = async () => {
    setLoginBusy(true)
    try {
      const next = await api<TunnelStatus>("/admin/tunnel/cf-login", { method: "POST" })
      onTunnelChange(next)
      toast.info(tr("toast_tunnel_cf_login_started"))
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    } finally {
      setLoginBusy(false)
    }
  }

  const handleCfLoginCancel = async () => {
    setLoginBusy(true)
    try {
      const next = await api<TunnelStatus>("/admin/tunnel/cf-login/cancel", { method: "POST" })
      onTunnelChange(next)
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    } finally {
      setLoginBusy(false)
    }
  }

  const handleCfLogout = async () => {
    setLoginBusy(true)
    try {
      const next = await api<TunnelStatus>("/admin/tunnel/cf-logout", { method: "POST" })
      onTunnelChange(next)
      toast.success(tr("toast_tunnel_cf_logged_out"))
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    } finally {
      setLoginBusy(false)
    }
  }

  const handlePatchConfig = async (patch: Record<string, unknown>, notify = true) => {
    setSavingConfig(true)
    try {
      const next = await api<TunnelStatus>("/admin/tunnel/config", {
        method: "PUT",
        body: patch,
      })
      onTunnelChange(next)
      if (notify) toast.success(tr("toast_tunnel_saved"))
    } catch (err) {
      toast.error(err instanceof Error ? translateServerMessage(err.message, lang) : "Error")
    } finally {
      setSavingConfig(false)
    }
  }

  const renderStatusBadge = () => {
    if (status === "running") {
      return <Badge variant="success">{tr("tunnel_status_running")}</Badge>
    }
    if (status === "waiting_dns") {
      return (
        <Badge variant="warning" className="gap-1">
          <Loader2 className="size-3 animate-spin" />
          <span>{tr("tunnel_status_waiting_dns")}</span>
        </Badge>
      )
    }
    if (status === "downloading") {
      return (
        <Badge variant="info" className="gap-1">
          <Loader2 className="size-3 animate-spin" />
          <span>
            {dlTotal > 0
              ? tr("tunnel_status_downloading_pct", { pct: dlPct })
              : tr("tunnel_status_downloading")}
          </span>
        </Badge>
      )
    }
    if (status === "starting") {
      return (
        <Badge variant="info" className="gap-1">
          <Loader2 className="size-3 animate-spin" />
          <span>{tr("tunnel_status_starting")}</span>
        </Badge>
      )
    }
    if (status === "error") {
      return <Badge variant="destructive">{tr("tunnel_status_error")}</Badge>
    }
    return <Badge variant="secondary">{tr("tunnel_status_stopped")}</Badge>
  }

  return (
    <Card
      className={cn("lg:col-span-2", !open && "gap-0 py-3.5")}
      data-testid="tunnel-card"
    >
      <CardHeader
        role="button"
        tabIndex={0}
        aria-expanded={open}
        data-testid="collapse-toggle-tunnel"
        onClick={(e) => {
          if ((e.target as HTMLElement).closest("button, a, input")) return
          onOpenChange(!open)
        }}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault()
            onOpenChange(!open)
          }
        }}
        className="group flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between cursor-pointer select-none"
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <div className="inline-flex items-center gap-2 text-left">
            {open ? (
              <ChevronDown className="size-4 text-muted-foreground transition-colors group-hover:text-foreground shrink-0" />
            ) : (
              <ChevronRight className="size-4 text-muted-foreground transition-colors group-hover:text-foreground shrink-0" />
            )}
            <CardTitle className="flex items-center gap-2">
              <Radio
                className={cn(
                  "size-4",
                  status === "running"
                    ? "text-emerald-500"
                    : isWaitingDns
                      ? "text-amber-500"
                      : "text-muted-foreground"
                )}
              />
              <span>{tr("tunnel_title")}</span>
            </CardTitle>
          </div>
          <InfoHint text={tr("tunnel_hint")} />
          {renderStatusBadge()}
          {!open && apiBaseUrl && (
            <Badge variant="outline" className="font-mono font-normal max-w-[240px] truncate">
              {apiBaseUrl}
            </Badge>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {!tunnel?.binary_installed && (
            <span className="text-[11px] text-muted-foreground">
              {tr("tunnel_bin_auto")}
            </span>
          )}
          {isActive ? (
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={busy}
              onClick={() => void handleStop()}
              data-testid="tunnel-stop-btn"
            >
              <Square className="size-3.5" />
              {tr("tunnel_btn_stop")}
            </Button>
          ) : (
            <Button
              type="button"
              size="sm"
              disabled={busy || (mode === "domain" && !cfAuthenticated)}
              onClick={() => void handleStart()}
              data-testid="tunnel-start-btn"
            >
              <Play className="size-3.5" />
              {tr("tunnel_btn_start")}
            </Button>
          )}
        </div>
      </CardHeader>

      {open && (
        <CardContent className="flex flex-col gap-4">
          {isWaitingDns && apiBaseUrl && (
            <div
              data-testid="tunnel-waiting-dns-banner"
              className="flex flex-col gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3"
            >
              <div className="flex items-center gap-2 text-xs font-medium text-amber-700 dark:text-amber-300">
                <Loader2 className="size-3.5 animate-spin shrink-0" />
                <span>{tr("tunnel_waiting_dns_note")}</span>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Input
                  value={apiBaseUrl}
                  readOnly
                  className="font-mono text-xs h-8 flex-1 min-w-[200px] bg-background/80"
                  data-testid="tunnel-pending-url-input"
                />
                <Button type="button" variant="outline" size="sm" onClick={() => copy(apiBaseUrl)}>
                  <Copy className="size-3.5" />
                  {tr("btn_copy")}
                </Button>
              </div>
            </div>
          )}

          {status === "running" && apiBaseUrl && (
            <div
              data-testid="tunnel-live-banner"
              className="flex flex-col gap-2.5 rounded-lg border border-emerald-500/35 bg-emerald-500/10 p-3"
            >
              <div className="grid gap-1">
                <div className="text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                  {tr("tunnel_live_api_label")}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Input
                    value={apiBaseUrl}
                    readOnly
                    className="font-mono text-xs h-8 flex-1 min-w-[200px] bg-background/80"
                    data-testid="tunnel-live-url-input"
                  />
                  <Button type="button" variant="outline" size="sm" onClick={() => copy(apiBaseUrl)}>
                    <Copy className="size-3.5" />
                    {tr("btn_copy")}
                  </Button>
                </div>
              </div>

              {allowRemoteAdmin && publicUrl && (
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-emerald-500/20 pt-2 text-xs">
                  <div className="min-w-0">
                    <span className="text-[11px] text-muted-foreground mr-2">
                      {tr("tunnel_live_admin_label")}:
                    </span>
                    <code className="font-mono text-[11px] break-all">{`${publicUrl}/admin`}</code>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => copy(`${publicUrl}/admin`)}
                    >
                      <Copy className="size-3" />
                      {tr("btn_copy")}
                    </Button>
                    <Button variant="outline" size="xs" asChild>
                      <a href={`${publicUrl}/admin`} target="_blank" rel="noopener noreferrer">
                        <ExternalLink className="size-3" />
                        /admin
                      </a>
                    </Button>
                  </div>
                </div>
              )}
            </div>
          )}

          {status === "error" && tunnel?.error && (
            <div
              data-testid="tunnel-error-banner"
              className="rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive"
            >
              {translateServerMessage(tunnel.error, lang)}
            </div>
          )}

          <Tabs
            value={mode}
            onValueChange={(v) => setMode(v === "domain" ? "domain" : "quick")}
          >
            <TabsList className="w-full sm:w-auto">
              <TabsTrigger value="quick" data-testid="tunnel-mode-quick">
                {tr("tunnel_mode_quick")}
              </TabsTrigger>
              <TabsTrigger value="domain" data-testid="tunnel-mode-domain">
                {tr("tunnel_mode_domain")}
              </TabsTrigger>
            </TabsList>

            <TabsContent value="quick" className="pt-2">
              <p className="text-xs text-muted-foreground leading-relaxed">
                {tr("tunnel_quick_desc")}
              </p>
            </TabsContent>

            <TabsContent value="domain" className="flex flex-col gap-3 pt-2">
              <div className="flex flex-col gap-2.5 rounded-lg border bg-muted/25 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-medium">{tr("tunnel_cf_step1_title")}</div>
                  {cfAuthenticated && !cfLoginActive && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge variant="success" className="gap-1 font-normal" data-testid="tunnel-cf-connected">
                        <CheckCircle2 className="size-3" />
                        <span>{tr("tunnel_cf_connected")}</span>
                      </Badge>
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        disabled={loginBusy || isActive}
                        onClick={() => void handleCfLogin()}
                      >
                        <RefreshCw className="size-3" />
                        {tr("tunnel_cf_relogin_btn")}
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={loginBusy}
                        onClick={() => void handleCfLogout()}
                      >
                        <LogOut className="size-3" />
                        {tr("tunnel_cf_logout_btn")}
                      </Button>
                    </div>
                  )}
                </div>

                {!cfAuthenticated && !cfLoginActive && (
                  <div className="flex flex-col items-start gap-2.5">
                    <p className="text-xs text-muted-foreground leading-relaxed">
                      {tr("tunnel_cf_step1_desc")}
                    </p>
                    <Button
                      type="button"
                      size="sm"
                      disabled={loginBusy}
                      onClick={() => void handleCfLogin()}
                      data-testid="tunnel-cf-login-btn"
                    >
                      <LogIn className="size-3.5" />
                      {tr("tunnel_cf_login_btn")}
                    </Button>
                  </div>
                )}

                {cfLoginActive && (
                  <div
                    data-testid="tunnel-cf-login-waiting"
                    className="flex flex-col gap-2 rounded-md border border-blue-500/35 bg-blue-500/10 p-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-xs font-medium text-blue-700 dark:text-blue-300">
                        <Loader2 className="size-3.5 animate-spin shrink-0" />
                        <span>
                          {cfLoginStatus === "downloading"
                            ? dlTotal > 0
                              ? tr("tunnel_status_downloading_pct", { pct: dlPct })
                              : tr("tunnel_status_downloading")
                            : tr("tunnel_cf_waiting_title")}
                        </span>
                      </div>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-xs"
                        disabled={loginBusy}
                        onClick={() => void handleCfLoginCancel()}
                        title={tr("btn_cancel")}
                      >
                        <X className="size-3.5" />
                      </Button>
                    </div>

                    {cfLoginUrl && (
                      <div className="flex flex-wrap items-center gap-2">
                        <Button size="sm" asChild data-testid="tunnel-cf-open-link">
                          <a href={cfLoginUrl} target="_blank" rel="noopener noreferrer">
                            <ExternalLink className="size-3.5" />
                            {tr("tunnel_cf_open_link")}
                          </a>
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => copy(cfLoginUrl)}
                        >
                          <Copy className="size-3.5" />
                          {tr("btn_copy")}
                        </Button>
                      </div>
                    )}
                  </div>
                )}

                {cfLoginStatus === "error" && tunnel?.cf_login_error && (
                  <div className="rounded-md border border-destructive/40 bg-destructive/10 px-2.5 py-1.5 text-xs text-destructive">
                    {translateServerMessage(tunnel.cf_login_error, lang)}
                  </div>
                )}
              </div>

              <div className="flex flex-col gap-2 rounded-lg border bg-muted/25 p-3">
                <Label htmlFor="tunnel-hostname-input" className="text-xs font-medium">
                  {tr("tunnel_cf_step2_title")}
                </Label>
                <div className="flex flex-wrap items-center gap-2">
                  <Input
                    id="tunnel-hostname-input"
                    value={hostname}
                    disabled={!cfAuthenticated}
                    onChange={(e) => setHostname(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && cfAuthenticated && !isActive && !busy) {
                        e.preventDefault()
                        void handleStart()
                      }
                    }}
                    placeholder={tr("tunnel_hostname_placeholder")}
                    className="font-mono text-xs flex-1 min-w-[200px]"
                    data-testid="tunnel-hostname-input"
                  />
                </div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {tr("tunnel_hostname_desc", { target: localTarget })}
                </p>
              </div>
            </TabsContent>
          </Tabs>

          <div className="grid grid-cols-1 gap-3 border-t pt-3 md:grid-cols-2">
            <div className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 p-3">
              <div className="flex flex-col gap-1 min-w-0">
                <div className="flex items-center gap-1.5 text-xs font-medium">
                  {allowRemoteAdmin ? (
                    <ShieldAlert className="size-3.5 text-amber-500 shrink-0" />
                  ) : (
                    <ShieldCheck className="size-3.5 text-emerald-500 shrink-0" />
                  )}
                  <span>{tr("tunnel_allow_admin_label")}</span>
                </div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {allowRemoteAdmin ? tr("tunnel_allow_admin_on") : tr("tunnel_allow_admin_off")}
                </p>
                {allowRemoteAdmin && !passwordConfigured && (
                  <p className="text-[11px] text-amber-600 dark:text-amber-400">
                    {tr("tunnel_allow_admin_no_pw")}
                  </p>
                )}
              </div>
              <Switch
                checked={allowRemoteAdmin}
                disabled={savingConfig}
                onCheckedChange={(checked) =>
                  void handlePatchConfig({ allow_remote_admin: checked })
                }
                aria-label={tr("tunnel_allow_admin_label")}
                data-testid="tunnel-allow-admin-switch"
              />
            </div>

            <div className="flex items-start justify-between gap-3 rounded-lg border bg-muted/20 p-3">
              <div className="flex flex-col gap-1 min-w-0">
                <div className="text-xs font-medium">{tr("tunnel_auto_start_label")}</div>
                <p className="text-[11px] text-muted-foreground leading-relaxed">
                  {tr("tunnel_auto_start_desc")}
                </p>
              </div>
              <Switch
                checked={autoStart}
                disabled={savingConfig}
                onCheckedChange={(checked) => void handlePatchConfig({ auto_start: checked })}
                aria-label={tr("tunnel_auto_start_label")}
                data-testid="tunnel-auto-start-switch"
              />
            </div>
          </div>

          {(tunnel?.logs?.length || 0) > 0 && (
            <div className="pt-1">
              <button
                type="button"
                onClick={() => setShowLogs((v) => !v)}
                className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground transition-colors cursor-pointer"
              >
                {showLogs ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                <span>{tr("tunnel_logs_toggle")}</span>
                <span className="font-mono text-[11px]">({tunnel?.logs?.length || 0})</span>
              </button>
              {showLogs && (
                <pre className="mt-2 max-h-44 overflow-auto rounded-lg border bg-muted/35 p-2.5 font-mono text-[11px] leading-relaxed text-muted-foreground whitespace-pre-wrap break-all">
                  {(tunnel?.logs || []).join("\n")}
                </pre>
              )}
            </div>
          )}
        </CardContent>
      )}
    </Card>
  )
}

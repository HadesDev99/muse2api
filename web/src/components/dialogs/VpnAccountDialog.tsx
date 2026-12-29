import { useEffect, useMemo, useRef, useState } from "react"
import { AlertTriangle, Check, ChevronDown, ChevronRight, Copy, ExternalLink, Loader2, ShieldCheck } from "lucide-react"
import { toast } from "sonner"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { ApiFn } from "@/lib/api"
import { isDesktopApp, openDesktopUrl } from "@/lib/desktop"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import type {
  Lang,
  ProxyPoolEntry,
  ProxyPoolResponse,
  VpnAccountEntry,
  VpnConnectStatus,
} from "@/lib/types"
import { copyToClipboard, getVpnPoolProxies } from "@/lib/utils"

const COUNTRY_OPTIONS = ["US", "CA", "GB", "AU", "JP", "SG"] as const
const ASIA_COUNTRIES = ["JP", "SG"]
const WEST_COUNTRIES = ["US", "CA", "GB", "AU"]

interface VpnAccountDialogProps {
  open: boolean
  mode: "connect" | "generate"
  account?: VpnAccountEntry | null
  proxies?: ProxyPoolEntry[]
  initialProvider?: "surfshark" | "proton"
  initialCount?: number
  initialCountries?: string[]
  lockProvider?: boolean
  vpnLoginAvailable?: boolean
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenChange: (open: boolean) => void
  onApplied: (payload: ProxyPoolResponse) => void
  onSwitchToConnect: (
    provider: "surfshark" | "proton",
    account: VpnAccountEntry,
    count: number,
    countries: string[]
  ) => void
}

export function VpnAccountDialog({
  open,
  mode,
  account = null,
  proxies = [],
  initialProvider = "surfshark",
  initialCount,
  initialCountries,
  lockProvider = false,
  vpnLoginAvailable = true,
  lang,
  api,
  tr,
  onOpenChange,
  onApplied,
  onSwitchToConnect,
}: VpnAccountDialogProps) {
  const [provider, setProvider] = useState<"surfshark" | "proton">(initialProvider)
  const [label, setLabel] = useState("")
  const [count, setCount] = useState<number>(mode === "generate" ? 5 : 20)
  const [countries, setCountries] = useState<string[]>([...COUNTRY_OPTIONS])
  const [proxyMode, setProxyMode] = useState<"default" | "account" | "proxy">("default")
  const [poolId, setPoolId] = useState("__manual__")
  const [proxyServer, setProxyServer] = useState("")
  const [proxyUser, setProxyUser] = useState("")
  const [proxyPass, setProxyPass] = useState("")
  const [showAuth, setShowAuth] = useState(false)
  const [saveProxy, setSaveProxy] = useState(true)
  const [busy, setBusy] = useState(false)
  const [needsReauth, setNeedsReauth] = useState(false)
  const [reauthMessage, setReauthMessage] = useState("")

  const [sessionId, setSessionId] = useState<string | null>(null)
  const [loginUrl, setLoginUrl] = useState("")
  const [statusLine, setStatusLine] = useState("")
  const pollRef = useRef<number | null>(null)
  const openRef = useRef(open)
  const sessionIdRef = useRef(sessionId)
  openRef.current = open
  sessionIdRef.current = sessionId
  const initialCountriesKey = (initialCountries || []).join(",")

  const stopPoll = () => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  useEffect(() => {
    if (!open) {
      stopPoll()
      return
    }
    if (mode === "connect" && sessionIdRef.current) {
      const activeSid = sessionIdRef.current
      void pollConnect(activeSid)
      stopPoll()
      pollRef.current = window.setInterval(() => void pollConnect(activeSid), 2000)
      return () => stopPoll()
    }
    if (mode === "generate") {
      stopPoll()
      setSessionId(null)
      setLoginUrl("")
      setStatusLine("")
    }
    const prov = account?.provider || initialProvider
    setProvider(prov)
    setLabel(account?.label || "")
    setProxyMode(account?.proxy?.server ? "account" : "default")
    setPoolId("__manual__")
    setProxyServer("")
    setProxyUser("")
    setProxyPass("")
    setShowAuth(false)
    setSaveProxy(true)
    setNeedsReauth(false)
    setReauthMessage("")
    if (typeof initialCount === "number") {
      setCount(initialCount)
    } else if (mode === "generate") {
      const lim = account?.recommended_limit || (prov === "proton" ? 10 : 25)
      const left = Math.max(0, lim - (account?.proxy_count || 0))
      setCount(left > 0 ? Math.min(5, left) : 1)
    } else {
      setCount(account ? 0 : prov === "proton" ? 5 : 20)
    }
    if (initialCountriesKey) {
      setCountries(initialCountriesKey.split(","))
    } else {
      setCountries([...COUNTRY_OPTIONS])
    }
    return undefined
  }, [open, mode, account?.id, account?.proxy?.server, initialProvider, initialCount, initialCountriesKey])

  useEffect(() => () => stopPoll(), [])

  const availablePoolProxies = useMemo(() => getVpnPoolProxies(proxies), [proxies])

  useEffect(() => {
    if (sessionId || poolId === "__manual__") return
    if (availablePoolProxies.some((p) => p.id === poolId)) return
    setPoolId("__manual__")
  }, [availablePoolProxies, poolId, sessionId])

  const handlePickPool = (val: string) => {
    setPoolId(val)
    if (val === "__manual__") return
    const p = proxies.find((x) => x.id === val)
    if (!p) return
    setProxyServer(p.server)
    setProxyUser(p.username || "")
    setProxyPass("")
  }

  const effectiveProvider = account?.provider || provider
  const providerName = effectiveProvider === "proton" ? "Proton VPN" : "Surfshark"
  const safeLimit =
    effectiveProvider === "surfshark"
      ? 30
      : account?.recommended_limit || 10
  const maxBatch =
    effectiveProvider === "proton"
      ? Math.max(1, account?.recommended_limit || 10)
      : 50
  const existingCount = account?.proxy_count || 0
  const projectedTotal = existingCount + Math.max(0, count || 0)
  const showSafetyWarning = projectedTotal > safeLimit && count > 0
  const isGenerate = mode === "generate" && Boolean(account)
  const showProviderPicker = !isGenerate && !account && !lockProvider
  const proactiveReauth = isGenerate && account?.status === "needs_reauth"

  const toggleCountry = (cc: string) => {
    setCountries((cur) => {
      if (cur.includes(cc)) {
        if (cur.length === 1) return cur
        return cur.filter((x) => x !== cc)
      }
      return [...cur, cc]
    })
  }

  const pollConnect = async (sid: string) => {
    try {
      const s = await api<VpnConnectStatus>(
        `/admin/vpn-accounts/connect/status/${encodeURIComponent(sid)}`
      )
      if (!openRef.current) return
      setStatusLine(translateServerMessage(s.message || s.status || "", lang))
      if (s.status === "succeeded") {
        stopPoll()
        setSessionId(null)
        setLoginUrl("")
        if (Array.isArray(s.proxies)) {
          onApplied(s as ProxyPoolResponse)
        }
        toast.success(s.message || tr("toast_vpn_connected"))
        onOpenChange(false)
      } else if (s.status === "failed" || s.status === "cancelled") {
        stopPoll()
        setSessionId(null)
        if (s.status === "failed") {
          if (Array.isArray(s.proxies)) {
            onApplied(s as ProxyPoolResponse)
          }
          toast.error(translateServerMessage(s.error || s.message || "Error", lang))
        }
      }
    } catch {
      // Ignore transient poll errors
    }
  }

  const handleStartConnect = async (e: React.FormEvent) => {
    e.preventDefault()
    const body: Record<string, unknown> = {
      provider: effectiveProvider,
      label: label.trim(),
      account_id: account?.id || "",
      auto_count: Math.max(0, Math.min(maxBatch, Number(count) || 0)),
      countries,
      timeout: 300,
      proxy_mode: proxyMode,
    }
    if (proxyMode === "proxy") {
      const clean = proxyServer.trim()
      if (!clean) {
        toast.error(tr("label_proxy_server"))
        return
      }
      const poolItem =
        poolId !== "__manual__" ? proxies.find((x) => x.id === poolId && x.server === clean) : undefined
      if (poolItem && !proxyPass) {
        body.proxy_pool_id = poolId
      } else {
        const px: { server: string; username: string; password?: string } = {
          server: clean,
          username: proxyUser,
        }
        if (proxyPass) px.password = proxyPass
        body.proxy = px
      }
      body.save_proxy = saveProxy
    } else if (proxyMode === "default" && account?.proxy?.server) {
      body.save_proxy = true
    }

    setBusy(true)
    try {
      const r = await api<{ session_id: string; login_url?: string; headless?: boolean; message?: string }>(
        "/admin/vpn-accounts/connect",
        { method: "POST", body }
      )
      if (!openRef.current) return
      const useStreamUrl = r.headless !== false && Boolean(r.login_url)
      const fullUrl = useStreamUrl && r.login_url ? window.location.origin + r.login_url : ""
      setSessionId(r.session_id)
      setLoginUrl(fullUrl)
      setStatusLine(translateServerMessage(r.message || "", lang))
      toast.success(useStreamUrl ? tr("toast_vpn_browser_opened") : tr("toast_vpn_chrome_opened"))
      if (fullUrl) {
        if (isDesktopApp()) {
          void openDesktopUrl(fullUrl).then((ok) => {
            if (!ok) window.open(fullUrl, "_blank", "noopener")
          })
        } else {
          window.open(fullUrl, "_blank", "noopener")
        }
      }
      stopPoll()
      pollRef.current = window.setInterval(() => void pollConnect(r.session_id), 2000)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  const handleCancelConnect = async () => {
    if (!sessionId) return
    try {
      await api(`/admin/vpn-accounts/connect/cancel/${encodeURIComponent(sessionId)}`, {
        method: "POST",
      })
    } catch {
      // Ignore cancel error
    }
    stopPoll()
    setSessionId(null)
    setLoginUrl("")
    setStatusLine("")
  }

  const handleGenerate = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!account) return
    if (proactiveReauth) {
      onSwitchToConnect(account.provider, account, Math.max(1, count), countries)
      return
    }
    setBusy(true)
    setNeedsReauth(false)
    setReauthMessage("")
    try {
      const r = await api<ProxyPoolResponse & { needs_reauth?: boolean; error?: string }>(
        `/admin/vpn-accounts/${encodeURIComponent(account.id)}/generate`,
        {
          method: "POST",
          body: {
            count: Math.max(1, Math.min(maxBatch, Number(count) || 1)),
            countries,
            verify: true,
          },
        }
      )
      onApplied(r)
      if (r.needs_reauth) {
        setNeedsReauth(true)
        setReauthMessage(translateServerMessage(r.error || tr("vpn_needs_reauth"), lang))
        return
      }
      if (r.ok === false) {
        toast.error(translateServerMessage(r.error || "Error", lang))
        return
      }
      toast.success(
        typeof r.avg_score === "number"
          ? tr("toast_vpn_generated_scored", {
              added: r.added_count || 0,
              ok: r.ok_count || 0,
              score: r.avg_score,
            })
          : tr("toast_vpn_generated", {
              added: r.added_count || 0,
              ok: r.ok_count || 0,
            })
      )
      onOpenChange(false)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  const quickPresets =
    effectiveProvider === "proton"
      ? Array.from(new Set([1, 2, 5, maxBatch].filter((n) => n <= maxBatch)))
      : [5, 10, 20]
  const submitLabel = isGenerate
    ? proactiveReauth
      ? tr("btn_vpn_reauth_and_gen")
      : tr("btn_vpn_generate_now")
    : count > 0
      ? tr("btn_vpn_connect_and_gen", { provider: providerName, n: count })
      : tr("btn_vpn_connect_only", { provider: providerName })

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-xl max-h-[90vh] overflow-y-auto" data-testid="vpn-account-dialog">
        <form onSubmit={(e) => void (isGenerate ? handleGenerate(e) : handleStartConnect(e))} className="grid gap-4">
          <DialogHeader>
            <DialogTitle className="flex flex-wrap items-center gap-2 pr-6">
              <ShieldCheck className="size-4 text-primary shrink-0" />
              <span>
                {isGenerate
                  ? tr("dlg_vpn_generate_title", { name: account?.label || "" })
                  : account
                    ? tr("dlg_vpn_reauth_title", { name: account.label })
                    : tr("dlg_vpn_connect_title")}
              </span>
              {!showProviderPicker && (
                <Badge variant={effectiveProvider === "surfshark" ? "info" : "purple"} className="text-[10px]">
                  {providerName}
                </Badge>
              )}
            </DialogTitle>
          </DialogHeader>

          {showProviderPicker && (
            <div className="grid gap-1.5">
              <Label>{tr("vpn_provider_label")}</Label>
              <div className="grid grid-cols-2 gap-2">
                {(["surfshark", "proton"] as const).map((p) => {
                  const active = provider === p
                  return (
                    <button
                      key={p}
                      type="button"
                      disabled={Boolean(sessionId)}
                      onClick={() => {
                        setProvider(p)
                        setCount(p === "proton" ? 5 : 20)
                      }}
                      className={`rounded-lg border px-3 py-2 text-left text-sm transition ${
                        active
                          ? "border-primary bg-primary/10 font-medium text-primary"
                          : "border-border bg-muted/30 hover:bg-muted/60"
                      }`}
                    >
                      <div>{p === "surfshark" ? "Surfshark" : "Proton VPN"}</div>
                      <div className="text-[11px] font-normal text-muted-foreground">
                        {p === "surfshark"
                          ? tr("vpn_surfshark_sub")
                          : tr("vpn_proton_sub")}
                      </div>
                    </button>
                  )
                })}
              </div>
            </div>
          )}

          {!isGenerate && (
            <div className="grid gap-1.5">
              <Label htmlFor="vpn-label">{tr("vpn_label_input")}</Label>
              <Input
                id="vpn-label"
                value={label}
                disabled={Boolean(sessionId)}
                onChange={(e) => setLabel(e.target.value)}
                placeholder={
                  effectiveProvider === "surfshark"
                    ? "Surfshark 1"
                    : "Proton Plus 1"
                }
              />
            </div>
          )}

          {!isGenerate && (
            <div className="grid gap-1.5">
              <Label>{tr("vpn_login_proxy_label")}</Label>
              <Select
                value={proxyMode}
                onValueChange={(v) => setProxyMode(v as "default" | "account" | "proxy")}
                disabled={Boolean(sessionId)}
              >
                <SelectTrigger className="w-full min-w-0" data-testid="vpn-proxy-mode-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">{tr("opt_proxy_default")}</SelectItem>
                  {account?.proxy?.server && (
                    <SelectItem value="account">{tr("opt_proxy_account")}</SelectItem>
                  )}
                  <SelectItem value="proxy">{tr("opt_proxy_custom")}</SelectItem>
                </SelectContent>
              </Select>
              {proxyMode === "default" && (
                <span className="text-[11px] text-muted-foreground">
                  {tr("vpn_login_proxy_hint")}
                </span>
              )}
              {proxyMode === "account" && account?.proxy?.server && (
                <div className="grid gap-1.5">
                  <div className="rounded-md border bg-muted/40 px-3 py-1.5 font-mono text-xs text-muted-foreground truncate">
                    {account.proxy.username
                      ? `${account.proxy.username}@${account.proxy.server}`
                      : account.proxy.server}
                  </div>
                  {account.proxy_issue && (
                    <div
                      data-testid="vpn-connect-proxy-issue-warn"
                      className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
                    >
                      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                      <span>
                        {tr(
                          account.proxy_issue === "pool_deleted"
                            ? "vpn_proxy_issue_deleted_desc"
                            : account.proxy_issue === "pool_disabled"
                              ? "vpn_proxy_issue_disabled_desc"
                              : account.proxy_issue === "pool_unreachable"
                                ? "vpn_proxy_issue_unreachable_desc"
                                : "vpn_proxy_issue_failed_desc"
                        )}
                      </span>
                    </div>
                  )}
                </div>
              )}
              {proxyMode === "proxy" && (
                <div className="grid gap-2.5 rounded-lg border bg-muted/25 p-3">
                  {availablePoolProxies.length > 0 && (
                    <div className="grid gap-1.5">
                      <Label>{tr("label_pool_pick")}</Label>
                      <Select value={poolId} onValueChange={handlePickPool} disabled={Boolean(sessionId)}>
                        <SelectTrigger className="w-full min-w-0 bg-background" data-testid="vpn-pool-select">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="__manual__">{tr("opt_manual_input")}</SelectItem>
                          {availablePoolProxies.map((p) => {
                            const cc = p.status?.country ? ` [${p.status.country}]` : ""
                            const ip = p.status?.exit_ip ? `, ${p.status.exit_ip}` : ""
                            return (
                              <SelectItem key={p.id} value={p.id}>
                                {`${p.name} (${p.server}${ip})${cc}`}
                              </SelectItem>
                            )
                          })}
                        </SelectContent>
                      </Select>
                    </div>
                  )}

                  <div className="grid gap-1.5">
                    <Label htmlFor="vpn-proxy-server">{tr("label_proxy_server")}</Label>
                    <Input
                      id="vpn-proxy-server"
                      value={proxyServer}
                      onChange={(e) => {
                        setProxyServer(e.target.value)
                        setPoolId("__manual__")
                      }}
                      placeholder="socks5://user:pass@host:1080"
                      className="font-mono text-[13px] bg-background"
                      disabled={Boolean(sessionId)}
                      spellCheck={false}
                      autoComplete="off"
                    />
                  </div>

                  <button
                    type="button"
                    onClick={() => setShowAuth((v) => !v)}
                    className="inline-flex w-fit items-center gap-1 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                  >
                    {showAuth ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                    {tr("label_proxy_auth_more")}
                  </button>

                  {showAuth && (
                    <div className="grid grid-cols-2 gap-2">
                      <Input
                        value={proxyUser}
                        onChange={(e) => {
                          setProxyUser(e.target.value)
                          setPoolId("__manual__")
                        }}
                        placeholder={tr("label_proxy_user")}
                        disabled={Boolean(sessionId)}
                        spellCheck={false}
                        autoComplete="off"
                      />
                      <Input
                        type="password"
                        value={proxyPass}
                        onChange={(e) => {
                          setProxyPass(e.target.value)
                          setPoolId("__manual__")
                        }}
                        placeholder={tr("label_proxy_pass")}
                        disabled={Boolean(sessionId)}
                        autoComplete="new-password"
                      />
                    </div>
                  )}

                  <label className="flex items-center gap-2 text-xs cursor-pointer">
                    <Checkbox
                      checked={saveProxy}
                      onCheckedChange={(v) => setSaveProxy(v === true)}
                      disabled={Boolean(sessionId)}
                    />
                    <span>{tr("vpn_save_proxy_after")}</span>
                  </label>
                </div>
              )}
            </div>
          )}

          {isGenerate && account && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-2 min-w-0">
                <span className="text-muted-foreground truncate max-w-[340px]">
                  {[
                    account.account_email || "",
                    account.provider === "proton" ? account.plan || "" : "",
                    account.provider === "proton" ? tr("vpn_tier_tag", { n: account.max_tier }) : "",
                  ].filter(Boolean).join(", ")}
                </span>
              </div>
              <div className="flex items-center gap-1.5 font-mono">
                <span>
                  {tr("vpn_healthy_ratio", {
                    ok: account.healthy_proxy_count,
                    total: account.proxy_count,
                  })}
                </span>
                <span className="text-muted-foreground">
                  {`(${account.proxy_count}/${account.recommended_limit}, ${tr("vpn_slots_left", { n: Math.max(0, account.recommended_limit - account.proxy_count) })})`}
                </span>
              </div>
            </div>
          )}

          <div className="grid gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <Label htmlFor="vpn-count">
                {isGenerate ? tr("vpn_add_count_label") : tr("vpn_init_count_label")}
              </Label>
              <div className="flex items-center gap-1">
                {quickPresets.map((n) => (
                  <Button
                    key={n}
                    type="button"
                    size="xs"
                    variant={count === n ? "default" : "outline"}
                    disabled={Boolean(sessionId)}
                    onClick={() => setCount(n)}
                  >
                    {n}
                  </Button>
                ))}
              </div>
            </div>
            <Input
              id="vpn-count"
              type="number"
              min={isGenerate ? 1 : 0}
              max={maxBatch}
              value={count}
              disabled={Boolean(sessionId)}
              onChange={(e) => setCount(Math.max(0, Math.min(maxBatch, Number(e.target.value) || 0)))}
            />
            {!isGenerate && (
              <span className="text-[11px] text-muted-foreground">
                {tr("vpn_count_zero_hint")}
              </span>
            )}
          </div>

          <div className="grid gap-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label>{tr("vpn_countries_label")}</Label>
              <div className="flex items-center gap-1">
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  disabled={Boolean(sessionId)}
                  onClick={() => setCountries([...COUNTRY_OPTIONS])}
                >
                  {tr("vpn_country_all")}
                </Button>
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  disabled={Boolean(sessionId)}
                  onClick={() => setCountries([...ASIA_COUNTRIES])}
                >
                  {tr("vpn_country_asia")}
                </Button>
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  disabled={Boolean(sessionId)}
                  onClick={() => setCountries([...WEST_COUNTRIES])}
                >
                  {tr("vpn_country_west")}
                </Button>
              </div>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {COUNTRY_OPTIONS.map((cc) => {
                const selected = countries.includes(cc)
                return (
                  <button
                    key={cc}
                    type="button"
                    aria-pressed={selected}
                    disabled={Boolean(sessionId)}
                    onClick={() => toggleCountry(cc)}
                    className={`inline-flex items-center gap-1 rounded-md border px-2.5 py-1 text-xs transition ${
                      selected
                        ? "border-emerald-500/60 bg-emerald-500/15 font-medium text-emerald-700 dark:text-emerald-300"
                        : "border-border/60 bg-transparent text-muted-foreground/70 hover:bg-muted/50 hover:text-foreground"
                    }`}
                  >
                    {selected && <Check className="size-3" />}
                    {cc}
                  </button>
                )
              })}
            </div>
          </div>

          {showSafetyWarning && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <span>
                {effectiveProvider === "surfshark"
                  ? tr("vpn_warn_surfshark", { total: projectedTotal })
                  : tr("vpn_warn_proton", { total: projectedTotal, limit: safeLimit })}
              </span>
            </div>
          )}

          {proactiveReauth && account && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <span>{tr("vpn_reauth_banner_generate", { n: Math.max(1, count) })}</span>
            </div>
          )}

          {needsReauth && !proactiveReauth && account && (
            <div className="flex flex-col gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-700 dark:text-amber-300">
              <div className="flex items-start gap-2">
                <AlertTriangle className="mt-0.5 size-4 shrink-0" />
                <span>{reauthMessage}</span>
              </div>
              <div>
                <Button
                  type="button"
                  size="xs"
                  onClick={() => onSwitchToConnect(account.provider, account, count, countries)}
                >
                  {tr("btn_vpn_reauth_and_gen")}
                </Button>
              </div>
            </div>
          )}

          {sessionId && (
            <div className="grid gap-2 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2.5 text-xs">
              <div className="flex items-center gap-2 font-medium text-blue-700 dark:text-blue-300">
                <Loader2 className="size-3.5 animate-spin shrink-0" />
                <span>{statusLine || tr("vpn_waiting_login")}</span>
              </div>
              {loginUrl && (
                <div className="flex items-center gap-1.5">
                  <Button
                    type="button"
                    size="xs"
                    variant="outline"
                    onClick={() => {
                      if (isDesktopApp()) {
                        void openDesktopUrl(loginUrl).then((ok) => {
                          if (!ok) window.open(loginUrl, "_blank", "noopener")
                        })
                      } else {
                        window.open(loginUrl, "_blank", "noopener")
                      }
                    }}
                  >
                    <ExternalLink className="size-3" />
                    {tr("btn_open_login_tab")}
                  </Button>
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      void copyToClipboard(loginUrl)
                        .then(() => toast.success(tr("toast_copied")))
                        .catch(() => toast.error(tr("toast_copy_fail")))
                    }}
                  >
                    <Copy className="size-3" />
                    {tr("btn_copy")}
                  </Button>
                </div>
              )}
            </div>
          )}

          {!vpnLoginAvailable && (!isGenerate || proactiveReauth) && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              <AlertTriangle className="mt-0.5 size-4 shrink-0" />
              <span>{tr("vpn_docker_disabled_desc")}</span>
            </div>
          )}

          <div className="text-[11px] text-muted-foreground">
            {effectiveProvider === "surfshark"
              ? tr("vpn_tech_note_surfshark")
              : tr("vpn_tech_note_proton")}
          </div>

          <DialogFooter>
            {sessionId ? (
              <Button type="button" variant="destructive" size="sm" onClick={() => void handleCancelConnect()}>
                {tr("btn_cancel")}
              </Button>
            ) : (
              <>
                <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
                  {tr("btn_cancel")}
                </Button>
                <Button
                  type="submit"
                  size="sm"
                  disabled={busy || (!vpnLoginAvailable && (!isGenerate || proactiveReauth))}
                >
                  {busy && <Loader2 className="size-3.5 animate-spin" />}
                  {submitLabel}
                </Button>
              </>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

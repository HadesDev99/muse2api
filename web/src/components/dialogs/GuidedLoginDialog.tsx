import { useEffect, useRef, useState } from "react"
import { AlertTriangle, ChevronDown, ChevronRight, Copy, ExternalLink, Loader2 } from "lucide-react"
import { toast } from "sonner"
import { InfoHint } from "@/components/InfoHint"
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
import type { Account, Lang, ProxyPoolEntry } from "@/lib/types"
import { copyToClipboard, isProxyEligible } from "@/lib/utils"

interface GuidedLoginDialogProps {
  open: boolean
  preselectAccountId?: string
  accounts: Account[]
  proxies: ProxyPoolEntry[]
  maxAccountsPerProxy: number
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onOpenChange: (open: boolean) => void
  onCompleted: () => Promise<void> | void
}

export function GuidedLoginDialog({
  open,
  preselectAccountId = "",
  accounts,
  proxies,
  maxAccountsPerProxy,
  lang,
  api,
  tr,
  onOpenChange,
  onCompleted,
}: GuidedLoginDialogProps) {
  const [accountId, setAccountId] = useState("__new__")
  const [label, setLabel] = useState("")
  const [proxyMode, setProxyMode] = useState<"default" | "account" | "proxy">("default")
  const [poolId, setPoolId] = useState("__manual__")
  const [proxyServer, setProxyServer] = useState("")
  const [proxyUser, setProxyUser] = useState("")
  const [proxyPass, setProxyPass] = useState("")
  const [showAuth, setShowAuth] = useState(false)
  const [saveProxy, setSaveProxy] = useState(true)

  const [starting, setStarting] = useState(false)
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [loginUrl, setLoginUrl] = useState("")
  const [statusLine, setStatusLine] = useState("")
  const pollRef = useRef<number | null>(null)

  const stopPoll = () => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  const accountsRef = useRef(accounts)
  const openRef = useRef(open)
  const sessionIdRef = useRef(sessionId)
  const lastPreselectRef = useRef<string | undefined>(undefined)
  accountsRef.current = accounts
  openRef.current = open
  sessionIdRef.current = sessionId

  useEffect(() => {
    if (!open) {
      stopPoll()
      return
    }
    const activeSid = sessionIdRef.current
    if (activeSid) {
      void pollStatus(activeSid)
      stopPoll()
      pollRef.current = window.setInterval(() => void pollStatus(activeSid), 2000)
      return () => stopPoll()
    }
    const target = preselectAccountId || "__new__"
    if (lastPreselectRef.current !== preselectAccountId) {
      lastPreselectRef.current = preselectAccountId
      setAccountId(target)
      const acc = accountsRef.current.find((a) => a.id === target)
      setProxyMode(acc?.proxy?.server ? "account" : "default")
    }
    return undefined
  }, [open, preselectAccountId])

  useEffect(() => () => stopPoll(), [])

  const selectedAccount = accountId === "__new__" ? null : accounts.find((a) => a.id === accountId) || null
  const enabledProxies = proxies.filter(isProxyEligible)

  const handleAccountChange = (val: string) => {
    setAccountId(val)
    const acc = accounts.find((a) => a.id === val)
    setProxyMode(acc?.proxy?.server ? "account" : "default")
  }

  const handlePickPool = (val: string) => {
    setPoolId(val)
    if (val === "__manual__") return
    const p = proxies.find((x) => x.id === val)
    if (!p) return
    setProxyServer(p.server)
    setProxyUser(p.username || "")
    setProxyPass("")
  }

  const pollStatus = async (sid: string) => {
    try {
      const s = await api<{ status?: string; message?: string; error?: string; account_id?: string }>(
        `/admin/guided-login/status/${encodeURIComponent(sid)}`
      )
      if (!openRef.current) return
      setStatusLine(translateServerMessage(s.message || s.status || "", lang))
      if (s.status === "succeeded") {
        stopPoll()
        setSessionId(null)
        setLoginUrl("")
        setStatusLine("")
        setLabel("")
        toast.success(tr("toast_guided_ok"))
        await onCompleted()
      } else if (s.status === "failed" || s.status === "cancelled") {
        stopPoll()
        setSessionId(null)
        if (s.status === "failed") {
          toast.error(translateServerMessage(s.error || s.message || "Error", lang))
          if (s.account_id) {
            await onCompleted()
          }
        }
      }
    } catch {
      // Ignore transient poll errors
    }
  }

  const handleStart = async (e: React.FormEvent) => {
    e.preventDefault()
    const payload: Record<string, unknown> = {
      label: accountId === "__new__" ? label.trim() : "",
      account_id: accountId === "__new__" ? "" : accountId,
      timeout: 300,
      headless: true,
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
        payload.proxy_pool_id = poolId
      } else {
        const px: { server: string; username: string; password?: string } = {
          server: clean,
          username: proxyUser,
        }
        if (proxyPass) px.password = proxyPass
        payload.proxy = px
      }
      payload.save_proxy = saveProxy
    }

    setStarting(true)
    try {
      const r = await api<{ session_id: string; login_url: string; message?: string }>(
        "/admin/guided-login/start",
        { method: "POST", body: payload }
      )
      if (!openRef.current) return
      const fullUrl = window.location.origin + r.login_url
      setSessionId(r.session_id)
      setLoginUrl(fullUrl)
      setStatusLine(translateServerMessage(r.message || "", lang))
      toast.success(tr("toast_guided_started"))
      if (isDesktopApp()) {
        void openDesktopUrl(fullUrl).then((ok) => {
          if (!ok) window.open(fullUrl, "_blank", "noopener")
        })
      } else {
        window.open(fullUrl, "_blank", "noopener")
      }
      stopPoll()
      pollRef.current = window.setInterval(() => void pollStatus(r.session_id), 2000)
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setStarting(false)
    }
  }

  const handleCancelSession = async () => {
    if (!sessionId) return
    try {
      await api(`/admin/guided-login/cancel/${encodeURIComponent(sessionId)}`, { method: "POST" })
    } catch {
      // Ignore cancel error
    }
    stopPoll()
    setSessionId(null)
    setLoginUrl("")
    setStatusLine(tr("toast_guided_cancelled"))
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl" data-testid="guided-login-dialog">
        <form onSubmit={(e) => void handleStart(e)} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>
              <span>{tr("dlg_guided_title")}</span>
              <InfoHint text={tr("dlg_guided_hint")} />
            </DialogTitle>
          </DialogHeader>

          <div className="grid gap-3.5">
            <div className="grid gap-1.5">
              <Label>{tr("label_target_account")}</Label>
              <Select value={accountId} onValueChange={handleAccountChange} disabled={Boolean(sessionId)}>
                <SelectTrigger className="w-full min-w-0">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__new__">{tr("opt_new_account")}</SelectItem>
                  {accounts.map((a) => (
                    <SelectItem key={a.id} value={a.id}>
                      {a.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {accountId === "__new__" && (
              <div className="grid gap-1.5">
                <Label htmlFor="guided-label">{tr("label_account_label")}</Label>
                <Input
                  id="guided-label"
                  value={label}
                  onChange={(e) => setLabel(e.target.value)}
                  placeholder="muse-01"
                  disabled={Boolean(sessionId)}
                />
              </div>
            )}

            <div className="grid gap-1.5">
              <Label>{tr("label_login_proxy")}</Label>
              <Select
                value={proxyMode}
                onValueChange={(v) => setProxyMode(v as "default" | "account" | "proxy")}
                disabled={Boolean(sessionId)}
              >
                <SelectTrigger className="w-full min-w-0">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">{tr("opt_proxy_default")}</SelectItem>
                  {selectedAccount?.proxy?.server && (
                    <SelectItem value="account">{tr("opt_proxy_account")}</SelectItem>
                  )}
                  <SelectItem value="proxy">{tr("opt_proxy_custom")}</SelectItem>
                </SelectContent>
              </Select>
              {proxyMode === "default" && proxies.length > 0 && (
                <div
                  data-testid="guided-default-proxy-warn"
                  className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
                >
                  <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                  <span>{tr("guided_default_proxy_warn")}</span>
                </div>
              )}
            </div>

            {proxyMode === "account" && selectedAccount?.proxy?.server && (
              <div className="rounded-md border bg-muted/40 px-3 py-1.5 font-mono text-xs text-muted-foreground truncate">
                {selectedAccount.proxy.username
                  ? `${selectedAccount.proxy.username}@${selectedAccount.proxy.server}`
                  : selectedAccount.proxy.server}
              </div>
            )}

            {proxyMode === "proxy" && (
              <div className="grid gap-3 rounded-lg border bg-muted/25 p-3.5">
                {enabledProxies.length > 0 && (
                  <div className="grid gap-1.5">
                    <Label>{tr("label_pool_pick")}</Label>
                    <Select value={poolId} onValueChange={handlePickPool} disabled={Boolean(sessionId)}>
                      <SelectTrigger className="w-full min-w-0 bg-background">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="__manual__">{tr("opt_manual_input")}</SelectItem>
                        {enabledProxies.map((p) => {
                          const bound = p.assigned_accounts?.length ?? 0
                          return (
                            <SelectItem key={p.id} value={p.id}>
                              {`${p.name} (${p.server}) [${bound}/${maxAccountsPerProxy}]`}
                            </SelectItem>
                          )
                        })}
                      </SelectContent>
                    </Select>
                  </div>
                )}

                <div className="grid gap-1.5">
                  <Label htmlFor="guided-proxy-server">{tr("label_proxy_server")}</Label>
                  <Input
                    id="guided-proxy-server"
                    value={proxyServer}
                    onChange={(e) => {
                      setProxyServer(e.target.value)
                      setPoolId("__manual__")
                    }}
                    placeholder="socks5://user:pass@host:1080"
                    className="font-mono text-[13px] bg-background"
                    disabled={Boolean(sessionId)}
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
                    />
                  </div>
                )}

                <label className="flex items-center gap-2 text-xs cursor-pointer">
                  <Checkbox
                    checked={saveProxy}
                    onCheckedChange={(v) => setSaveProxy(v === true)}
                    disabled={Boolean(sessionId)}
                  />
                  <span>{tr("label_save_proxy_after")}</span>
                </label>
              </div>
            )}

            {loginUrl && (
              <div className="grid gap-2.5 rounded-lg border bg-muted/40 p-3.5">
                <Label>{tr("label_login_url")}</Label>
                <div className="flex items-center gap-2">
                  <Input value={loginUrl} readOnly className="min-w-0 flex-1 font-mono text-[13px] h-8.5 bg-background" />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      void copyToClipboard(loginUrl)
                        .then(() => toast.success(tr("toast_copied")))
                        .catch(() => toast.error(tr("toast_copy_fail")))
                    }}
                  >
                    <Copy className="size-3.5" />
                  </Button>
                  <Button type="button" size="sm" asChild>
                    <a href={loginUrl} target="_blank" rel="noopener noreferrer">
                      <ExternalLink className="size-3.5" />
                      {tr("btn_open_screen")}
                    </a>
                  </Button>
                </div>
                {statusLine && <div className="text-[13px] text-muted-foreground">{statusLine}</div>}
              </div>
            )}
          </div>

          <DialogFooter className="pt-1">
            {sessionId && (
              <Button type="button" variant="destructive" size="sm" onClick={() => void handleCancelSession()}>
                {tr("btn_cancel_session")}
              </Button>
            )}
            <Button type="button" variant="outline" size="sm" onClick={() => onOpenChange(false)}>
              {tr("btn_close")}
            </Button>
            {!sessionId && (
              <Button type="submit" size="sm" disabled={starting}>
                {starting && <Loader2 className="size-3.5 animate-spin" />}
                {starting ? tr("btn_starting") : tr("btn_start_guided")}
              </Button>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

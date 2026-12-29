import { useEffect, useMemo, useRef, useState } from "react"
import { ChevronDown, ChevronRight, Loader2 } from "lucide-react"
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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import type { ApiFn } from "@/lib/api"
import { translateServerMessage, type TextKey } from "@/lib/i18n"
import type { Account, Lang, ProxyPoolEntry } from "@/lib/types"
import { getPickablePoolProxies, isProxyEligible } from "@/lib/utils"

interface AccountProxyDialogProps {
  account: Account | null
  proxies: ProxyPoolEntry[]
  maxAccountsPerProxy: number
  lang: Lang
  api: ApiFn
  tr: (key: TextKey, vars?: Record<string, string | number>) => string
  onClose: () => void
  onSaved: () => Promise<void> | void
}

export function AccountProxyDialog({
  account,
  proxies,
  maxAccountsPerProxy,
  lang,
  api,
  tr,
  onClose,
  onSaved,
}: AccountProxyDialogProps) {
  const [mode, setMode] = useState<"default" | "proxy">("default")
  const [poolId, setPoolId] = useState<string>("__manual__")
  const [server, setServer] = useState("")
  const [username, setUsername] = useState("")
  const [password, setPassword] = useState("")
  const [showAuth, setShowAuth] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [testResult, setTestResult] = useState<{ ok: boolean; lines: string[] } | null>(null)

  const accountRef = useRef(account)
  const proxiesRef = useRef(proxies)
  accountRef.current = account
  proxiesRef.current = proxies
  const accountId = account?.id ?? null

  useEffect(() => {
    const acc = accountRef.current
    if (!accountId || !acc) {
      setServer("")
      setUsername("")
      setPassword("")
      setPoolId("__manual__")
      setError("")
      setTestResult(null)
      setShowAuth(false)
      return
    }
    setMode(acc.proxy ? "proxy" : "default")
    setServer(acc.proxy?.server || "")
    setUsername(acc.proxy?.username || "")
    setPassword("")
    setShowAuth(false)
    setError("")
    setTestResult(null)
    const match = acc.proxy?.server
      ? proxiesRef.current.find((p) => isProxyEligible(p) && p.server === acc.proxy?.server)
      : undefined
    setPoolId(match ? match.id : "__manual__")
  }, [accountId])

  const enabledProxies = useMemo(() => proxies.filter(isProxyEligible), [proxies])
  const pickableProxies = useMemo(
    () =>
      getPickablePoolProxies(proxies, maxAccountsPerProxy, {
        currentAccountId: account?.id,
        currentServer: account?.proxy?.server,
      }),
    [proxies, maxAccountsPerProxy, account?.id, account?.proxy?.server]
  )

  useEffect(() => {
    if (busy || poolId === "__manual__") return
    if (pickableProxies.some((p) => p.id === poolId)) return
    setPoolId("__manual__")
  }, [busy, pickableProxies, poolId])

  const handlePickPool = (value: string) => {
    setPoolId(value)
    setError("")
    setTestResult(null)
    if (value === "__manual__") return
    const p = proxies.find((x) => x.id === value)
    if (!p) return
    setServer(p.server)
    setUsername(p.username || "")
    setPassword("")
  }

  const buildProxyPayload = () => {
    const cleanServer = server.trim()
    const poolItem =
      poolId !== "__manual__"
        ? proxies.find((x) => x.id === poolId && x.server === cleanServer)
        : undefined
    if (poolItem && !password) {
      return { proxy_pool_id: poolId }
    }
    const proxy: { server: string; username: string; password?: string } = {
      server: cleanServer,
      username,
    }
    if (password) proxy.password = password
    return { proxy }
  }

  const handleTest = async () => {
    if (!account || busy) return
    if (!server.trim()) {
      setError(tr("label_proxy_server"))
      return
    }
    setBusy(true)
    setError("")
    setTestResult({ ok: true, lines: [tr("proxy_testing")] })
    try {
      const r = await api<{
        ok?: boolean
        proxy_reachable?: boolean | null
        session_ok?: boolean | null
        exit_ip?: string
        workspace_status?: string
        message?: string
      }>(`/admin/accounts/${encodeURIComponent(account.id)}/proxy/test`, {
        method: "POST",
        body: buildProxyPayload(),
      })
      const statusText = (v?: boolean | null) =>
        v === true ? tr("proxy_reachable") : v === false ? tr("proxy_failed") : tr("proxy_unconfirmed")
      const lines = [`Proxy: ${statusText(r.proxy_reachable)}`]
      if (r.exit_ip) lines.push(`IP: ${r.exit_ip}`)
      if ("session_ok" in r) lines.push(`Muse: ${statusText(r.session_ok)}`)
      if (r.workspace_status) lines.push(`Workspace: ${r.workspace_status}`)
      if (r.message) lines.push(translateServerMessage(r.message, lang))
      setTestResult({ ok: Boolean(r.ok), lines })
      await onSaved()
    } catch (err) {
      setTestResult(null)
      setError(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  const handleSave = async (remove: boolean) => {
    if (!account || busy) return
    const bodyObj = !remove && mode === "proxy" ? buildProxyPayload() : { proxy: null }
    setBusy(true)
    setError("")
    setTestResult(null)
    try {
      await api(`/admin/accounts/${encodeURIComponent(account.id)}`, {
        method: "PATCH",
        body: bodyObj,
      })
      toast.success(!remove && mode === "proxy" ? tr("toast_proxy_saved") : tr("toast_proxy_removed"))
      onClose()
      await onSaved()
    } catch (err) {
      setError(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={Boolean(account)} onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <DialogContent className="sm:max-w-2xl" data-testid="proxy-dialog">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            void handleSave(false)
          }}
          className="grid gap-4"
        >
          <DialogHeader>
            <DialogTitle>
              <span className="shrink-0">{tr("dlg_proxy_title")}</span>
              {account && (
                <span
                  className="truncate font-mono text-xs font-normal text-muted-foreground"
                  title={account.label}
                >
                  ({account.label})
                </span>
              )}
              <InfoHint text={tr("dlg_proxy_hint")} />
            </DialogTitle>
          </DialogHeader>

          <div className="grid gap-3.5">
            <div className="grid gap-1.5">
              <Label>{tr("label_conn_mode")}</Label>
              <Select value={mode} onValueChange={(v) => setMode(v as "default" | "proxy")} disabled={busy}>
                <SelectTrigger className="w-full min-w-0" data-testid="proxy-mode-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="default">{tr("opt_proxy_default")}</SelectItem>
                  <SelectItem value="proxy">{tr("opt_proxy_custom")}</SelectItem>
                </SelectContent>
              </Select>
            </div>

            {mode === "proxy" && (
              <>
                {pickableProxies.length > 0 ? (
                  <div className="grid gap-1.5">
                    <Label>{tr("label_pool_pick")}</Label>
                    <Select value={poolId} onValueChange={handlePickPool} disabled={busy}>
                      <SelectTrigger className="w-full min-w-0" data-testid="account-pool-select">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="__manual__">{tr("opt_manual_input")}</SelectItem>
                        {pickableProxies.map((p) => {
                          const bound = p.assigned_accounts?.length ?? 0
                          const ip = p.status?.exit_ip ? `, ${p.status.exit_ip}` : ""
                          return (
                            <SelectItem key={p.id} value={p.id}>
                              {`${p.name} (${p.server}${ip}) [${bound}/${maxAccountsPerProxy}]`}
                            </SelectItem>
                          )
                        })}
                      </SelectContent>
                    </Select>
                  </div>
                ) : enabledProxies.length > 0 ? (
                  <div
                    data-testid="pool-pick-all-full"
                    className="rounded-md border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300"
                  >
                    {tr("pool_pick_all_full", { n: maxAccountsPerProxy })}
                  </div>
                ) : null}

                <div className="grid gap-1.5">
                  <Label htmlFor="acc-proxy-server">{tr("label_proxy_server")}</Label>
                  <Input
                    id="acc-proxy-server"
                    value={server}
                    onChange={(e) => {
                      setServer(e.target.value)
                      setPoolId("__manual__")
                      setError("")
                      setTestResult(null)
                    }}
                    placeholder="socks5://user:password@proxy.example.com:1080"
                    className="font-mono text-[13px]"
                    disabled={busy}
                    required
                    spellCheck={false}
                    autoComplete="off"
                  />
                </div>

                <div>
                  <button
                    type="button"
                    onClick={() => setShowAuth((v) => !v)}
                    className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground cursor-pointer"
                  >
                    {showAuth ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}
                    {tr("label_proxy_auth_more")}
                  </button>
                  {showAuth && (
                    <div className="mt-2 grid grid-cols-1 gap-2.5 sm:grid-cols-2 rounded-lg border bg-muted/30 p-3">
                      <div className="grid gap-1.5">
                        <Label htmlFor="acc-proxy-user">{tr("label_proxy_user")}</Label>
                        <Input
                          id="acc-proxy-user"
                          value={username}
                          onChange={(e) => {
                            setUsername(e.target.value)
                            setPoolId("__manual__")
                          }}
                          disabled={busy}
                          spellCheck={false}
                          autoComplete="off"
                        />
                      </div>
                      <div className="grid gap-1.5">
                        <Label htmlFor="acc-proxy-pass">{tr("label_proxy_pass")}</Label>
                        <Input
                          id="acc-proxy-pass"
                          type="password"
                          value={password}
                          onChange={(e) => {
                            setPassword(e.target.value)
                            setPoolId("__manual__")
                          }}
                          disabled={busy}
                          autoComplete="new-password"
                        />
                      </div>
                    </div>
                  )}
                </div>
              </>
            )}

            {error && (
              <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-3.5 py-2.5 text-[13px] leading-relaxed text-red-500 whitespace-pre-line">
                {error}
              </div>
            )}

            {testResult && (
              <div
                role="status"
                data-testid="proxy-test-result"
                className={`rounded-lg border px-3.5 py-2.5 text-[13px] leading-relaxed whitespace-pre-line font-mono ${
                  testResult.ok
                    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                    : "border-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-400"
                }`}
              >
                {testResult.lines.join("\n")}
              </div>
            )}
          </div>

          <DialogFooter className="gap-2 pt-1 sm:justify-between">
            <div className="flex items-center gap-2">
              {mode === "proxy" && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy || !server.trim()}
                  onClick={() => void handleTest()}
                  data-testid="proxy-test-btn"
                >
                  {busy && <Loader2 className="size-3.5 animate-spin" />}
                  {tr("btn_test_conn")}
                </Button>
              )}
              {account?.proxy && (
                <Button
                  type="button"
                  variant="destructive"
                  size="sm"
                  disabled={busy}
                  onClick={() => void handleSave(true)}
                >
                  {tr("btn_remove_proxy")}
                </Button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onClose}>
                {tr("btn_cancel")}
              </Button>
              <Button type="submit" size="sm" disabled={busy}>
                {tr("btn_save")}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

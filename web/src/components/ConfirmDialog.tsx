import { useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { toast } from "sonner"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"

export interface ConfirmState {
  title: string
  message: string
  confirmLabel: string
  cancelLabel: string
  destructive?: boolean
  secretLabel?: string
  secretPlaceholder?: string
  onConfirm: (secret?: string) => Promise<void> | void
}

export function ConfirmDialog({
  state,
  onClose,
}: {
  state: ConfirmState | null
  onClose: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [secret, setSecret] = useState("")

  useEffect(() => {
    if (state) setSecret("")
  }, [state])

  const needsSecret = Boolean(state?.secretLabel)

  const handleConfirm = async () => {
    if (!state) return
    if (needsSecret && !secret.trim()) return
    setBusy(true)
    try {
      await state.onConfirm(needsSecret ? secret.trim() : undefined)
      onClose()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={Boolean(state)} onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{state?.title}</DialogTitle>
          <DialogDescription className="pt-1 text-sm text-muted-foreground">
            {state?.message}
          </DialogDescription>
        </DialogHeader>
        {needsSecret && (
          <div className="grid gap-1.5">
            <Label htmlFor="confirm-secret-input">{state?.secretLabel}</Label>
            <Input
              id="confirm-secret-input"
              type="password"
              value={secret}
              disabled={busy}
              onChange={(e) => setSecret(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && secret.trim()) {
                  e.preventDefault()
                  void handleConfirm()
                }
              }}
              placeholder={state?.secretPlaceholder}
              autoComplete="current-password"
              autoFocus
            />
          </div>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onClose}>
            {state?.cancelLabel}
          </Button>
          <Button
            type="button"
            variant={state?.destructive ? "destructive" : "default"}
            size="sm"
            disabled={busy || (needsSecret && !secret.trim())}
            onClick={() => void handleConfirm()}
            data-testid="confirm-dialog-submit"
          >
            {busy && <Loader2 className="size-3.5 animate-spin" />}
            {state?.confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export interface TextPromptState {
  title: string
  label: string
  initialValue?: string
  placeholder?: string
  multiline?: boolean
  allowEmpty?: boolean
  submitLabel: string
  cancelLabel: string
  onSubmit: (value: string) => Promise<void> | void
}

export function TextPromptDialog({
  state,
  onClose,
}: {
  state: TextPromptState | null
  onClose: () => void
}) {
  const [value, setValue] = useState("")
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (state) setValue(state.initialValue || "")
  }, [state])

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!state || (!state.allowEmpty && !value.trim())) return
    setBusy(true)
    try {
      await state.onSubmit(value.trim())
      onClose()
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Error")
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={Boolean(state)} onOpenChange={(open) => { if (!open && !busy) onClose() }}>
      <DialogContent className={state?.multiline ? "sm:max-w-lg" : "sm:max-w-md"}>
        <form onSubmit={(e) => void handleSubmit(e)} className="grid gap-4">
          <DialogHeader>
            <DialogTitle>{state?.title}</DialogTitle>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor="prompt-field">{state?.label}</Label>
            {state?.multiline ? (
              <Textarea
                id="prompt-field"
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder={state.placeholder}
                rows={5}
                className="font-mono text-[13px] leading-relaxed"
                autoFocus
              />
            ) : (
              <Input
                id="prompt-field"
                value={value}
                onChange={(e) => setValue(e.target.value)}
                placeholder={state?.placeholder}
                autoFocus
              />
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" size="sm" disabled={busy} onClick={onClose}>
              {state?.cancelLabel}
            </Button>
            <Button type="submit" size="sm" disabled={busy || (!state?.allowEmpty && !value.trim())}>
              {busy && <Loader2 className="size-3.5 animate-spin" />}
              {state?.submitLabel}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

export interface DesktopUpdateInfo {
  available: boolean
  current_version: string
  version?: string | null
  body?: string | null
  date?: string | null
}

export interface DesktopUpdateProgress {
  phase: "downloading" | "installing" | string
  downloaded: number
  total?: number | null
}

interface TauriGlobal {
  core?: {
    invoke: <T = unknown>(cmd: string, args?: Record<string, unknown>) => Promise<T>
  }
  event?: {
    listen: <T = unknown>(
      event: string,
      handler: (ev: { payload: T }) => void
    ) => Promise<() => void>
  }
}

function getTauri(): TauriGlobal | null {
  if (typeof window === "undefined") return null
  const g = (window as unknown as { __TAURI__?: TauriGlobal }).__TAURI__
  return g && g.core?.invoke ? g : null
}

export function isDesktopApp(): boolean {
  return Boolean(getTauri())
}

export async function openDesktopUrl(url: string): Promise<boolean> {
  const tauri = getTauri()
  if (!tauri?.core) return false
  try {
    await tauri.core.invoke("plugin:opener|open_url", { url })
    return true
  } catch {
    return false
  }
}

export async function saveDesktopDownload(
  filename: string,
  blob: Blob
): Promise<string | null> {
  const tauri = getTauri()
  if (!tauri?.core) return null
  try {
    const bytes = Array.from(new Uint8Array(await blob.arrayBuffer()))
    const savedPath = await tauri.core.invoke<string>("desktop_save_download", {
      filename,
      data: bytes,
    })
    return savedPath || null
  } catch {
    return null
  }
}

export async function checkDesktopUpdate(): Promise<DesktopUpdateInfo> {
  const tauri = getTauri()
  if (!tauri?.core) throw new Error("Not running inside Desktop app")
  return tauri.core.invoke<DesktopUpdateInfo>("desktop_check_update")
}

export async function installDesktopUpdate(
  onProgress?: (p: DesktopUpdateProgress) => void
): Promise<void> {
  const tauri = getTauri()
  if (!tauri?.core) throw new Error("Not running inside Desktop app")
  let unlisten: (() => void) | null = null
  if (tauri.event?.listen && onProgress) {
    unlisten = await tauri.event.listen<DesktopUpdateProgress>(
      "desktop-update-progress",
      (ev) => onProgress(ev.payload)
    )
  }
  try {
    await tauri.core.invoke("desktop_install_update")
  } finally {
    if (unlisten) unlisten()
  }
}

export function listenDesktopOpenUpdate(cb: () => void): () => void {
  const tauri = getTauri()
  if (!tauri?.event?.listen) return () => {}
  let unlisten: (() => void) | null = null
  let disposed = false
  void tauri.event.listen("open-update-dialog", () => cb()).then((fn) => {
    if (disposed) fn()
    else unlisten = fn
  })
  return () => {
    disposed = true
    if (unlisten) unlisten()
  }
}

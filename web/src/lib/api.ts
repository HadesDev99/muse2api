import type { Lang } from "./types.ts"
import { translateServerMessage } from "./i18n.ts"

const AUTH_CHECK_PATHS = new Set(["/admin/status", "/admin/accounts", "/admin/apikey"])

const HTTP_STATUS_HINTS: Record<Lang, Record<number, string>> = {
  vi: {
    400: "Tham số không hợp lệ (HTTP 400)",
    403: "Truy cập bị từ chối (HTTP 403)",
    404: "Không tìm thấy endpoint (HTTP 404)",
    405: "Phương thức không được hỗ trợ (HTTP 405)",
    409: "Tài khoản hoặc tác vụ đang bận (HTTP 409)",
    413: "Dữ liệu gửi lên quá lớn (HTTP 413)",
    429: "Quá nhiều yêu cầu (HTTP 429)",
    500: "Lỗi máy chủ nội bộ (HTTP 500)",
    502: "Lỗi cổng kết nối (HTTP 502)",
    503: "Dịch vụ tạm không khả dụng (HTTP 503)",
    504: "Hết thời gian chờ cổng kết nối (HTTP 504)",
  },
  en: {
    400: "Invalid request parameters (HTTP 400)",
    403: "Request forbidden (HTTP 403)",
    404: "Endpoint not found (HTTP 404)",
    405: "Method not allowed (HTTP 405)",
    409: "Account or task is busy (HTTP 409)",
    413: "Payload too large (HTTP 413)",
    429: "Too many requests (HTTP 429)",
    500: "Internal server error (HTTP 500)",
    502: "Bad gateway error (HTTP 502)",
    503: "Service temporarily unavailable (HTTP 503)",
    504: "Gateway timeout (HTTP 504)",
  },
  zh: {
    400: "请求参数有误 (HTTP 400)",
    403: "服务器拒绝了该请求 (HTTP 403)",
    404: "接口不存在 (HTTP 404)",
    405: "服务端不支持该请求方式 (HTTP 405)",
    409: "账号或任务正在使用中 (HTTP 409)",
    413: "提交内容过大 (HTTP 413)",
    429: "请求过于频繁 (HTTP 429)",
    500: "服务端内部错误 (HTTP 500)",
    502: "服务返回网关错误 (HTTP 502)",
    503: "服务暂时不可用 (HTTP 503)",
    504: "网关超时 (HTTP 504)",
  },
}

const AUTH_401_MSG: Record<Lang, string> = {
  vi: "API Key chưa nhập hoặc không đúng",
  en: "API Key is missing or invalid",
  zh: "API Key 未填写或填写错误",
}

const UNKNOWN_NON_JSON: Record<Lang, (status: number) => string> = {
  vi: (s) => `Phản hồi không hợp lệ (HTTP ${s})`,
  en: (s) => `Unparseable response (HTTP ${s})`,
  zh: (s) => `服务返回了无法解析的响应 (HTTP ${s})`,
}

export interface ApiClientDeps {
  getKey: () => string
  getLang: () => Lang
  onAuthChange?: (ok: boolean) => void
  fetchImpl?: typeof fetch
}

export function createApiClient(deps: ApiClientDeps) {
  const doFetch = deps.fetchImpl ?? ((...args: Parameters<typeof fetch>) => fetch(...args))

  return async function api<T = unknown>(
    path: string,
    opts?: {
      method?: string
      body?: unknown
      headers?: Record<string, string>
    }
  ): Promise<T> {
    const requestKey = deps.getKey()
    const lang = deps.getLang()
    const basePath = path.split("?")[0]
    const checksAuth = AUTH_CHECK_PATHS.has(basePath)

    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      ...(opts?.headers || {}),
    }
    if (requestKey) {
      headers.Authorization = `Bearer ${requestKey}`
    }

    const bodyStr =
      opts?.body === undefined
        ? undefined
        : typeof opts.body === "string"
          ? opts.body
          : JSON.stringify(opts.body)

    const res = await doFetch(path, {
      method: opts?.method || "GET",
      headers,
      body: bodyStr,
      credentials: "same-origin",
    })

    const txt = await res.text()
    let data: unknown = null
    try {
      data = txt ? JSON.parse(txt) : null
    } catch {
      data = null
    }

    if (checksAuth && requestKey === deps.getKey()) {
      if (res.status === 401) deps.onAuthChange?.(false)
      else if (res.ok && data !== null) deps.onAuthChange?.(true)
    }

    if (res.status === 401) {
      const authDetail =
        basePath.startsWith("/admin/auth/") &&
        data &&
        typeof data === "object" &&
        typeof (data as Record<string, unknown>).detail === "string"
          ? String((data as Record<string, unknown>).detail)
          : ""
      throw new Error(authDetail ? translateServerMessage(authDetail, lang) : AUTH_401_MSG[lang])
    }

    if (!res.ok) {
      let msg = ""
      if (data && typeof data === "object") {
        const obj = data as Record<string, unknown>
        if (typeof obj.detail === "string") {
          msg = obj.detail
        } else if (Array.isArray(obj.detail)) {
          msg = obj.detail
            .map((e) =>
              e && typeof e === "object" && "msg" in e ? String((e as { msg?: unknown }).msg) : "Invalid value"
            )
            .join("; ")
        } else if (typeof obj.message === "string") {
          msg = obj.message
        } else if (obj.error) {
          if (typeof obj.error === "string") msg = obj.error
          else if (typeof obj.error === "object" && "message" in obj.error) {
            msg = String((obj.error as { message?: unknown }).message)
          } else {
            msg = JSON.stringify(obj.error)
          }
        }
      }

      if (!msg && txt) {
        msg = HTTP_STATUS_HINTS[lang][res.status] || UNKNOWN_NON_JSON[lang](res.status)
      }

      throw new Error(translateServerMessage(msg || `HTTP ${res.status}`, lang))
    }

    return data as T
  }
}

export type ApiFn = ReturnType<typeof createApiClient>

// The only place the frontend talks HTTP. Components call these typed
// functions; they never build URLs or parse error bodies themselves.

import type {
  DramaDetail,
  DramaFilters,
  DramaListResponse,
  ErrorInfo,
  HealthResponse,
  MetaResponse,
} from './types'
import { recordFailedRequest } from '../report/capture'

// Relative by default: the Vite dev/preview proxy (vite.config.ts) or a
// same-origin deployment forwards /api to FastAPI. VITE_API_BASE_URL is
// only for pointing a dev build straight at another origin, which then
// needs that origin in the API's BAIHE_API_CORS_ORIGINS.
const BASE = (import.meta.env?.VITE_API_BASE_URL ?? '').replace(/\/$/, '')

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details?: unknown
  // The HTTP method of the failed request: a failed read and a failed write
  // need different wording, so describeError() asks for it.
  readonly method?: string

  constructor(status: number, info: ErrorInfo, method?: string) {
    super(info.message)
    this.name = 'ApiError'
    this.status = status
    this.code = info.code
    this.details = info.details
    this.method = method?.toUpperCase()
  }
}

/** True for an ApiError carrying one of `statuses`; narrows to ApiError. */
export function hasStatus(e: unknown, ...statuses: number[]): e is ApiError {
  return e instanceof ApiError && statuses.includes(e.status)
}

export type Fetch = typeof fetch

// ---- CSRF (auth on) ----
// With sign-in on, the server sets a readable CSRF cookie next to the
// HttpOnly session cookie: `__Host-baihe_csrf` over https, `baihe_csrf` in
// plain-http dev. Every mutating request echoes it back as X-CSRF-Token
// (double submit; the server also checks it against the session). With
// auth off there is no cookie and no header.
const CSRF_COOKIES = ['__Host-baihe_csrf', 'baihe_csrf']
const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function readCsrfToken(
  cookies: string = typeof document === 'undefined' ? '' : (document.cookie ?? ''),
): string | null {
  const jar = new Map<string, string>()
  for (const part of cookies.split(';')) {
    const eq = part.indexOf('=')
    if (eq < 0) continue
    const name = part.slice(0, eq).trim()
    if (!jar.has(name)) jar.set(name, part.slice(eq + 1).trim())
  }
  for (const name of CSRF_COOKIES) {
    const raw = jar.get(name)
    if (!raw) continue
    try {
      return decodeURIComponent(raw)
    } catch {
      return raw
    }
  }
  return null
}

/** `{ 'X-CSRF-Token': token }` when a CSRF cookie is present, else `{}`. */
export function csrfHeader(): Record<string, string> {
  const token = readCsrfToken()
  return token ? { 'X-CSRF-Token': token } : {}
}

export function isMutating(method: string | undefined): boolean {
  return MUTATING.has((method ?? 'GET').toUpperCase())
}

// ---- 401: signed out ----
// Any 401 means the session is gone (expired, revoked, or signed out in
// another tab). hooks/useSession.ts subscribes and swaps in the Login page.
const unauthorizedListeners = new Set<() => void>()

export function onUnauthorized(listener: () => void): () => void {
  unauthorizedListeners.add(listener)
  return () => unauthorizedListeners.delete(listener)
}

function withCsrf(init: RequestInit): RequestInit {
  if (!isMutating(init.method)) return init
  const extra = csrfHeader()
  if (!extra['X-CSRF-Token']) return init
  return { ...init, headers: { ...(init.headers as Record<string, string> | undefined), ...extra } }
}

// Long enough for the slowest synchronous API call. It only exists so a hung
// server ends in a message instead of a "Saving..." that never stops.
const REQUEST_TIMEOUT_MS = 120_000

function timeoutError(method: string): ApiError {
  return new ApiError(0, { code: 'timeout', message: 'The Baihe API did not answer in time.' }, method)
}

// A request that got no (whole) answer. An AbortError is the caller cancelling, e.g. a superseded
// pan/zoom request: not a failure worth a report slot.
function unreachable(method: string, path: string, cause: unknown): ApiError {
  if ((cause as { name?: string } | null)?.name !== 'AbortError') {
    recordFailedRequest(method, path, 0, 'network_error')
  }
  return new ApiError(
    0,
    { code: 'network_error', message: 'Could not reach the Baihe API. Is it running?' },
    method,
  )
}

// Every request goes through here: the CSRF header on mutations, one
// network-error shape, a timeout, and the 401 -> signed-out notification.
async function send(path: string, init: RequestInit, fetchImpl: Fetch): Promise<Response> {
  const [resp, done] = await sendTimed(path, init, fetchImpl)
  done()
  return resp
}

// The timeout keeps running until done() so a body that stalls after the headers also ends;
// timedOut() says whether it was this timer, not the caller, that aborted.
async function sendTimed(
  path: string,
  init: RequestInit,
  fetchImpl: Fetch,
): Promise<[Response, () => void, () => boolean]> {
  const method = init.method ?? 'GET'
  // A caller that brings its own signal (withSignal) owns cancellation.
  const own = init.signal ? null : new AbortController()
  let timedOut = false
  const timer = own
    ? setTimeout(() => {
        timedOut = true
        own.abort()
      }, REQUEST_TIMEOUT_MS)
    : null
  let resp: Response
  try {
    resp = await fetchImpl(`${BASE}${path}`, withCsrf(own ? { ...init, signal: own.signal } : init))
  } catch (e) {
    if (timer) clearTimeout(timer)
    if (timedOut) {
      recordFailedRequest(method, path, 0, 'timeout')
      throw timeoutError(method)
    }
    throw unreachable(method, path, e)
  }
  if (resp.status === 401) unauthorizedListeners.forEach((l) => l())
  return [resp, () => timer && clearTimeout(timer), () => timedOut]
}

// Records the failure for "Report a problem" (method, path without query,
// status and code only: never bodies or headers) and returns the error.
function failure(method: string | undefined, path: string, status: number, body: unknown): ApiError {
  const info = (body as { error?: ErrorInfo } | null)?.error
  // Peaks answers 429 while a decode is running and the waveform retries on its
  // own; recording each would push real failures out of the bounded buffer.
  if (!(status === 429 && path.includes('/peaks'))) {
    recordFailedRequest(method ?? 'GET', path, status, info?.code ?? 'internal_error')
  }
  return new ApiError(
    status,
    info ?? { code: 'internal_error', message: `Request failed (${status}).` },
    method ?? 'GET',
  )
}

async function request<T>(path: string, init: RequestInit, fetchImpl: Fetch): Promise<T> {
  const [resp, done, timedOut] = await sendTimed(path, init, fetchImpl)
  let text = ''
  try {
    text = await resp.text()
  } catch (e) {
    // A 2xx whose body did not arrive whole is a failure, never an empty success.
    // An error status still says what went wrong without its body.
    if (resp.ok) {
      const method = init.method ?? 'GET'
      if (timedOut()) {
        recordFailedRequest(method, path, 0, 'timeout')
        throw timeoutError(method)
      }
      throw unreachable(method, path, e)
    }
  } finally {
    done()
  }
  let body: unknown = null
  let unreadable = false
  if (text.trim() !== '') {
    try {
      body = JSON.parse(text)
    } catch {
      unreadable = true // e.g. a proxy's own error page
    }
  }
  if (!resp.ok) throw failure(init.method, path, resp.status, body)
  // A 2xx the app can't read would otherwise look like an empty success.
  if (unreadable) {
    throw failure(init.method, path, resp.status, {
      error: { code: 'bad_response', message: 'The Baihe API answered with something unreadable.' },
    })
  }
  return body as T
}

/**
 * For text/binary responses (subtitle text, an EPUB blob): same CSRF,
 * X-Baihe-Local on mutations, 401 and error handling as the JSON helpers,
 * but the caller reads the body. Errors (which are JSON) become ApiError.
 */
export async function fetchBody<T>(
  path: string,
  init: RequestInit,
  read: (r: Response) => Promise<T>,
  fetchImpl: Fetch = fetch,
): Promise<T> {
  const headers = isMutating(init.method)
    ? { ...(init.headers as Record<string, string> | undefined), ...LOCAL_HEADER }
    : init.headers
  const resp = await send(path, { ...init, headers }, fetchImpl)
  if (!resp.ok) {
    let body: unknown = null
    try {
      body = await resp.json()
    } catch {
      // not JSON
    }
    throw failure(init.method, path, resp.status, body)
  }
  return read(resp)
}

const JSON_ACCEPT = { Accept: 'application/json' }

// A fetch that the browser finishes even if the page is left meanwhile (a progress save sent as the reader closes).
export const keepaliveFetch: Fetch = (input, init) => fetch(input, { ...init, keepalive: true })

// A POST that nobody waits for and nothing reports on: no failure record for "Report a problem", no
// sign-in prompt on a 401, errors swallowed. For the feature-use counter, which must never be noticed.
export function postQuiet(path: string, body: unknown): void {
  try {
    const init = withCsrf({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      keepalive: true,
    })
    fetch(path, init).catch(() => undefined)
  } catch {
    // never throws into the page
  }
}

// A fetch that aborts with `signal`, for api functions that take a Fetch.
export function withSignal(signal: AbortSignal, fetchImpl: Fetch = fetch): Fetch {
  return (input, init) => fetchImpl(input, { ...init, signal })
}

// A fetch that gives up after `ms`, for a read that must end in a message sooner than the default timeout.
export function withTimeout(ms: number, fetchImpl: Fetch = fetch): Fetch {
  return (input, init) => {
    const ctl = new AbortController()
    const timer = setTimeout(() => ctl.abort(), ms)
    return fetchImpl(input, { ...init, signal: ctl.signal }).finally(() => clearTimeout(timer))
  }
}

// HEAD status of a full API URL (no body read; a 401 here is reported, not
// treated as signed out). A network failure or a timeout throws.
export const headStatus = (url: string, fetchImpl: Fetch = fetch) => statusOf(url, 'HEAD', fetchImpl)

/** Like headStatus, for a route with no HEAD. The body is read through, so the browser can keep it for the same address. */
export const getStatus = (url: string, fetchImpl: Fetch = fetch) => statusOf(url, 'GET', fetchImpl)

async function statusOf(url: string, method: 'GET' | 'HEAD', fetchImpl: Fetch): Promise<number> {
  const ctl = new AbortController()
  const timer = setTimeout(() => ctl.abort(), REQUEST_TIMEOUT_MS)
  try {
    const res = await fetchImpl(url, { method, signal: ctl.signal })
    if (method === 'GET') await res.arrayBuffer()
    return res.status
  } finally {
    clearTimeout(timer)
  }
}

export function getJson<T>(path: string, fetchImpl: Fetch = fetch): Promise<T> {
  return request<T>(path, { headers: JSON_ACCEPT }, fetchImpl)
}

export function postJson<T>(path: string, body?: unknown, fetchImpl: Fetch = fetch): Promise<T> {
  return request<T>(
    path,
    {
      method: 'POST',
      headers:
        body === undefined
          ? { ...JSON_ACCEPT, ...LOCAL_HEADER }
          : { ...JSON_ACCEPT, ...LOCAL_HEADER, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    },
    fetchImpl,
  )
}

export function patchJson<T>(path: string, body: unknown, fetchImpl: Fetch = fetch): Promise<T> {
  return request<T>(
    path,
    { method: 'PATCH', headers: { ...JSON_ACCEPT, ...LOCAL_HEADER, 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
    fetchImpl,
  )
}

export function putJson<T>(path: string, body: unknown, fetchImpl: Fetch = fetch): Promise<T> {
  return request<T>(
    path,
    { method: 'PUT', headers: { ...JSON_ACCEPT, ...LOCAL_HEADER, 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
    fetchImpl,
  )
}

export function deleteJson<T>(path: string, fetchImpl: Fetch = fetch): Promise<T> {
  return request<T>(path, { method: 'DELETE', headers: { ...JSON_ACCEPT, ...LOCAL_HEADER } }, fetchImpl)
}

// Sent on every mutating request (plus X-CSRF-Token when signed in, see
// withCsrf above). With auth off the server refuses a
// POST/PUT/PATCH that is neither JSON nor carries this header (bodyless
// POSTs and multipart are CORS "simple" requests); the custom header forces
// a preflight, which stops a page on another local port from posting.
export const LOCAL_HEADER = { 'X-Baihe-Local': '1' }

// Multipart upload. No Content-Type header: the browser sets it with the boundary.
// No request timeout either: from away from the PC a large file can still be
// sending long after it, so the signal is one that never aborts.
export function postMultipart<T>(
  path: string,
  form: FormData,
  fetchImpl: Fetch = fetch,
): Promise<T> {
  return request<T>(
    path,
    { method: 'POST', headers: { ...JSON_ACCEPT, ...LOCAL_HEADER }, body: form, signal: new AbortController().signal },
    fetchImpl,
  )
}

// A Fetch that sends through XMLHttpRequest, because fetch cannot report how much of
// an upload has left the browser. It answers with a Response, so the error handling,
// CSRF header and sign-out check in `send` apply unchanged.
export function uploadProgressFetch(onProgress: (sent: number, total: number) => void): Fetch {
  return (input, init) => new Promise<Response>((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open(init?.method ?? 'POST', String(input))
    for (const [k, v] of Object.entries((init?.headers ?? {}) as Record<string, string>)) xhr.setRequestHeader(k, v)
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded, e.total)
    }
    xhr.onload = () => resolve(new Response(xhr.responseText, { status: xhr.status }))
    xhr.onerror = () => reject(new TypeError('network error'))
    xhr.onabort = () => reject(new DOMException('Aborted', 'AbortError'))
    init?.signal?.addEventListener('abort', () => xhr.abort())
    xhr.send(init?.body as XMLHttpRequestBodyInit | null)
  })
}

// The full URL for an API path ("/api/..."), for links and for the few
// callers that fetch non-JSON bodies themselves.
export function apiUrl(path: string): string {
  return `${BASE}${path}`
}

// A plain link for the browser to download (Content-Disposition: attachment);
// nothing is fetched or buffered in JS.
export function artifactUrl(dramaId: number, kind: string): string {
  return apiUrl(`/api/artifacts/dramas/${dramaId}/${encodeURIComponent(kind)}`)
}

/** `?a=1&b=2`, or '' when no parameter is set. */
export function queryOf(params: URLSearchParams): string {
  const qs = params.toString()
  return qs ? `?${qs}` : ''
}

export function buildDramaQuery(filters: DramaFilters = {}): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (Array.isArray(value)) value.forEach((v) => v && params.append(key, v))
    else if (value) params.set(key, value)
  }
  return queryOf(params)
}

export const api = {
  health: (f?: Fetch) => getJson<HealthResponse>('/api/health', f),
  meta: (f?: Fetch) => getJson<MetaResponse>('/api/meta', f),
  listDramas: (filters?: DramaFilters, f?: Fetch) =>
    getJson<DramaListResponse>(`/api/library/dramas${buildDramaQuery(filters)}`, f),
  getDrama: (id: number, f?: Fetch) => getJson<DramaDetail>(`/api/library/dramas/${id}`, f),
}

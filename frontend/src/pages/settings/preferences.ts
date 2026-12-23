/*
 * Pure helpers for Settings > preferences (inventory G05, G06 URLs, G08,
 * G09, G13, G14, G15). The server re-validates everything; these only give
 * an early, plain message and build a patch of the changed fields.
 */
import type { EndpointName, OcrBackendStatus, PreferenceKey, SettingsPreferences } from '../../types/settings'

// The one note under every key, address or token: where it goes, and that it stays hidden.
export const SAVED_ON_PC_NOTE = 'Saved on the Baihe PC and never shown again.'

export const ENDPOINTS: { name: EndpointName; label: string; placeholder: string; help: string }[] = [
  {
    name: 'ollama_url',
    label: 'Ollama URL',
    placeholder: 'http://127.0.0.1:11434',
    help: 'Where Ollama runs. Blank uses its default on this PC.',
  },
]

export const OCR_LABELS: Record<string, string> = {
  auto: 'Auto (by source language)',
  manga_ocr: 'manga_ocr (Japanese)',
  manga_ocr_ar: 'Manga OCR AR (Japanese, experimental, personal use only)',
  paddle: 'PaddleOCR (Chinese, Korean)',
  paddle_vl_manga: 'PaddleOCR-VL for manga (Japanese)',
  paddle_vl_18: 'PaddleOCR-VL 1.8 manga (slow; best for Korean)',
  rapidocr: 'RapidOCR (Chinese, Japanese, Korean)',
  tesseract: 'Tesseract',
}

/** Backend -> why it cannot run here; backends that can run are left out. */
export function ocrChoiceReasons(status: Record<string, OcrBackendStatus> | undefined): Record<string, string> {
  const out: Record<string, string> = {}
  for (const [backend, s] of Object.entries(status ?? {})) if (!s.installed && s.reason) out[backend] = s.reason
  return out
}

/** Packages Diagnostics can pip-install to fix a backend; the Tesseract program is not one. */
export function ocrInstallPackages(status: Record<string, OcrBackendStatus> | undefined): string[] {
  const packages = Object.values(status ?? {}).filter((s) => !s.installed && s.package && s.package !== 'tesseract')
  return [...new Set(packages.map((s) => s.package as string))]
}

/** The fields of `draft` whose value differs from `saved`. */
export function changedPreferences(
  saved: SettingsPreferences,
  draft: Partial<SettingsPreferences>,
): Partial<SettingsPreferences> {
  const out: Partial<SettingsPreferences> = {}
  for (const key of Object.keys(draft) as PreferenceKey[]) {
    if (draft[key] !== saved[key]) (out as Record<string, unknown>)[key] = draft[key]
  }
  return out
}

export type Parsed<T> = { ok: true; value: T } | { ok: false; error: string }

const MAX_PATH = 1024

/** A file or folder path on the Baihe PC: one line, not too long. */
export function checkPath(raw: string): string | null {
  if (raw.length > MAX_PATH) return 'That path is too long.'
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f]/.test(raw)) return 'The path contains characters that are not allowed.'
  return null
}

/** Mirrors settings_service.validate_endpoint_url: returns an error or null. */
export function checkEndpointUrl(raw: string): string | null {
  const typed = raw.trim()
  if (!typed) return 'Enter a URL, or use Clear.'
  // The server adds http:// to a bare host:port (normalize_ollama_url).
  const t = /^[^/:@\s]+:\d+(\/|$)/.test(typed) ? `http://${typed}` : typed
  if (t.length > 300) return 'The URL is too long.'
  // eslint-disable-next-line no-control-regex
  if (/[\s\u0000-\u001f\u007f"'\\]/.test(t)) return 'The URL contains characters that are not allowed.'
  let u: URL
  try {
    u = new URL(t)
  } catch {
    return 'The URL is not valid.'
  }
  if ((u.protocol !== 'http:' && u.protocol !== 'https:') || !u.hostname)
    return 'The URL must start with http:// or https:// and name a host.'
  if (u.username || u.password || t.includes('@')) return 'The URL must not contain a user name or password.'
  if (t.includes('?') || t.includes('#')) return 'The URL must not contain a query or fragment.'
  return null
}

export function capSummary(saved: number | null, envCap: number): string {
  if (saved === null) return envCap > 0 ? `$${envCap.toFixed(2)} (from .env)` : 'no cap'
  return saved > 0 ? `$${saved.toFixed(2)} a month` : 'no cap'
}

export function cookiesSummary(browser: string | null, file: string): string {
  if (file) return 'cookies.txt file'
  if (browser) return `from ${browser}`
  return 'none'
}

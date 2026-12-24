import { describe, expect, it } from 'vitest'

import type { SettingsPreferences } from '../../types/settings'
import {
  capSummary,
  changedPreferences,
  checkEndpointUrl,
  checkPath,
  cookiesSummary,
  ocrChoiceReasons,
  ocrInstallPackages,
} from './preferences'

const saved: SettingsPreferences = {
  default_engine: 'claude',
  default_locale: 'en-US',
  default_style_note: '',
  scene_aware_batches: true, blocked_phrases: "", comic_glossary_custom: "",
  scanlate_chapter_brief: true,
  scanlate_page_image: true,
  scanlate_cast_pictures: true,
  scanlate_sfx_gloss: true,
  quick_read_cover_pages: "",
  scanlate_match_text_color: false,
  scanlate_rect_layout: false,
  scanlate_hisam_erase: true,
  scanlate_ja_reader: 'auto',
  scanlate_detector: 'auto',
  episode_brief: true,
  stream_plain_prompt: true,
  ollama_cloud_default: false,
  translate_reply_guard: 'auto',
  novel_parallel_chapters: 3,
  claude_reasoning: 'default',
  openai_reasoning: 'default',
  openai_compatible_model: '',
  translate_alignment_check: true,
  episode_summary_engine: 'claude',
  narration_pace: 0.9,
  max_upload_mb: 20480,
  member_upload_mb: 1024,
  monthly_cap_usd: null,
  spend_warning_usd: 20,
  confirm_paid_run_usd: 0,
  ollama_num_ctx_override: 0,
  keep_free_vram_gb: 0,
  keep_free_ram_gb: 0,
  gpu_guard: true,
  second_hearing: false,
  gpu_guard_temp_c: 85,
  gpu_guard_stop_minutes: 2,
  whisper_model_path: '',
  ocr_backend: 'auto',
  speaker_model: 'pyannote',
  tesseract_cmd: '',
  cookies_browser: null,
  cookies_file: '',
  lncrawl_cmd: '',
  whisper_model_path_configured: false,
  tesseract_cmd_configured: false,
  cookies_file_configured: false,
  lncrawl_cmd_configured: false,
}

describe('settings preferences', () => {
  it('builds a patch of only the changed fields', () => {
    expect(changedPreferences(saved, { default_engine: 'claude', default_locale: 'en-GB' })).toEqual({
      default_locale: 'en-GB',
    })
    expect(changedPreferences(saved, { monthly_cap_usd: null, cookies_browser: null })).toEqual({})
    expect(changedPreferences(saved, { monthly_cap_usd: 0 })).toEqual({ monthly_cap_usd: 0 })
  })

  it('checks paths for control characters and length', () => {
    expect(checkPath('C:\\Program Files\\Tesseract-OCR\\tesseract.exe')).toBeNull()
    expect(checkPath('a\nb')).toMatch(/not allowed/)
    expect(checkPath('x'.repeat(1025))).toMatch(/too long/)
  })

  it('checks endpoint URLs like the server does', () => {
    expect(checkEndpointUrl('http://127.0.0.1:11434')).toBeNull()
    expect(checkEndpointUrl('https://lt.example.com/api')).toBeNull()
    expect(checkEndpointUrl('localhost:11434')).toBeNull()
    expect(checkEndpointUrl('me:pw@h:11434')).not.toBeNull()
    expect(checkEndpointUrl('192.168.1.5:11434/')).toBeNull()
    expect(checkEndpointUrl('')).toMatch(/Enter a URL/)
    expect(checkEndpointUrl('ftp://h')).toMatch(/http/)
    expect(checkEndpointUrl('http://me:pw@h')).toMatch(/user name/)
    expect(checkEndpointUrl('http://h/?key=1')).toMatch(/query/)
    expect(checkEndpointUrl('http://h a')).toMatch(/not allowed/)
    expect(checkEndpointUrl('nonsense')).toMatch(/not valid|http/)
  })

  it('summarises the cap and cookies', () => {
    expect(capSummary(null, 0)).toBe('no cap')
    expect(capSummary(null, 20)).toBe('$20.00 (from .env)')
    expect(capSummary(5, 20)).toBe('$5.00 a month')
    expect(capSummary(0, 20)).toBe('no cap')
    expect(cookiesSummary(null, '')).toBe('none')
    expect(cookiesSummary('firefox', '')).toBe('from firefox')
    expect(cookiesSummary('firefox', '/c.txt')).toBe('cookies.txt file')
  })
})

describe('OCR backend availability', () => {
  const status = {
    tesseract: { installed: true, reason: null, package: null },
    manga_ocr: { installed: false, reason: 'The manga_ocr OCR backend needs manga-ocr. Install it in Diagnostics.', package: 'manga-ocr' },
    paddle: { installed: false, reason: 'needs paddlepaddle', package: 'paddlepaddle' },
    paddle_vl_manga: { installed: false, reason: 'needs transformers', package: 'transformers' },
  }

  it('gives a reason only for the backends that cannot run', () => {
    expect(Object.keys(ocrChoiceReasons(status)).sort()).toEqual(['manga_ocr', 'paddle', 'paddle_vl_manga'])
    expect(ocrChoiceReasons(status).paddle).toBe('needs paddlepaddle')
  })

  it('has no reasons before the server answers', () => {
    expect(ocrChoiceReasons(undefined)).toEqual({})
  })

  it('offers pip install only for packages, not for the Tesseract program', () => {
    const withProgram = { ...status, tesseract: { installed: false, reason: 'no program', package: 'tesseract' } }
    expect(ocrInstallPackages(withProgram)).toEqual(['manga-ocr', 'paddlepaddle', 'transformers'])
  })
})

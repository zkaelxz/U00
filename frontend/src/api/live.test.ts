import { describe, expect, it, vi } from 'vitest'

import {
  extendLabel, chosenForYou, DEFAULT_FORM, DEFAULT_OPTIONS, FAST_CAPTIONS, BALANCED_CAPTIONS, captionPresetModel, applyCaptionPreset, checkOllama, LIVE_FORBIDDEN, LIVE_DEFAULT_MODEL, THINKING_SWITCH_ENGINES, pickEngine, advancedSummary, buildStartBody, whisperLanguageProblem, glossaryChoices, glossaryIds, glossaryValue, hasPending, mergeCues, readFrom, checkLiveUrl, resolveModel,
  LIVE_CLOUD_MODEL, LIVE_FORM_FALLBACK, SPEND_LIMIT_RANGE, liveEngineView, chatReadFrom, mergeChat, formDefaults, languageWhisperDefault, getLiveOptions, describeLiveError, feedCues, fmtTs, getLive, isActive, lagLine, ownRunningLive, pickSession, spendLine, startLive, statusLine, statusTone, stopLive, fixLiveName, WHISPER_SIZES, joinedNote, startFailureText,
} from './live'
import { ApiError } from './client'

import type { LiveCue } from '../types/live'

const cue = (n: number, translation: LiveCue['translation'] = 'done'): LiveCue => ({
  id: n, start: n, end: n + 1, text: `t${n}`, translated: translation === 'done' ? `e${n}` : '', translation,
})
const SID = `live_${'a'.repeat(32)}`

describe('checkLiveUrl', () => {
  it('explains what is missing or wrong', () => {
    expect(checkLiveUrl('  ')).toMatch(/Still needed/)
    expect(checkLiveUrl('youtube.com/x')).toMatch(/https:/)
    expect(checkLiveUrl('ftp://x.test/a')).toMatch(/http/)
    expect(checkLiveUrl(`https://x.test/${'a'.repeat(2000)}`)).toMatch(/too long/)
    expect(checkLiveUrl(' https://www.youtube.com/watch?v=abc ')).toBeNull()
  })
})

describe('auto language', () => {
  it('sends auto with only the languages ticked, in the server order', () => {
    const body = buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test/live', source_language: 'auto', auto_languages: ['ko', 'ja'] })
    expect(body.source_language).toBe('auto')
    expect(body.auto_languages).toEqual(['ja', 'ko'])
  })
  it('leaves the list out when fewer than two are ticked, so the server listens for all', () => {
    const body = buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test/live', source_language: 'auto', auto_languages: ['ja'] })
    expect(body.auto_languages).toBeUndefined()
  })
  it('sends no list for a fixed language', () => {
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test/live', auto_languages: ['ja', 'ko'] }).auto_languages).toBeUndefined()
  })
})

describe('buildStartBody', () => {
  it('trims the link and sends defaults', () => {
    expect(buildStartBody({ ...DEFAULT_FORM, url: ' https://a.test/live ', engine: 'deepseek' })).toEqual({
      url: 'https://a.test/live', source_language: 'zh', whisper_size: 'small', segment_seconds: 10,
      overlap_seconds: 3, engine: 'deepseek', model: null, max_minutes: 60, spend_limit_usd: 2, use_gpu: false, reply_without_thinking: true,
    })
  })

  it('sends the session spend limit within its range', () => {
    const body = (v: number) => buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', spend_limit_usd: v }).spend_limit_usd
    expect(body(5)).toBe(5)
    expect(body(0)).toBe(SPEND_LIMIT_RANGE[0])
    expect(body(1e6)).toBe(SPEND_LIMIT_RANGE[1])
    expect(body(Number.NaN)).toBe(2)
  })

  it('asks for the delayed player only when it is on', () => {
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', delayed_player: true })).toMatchObject({ delayed_player: true, player_height: 480 })
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' })).not.toHaveProperty('delayed_player')
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' })).not.toHaveProperty('player_height')
  })

  it('asks for the chat only when it is on', () => {
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', read_chat: true })).toMatchObject({ read_chat: true })
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' })).not.toHaveProperty('read_chat')
  })

  it('sends the chosen picture size and falls back to 480 for one that is not offered', () => {
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', delayed_player: true, player_height: 1080 }).player_height).toBe(1080)
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', delayed_player: true, player_height: 999 }).player_height).toBe(480)
  })

  it('sends a chosen title and leaves the key out when none is chosen', () => {
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', glossary_drama_id: 7 }).glossary_drama_id).toBe(7)
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' })).not.toHaveProperty('glossary_drama_id')
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', glossary_drama_id: 0 })).not.toHaveProperty('glossary_drama_id')
  })

  it('sends a series instead of a title, never both', () => {
    const body = buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', series_id: 3, glossary_drama_id: 7 })
    expect(body.series_id).toBe(3)
    expect(body).not.toHaveProperty('glossary_drama_id')
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' })).not.toHaveProperty('series_id')
  })

  it('lists series first, then titles under their series, then titles with no series', () => {
    const opts = glossaryChoices(
      [{ id: 3, name: 'Moon' }],
      [{ id: 7, name: 'Letters', series_id: null }, { id: 8, name: 'Two', series_id: 3 }, { id: 9, name: 'Lost', series_id: 99 }],
    )
    expect(opts.map((o) => [o.value, o.label])).toEqual([
      ['s:3', 'Series: Moon'],
      ['t:8', 'Two (in Moon)'],
      ['t:9', 'Lost (in a series)'],
      ['t:7', "Letters (No series: only this title's packs)"],
    ])
  })

  it('resolves a remembered choice, an old title-only one included, and drops a gone one', () => {
    const opts = glossaryChoices([{ id: 3, name: 'Moon' }], [{ id: 7, name: 'Letters', series_id: null }])
    expect(glossaryValue({ glossary_drama_id: 7, series_id: null }, opts)).toBe('t:7')
    expect(glossaryValue({ glossary_drama_id: null, series_id: 3 }, opts)).toBe('s:3')
    expect(glossaryValue({ glossary_drama_id: 99, series_id: null }, opts)).toBe('')
    expect(glossaryIds('s:3')).toEqual({ glossary_drama_id: null, series_id: 3 })
    expect(glossaryIds('t:7')).toEqual({ glossary_drama_id: 7, series_id: null })
    expect(glossaryIds('')).toEqual({ glossary_drama_id: null, series_id: null })
  })

  it('clamps numbers, caps overlap at half the chunk and drops unknown choices', () => {
    const b = buildStartBody({
      ...DEFAULT_FORM, url: 'https://a.test', segment_seconds: 2, overlap_seconds: 8, max_minutes: 9999,
      source_language: 'xx', whisper_size: 'huge', engine: '', use_gpu: true,
    })
    expect(b).toMatchObject({ segment_seconds: 3, overlap_seconds: 1.5, max_minutes: 240, source_language: 'zh', whisper_size: 'small', engine: null, use_gpu: true })
  })

  it('Fast captions is a short chunk that still goes out as chosen, and DEFAULT_FORM itself is unchanged', () => {
    expect(DEFAULT_FORM).toMatchObject({ segment_seconds: 10, overlap_seconds: 3, whisper_size: 'small', reply_without_thinking: true })
    const b = buildStartBody({ ...DEFAULT_FORM, ...FAST_CAPTIONS, url: 'https://a.test' })
    expect(b).toMatchObject({ segment_seconds: 4, overlap_seconds: 1, whisper_size: 'small', reply_without_thinking: true })
  })

  it('Balanced captions asks for large-v3 with 8 s chunks and leaves the defaults alone', () => {
    const b = buildStartBody({ ...DEFAULT_FORM, ...BALANCED_CAPTIONS, url: 'https://a.test' })
    expect(b).toMatchObject({ segment_seconds: 8, overlap_seconds: 3, whisper_size: 'large-v3', reply_without_thinking: true })
    expect(WHISPER_SIZES).toContain('large-v3')
    expect(DEFAULT_FORM.whisper_size).toBe('small')
  })

  it('falls back to defaults for blank (NaN or null) numbers, except the time limit, where blank means none', () => {
    const b = buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', segment_seconds: NaN, overlap_seconds: null as unknown as number, max_minutes: NaN })
    expect(b).toMatchObject({ segment_seconds: 10, overlap_seconds: 3, max_minutes: null })
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', max_minutes: null }).max_minutes).toBeNull()
  })
})

describe('cues', () => {
  it('merges by id and keeps only the newest', () => {
    const prev = [cue(1), cue(2)]
    expect(mergeCues(prev, [])).toBe(prev)
    expect(mergeCues(prev, [cue(3), cue(4)], 3).map((c) => c.id)).toEqual([2, 3, 4])
  })

  it('fills a transcript in place when its translation arrives', () => {
    const merged = mergeCues([cue(1), cue(2, 'pending')], [cue(2), cue(3, 'pending')])
    expect(merged.map((c) => [c.id, c.translation])).toEqual([[1, 'done'], [2, 'done'], [3, 'pending']])
    expect(merged[1].translated).toBe('e2')
  })

  it('never puts a finished line back to pending from an older reply', () => {
    const merged = mergeCues([cue(1)], [cue(1, 'pending')])
    expect(merged[0].translation).toBe('done')
  })

  it('reads again from the oldest line still translating', () => {
    expect(readFrom([cue(0), cue(1, 'pending'), cue(2, 'pending')], 3)).toBe(1)
    expect(readFrom([cue(0), cue(1)], 2)).toBe(2)
    expect(hasPending([cue(0), cue(1, 'pending')])).toBe(true)
    expect(hasPending([cue(0)])).toBe(false)
  })

  it('shows the newest first', () => {
    expect(feedCues([cue(1), cue(2), cue(3)], 2).map((c) => c.start)).toEqual([3, 2])
  })

  it('formats timestamps', () => {
    expect(fmtTs(0)).toBe('0:00')
    expect(fmtTs(65.9)).toBe('1:05')
    expect(fmtTs(3725)).toBe('1:02:05')
    expect(fmtTs(NaN)).toBe('0:00')
  })
})

describe('sessions', () => {
  it('picks an active session, else the newest', () => {
    const s = (id: string, status: string) => ({ session_id: id, status, engine: null, model: null, cue_count: 0, source_language: null, stream: null, started_by_me: false })
    expect(pickSession([])).toBeNull()
    expect(pickSession([s('a', 'done'), s('b', 'running'), s('c', 'cancelled')])).toBe('b')
    expect(pickSession([s('a', 'done'), s('c', 'error')])).toBe('c')
    expect(isActive('queued')).toBe(true)
    expect(isActive('done')).toBe(false)
  })

  it('gives the header pill only a running session the viewer started', () => {
    const s = (id: string, status: string, mine: boolean) => ({ session_id: id, status, engine: null, model: null, cue_count: 0, source_language: null, stream: null, started_by_me: mine })
    expect(ownRunningLive([])).toBeNull()
    expect(ownRunningLive([s('a', 'running', false), s('b', 'queued', true), s('c', 'done', true)])).toBeNull()
    expect(ownRunningLive([s('a', 'running', false), s('b', 'running', true)])?.session_id).toBe('b')
  })

  it('writes one status line', () => {
    expect(statusLine({ status: 'running', message: 'Chunk 3' }, 1)).toBe('Chunk 3 · 1 line')
    expect(statusTone({ status: 'running', reconnect_attempt: 0 })).toBe('muted')
    expect(statusTone({ status: 'running', reconnect_attempt: 2 })).toBe('warn')
    expect(statusTone({ status: 'done', stop_reason: 'Monthly cap reached.' })).toBe('warn')
    expect(statusTone({ status: 'error', reconnect_attempt: 1 })).toBe('error')
    expect(statusLine({ status: 'queued', message: '' }, 0)).toMatch(/GPU/)
    expect(statusLine({ status: 'cancelled', message: 'Cancelled.' }, 4)).toBe('Stopped · 4 lines')
    expect(statusLine({ status: 'cancelled', message: 'x', stop_reason: 'Stopped: monthly cap reached' }, 4)).toBe(
      'Stopped: monthly cap reached · 4 lines',
    )
    expect(statusLine({ status: 'error', message: 'ffmpeg failed' }, 0)).toBe('Stopped with an error: ffmpeg failed')
  })

  it('shows the stage a chunk is in, and what a stop is waiting on', () => {
    expect(statusLine({ status: 'running', message: 'Capturing audio: waiting for chunk 2 (10 s of stream each)' }, 0))
      .toBe('Capturing audio: waiting for chunk 2 (10 s of stream each) · 0 lines')
    expect(statusLine({ status: 'running', message: 'Chunk 1: transcribing with Whisper small (GPU)' }, 1))
      .toBe('Chunk 1: transcribing with Whisper small (GPU) · 1 line')
    const slow = 'Chunk 1: translating with translategemma:27b (Ollama) Still waiting on Ollama after 75 s: it may be loading the model.'
    expect(statusLine({ status: 'running', message: slow }, 1)).toBe(`${slow} · 1 line`)
    const cancelling = 'Cancelling... Whisper is still transcribing chunk 1 and cannot be interrupted mid-chunk; it stops when that finishes (the previous chunk took about 12 s).'
    expect(statusLine({ status: 'running', message: cancelling }, 1)).toBe(`${cancelling} · 1 line`)
  })

  it('summarises the advanced options', () => {
    expect(advancedSummary({ ...DEFAULT_FORM })).toBe('Whisper small · chunk 10s · overlap 3s · stop after 60 min · CPU · no thinking')
    // A cleared field (no limit, for the time limit) and an overlap over half the chunk read as what Start sends.
    expect(advancedSummary({ ...DEFAULT_FORM, segment_seconds: Number.NaN, max_minutes: Number.NaN })).toBe('Whisper small · chunk 10s · overlap 3s · no time limit · CPU · no thinking')
    expect(advancedSummary({ ...DEFAULT_FORM, segment_seconds: 4, overlap_seconds: 8 })).toBe('Whisper small · chunk 4s · overlap 2s · stop after 60 min · CPU · no thinking')
    expect(DEFAULT_OPTIONS).not.toHaveProperty('url')
  })
})

describe('errors', () => {
  it('explains a refused start', () => {
    expect(describeLiveError(new ApiError(403, { code: 'forbidden', message: 'Not allowed.' }))).toBe(LIVE_FORBIDDEN)
    // A refusal that names its own reason keeps it: no permission would fix it.
    expect(describeLiveError(new ApiError(403, { code: 'forbidden', message: 'The delayed player can only be started at the PC.' })))
      .toBe('The delayed player can only be started at the PC.')
    expect(describeLiveError(new ApiError(403, { code: 'csrf_failed', message: 'Not allowed.' }))).toBe(LIVE_FORBIDDEN)
    expect(describeLiveError(new ApiError(403, { code: 'model_not_downloaded', message: 'x' })))
      .toMatch(/not downloaded yet/)
    expect(describeLiveError(new ApiError(409, { code: 'conflict', message: 'x' }))).toMatch(/already running/)
    expect(describeLiveError(new ApiError(503, { code: 'dependency_unavailable', message: 'No deepseek key is configured.' })))
      .toMatch(/No deepseek key/)
  })
})

describe('requests', () => {
  const ok = (body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }))

  it('posts the start body as JSON with the local header', async () => {
    const f = ok({ session_id: SID })
    await startLive(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' }), f)
    const [path, init] = f.mock.calls[0] as unknown as [string, RequestInit]
    expect(path).toBe('/api/live/sessions')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body)).url).toBe('https://a.test')
    expect((init.headers as Record<string, string>)['X-Baihe-Local']).toBe('1')
  })

  it('asks the server about its own default model when none is chosen', async () => {
    const f = ok({ ok: true, model: 'm', message: null })
    await checkOllama('', f)
    await checkOllama('translategemma:27b', f)
    expect(f.mock.calls.map((c) => (c as unknown as [string])[0])).toEqual([
      '/api/live/ollama-check', '/api/live/ollama-check?model=translategemma%3A27b',
    ])
  })

  it('polls with after and stops by id; a malformed id never reaches the network', async () => {
    const f = ok({})
    await getLive(SID, 7.9, f)
    await stopLive(SID, f)
    expect(f.mock.calls.map((c) => (c as unknown as [string])[0])).toEqual([
      `/api/live/sessions/${SID}?after=7`, `/api/live/sessions/${SID}/stop`,
    ])
    await expect(getLive('../x', 0, f)).rejects.toMatchObject({ status: 404 })
    expect(f).toHaveBeenCalledTimes(2)
  })

  it('posts a name fix to the session by id', async () => {
    const f = ok({ session_id: SID, fixes: [{ source: '月岡', english: 'Tsukioka' }] })
    const r = await fixLiveName(SID, { source: '月岡', english: 'Tsukioka', save_to_glossary: false }, f)
    const [path, init] = f.mock.calls[0] as unknown as [string, RequestInit]
    expect(path).toBe(`/api/live/sessions/${SID}/names`)
    expect(JSON.parse(String(init.body))).toEqual({ source: '月岡', english: 'Tsukioka', save_to_glossary: false })
    expect(r.fixes).toHaveLength(1)
    await expect(fixLiveName('../x', { source: 'a', english: 'b' }, f)).rejects.toMatchObject({ status: 404 })
  })
})

describe('default engine and model', () => {
  const engines = [{ name: 'deepseek' }, { name: 'ollama' }, { name: 'claude' }]
  it('starts on Ollama with gemma4:31b-cloud until the server names its pick', () => {
    expect(LIVE_DEFAULT_MODEL).toBe('gemma4:31b-cloud')
    expect(pickEngine(engines, '')).toBe('ollama')
    expect(resolveModel({ name: 'ollama', models: ['llama3.1:8b', LIVE_DEFAULT_MODEL] }, '')).toEqual({ model: LIVE_DEFAULT_MODEL, fellBack: false })
  })
  it('keeps a remembered engine, and falls to the first when Ollama is not listed', () => {
    expect(pickEngine(engines, 'deepseek')).toBe('deepseek')
    expect(pickEngine([{ name: 'claude' }, { name: 'deepseek' }], '')).toBe('claude')
    expect(pickEngine([], '')).toBe('')
  })
  it('does not name a default model Ollama does not offer', () => {
    expect(resolveModel({ name: 'ollama', models: ['llama3.1:8b'] }, '')).toEqual({ model: '', fellBack: false })
  })
  it('knows which engines can switch thinking off', () => {
    expect(THINKING_SWITCH_ENGINES).toEqual(['deepseek', 'ollama'])
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', reply_without_thinking: false }).reply_without_thinking).toBe(false)
  })
})

describe('model choice', () => {
  const ollama = { name: 'ollama', models: ['llama3.1:8b', LIVE_DEFAULT_MODEL] }
  it('keeps an offered model and sends it', () => {
    expect(resolveModel(ollama, 'llama3.1:8b')).toEqual({ model: 'llama3.1:8b', fellBack: false })
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', engine: 'ollama', model: 'llama3.1:8b' }).model).toBe('llama3.1:8b')
  })
  it('defaults to the engine default (null) and sends no model', () => {
    expect(resolveModel({ name: 'deepseek', models: ['deepseek-flash'] }, '')).toEqual({ model: '', fellBack: false })
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test' }).model).toBeNull()
  })
  it('drops a remembered model the engine no longer offers, or one with no list', () => {
    expect(resolveModel(ollama, 'gone:1b')).toEqual({ model: LIVE_DEFAULT_MODEL, fellBack: true })
    expect(resolveModel({ name: 'deepseek', models: null }, 'translategemma:27b')).toEqual({ model: '', fellBack: true })
    expect(resolveModel(undefined, 'translategemma:27b')).toEqual({ model: '', fellBack: true })
  })
  it('shows the model in the status line', () => {
    expect(statusLine({ status: 'running', message: 'Listening', model: 'translategemma:27b' }, 1)).toBe('Listening · 1 line · translategemma:27b')
  })
})

describe('Whisper model choice', () => {
  it('offers large-v3-turbo and keeps small as the default', () => {
    expect(WHISPER_SIZES).toContain('large-v3-turbo')
    expect(WHISPER_SIZES).toContain('medium')
    expect(DEFAULT_FORM.whisper_size).toBe('small')
    expect(buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', whisper_size: 'large-v3-turbo' }).whisper_size).toBe('large-v3-turbo')
  })
})

describe('chosenForYou', () => {
  it('keeps the language and glossary and drops the engine, model and caption options', () => {
    expect(chosenForYou({ source_language: 'ja', series_id: 3, glossary_drama_id: null, engine: 'claude', model: 'm',
      whisper_size: 'small', segment_seconds: 4, caption_preset: 'fast', use_gpu: false })).toEqual(
      { source_language: 'ja', series_id: 3, glossary_drama_id: null })
    expect(chosenForYou({})).toEqual({})
  })
  it('keeps a Balanced captions pick but not Fast, which is what everyone gets', () => {
    expect(chosenForYou({ caption_preset: 'balanced', segment_seconds: 8 })).toEqual({ caption_preset: 'balanced' })
    expect(chosenForYou({ caption_preset: 'fast' })).toEqual({})
  })
})

describe('spendLine', () => {
  it('says what the session has cost, and nothing on a free engine', () => {
    expect(spendLine({ status: 'running', spent_usd: null })).toBeNull()
    expect(spendLine({ status: 'running' })).toBeNull()
    expect(spendLine({ status: 'running', spent_usd: 0.3166 })).toBe('$0.32 so far')
    expect(spendLine({ status: 'queued', spent_usd: 0 })).toBe('$0.00 so far')
    expect(spendLine({ status: 'cancelled', spent_usd: 1.5 })).toBe('$1.50 spent')
  })
})

describe('lagLine', () => {
  const base = { lag_seconds: 0, processing_seconds: 0, translations_skipped: 0, chunks_measured: 0 }

  it('says nothing before a chunk is measured', () => {
    expect(lagLine(base)).toBeNull()
    expect(lagLine({})).toBeNull()
  })

  it('gives the caption lag and the untranslated count as numbers', () => {
    expect(lagLine({ ...base, chunks_measured: 2, lag_seconds: 27.4 })).toBe('Captions about 27 s behind the stream.')
    expect(lagLine({ ...base, chunks_measured: 2, lag_seconds: 27.4, translations_skipped: 1 }))
      .toBe('Captions about 27 s behind the stream. 1 line shown untranslated to keep up.')
    expect(lagLine({ ...base, chunks_measured: 3, lag_seconds: 9, translations_skipped: 5 }))
      .toBe('Captions about 9 s behind the stream. 5 lines shown untranslated to keep up.')
  })

  it('counts the chunk joins that used the rougher rule, and stays quiet when none did', () => {
    expect(lagLine({ ...base, chunks_measured: 4, lag_seconds: 20, overlap_matched: 9, overlap_fallback: 0 }))
      .toBe('Captions about 20 s behind the stream.')
    expect(lagLine({ ...base, chunks_measured: 4, lag_seconds: 20, overlap_matched: 9, overlap_fallback: 3 }))
      .toBe('Captions about 20 s behind the stream. 3 of 12 chunk joins used the rougher rule.')
  })
})

describe('server form options', () => {
  const server = {
    ...LIVE_FORM_FALLBACK,
    whisper_sizes: ['small', 'medium'],
    segment_range: [5, 30] as [number, number],
    player_heights: [720],
    default_model: 'translategemma:27b',
    defaults: { ...LIVE_FORM_FALLBACK.defaults, whisper_size: 'medium', segment_seconds: 10, player_height: 720 },
  }

  it('reads them from /api/live/options', async () => {
    const f = vi.fn(async () => new Response(JSON.stringify(server), { status: 200 }))
    expect(await getLiveOptions(f as unknown as typeof fetch)).toEqual(server)
    expect(String((f.mock.calls[0] as unknown[])[0])).toContain('/api/live/options')
  })

  it('the body is clamped and checked against them, with their defaults as fallbacks', () => {
    const b = buildStartBody({ ...DEFAULT_FORM, url: 'https://a.test', whisper_size: 'tiny', segment_seconds: 60, delayed_player: true, player_height: 480 }, server)
    expect(b).toMatchObject({ whisper_size: 'medium', segment_seconds: 30, player_height: 720 })
    expect(buildStartBody({ ...formDefaults(server), url: 'https://a.test' }, server).segment_seconds).toBe(10)
  })

  it("the server's default model is the one a dropped choice lands on", () => {
    expect(resolveModel({ name: 'ollama', models: ['llama3.1:8b', 'translategemma:27b'] }, '', server)).toEqual({ model: 'translategemma:27b', fellBack: false })
    expect(resolveModel({ name: 'ollama', models: ['translategemma:27b'] }, 'gone:1b', server)).toEqual({ model: 'translategemma:27b', fellBack: true })
    expect(resolveModel({ name: 'ollama', models: ['llama3.1:8b'] }, '', { ...server, default_model: null })).toEqual({ model: '', fellBack: false })
  })

  it('the link cap and the default engine come from them too', () => {
    expect(checkLiveUrl(`https://x.test/${'a'.repeat(50)}`, 40)).toMatch(/too long/)
    expect(pickEngine([{ name: 'ollama' }, { name: 'deepseek' }], '', 'deepseek')).toBe('deepseek')
  })
})

describe('chat messages', () => {
  const msg = (id: number, state = 'done') => ({ id, author: 'A', text: `t${id}`, paid: '', sent_at: 0, translation: state === 'done' ? `e${id}` : '', state })

  it('merges by id so a pending message changes in place, oldest first', () => {
    const merged = mergeChat([msg(1, 'pending'), msg(2)], [msg(1), msg(3)])
    expect(merged.map((m) => [m.id, m.state])).toEqual([[1, 'done'], [2, 'done'], [3, 'done']])
  })

  it('keeps only the newest 300', () => {
    const many = Array.from({ length: 320 }, (_, i) => msg(i + 1))
    const kept = mergeChat([], many)
    expect(kept).toHaveLength(300)
    expect(kept[0].id).toBe(21)
  })

  it('reads again from before the oldest pending message, else from the last id', () => {
    expect(chatReadFrom([msg(4), msg(5, 'pending'), msg(6, 'pending')], 6)).toBe(4)
    expect(chatReadFrom([msg(4), msg(5)], 5)).toBe(5)
  })
})

describe('caption presets', () => {
  const opts = { ...LIVE_FORM_FALLBACK, language_whisper_defaults: { zh: 'breeze-asr-25', ja: 'ja-1.5b', ko: 'large-v3' } }
  it('uses the language\'s model and otherwise the preset\'s own', () => {
    expect(captionPresetModel('fast', opts, 'zh')).toBe('breeze-asr-25')
    expect(captionPresetModel('balanced', opts, 'ja')).toBe('ja-1.5b')
    expect(captionPresetModel('fast', opts, 'en')).toBe('small')
    expect(captionPresetModel('balanced', LIVE_FORM_FALLBACK, 'zh')).toBe('large-v3')
  })
  it('stores chunk values and the preset, not a model, and drops an earlier pick', () => {
    const stored = applyCaptionPreset({ whisper_size: 'medium', use_gpu: true }, 'balanced')
    expect(stored).toEqual({ use_gpu: true, segment_seconds: 8, overlap_seconds: 3, reply_without_thinking: true, caption_preset: 'balanced' })
  })
})

describe('languageWhisperDefault', () => {
  it('uses the language\'s downloaded model and otherwise the form default', () => {
    const opts = { ...LIVE_FORM_FALLBACK, language_whisper_defaults: { zh: 'breeze-asr-25', ko: 'large-v3' } }
    expect(languageWhisperDefault(opts, 'zh')).toBe('breeze-asr-25')
    expect(languageWhisperDefault(opts, 'ko')).toBe('large-v3')
    expect(languageWhisperDefault(opts, 'en')).toBe('small')
    expect(languageWhisperDefault(LIVE_FORM_FALLBACK, 'zh')).toBe('small')
  })
})

describe('liveEngineView', () => {
  const ollama = { name: 'ollama', models: ['translategemma:27b', LIVE_CLOUD_MODEL], cloud_models: [LIVE_CLOUD_MODEL] }
  it('offers only the hosted 31B on Ollama, which every account may use', () => {
    expect(liveEngineView(ollama)?.models).toEqual([LIVE_CLOUD_MODEL])
  })
  it('leaves the list alone without the hosted model, and for other engines', () => {
    const local = { name: 'ollama', models: ['translategemma:27b'], cloud_models: [] as string[] }
    expect(liveEngineView(local)).toBe(local)
    const claude = { name: 'claude', models: ['a', 'b'], cloud_models: [] as string[] }
    expect(liveEngineView(claude)).toBe(claude)
  })
})

describe('per-language chunk defaults', () => {
  const opts = { ...LIVE_FORM_FALLBACK, language_chunk_defaults: { zh: { segment_seconds: 6, overlap_seconds: 1.5 } } }
  it('starts Chinese on its own chunk and leaves other languages on the shared default', () => {
    expect(formDefaults(opts, 'zh')).toMatchObject({ segment_seconds: 6, overlap_seconds: 1.5 })
    expect(formDefaults(opts, 'ja')).toMatchObject({ segment_seconds: 10, overlap_seconds: 3 })
  })
})

describe('extendLabel', () => {
  it('offers more time to the starter of a running session under ten minutes from its limit', () => {
    expect(extendLabel({ status: 'running', can_extend: true, time_left_seconds: 290 })).toBe('Add 60 min (5 min left)')
    expect(extendLabel({ status: 'running', can_extend: true, time_left_seconds: 10 })).toBe('Add 60 min (1 min left)')
    expect(extendLabel({ status: 'running', can_extend: true, time_left_seconds: 600 })).toBeNull()
    expect(extendLabel({ status: 'running', can_extend: false, time_left_seconds: 290 })).toBeNull()
    expect(extendLabel({ status: 'running', can_extend: true, time_left_seconds: null })).toBeNull()
    expect(extendLabel({ status: 'queued', can_extend: true, time_left_seconds: 290 })).toBeNull()
  })
})

describe('startFailureText', () => {
  it('names the failure of a session this browser started, so it is not left under the form', () => {
    expect(startFailureText({ status: 'error', message: 'This stream is offline right now.' }, true)).toBe('This stream is offline right now.')
    expect(startFailureText({ status: 'error', message: '' }, true)).toBe('The live session failed.')
  })
  it('says nothing for a session started elsewhere or one still running', () => {
    expect(startFailureText({ status: 'error', message: 'x' }, false)).toBeNull()
    expect(startFailureText({ status: 'running', message: 'x' }, true)).toBeNull()
  })
})

describe('joinedNote', () => {
  it('names the running session\'s device, not the form\'s', () => {
    expect(joinedNote(true)).toContain('Whisper runs on the GPU')
    expect(joinedNote(false)).toContain('Whisper runs on the CPU')
  })

  it('still says it joined when the device is unknown', () => {
    expect(joinedNote(null)).toBe("This stream was already being captioned, so you joined that session. The form's settings were not used.")
  })
})

describe('whisperLanguageProblem', () => {
  const opts = { ...LIVE_FORM_FALLBACK, whisper_exclusions: { 'ja-1.5b': { zh: 'Japanese only.', ko: 'Japanese only.' } } }
  it('names the problem of any ticked language when auto', () => {
    expect(whisperLanguageProblem(opts, 'ja-1.5b', 'auto', ['ja', 'ko'])).toBe('Japanese only.')
    expect(whisperLanguageProblem(opts, 'ja-1.5b', 'auto', ['ja', 'id'])).toBeNull()
  })
  it('checks every language when fewer than two are ticked', () => {
    expect(whisperLanguageProblem(opts, 'ja-1.5b', 'auto', [])).toBe('Japanese only.')
  })
  it('checks the one language otherwise', () => {
    expect(whisperLanguageProblem(opts, 'ja-1.5b', 'ja')).toBeNull()
  })
})

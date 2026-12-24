import { describe, expect, it } from 'vitest'

import { ApiError } from './client'
import {
  applyVoiceBankEntry,
  applyWorkflowTier,
  buildEstimateQuery,
  cancelBulkTranslation,
  copyTitleTermsToSeries,
  deleteGlossaryTerms,
  getTitleTerms,
  getAddressTerms,
  glossaryCsvUrl,
  importGlossary,

  dismissTranslateErrors,
  getTranslateEstimate,
  listBulkTranslations,
  saveAddressTerms,
  saveCharacter,
  saveGlossaryTerm,
  saveOrFindGlossaryTerm,
  saveInstructions,
  saveTranslatePreset,
  startTranslateRun,
} from './translateStage'
import type { TranslateRunStartBody } from '../types/translateStage'

function fakeFetch(status: number, body: unknown, calls: { url: string; init?: RequestInit }[]) {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(input), init })
    return new Response(JSON.stringify(body), { status })
  }) as typeof fetch
}

const runBody: TranslateRunStartBody = {
  style_note: '',
  locale: 'en-US',
  force_retranslate: false,
  context_window: 5,
  context_window_ahead: 2,
  batch_size: 20,
}

describe('translate stage api', () => {
  it('builds an estimate query from set params only', () => {
    expect(buildEstimateQuery({})).toBe('')
    expect(buildEstimateQuery({ force_retranslate: true, keep_checked: true })).toBe('?force_retranslate=true&keep_checked=true')
    expect(buildEstimateQuery({ engine: 'openai', force_retranslate: true, job_cost_cap_usd: 0 })).toBe(
      '?engine=openai&force_retranslate=true&job_cost_cap_usd=0',
    )
    expect(buildEstimateQuery({ batch_size: 8 })).toBe('?batch_size=8')
    expect(buildEstimateQuery({ line_ids: [3, 5] })).toBe('?line_ids=3&line_ids=5')
    expect(buildEstimateQuery({ style_preset: 'novel' })).toBe('?style_preset=novel')
  })

  it('requests the estimate and posts the run body as JSON', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const f = fakeFetch(200, { job_id: 'j' }, calls)
    await getTranslateEstimate(4, { engine: 'ollama' }, f)
    await startTranslateRun(4, runBody, f)
    expect(calls[0].url).toBe('/api/translate-run/dramas/4/estimate?engine=ollama')
    expect(calls[1].url).toBe('/api/translate-run/dramas/4/run')
    expect(calls[1].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[1].init?.body)).batch_size).toBe(20)
  })

  it('reads address terms and posts the chosen renderings', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const f = fakeFetch(200, {}, calls)
    await getAddressTerms(2, f)
    await saveAddressTerms(2, [{ term: '姐姐', translation: 'big sister' }], f)
    expect(calls.map((c) => c.url)).toEqual(['/api/glossary/dramas/2/address-terms', '/api/glossary/dramas/2/address-terms'])
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({ terms: [{ term: '姐姐', translation: 'big sister' }] })
  })

  it('gives the term the glossary already has when adding it is refused, and any other refusal as it is', async () => {
    const term = { id: 5, term_original: 'a', term_translation: 'kept' }
    const refusedWith = (details: unknown) => ((_url: string, init?: RequestInit) => Promise.resolve(
      init?.method === 'POST'
        ? new Response(JSON.stringify({ error: { code: 'conflict', message: 'No.', details } }), { status: 409 })
        : new Response(JSON.stringify([term]), { status: 200 }))) as typeof fetch
    const add = (f: typeof fetch) => saveOrFindGlossaryTerm(2, { term_original: 'a', term_translation: 'b' }, f)
    expect(await add(refusedWith({ reason: 'term_exists', term_id: 5 }))).toEqual(term)
    await expect(add(refusedWith({ reason: 'term_exists', term_id: 6 }))).rejects.toMatchObject({ status: 409 })
    await expect(add(refusedWith(null))).rejects.toMatchObject({ status: 409 })
    expect(await add(fakeFetch(200, term, []))).toBeNull()
  })

  it('posts glossary, instruction and character writes to their routes', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const f = fakeFetch(200, {}, calls)
    await saveGlossaryTerm(2, { term_original: 'a', term_translation: 'b', aliases: [] }, f)
    await saveInstructions(2, 'series', 'be formal', f)
    await saveCharacter(2, { speaker_label: 'A/B c', pronouns: '' }, f)
    expect(calls.map((c) => c.url)).toEqual([
      '/api/glossary/dramas/2/terms',
      '/api/glossary/dramas/2/instructions/series',
      '/api/characters/dramas/2/character',
    ])
    expect(JSON.parse(String(calls[1].init?.body))).toEqual({ text: 'be formal' })
    expect(JSON.parse(String(calls[2].init?.body))).toEqual({ speaker_label: 'A/B c', pronouns: '' })
  })

  it('surfaces a 409 as an ApiError with its status', async () => {
    const f = fakeFetch(409, { error: { code: 'conflict', message: 'running' } }, [])
    const err = await startTranslateRun(1, runBody, f).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(409)
  })

  it('bulk-deletes terms in one request with confirm=true', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const r = await deleteGlossaryTerms(7, [1, 2, 3], fakeFetch(200, { deleted: [1, 3], not_found: [2] }, calls))
    expect(calls.map((c) => [c.init?.method, c.url])).toEqual([['POST', '/api/glossary/dramas/7/terms/bulk-delete']])
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ term_ids: [1, 2, 3], confirm: true })
    expect(r).toEqual({ deleted: [1, 3], not_found: [2] })
  })

  it('reads the title terms and copies them to the series with one POST', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    await getTitleTerms(7, fakeFetch(200, [], calls))
    const r = await copyTitleTermsToSeries(7, fakeFetch(200, { copied: ['a'], skipped: [] }, calls))
    expect(calls.map((c) => [c.init?.method ?? 'GET', c.url])).toEqual([
      ['GET', '/api/glossary/dramas/7/title-terms'],
      ['POST', '/api/glossary/dramas/7/terms/copy-title-terms'],
    ])
    expect(r).toEqual({ copied: ['a'], skipped: [] })
  })

  it('posts glossary import text and builds the CSV link', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    await importGlossary(7, { text: 'a,b', filename: 'g.csv' }, fakeFetch(200, {}, calls))
    expect(calls[0].url).toBe('/api/glossary/dramas/7/import')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ text: 'a,b', filename: 'g.csv' })
    expect(glossaryCsvUrl(7)).toMatch(/\/api\/glossary\/dramas\/7\/export\.csv$/)
  })

  it('posts a voice bank apply body', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    await applyVoiceBankEntry(7, 'SPEAKER 1', 5, fakeFetch(200, {}, calls))
    expect(calls[0].url).toBe('/api/characters/dramas/7/voice-bank/apply')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ speaker_label: 'SPEAKER 1', voice_bank_id: 5 })
  })

  it('lists bulk batches with GET and cancels one with POST', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const f = fakeFetch(200, { drama_id: 3, jobs: [] }, calls)
    const list = await listBulkTranslations(3, f)
    await cancelBulkTranslation(3, 12, f)
    expect(list.jobs).toEqual([])
    expect(calls[0].url).toBe('/api/translate-run/dramas/3/bulk')
    expect(calls[0].init?.method ?? 'GET').toBe('GET')
    expect(calls[1].url).toBe('/api/translate-run/dramas/3/bulk/12/cancel')
    expect(calls[1].init?.method).toBe('POST')
  })

  it('surfaces a 409 on cancel (batch already finished) as an ApiError', async () => {
    const f = fakeFetch(409, { error: { code: 'conflict', message: 'Bulk job 4 is applied and cannot be cancelled.' } }, [])
    const err = await cancelBulkTranslation(1, 4, f).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(409)
  })
})

describe('workflow tier and preset writes', () => {
  it('posts the tier and the preset body to their routes', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const f = fakeFetch(200, {}, calls)
    await applyWorkflowTier(6, 'release', f)
    await saveTranslatePreset({
      name: 'Mine', translation_engine: 'claude', engine_model: null, style_preset: null,
      locale: 'en-US', default_female_pronouns: false, include_genre_notes: true,
    }, f)
    expect(calls[0].url).toBe('/api/translate-run/dramas/6/workflow-tier')
    expect(calls[0].init?.method).toBe('POST')
    expect(JSON.parse(String(calls[0].init?.body))).toEqual({ tier: 'release' })
    expect(calls[1].url).toBe('/api/translate-run/presets')
    expect(JSON.parse(String(calls[1].init?.body)).name).toBe('Mine')
  })

  it('surfaces a 409 for a taken preset name', async () => {
    const f = fakeFetch(409, { error: { code: 'conflict', message: 'taken' } }, [])
    const err = await saveTranslatePreset({
      name: 'Mine', translation_engine: 'claude', engine_model: null, style_preset: null,
      locale: null, default_female_pronouns: false, include_genre_notes: true,
    }, f).catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).status).toBe(409)
  })
})

describe('dismiss failed-batch notice (X01)', () => {
  it('posts to the drama-scoped dismiss route', async () => {
    const calls: { url: string; init?: RequestInit }[] = []
    const r = await dismissTranslateErrors(6, fakeFetch(200, { drama_id: 6, dismissed: true }, calls))
    expect(r.dismissed).toBe(true)
    expect(calls[0].url).toBe('/api/translate-run/dramas/6/errors/dismiss')
    expect(calls[0].init?.method).toBe('POST')
  })
})

import type { ResourceReadings } from '../../types/diagnostics'
import { describe, expect, it } from 'vitest'

import { parseRoute } from '../../router'
import {
  autofillHref, cacheHitShare, compactCount, costLabel, costMeta, countsLine, libraryHeadline, sharedLine, sharedSeries, usageLine, usageSpent,
  gpuLine, wantsAutofill, withoutAutofill,
} from './libraryParity'

const usage = { input_tokens: 812000, output_tokens: 301000, cache_read_tokens: 243600, estimated_cost_usd: 3.47, call_count: 318, unpriced_calls: 0 }

describe('dashboard numbers (parity L01)', () => {
  it('cache-hit share is cache reads over input tokens, 0 with none logged', () => {
    expect(cacheHitShare(usage)).toBeCloseTo(0.3)
    expect(cacheHitShare({ input_tokens: 0, cache_read_tokens: 5 })).toBe(0)
  })
  it('usage line: API calls, and the cache share only once tokens are logged', () => {
    expect(usageLine(usage)).toBe('318 API calls · 30% cache hits')
    expect(usageLine({ ...usage, input_tokens: 0, call_count: 1 })).toBe('1 API call')
    // An older or partial stats payload without call_count still renders.
    expect(usageLine({ estimated_cost_usd: 0 } as unknown as typeof usage)).toBe('0 API calls')
  })
  it('headline: titles and lines, with the remainder only while some are left', () => {
    expect(libraryHeadline({ total_dramas: 5, total_lines: 4210, translated_lines: 2875 })).toBe('5 titles · 2,875 of 4,210 lines translated · 1,335 left')
    expect(libraryHeadline({ total_dramas: 1, total_lines: 10, translated_lines: 10 })).toBe('1 title · 10 of 10 lines translated')
    expect(libraryHeadline({ total_dramas: 0, total_lines: 0, translated_lines: 0 })).toBe('0 titles')
    expect(libraryHeadline({ total_dramas: 3, total_lines: 0, translated_lines: 0 })).toBe('3 titles')
  })
  it('usage summary: cost, or nothing when unused or missing', () => {
    expect(usageSpent(usage)).toBe('$3.47 spent')
    expect(usageSpent({ ...usage, call_count: 0, estimated_cost_usd: 0 })).toBeNull()
    expect(usageSpent({ ...usage, call_count: 4, estimated_cost_usd: 0 })).toBe('$0.00 spent')
    expect(usageSpent({ ...usage, unpriced_calls: 1200 })).toBe('$3.47 spent, plus 1,200 calls with no known price')
    expect(usageSpent(undefined)).toBeNull()
  })
  it('counts by status and type use the humanized labels', () => {
    expect(countsLine({ transcribed: 2, translated: 1 }, 'status')).toBe('Transcribed 2 · Translated 1')
    expect(countsLine({ audio_drama: 3 }, 'mediaType')).toBe('Audio drama 3')
    expect(countsLine({}, 'status')).toBe('')
  })
})

describe('cost rows (parity L04)', () => {
  it('free engines say so', () => {
    expect(costLabel(0)).toBe('$0.00 (free)')
    expect(costLabel(3.471)).toBe('$3.47')
    expect(costLabel(0, { translation_engine: 'ollama' })).toBe('$0.00 (on this PC)')
    expect(costLabel(0, { translation_engine: 'ollama', cloud_call_count: 3 })).toBe('$0.00 (cloud, logged as free)')
    // A server at home bills nobody; a public one bills at prices Baihe is not told.
    expect(costLabel(0, { translation_engine: 'openai_compatible', unpriced_calls: 0 })).toBe('$0.00 (free)')
    expect(costLabel(0, { translation_engine: 'openai_compatible', unpriced_calls: 5 })).toBe('5 calls with no known price')
    expect(costLabel(0.5, { translation_engine: 'claude', unpriced_calls: 1 })).toBe('$0.50, plus 1 call with no known price')
  })
  it('compact token counts', () => {
    expect(compactCount(950)).toBe('950')
    expect(compactCount(1500)).toBe('1.5k')
    expect(compactCount(540000)).toBe('540k')
    expect(compactCount(1_250_000)).toBe('1.3M')
    expect(compactCount(2_000_000)).toBe('2M')
    expect(compactCount(999_950)).toBe('1M')
    expect(compactCount(9_960)).toBe('10k')
    expect(compactCount(9_999_999)).toBe('10M')
  })
  it('meta line: tokens in/out, cache hits, calls', () => {
    expect(costMeta({ input_tokens: 540000, output_tokens: 201000, cache_read_tokens: 162000, call_count: 212 }))
      .toBe('540k in · 201k out · 30% cache hits · 212 calls')
    expect(costMeta({ input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, call_count: 1 }))
      .toBe('0 in · 0 out · 0% cache hits · 1 call')
  })
})

describe('series view (parity L05)', () => {
  const d = (media_type: string | null) => ({ media_type })
  it('keeps one-title series, so the count matches the Series page, and counts their types', () => {
    const out = sharedSeries([
      { id: 1, dramas: [d('audio_drama'), d(null), d('novel')] },
      { id: 2, dramas: [d('manhua')] },
    ])
    expect(out.map((s) => s.id)).toEqual([1, 2])
    expect(out[0].types).toEqual({ audio_drama: 2, novel: 1 })
    expect(out[1].types).toEqual({ manhua: 1 })
  })
  it('shared line', () => {
    expect(sharedLine({ character_count: 14, glossary_term_count: 1 })).toBe('14 shared characters · 1 glossary term')
  })
})

describe('create then auto-fill (parity P03)', () => {
  it('links to the Media stage with the flag, which the router ignores', () => {
    expect(autofillHref(7)).toBe('#/drama/7/source?autofill=1')
    expect(parseRoute(autofillHref(7))).toEqual({ name: 'drama', id: 7, stage: 'source' })
  })
  it('reads and drops the flag, keeping anything else', () => {
    expect(wantsAutofill('#/drama/7/source?autofill=1')).toBe(true)
    expect(wantsAutofill('#/drama/7/source')).toBe(false)
    expect(wantsAutofill('#/drama/7/source?autofill=0')).toBe(false)
    expect(withoutAutofill('#/drama/7/source?autofill=1')).toBe('#/drama/7/source')
    expect(withoutAutofill('#/drama/7/source?x=2&autofill=1')).toBe('#/drama/7/source?x=2')
    expect(withoutAutofill('#/drama/7/source')).toBe('#/drama/7/source')
  })
})

describe('GPU line', () => {
  const metric = (name: string, value: number | null) => ({
    name, label: name, unit: '', low: false, enabled: true, limit: null, minutes: 5, value, alerting: false, past_seconds: null,
  }) as ResourceReadings['metrics'][number]
  const readings = (metrics: ResourceReadings['metrics'], sampled: number | null = 4): ResourceReadings =>
    ({ sampled_seconds_ago: sampled, sample_seconds: 30, metrics, heavy_job: null, services: [] })

  it('shows memory share and temperature', () => {
    expect(gpuLine(readings([metric('gpu_memory', 62.4), metric('gpu_temp', 71.2)]))).toBe('GPU memory 62% · 71 °C')
  })
  it('is null with no GPU reading, no sample yet, or no payload', () => {
    expect(gpuLine(readings([metric('gpu_memory', null), metric('gpu_temp', null)]))).toBeNull()
    expect(gpuLine(readings([metric('gpu_memory', 50)], null))).toBeNull()
    expect(gpuLine(undefined)).toBeNull()
  })
})

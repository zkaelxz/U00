/*
 * The paid "Claude read" of burned-in captions: the switch, and before Transcribe the most it can cost.
 * It is the hardsub reader's "claude" choice, offered here because the reader picker is a developer option.
 */
import { useState } from 'react'

import { getClaudeReadEstimate } from '../../../api/workspace'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { Toggle } from '../../../components/Toggle'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'
import type { ClaudeReadEstimate, TranscribeConfig } from '../../../types/workspace'
import { formatCost } from '../../benchmark/benchmarkForm'
import { defaultHardsubBackend } from '../sourceForm'
import type { ConfigForm } from './transcribeConfigForm'

interface Props {
  dramaId: number
  mode: string | undefined
  cf: ConfigForm | null
  config: TranscribeConfig | null
  duration: number | null
  language: string
  onChange: (key: 'hardsub_ocr_backend', backend: string) => void
}

export function ClaudeReadField({ dramaId, mode, cf, config, duration, language, onChange }: Props) {
  const on = mode === 'hardsub_ocr' && cf?.hardsub_ocr_backend === 'claude'
  // The estimate follows the video and the sampling interval.
  const refreshKey = `${config?.hardsub_interval_sec} ${duration}`
  const [estimate, setEstimate] = useState<ClaudeReadEstimate | null>(null)
  const [error, setError] = useState<unknown>(null)

  useCancellableEffect((cancelled) => {
    setEstimate(null)
    setError(null)
    if (!on) return
    getClaudeReadEstimate(dramaId).then(
      (e) => !cancelled() && setEstimate(e),
      (e: unknown) => !cancelled() && setError(e),
    )
  }, [dramaId, on, refreshKey])

  if (mode !== 'hardsub_ocr' || !cf) return null
  return (
    <>
      <div className="setting-list">
        <Field
          label="Read with Claude (paid)"
          help="Sends whole video frames to Claude when the on-screen text changes, so captions anywhere on the picture are read, not only one band. Uses your Claude key and counts toward the monthly spending cap."
        >
          <Toggle checked={on} onChange={(v) => onChange('hardsub_ocr_backend', v ? 'claude' : defaultHardsubBackend(language))} />
        </Field>
      </div>
      {on && estimate && (
        <p className="muted" role="note" data-testid="claude-read-estimate">
          Costs at most about {formatCost(estimate.estimated_usd)} with {estimate.model}; usually much less.
          {estimate.cap_left_usd != null && ` ${formatCost(estimate.cap_left_usd)} is left this month${estimate.fits_cap ? '.' : ', so the read may stop part way.'}`}
        </p>
      )}
      {on && <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ serverText: true }} />}
    </>
  )
}

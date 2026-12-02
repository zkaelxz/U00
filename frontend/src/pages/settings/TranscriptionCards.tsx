// Settings > Transcription and jobs: the two single-purpose schema cards under Jobs and GPU.
import type { ComponentProps } from 'react'

import { routeHref } from '../../router'
import { SchemaCard } from './SchemaCard'
import { blockedPhrasesSummary } from './schemaValues'

type PrefProps = Pick<ComponentProps<typeof SchemaCard>, 'schema' | 'settings' | 'onSettings'>

export function BlockedPhrasesCard(props: PrefProps) {
  return (
    <SchemaCard
      {...props}
      section="Transcription experiments"
      keys={['blocked_phrases']}
      as="card"
      title="Blocked phrases"
      summary={blockedPhrasesSummary(props.settings.preferences.blocked_phrases)}
    />
  )
}

export function SpeakerDetectionCard(props: PrefProps) {
  return (
    <SchemaCard
      {...props}
      section="Speaker detection"
      title="Speaker detection"
      summary={props.settings.preferences.speaker_model === 'pyannote' ? 'Pyannote' : 'Nemotron-3'}
      after={<p className="muted"><a href={routeHref({ name: 'diagnostics', tab: 'speaker' })}>Check it in Diagnostics</a></p>}
    />
  )
}

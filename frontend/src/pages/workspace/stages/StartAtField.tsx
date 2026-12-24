import { Field } from '../../../components/Field'
import { cleanStartAt, startAtSeconds } from './transcribeRun'

/** Skips an intro: the run hears the audio only from this time on, so a long quiet opening costs nothing. */
export function StartAtField({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const seconds = startAtSeconds(value)
  return (
    <Field label="Start at" unit={seconds > 0 ? `skips the first ${seconds} s` : undefined} help="Skips the start of the audio. Type minutes and seconds like 12:30, or just seconds. No lines are made before this time, and lines you already have there stay. Leave empty to transcribe from the start.">
      <input
        className="w-sm" inputMode="numeric" placeholder="0:00" value={value} data-testid="start-at"
        onChange={(e) => onChange(cleanStartAt(e.target.value))}
      />
    </Field>
  )
}

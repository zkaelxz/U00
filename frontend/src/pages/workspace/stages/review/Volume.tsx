// The player's mute button and volume slider.
import { buttonClass } from '../../../../components/uiClasses'
import type { useVolume } from './useVolume'

export function VolumeControl({ volume, muted, setMuted, setVolume }: ReturnType<typeof useVolume>) {
  return (
    <span className="review-volume">
      <button type="button" className={buttonClass('secondary', 'sm')} aria-label="Mute" aria-pressed={muted} title={muted ? 'Unmute' : 'Mute'} onClick={() => setMuted(!muted)}>
        <span aria-hidden="true">{muted ? '🔇' : '🔊'}</span>
      </button>
      <input
        type="range"
        aria-label="Volume"
        aria-valuetext={`${Math.round(volume * 100)}%`}
        min={0}
        max={1}
        step={0.05}
        value={volume}
        onChange={(e) => {
          setVolume(Number(e.target.value))
          setMuted(false)
        }}
      />
    </span>
  )
}

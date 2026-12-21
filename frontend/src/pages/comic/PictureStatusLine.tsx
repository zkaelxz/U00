/* The comic editor's line under the page heading: whether the typeset picture holds the latest edits. */
import { pictureStatus } from './editorState'

export function PictureStatusLine({ loaded, retryDisabled, onRetry, ...at }: Parameters<typeof pictureStatus>[0] & {
  // "Up to date" and "not drawn" mean nothing before the page is read.
  loaded: boolean
  retryDisabled: boolean
  onRetry: () => void
}) {
  const status = pictureStatus(at)
  return (
    <p className="ce-status" role="status">
      {loaded && status.kind === 'current' && 'Picture is up to date'}
      {loaded && status.kind === 'undrawn' && 'Edits not drawn yet. Save page to see them.'}
      {status.kind === 'drawing' && `Drawing… ${status.message}`}
      {status.kind === 'failed' && (
        <>
          The picture could not be drawn.{' '}
          <button type="button" className="link" disabled={retryDisabled} onClick={onRetry}>
            Retry
          </button>
        </>
      )}
    </p>
  )
}

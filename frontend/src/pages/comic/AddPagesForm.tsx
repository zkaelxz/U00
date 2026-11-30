/** The file picker, slice switch and limits line of the Translate panel's Add pages fold. */
import type { RefObject } from 'react'

import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import type { ScanlateConfig } from '../../types/scanlate'

type Props = {
  fileInput: RefObject<HTMLInputElement | null>
  accept: string
  files: File[]
  fileError: string | null
  uploading: boolean
  running: boolean
  uploadMsg: string | null
  limits: ScanlateConfig['upload_limits'] | undefined
  slice: boolean
  onSlice: (on: boolean) => void
  onPick: (files: File[]) => void
  onUpload: () => void
}

export function AddPagesForm({ fileInput, accept, files, fileError, uploading, running, uploadMsg, limits, slice, onSlice, onPick, onUpload }: Props) {
  return (
    <div className="stack scanlate-upload">
      <div className="actions">
        <input
          ref={fileInput}
          type="file"
          multiple
          accept={accept}
          aria-label="Page images or PDFs"
          className="visually-hidden"
          tabIndex={-1}
          onChange={(e) => onPick(Array.from(e.target.files ?? []))}
        />
        {/* The browser's own picker button shows "Choose Files / No file chosen" in its language, unlike the rest of the app. */}
        <button type="button" className={buttonClass('secondary')} disabled={uploading || running} onClick={() => fileInput.current?.click()}>
          Choose pages
        </button>
        <span className="muted" aria-live="polite">{files.length ? `${files.length} ${files.length === 1 ? 'file' : 'files'} chosen` : 'No files chosen'}</span>
        <button type="button" className={buttonClass('secondary')} disabled={!files.length || !!fileError || uploading || running} onClick={onUpload}>
          {uploading ? 'Uploading…' : 'Upload pages'}
        </button>
      </div>
      <div className="toggle-list">
        <Field
          label="Slice tall strips"
          help={`A page taller than ${limits?.strip_slice_ratio ?? 3}× its width is cut at the gaps between panels into page-sized slices.`}
        >
          <Toggle checked={slice} onChange={onSlice} />
        </Field>
      </div>
      {limits && (
        <p className="muted scanlate-limits">
          PNG, JPEG, WebP{limits.pdf ? ' or PDF' : ''} · up to {limits.max_image_mb} MB and {limits.max_image_megapixels} MP per image,{' '}
          {limits.pdf ? `${limits.max_pdf_mb} MB and ${limits.max_pdf_pages} pages per PDF, ` : 'PDF import needs pypdf (Diagnostics), '}{limits.max_files} files and{' '}
          {limits.max_total_mb >= 1024 ? `${limits.max_total_mb / 1024} GB` : `${limits.max_total_mb} MB`} at once.
        </p>
      )}
      {fileError && <p className="error" role="alert">{fileError}</p>}
      {uploadMsg && <p role="status">{uploadMsg}</p>}
    </div>
  )
}

// Automatic Scanlate API shapes (api/schemas/scanlate.py); responses come from the generated schema.
// No path, file name or key ever comes back from these routes.
import type { components } from '../api/generated/schema'

type Schemas = components['schemas']

export type ScanlateEngine = Schemas['ScanlateEngine']
export type ScanlateUploadLimits = Schemas['ScanlateUploadLimits']

export type ScanlateDetectBackend = 'auto' | 'cv' | 'ml'

export type ScanlateConfig = Schemas['ScanlateConfig']
export type ScanlatePageNotes = Schemas['ScanlatePageNotes']
export type ScanlateRunNotes = Schemas['ScanlateRunNotes']
export type ScanlateUploadResult = Schemas['ScanlateUploadResult']

export type ScanlateRunMode = 'missing' | 'page' | 'pages' | 'all'

export type ScanlateRunRequest = Schemas['ScanlateRunRequest']

export type ScanlateExportFormat = 'zip' | 'pdf' | 'cbz'

export type ScanlateJobStarted = Schemas['ScanlateJobStarted']
export type ScanlateRegion = Schemas['ScanlateRegion']

export type ScanlatePageDetail = Schemas['ScanlatePageDetail']
export type ScanlateLayoutPreview = Schemas['ComicLayoutPreview']
export type ScanlateReplaceChange = Schemas['ComicReplaceChange']
export type ScanlateReplacePreview = Schemas['ComicReplacePreview']
export type ScanlateReplaceApplied = Schemas['ComicReplaceApplied']
export type ScanlateReplaceUndone = Schemas['ComicReplaceUndone']
// A brushed stroke in page pixels: a round brush of radius r along the points (Remove brush).
export type ScanlateEraseStroke = Schemas['ComicEraseStroke']

// The fields a box edit may change; only the ones present count.
export type ScanlateRegionFields = Partial<
  Pick<ScanlateRegion, 'translated_text' | 'source_text' | 'x' | 'y' | 'w' | 'h' | 'font_size' | 'font_category' | 'kind' | 'text_color' | 'locked' | 'skip' | 'align' | 'outline' | 'line_spacing' | 'tilt' | 'effects'>
>

export interface ScanlateRegionEdit {
  expected_rev: number
  expected?: ScanlateRegionFields
  changes: ScanlateRegionFields
}

// A drawn box: only its rectangle; the server fills the rest (empty English, automatic colour).
export interface ScanlateRegionCreate {
  expected_rev: number
  region: { x: number; y: number; w: number; h: number }
}

export const MAX_REGION_TEXT_CHARS = 2000
export const MIN_FONT_SIZE = 6
export const MAX_FONT_SIZE = 200

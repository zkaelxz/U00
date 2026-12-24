// Pure steps of the "Add a Comic" dialog (AddComicDialog.tsx): what is needed before Add is enabled, the
// pages inside a CBZ, and the title-then-content sequence with its dependencies passed in so it is unit-tested.

import { unzipSync } from 'fflate'

import { ApiError } from '../../api/client'
import type { DramaCreateRequest, DramaCreateResult } from '../../types/library'
import type { ScanlateUploadResult } from '../../types/scanlate'
import type { SourcesJobStarted } from '../../types/sources'
import { defaultPrefs, type ComicMode, type ComicPrefs } from './comicLogic'

export type AddWay = 'link' | 'images' | 'file' | 'folder'

export const ADD_WAYS: { id: AddWay; label: string }[] = [
  { id: 'link', label: 'Link' },
  { id: 'images', label: 'Images' },
  { id: 'file', label: 'CBZ' },
  { id: 'folder', label: 'Folder' },
]

export interface AddComicInput {
  title: string
  way: AddWay
  link: string
  files: File[]
}

const IMAGE = /\.(png|jpe?g|webp)$/i

// What a NAS, macOS and Windows keep beside a person's files, lower case. A NAS's thumbnail folder holds small
// copies of every picture, which would come in as extra pages. The PC's own scans skip the same names (JUNK_NAMES
// in lib/folder_junk.py); a test holds the two equal.
const JUNK_NAMES = new Set([
  '@eadir', '#recycle', '#snapshot', '.@__thumb', '@recycle', '@recently-snapshot', '$recycle.bin',
  'system volume information', 'thumbs.db', 'desktop.ini', '__macosx',
])

const isJunk = (name: string) => JUNK_NAMES.has(name.toLowerCase())

// Some Windows tools, PowerShell 5.1's Compress-Archive among them, put "\" between the folders in a ZIP's names.
const zipParts = (name: string) => name.split(/[\\/]/)

export function canAdd(i: AddComicInput): boolean {
  if (!i.title.trim()) return false
  if (i.way === 'link') return /^https?:\/\/\S+$/i.test(i.link.trim())
  return i.files.length > 0
}

// "page10" sorts after "page9", as a reader numbers pages.
const byName = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' })

/** The most a CBZ may unpack to; a few KB of zip can declare far more, and the browser holds it all in memory. */
export const MAX_CBZ_UNPACKED_BYTES = 20 * 1024 ** 3

/**
 * The page images of a CBZ in reading order, as files the page upload takes. Folders and macOS metadata are skipped.
 * The size each image declares is added up before anything is unpacked (fflate sizes its output from that
 * declaration), so a CBZ over the limit is refused instead of exhausting memory.
 */
export function cbzPages(bytes: Uint8Array, maxUnpackedBytes = MAX_CBZ_UNPACKED_BYTES): File[] {
  let declared = 0
  const entries = unzipSync(bytes, {
    filter: (f) => {
      const parts = zipParts(f.name)
      // Only a file's own dot counts here: a title such as ".hack" can name the folder the pages are in.
      if (!IMAGE.test(f.name) || parts.some(isJunk) || parts.pop()!.startsWith('.')) return false
      declared += f.originalSize
      if (declared > maxUnpackedBytes) {
        const gb = Math.round(maxUnpackedBytes / 1024 ** 3)
        throw new ApiError(422, {
          code: 'invalid_input',
          message: `This CBZ unpacks to more than ${gb} GB, too much to open safely.`,
        })
      }
      return true
    },
  })
  return Object.keys(entries)
    .sort(byName)
    .map((path) => new File([entries[path] as Uint8Array<ArrayBuffer>], zipParts(path).pop()!))
}

/**
 * The page images of a picked folder (subfolders included) in reading order. They are renamed 0001, 0002...
 * so two chapters that both hold a 01.png cannot overwrite each other and the order survives the upload.
 */
export function folderPages(files: File[]): File[] {
  const path = (f: File) => f.webkitRelativePath || f.name
  // The picked folder itself counts whatever its name, because the person chose it.
  const below = (f: File) => path(f).split('/').slice(f.webkitRelativePath ? 1 : 0)
  return files
    .filter((f) => IMAGE.test(f.name) && !below(f).some((part) => part.startsWith('.') || isJunk(part)))
    .sort((a, b) => byName(path(a), path(b)))
    .map((f, i) => new File([f], `${String(i + 1).padStart(4, '0')}${f.name.slice(f.name.lastIndexOf('.')).toLowerCase()}`))
}

/** The viewer prefs a new title starts with: the media type's defaults, reading in the chosen mode. */
export function startPrefs(mediaType: string, mode: ComicMode): ComicPrefs {
  const base = defaultPrefs(mediaType)
  return { ...base, mode, fit: mode === 'paged' ? 'height' : 'width' }
}

export interface AddComicDeps {
  create: (body: DramaCreateRequest) => Promise<DramaCreateResult>
  importLink: (url: string, dramaId: number) => Promise<SourcesJobStarted>
  upload: (dramaId: number, files: File[]) => Promise<ScanlateUploadResult>
}

/**
 * Makes the title, then adds the pages by the chosen way. `existing` is a title an earlier attempt made, so
 * pressing Add again after a failed import retries into it instead of making a second empty title.
 */
export async function addComic(
  i: AddComicInput,
  request: DramaCreateRequest,
  existing: number | null,
  d: AddComicDeps,
): Promise<number> {
  const id = existing ?? (await d.create(request)).id
  if (i.way === 'link') await d.importLink(i.link.trim(), id)
  else await d.upload(id, i.files)
  return id
}

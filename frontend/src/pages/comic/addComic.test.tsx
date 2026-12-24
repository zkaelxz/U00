import { zipSync } from 'fflate'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import { AddComicDialog } from './AddComicDialog'
import { addComic, canAdd, cbzPages, folderPages, startPrefs, type AddComicDeps, type AddComicInput } from './addComicLogic'

const file = (name: string) => new File(['x'], name)
const input = (over: Partial<AddComicInput> = {}): AddComicInput => ({ title: 'Solo', way: 'link', link: '', files: [], ...over })

describe('canAdd', () => {
  it("needs a title and the chosen way's input", () => {
    expect(canAdd(input({ title: ' ', link: 'https://a.example/x' }))).toBe(false)
    expect(canAdd(input())).toBe(false)
    expect(canAdd(input({ link: 'not a link' }))).toBe(false)
    expect(canAdd(input({ link: ' https://a.example/x ' }))).toBe(true)
    expect(canAdd(input({ way: 'images' }))).toBe(false)
    expect(canAdd(input({ way: 'images', files: [file('1.png')] }))).toBe(true)
    expect(canAdd(input({ way: 'file', files: [file('a.cbz')] }))).toBe(true)
    expect(canAdd(input({ way: 'folder', files: [file('1.png')] }))).toBe(true)
  })
})

describe('cbzPages', () => {
  it('keeps images in reading order and skips folders and metadata', () => {
    const bytes = zipSync({
      'ch/page10.jpg': new Uint8Array([1]),
      'ch/page9.png': new Uint8Array([2]),
      'ch/page2.webp': new Uint8Array([3]),
      'ch/ComicInfo.xml': new Uint8Array([4]),
      '__MACOSX/ch/page1.jpg': new Uint8Array([5]),
      'ch/.hidden.png': new Uint8Array([6]),
    })
    expect(cbzPages(bytes).map((f) => f.name)).toEqual(['page2.webp', 'page9.png', 'page10.jpg'])
  })
  it('skips the thumbnails a NAS or a Mac left in the zip, at any depth, but not a title folder that starts with a dot', () => {
    const bytes = zipSync({
      './.hack/01.jpg': new Uint8Array([1]),
      '.hack/02.jpg': new Uint8Array([2]),
      '.hack/@eaDir/01.jpg/SYNOPHOTO_THUMB_XL.jpg': new Uint8Array([3]),
      '#recycle/03.jpg': new Uint8Array([4]),
      'Book/.@__thumb/default05.jpg': new Uint8Array([7]),
      'Book/__MACOSX/ch/._01.jpg': new Uint8Array([5]),
      'Book/__MACOSX/ch/04.jpg': new Uint8Array([6]),
    })
    expect(cbzPages(bytes).map((f) => f.name).sort()).toEqual(['01.jpg', '02.jpg'])
  })
  it('tells the folders apart in a zip that has "\\" between them, as some Windows tools write it', () => {
    const bytes = zipSync({
      'Book\\01.jpg': new Uint8Array([1]),
      'Book\\@eaDir\\01.jpg\\SYNOPHOTO_THUMB_XL.jpg': new Uint8Array([2]),
      'Book\\._01.jpg': new Uint8Array([3]),
    })
    expect(cbzPages(bytes).map((f) => f.name)).toEqual(['01.jpg'])
  })
  it('refuses an archive whose images unpack to more than the limit, before unpacking any', () => {
    const bytes = zipSync({ 'a.png': new Uint8Array(600), 'b.png': new Uint8Array(600) })
    expect(() => cbzPages(bytes, 1000)).toThrow(/more than \d+ GB/)
    expect(cbzPages(bytes, 1200)).toHaveLength(2)
  })
  it('counts only the images toward the limit', () => {
    const bytes = zipSync({ 'a.png': new Uint8Array(600), 'notes.txt': new Uint8Array(5000) })
    expect(cbzPages(bytes, 1000)).toHaveLength(1)
  })
  it('is empty for an archive with no images', () => {
    expect(cbzPages(zipSync({ 'a.txt': new Uint8Array([1]) }))).toEqual([])
  })
})

describe('startPrefs', () => {
  it('reads in the chosen mode with the fit that goes with it', () => {
    expect(startPrefs('manga', 'vertical')).toMatchObject({ mode: 'vertical', fit: 'width', rtl: true })
    expect(startPrefs('manhwa', 'paged')).toMatchObject({ mode: 'paged', fit: 'height', rtl: false })
  })
})

describe('addComic', () => {
  const deps = () => ({
    create: vi.fn().mockResolvedValue({ id: 5 }),
    importLink: vi.fn().mockResolvedValue({ job_id: 'sourceimport_5' }),
    upload: vi.fn().mockResolvedValue({ added: 2 }),
  })
  const run = (i: AddComicInput, existing: number | null, d: ReturnType<typeof deps>) =>
    addComic(i, { source_language: 'ko', title_en: 'Solo', media_type: 'manhwa' }, existing, d as unknown as AddComicDeps)

  it('imports a link into the new title', async () => {
    const d = deps()
    expect(await run(input({ link: 'https://a.example/x' }), null, d)).toBe(5)
    expect(d.importLink).toHaveBeenCalledWith('https://a.example/x', 5)
    expect(d.upload).not.toHaveBeenCalled()
  })
  it('uploads images or CBZ pages into the new title', async () => {
    const d = deps()
    const files = [file('1.png')]
    await run(input({ way: 'images', files }), null, d)
    expect(d.upload).toHaveBeenCalledWith(5, files)
    expect(d.importLink).not.toHaveBeenCalled()
  })
  it('retries into the title an earlier try made', async () => {
    const d = deps()
    d.importLink.mockRejectedValueOnce(new Error('blocked'))
    await expect(run(input({ link: 'https://a.example/x' }), null, d)).rejects.toThrow('blocked')
    expect(await run(input({ link: 'https://a.example/x' }), 5, d)).toBe(5)
    expect(d.create).toHaveBeenCalledTimes(1)
  })
})

describe('AddComicDialog', () => {
  it('shows the three ways in, the reading mode and a disabled Add', () => {
    const html = renderToStaticMarkup(<AddComicDialog open onClose={() => {}} />)
    for (const t of ['Add a Comic', 'Link', 'Images', 'CBZ', 'Reading mode', 'Vertical scroll', 'One page at a time']) {
      expect(html).toContain(t)
    }
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Add<\/button>/)
  })
  it('the Read translated form takes only a chapter link and offers Read translated', () => {
    const html = renderToStaticMarkup(<AddComicDialog open readTranslated onClose={() => {}} />)
    expect(html).toContain('Chapter link')
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Read translated<\/button>/)
    for (const t of ['Images', 'CBZ', 'Reading mode']) expect(html).not.toContain(t)
  })
  it('draws nothing while closed', () => {
    expect(renderToStaticMarkup(<AddComicDialog open={false} onClose={() => {}} />)).not.toContain('Reading mode')
  })
})

describe('folderPages', () => {
  const inFolder = (path: string) => {
    const f = file(path.split('/').pop()!)
    Object.defineProperty(f, 'webkitRelativePath', { value: path })
    return f
  }

  it('keeps only images, in reading order across subfolders, under collision-free names', () => {
    const picked = [
      inFolder('Book/ch2/01.png'), inFolder('Book/ch1/10.jpg'), inFolder('Book/ch1/9.JPG'),
      inFolder('Book/notes.txt'), inFolder('Book/.hidden/1.png'), inFolder('Book/ch1/.DS_Store.png'),
    ]
    expect(folderPages(picked).map((f) => f.name)).toEqual(['0001.jpg', '0002.jpg', '0003.png'])
  })

  it('leaves out what a NAS, macOS and Windows keep beside the pictures', () => {
    const picked = [
      'Book/01.jpg', 'Book/@eaDir/01.jpg/SYNOPHOTO_THUMB_XL.jpg', 'Book/ch1/@eaDir/01.jpg/SYNOPHOTO_THUMB_M.jpg',
      'Book/#recycle/01.jpg', 'Book/@Recycle/01.jpg', 'Book/#snapshot/01.jpg', 'Book/.@__thumb/default01.jpg',
      'Book/@Recently-Snapshot/01.jpg', 'Book/$RECYCLE.BIN/01.jpg', 'Book/._01.jpg',
    ].map(inFolder)
    expect(folderPages(picked).map((f) => f.name)).toEqual(['0001.jpg'])
  })

  it('takes the folder that was picked whatever its name', () => {
    expect(folderPages(['#recycle/01.jpg', '#recycle/@eaDir/01.jpg'].map(inFolder))).toHaveLength(1)
    expect(folderPages(['.hack/01.jpg', '.hack/.trash/02.jpg'].map(inFolder))).toHaveLength(1)
  })

  it('gives nothing for a folder without images', () => {
    expect(folderPages([inFolder('Book/readme.md')])).toEqual([])
  })
})

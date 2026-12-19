/*
 * Which parts of the user guide are about the main PC only, or about a feature that can be switched
 * off. Kept free of imports: the build reads it to write the guide index the server answers from, so
 * the app and the server leave out the same parts. A tag covers the sections and topics under it.
 */
export interface GuideTag {
  /** Installing, keys, the Windows service: left out for someone who is away from the PC. */
  pcOnly?: boolean
  /** A switch name from lib/features.py: left out while that feature is off. */
  feature?: 'jellyfin' | 'sources' | 'extension'
}

export const GUIDE_TAGS: Record<string, GuideTag> = {
  'library/browser-extension': { feature: 'extension' },
  'library/the-sources-page': { feature: 'sources' },
  'library/when-a-source-or-a-lookup-fails': { feature: 'sources' },
  'library/fetching-from-js-heavy-sites': { feature: 'sources' },
  'operations/if-hugging-face-is-unreachable': { pcOnly: true },
  'operations/gpu-transcription-failures-cublas64-12-dll-is-not-found': { pcOnly: true },
  'operations/sharing-the-pc-with-other-programs-keep-free-memory': { pcOnly: true },
  'operations/gpu-pytorch-nvidia': { pcOnly: true },
  'operations/testing': { pcOnly: true },
  'setup/user-guide-setup': { pcOnly: true },
}

// Feather-style 24px paths, keyed by registry label. Labels stay the accessible names when the rail is collapsed.
const ICONS: Record<string, string> = {
  Library: 'm16 6 4 14M12 6v14M8 8v12M4 4v16',
  Online: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18',
  'Library tools': 'M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.5-.5-.5-2.5z',
  // An inbox tray for what arrived, not a download.
  Updates: 'M22 12h-6l-2 3h-4l-2-3H2M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z',
  // A clock for what was opened, not a timer or a schedule.
  History: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 2',
  Add: 'M12 5v14M5 12h14',
  'Text': 'M4 5h8M8 3v2M5 9c1 3 4 6 7 7M11 5c0 5-3 9-7 11M13 21l4-10 4 10M14.5 18h5',
  // A checklist, not the header's plain Jobs list.
  Jobs: 'm3 17 2 2 4-4M3 7l2 2 4-4M13 6h8M13 12h8M13 18h8',
  // A sound wave, not the Diagnostics pulse.
  Live: 'M2 10v3M6 6v11M10 3v18M14 8v7M18 5v13M22 10v3',
  Settings: 'M9.9 4.8 L10.4 2.1 L13.6 2.1 L14.1 4.8 L15.6 5.4 L17.9 3.9 L20.1 6.1 L18.6 8.4 L19.2 9.9 L21.9 10.4 L21.9 13.6 L19.2 14.1 L18.6 15.6 L20.1 17.9 L17.9 20.1 L15.6 18.6 L14.1 19.2 L13.6 21.9 L10.4 21.9 L9.9 19.2 L8.4 18.6 L6.1 20.1 L3.9 17.9 L5.4 15.6 L4.8 14.1 L2.1 13.6 L2.1 10.4 L4.8 9.9 L5.4 8.4 L3.9 6.1 L6.1 3.9 L8.4 5.4zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  'People and access': 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75',
  // A pulse line, not the Live sound wave.
  Diagnostics: 'M3 12h4l3-8 4 16 3-8h4',
  'Benchmark Lab': 'M10 3v6L4 19a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3l-6-10V3M9 3h6',
}

/** The path for a registry label's icon (Library's for an unknown one). */
export const navIconPath = (label: string): string => ICONS[label] ?? ICONS.Library


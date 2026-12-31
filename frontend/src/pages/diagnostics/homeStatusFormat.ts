import type { HomeServiceEntry, ResourceReadings } from '../../types/diagnostics'

/** "Media: 8096" per line, the form the editor shows and reads back. */
export const servicesToText = (services: HomeServiceEntry[]) => services.map((s) => `${s.name}: ${s.port}`).join('\n')

/** Null (with the bad line) when a line is not "Name: port". */
export function parseServices(text: string): { services: { name: string; port: number }[] } | { bad: string } {
  const services: { name: string; port: number }[] = []
  for (const line of text.split('\n').map((l) => l.trim()).filter(Boolean)) {
    const m = /^(.{1,40}?)\s*:\s*(\d{1,5})$/.exec(line)
    const port = m ? Number(m[2]) : 0
    if (!m || port < 1 || port > 65535) return { bad: line }
    services.push({ name: m[1], port })
  }
  return { services }
}

export function heavyJobText(status: Pick<ResourceReadings, 'heavy_job'>): string {
  const job = status.heavy_job
  if (!job) return 'Free: no heavy job is running.'
  const mins = job.running_seconds == null ? '' : `, running ${Math.max(1, Math.round(job.running_seconds / 60))} min`
  return `${job.name} (needs ${job.need_gb} GB${mins})`
}

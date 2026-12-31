import { describe, expect, it } from 'vitest'

import { heavyJobText, parseServices, servicesToText } from './homeStatusFormat'

describe('homeStatusFormat', () => {
  it('reads Name: port lines and refuses a bad one', () => {
    expect(parseServices('Media: 8096\n\n Files :443 ')).toEqual({ services: [{ name: 'Media', port: 8096 }, { name: 'Files', port: 443 }] })
    expect(parseServices('Media')).toEqual({ bad: 'Media' })
    expect(parseServices('Media: 0')).toEqual({ bad: 'Media: 0' })
    expect(parseServices('Media: 70000')).toEqual({ bad: 'Media: 70000' })
  })
  it('round-trips the list', () => {
    const services = [{ name: 'Media', port: 8096, up: true }]
    expect(parseServices(servicesToText(services))).toEqual({ services: [{ name: 'Media', port: 8096 }] })
  })
  it('says when the line is free or held', () => {
    expect(heavyJobText({ heavy_job: null, services: [] })).toMatch(/Free/)
    expect(heavyJobText({ heavy_job: { name: 'run-x', need_gb: 8, running_seconds: 600 }, services: [] })).toBe('run-x (needs 8 GB, running 10 min)')
  })
})

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SourceDetail, SourceStageHealth } from '../../types/sources'
import { StageHealth } from './StageHealth'

const stage = (name: SourceStageHealth['stage'], over: Partial<SourceStageHealth> = {}): SourceStageHealth => ({
  stage: name, light: null, last_success: null, last_failure: null, last_error_category: null, ...over,
})
const STAGES = [
  stage('search', { light: 'green', last_success: Date.now() / 1000 - 7200 }),
  stage('pages', { light: 'red', last_failure: Date.now() / 1000 - 300, last_error_category: 'site_down' }),
]
const show = (over: Partial<SourceDetail> = {}, readOnly = false, stages: SourceStageHealth[] | undefined = STAGES) =>
  renderToStaticMarkup(
    <StageHealth
      detail={{ name: 'alpha', display_name: 'Alpha', enabled: true, health_detail: { stages, retry_after: null }, ...over } as SourceDetail}
      readOnly={readOnly}
      onHealth={() => {}}
    />,
  )

describe('StageHealth', () => {
  it('says which part works and which fails, when and why', () => {
    const text = show().replace(/<[^>]+>/g, '|').replace(/\|+/g, '|')
    expect(text).toContain('|Search|Working|Last worked 2 h ago|')
    expect(text).toContain('|Chapter pages|Failing|Last failed 5 min ago (site error)|')
    expect(text).toContain('|Check now|')
  })

  it('is a record only away from the PC, and where no plain request may be sent', () => {
    for (const html of [show({}, true), show({ needs_browser: true }), show({ enabled: false })]) {
      expect(html).toContain('Chapter pages')
      expect(html).not.toContain('Check now')
    }
  })

  it('shows nothing for a site with no such parts', () => {
    expect(show({}, false, [])).toBe('')
  })
})

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { ApiError } from '../../api/client'
import { SetupReadFailed } from './SetupReadFailed'

describe('SetupReadFailed', () => {
  it('shows why the Setup check failed, with a Retry button', () => {
    const html = renderToStaticMarkup(
      <SetupReadFailed error={new ApiError(0, { code: 'timeout', message: 'The Baihe API did not answer in time.' }, 'GET')} onRetry={() => undefined} />,
    )
    expect(html).toContain('role="alert"')
    expect(html).toContain('Retry')
  })
})

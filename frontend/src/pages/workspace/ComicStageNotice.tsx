import { ButtonLink } from '../../components/Button'
import { Card } from '../../components/Card'
import { routeHref } from '../../router'

export function ComicStageNotice({ id }: { id: number }) {
  return (
    <Card as="section" aria-label="Comic title" className="comic-stage-notice">
      <p>Comics are translated bubble by bubble in the reader, not as text lines.</p>
      <ButtonLink href={routeHref({ name: 'comic', id, page: null })} variant="primary" className="comic-open-scanlate" data-testid="open-in-scanlate">
        Start reading
      </ButtonLink>
      <ButtonLink href={routeHref({ name: 'drama', id, stage: 'translate', tab: 'glossary' })} data-testid="open-comic-glossary">
        Glossary and characters
      </ButtonLink>
      <ButtonLink href={routeHref({ name: 'drama', id, stage: 'translate', tab: 'characters' })} data-testid="open-comic-cast">
        Cast
      </ButtonLink>
    </Card>
  )
}

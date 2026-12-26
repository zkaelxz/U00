/*
 * The Add page: one box for a name (searched in Sources) or a link, a file, or a title made by hand.
 */
import { PageShell } from '../components/PageShell'
import { PAGE_NAMES } from '../nav/navItems'
import { AddBox } from './makeSubtitles/AddBox'

export default function MakeSubtitlesPage({ link = null }: { link?: string | null }) {
  return (
    <PageShell
      width="wide"
      title={PAGE_NAMES.add}
      label={`${PAGE_NAMES.add} page`}
      meta={`Add a video link, a file or a title by hand. A name opens ${PAGE_NAMES.browse}.`}
    >
      <AddBox initialLink={link} />
    </PageShell>
  )
}

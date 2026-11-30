import { useEffect, useState } from 'react'

import { getBackupSettings } from '../../api/backups'
import { Section } from '../../components/Section'
import { BackupBlock, RestoreBlock, UserBackup } from '../libraryAdmin/AdminBlocks'
import { SnapshotBlock } from '../libraryAdmin/SnapshotBlock'
import { formatWhen } from '../backupsFormat'
import { AutoBackupBlock } from './AutoBackupBlock'
import { TabCard } from './TabCard'

/** "Backup and restore", in the order people use them: back up, restore, then the automatic backups (schedule) and their copies. PC only. */
export function BackupTab() {
  // A finished backup adds a copy, so the copies list below the schedule reloads.
  const [copiesVersion, setCopiesVersion] = useState(0)
  return (
    <>
      <AutoBackupStatusLine reloadKey={copiesVersion} />
      <TabCard card="backup">
        <BackupBlock />
        <Section title="Back up one person's items" summary="Only their titles and series, to move to their own install">
          <UserBackup />
        </Section>
      </TabCard>
      <TabCard card="restore"><RestoreBlock /></TabCard>
      <TabCard card="auto-backup"><AutoBackupBlock onBackupFinished={() => setCopiesVersion((v) => v + 1)} /></TabCard>
      <TabCard card="auto-copies"><SnapshotBlock reloadKey={copiesVersion} /></TabCard>
    </>
  )
}

/** The one line that tells whether automatic backups are working, in place of a heading that only named the tab. */
function AutoBackupStatusLine({ reloadKey }: { reloadKey: number }) {
  const [text, setText] = useState<string | null>(null)
  useEffect(() => {
    let live = true
    getBackupSettings().then(
      (s) => {
        if (!live) return
        const last = formatWhen(s.last_run_at)
        setText(!s.enabled ? 'Automatic backups are off' : last ? `Last automatic backup: ${last}` : 'No automatic backup yet')
      },
      // The status is a convenience; the cards below still show the real state and its errors.
      () => live && setText(null),
    )
    return () => {
      live = false
    }
  }, [reloadKey])
  return <p className="tools-status-line muted" role="status" data-testid="backup-tab-status">{text ?? 'Backup and restore'}</p>
}

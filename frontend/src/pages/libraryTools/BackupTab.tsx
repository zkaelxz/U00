import { useState } from 'react'

import { Section } from '../../components/Section'
import { BackupBlock, RestoreBlock, UserBackup } from '../libraryAdmin/AdminBlocks'
import { SnapshotBlock } from '../libraryAdmin/SnapshotBlock'
import { AutoBackupBlock } from './AutoBackupBlock'
import { TabCard } from './TabCard'

/** "Backup and restore", in the order people use them: back up, restore, then the automatic backups (schedule) and their copies. PC only. */
export function BackupTab() {
  // A finished backup adds a copy, so the copies list below the schedule reloads.
  const [copiesVersion, setCopiesVersion] = useState(0)
  return (
    <>
      <h2 className="tools-group-title">Backup and restore</h2>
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

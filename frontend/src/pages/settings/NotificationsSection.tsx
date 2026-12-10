/*
 * Settings > Connections > Notifications: push a short message to Discord and/or
 * ntfy when a background job finishes or fails, or new chapters are found.
 * "What to send" switches pick which of those events are pushed. PC only. The saved
 * addresses are secrets: the inputs are never pre-filled and the page only
 * ever learns "configured: yes/no". A typed address lives in this
 * component's state until it is sent, then is dropped.
 *
 * Layout (UI refresh §3.12): a Card with the notify switch on top, then one row per channel
 * (name, Set/Missing badge, "Set up"/"Replace" opening its form in place).
 * There is no separate on/off: a channel is on once its address is saved.
 */
import { useEffect, useState, type ReactNode } from 'react'

import {
  clearNotificationChannel,
  getNotificationStatus,
  sendTestNotification,
  setNotificationCategories,
  setNotificationChannel,
} from '../../api/notifications'
import { getPcMode, loadPcMode } from '../../api/pcOnly'
import { Badge } from '../../components/Badge'
import { Card } from '../../components/Card'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { HelpTip } from '../../components/HelpTip'
import { Toggle } from '../../components/Toggle'
import { useReadiness } from '../../hooks/useReadiness'
import { buttonClass } from '../../components/uiClasses'
import { NeedsInstall } from '../readiness/NeedsInstall'
import { notifyNeed } from '../readiness/needs'
import type { NotificationChannel, NotificationStatus } from '../../types/notifications'
import { SAVED_ON_PC_NOTE } from './preferences'
import {
  CATEGORIES,
  ALERTS_INTRO,
  CATEGORIES_NOTE,
  CHANNELS,
  PC_NAME_HELP,
  type CategoryField,
  categoryChange,
  isConfigured,
  notificationErrorMessage,
  notificationSummary,
  testResultText,
} from './notifications'

const TITLE = 'Notifications'

// `notifyToggle` is the "notify me when a job finishes" switch, which belongs with the channels it notifies through.
export function NotificationsSection({ notifyToggle, popupOn }: { notifyToggle: ReactNode; popupOn: boolean }) {
  return <NotificationControls notifyToggle={notifyToggle} popupOn={popupOn} />
}

function NotificationControls({ notifyToggle, popupOn }: { notifyToggle: ReactNode; popupOn: boolean }) {
  const [status, setStatus] = useState<NotificationStatus | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [testing, setTesting] = useState(false)
  const [testNote, setTestNote] = useState<string | null>(null)
  const [open, setOpen] = useState<NotificationChannel | null>(null)
  const [savingCategory, setSavingCategory] = useState(false)
  const { readiness } = useReadiness()
  const popupNeed = notifyNeed(readiness)

  // Wait for /api/meta first, so a viewer away from the PC makes no calls here.
  useEffect(() => {
    let live = true
    void loadPcMode().then(() => {
      if (!live || getPcMode() === 'remote') return
      getNotificationStatus().then(
        (s) => live && setStatus(s),
        (e: unknown) => live && setError(e),
      )
    })
    return () => {
      live = false
    }
  }, [])

  const anyConfigured = !!status && CHANNELS.some((c) => isConfigured(status, c.channel))

  const sendTest = () => {
    setTesting(true)
    setTestNote(null)
    sendTestNotification().then(
      (r) => {
        setTestNote(testResultText(r) || 'Nothing is set up yet.')
        setTesting(false)
      },
      (e: unknown) => {
        setTestNote(notificationErrorMessage(e))
        setTesting(false)
      },
    )
  }

  // Saves at once; shows the new value while saving and rolls back on error.
  const setCategory = (field: CategoryField, next: boolean) => {
    if (!status) return
    const previous = status[field]
    setSavingCategory(true)
    setError(null)
    setStatus((cur) => (cur ? { ...cur, [field]: next } : cur))
    setNotificationCategories(categoryChange(field, next)).then(
      (s) => {
        setStatus(s)
        setSavingCategory(false)
      },
      (e: unknown) => {
        setStatus((cur) => (cur ? { ...cur, [field]: previous } : cur))
        setError(e)
        setSavingCategory(false)
      },
    )
  }

  return (
    <Card
      title={TITLE}
      meta={notificationSummary(status, popupOn)}
      aria-label={TITLE}
      actions={
        status && (
          <>
            <button type="button" className={buttonClass('secondary', 'sm')} disabled={testing || !anyConfigured} onClick={sendTest}>
              {testing ? 'Sending…' : 'Send test'}
            </button>
            <HelpTip label="Alerts" id="notify-intro-tip">
              {ALERTS_INTRO}
              {!anyConfigured && ' Set up Discord or ntfy first to send a test.'}
            </HelpTip>
          </>
        )
      }
    >
      {notifyToggle}
      {popupNeed && <NeedsInstall need={popupNeed} />}
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true }} />
      {!status ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <>
          <ul className="status-list" aria-label="Notification channels">
            {CHANNELS.map((c) => {
              const configured = isConfigured(status, c.channel)
              const expanded = open === c.channel
              return (
                <li key={c.channel}>
                  <div className="status-row">
                    <span className="status-row-name">{c.label}</span>
                    <span data-testid={`notify-${c.channel}`}>
                      <Badge tone={configured ? 'ok' : 'neutral'}>{configured ? 'Set' : 'Missing'}</Badge>
                    </span>
                    <button
                      type="button"
                      className={buttonClass(expanded ? 'ghost' : 'secondary', 'sm')}
                      aria-expanded={expanded}
                      aria-label={expanded ? `Close ${c.label}` : `${configured ? 'Replace' : 'Set up'} ${c.label}`}
                      onClick={() => setOpen(expanded ? null : c.channel)}
                    >
                      {expanded ? 'Close' : configured ? 'Replace' : 'Set up'}
                    </button>
                  </div>
                  {expanded && (
                    <ChannelForm
                      channel={c.channel}
                      configured={configured}
                      ntfyAllowLocal={status.ntfy_allow_local}
                      onResult={(channel, ok) =>
                        setStatus((cur) =>
                          cur ? { ...cur, [channel === 'discord' ? 'discord_configured' : 'ntfy_configured']: ok } : cur,
                        )
                      }
                    />
                  )}
                </li>
              )
            })}
          </ul>
          <p className="muted" role="status" data-testid="notify-test-result">
            {testNote ?? ''}
          </p>
          <div className="settings-group" role="group" aria-labelledby="notify-categories-title">
            <div className="settings-group-title">
              <h2 className="settings-subhead subhead" id="notify-categories-title">
                What to send
              </h2>
              <HelpTip label="What to send" id="notify-categories-tip">{CATEGORIES_NOTE}</HelpTip>
            </div>
            <div className="setting-list">
              {CATEGORIES.map((c) => (
                <Field key={c.field} label={c.label} help={c.help}>
                  <Toggle
                    checked={status[c.field]}
                    disabled={savingCategory}
                    onChange={(next) => setCategory(c.field, next)}
                  />
                </Field>
              ))}
            </div>
          </div>
          <PcNameField status={status} onSaved={setStatus} onError={setError} />
        </>
      )}
    </Card>
  )
}

// Saved when the field is left, not on every keystroke: each save is a request, and a
// half-typed name would otherwise reach Discord.
function PcNameField({
  status,
  onSaved,
  onError,
}: {
  status: NotificationStatus
  onSaved: (s: NotificationStatus) => void
  onError: (e: unknown) => void
}) {
  const [draft, setDraft] = useState(status.pc_name)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const changed = draft.trim() !== status.pc_name
  const save = () => {
    if (!changed || busy) return
    setBusy(true)
    setNotificationCategories({ pc_name: draft.trim() }).then(
      (s) => {
        onSaved(s)
        setDraft(s.pc_name)
        setSaved(true)
        setBusy(false)
      },
      (e: unknown) => {
        onError(e)
        setBusy(false)
      },
    )
  }
  return (
    <Field label="PC name" help={PC_NAME_HELP}>
      <div className="settings-actions">
        <input
          type="text"
          autoComplete="off"
          spellCheck={false}
          maxLength={40}
          value={draft}
          placeholder={status.pc_name_default || 'This PC'}
          disabled={busy}
          onChange={(e) => {
            setDraft(e.target.value)
            setSaved(false)
          }}
          onBlur={save}
          onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
        />
        <span className="muted" role="status">{saved ? 'Saved' : ''}</span>
      </div>
    </Field>
  )
}

type FormProps = {
  channel: NotificationChannel
  configured: boolean
  ntfyAllowLocal: boolean
  onResult: (channel: NotificationChannel, configured: boolean) => void
}

function ChannelForm({ channel, configured, ntfyAllowLocal, onResult }: FormProps) {
  const meta = CHANNELS.find((c) => c.channel === channel)!
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [fieldError, setFieldError] = useState<string | null>(null)

  const run = (call: () => Promise<{ configured: boolean }>, done: (configured: boolean) => string) => {
    setBusy(true)
    setNotice(null)
    setFieldError(null)
    setDraft('') // the request already holds the value; drop it now
    call().then(
      (r) => {
        onResult(channel, r.configured)
        setNotice(done(r.configured))
        setBusy(false)
      },
      (e: unknown) => {
        setFieldError(notificationErrorMessage(e))
        setBusy(false)
      },
    )
  }

  const save = () => {
    const value = draft.trim()
    if (!value) return
    run(
      () => setNotificationChannel(channel, value),
      (ok) => (ok ? 'Saved.' : 'Saved, but it is not being picked up.'),
    )
  }

  const clear = () =>
    run(
      () => clearNotificationChannel(channel),
      (ok) => (ok ? 'Removed from .env, but a system environment variable still sets it.' : 'Cleared.'),
    )

  return (
    <div className="status-form">
      <Field label={meta.field} help={meta.help} error={fieldError}>
        <input
          type="password"
          autoComplete="off"
          spellCheck={false}
          value={draft}
          placeholder={configured ? 'Type a new address to replace the saved one' : meta.placeholder}
          disabled={busy}
          autoFocus
          onChange={(e) => {
            setDraft(e.target.value)
            setNotice(null)
            setFieldError(null)
          }}
        />
      </Field>
      <p className="settings-note">{SAVED_ON_PC_NOTE}</p>
      {channel === 'ntfy' && (
        <p className="settings-note" data-testid="ntfy-local-note">
          {ntfyAllowLocal
            ? 'A local ntfy server (on this PC or your home network) is allowed.'
            : 'A local ntfy server needs BAIHE_NTFY_ALLOW_LOCAL=1 in .env on the Baihe PC.'}
        </p>
      )}
      <div className="settings-actions">
        <ConfirmButton
          label="Save…"
          ariaLabel={`Save ${meta.label} address`}
          verb="save"
          tone="primary"
          name={`${meta.label} address`}
          busy={busy}
          disabled={!draft.trim()}
          onConfirm={save}
        />
        <ConfirmButton
          label="Clear…"
          ariaLabel={`Clear ${meta.label} address`}
          verb="clear"
          name={`${meta.label} address`}
          busy={busy}
          disabled={!configured}
          onConfirm={clear}
        />
      </div>
      {notice && (
        <p className="muted" role="status">
          {notice}
        </p>
      )}
    </div>
  )
}

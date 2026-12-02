import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react'

import { checkPackageUpdates, getGpuTorch, getInstallPresets, installDependency, planUpgrade, planUpgradeOutdated, setupGpuTorch, upgradeDependency, upgradeOutdated } from '../../api/diagnostics'
import { getCudaRuntimeStatus, getUpgradeCheck, testUpgrade } from '../../api/diagnosticsInstalls'
import { cancelPendingInstall, queueOutdatedUpdate, queueRepair, dismissInstallResult, getPendingInstall } from '../../api/pendingInstall'
import { Badge } from '../../components/Badge'
import { HelpTip } from '../../components/HelpTip'
import { WarnBar } from '../../components/WarnBar'
import { ErrorBanner } from '../../components/ErrorBanner'
import { ButtonLink } from '../../components/Button'
import { ConfirmButton } from '../../components/ConfirmButton'
import { Section } from '../../components/Section'
import { capFirst } from '../../labels'
import { buttonClass } from '../../components/uiClasses'
import { usePcPendingNote, type PcMode } from '../../hooks/usePcOnly'
import type { PendingInstallStatus } from '../../types/pendingInstall'
import type {
  DiagnosticsInstallPresets, DiagnosticsInstallTask, DiagnosticsOverview, DiagnosticsPackageInfo, DiagnosticsPackageUpdate,
  DiagnosticsPackageUpdates, DiagnosticsTorchVariant,
} from '../../types/diagnostics'
import { splitDependencies } from '../diagnosticsFormat'
import {
  LOST_CONTACT_INSTALL, adminErrorText, busyLine, installBlockedReason, installConfirmLabel, installResultText,
  isInstallable, useDetailsOpen, type AdminBusy,
} from './diagnosticsAdmin'
import { GpuTorchPanel } from './GpuTorchPanel'
import { pendingKeys } from './installPlan'
import { PendingInstallBanner } from './PendingInstall'
import { useInstallPlan } from './useInstallPlan'
import { usePickedPackage } from './usePickedPackage'
import { setupConfirmLabel, verifyText } from './gpuTorch'
import { InstallProgress } from './InstallProgress'
import { GPU_TORCH_SIZE } from '../readiness/needs'
import { cancelledText, runInstallJob } from './installJob'
import { canUpdate, updateLine, updatesSummary, versionLabel } from './packageUpdates'
import { strandedTest } from './upgradeTestText'
import { UpgradeTestResult } from './UpgradeTest'
import { testConfirmLabel } from './upgradeTestText'
import { useServerJobStatus } from './useServerJobStatus'
import {
  belowMinText, firstHint, minVersionText, missingTranscription, optionalMissingText, packageSizeText, roleLabel, safeSourceUrl,
  groupsNeedingInstallFirst, INSTALL_ALL_NOTE, installAllTask, taskConfirmLabel, taskGroupSummary, taskNotes, taskOutput, taskResultText, taskStatus,
  taskTone, updateOutdatedLabel, updateOutdatedText,
  type TaskRunResult,
} from './installPresets'

// The two NVIDIA wheels that only back up the CUDA files GPU PyTorch already carries.
const CUDA_RUNTIME_PACKAGES = ['nvidia-cublas-cu12', 'nvidia-cudnn-cu12']

type Kind = 'install' | 'upgrade'
export type Outcome =
  // text: a task install's own summary line (otherwise installResultText).
  | { kind: Kind; name: string; ok: boolean; output: string[]; hint?: string | null; text?: string }
  | { kind: Kind; name: string; error: unknown }

/**
 * "Packages": optional packages with Install… / Upgrade… (PC only). An
 * install, an upgrade (each previewed first) and the PyTorch setup are a
 * server job with progress and Cancel; every admin button on the page waits for it.
 */
export function PackagesSection({ overview, pc, jobsActive, busy, onBusy, onChanged, onOpenChange, onJobStarted, onQueuedChange, openSignal, pickPackage }: {
  overview: DiagnosticsOverview
  pc: PcMode
  jobsActive: boolean
  busy: AdminBusy
  onBusy: (b: AdminBusy) => void
  // An install or upgrade finished: refetch the overview and setup checks.
  onChanged: () => void
  onOpenChange: (open: boolean) => void
  // "Test first" started a server job: refresh the jobs list.
  onJobStarted: () => void
  // How many installs wait for the next start (drives the tab's attention badge).
  onQueuedChange: (count: number) => void
  openSignal: number
  // A package a link picked (route.pkg): its row is opened and focused once the rows are there.
  pickPackage?: string
}) {
  const [openRef, open] = useDetailsOpen()
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const reasonId = useId()
  const runningId = useId()
  const tasksId = useId()
  // Install/Upgrade only once /api/meta says this is the main PC.
  const local = pc === 'local'
  const pending = usePcPendingNote(pc)
  // Jobs are polled only while this is open and the buttons can be used.
  const watching = open && local
  useEffect(() => {
    onOpenChange(watching)
    return () => onOpenChange(false)
  }, [watching, onOpenChange])

  // Presets are optional extras (sizes, links, tasks); the lists work without them.
  const [presets, setPresets] = useState<DiagnosticsInstallPresets | null>(null)
  const loadPresets = useCallback(() => {
    getInstallPresets().then(setPresets, () => undefined)
  }, [])
  useEffect(() => loadPresets(), [loadPresets])
  // The server re-checks where Whisper can find cuBLAS and cuDNN; "not missing" means GPU PyTorch (or an earlier install) already supplies them, or there is no NVIDIA GPU to use them.
  const [cudaNotNeeded, setCudaNotNeeded] = useState(false)
  useEffect(() => {
    let live = true
    getCudaRuntimeStatus().then((s) => live && setCudaNotNeeded(!s.missing), () => undefined)
    return () => { live = false }
  }, [])
  const [gpuKey, setGpuKey] = useState(0)
  const changed = () => {
    onChanged()
    loadPresets()
    setGpuKey((k) => k + 1)
  }
  const info = (name: string): DiagnosticsPackageInfo | undefined => presets?.packages[name]
  const torchInstalled = !!overview.dependencies.torch?.installed

  // Installs waiting for the next start, and how the last one went.
  const [queuedStatus, setQueuedStatus] = useState<PendingInstallStatus | null>(null)
  // A failed cancel or dismiss leaves the banner (and the install) in place, so say so.
  const [queuedError, setQueuedError] = useState<unknown>(null)
  const loadQueued = useCallback(() => {
    getPendingInstall().then((s) => {
      setQueuedStatus(s)
      setQueuedError(null)
    }, setQueuedError)
  }, [])
  useEffect(() => {
    if (pc === 'local') loadQueued()
  }, [pc, loadQueued])
  const queued = pendingKeys(queuedStatus)
  const queuedCount = queued.size
  useEffect(() => onQueuedChange(queuedCount), [queuedCount, onQueuedChange])
  const { planned, withPlan, view: planView } = useInstallPlan({
    onChecking: (label) => {
      setOutcome(null)
      onBusy({ kind: 'install', name: `Checking what ${label} will change` })
    },
    onChecked: () => onBusy(null),
    onQueued: (label) => {
      setOutcome({ kind: 'install', name: label, ok: true, output: [], text: `${label} is queued. It installs when you restart Baihe.` })
      loadQueued()
    },
    onQueueFailed: (label, e) => setOutcome({ kind: 'install', name: label, error: e }),
  })

  // An open plan holds the install buttons: a second install would swap the plan under a ticked "I understand".
  const blocked = installBlockedReason(jobsActive, busy) ?? (planned ? 'Close the install preview above first.' : null)

  const deps = splitDependencies(overview.dependencies)
  // Missing packages no task installs (a package that isn't on PyPI, one that ships with the app).
  const inTask = new Set((presets?.tasks ?? []).flatMap((t) => t.packages))
  // Transcription is the one missing thing a fresh install can't do without.
  const noTranscription = missingTranscription(presets)
  const noTranscriptionRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLDivElement>(null)
  usePickedPackage(panelRef, pickPackage, !!presets, openSignal)
  const wantsTranscription = noTranscription !== null && window.location.hash.includes('install=transcription')
  useEffect(() => {
    if (wantsTranscription) noTranscriptionRef.current?.scrollIntoView({ block: 'center' })
  }, [wantsTranscription])
  const hasTasks = !!presets && presets.tasks.length > 0
  const leftover = deps.missing.filter((d) => !inTask.has(d.name) && d.tier !== 'required' && d.tier !== 'dev')
  const running = busyLine(busy)

  // "Check for package updates": PyPI is asked (on the server) only when pressed.
  const [updates, setUpdates] = useState<DiagnosticsPackageUpdates | null>(null)
  const [checking, setChecking] = useState(false)
  const [checkError, setCheckError] = useState<string | null>(null)
  const checkUpdates = async () => {
    setChecking(true)
    setCheckError(null)
    try {
      setUpdates(await checkPackageUpdates())
    } catch (e) {
      setCheckError(adminErrorText(e, 'upgrade'))
    } finally {
      setChecking(false)
    }
  }

  const run = async (kind: Kind, name: string, target?: string, acceptedRisks: string[] = []) => {
    onBusy({ kind, name })
    setOutcome(null)
    try {
      const start = kind === 'install'
        ? () => installDependency(name, undefined, acceptedRisks)
        : () => upgradeDependency(name, target ?? '', undefined, acceptedRisks)
      const r = await runInstallJob(start, (job) => onBusy({ kind, name, job }), name)
      const cancelled = r.cancelled
      setOutcome({ kind, name, ok: r.ok, output: r.output_tail, hint: r.hint,
        text: cancelled ? cancelledText(name) : undefined })
      // An install or update can move other packages too: the server dropped its check, so does this.
      setUpdates(null)
      if (r.ok) changed()
    } catch (e) {
      setOutcome({ kind, name, error: e })
    } finally {
      onBusy(null)
    }
  }

  // "Test first": the server installs the update target into a throwaway
  // environment and runs the tests there (a job, minutes); polled while it runs.
  const upgradeTest = useServerJobStatus(getUpgradeCheck)
  const stranded = strandedTest(upgradeTest.status, updates)
  const [testStart, setTestStart] = useState<{ name: string; error: string | null } | null>(null)
  const runTest = async (name: string, target: string) => {
    setTestStart({ name, error: null })
    try {
      await testUpgrade(name, target)
      setTestStart(null)
      onJobStarted()
    } catch (e) {
      setTestStart({ name, error: adminErrorText(e, 'upgrade') })
    } finally {
      await upgradeTest.refresh()
    }
  }
  const testing = upgradeTest.running

  // GPU PyTorch: the matched torch/torchvision/torchaudio set from the server's table.
  const GPU_NAME = 'GPU PyTorch'
  const runGpuSetup = async (v: DiagnosticsTorchVariant) => {
    const busyName = `${v.needs_nvidia ? 'GPU' : 'CPU'} PyTorch (about ${v.needs_nvidia ? '2.5 GB' : '300 MB'})`
    onBusy({ kind: 'install', name: busyName })
    setOutcome(null)
    try {
      const r = await runInstallJob(() => setupGpuTorch(v.variant), (job) => onBusy({ kind: 'install', name: busyName, job }), GPU_NAME)
      setUpdates(null)
      const check = r.verify ? ` ${verifyText(r.verify)}` : ''
      setOutcome({
        kind: 'install', name: GPU_NAME, ok: r.ok, output: r.output_tail, hint: r.hint,
        text: r.cancelled ? 'PyTorch setup cancelled.'
          : (r.ok ? 'PyTorch is set up. Restart Baihe to load it.' : 'PyTorch setup failed.') + check,
      })
      changed()
    } catch (e) {
      setOutcome({ kind: 'install', name: GPU_NAME, error: e })
    } finally {
      onBusy(null)
    }
  }

  // "Update these": the server updates every package below the app's minimum in one job.
  const outdated = presets?.outdated ?? []
  const UPDATE_NAME = 'outdated packages'
  const runUpdateOutdated = async (acceptedRisks: string[] = []) => {
    onBusy({ kind: 'upgrade', name: UPDATE_NAME })
    setOutcome(null)
    try {
      const r = await runInstallJob(() => upgradeOutdated(undefined, acceptedRisks), (job) => onBusy({ kind: 'upgrade', name: UPDATE_NAME, job }), UPDATE_NAME)
      setUpdates(null)
      setOutcome({ kind: 'upgrade', name: UPDATE_NAME, ok: r.ok, output: r.output_tail, hint: r.hint,
        text: updateOutdatedText(r.ok, !!r.cancelled, r.hint) })
      if (r.ok) changed()
    } catch (e) {
      setOutcome({ kind: 'upgrade', name: UPDATE_NAME, error: e })
    } finally {
      onBusy(null)
    }
  }

  // "Install for this task": one package at a time (the server runs one pip
  // at a time); a failure doesn't stop the rest.
  const [taskRunning, setTaskRunning] = useState<string | null>(null)
  const runTask = async (t: DiagnosticsInstallTask, acceptedRisks: string[] = []) => {
    setOutcome(null)
    setTaskRunning(t.id)
    const results: TaskRunResult[] = []
    let cancelledTask = false
    setUpdates(null)
    try {
      for (const [i, name] of t.to_install.entries()) {
        const busyName = `${name} (${i + 1} of ${t.to_install.length})`
        onBusy({ kind: 'install', name: busyName })
        try {
          const r = await runInstallJob(() => installDependency(name, undefined, acceptedRisks), (job) => onBusy({ kind: 'install', name: busyName, job }), name)
          results.push({ name, ok: r.ok, output: r.output_tail, hint: r.hint })
          if (r.cancelled) {
            cancelledTask = true
            break
          }
        } catch (e) {
          if (!results.length) {
            setOutcome({ kind: 'install', name: t.label, error: e })
            return
          }
          results.push({ name, ok: false, output: [adminErrorText(e, 'install')] })
        }
      }
      const ok = results.every((r) => r.ok)
      setOutcome({
        kind: 'install', name: t.label, ok, output: taskOutput(results), hint: firstHint(results),
        text: cancelledTask ? `Cancelled installing for ${t.label}.` : taskResultText(t.label, results),
      })
    } finally {
      onBusy(null)
      setTaskRunning(null)
      if (results.some((r) => r.ok)) changed()
    }
  }

  // GPU PyTorch has to be in place before the preview, or it would refuse every package that pulls torch.
  const gpuTorchFirst = async (label: string): Promise<boolean> => {
    const busyName = `GPU PyTorch for ${label} (${GPU_TORCH_SIZE})`
    onBusy({ kind: 'install', name: busyName })
    setOutcome(null)
    try {
      const { recommended } = await getGpuTorch()
      // A CUDA build always: with no NVIDIA GPU answering the server would pick the CPU one, and the
      // task would then install on it without a word; asked for CUDA, it refuses and says why.
      const variant = recommended.needs_nvidia ? recommended.variant : 'cu128'
      const r = await runInstallJob(() => setupGpuTorch(variant), (job) => onBusy({ kind: 'install', name: busyName, job }), GPU_NAME)
      if (r.ok) {
        // Kept if the preview that follows is blocked or closed, so the 2.5 GB install isn't silent.
        setOutcome({ kind: 'install', name: GPU_NAME, ok: true, output: r.output_tail, text: `GPU PyTorch is set up for ${label}.` })
        changed()
        return true
      }
      const check = r.verify ? ` ${verifyText(r.verify)}` : ''
      setOutcome({
        kind: 'install', name: GPU_NAME, ok: false, output: r.output_tail, hint: r.hint,
        text: (r.cancelled ? 'PyTorch setup cancelled' : 'PyTorch setup failed') + `, so nothing else for ${label} was installed.${check}`,
      })
      return false
    } catch (e) {
      setOutcome({ kind: 'install', name: GPU_NAME, error: e })
      return false
    } finally {
      onBusy(null)
    }
  }

  const installTask = async (t: DiagnosticsInstallTask) => {
    if (t.gpu_torch_first && !(await gpuTorchFirst(t.label))) return
    if (!t.to_install.length) {
      setOutcome({ kind: 'install', name: t.label, ok: true, output: [], text: `Installed everything for ${t.label}.` })
      return
    }
    await withPlan(t.label, t.to_install, (accepted) => runTask(t, accepted))
  }

  const allTasks = presets ? installAllTask(presets.tasks, presets.packages) : null

  const taskRow = (t: DiagnosticsInstallTask) => presets && (
  <TaskRow key={t.id} task={t} packages={presets.packages} torchInstalled={torchInstalled}
    queued={queued}
    installOne={(n) => (queued.has(n) ? null : action('install', n))}
    cudaNotNeeded={cudaNotNeeded}
    action={local && (t.to_install.length > 0 || t.gpu_torch_first) && (
      <ConfirmButton
        name={t.label}
        label="Install for this task…"
        ariaLabel={`Install for ${t.label}`}
        verb="install"
        tone="primary"
        confirmLabel={taskConfirmLabel(t)}
        disabled={!!blocked}
        describedBy={running ? runningId : blocked ? reasonId : undefined}
        busy={!!busy && taskRunning === t.id}
        onConfirm={() => void installTask(t)}
      />
    )} />
  )

  const action = (kind: Kind, name: string, target?: string) =>
    local && (
      <ConfirmButton
        name={name}
        label={kind === 'install' ? 'Install…' : `Update to ${target}…`}
        ariaLabel={kind === 'install' ? undefined : `Update ${name} to ${target}`}
        verb={kind === 'install' ? 'install' : 'update'}
        tone="primary"
        confirmLabel={kind === 'install' ? installConfirmLabel(name) : `Confirm update ${name} to ${target}`}
        disabled={!!blocked}
        describedBy={running ? runningId : blocked ? reasonId : undefined}
        busy={busy?.name === name && busy.kind === kind}
        onConfirm={() => void (kind === 'install'
          ? withPlan(name, [name], (accepted) => run(kind, name, target, accepted))
          : withPlan(`${name} ${target}`, [name], (accepted) => run(kind, name, target, accepted), () => planUpgrade(name, target ?? '')))}
      />
    )

  const testAction = (name: string, target: string) =>
    local && (
      <ConfirmButton
        name={`${name} ${target}`}
        label="Test first…"
        ariaLabel={`Test ${name} ${target} first`}
        verb="test"
        tone="primary"
        confirmLabel={testConfirmLabel(name, target)}
        disabled={!!blocked || testing}
        describedBy={running ? runningId : blocked ? reasonId : undefined}
        busy={testStart?.name === name && testStart.error === null}
        onConfirm={() => void runTest(name, target)}
      />
    )

  return (
    <Section title="Packages" keepFold defaultOpen openSignal={openSignal} storageKey="diagnostics.packages" summary={`${deps.installed.length} installed, ${deps.missing.length} missing.`}>
      <div ref={(el) => { openRef(el); panelRef.current = el }} data-testid="dependency-panel" className="diag-stack">
        {local && (
          <WarnBar role="status" testId="services-off-notice"
            title="Running Baihe as a Windows service? Its install folder is locked, so packages can't be installed here, and turning the services off does not unlock it. Unlock the folder (see &quot;Locked install folder&quot; in docs/runbook.md) or reinstall Baihe without the service.">
            <strong>Running Baihe as a Windows service?</strong> Its install folder is locked, so packages can't be installed here,
            and turning the services off does not unlock it. Unlock the folder (see "Locked install folder" in docs/runbook.md)
            or reinstall Baihe without the service.
          </WarnBar>
        )}
        {pending && <p className="muted" data-testid="pc-pending">{pending}</p>}
        {local && blocked && !running && <p className="muted" id={reasonId}>{blocked}</p>}
        <p className="muted" aria-live="polite" data-testid="install-running" id={runningId}>
          {running ?? ''}
        </p>
        {queuedStatus && (
          <PendingInstallBanner status={queuedStatus}
            onCancel={() => void cancelPendingInstall().then(loadQueued, setQueuedError)}
            onDismiss={() => void dismissInstallResult().then(loadQueued, setQueuedError)}
            onRestarted={loadQueued}
            onRepair={(names) => void queueRepair(names).then(() => dismissInstallResult()).then(loadQueued, setQueuedError)} />
        )}
        <ErrorBanner error={queuedError} describe={{ pcOnly: true, serverText: true }} onDismiss={() => setQueuedError(null)} />
        {planView}
        {(busy?.kind === 'install' || busy?.kind === 'upgrade') && <InstallProgress job={busy.job} name={busy.name} kind={busy.kind} />}
        {outcome && <OutcomeBlock outcome={outcome} onRecheck={changed} />}
        {noTranscription && presets && (
          <div className="diag-stack" data-testid="transcription-missing" role="group" aria-labelledby={`${tasksId}-tr`} ref={noTranscriptionRef}>
            <h2 id={`${tasksId}-tr`} className="subhead">Transcription isn't installed yet</h2>
            <p className="muted">Needed to turn audio or video into subtitles. Same install as "Install by task" below.</p>
            <ul aria-label="Transcription" className="pkg-list task-list">{taskRow(noTranscription)}</ul>
          </div>
        )}
        {presets && presets.tasks.length > 0 && (
          <div className="diag-stack" data-testid="install-tasks" role="group" aria-labelledby={tasksId}>
            <div className="actions task-head">
              <h2 id={tasksId} className="subhead">Install by task</h2>
              <HelpTip label="Install by task" id={`${tasksId}-tip`}>Pick a task; only the packages it needs are installed. {INSTALL_ALL_NOTE}</HelpTip>
              {local && allTasks && (
                <ConfirmButton
                  name={allTasks.label}
                  label="Install all…"
                  ariaLabel="Install all missing packages for every task"
                  verb="install"
                  tone="primary"
                  confirmLabel={taskConfirmLabel(allTasks)}
                  disabled={!!blocked}
                  describedBy={running ? runningId : blocked ? reasonId : undefined}
                  busy={!!busy && taskRunning === allTasks.id}
                  onConfirm={() => void installTask(allTasks)}
                />
              )}
              {local && outdated.length > 0 && (
                <ConfirmButton
                  name={UPDATE_NAME}
                  label="Update these"
                  verb="update"
                  tone="primary"
                  confirmLabel={updateOutdatedLabel(outdated.length)}
                  disabled={!!blocked}
                  describedBy={running ? runningId : blocked ? reasonId : undefined}
                  busy={busy?.name === UPDATE_NAME}
                  onConfirm={() => void withPlan(UPDATE_NAME, outdated, (accepted) => runUpdateOutdated(accepted), () => planUpgradeOutdated(), queueOutdatedUpdate)}
                />
              )}
            </div>
            <div className="task-groups">
            {groupsNeedingInstallFirst(presets.tasks.filter((t) => t !== noTranscription)).map((g) => (
              <Section key={g.group} title={g.group} count={g.tasks.length} keepFold storageKey={`diagnostics.tasks.${g.group}`}
                summary={taskGroupSummary(g.tasks)}>
                <ul aria-label={`${g.group} tasks`} className="pkg-list task-list">
                  {g.tasks.map(taskRow)}
                </ul>
              </Section>
            ))}
            </div>
          </div>
        )}
        {leftover.length > 0 && (
          <div className="diag-stack">
            <h2 className="subhead">{hasTasks ? 'Not part of a task' : 'Not installed'}</h2>
            <ul aria-label={hasTasks ? 'Packages not part of a task' : 'Not installed'} className="pkg-list">
              {leftover.map((d) => (
                <li key={d.name} data-pkg={d.name}>
                  <PackageText name={d.name} text={d.powers} info={info(d.name)} torchInstalled={torchInstalled} queued={queued.has(d.name)} />
                  {isInstallable(d.tier) && !info(d.name)?.not_offered_reason && !queued.has(d.name) && action('install', d.name)}
                </li>
              ))}
            </ul>
          </div>
        )}
        <GpuTorchPanel refreshKey={gpuKey} action={(v, reason) => local && (
          <ConfirmButton
            name={GPU_NAME}
            label={v.needs_nvidia ? 'Set up GPU PyTorch…' : 'Set up PyTorch (CPU)…'}
            ariaLabel={v.needs_nvidia ? 'Set up GPU PyTorch' : 'Set up PyTorch (CPU)'}
            verb="install"
            tone="primary"
            confirmLabel={setupConfirmLabel(v)}
            disabled={!!blocked || !!reason}
            describedBy={running ? runningId : blocked ? reasonId : undefined}
            busy={busy?.name.includes('PyTorch (about') ?? false}
            onConfirm={() => void runGpuSetup(v)}
          />
        )} />
        {deps.installed.length > 0 && (
          <Section storageKey="diagnostics.installed" title="Installed packages" count={deps.installed.length} keepFold>
            <div className="actions" data-testid="update-check">
              <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => void checkUpdates()} disabled={checking} aria-busy={checking}>
                {checking ? 'Checking PyPI…' : updates ? 'Check again' : 'Check for package updates'}
              </button>
              <span className="muted" aria-live="polite">
                {checkError ?? (updates ? updatesSummary(updates)
                  : 'Asks PyPI for newer releases; nothing is checked until you press it.')}
              </span>
            </div>
            {stranded && (
              <div data-testid="stranded-upgrade-test">
                <p className="muted">Update test from earlier. It keeps running on the PC if you leave this page.</p>
                <UpgradeTestResult state={upgradeTest.status} name={stranded.name} target={stranded.target} />
              </div>
            )}
            <ul aria-label="Installed packages" className="pkg-list">
              {deps.installed.map((d) => {
                const u = updates?.packages[d.name]
                return (
                  <li key={d.name}>
                    <PackageText name={d.name} text={d.powers} info={info(d.name)} torchInstalled={torchInstalled} installed update={u} />
                    {info(d.name)?.needs_repair && <NeedsRepair onReinstall={() => void queueRepair([d.name]).then(loadQueued, setQueuedError)} />}
                    {isInstallable(d.tier) && canUpdate(u) && testAction(d.name, u.target)}
                    {isInstallable(d.tier) && canUpdate(u) && action('upgrade', d.name, u.target)}
                    {isInstallable(d.tier) && canUpdate(u) && (
                      <UpgradeTestResult state={upgradeTest.status} name={d.name} target={u.target}
                        error={testStart?.name === d.name ? testStart.error : null} />
                    )}
                  </li>
                )
              })}
            </ul>
          </Section>
        )}
      </div>
    </Section>
  )
}

function NeedsRepair({ onReinstall }: { onReinstall: () => void }) {
  return (
    <>
      <span className="warn" data-testid="pkg-needs-repair">Needs repair: its files are there but Baihe has no install record of it.</span>{' '}
      <button type="button" className={buttonClass('secondary', 'sm')} onClick={onReinstall}>Reinstall</button>
    </>
  )
}

/** Name and purpose, then approx. size, a PyPI link, and any caveat. */
function PackageText({ name, text, info, torchInstalled, installed = false, update, quiet = false, queued = false }: {
  name: string
  text: string
  info: DiagnosticsPackageInfo | undefined
  torchInstalled: boolean
  installed?: boolean
  // The last "Check for package updates" result for this package, if any.
  update?: DiagnosticsPackageUpdate
  // The task row already shows the not-offered reason and warning.
  quiet?: boolean
  // Waiting for the next start (see PendingInstall).
  queued?: boolean
}) {
  const size = info && !installed ? packageSizeText(info, torchInstalled) : null
  const url = safeSourceUrl(info?.source_url)
  const version = installed ? versionLabel(update?.installed_version ?? info?.installed_version) : null
  const line = update ? updateLine(update) : null
  return (
    <span className="pkg-text">
      <span>
        <strong>{name}</strong>{version && <> <span className="pkg-version" data-testid="pkg-version">{version}</span></>}{' '}
        {queued && <Badge tone="warn">pending install (restart)</Badge>}{' '}
        <span className="muted">{capFirst(text)}</span>
      </span>
      {line && <span className={line.tone === 'muted' ? 'muted' : line.tone} data-testid="pkg-update">{line.text}</span>}
      {installed && belowMinText(info) && <span className="warn" data-testid="pkg-below-min">{belowMinText(info)}</span>}
      {(size || url) && (
        <span className="pkg-meta muted">
          {size && <span data-testid="pkg-size">{size}</span>}
          {url && (
            <ButtonLink variant="ghost" size="sm" className="pkg-source" href={url} target="_blank" rel="noopener noreferrer"
              aria-label={`Source: ${info?.dist ?? name} on PyPI (opens in a new tab)`}>
              Source ↗
            </ButtonLink>
          )}
        </span>
      )}
      {!quiet && !installed && info?.not_offered_reason && <span className="muted" data-testid="pkg-not-offered">{info.not_offered_reason}</span>}
      {!quiet && !installed && !info?.not_offered_reason && info?.warning && <span className="warn">Warning: {info.warning}</span>}
    </span>
  )
}

function TaskRow({ task, packages, action, torchInstalled, installOne, queued, cudaNotNeeded }: {
  task: DiagnosticsInstallTask
  packages: Record<string, DiagnosticsPackageInfo>
  action: ReactNode
  torchInstalled: boolean
  queued: Set<string>
  // The Install… button for one package (optional extras are installed one by one).
  installOne: (name: string) => ReactNode
  // cuBLAS and cuDNN are already available to Whisper, so their buttons are replaced by a note.
  cudaNotNeeded: boolean
}) {
  const missing = task.packages.filter((n) => packages[n] && !packages[n].installed)
  const notes = taskNotes(task, packages)
  const optional = optionalMissingText(task)
  const size = task.to_install.length ? packageSizeText({ approx_mb: task.approx_mb, pulls_torch: false }, true) : null
  return (
    <li data-testid={`task-${task.id}`}>
      <span className="pkg-text">
        <span>
          <strong>{task.label}</strong> <span className="muted">{task.help}</span>
        </span>
        <span className="pkg-meta muted">
          <Badge tone={taskTone(task)}>{taskStatus(task)}</Badge>
          {size && <span>{size} to download</span>}
        </span>
        <span className="task-pkgs muted">
          {task.packages.map((n) => {
            const role = roleLabel(task, n)
            const min = minVersionText(packages[n])
            return (
              <span key={n} data-testid={`task-pkg-${n}`} data-pkg={n}
                className={`task-pkg${packages[n]?.installed ? ' installed' : ''}${role ? ` role-${task.roles?.[n]}` : ''}`}>
                {packages[n]?.installed ? '✓ ' : ''}{n}
                {role && <span className="task-role"> · {role}</span>}
                {min && <span className="task-min"> {min}</span>}
              </span>
            )
          })}
        </span>
        {notes.map((n) => <span key={n} className="warn">{n}</span>)}
        {optional && <span className="muted" data-testid="task-optional">{optional}</span>}
        {missing.length > 0 && (
          <details className="task-details" data-testid={`task-details-${task.id}`}>
            <summary>Still to install ({missing.length})</summary>
            <ul className="pkg-list" aria-label={`${task.label} packages`}>
              {missing.map((n) => (
                <li key={n}>
                  <PackageText name={n} text={packages[n].powers} info={packages[n]} torchInstalled={torchInstalled} quiet queued={queued.has(n)} />
                  {task.optional_missing?.includes(n) && (cudaNotNeeded && CUDA_RUNTIME_PACKAGES.includes(n)
                    ? <span className="muted" data-testid={`cuda-not-needed-${n}`}>Not needed on this PC: Whisper already has the GPU files it needs (GPU PyTorch supplies them), or there is no NVIDIA GPU.</span>
                    : installOne(n))}
                </li>
              ))}
            </ul>
          </details>
        )}
      </span>
      {action}
    </li>
  )
}

function OutcomeBlock({ outcome, onRecheck }: { outcome: Outcome; onRecheck: () => void }) {
  if ('error' in outcome) {
    const text = adminErrorText(outcome.error, outcome.kind)
    return (
      <div className="diag-stack" role="alert">
        <p className="error">{text}</p>
        {text === LOST_CONTACT_INSTALL && (
          <div className="actions">
            <button type="button" className={buttonClass('secondary', 'sm')} onClick={onRecheck}>
              Check again
            </button>
          </div>
        )}
      </div>
    )
  }
  return <ResultBlock outcome={outcome} />
}

function ResultBlock({ outcome }: { outcome: Extract<Outcome, { ok: boolean }> }) {
  const lineRef = useRef<HTMLParagraphElement>(null)
  // Focus the result like the reset result, so it is read out and easy to find.
  // Next frame: the ConfirmButton that ran it returns focus to itself in this commit.
  useEffect(() => {
    const f = requestAnimationFrame(() => lineRef.current?.focus())
    return () => cancelAnimationFrame(f)
  }, [outcome])
  const text = outcome.text ?? installResultText(outcome.kind, outcome.name, outcome.ok)
  return (
    <div className="diag-stack" data-testid="install-result">
      <p ref={lineRef} tabIndex={-1} className={outcome.ok ? undefined : 'error'} role={outcome.ok ? 'status' : 'alert'}>
        {text}
      </p>
      {!outcome.ok && outcome.hint && <p data-testid="install-hint">{outcome.hint}</p>}
      {/* Keyed by the result so a new one re-applies defaultOpen. */}
      <Section key={`${outcome.kind}-${outcome.name}-${outcome.ok}`} title="Output" defaultOpen={!outcome.ok} keepFold>
        <pre className="diag-pre">{outcome.output.length ? outcome.output.join('\n') : 'No output.'}</pre>
      </Section>
    </div>
  )
}

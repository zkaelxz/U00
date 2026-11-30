// Settings > App updates: the words and the which-button-when rules, kept
// out of the component so they can be tested on their own.
import type { AndroidAppFetchResult, UpdateStatus } from '../../types/update'
import { formatDecimalBytes } from '../libraryAdmin/libraryAdmin'

// The app downloads without a Mark-of-the-Web and starts Setup directly, so
// whether Windows shows a warning is not something to promise either way.
export const SMARTSCREEN_NOTE =
  'The installer is not code-signed. Windows may or may not show a warning before Setup opens.'
export const HASH_NOTE =
  'The download is checked against the release’s SHA-256. That catches a broken download; it is not a signature.'
export const INSTALL_NOTE =
  'Opens Setup. Nothing changes until you click Install there; that stops Baihe (running jobs are cancelled), updates it and can restart it.'
export const PRERELEASES_HELP = 'Also offers beta versions. Only a version newer than this one is ever offered.'
export const SERVICE_AUTO_APPLY_HELP =
  'After a check finds an app update, downloads it and checks its signature, then restarts Baihe Studio on it between 3 and 6 AM (or after a day, if the PC is off then) when no job is running, without opening a window. ' +
  'Changed Python packages come with it. If the new version doesn’t start, Baihe Studio goes back to this one. Needs the daily check to be on.'
export const AUTO_CHECK_HELP = 'Looks for a newer version once a day.'
export const NO_INSTALLER_RELEASE_LINE = 'No installer release has been published yet.'
export const NO_RELEASE_LINE =
  "No release found. If releases were made private, download the installer by hand and check it against its .sha256 file."
export const SIGNATURE_VERIFIED_LINE = 'Signature verified.'
export const SIGNATURE_REQUIRED_LINE = 'Updates must carry a valid release signature.'
export const UNSIGNED_LINE = 'Not signature-checked: this copy has no release key.'
export const CUSTOM_SOURCE_NOTE = 'Custom update source: this PC checks a different repository.'

export function versionLine(s: UpdateStatus): string {
  return s.current ? `Version ${s.current}` : 'Source checkout'
}

export function checkLine(s: UpdateStatus): string {
  if (s.check_error) return s.check_error
  if (s.checked_at == null) return 'Not checked yet.'
  if (!s.latest) return s.release_lookup === 'not_found' ? NO_RELEASE_LINE : NO_INSTALLER_RELEASE_LINE
  if (s.update_available) {
    return `Version ${s.latest} is available${s.size ? ` (${formatDecimalBytes(s.size)})` : ''}.`
  }
  return s.current ? 'You have the latest version.' : `The latest release is ${s.latest}.`
}

/** After a rolled-back update that changed the library: which backup to restore. */
export function rollbackBackupLine(backupAt: string | null | undefined, locale?: string): string {
  const when = backupAt ? new Date(backupAt) : null
  if (!when || Number.isNaN(when.getTime())) {
    return 'No backup from before the update is left to restore.'
  }
  return `The newest backup from before the update was taken ${when.toLocaleString(locale)}.`
}

export function downloadLine(s: UpdateStatus): string | null {
  if (s.download === 'downloading') {
    const of = s.size ? ` of ${formatDecimalBytes(s.size)}` : ''
    return `Downloading… ${formatDecimalBytes(s.downloaded_bytes)}${of}`
  }
  if (s.verified) return `Downloaded and verified: ${s.verified_name ?? 'the installer'}.`
  if (s.download === 'failed') return `${s.download_error ?? 'The download failed.'} You can download it again.`
  return null
}

export function signatureLine(s: UpdateStatus): string {
  if (!s.signature_check) return UNSIGNED_LINE
  return s.verified && s.signature_verified ? SIGNATURE_VERIFIED_LINE : SIGNATURE_REQUIRED_LINE
}

/** The version Install would start: the verified download's, never the last check's. */
export const installTarget = (s: UpdateStatus): string => `version ${s.verified_version ?? ''}`.trim()

export const canDownload = (s: UpdateStatus): boolean =>
  s.installed && s.update_available && s.download !== 'downloading' && !s.verified

export const isDownloading = (s: UpdateStatus): boolean =>
  s.download === 'downloading' || s.app_download === 'downloading'

export const APP_APPLY_NOTE =
  'Stops Baihe (running jobs must finish first), swaps in the new app folder and starts it again. ' +
  'If the new version doesn’t start, Baihe goes back to this one by itself. Your library and settings are not touched.'
export const APP_FULL_INSTALLER_LINE =
  'This update changes the bundled Python or its packages, so it needs the full installer.'
export const APP_BOOT_SERVICE_LINE =
  'Baihe runs as the background service here and has no app-update helper yet, so this update needs the full installer. ' +
  'Running the full installer once adds the helper; app updates can then be applied here.'
export const BACKING_UP_LINE = 'Backing up your library, then updating. Keep this page open.'
export const APP_RESTARTING_LINE =
  'Updating the app: Baihe stops and starts again. Reload this page in a minute.'

/** What the app-only path offers for the newer release, or null when it has nothing to say. */
export function appUpdateLine(s: UpdateStatus): string | null {
  if (!s.installed) return null
  if (s.app_update === 'needs_full_installer') return APP_FULL_INSTALLER_LINE
  if (s.app_update !== 'available') return null
  if (!s.app_update_here) return APP_BOOT_SERVICE_LINE
  return `The app can be updated on its own${s.app_size ? ` (${formatDecimalBytes(s.app_size)})` : ''}, without the full installer.`
}

export const canDownloadApp = (s: UpdateStatus): boolean =>
  s.installed && s.app_update === 'available' && s.app_update_here && s.app_download !== 'downloading' &&
  !s.app_verified

export function appDownloadLine(s: UpdateStatus): string | null {
  if (s.app_download === 'downloading') {
    const of = s.app_size ? ` of ${formatDecimalBytes(s.app_size)}` : ''
    return `Downloading the app update… ${formatDecimalBytes(s.app_downloaded_bytes)}${of}`
  }
  if (s.app_verified) {
    return s.app_verified_version
      ? `App update ${s.app_verified_version} downloaded and verified.`
      : 'App update downloaded and verified.'
  }
  if (s.app_download === 'failed') {
    return `${s.app_download_error ?? 'The app update download failed.'} You can download it again.`
  }
  return null
}

export const appApplyTarget = (s: UpdateStatus): string => `version ${s.app_verified_version ?? ''}`.trim()

export const PHONE_APP_NOTE =
  'Fetches the build made by the "Android APK" workflow on GitHub and offers it to the Baihe app on your phone, which shows Update Available at its next daily check, or at once when you press Check for updates in the phone app\'s Settings > Phone app.'

export function phoneAppLine(r: AndroidAppFetchResult): string {
  return r.changed
    ? `Phone app build ${r.version_code} is ready for your phone.`
    : `The phone app is already up to date (build ${r.version_code}).`
}

export const UPDATES_TITLE = 'Updates'

export const EXTENSION_UPDATE_NOTE =
  "A browser never updates an extension loaded from a folder, so Baihe keeps one folder current (Open extension folder) and an extension loaded from it reloads itself after an app update. A copy loaded from anywhere else, or on another computer, says in its popup when it is older: download it again, unzip it over the old folder and press Reload on the browser's extensions page."

/** null = the count isn't known (it is an extra; the link beside it still works). */
export function packagesLine(outdated: number | null): string {
  if (outdated == null) return 'Python packages are updated in Diagnostics.'
  if (outdated === 0) return 'Every package is up to date.'
  return outdated === 1 ? '1 package has an update.' : `${outdated} packages have updates.`
}

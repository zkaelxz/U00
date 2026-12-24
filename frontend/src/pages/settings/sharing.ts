// Pure helpers for Settings > Sharing (SharingCard.tsx) and People and access > Sharing (SharingSection.tsx).
import { ApiError, hasStatus } from '../../api/client'
import { describeError } from '../../components/errorMessages'
import type { SessionState } from '../../hooks/useSession'
import type { SetOwnerResult, SetPrivateResult, SharingItem } from '../../types/sharing'

export const CHECKING_ACCOUNT_NOTE = 'Checking your account…'
export const ACCOUNT_UNAVAILABLE_NOTE =
  "Couldn't check your account yet, so sharing settings are hidden. Baihe keeps retrying; use Retry to try now."

export const SHARE_DEFAULT_LABEL = 'New items I create are shared with the household'

/** The plain line under the share-by-default switch. */
export function shareDefaultHelp(on: boolean, admin: boolean): string {
  const now = on
    ? 'On: new titles and series you create can be seen by everyone in the household.'
    : 'Off: new titles and series you create are private to you (admins can still see them).'
  const existing = admin
    ? 'This only affects new items. Change existing ones in People and access, under Sharing.'
    : 'This only affects new items. An admin can change existing ones one at a time.'
  return `${now} ${existing}`
}

/** Whether to show every item (admins, and the owner at the PC with sign-in off).
 * null while /me has not answered; false when it failed, so an unknown account
 * gets the least-privilege view rather than controls it may not be allowed to use. */
export function canSeeAllItems(s: SessionState): boolean | null {
  if (s.status === 'loading') return null
  if (s.status === 'unavailable') return false
  return s.me.permissions.includes('admin.users.read')
}

/** May give items to another owner (admins, at the PC or away). */
export function canChangeOwners(s: SessionState): boolean {
  return s.status === 'ready' && s.me.permissions.includes('admin.users')
}

/** The new owner on its row, and on the titles a private series took along; "Created at the PC" follows it. */
export function applyOwner(items: SharingItem[], r: SetOwnerResult): SharingItem[] {
  return items.map((i) =>
    (i.kind === r.kind && i.id === r.id) || (i.kind === 'drama' && r.titles_moved.includes(i.id))
      ? { ...i, owner_user_id: r.owner_user_id, owner_name: r.owner_name, created_at_pc: r.owner_user_id === null }
      : i,
  )
}

/** A drama in a series has no flag of its own: it follows the series. */
export function followsSeries(item: SharingItem): boolean {
  return item.kind === 'drama' && item.series_id !== null
}

/** Whether the household can see this item right now. */
export function isShared(item: SharingItem): boolean {
  return followsSeries(item) ? !item.series_is_private : !item.is_private
}

export function sharingStatusLabel(item: SharingItem): 'Shared' | 'Private' {
  return isShared(item) ? 'Shared' : 'Private'
}

/** Shared items first, then private ones, each in list order; a series' titles share its status, so they stay under it. */
export function groupBySharing(items: SharingItem[]): { label: 'Shared' | 'Private'; items: SharingItem[] }[] {
  return [
    { label: 'Shared' as const, items: items.filter(isShared) },
    { label: 'Private' as const, items: items.filter((i) => !isShared(i)) },
  ].filter((g) => g.items.length > 0)
}

/** The owner picker is only worth showing when there is someone besides the PC owner to choose. */
export function showOwnerPicker(item: SharingItem, people: readonly unknown[]): boolean {
  return people.length > 0 || item.owner_user_id != null
}

export function itemTitle(item: SharingItem): string {
  // The Library names a title with no text by its number, so this list does too.
  return item.title.trim() || (item.kind === 'series' ? 'Untitled series' : `#${item.id}`)
}

export function seriesNote(item: SharingItem): string {
  const name = item.series_name?.trim() || 'its series'
  return `In the series “${name}”. Titles in a series follow the series; change the series instead.`
}

/** Apply a flip the server confirmed; a series also updates its dramas. */
export function applyFlip(items: SharingItem[], r: SetPrivateResult): SharingItem[] {
  return items.map((i) => {
    if (i.kind === r.kind && i.id === r.id) return { ...i, is_private: r.is_private }
    if (r.kind === 'series' && i.kind === 'drama' && i.series_id === r.id) return { ...i, series_is_private: r.is_private }
    return i
  })
}

export const PC_ITEMS_NOTE =
  'Items made at the PC or while sign-in was off belong to the PC owner and start private. ' +
  'After sign-in is turned on, others will not see them until an admin shares them here.'

/** "Created at the PC" items the household can't see yet: the ones to review before sign-in. */
export function isPcPrivate(item: SharingItem): boolean {
  return item.created_at_pc && !isShared(item)
}

/** Only private PC items, keeping a series' heading when one of its dramas is shown. */
export function filterPcPrivate(items: SharingItem[]): SharingItem[] {
  const series = new Set(items.filter((i) => i.kind === 'drama' && isPcPrivate(i)).map((i) => i.series_id))
  return items.filter((i) => isPcPrivate(i) || (i.kind === 'series' && series.has(i.id)))
}

export const itemKey = (i: { kind: string; id: number }) => `${i.kind}:${i.id}`

/** Append the next page, skipping anything already shown (items may shift between pages). */
export function mergePage(items: SharingItem[], page: SharingItem[]): SharingItem[] {
  const seen = new Set(items.map(itemKey))
  return [...items, ...page.filter((i) => !seen.has(itemKey(i)))]
}

/** The server's own words (e.g. the 409 "Make the whole series private instead"). */
export function sharingErrorText(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 403 && e.message === 'Not allowed.') return "You don't have permission to change this."
    // These two carry no sentence for people: the client's own network text, or a bug's.
    if (e.code === 'network_error' || e.code === 'internal_error') return describeError(e).title
    return e.message || 'Something went wrong. Please try again.'
  }
  return "Couldn't reach Baihe. Check the connection and try again."
}

export const isSharingForbidden = (e: unknown) => hasStatus(e, 403)

export type SharingOrder = 'status' | 'owner' | 'title'
export type SharingShow = 'all' | 'shared' | 'private' | 'pc'

export const SHARING_ORDERS: readonly { value: SharingOrder; label: string }[] = [
  { value: 'status', label: 'Shared, then private' },
  { value: 'owner', label: 'Owner' },
  { value: 'title', label: 'Title' },
]

export const SHARING_SHOWS: readonly { value: SharingShow; label: string }[] = [
  { value: 'all', label: 'Everything' },
  { value: 'shared', label: 'Shared' },
  { value: 'private', label: 'Private' },
  { value: 'pc', label: 'Private, created at the PC' },
]

/** The owner filter's value: the account id, or "pc" for items with no owner account. */
export const ownerKey = (item: SharingItem): string => (item.owner_user_id == null ? 'pc' : String(item.owner_user_id))

/** Each owner once, by name, for the owner filter. */
export function ownerChoices(items: readonly SharingItem[]): { value: string; label: string }[] {
  const seen = new Map<string, string>()
  for (const i of items) if (!seen.has(ownerKey(i))) seen.set(ownerKey(i), i.owner_name)
  return [...seen].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label))
}

function shownBy(items: SharingItem[], show: SharingShow): SharingItem[] {
  if (show === 'pc') return filterPcPrivate(items)
  if (show === 'all') return items
  const want = show === 'shared'
  // A series' heading stays while one of its titles is shown, as filterPcPrivate keeps it.
  const series = new Set(items.filter((i) => followsSeries(i) && isShared(i) === want).map((i) => i.series_id))
  return items.filter((i) => isShared(i) === want || (i.kind === 'series' && series.has(i.id)))
}

/**
 * The list as People and access > Sharing shows it: filtered by who can see it and by owner, then grouped. "Shared, then
 * private" keeps the server's order, where a series' titles sit under it; Owner groups by owner; Title is one list
 * from A to Z.
 */
export function arrangeSharing(
  items: SharingItem[], order: SharingOrder, show: SharingShow, owner: string,
): { key: string; label: string; items: SharingItem[] }[] {
  const shown = shownBy(items, show).filter((i) => owner === '' || ownerKey(i) === owner)
  if (order === 'status') return groupBySharing(shown).map((g) => ({ key: g.label, ...g }))
  if (order === 'title') {
    const sorted = [...shown].sort((a, b) => itemTitle(a).localeCompare(itemTitle(b), undefined, { numeric: true }))
    return sorted.length ? [{ key: 'title', label: 'A to Z', items: sorted }] : []
  }
  return ownerChoices(shown).map((o) => ({ key: o.value, label: o.label, items: shown.filter((i) => ownerKey(i) === o.value) }))
}

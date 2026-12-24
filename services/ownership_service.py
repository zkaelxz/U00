"""
services/ownership_service.py -- who can see a drama or series, and who
may make one private.

UI-free. A `principal` is the dict `api/auth.py` puts on
`request.state.principal` (`user_id`, `is_admin`, `is_local_owner`), or
None, which means auth is off (an auth-off API) and
everything is visible. With auth on, callers must always pass
the request's principal -- never None for a missing one, which would
grant full visibility.

The rule: auth off, the local owner and admins see everything, except that the
PC window on its Guest profile (services/pc_profile_service.py) lists and
reads only what a member could. Changing
what only an admin can see (the admin override) needs `admin_override` as
well: `api.auth.listener_principal` clears it on the household (internet)
listener, where an admin still sees everything but changes only what a
member of their account could (items they own or that are shared, plus
items made at the PC, which have no account owner), and
flips no one else's private flag (user decision 2026-09-30: remote admin
views, every admin write is PC-only). Otherwise a
series is visible to its owner, or when it is not private. A drama is
visible to the owner of its series; else, if its series is private, to no
one else (owning the drama doesn't override a private series); else to the
drama's owner, or when the drama is not private. Existing rows carry `owner_user_id = NULL, is_private = 0`
("the PC owner / admins, shared").

A denied read is always `NotFoundError` (404), never 403, so a private
item's existence isn't revealed.

User decisions applied (2026-09-29):
- Editing: anyone who can see an item (and holds `lines.edit`) may edit
  it; private items are owner/admin only. `can_edit_drama` is therefore
  visibility-based; the permission check stays in `api/auth.py`.
- Series-name collision: refused. `get_or_create_series_for` raises
  ConflictError when the name belongs to a series the caller can't see
  (this reveals that the name exists -- accepted).
- The private flag applies to whole series, and to dramas with no series
  only (avoids leaks via series glossary/TM/previous_episode_summary): a
  drama's own flag is cleared whenever it gets a series (db layer), and
  `check_series_assignment`/`assign_drama_series` keep other users'
  dramas out of a private series, for everyone but admins (`_admin_anywhere`).
  A private drama joins a shared series only with `confirm_share`.
"""

import contextlib
import sqlite3

import background_jobs
import db
from engine_backends import engine_registry
from lib.acting import acting_principal, acting_user_id
from lib.errors import (ConflictError, ForbiddenError, InvalidInputError,
                                     NotFoundError)
from services import pc_profile_service

HOUSEHOLD_SHARE_KEY = "household.share_by_default"
_DRAMA_IN_SERIES_MESSAGE = "Make the whole series private instead"
_PRIVATE_SERIES_MESSAGE = "That series is private, so only its owner's titles can go in it."
_PC_DRAMA_IN_SERIES_MESSAGE = "This series holds a title owned at the PC; ask an admin."
_NEW_SERIES_PRIVATE_MESSAGE = (
    "A new series starts private, so it can't take someone else's title. Create the series "
    "first and share it in Settings > Sharing, then add the title; or pick a shared series.")
_OWNER_IN_PRIVATE_SERIES_MESSAGE = "Move it out of the private series first."
CONFIRM_SHARE = "confirm_share"
_CONFIRM_SHARE_MESSAGE = "This title is private. Adding it to a shared series lets everyone see it."
_OWNER_CHANGED_MESSAGE = "Someone changed the owner just now. Reload and try again."
_KINDS = ("drama", "series")


def _sees_everything(principal) -> bool:
    if principal is None:            # auth off
        return True
    return bool(principal.get("is_local_owner") or principal.get("is_admin"))


def guest_view(principal) -> bool:
    """The PC window is on its Guest profile (PIN set, owner not unlocked).
    It narrows only what a request lists or reads (`visible_to_filter`,
    `_visible`). Powers keep the owner's: stopping jobs and batches, the
    learned style and background threads must not lose access to private
    titles because someone else is at the PC."""
    return ((principal is None or bool(principal.get("is_local_owner")))
            and pc_profile_service.guest_active())


def may_override(principal) -> bool:
    """May act on everything it sees. Default-deny: an admin principal
    without `admin_override` acts as a member."""
    if principal is None or principal.get("is_local_owner"):
        return True
    return bool(principal.get("is_admin") and principal.get("admin_override"))


def _admin_anywhere(principal) -> bool:
    """Admins (at the PC or away) may put anyone's title in any series they
    may change and flip a series' flag with other people's titles in it
    (owner, 2026-11-16: "an admin should have full rights regardless"). The
    private-series rules exist to stop a member hiding someone else's title;
    an admin already sees every title, so for them they only got in the way."""
    if principal is None or principal.get("is_local_owner"):
        return True
    return bool(principal.get("is_admin"))


def sees_private_voices(principal) -> bool:
    """Private voice bank entries are for admins (at the PC or away); the PC's Guest
    profile narrows to a member's view like it does for titles."""
    return _sees_everything(principal) and not guest_view(principal)


def visible_voice_entries(principal, entries: list) -> list:
    if sees_private_voices(principal):
        return entries
    return [e for e in entries if not e.get("is_private")]


def can_see_voice_entry(principal, entry: dict | None) -> bool:
    return entry is not None and (sees_private_voices(principal) or not entry.get("is_private"))


def _everything(principal, writing: bool) -> bool:
    return may_override(principal) if writing else _sees_everything(principal)


def user_id(principal):
    return None if principal is None else principal.get("user_id")


def _is_owner(principal, row) -> bool:
    uid = user_id(principal)
    return uid is not None and row.get("owner_user_id") == uid


def _owns(principal, owner_user_id, writing: bool) -> bool:
    """An item made at the PC has no account owner, and only an admin sits
    at the PC, so an admin away from the PC changes PC-made items as their
    own work (owner decision 2026-10-18: otherwise a remote admin could not
    start a job on a title they made at the PC). Other members' private
    items stay PC-only for admins."""
    if writing and owner_user_id is None:
        return bool(principal.get("is_admin"))
    uid = user_id(principal)
    return uid is not None and owner_user_id == uid


def _visible(principal, kind: str, row: dict, writing: bool = False,
             guest_aware: bool = True) -> bool:
    """Must agree with the `visible_to` SQL in db.list_dramas/list_series.
    `writing`: may the principal change it (the admin override needs
    `may_override`; everyone else changes what they can see).
    `guest_aware=False`: the check before a change, which must not start
    failing for the PC owner's own tools (the browser extension, background
    work) because someone else has the window on Guest."""
    if _everything(principal, writing) and (not guest_aware or writing or not guest_view(principal)):
        return True
    if kind == "drama":
        uid = user_id(principal)
        if row.get("series_id") is not None and uid is not None \
                and row.get("series_owner_user_id") == uid:
            return True
        if row.get("series_is_private"):
            # A PC-made private series lends no rights over a member's title
            # in it: only the title's own (PC-made) ownership counts.
            return (writing and row.get("series_owner_user_id") is None
                    and _owns(principal, row.get("owner_user_id"), writing))
    return _owns(principal, row.get("owner_user_id"), writing) or not row["is_private"]


def _item_id(item_id) -> int:
    """A malformed or out-of-range id (SQLite integers are 64-bit) is a 404,
    like any other id that matches nothing."""
    try:
        value = int(item_id)
    except (TypeError, ValueError, OverflowError):
        raise NotFoundError("Not found.") from None
    if not -2**63 <= value < 2**63:
        raise NotFoundError("Not found.")
    return value


def can_see(principal, kind: str, item_id: int) -> bool:
    if kind not in _KINDS:
        raise InvalidInputError("Unknown item kind.")
    row = db.get_item_ownership(kind, _item_id(item_id))
    return bool(row) and _visible(principal, kind, row)


def can_see_drama(principal, drama_id: int) -> bool:
    return can_see(principal, "drama", drama_id)


def can_edit(principal, kind: str, item_id: int) -> bool:
    """Visibility-based (user decision 1), except that an admin without the
    override edits only what a member could; the lines.edit permission is
    checked separately by the API layer."""
    if kind not in _KINDS:
        raise InvalidInputError("Unknown item kind.")
    row = db.get_item_ownership(kind, _item_id(item_id))
    return bool(row) and _visible(principal, kind, row, writing=True)


def can_edit_drama(principal, drama_id: int) -> bool:
    return can_edit(principal, "drama", drama_id)


def _not_found(kind: str):
    return NotFoundError("Title not found." if kind == "drama" else "Series not found.")


def require_drama(drama_id) -> dict:
    """The title's row, or NotFoundError(404) when no such title exists."""
    drama = db.get_drama(drama_id)
    if drama is None:
        raise NotFoundError(f"No title with id {drama_id}.")
    return drama


_MEMBER_OWN_TITLES_ONLY = "You can upload only into titles you made."
_ADMIN_CHANGE_AT_PC = "An admin can change other people's private items only at the PC."


def require_own_drama(principal, drama_id) -> None:
    """A member may put media only into a title they made: a shared title they can
    edit would otherwise let them swap its audio. Admins and calls with no
    principal are not held to it."""
    if principal is None or principal.get("is_admin"):
        return
    row = require_drama(drama_id)
    if not _is_owner(principal, row):
        raise ForbiddenError(_MEMBER_OWN_TITLES_ONLY)


def require_visible(principal, kind: str, item_id: int) -> None:
    """Raises NotFoundError (404) for a missing or invisible item alike."""
    if not can_see(principal, kind, item_id):
        raise _not_found(kind)


def require_editable(principal, kind: str, item_id: int) -> None:
    """require_visible, then ForbiddenError (403) for an item the principal
    sees but may not change (an admin away from the PC)."""
    if kind not in _KINDS:
        raise InvalidInputError("Unknown item kind.")
    row = db.get_item_ownership(kind, _item_id(item_id))
    if not row or not _visible(principal, kind, row, guest_aware=False):
        raise _not_found(kind)
    if not _visible(principal, kind, row, writing=True):
        raise ForbiddenError(_ADMIN_CHANGE_AT_PC)


def require_series_owner(principal, series_id) -> None:
    """For deleting a series: 404 when the principal can't see it, 403
    unless they own it or may override (an admin at the PC, the local
    owner). Stricter than require_editable: seeing a shared series is
    enough to edit it, not to delete it for everyone."""
    series_id = _item_id(series_id)
    row = db.get_item_ownership("series", series_id)
    if not row or not _visible(principal, "series", row):
        raise _not_found("series")
    if not (may_override(principal) or _is_owner(principal, row)):
        raise ForbiddenError("Only the series' owner or an admin at the PC can delete it.")


def require_copy_source(principal, series_id) -> None:
    """For copying glossary terms out of a series: it must be visible and,
    if private, the principal's own -- an admin who sees every series still
    never copies another user's private glossary. 404 otherwise, so a
    private series' existence isn't revealed."""
    series_id = _item_id(series_id)
    row = db.get_item_ownership("series", series_id)
    if not row or not _visible(principal, "series", row):
        raise _not_found("series")
    if row["is_private"] and row.get("owner_user_id") != user_id(principal):
        raise _not_found("series")


def can_edit_shared_group(principal, group: dict) -> bool:
    """A shared glossary group is visible by name to everyone but changed only by
    its creator or whoever may override (an admin at the PC); a group made at the
    PC has no account owner, like a PC-made series (see _owns)."""
    return _everything(principal, True) or _owns(principal, group.get("owner_user_id"), True)


def visible_to_filter(principal):
    """The `visible_to` argument for db.list_dramas / db.list_series:
    None when the principal sees everything, else their user id (-1 for a
    principal with no id, so only shared items match)."""
    if _sees_everything(principal) and not guest_view(principal):
        return None
    uid = user_id(principal)
    return -1 if uid is None else uid


def filter_visible_drama_ids(principal, drama_ids) -> list:
    """The ids (same order, duplicates dropped) the principal may see.
    Each id is checked individually -- never matched by position."""
    out, seen = [], set()
    for did in drama_ids:
        did = _item_id(did)
        if did in seen:
            continue
        seen.add(did)
        if can_see_drama(principal, did):
            out.append(did)
    return out


def get_share_by_default(principal) -> bool:
    """Off unless chosen: new items are private by default (user decision
    2026-09-30). A stored value, even from before that decision, is kept."""
    uid = None if principal is None or principal.get("is_local_owner") else user_id(principal)
    if uid is None:
        return bool(db.get_app_setting(HOUSEHOLD_SHARE_KEY, False))
    user = db.auth_get_user(uid)
    if not user:
        raise NotFoundError("User not found.")
    return bool(user.get("share_by_default"))


def set_share_by_default(principal, share: bool) -> bool:
    share = bool(share)
    uid = None if principal is None or principal.get("is_local_owner") else user_id(principal)
    if uid is None:
        db.set_app_setting(HOUSEHOLD_SHARE_KEY, share)
    elif not db.auth_update_user(uid, share_by_default=int(share)):
        raise NotFoundError("User not found.")
    return share


def new_item_defaults(principal) -> dict:
    """Fields to stamp on a new drama/series: its creator (None for the
    local owner / auth off) and `is_private = not share_by_default`."""
    return {"owner_user_id": user_id(principal),
            "is_private": int(not get_share_by_default(principal))}


def set_private(principal, kind: str, item_id: int, private: bool) -> dict:
    """Only the item's owner or an admin/local owner may change it. An item
    the principal can't see is a 404; a visible one they don't own is 403."""
    if kind not in _KINDS:
        raise InvalidInputError("Unknown item kind.")
    item_id = _item_id(item_id)
    row = db.get_item_ownership(kind, item_id)
    if not row or not _visible(principal, kind, row):
        raise NotFoundError("Title not found." if kind == "drama" else "Series not found.")
    admin = _admin_anywhere(principal)
    if not may_set_private(principal, row.get("owner_user_id")):
        raise ForbiddenError("Only the owner or an admin can change this.")
    # User decision 4: only whole series, or dramas with no series. A drama
    # in a series follows it, so neither direction is a real change.
    if kind == "drama" and row.get("series_id") is not None:
        raise ConflictError(_DRAMA_IN_SERIES_MESSAGE)
    # Flipping the series flips who sees the PC's dramas in it too.
    if kind == "series" and not admin and db.series_has_unowned_drama(item_id):
        raise ConflictError(_PC_DRAMA_IN_SERIES_MESSAGE)
    if db.set_item_private(kind, item_id, private, allow_others_dramas=admin):
        from services import auth_service
        auth_service.write_audit(user_id(principal), "sharing.set_private",
                                 f"{kind} {item_id}: private={bool(private)}")
        return {"kind": kind, "id": item_id, "is_private": bool(private)}
    if kind == "drama":
        raise ConflictError(_DRAMA_IN_SERIES_MESSAGE)   # it joined a series meanwhile
    # Otherwise those dramas would vanish for the people who own them.
    raise ConflictError("Move other people's titles out of this series first.")


def may_set_private(principal, owner_user_id) -> bool:
    """Whether to offer the Library's sharing button: set_private's own
    permission rule (an admin away from the PC counts PC-made items as their
    own), without the series-content checks that only the flip can judge."""
    return may_override(principal) or _owns(principal, owner_user_id, True)


SHARING_PAGE_MAX = 200


def owner_name(row) -> str:
    if row["owner_user_id"] is None:
        return "PC owner"
    if row["owner_found"] is None:
        return "Removed user"
    name = (row["owner_display_name"] or "").strip()
    # Never show an email, even one typed in as a display name.
    return name if name and "@" not in name else f"User {row['owner_user_id']}"


def list_sharing(principal, offset: int = 0, limit: int = 100) -> dict:
    """Who can see each series and drama, for admins and the local owner
    (the route is admin-only too). Owners are named by display name, never
    by email. A drama in a series follows the series' flag. On the PC's Guest
    profile only shared items are listed, as on every other screen."""
    if not _sees_everything(principal):
        raise ForbiddenError("Only an admin can see every item's sharing.")
    if not 0 <= offset < 2**31 or not 1 <= limit <= SHARING_PAGE_MAX:
        raise InvalidInputError(f"offset must be 0 or more and limit 1 to {SHARING_PAGE_MAX}.")
    total, rows = db.list_item_sharing(limit, offset, shared_only=guest_view(principal))
    items = [{"kind": r["kind"], "id": r["id"], "title": r["title"] or "",
              "owner_name": owner_name(r), "owner_user_id": r["owner_user_id"],
              "created_at_pc": r["owner_user_id"] is None,
              "is_private": bool(r["is_private"]),
              "series_id": r["series_id"], "series_name": r["series_name"],
              "series_is_private": None if r["series_is_private"] is None
              else bool(r["series_is_private"])}
             for r in rows]
    return {"total": total, "offset": offset, "limit": limit, "items": items}


def _in_others_private_series(kind: str, row: dict, owner_user_id) -> bool:
    """A member can't see a title inside someone else's private series
    (_visible), so giving it to them would hand them nothing. The PC owner
    (None) sees everything. db.set_item_owner repeats this in its write."""
    return (kind == "drama" and bool(row.get("series_is_private")) and owner_user_id is not None
            and owner_user_id != row.get("series_owner_user_id"))


def set_owner(principal, kind: str, item_id, owner_user_id) -> dict:
    """An admin gives an item to another account, or to the PC (None).
    Away from the PC an admin changes only what set_private lets them flip
    there (their own items and PC-made ones), so another member's item still
    changes owner only at the PC (2026-09-30 rule). A private series takes
    its old owner's titles along (db.set_item_owner): they could not see them
    any more, and a title can't be given away on its own while it is in
    someone else's private series."""
    if kind not in _KINDS:
        raise InvalidInputError("Unknown item kind.")
    if not _admin_anywhere(principal):
        raise ForbiddenError("Only an admin can change who owns an item.")
    item_id = _item_id(item_id)
    row = db.get_item_ownership(kind, item_id)
    if not row or not _visible(principal, kind, row):   # Guest at the PC: as set_private
        raise _not_found(kind)
    if not may_set_private(principal, row.get("owner_user_id")):
        raise ForbiddenError(_ADMIN_CHANGE_AT_PC)
    if owner_user_id is not None:
        user = (db.auth_get_user(owner_user_id)
                if isinstance(owner_user_id, int) and not isinstance(owner_user_id, bool)
                and 0 < owner_user_id < 2**63 else None)
        if not user or not user.get("is_active"):
            raise InvalidInputError("Pick an active account, or the PC.")
    if _in_others_private_series(kind, row, owner_user_id):
        raise ConflictError(_OWNER_IN_PRIVATE_SERIES_MESSAGE)
    changed = db.set_item_owner(kind, item_id, owner_user_id, row.get("owner_user_id"))
    if not changed:
        now = db.get_item_ownership(kind, item_id)
        if now is None:
            raise _not_found(kind)
        if _in_others_private_series(kind, now, owner_user_id):
            raise ConflictError(_OWNER_IN_PRIVATE_SERIES_MESSAGE)
        raise ConflictError(_OWNER_CHANGED_MESSAGE)
    from services import auth_service
    titles = changed["titles_moved"]
    # A log line is cut at 500 characters, so a long list of ids goes on in more of them.
    lists = [f", titles={','.join(map(str, titles[i:i + 30]))}" for i in range(0, len(titles), 30)]
    for moved in lists or [""]:
        auth_service.write_audit(user_id(principal), "sharing.set_owner",
                                 f"{kind} {item_id}: owner={owner_user_id}, was={row.get('owner_user_id')}{moved}")
    owner = db.auth_get_user(owner_user_id) if owner_user_id is not None else None
    name = owner_name({"owner_user_id": owner_user_id,
                        "owner_found": owner and owner["id"],
                        "owner_display_name": owner and owner.get("display_name")})
    return {"kind": kind, "id": item_id, "owner_user_id": owner_user_id, "owner_name": name,
            "titles_moved": titles}


def check_series_assignment(principal, series_id, drama_owner_user_id) -> int:
    """Guard for putting a drama into a series (create or move). A series
    the principal can't see is a 404. A private series only takes dramas
    with the same owner as the series (a PC-made drama, owned by no one, only
    a series the PC owns) -- otherwise a user could hide someone else's
    drama, or a shared one made at the PC, by moving it into their own
    private series: 409, except for admins. The write itself must still use
    db.assign_drama_series, which re-checks the second rule atomically
    (see assign_drama_series for when an admin skips it). Returns the series id."""
    series_id = _item_id(series_id)
    row = db.get_item_ownership("series", series_id)
    if not row or not _visible(principal, "series", row):
        raise NotFoundError("Series not found.")
    if not _visible(principal, "series", row, writing=True):
        raise ForbiddenError(_ADMIN_CHANGE_AT_PC)
    if row["is_private"] and drama_owner_user_id != row.get("owner_user_id") \
            and not _admin_anywhere(principal):
        raise ConflictError(_PRIVATE_SERIES_MESSAGE)
    return series_id


def require_share_confirmed(drama_id: int, target: dict) -> None:
    """A private title is there for everyone to see once it is in a shared
    series, so that move waits until the person has said yes: 422, with
    details.reason "confirm_share", which the caller answers by sending
    `confirm_share`. Asked here and not in each picker, because a page can't
    know: its list may be out of date, and at the PC sign-in is off even when
    a household can see the library. `target`: the series' own fields, or
    `new_item_defaults` for one not made yet."""
    row = db.get_item_ownership("drama", drama_id)
    if row and (row["is_private"] or row["series_is_private"]) and not target["is_private"]:
        raise InvalidInputError(_CONFIRM_SHARE_MESSAGE, details={"reason": CONFIRM_SHARE})


def assign_drama_series(principal, drama_id, series_id, confirm_share: bool = False,
                        fields: dict | None = None, was: dict | None = None) -> bool:
    """Moves an existing drama into a series under `check_series_assignment`,
    with the private-series rule re-checked in the same write. Clears the
    drama's own private flag (user decision 4). The title must be one the
    principal may change: moving it clears that flag, so an admin away from
    the PC must not be able to publish a member's private title this way.
    `confirm_share`: see require_share_confirmed; also decided in the write.
    A title being created passes it: its private flag is only the default it
    got a moment ago, not something anyone chose. `fields` are saved in that
    write too, so a refused one leaves nothing half done; False when it was
    refused because the title no longer holds `was` (db.update_drama_if)."""
    require_editable(principal, "drama", drama_id)
    drama = db.get_item_ownership("drama", _item_id(drama_id))
    if not drama:
        raise NotFoundError("Title not found.")
    series_id = check_series_assignment(principal, series_id, drama.get("owner_user_id"))
    series = db.get_item_ownership("series", series_id) or {}
    # The guard is dropped only where the admin's right over the series
    # can't change before the write: an admin away from the PC reaches a
    # member's series only while it is shared, and it may go private meanwhile.
    unguarded = _admin_anywhere(principal) and (
        may_override(principal) or _owns(principal, series.get("owner_user_id"), True))
    if db.assign_drama_series(drama["id"], series_id, allow_others_dramas=unguarded,
                              share_private=confirm_share, fields=fields, was=was):
        return True
    if _changed(drama["id"], was):
        return False
    now = db.get_item_ownership("series", series_id)
    if not now:
        raise NotFoundError("Series not found.")
    if not confirm_share:
        require_share_confirmed(drama["id"], now)
    raise ConflictError(_PRIVATE_SERIES_MESSAGE)   # the series went private meanwhile


def _changed(drama_id: int, was: dict | None) -> bool:
    row = db.get_drama(drama_id) or {}
    return any(row.get(k) != v for k, v in (was or {}).items())


def unassign_drama_series(principal, drama_id, fields: dict | None = None, was: dict | None = None) -> bool:
    """Takes a drama the principal can see out of its series (parity P11).
    Leaving a private series keeps the drama private (db.unassign_drama_series).
    `fields`, `was` and the answer: as in assign_drama_series."""
    drama = db.get_item_ownership("drama", _item_id(drama_id))
    if not drama or not _visible(principal, "drama", drama):
        raise NotFoundError("Title not found.")
    if not _visible(principal, "drama", drama, writing=True):
        raise ForbiddenError(_ADMIN_CHANGE_AT_PC)
    if db.unassign_drama_series(drama["id"], fields, was):
        return True
    if _changed(drama["id"], was):
        return False
    raise NotFoundError("Title not found.")


def check_new_series_assignment(principal, name: str, drama_owner_user_id) -> None:
    """Pre-check for get_or_create_series_for + assign_drama_series, so a
    refused move never leaves a new, empty series behind (db has no
    delete_series): the name must be free or name a series the principal
    can see and may put this drama in, and a series created now (owned by
    the principal, private unless they share by default) must accept it."""
    name = (name or "").strip()
    if not name:
        raise InvalidInputError("A series name is required.")
    existing = db.get_series_id_by_name(name)
    if existing is not None:
        if not can_edit(principal, "series", existing):
            raise ConflictError("That series name is taken")
        check_series_assignment(principal, existing, drama_owner_user_id)
        return
    new = new_item_defaults(principal)
    if new["is_private"] and drama_owner_user_id != new["owner_user_id"] and not _admin_anywhere(principal):
        raise ConflictError(_NEW_SERIES_PRIVATE_MESSAGE)


def get_or_create_series_for(principal, name: str) -> int:
    """Visibility-aware `db.get_or_create_series`: reuses an existing series
    only if the principal can see it; a name taken by a series they can't
    see is refused (user decision 2) rather than joined. A new series is
    stamped with `new_item_defaults`. The create is insert-only, so losing a
    race with another user creating the same name gets their series only
    when the caller could have joined it anyway."""
    name = (name or "").strip()
    if not name:
        raise InvalidInputError("A series name is required.")
    existing = db.get_series_id_by_name(name)
    if existing is None:
        try:
            return db.create_series(name, **new_item_defaults(principal))
        except sqlite3.IntegrityError:
            # Someone created this name since the lookup (two members saving
            # into the same new series at once): theirs is judged like any
            # existing series, so one the caller can see is joined.
            existing = db.get_series_id_by_name(name)
            if existing is None:
                raise ConflictError("That series name is taken") from None
    if can_edit(principal, "series", existing):
        return existing
    raise ConflictError("That series name is taken")


# --- who is acting (lib/acting.py), and jobs ---------------------------
# Paid calls made in an API request are logged for its signed-in user.
db.set_spender_lookup(acting_user_id)


def _acting_may_use_hosted_default() -> bool:
    principal = acting_principal()
    return principal is None or "engines.paid" in (principal.get("permissions") or ())


engine_registry.set_hosted_default_caller_check(_acting_may_use_hosted_default)


def sees_learned_style(principal, profile) -> bool:
    """A learned style profile is distilled from every edit its learner
    could see, which for an admin or the PC owner includes other members'
    private edits, so only owner and admins may see or apply it (owner
    decision 2026-10-14). A member also gets the profile they learned
    themselves: it is built only from edits they could see, so it leaks
    nothing. A profile with no `learned_by` was learned at the PC or
    before this rule."""
    if _sees_everything(principal):
        return True
    uid = user_id(principal)
    return uid is not None and (profile or {}).get("learned_by") == uid


_REPLACE_NEEDS_EDIT = "Replacing existing lines or speakers needs permission to edit lines."


def acting_may_edit_lines() -> bool:
    """No principal noted means the local owner, auth off or a job's own
    thread, which hold every permission."""
    principal = acting_principal()
    return principal is None or "lines.edit" in principal.get("permissions", ())


def require_acting_lines_edit() -> None:
    """For a job whose route needs only `jobs.start` but whose request would
    replace text or speakers already there: that is an edit, so the caller
    must also hold `lines.edit` (owner decision 2026-10-10)."""
    if not acting_may_edit_lines():
        raise ForbiddenError(_REPLACE_NEEDS_EDIT)


def sees_every_job(principal) -> bool:
    """Admins, the local owner and auth off (None) see every job."""
    return _sees_everything(principal)


# db.get_item_ownership's drama fields, for many dramas at once. Kept beside
# the rule that reads them; a test checks every row against that function.
_DRAMA_OWNERSHIP_SQL = (
    "SELECT d.id, d.owner_user_id, COALESCE(d.is_private, 0) AS is_private, d.series_id, "
    "COALESCE(s.is_private, 0) AS series_is_private, s.owner_user_id AS series_owner_user_id "
    "FROM dramas d LEFT JOIN series s ON s.id = d.series_id WHERE d.id IN ({})")
# Under SQLite's oldest bound-parameter limit (999).
_OWNERSHIP_BATCH = 500


def job_drama_ownership(principal, job_ids) -> dict:
    """{drama_id: ownership row} for the dramas these jobs run on, read in
    one query (one per _OWNERSHIP_BATCH titles) instead of one per job, for
    can_see_job/owns_job's `drama_rows`. A missing drama has no entry.
    Empty when the principal owns every job and nothing needs reading."""
    if principal is None or principal.get("is_local_owner"):
        return {}
    ids = sorted({d for d in map(background_jobs.drama_id_of_job, job_ids) if d is not None})
    rows = {}
    with contextlib.closing(db.get_conn()) as conn:
        for start in range(0, len(ids), _OWNERSHIP_BATCH):
            batch = ids[start:start + _OWNERSHIP_BATCH]
            sql = _DRAMA_OWNERSHIP_SQL.format(",".join("?" * len(batch)))
            rows.update((r["id"], dict(r)) for r in conn.execute(sql, batch))
    return rows


def can_see_job(principal, job_id, owner_user_id, writing: bool = False,
                drama_rows=None) -> bool:
    """Admins, the local owner and auth off see every job. A drama's job
    (`<prefix><drama_id>`) is visible to whoever can see that drama --
    its starter included, so a drama that went private stops showing its
    jobs to them (review L-1). Any other job is visible only to the user
    who started it: another user's or the PC's Discover/Sources/Live/
    library job is hidden. Seeing a job is not leave to stop it
    (may_cancel_job). `writing` (changing a Live follow): an admin without
    the override may act only on what a member could see. `drama_rows`:
    job_drama_ownership's result, read once for a whole list."""
    if _everything(principal, writing):
        return True
    drama_id = background_jobs.drama_id_of_job(job_id)
    if drama_id is not None and drama_rows is not None:
        row = drama_rows.get(drama_id)
        return bool(row) and _visible(principal, "drama", row, writing)
    if drama_id is not None:
        return (can_edit_drama if writing else can_see_drama)(principal, drama_id)
    uid = user_id(principal)
    return uid is not None and owner_user_id == uid


def _owns_drama(principal, drama_id, drama_rows=None) -> bool:
    uid = user_id(principal)
    row = (drama_rows.get(drama_id) if drama_rows is not None
           else db.get_item_ownership("drama", drama_id))
    return uid is not None and bool(row) and row.get("owner_user_id") == uid


def owns_job(principal, job_id, owner_user_id, drama_rows=None) -> bool:
    """Is this the caller's own job (`owned_by_me`): one they can see that
    they started, or that runs on a title they own, whoever started it
    (also a job with no recorded starter, such as one a job's own thread
    started: bulk_series_translate's translate_<id>). A job with no title
    and no starter (started at the PC, or a row from before
    starters were recorded) is no member's. Auth off and the local owner
    own every job. A member may cancel exactly these (may_cancel_job).
    `drama_rows`: as can_see_job."""
    if principal is None or principal.get("is_local_owner"):
        return True
    uid = user_id(principal)
    if uid is None or not can_see_job(principal, job_id, owner_user_id, drama_rows=drama_rows):
        return False
    if owner_user_id is not None and owner_user_id == uid:
        return True
    drama_id = background_jobs.drama_id_of_job(job_id)
    return drama_id is not None and _owns_drama(principal, drama_id, drama_rows)


def may_cancel_job(principal, job_id, owner_user_id) -> bool:
    """Cancel and force stop: the caller's own jobs (owns_job), and for an
    admin, the local owner or auth off, every job. An admin may do this on
    the household listener too, unlike their other changes to other
    people's items, so a runaway job can be stopped from away (owner
    decision 2026-10-12). A member may not stop another member's job on a
    shared title: only its starter, the title's owner and admins can."""
    return _sees_everything(principal) or owns_job(principal, job_id, owner_user_id)


_CANCEL_REFUSED = "Only the person who started this job, the title's owner or an admin can stop it."


def require_drama_work_cancellable(principal, drama_id) -> None:
    """may_cancel_job for a title's work that records no starter (bulk
    translation batches): the title's owner, admins (from away too), the
    local owner and auth off. The caller has already checked visibility."""
    if not (_sees_everything(principal) or _owns_drama(principal, _item_id(drama_id))):
        raise ForbiddenError(_CANCEL_REFUSED)


def require_job_changeable(principal, job_id, owner_user_id) -> None:
    """For cancel/stop after the visibility check: 403 for a job the
    principal sees but may not stop (may_cancel_job)."""
    if not may_cancel_job(principal, job_id, owner_user_id):
        raise ForbiddenError(_CANCEL_REFUSED)

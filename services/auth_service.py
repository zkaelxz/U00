"""
services/auth_service.py -- users, allowlist, permissions, server-side
sessions and the audit log (see docs/remote-access-decision.md).

UI-free: plain dicts in and out, errors from `lib.errors`. Nothing
here knows about HTTP; `api/auth.py` is the FastAPI layer on top.

Security rules kept here:
- Session ids and CSRF tokens come from `secrets.token_urlsafe(32)`; only
  their SHA-256 hash is stored, the raw value is returned once by
  `create_session` and never again. Hashes are compared with
  `hmac.compare_digest`. No function returns a hash.
- Permissions are deny-by-default: only names in `PERMISSIONS` exist, and
  an unknown name is never granted.
- The allowlist is keyed by email for administration only. Matching a
  future Google login to a user is by `google_sub`, never by email alone
  (`bind_google_sub` refuses to rebind an already-bound user).
- Audit details go through `engine_backends.shared.redact_secrets` plus a
  scrub of long token-like runs, and are length-capped.
"""

import hashlib
import hmac
import ipaddress
import math
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from typing import Any

import db
from lib.device_label import device_label
from lib.errors import (ConflictError, ForbiddenError, InvalidInputError,
                                     NotFoundError, RateLimitedError, UnauthenticatedError,
                                     UnsupportedOperationError)
import paid_limits
from jobs import user_caps

# One catalogue, one place. Household defaults are granted to a newly
# allowlisted user; the opt-in list exists but is granted only explicitly.
# media.stream is a default (owner decision 2026-11-17): a new member's player
# was silent until an admin found the right switch. sources.import is a default
# for the same reason (owner decision 2026-11-24): Find could search from a phone
# but not import what it found. library.create is a default too (owner decision
# 2026-11-24, "members add a title and bulk import on phone"): a member makes
# titles of their own, capped by `drama_service.MEMBER_TITLE_LIMIT`, and an admin
# can still take it away per person. Accounts that existed then were granted it
# once by a migration; any other account keeps what it holds. live.delayed_player is
# a default too (owner decision 2026-11-29, "give it to members by default"): it only
# matters to someone who can also start Live (media.import_url).
HOUSEHOLD_DEFAULT_PERMISSIONS = (
    "library.read", "lines.read", "lines.edit", "jobs.start", "jobs.cancel", "review.use",
    "media.stream", "sources.import", "library.create", "live.delayed_player",
)
OPT_IN_PERMISSIONS = (
    "media.import_url", "engines.paid", "extension.send", "media.upload_member",
)
# What a member account can hold; an admin can give or take each from the People screen.
MEMBER_PERMISSIONS = HOUSEHOLD_DEFAULT_PERMISSIONS + OPT_IN_PERMISSIONS
ADMIN_PERMISSIONS = (   # the `admin.*` family; only is_admin users hold these
    "admin.library", "admin.settings", "admin.diagnostics", "admin.diagnostics.read",
    "admin.users.read", "admin.users",
)
# Every admin permission is view (GET routes only), away write or write. An
# admin session on the internet-facing household listener keeps view and
# away write and loses write (PC-only). A permission in no list is treated
# as write. Away write is managing member accounts (owner decision
# 2026-10-30, "admin can do as much as possible remotely"): every change to
# an admin account stays PC-only (_require_pc_for_admin), since a remote
# session has no second factor and could otherwise lock the owner out. The
# write families mix reads with writes, so they are write as a whole.
ADMIN_VIEW_PERMISSIONS = ("admin.users.read", "admin.diagnostics.read")
ADMIN_AWAY_WRITE_PERMISSIONS = ("admin.users",)
ADMIN_WRITE_PERMISSIONS = ("admin.library", "admin.settings", "admin.diagnostics")
ADMIN_HOUSEHOLD_PERMISSIONS = ADMIN_VIEW_PERMISSIONS + ADMIN_AWAY_WRITE_PERMISSIONS
# Held only through the admin flag, like admin.*, but outside that family so
# a route can pair it with a household permission and the household listener
# keeps it. Away from the PC it also needs the PC's remote-uploads switch
# (api.remote_uploads.away_principal); members never hold it.
UPLOAD_PERMISSION = "media.upload"
# The member's own right to upload audio/video into titles they own (owner
# decision 2026-11-27, "members may upload from their phones, with a size limit"). Off
# by default and granted per person; it covers only the media upload routes,
# not covers, subtitles, novel text or comic pages, and is held to the
# member upload limit setting. An admin
# holds it through the admin flag but, away from the PC, loses it with
# media.upload while the remote-uploads switch is off.
MEMBER_UPLOAD_PERMISSION = "media.upload_member"
# Updating Baihe from the website (owner decision 2026-10-30): an admin may
# from away too, with no PC switch; the update source is fixed to this copy's
# own git remote and nothing in the request chooses it.
UPDATE_PERMISSION = "system.update"
# Opening the self-contained pages in the data folder's private-pages folder
# (services/private_pages_service.py). They embed private audio and video, so
# only the admin flag grants it and an admin keeps it on the household listener.
PRIVATE_PAGES_PERMISSION = "pages.private"
ADMIN_ONLY_PERMISSIONS = (UPLOAD_PERMISSION, UPDATE_PERMISSION, PRIVATE_PAGES_PERMISSION)
ADMIN_FLAG_PERMISSIONS = ADMIN_PERMISSIONS + ADMIN_ONLY_PERMISSIONS
PERMISSIONS = (HOUSEHOLD_DEFAULT_PERMISSIONS + OPT_IN_PERMISSIONS + ADMIN_PERMISSIONS
               + ADMIN_ONLY_PERMISSIONS)
PAID_PERMISSION = "engines.paid"
MAX_MEMBER_PAID_CAP_USD = 100000.0

# library.db tables that hold who may sign in, what they may do and members'
# own API keys. A library restore never takes them from the upload: it keeps the live
# library's rows of RESTORE_LIVE_TABLES and leaves the rest empty (every
# session is revoked), so an old or crafted backup can't bring back a
# revoked extension device token or plant one. A user backup leaves them all out.
# The one exception is RESTORE_ACCOUNT_TABLES (no secrets in them): a library
# with no accounts yet (a rebuilt PC) takes them from the backup, so its
# titles' owners resolve again (owner decision, 2026-10), but only as members
# with no more than the household defaults
# (library_restore_sql.limit_restored_accounts): a backup file is not trusted
# to make anyone an admin.
RESTORE_LIVE_TABLES = ("users", "user_permissions", "audit_log", "extension_device_tokens",
                       "member_api_keys")
RESTORE_KEPT_TABLES = RESTORE_LIVE_TABLES + ("auth_sessions",)
RESTORE_ACCOUNT_TABLES = ("users", "user_permissions")

# Defaults; `configure_timeouts` (from the API settings, BAIHE_API_SESSION_*)
# may change them at startup. Both are enforced on every lookup, so a
# shorter setting also applies to sessions created before it.
DEFAULT_IDLE_TIMEOUT_DAYS = 14
DEFAULT_ABSOLUTE_TIMEOUT_DAYS = 30
IDLE_TIMEOUT_SECONDS = DEFAULT_IDLE_TIMEOUT_DAYS * 24 * 3600
ABSOLUTE_TIMEOUT_SECONDS = DEFAULT_ABSOLUTE_TIMEOUT_DAYS * 24 * 3600
_TOUCH_INTERVAL_SECONDS = 60
_MAX_EMAIL = 254
_MAX_TOKEN_LEN = 200
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TOKENISH_RE = re.compile(r"[A-Za-z0-9_-]{32,}")
_MAX_AUDIT_DETAIL = 500
AUDIT_PAGE_MAX = 200
_AUDIT_EMAIL_FIELD_RE = re.compile(r"(\bemail )(\S+)")
_ADDRESS_RE = re.compile(r"[^\s@*]+@[^\s@]+")
# A URL, a Windows drive path, a UNC path, or an absolute POSIX path of two
# or more segments ("::/48" in an IPv6 prefix is not one: the slash follows
# a colon).
_PATHISH_RE = re.compile(
    r"(?:\b[a-z][a-z0-9+.-]*://|\b[A-Za-z]:[\\/]|\\\\|(?<![\w.:/])/(?=[^\s/]+/))\S*",
    re.I)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _norm_email(email) -> str:
    email = (email or "").strip().lower()
    if not email or len(email) > _MAX_EMAIL or not _EMAIL_RE.match(email):
        raise InvalidInputError("A valid email address is required.")
    return email


def _public_user(row: dict) -> dict:
    return {"id": row["id"], "email": row["email"], "display_name": row["display_name"] or "",
            "is_admin": bool(row["is_admin"]), "is_active": bool(row["is_active"]),
            "has_google_binding": bool(row["google_sub"]), "created_at": row["created_at"]}


def _require_user(user_id: int) -> dict:
    row = db.auth_get_user(user_id)
    if not row:
        raise NotFoundError("User not found.")
    return row


# --- audit ---------------------------------------------------------------

def _scrub_detail(detail) -> str:
    from engine_backends.shared import redact_secrets
    text = redact_secrets(str(detail or ""))
    return _TOKENISH_RE.sub("[REDACTED]", text)[:_MAX_AUDIT_DETAIL]


def write_audit(user_id, action: str, detail: str = ""):
    db.auth_insert_audit(user_id, str(action)[:80], _scrub_detail(detail))


def list_audit(limit: int = 100) -> list:
    return db.auth_list_audit(max(1, min(int(limit), 500)))


def mask_email(value: str) -> str:
    """"jane@gmail.com" -> "j***@gmail.com": the first character and the
    domain only, never the whole address. A one-character local part is
    hidden entirely; a value with no "@" becomes "***"."""
    local, at, domain = str(value or "").rpartition("@")
    if not at:
        return "***"
    return (local[0] if len(local) > 1 else "") + "***@" + domain


def _mask_emails(text: str) -> str:
    # The `email <value>` field of a refused sign-in (the value is whatever
    # Google sent, so it may lack an "@"), then any other address-like run.
    text = _AUDIT_EMAIL_FIELD_RE.sub(lambda m: m.group(1) + mask_email(m.group(2)), text)
    return _ADDRESS_RE.sub(lambda m: mask_email(m.group(0)), text)


def audit_page(limit: int = 50, before_id: int | None = None, action: str | None = None,
               user_id: int | None = None) -> dict:
    """The admin audit view: newest first, at most AUDIT_PAGE_MAX rows,
    `next_before_id` for the next (older) page or None at the end. Details
    are scrubbed again on the way out (rows written before a scrub rule
    existed), path-like text is dropped and email addresses are masked
    (mask_email; the stored row keeps the full address). Coarse IP prefixes
    that the sign-in audit stores (IPv4 /24, IPv6 /48) are kept."""
    limit = max(1, min(int(limit), AUDIT_PAGE_MAX))
    rows = db.auth_list_audit(limit + 1, before_id=before_id, action=action or None,
                              user_id=user_id)
    more = len(rows) > limit
    rows = rows[:limit]
    events = [{"id": r["id"], "ts": r["ts"], "user_id": r["user_id"],
               "action": r["action"],
               "detail": _mask_emails(_PATHISH_RE.sub("[hidden]",
                                                      _scrub_detail(r["detail_redacted"])))}
              for r in rows]
    return {"events": events, "next_before_id": rows[-1]["id"] if more and rows else None,
            "actions": db.auth_list_audit_actions()}


# --- allowlist / users -----------------------------------------------------

def add_user(email: str, display_name: str = "", actor_id=None) -> dict:
    """Allowlists an email with the household default permissions."""
    email = _norm_email(email)
    if db.auth_get_user_by_email(email):
        raise ConflictError("That user already exists.")
    try:
        uid = db.auth_create_user(email, display_name)
    except sqlite3.IntegrityError:   # a concurrent add won the race
        raise ConflictError("That user already exists.")
    for p in HOUSEHOLD_DEFAULT_PERMISSIONS:
        db.auth_grant_permission(uid, p)
    write_audit(actor_id, "user.add", f"user {uid}")
    return get_user(uid)


def get_user(user_id: int) -> dict:
    out = _public_user(_require_user(user_id))
    out["permissions"] = effective_permissions(user_id)
    return out


def list_users() -> list:
    return [dict(_public_user(r), permissions=effective_permissions(r["id"]))
            for r in db.auth_list_users()]


def deactivate_user(user_id: int, actor_id=None, keep_an_admin: bool = False,
                    member_only: bool = False) -> dict:
    """`keep_an_admin` refuses (409) to deactivate the last active admin.
    `python -m api deactivate` leaves it off: it is the local recovery path,
    and `grant-admin` brings an admin back. `member_only` (with
    keep_an_admin) refuses an admin in the same write (403), for callers
    away from the PC."""
    _require_user(user_id)
    if keep_an_admin:
        if not db.auth_deactivate_user_keeping_an_admin(user_id, member_only=member_only):
            if member_only and (db.auth_get_user(user_id) or {}).get("is_admin"):
                raise ForbiddenError(ADMIN_AT_PC_ONLY)
            raise ConflictError(_LAST_ADMIN)
    else:
        db.auth_update_user(user_id, is_active=0)
    db.auth_delete_user_sessions(user_id)
    _revoke_device_tokens(user_id, actor_id)
    from services import member_key_service   # it imports this module
    member_key_service.remove(user_id, actor_id=actor_id)
    # A shared glossary group would otherwise keep shaping other people's
    # series with terms nobody who made them can still change.
    db.detach_shared_glossary_owner_groups(user_id)
    _end_cast_links(user_id)
    _recheck_streams(user_id)
    write_audit(actor_id, "user.deactivate", f"user {user_id}")
    return get_user(user_id)


def activate_user(user_id: int, actor_id=None) -> dict:
    _require_user(user_id)
    db.auth_update_user(user_id, is_active=1)
    write_audit(actor_id, "user.activate", f"user {user_id}")
    return get_user(user_id)


_LAST_ADMIN = ("This is the last active admin. Baihe needs at least one, so it can't be "
               "deactivated.")


def _live_session_count(user_id: int, now: float) -> int:
    return sum(1 for s in db.auth_list_sessions(user_id) if _is_live(s, now))


def _last_seen_at(user_id: int):
    """When any device of this user last made a request, or None with no session row. Rows the idle
    timeout has expired stay until the startup sweep, so a person gone a few days still shows a time."""
    seen = [s["last_seen_at"] for s in db.auth_list_sessions(user_id)]
    return max(seen) if seen else None


def admin_list_users(actor_id=None, now: float | None = None) -> list:
    """The admin Users view: list_users plus each user's live session count
    and whether the row is the caller. No session details (no IP prefix or
    user agent)."""
    now = time.time() if now is None else now
    with_key = _users_with_own_key()
    spend, unpriced = db.get_month_spend_by_user(), db.get_month_unpriced_calls()
    return [_admin_view(u, actor_id, now, with_key, spend, unpriced) for u in list_users()]


def _users_with_own_key() -> set:
    from services import member_key_service   # it imports this module
    return member_key_service.user_ids_with_key()


def _admin_view(user: dict, actor_id, now: float, with_key: set | None = None,
                spend: dict | None = None, unpriced: dict | None = None) -> dict:
    if with_key is None:
        with_key = _users_with_own_key()
    if spend is None:
        spend = db.get_month_spend_by_user()
    if unpriced is None:
        unpriced = db.get_month_unpriced_calls()
    cap = (db.auth_get_user(user["id"]) or {}).get("monthly_paid_cap_usd")
    return dict(user, active_sessions=_live_session_count(user["id"], now),
                is_self=actor_id is not None and user["id"] == actor_id,
                has_own_ollama_key=user["id"] in with_key,
                last_seen_at=_last_seen_at(user["id"]),
                daily_job_limit=None if user["is_admin"] else user_caps.jobs_per_day(user["id"]),
                jobs_today=user_caps.jobs_today(user["id"]),
                month_paid_spend_usd=round(spend.get(user["id"], 0.0), 6),
                month_unpriced_calls=unpriced.get(user["id"], 0),
                monthly_paid_cap_usd=None if user["is_admin"] or cap is None else float(cap))


# No "a/b/c" in the text: the API error handler's path redaction would
# shorten it to ".../c".
ADMIN_AT_PC_ONLY = ("Admin accounts can only be changed at the PC. "
                    "Use: python -m api revoke-admin, deactivate or grant-admin, then <email>")


def _require_pc_for_admin(row, at_pc: bool):
    """Anything that changes an admin account is PC-only: a remote admin
    session could otherwise lock the owner out."""
    if row["is_admin"] and not at_pc:
        raise ForbiddenError(ADMIN_AT_PC_ONLY)


MAX_DISPLAY_NAME = 100   # matches AdminAddUserRequest and the form

ADD_AT_PC_ONLY = "People can only be added at the main PC."
ADD_PRESETS = ("member", "paid", "admin")


def _check_paid_cap(monthly_cap_usd) -> float:
    if isinstance(monthly_cap_usd, bool) or not isinstance(monthly_cap_usd, (int, float)) \
            or not 0 < monthly_cap_usd <= MAX_MEMBER_PAID_CAP_USD:
        raise InvalidInputError(f"Enter a limit above $0 and at most ${MAX_MEMBER_PAID_CAP_USD:,.0f}, "
                                "or clear it.")
    return float(monthly_cap_usd)


def admin_add_user(email: str, display_name: str = "", extension_send: bool = False,
                   actor_id=None, at_pc: bool = False, preset: str = "member",
                   monthly_paid_cap_usd=None) -> dict:
    """The People screen's "Add a person": `add_user` (household defaults),
    plus `extension.send` when asked; returns the admin_list_users row.
    `preset` "paid" also gives Paid engines with the member's own monthly
    limit (required, so a paid member never starts with only the library-wide
    cap as their brake); "admin" makes the account an admin (`grant_admin`).
    Every input is checked before anything is written.
    PC-only (403 elsewhere, checked before the email is looked at, so a
    remote session learns nothing about who is listed): a new account can
    sign in from the internet, and a remote admin session has no second
    factor."""
    if not at_pc:
        raise ForbiddenError(ADD_AT_PC_ONLY)
    if preset not in ADD_PRESETS:
        raise InvalidInputError("Choose Household member, Member + paid AI or Admin.")
    if preset == "paid":
        if monthly_paid_cap_usd is None:
            raise InvalidInputError("Enter their paid limit a month.")
        monthly_paid_cap_usd = _check_paid_cap(monthly_paid_cap_usd)
    elif monthly_paid_cap_usd is not None:
        raise InvalidInputError("Only Member + paid AI has a paid limit.")
    user = add_user(email, " ".join(str(display_name or "").split()), actor_id=actor_id)
    uid = user["id"]
    if preset == "admin":
        # An admin holds every right through the flag, so the extension switch would store a row that
        # only comes back on demotion.
        user = grant_admin(uid, actor_id=actor_id, at_pc=at_pc)
    else:
        if extension_send:
            user = grant_permission(uid, "extension.send", actor_id=actor_id)
        if preset == "paid":
            grant_permission(uid, PAID_PERMISSION, actor_id=actor_id)
            db.auth_update_user(uid, monthly_paid_cap_usd=monthly_paid_cap_usd)
            write_audit(actor_id, "user.paid_limit", f"user {uid}: ${monthly_paid_cap_usd:.2f}")
            user = get_user(uid)
    return _admin_view(user, actor_id, time.time())


ALREADY_ADMIN = "That user is already an admin."


def grant_admin(user_id: int, actor_id=None, at_pc: bool = False) -> dict:
    """Makes an active member an admin from the People screen, with the
    safety of `python -m api grant-admin` (grant_admin_local): PC-only (403
    elsewhere: a remote admin session has no second factor), audited, and the
    member's remote access keys are revoked so a device added away from the PC
    never becomes an admin's device; their sessions end too, so each device
    signs in again as the admin. It only ever adds an admin, so it can't leave
    Baihe without one. Checks: 403 away, 404, inactive (409), already an admin
    (409)."""
    if not at_pc:
        raise ForbiddenError(ADMIN_AT_PC_ONLY)
    row = _require_user(user_id)
    if not row["is_active"]:
        raise ConflictError("Activate the account first.")
    if row["is_admin"]:
        raise ConflictError(ALREADY_ADMIN)
    db.auth_update_user(user_id, is_admin=1)
    from services import device_token_service   # it imports this module
    device_token_service.revoke_all_for_user(user_id, actor_id=actor_id)
    db.auth_delete_user_sessions(user_id)
    _recheck_streams(user_id)
    write_audit(actor_id, "user.grant_admin", f"user {user_id}")
    return get_user(user_id)


def admin_delete_user(user_id: int, actor_id=None) -> dict:
    """The People screen's "Delete…" on a deactivated member: removes the
    account for good, so the email can be added again as a new person.
    Allowed from any device an admin is signed in on (owner decision
    2026-11-25; it can't be undone, so only a deactivated member). Checks: 404, own account (409), an
    admin (409: remove their admin rights first), still active (409:
    deactivate first, so every deactivation cleanup has already run).
    Titles, series and audit rows keep the old id; with no account behind
    it only admins see that person's private items. The shared-glossary
    detach is repeated because an account deactivated before that cleanup
    existed would otherwise keep its groups attached."""
    row = _require_user(user_id)
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("You can't delete your own account.")
    if row["is_admin"]:
        raise ConflictError("Remove their admin rights first.")
    if row["is_active"]:
        raise ConflictError("Deactivate the account first.")
    if not db.auth_delete_inactive_member(user_id):
        _require_user(user_id)
        raise ConflictError("That account changed just now. Reload and try again.")
    # After the delete, so a refused one leaves an account reactivated
    # meanwhile with its groups still linked; the groups keep the old id.
    db.detach_shared_glossary_owner_groups(user_id)
    # sources.db is a separate file, so no foreign key reaches this account's Grab places.
    from sources import phone_sync, store_last_page
    store_last_page.forget(user_id)
    phone_sync.forget(user_id)
    _recheck_streams(user_id)
    write_audit(actor_id, "user.delete", f"user {user_id}")
    return {"user_id": user_id, "deleted": True}


def admin_set_active(user_id: int, active: bool, actor_id=None, at_pc: bool = False) -> dict:
    """Admin activate/deactivate; returns the admin_list_users row. The
    caller can't deactivate their own account (409); an admin target needs
    `at_pc` (403); the last active admin can't be deactivated (409).
    `actor_id` None is the local owner, who has no users row and so can
    never be the target."""
    row = _require_user(user_id)
    if active:
        _require_pc_for_admin(row, at_pc)
        user = activate_user(user_id, actor_id=actor_id)
    else:
        if actor_id is not None and user_id == actor_id:
            raise ConflictError("You can't deactivate your own account.")
        _require_pc_for_admin(row, at_pc)
        user = deactivate_user(user_id, actor_id=actor_id, keep_an_admin=True,
                               member_only=not at_pc)
    return _admin_view(user, actor_id, time.time())


def admin_revoke_sessions(user_id: int, actor_id=None, at_pc: bool = False) -> dict:
    """Ends every session of another user (they can sign in again). Not the
    caller's own: that would sign them out mid-action (409; use Sign out).
    An admin target needs `at_pc` (403)."""
    row = _require_user(user_id)
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("To end your own sessions, use Sign out.")
    _require_pc_for_admin(row, at_pc)
    return {"user_id": user_id, "revoked": revoke_all_for_user(user_id, actor_id=actor_id,
                                                               member_only=not at_pc)}


def admin_list_devices(user_id: int, now: float | None = None) -> list:
    """The signed-in devices of another user, most recently used first. Reading an admin's list is
    allowed away from the PC: it changes nothing and shows the same coarse label and network prefix
    as the person's own list."""
    _require_user(user_id)
    return list_own_sessions(user_id, current_session_id=-1, now=now)


def admin_revoke_device(user_id: int, session_id: int, actor_id=None, at_pc: bool = False) -> dict:
    """Signs one device of another user out at once. Not the caller's own account (409: that list is
    in Settings, and Sign out also clears this device's cookies); an admin's device needs `at_pc` (403),
    like every change to an admin account. 404 for a session that is not this user's."""
    row = _require_user(user_id)
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("Your own devices are in Settings > Signed-in devices.")
    _require_pc_for_admin(row, at_pc)
    # Away from the PC the delete itself re-checks the user is no admin, so a grant-admin at the PC
    # landing after the read above cannot be overtaken.
    if not db.auth_delete_session(session_id, user_id, member_only=not at_pc):
        if not at_pc and (db.auth_get_user(user_id) or {}).get("is_admin"):
            raise ForbiddenError(ADMIN_AT_PC_ONLY)
        raise NotFoundError(_SESSION_NOT_FOUND)
    _recheck_streams(user_id)
    write_audit(actor_id, "session.revoke_device", f"user {user_id} session {session_id}")
    return {"revoked": 1}


_LAST_ADMIN_REVOKE = ("This is the last active admin. Baihe needs at least one, so their admin "
                      "rights can't be removed.")


def revoke_admin(user_id: int, actor_id=None, at_pc: bool = False) -> dict:
    """Makes an admin a normal member; returns the admin_list_users row.
    The account stays active; with no member permissions stored it gets the
    household defaults, so it isn't left empty. Their sessions end, so the
    next request (and any open event stream) re-checks as a member.
    Checks: 404, own account (409), away from the PC (403: admin accounts
    are PC-only), not an admin (409), last active admin (409, one guarded
    UPDATE, as for deactivate). `python -m api revoke-admin` passes at_pc=True."""
    row = _require_user(user_id)
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("You can't remove your own admin rights.")
    _require_pc_for_admin(row, at_pc)
    if not row["is_admin"]:
        raise ConflictError("That user isn't an admin.")
    if not db.auth_revoke_admin_keeping_an_admin(user_id):
        if not (db.auth_get_user(user_id) or {}).get("is_admin"):   # demoted meanwhile
            raise ConflictError("That user isn't an admin.")
        raise ConflictError(_LAST_ADMIN_REVOKE)
    if not [p for p in db.auth_get_permissions(user_id)
            if p in PERMISSIONS and p not in ADMIN_FLAG_PERMISSIONS]:
        for p in HOUSEHOLD_DEFAULT_PERMISSIONS:
            db.auth_grant_permission(user_id, p)
    db.auth_delete_user_sessions(user_id)
    if "extension.send" not in effective_permissions(user_id):
        _revoke_device_tokens(user_id, actor_id)
    _recheck_streams(user_id)
    write_audit(actor_id, "user.revoke_admin", f"user {user_id}")
    return _admin_view(get_user(user_id), actor_id, time.time())


def admin_set_permission(user_id: int, permission: str, granted: bool, actor_id=None) -> dict:
    """The People screen's rights toggles; returns the admin_list_users row.
    Only a member permission, only on an active member account: an admin
    holds every right through the admin flag, so a stored row would change
    nothing now and come back on demotion (409). That also rules out the
    caller's own account and any change to who is an admin, so no toggle
    can lock anyone out. Checks: 404, unknown or admin-only permission
    (422), own account, admin, inactive (409). The grant and revoke are
    the CLI's own (`grant_permission`, `revoke_permission`), so the audit
    row and the extension-token revoke come with them."""
    row = _require_user(user_id)
    if permission not in MEMBER_PERMISSIONS:
        raise InvalidInputError("Unknown permission.")
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("You can't change your own rights.")
    if row["is_admin"]:
        raise ConflictError("Admins hold every right.")
    if not row["is_active"]:
        raise ConflictError("Activate the account first.")
    if granted:
        grant_permission(user_id, permission, actor_id=actor_id)
    else:
        revoke_permission(user_id, permission, actor_id=actor_id)
    return _admin_view(get_user(user_id), actor_id, time.time())


def admin_set_paid_limit(user_id: int, monthly_cap_usd, actor_id=None) -> dict:
    """The People screen's monthly limit for a member's paid-engine spending
    (None clears it); returns the admin_list_users row. A member's paid calls
    run on the PC's keys, so this is the owner's brake per person, under the
    library-wide monthly cap. Only on a member account: an admin has none
    (409), which also rules out the caller's own account."""
    row = _require_user(user_id)
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("You can't set your own limit.")
    if row["is_admin"]:
        raise ConflictError("Admins have no limit of their own; the monthly cap in Settings applies.")
    if monthly_cap_usd is not None:
        monthly_cap_usd = _check_paid_cap(monthly_cap_usd)
    db.auth_update_user(user_id, monthly_paid_cap_usd=monthly_cap_usd)
    write_audit(actor_id, "user.paid_limit",
                f"user {user_id}: " + ("none" if monthly_cap_usd is None else f"${monthly_cap_usd:.2f}"))
    return _admin_view(get_user(user_id), actor_id, time.time())


MAX_MEMBER_JOBS_PER_DAY = 10000


def admin_set_job_limit(user_id: int, jobs_per_day, actor_id=None) -> dict:
    """The People screen's daily limit on the background jobs a member starts (None clears it); returns
    the admin_list_users row. Beside the running and waiting caps in jobs/user_caps.py, which are the
    same for everyone. Only on a member account: an admin has none (409), which also rules out the
    caller's own account."""
    row = _require_user(user_id)
    if actor_id is not None and user_id == actor_id:
        raise ConflictError("You can't set your own limit.")
    if row["is_admin"]:
        raise ConflictError("Admins have no daily job limit.")
    if jobs_per_day is not None and (isinstance(jobs_per_day, bool) or not isinstance(jobs_per_day, int)
                                     or not 0 < jobs_per_day <= MAX_MEMBER_JOBS_PER_DAY):
        raise InvalidInputError(f"Enter a whole number from 1 to {MAX_MEMBER_JOBS_PER_DAY:,}, or clear it.")
    user_caps.set_jobs_per_day(user_id, jobs_per_day)
    write_audit(actor_id, "user.job_limit",
                f"user {user_id}: " + ("none" if jobs_per_day is None else f"{jobs_per_day} a day"))
    return _admin_view(get_user(user_id), actor_id, time.time())


def admin_set_display_name(user_id: int, display_name, actor_id=None) -> dict:
    """The People screen's "Edit name": sets or clears (empty) the optional
    name shown beside an account's email; returns the admin_list_users row.
    Allowed on the caller's own account and on an admin's, from away too
    (owner decision 2026-11-25: a name can't lock anyone out). The audit row records only
    whether a name was set, never the name itself (it can be a real name)."""
    _require_user(user_id)
    name = " ".join(str(display_name or "").split())
    if len(name) > MAX_DISPLAY_NAME:
        raise InvalidInputError(f"The name can be at most {MAX_DISPLAY_NAME} characters.")
    db.auth_update_user(user_id, display_name=name)
    write_audit(actor_id, "user.rename", f"user {user_id}: " + ("name set" if name else "name cleared"))
    return _admin_view(get_user(user_id), actor_id, time.time())


def grant_admin_local(email: str) -> dict:
    """Behind `python -m api grant-admin`, the recovery path: creates or
    activates the user as admin. Admin rights come from the is_admin flag
    alone (effective_permissions), so only the household-default rows are
    stored: a later demotion (is_admin=0) leaves no opt-in or admin rights
    behind. Callers must be
    local (`python -m api` touches the DB directly)."""
    email = _norm_email(email)
    row = db.auth_get_user_by_email(email)
    uid = row["id"] if row else db.auth_create_user(email)
    db.auth_update_user(uid, is_admin=1, is_active=1)
    for p in HOUSEHOLD_DEFAULT_PERMISSIONS:
        db.auth_grant_permission(uid, p)
    # A device added away from the PC while this was a member account must not become an admin's device by promotion;
    # admin devices are added at the PC after this.
    from services import device_token_service
    device_token_service.revoke_all_for_user(uid)
    write_audit(None, "user.grant_admin_local", f"user {uid}")
    return get_user(uid)


def find_user_by_google_sub(google_sub: str):
    """The only lookup future OIDC login may use to identify a user."""
    if not google_sub:
        return None
    row = db.auth_get_user_by_sub(google_sub)
    return _public_user(row) if row else None


def find_user_by_email(email: str):
    """Allowlist lookup by email, for local administration (`python -m api`) and
    the first-login binding in `oidc_service` (a verified email may bind
    an allowlisted user that has no Google binding yet). Never the way a
    returning user is identified: that is `find_user_by_google_sub`.
    None for an unknown or malformed address."""
    try:
        email = _norm_email(email)
    except InvalidInputError:
        return None
    row = db.auth_get_user_by_email(email)
    return _public_user(row) if row else None


def bind_google_sub(user_id: int, google_sub: str):
    """Binds an allowlisted user to a Google `sub` once. Never rebinds."""
    row = _require_user(user_id)
    if not google_sub:
        raise InvalidInputError("A Google subject is required.")
    if row["google_sub"]:
        raise ConflictError("That user is already bound.")
    try:
        bound = db.auth_bind_google_sub(user_id, google_sub)
    except sqlite3.IntegrityError:   # UNIQUE: that sub belongs to another user. Other DB errors must surface, not read as this
        raise ConflictError("That Google account is already bound.")
    if not bound:
        # Another sign-in bound it after the check above: the same Google
        # account signing in twice at once is fine, any other is refused.
        if (db.auth_get_user(user_id) or {}).get("google_sub") != google_sub:
            raise ConflictError("That user is already bound.")
        return
    write_audit(user_id, "user.bind_google", f"user {user_id}")


# --- permissions -------------------------------------------------------------

def effective_permissions(user_id: int) -> list:
    """Read fresh from the DB every time, so a change applies to the very
    next request. Inactive or unknown users hold nothing."""
    row = db.auth_get_user(user_id)
    if not row or not row["is_active"]:
        return []
    if row["is_admin"]:
        return sorted(PERMISSIONS)
    return [p for p in db.auth_get_permissions(user_id)
            if p in PERMISSIONS and p not in ADMIN_FLAG_PERMISSIONS]


def refuse_if_paid_limit_reached(user_id) -> None:
    """For paid work about to spend on a member's behalf (and before each
    paid call of a running job): refused once their own limit is used up."""
    if paid_limits.paid_limit_reached(user_id):
        raise UnsupportedOperationError(paid_limits.PAID_LIMIT_MESSAGE)


def _spend_for_display(spend: float) -> float:
    # Rounded up, $4.996 of a $5 cap would read "$5.00 of $5.00, Used up" while runs are still allowed.
    return math.floor(spend * 100 + 1e-6) / 100


def own_limits(user_id) -> dict | None:
    """A member's own limits and how much of each is used, numbers only; None for an
    admin, whom none of them hold back."""
    row = db.auth_get_user(user_id) if isinstance(user_id, int) else None
    if not row or row["is_admin"]:
        return None
    from services import drama_service   # imports most of the services layer
    return {"daily_job_limit": user_caps.jobs_per_day(user_id),
            "jobs_today": user_caps.jobs_today(user_id),
            "monthly_paid_cap_usd": paid_limits.paid_limit_usd(user_id),
            "month_paid_spend_usd": _spend_for_display(db.get_user_month_spend(user_id)),
            "title_limit": drama_service.MEMBER_TITLE_LIMIT,
            "titles_owned": db.count_dramas_owned_by(user_id)}


def paid_engines_held_back(user_id) -> bool:
    """The member was given `engines.paid` but their own limit is used up,
    so working_permissions leaves it out for now."""
    return (isinstance(user_id, int) and PAID_PERMISSION in effective_permissions(user_id)
            and paid_limits.paid_limit_reached(user_id))


def working_permissions(user_id: int) -> list:
    """effective_permissions for doing work (a session, a device token, a
    queued item): `engines.paid` is held back while the member's own monthly
    limit is used up, so no paid work starts for them. The People screen
    still shows the right as given (effective_permissions)."""
    perms = effective_permissions(user_id)
    if PAID_PERMISSION in perms and paid_limits.paid_limit_reached(user_id):
        perms = [p for p in perms if p != PAID_PERMISSION]
    return perms


def member_principal(user_id: int):
    """A least-privilege principal for work done later on a user's behalf
    with no request (the scheduled chapter check acting on a link the user
    made). An admin gets no admin rights or override: household admin
    writes are stripped too, and the stored action may have come from
    there. None for an unknown or inactive user -- callers must deny then,
    never pass None on (None means auth off, which sees everything)."""
    row = db.auth_get_user(user_id)
    if not row or not row["is_active"]:
        return None
    return {"user_id": row["id"], "email": row["email"], "is_admin": False,
            "is_local_owner": False, "admin_override": False,
            "permissions": [p for p in db.auth_get_permissions(row["id"])
                            if p in PERMISSIONS and p not in ADMIN_FLAG_PERMISSIONS
                            and not (p == PAID_PERMISSION and paid_limits.paid_limit_reached(row["id"]))]}


def grant_permission(user_id: int, permission: str, actor_id=None) -> dict:
    _require_user(user_id)
    if permission not in PERMISSIONS:
        raise InvalidInputError("Unknown permission.")
    if permission in ADMIN_FLAG_PERMISSIONS:
        raise InvalidInputError("Admin permissions come only from the admin flag.")
    db.auth_grant_permission(user_id, permission)
    write_audit(actor_id, "permission.grant", f"user {user_id}: {permission}")
    return get_user(user_id)


def revoke_permission(user_id: int, permission: str, actor_id=None) -> dict:
    _require_user(user_id)
    db.auth_revoke_permission(user_id, permission)
    if permission == "extension.send":
        _revoke_device_tokens(user_id, actor_id)
    if permission == "media.stream":
        _end_cast_links(user_id)
    _recheck_streams(user_id)   # an open event stream ends now if library.read went
    write_audit(actor_id, "permission.revoke", f"user {user_id}: {permission}")
    return get_user(user_id)


# --- sessions --------------------------------------------------------------

def parse_ip(ip):
    """An ip_address, IPv4-mapped IPv6 unwrapped to IPv4; None if unparseable."""
    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return None
    if addr.version == 6 and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def ip_prefix(ip: str) -> str:
    """Coarse address only, for storage and audit: IPv4 /24 as its first three
    octets ("203.0.113"), IPv6 /48 as a network ("2001:db8:1::/48"). IPv4-mapped
    IPv6 counts as IPv4. Anything unparseable is stored as ""."""
    addr = parse_ip(ip)
    if addr is None:
        return ""
    if addr.version == 4:
        return ".".join(str(addr).split(".")[:3])
    return str(ipaddress.ip_network(f"{addr}/48", strict=False))


def rate_limit_key(ip: str) -> str:
    """The bucket a client address is rate-limited in: an IPv4 address on its
    own, an IPv6 address by its /64 (one host usually holds a whole /64, so
    per-address buckets would be unlimited). IPv4-mapped IPv6 counts as IPv4."""
    addr = parse_ip(ip)
    if addr is None:
        return (ip or "").strip()[:64] or "unknown"
    if addr.version == 4:
        return str(addr)
    return str(ipaddress.ip_network(f"{addr}/64", strict=False))


def configure_timeouts(idle_seconds: int, absolute_seconds: int) -> None:
    """Called by api.server.create_app with the validated settings
    (api_config.load_settings bounds them)."""
    global IDLE_TIMEOUT_SECONDS, ABSOLUTE_TIMEOUT_SECONDS
    if not 0 < idle_seconds <= absolute_seconds:
        raise ValueError("The idle timeout must be positive and at most the absolute timeout.")
    IDLE_TIMEOUT_SECONDS, ABSOLUTE_TIMEOUT_SECONDS = int(idle_seconds), int(absolute_seconds)


def _signed_in_at(sess: dict) -> float:
    signed_in = sess.get("signed_in_at")
    return sess["created_at"] if signed_in is None else signed_in


def _expires_at(sess: dict) -> float:
    """The stored expiry, or sooner if the absolute timeout was shortened
    after the sign-in behind the session."""
    return min(sess["expires_at"], _signed_in_at(sess) + ABSOLUTE_TIMEOUT_SECONDS)


def _is_live(sess: dict, now: float) -> bool:
    return now < _expires_at(sess) and now - sess["last_seen_at"] < IDLE_TIMEOUT_SECONDS


def create_session(user_id: int, user_agent: str = "", ip: str = "", now: float | None = None,
                   label: str | None = None) -> dict:
    """Returns the raw session token and CSRF token exactly once. Of the
    device, only a coarse label (device_label, or the fixed `label` a
    caller names) and IP prefix are stored."""
    row = _require_user(user_id)
    if not row["is_active"]:
        raise NotFoundError("User not found.")
    now = time.time() if now is None else now
    return _insert_session(user_id, now, now + ABSOLUTE_TIMEOUT_SECONDS,
                           label or device_label(user_agent), ip)


def _insert_session(user_id: int, now: float, expires_at: float, label: str, ip: str,
                    signed_in_at: float | None = None) -> dict:
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    sid = db.auth_insert_session(_hash(token), user_id, now, expires_at, label,
                                 ip_prefix(ip), _hash(csrf), signed_in_at)
    write_audit(user_id, "session.create", f"session {sid}")
    return {"session_token": token, "csrf_token": csrf, "session_id": sid,
            "expires_at": expires_at}


def _live_session_row(session_id: int, user_id: int, now: float) -> dict | None:
    return next((row for row in db.auth_list_sessions(user_id)
                 if row["id"] == session_id and _is_live(row, now)), None)


def create_child_session(parent_session_id: int, user_id: int, label: str, ip: str = "",
                         now: float | None = None) -> dict | None:
    """A session for another device, vouched for by the user's live session
    `parent_session_id`. It runs the full sign-in length from now, not the
    parent's remaining time (owner decision 2026-11-28: the phone keeps its
    month when the browser that linked it ends); it is ended like any session
    (Signed-in devices, People and access, Sign out everywhere, deactivation).
    None when the parent is gone or expired, including when "Sign out
    everywhere" ran meanwhile. ForbiddenError when the parent is itself a
    hand-off; NotFoundError for an inactive user, as create_session."""
    row = _require_user(user_id)
    if not row["is_active"]:
        raise NotFoundError("User not found.")
    now = time.time() if now is None else now
    parent = _live_session_row(parent_session_id, user_id, now)
    if parent is None:
        return None
    # A hand-off session can't vouch for another: otherwise one stolen app
    # cookie could renew itself for good, past the absolute timeout.
    if parent.get("signed_in_at") is not None:
        raise ForbiddenError("A hand-off session can't approve another hand-off.")
    session = _insert_session(user_id, now, now + ABSOLUTE_TIMEOUT_SECONDS, label, ip,
                              signed_in_at=now)
    # Re-read after the insert: a revoke-all that deleted the parent after
    # the check above ran before this row existed and would miss it.
    if _live_session_row(parent_session_id, user_id, now) is None:
        db.auth_delete_session(session["session_id"], user_id)
        return None
    return session


def _lookup(token, now: float):
    """(session row, user row) for a live session, else None. The stored
    hash is re-compared with compare_digest after the indexed lookup."""
    if not token or not isinstance(token, str) or len(token) > _MAX_TOKEN_LEN:
        return None
    digest = _hash(token)
    sess = db.auth_get_session_by_hash(digest)
    if not sess or not hmac.compare_digest(sess["id_hash"], digest):
        return None
    if not _is_live(sess, now):
        db.auth_delete_session(sess["id"])
        return None
    user = db.auth_get_user(sess["user_id"])
    if not user or not user["is_active"]:
        return None
    return sess, user


def resolve_session(token, now: float | None = None,
                    touch: bool = True) -> dict[str, Any] | None:
    """Live session -> {session_id, user_id, email, is_admin, device_label, permissions};
    otherwise None (expired, revoked, unknown, or inactive user).
    touch=False re-checks without counting as activity (the SSE stream's
    periodic re-checks must not keep an idle session alive)."""
    now = time.time() if now is None else now
    found = _lookup(token, now)
    if not found:
        return None
    sess, user = found
    if touch and now - sess["last_seen_at"] >= _TOUCH_INTERVAL_SECONDS:
        db.auth_touch_session(sess["id"], now)
    return {"session_id": sess["id"], "user_id": user["id"], "email": user["email"],
            "is_admin": bool(user["is_admin"]),
            # Acting on items only an admin can see; api.auth.listener_principal
            # clears it on the household listener.
            "admin_override": bool(user["is_admin"]),
            "device_label": sess.get("device_label") or "",
            "permissions": working_permissions(user["id"])}


def verify_csrf(session_token, csrf_token, now: float | None = None) -> bool:
    """Timing-safe check of a CSRF token against the session's stored hash."""
    if not csrf_token or not isinstance(csrf_token, str) or len(csrf_token) > _MAX_TOKEN_LEN:
        return False
    found = _lookup(session_token, time.time() if now is None else now)
    if not found:
        return False
    return hmac.compare_digest(found[0]["csrf_hash"], _hash(csrf_token))


def _revoke_device_tokens(user_id: int, actor_id=None) -> None:
    """Losing `extension.send` (or the account) also revokes the user's
    extension device tokens, so a later re-grant doesn't revive one they
    forgot about."""
    from services import device_token_service   # it imports this module
    device_token_service.revoke_all_for_user(user_id, actor_id=actor_id)


def _recheck_streams(user_id=None) -> None:
    """Open event streams (GET /api/events) re-check their session now
    rather than at their next heartbeat, so a revoked session's stream ends
    at once. None: every stream (whose session it was isn't known)."""
    try:
        from services import event_stream_service
        event_stream_service.request_recheck(user_id)
    except Exception:
        pass   # never fail a revoke; the streams still re-check on their own


def _end_cast_links(user_id: int) -> None:
    """A cast link is a credential a TV holds with no session: it ends with "sign them out
    everywhere", deactivation and losing media.stream, and a later re-grant doesn't revive it."""
    try:
        from services import cast_service   # it imports this module
        cast_service.end_links_for(user_id)
    except Exception:
        pass   # never fail a revoke; the links still re-check the account on every fetch


def revoke_session(session_id: int, user_id: int | None = None) -> bool:
    """`user_id` scopes the revoke to that user's own session."""
    ok = db.auth_delete_session(session_id, user_id)
    if ok:
        _recheck_streams(user_id)
        write_audit(user_id, "session.revoke", f"session {session_id}")
    return ok


def revoke_all_for_user(user_id: int, actor_id=None, member_only: bool = False) -> int:
    """Ends every session and every extension device token: a token is a
    long-lived credential that "sign them out everywhere" must not leave
    behind. `member_only`: 403 if the user is an admin when the sessions
    are deleted (the check and the delete are one statement)."""
    n = db.auth_delete_user_sessions(user_id, member_only=member_only)
    if member_only and not n and (db.auth_get_user(user_id) or {}).get("is_admin"):
        raise ForbiddenError(ADMIN_AT_PC_ONLY)
    _revoke_device_tokens(user_id, actor_id)
    _end_cast_links(user_id)
    _recheck_streams(user_id)
    write_audit(actor_id, "session.revoke_all", f"user {user_id}: {n}")
    return n


def sweep_stale_sessions(now: float | None = None) -> int:
    """Startup clean-up: deletes expired, idle-expired and deactivated users'
    sessions (and with them their CSRF hashes), which otherwise stay in the
    table until presented. Login transactions are in memory only, so a
    restart has none left over. Returns how many sessions were removed."""
    now = time.time() if now is None else now
    n = db.auth_delete_stale_sessions(now, now - IDLE_TIMEOUT_SECONDS)
    if n:
        write_audit(None, "session.sweep", f"{n} stale")
    return n


# Rows older than this are deleted at startup. Newer rows are never touched,
# whatever their action, so recent security events stay reviewable.
AUDIT_RETENTION_DAYS = 30
_AUDIT_PRUNE_BATCH = 500


def prune_audit_log(now: float | None = None) -> int:
    """Startup clean-up: deletes activity-log rows older than
    AUDIT_RETENTION_DAYS in small batches so no single write transaction runs
    long. Returns how many rows were removed."""
    now = time.time() if now is None else now
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ",
                           time.gmtime(now - AUDIT_RETENTION_DAYS * 86400))
    total = 0
    while True:
        n = db.auth_delete_audit_before(cutoff, _AUDIT_PRUNE_BATCH)
        total += n
        if n < _AUDIT_PRUNE_BATCH:
            break
    if total:
        write_audit(None, "audit.prune", f"{total} older than {AUDIT_RETENTION_DAYS} days")
    return total


# --- the signed-in user's own devices ------------------------------------------
# The user id always comes from the caller's session, never from the
# request, so nobody can list or end another user's sessions here; a session
# id that isn't the caller's is "not found" whether or not it exists.

_SESSION_NOT_FOUND = "That device isn't signed in."
_USE_SIGN_OUT = "This is the device you're using. Use Sign out instead."
ADMIN_DEVICES_AT_PC_ONLY = ("An admin account's devices can only be signed out at the PC. "
                            "Away from it, ask another admin to use Sign out everywhere, "
                            "or run python -m api deactivate <email> at the PC.")


def _require_pc_for_own_admin(is_admin: bool, at_pc: bool):
    """D5: anything involving an admin account is PC-only, so a stolen admin
    session away from the PC can't sign the owner's other devices out."""
    if is_admin and not at_pc:
        raise ForbiddenError(ADMIN_DEVICES_AT_PC_ONLY)


def list_own_sessions(user_id: int, current_session_id: int, now: float | None = None) -> list:
    """The caller's live sessions, this device first, then the most
    recently used: {id, device, created_at, last_seen_at, expires_at,
    ip_prefix, current}. No token, hash, user agent or full address."""
    now = time.time() if now is None else now
    out = [{"id": s["id"], "device": s.get("device_label") or device_label(""),
            "created_at": s["created_at"], "last_seen_at": s["last_seen_at"],
            "expires_at": _expires_at(s), "ip_prefix": s["ip_prefix"] or "",
            "current": s["id"] == current_session_id}
           for s in db.auth_list_sessions(user_id) if _is_live(s, now)]
    out.sort(key=lambda s: (not s["current"], -s["last_seen_at"], -s["id"]))
    return out


def revoke_own_session(user_id: int, session_id: int, current_session_id: int,
                       ip: str = "", *, is_admin: bool, at_pc: bool) -> dict:
    """Signs out one of the caller's other devices at once: its next
    request is a 401 and its open event streams end. 403 for an admin away
    from the PC; 404 for any id that isn't one of the caller's sessions; 409
    for the session making the request (Sign out also clears this device's
    cookies)."""
    _require_pc_for_own_admin(is_admin, at_pc)
    if session_id == current_session_id:
        raise ConflictError(_USE_SIGN_OUT)
    if not db.auth_delete_session(session_id, user_id):
        raise NotFoundError(_SESSION_NOT_FOUND)
    _recheck_streams(user_id)
    write_audit(user_id, "session.revoke", f"session {session_id} ip {ip_prefix(ip)}")
    return {"revoked": 1}


def revoke_other_sessions(user_id: int, current_session_id: int, ip: str = "", *,
                          is_admin: bool, at_pc: bool, now: float | None = None) -> dict:
    """Signs out every device of the caller except the one asking, and
    gives the one asking a new session token and CSRF token (returned once,
    for its cookies): a copy of this device's cookie taken earlier dies too.
    The caller's extension device tokens are revoked as well.
    The new session keeps the old one's sign-in time and expiry."""
    _require_pc_for_own_admin(is_admin, at_pc)
    now = time.time() if now is None else now
    n = db.auth_delete_user_sessions(user_id, except_id=current_session_id)
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    sid = db.auth_rotate_session(current_session_id, user_id, _hash(token), _hash(csrf),
                                 now, ip_prefix(ip))
    # Extension tokens aren't tied to a session, so "other devices" includes them.
    # Revoked only after the rotate: a token created on the old session id up to
    # then fails its own signed-in re-check or is caught here.
    _revoke_device_tokens(user_id, user_id)
    _end_cast_links(user_id)
    _recheck_streams(user_id)
    if n:
        write_audit(user_id, "session.revoke_others", f"user {user_id}: {n} ip {ip_prefix(ip)}")
    if sid is None:   # this session was revoked meanwhile (sign-out elsewhere)
        raise UnauthenticatedError("Authentication required.")
    return {"revoked": n, "session_token": token, "csrf_token": csrf, "session_id": sid}


# --- rate limiting -----------------------------------------------------------

class SlidingWindowRateLimiter:
    """In-memory sliding window: at most `max_events` per `window_seconds`
    per key. `hit(key)` records an attempt and raises RateLimitedError (429)
    once the limit is reached. Process-local by design (one API process).
    For login-type routes (step 134). Memory is bounded: at most `max_keys`
    keys are tracked, least recently hit evicted first, O(1) per hit."""

    def __init__(self, max_events: int, window_seconds: float, clock=time.monotonic,
                 max_keys: int = 10000):
        self.max_events, self.window, self._clock = max_events, window_seconds, clock
        self.max_keys = max_keys
        self._events = OrderedDict()
        self._lock = threading.Lock()

    def hit(self, key: str):
        now = self._clock()
        with self._lock:
            q = self._events.get(key)
            if q is None:
                q = self._events[key] = deque()
                while len(self._events) > self.max_keys:
                    self._events.popitem(last=False)
            else:
                self._events.move_to_end(key)
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.max_events:
                raise RateLimitedError("Too many attempts. Try again later.")
            q.append(now)

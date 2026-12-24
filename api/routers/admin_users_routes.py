"""
api/routers/admin_users_routes.py -- user administration and the read-only
audit log view. Thin: the rules live in `services/auth_service.py`.

    GET  /api/admin/users                            list users
    POST /api/admin/users                            add a person (PC only), as a member, paid member or admin
    GET  /api/admin/household-link                   the address to send a new person (PC only)
    DELETE /api/admin/users/{user_id}                delete a deactivated member
    POST /api/admin/users/{user_id}/deactivate       block + end their sessions
    POST /api/admin/users/{user_id}/activate         unblock
    POST /api/admin/users/{user_id}/revoke-sessions  sign them out everywhere
    GET  /api/admin/users/{user_id}/devices          their signed-in devices
    POST /api/admin/users/{user_id}/devices/{device_session_id}/revoke  sign out one of them
    POST /api/admin/users/{user_id}/revoke-admin     make an admin a normal member
    DELETE /api/admin/users/{user_id}/ollama-key     remove their own Ollama key (never read it)
    POST /api/admin/users/{user_id}/permissions/{permission}    give a member one right
    DELETE /api/admin/users/{user_id}/permissions/{permission}  take it away
    POST /api/admin/users/{user_id}/display-name     set or clear a person's optional name
    POST /api/admin/users/{user_id}/paid-limit       set or clear a member's monthly paid-engine limit
    POST /api/admin/users/{user_id}/job-limit        set or clear a member's daily limit on jobs they start
    GET  /api/admin/audit                            newest first, paged

The two reads are `admin.users.read`, the writes `admin.users` (both held
only by admins, and by the local owner with auth off), so with auth on the
writes also need the session's CSRF token. An admin session keeps
`admin.users` on the household listener too (owner decision 2026-10-30), so
member accounts can be managed from away there; the PC-only rule below
covers admin accounts on every listener. Guards (409): not your own
account, not the last active admin, not your own sessions, revoke-admin
only on an admin. A write whose target is an admin account (revoke-admin
always is) is PC-only (403 from a remote session), except setting a name:
from away, admins manage non-admin accounts only.
The rights toggles change only an active member account (409 on an admin,
which holds every right through the flag, and so on the caller's own), and
only the member permissions the list returns as `member_permissions`; they
never make or unmake an admin. Unknown user: 404. The service audits every
write. Adding a person is PC-only on every listener (403 from away): the
new account can sign in from the internet. Its "admin" preset makes the new
account an admin (auth_service.grant_admin: PC-only and audited, like
`python -m api grant-admin`). The household link is read on the PC only, by
those who may add people, so the card after Add can show it.
Deleting a person works from away too (owner decision 2026-11-25), only on a
deactivated member (409 otherwise): it can't be undone. Setting a name works
on any account, an admin's too.
Nothing here edits or deletes audit rows.
"""

from typing import Optional

from fastapi import APIRouter, Path, Query, Request, Response

from api.schemas import AdminDeviceList, AdminSessionsRevoked, AdminUser, AdminUserDeleted, AdminUserList, AuditPage
from api.schemas import AdminAddUserRequest, AdminHouseholdLink, AdminDisplayNameRequest, MemberJobLimitRequest, MemberKeyRemoved, MemberPaidLimitRequest
from api.auth import is_local_request, principal_user_id, require_permission
from api.no_store import mark_no_store
from services import auth_service, member_key_service, remote_setup_service

router = APIRouter(prefix="/api/admin", tags=["admin"])

_READ = [require_permission("admin.users.read")]
_ADMIN = [require_permission("admin.users")]
_MAX_ID = 2 ** 62   # past SQLite's integer range the lookup would raise, not 404
_UserId = Path(..., ge=1, le=_MAX_ID)
_Permission = Path(..., min_length=1, max_length=40)


@router.get("/users", dependencies=_READ, response_model=AdminUserList,
            summary="List users (no session details)")
def list_users(request: Request, response: Response):
    mark_no_store(response)
    return {"users": auth_service.admin_list_users(principal_user_id(request)),
            "member_permissions": list(auth_service.MEMBER_PERMISSIONS)}


@router.post("/users", dependencies=_ADMIN, response_model=AdminUser,
             summary="Add a person as a household member, paid member or admin (PC only)")
def add_user(body: AdminAddUserRequest, request: Request, response: Response):
    mark_no_store(response)
    return auth_service.admin_add_user(body.email, body.display_name,
                                       extension_send=body.extension_send,
                                       actor_id=principal_user_id(request),
                                       at_pc=is_local_request(request),
                                       preset=body.preset,
                                       monthly_paid_cap_usd=body.monthly_paid_cap_usd)


@router.get("/household-link", dependencies=_ADMIN, response_model=AdminHouseholdLink,
            summary="The address to send a person just added (PC only)")
def household_link(request: Request, response: Response):
    mark_no_store(response)
    return remote_setup_service.household_link(request.app.state.settings, is_local_request(request))


@router.delete("/users/{user_id}", dependencies=_ADMIN, response_model=AdminUserDeleted,
               summary="Delete a deactivated member account")
def delete_user(request: Request, response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_delete_user(user_id, actor_id=principal_user_id(request))


@router.post("/users/{user_id}/deactivate", dependencies=_ADMIN, response_model=AdminUser,
             summary="Deactivate a user and end their sessions")
def deactivate_user(request: Request, response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_set_active(user_id, False, actor_id=principal_user_id(request),
                                       at_pc=is_local_request(request))


@router.post("/users/{user_id}/activate", dependencies=_ADMIN, response_model=AdminUser,
             summary="Activate a user")
def activate_user(request: Request, response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_set_active(user_id, True, actor_id=principal_user_id(request),
                                       at_pc=is_local_request(request))


@router.post("/users/{user_id}/revoke-sessions", dependencies=_ADMIN,
             response_model=AdminSessionsRevoked, summary="End every session of a user")
def revoke_sessions(request: Request, response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_revoke_sessions(user_id, actor_id=principal_user_id(request),
                                            at_pc=is_local_request(request))


@router.get("/users/{user_id}/devices", dependencies=_READ, response_model=AdminDeviceList,
            summary="A user's signed-in devices")
def list_devices(response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return {"devices": auth_service.admin_list_devices(user_id)}


@router.post("/users/{user_id}/devices/{device_session_id}/revoke", dependencies=_ADMIN,
             response_model=AdminSessionsRevoked, summary="Sign out one device of a user")
def revoke_device(request: Request, response: Response, user_id: int = _UserId,
                  device_session_id: int = Path(..., ge=1, le=_MAX_ID)):
    mark_no_store(response)
    out = auth_service.admin_revoke_device(user_id, device_session_id, actor_id=principal_user_id(request),
                                           at_pc=is_local_request(request))
    return {"user_id": user_id, **out}


@router.post("/users/{user_id}/revoke-admin", dependencies=_ADMIN, response_model=AdminUser,
             summary="Remove a user's admin rights (PC only)")
def revoke_admin(request: Request, response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.revoke_admin(user_id, actor_id=principal_user_id(request),
                                     at_pc=is_local_request(request))


@router.delete("/users/{user_id}/ollama-key", dependencies=_ADMIN, response_model=MemberKeyRemoved,
               summary="Remove a user's own Ollama key")
def remove_ollama_key(request: Request, response: Response, user_id: int = _UserId):
    mark_no_store(response)
    return member_key_service.admin_remove(user_id, actor_id=principal_user_id(request),
                                           at_pc=is_local_request(request))


@router.post("/users/{user_id}/permissions/{permission}", dependencies=_ADMIN,
             response_model=AdminUser, summary="Give a member one permission")
def grant_user_permission(request: Request, response: Response, user_id: int = _UserId,
                          permission: str = _Permission):
    mark_no_store(response)
    return auth_service.admin_set_permission(user_id, permission, True,
                                             actor_id=principal_user_id(request))


@router.delete("/users/{user_id}/permissions/{permission}", dependencies=_ADMIN,
               response_model=AdminUser, summary="Take one permission from a member")
def revoke_user_permission(request: Request, response: Response, user_id: int = _UserId,
                           permission: str = _Permission):
    mark_no_store(response)
    return auth_service.admin_set_permission(user_id, permission, False,
                                             actor_id=principal_user_id(request))


@router.post("/users/{user_id}/display-name", dependencies=_ADMIN, response_model=AdminUser,
             summary="Set or clear a person's optional name")
def set_user_display_name(body: AdminDisplayNameRequest, request: Request, response: Response,
                          user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_set_display_name(user_id, body.display_name,
                                               actor_id=principal_user_id(request))


@router.post("/users/{user_id}/paid-limit", dependencies=_ADMIN, response_model=AdminUser,
             summary="Set or clear a member's own monthly limit for paid engines")
def set_user_paid_limit(body: MemberPaidLimitRequest, request: Request, response: Response,
                        user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_set_paid_limit(user_id, body.monthly_cap_usd,
                                             actor_id=principal_user_id(request))


@router.post("/users/{user_id}/job-limit", dependencies=_ADMIN, response_model=AdminUser,
             summary="Set or clear a member's own daily limit on the jobs they start")
def set_user_job_limit(body: MemberJobLimitRequest, request: Request, response: Response,
                       user_id: int = _UserId):
    mark_no_store(response)
    return auth_service.admin_set_job_limit(user_id, body.jobs_per_day, actor_id=principal_user_id(request))


@router.get("/audit", dependencies=_READ, response_model=AuditPage,
            summary="Audit log, newest first (read-only)")
def list_audit(response: Response,
               limit: int = Query(50, ge=1, le=auth_service.AUDIT_PAGE_MAX),
               before_id: Optional[int] = Query(None, ge=1, le=_MAX_ID),
               action: Optional[str] = Query(None, min_length=1, max_length=80),
               user_id: Optional[int] = Query(None, ge=1, le=_MAX_ID)):
    mark_no_store(response)
    return auth_service.audit_page(limit, before_id=before_id, action=action, user_id=user_id)

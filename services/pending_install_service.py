"""
services/pending_install_service.py -- Diagnostics installs that wait for the
next start (see pending_install.py for why).

Preview the plan, queue it, cancel it and report its outcome. The pip step
itself runs in `python -m pending_install` before the server starts. Routes are
PC only (`local_only()`): a household user never sees or cancels a queued
install.
"""

import copy
import logging
import threading
import time

import background_jobs
import db
from jobs import job_launch
import diagnostics
import install_plan
import install_registry
import pending_install
from services import diagnostics_admin_service as admin_svc
from lib.errors import ConflictError, InvalidInputError, ServiceError, UnsupportedOperationError
from services import app_update_service, auth_service, source_update_service

log = logging.getLogger(__name__)
DISMISSED_RESTART_KEY = "pending_install.dismissed_restart_at"
# Stored in the database, not memory: the server that sends the "going down"
# notice is gone by the time the "back up" one is owed.
NOTICE_OWED_KEY = "pending_install.notice_owed"
LAST_CHECK_KEY = "pending_install.last_check"
LAST_DOWNTIME_KEY = "pending_install.last_downtime_seconds"
NAMED_PACKAGES = 8
PLAN_CACHE_SECONDS = 600
MAX_QUEUED_KEYS = 40     # installer/service_update.MAX_QUEUED_KEYS
# Time to press Cancel after confirming, before Baihe restarts itself.
AUTO_GRACE_SECONDS = 180
AUTO_RETRY_SECONDS = 3600
OLD_HELPER = ("Baihe runs as a background service here, and its helper is from an older Setup. "
              "Run the new Setup once (Windows asks for administrator approval); after that "
              "queued installs restart Baihe by themselves.")
_LOCK = threading.Lock()
_PREVIEW_LOCK = threading.Lock()     # one pip dry-run at a time
_CACHE = {"keys": None, "plan": None, "at": 0.0}
_auto = {"created": None, "at": 0.0}

_PROBLEMS = {
    "modified": "The queued install file was changed after Baihe wrote it, so it was not run.",
    "invalid": "The queued install file wasn't understood, so it was not run.",
    "unreadable": "The queued install file couldn't be read, so it was not run.",
}


class PlanNeedsConfirm(admin_svc.AdminActionRefused, ConflictError):
    """The plan downgrades something Baihe needs; accept_risk=true is required (409)."""


def require_installable_here() -> None:
    """A queued install is run by this account at start-up, or, for the boot
    service whose install folder is locked, by the BaiheUpdate helper. Without
    either, pip would fail part-way after removing files, so queueing is refused."""
    if service_can_restart():
        return
    if not source_update_service.runs_as_service() and app_update_service.updater_restarts_for_packages():
        # Same folder lock, different remedy: the helper is fine, this copy just isn't the service.
        raise admin_svc.AdminActionNotPossible(
            "This Baihe was started by hand, not as the Windows service, so it can't write its "
            "locked install folder. Close it and start Baihe from the Start menu (Baihe Studio "
            "service), then queue the install again.")
    from services import diagnostics_installs_service
    diagnostics_installs_service._require_writable_site_packages()


def require_within_cap(keys) -> None:
    """The BaiheUpdate helper (installer/service_update.MAX_QUEUED_KEYS) refuses a longer queue."""
    if len(keys) > MAX_QUEUED_KEYS:
        raise admin_svc.AdminActionNotPossible(
            f"At most {MAX_QUEUED_KEYS} packages can be queued at once; install the rest afterwards.")


def _repair_keys(names) -> list:
    """A failed restore names pip distributions; the queue takes registry keys.
    Names with no key (a transitive dependency, torch) are left out."""
    offered = install_registry.installable_packages()
    by_dist = {diagnostics.canonical_dist(diagnostics.pip_install_name(k)): k for k in sorted(offered)}
    keys = [n if n in offered else by_dist.get(diagnostics.canonical_dist(n)) for n in names]
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        raise admin_svc.AdminActionUnknownPackage(
            "None of those packages can be reinstalled from here. Run Setup, or install them by hand.")
    return keys


def _keys(packages) -> list:
    keys = list(dict.fromkeys(packages))
    reason = install_registry.unqueueable_reason(keys)
    if reason:
        raise admin_svc.AdminActionUnknownPackage(reason)
    return keys


def _jobs_running() -> bool:
    from services import library_admin_service
    return library_admin_service.any_job_running()


def _plan(keys: list, fresh: bool) -> dict:
    with _LOCK:
        if (not fresh and _CACHE["keys"] == sorted(keys)
                and time.monotonic() - _CACHE["at"] < PLAN_CACHE_SECONDS):
            # A job may have imported a package since the preview, so what is
            # in use (and so install-now vs restart) is asked again.
            return install_plan.apply_in_use(copy.deepcopy(_CACHE["plan"]), _jobs_running())
    plan = install_plan.build_plan(keys, jobs_running=_jobs_running())
    with _LOCK:
        _CACHE.update(keys=sorted(keys), plan=plan, at=time.monotonic())
    return plan


SERVICE_NOTE = ("Baihe runs as a Windows service, so this installs through a short automatic restart "
                "(a few minutes away).")


def _view(plan: dict, queueable: bool = True) -> dict:
    mode, note = plan["mode"], plan["note"]
    # The service can't write its locked install folder, so a direct install is always refused
    # there; showing "now" would skip the panel that leads to the queue. A single package's
    # update has no queue route, so it keeps "now" and the refusal explains.
    if queueable and mode == "now" and not plan["blocked"] and service_can_restart():
        mode, note = "restart", note or SERVICE_NOTE
    return {"packages": plan["keys"], "available": plan["available"], "mode": mode,
            "changes": [{"name": c["name"], "from_version": c["from"], "to_version": c["to"],
                         "kind": c["kind"]} for c in plan["changes"]],
            "summary": plan["summary"], "loaded": plan["loaded"], "blocked": plan["blocked"],
            "needs_confirm": plan["needs_confirm"], "note": note}


def preview(packages) -> dict:
    keys = _keys(packages)
    # The dry-run reads the installed set and the package index; during an
    # install (or a restore) that answer would be wrong and the extra pip a burden.
    if job_launch.exclusive_held() or not _PREVIEW_LOCK.acquire(blocking=False):
        raise ConflictError("An install, restore or another preview is in progress; "
                            "try again in a moment.")
    try:
        if job_launch.exclusive_held():
            raise ConflictError("An install, restore or another preview is in progress; "
                                "try again in a moment.")
        return _view(_plan(keys, fresh=True))
    finally:
        _PREVIEW_LOCK.release()


def queue(packages, confirm: bool = False, accept_risk: bool = False, repair: bool = False) -> dict:
    """Queues the install when it must wait for a restart. When it is safe to
    run now this only says so (install_now) and the caller uses the normal
    install; a plan with a hard block, or a risk not accepted, is refused."""
    if confirm is not True:
        raise admin_svc.AdminActionUnconfirmed("Confirmation required.")
    # A merged queue runs a fresh dry run, so it takes the preview's lock and re-check.
    if job_launch.exclusive_held() or not _PREVIEW_LOCK.acquire(blocking=False):
        raise ConflictError("An install, restore or another preview is in progress; "
                            "try again in a moment.")
    try:
        if job_launch.exclusive_held():
            raise ConflictError("An install, restore or another preview is in progress; "
                                "try again in a moment.")
        return _queue(packages, accept_risk, repair)
    finally:
        _PREVIEW_LOCK.release()


def _queue(packages, accept_risk: bool, repair: bool = False) -> dict:
    require_installable_here()
    if repair:
        packages = _repair_keys(packages)
    current, _problem = pending_install.read_pending()
    queued = (current or {}).get("packages", [])
    # The queue runs as one pip command, so it is planned (clash check, risks)
    # as a whole: a package that is fine alone can clash with one already queued.
    keys = _keys(queued + list(packages))
    require_within_cap(keys)
    plan = _plan(keys, fresh=bool(queued))
    if plan["blocked"]:
        raise admin_svc.AdminActionNotPossible(" ".join(plan["blocked"]))
    if plan["needs_confirm"] and accept_risk is not True:
        raise PlanNeedsConfirm(" ".join(plan["needs_confirm"])
                               + " Confirm again to go ahead anyway.")
    # A repair replaces damaged files, which a running app may hold, so it always waits for the restart.
    # Under the service the install folder is locked, so "install now" from here is refused: the helper
    # does every install, loaded packages or not.
    if plan["mode"] != "restart" and not queued and not repair and not service_can_restart():
        return {"queued": False, "install_now": True, "plan": _view(plan)}
    before = {**(current or {}).get("before", {}), **plan["before"]}
    pending_install.write_pending(keys, before)
    return {"queued": True, "install_now": False, "plan": _view(plan)}


def cancel() -> dict:
    if pending_install.apply_running():
        raise ConflictError("The install is running right now and can't be cancelled.")
    _withdraw_notice()
    return {"cancelled": pending_install.cancel()}


def dismiss_result() -> dict:
    pending_install.clear_result()
    db.set_app_setting(LAST_CHECK_KEY, None)
    last = app_update_service.read_package_restart_result()
    if last and isinstance(last.get("at"), int):
        db.set_app_setting(DISMISSED_RESTART_KEY, last["at"])
    return {"dismissed": True}


def service_can_restart() -> bool:
    """The boot service's BaiheUpdate helper can restart the app for a queued install."""
    return (source_update_service.runs_as_service() and app_update_service.updater_present()
            and app_update_service.updater_restarts_for_packages())


def _restart_problem():
    if source_update_service.runs_as_service():
        return None if service_can_restart() else OLD_HELPER
    return source_update_service.restart_problem()


def restart_info() -> dict:
    """Whether Baihe can restart itself to run the queued install, and the jobs
    that would be stopped by it."""
    jobs = background_jobs.active_job_ids()
    problem = _restart_problem()
    return {"available": problem is None,
            "reason": problem,
            "automatic": problem is None and service_can_restart(),
            "running_jobs": jobs,
            "service": source_update_service.runs_as_service(),
            # Another Baihe process's job can't be listed or stopped from here.
            "other_jobs": _jobs_running() and not jobs}


def estimate_seconds(count: int) -> int:
    """How long Baihe is expected to be away. The last real downtime is the
    best guide; before there is one, a restart plus a minute per package."""
    last = db.get_app_setting(LAST_DOWNTIME_KEY, None)
    if isinstance(last, (int, float)) and not isinstance(last, bool) and 30 <= last <= 7200:
        return int(last)
    return 120 + 60 * max(count, 1)


def _package_list(packages) -> str:
    names = list(packages)
    shown = ", ".join(names[:NAMED_PACKAGES])
    return shown + (f" and {len(names) - NAMED_PACKAGES} more" if len(names) > NAMED_PACKAGES else "")


def announce_going_down(packages, now=None) -> None:
    """Before the restart that runs a queued install: tell the owner and
    admins what is about to happen and remember that the "back up" notice is
    owed. Never raises; a notice must not stop the install."""
    from services import notification_service
    try:
        now = time.time() if now is None else now
        minutes = max(1, round(estimate_seconds(len(packages)) / 60))
        created = (pending_install.read_pending()[0] or {}).get("created")
        db.set_app_setting(NOTICE_OWED_KEY, {"packages": list(packages), "at": now,
                                             "created": created})
        notification_service.notify_install_restart(
            f"Baihe is going down to install {_package_list(packages)}. "
            f"It should be back in about {minutes} minute{'s' if minutes != 1 else ''}.",
            send_now=True)
    except Exception as exc:
        log.warning("install going-down notice failed: %s", type(exc).__name__)


def _record_check(owed: dict, text: str, ok: bool, now: float) -> None:
    """The "Check install" line on Packages: what is installed now for each package
    that was queued, read from the installed metadata. Being able to answer at all
    is the health check: this process is the restarted app."""
    packages = []
    for name in owed.get("packages") or []:
        version = diagnostics.get_installed_version(diagnostics.pip_install_name(name))
        packages.append({"name": name, "version": version})
    db.set_app_setting(LAST_CHECK_KEY, {"at": now, "ok": ok, "text": text, "packages": packages})


def _withdraw_notice() -> None:
    """The restart did not happen or the install was cancelled: no "back up" is owed."""
    try:
        db.set_app_setting(NOTICE_OWED_KEY, None)
    except Exception as exc:
        log.warning("install notice flag not cleared: %s", type(exc).__name__)


def _back_up_text(owed: dict, result) -> tuple:
    """(text, ok) from what the install recorded."""
    names = _package_list(owed.get("packages") or [])
    status = (result or {}).get("status")
    if status == "ok":
        return f"Baihe is back up. Installed {names}.", True
    if status in ("failed", "timed_out", "interrupted", "refused"):
        # The recorded message already says what was put back and what was not.
        detail = str((result or {}).get("message") or "").strip()
        return f"Baihe is back up, but the install of {names} did not work. {detail}".strip(), False
    return f"Baihe is back up. The install of {names} did not run.", False


def _helper_text(owed: dict, last: dict) -> tuple:
    """(text, ok) from the update helper's record, which is all the app can see
    of an install the helper ran in its own locked folder."""
    names = _package_list(owed.get("packages") or [])
    outcome = last.get("outcome")
    restored = int(last.get("restored") or 0)
    failed = int(last.get("restore_failed") or 0)
    put_back = (f" {restored} earlier package{'s' if restored != 1 else ''} were put back"
                + (f", {failed} could not be." if failed else "."))
    if outcome == "ok":
        return f"Baihe is back up. Installed {names}.", True
    if outcome == "install_failed":
        return (f"Baihe is back up, but the install of {names} did not work.{put_back} "
                "Queue it again if you still want it."), False
    if outcome == "not_healthy":
        statuses = {"ok": "The packages were installed",
                    "failed": "The install did not work" + put_back.rstrip(".")}
        how = statuses.get(str(last.get("install_status")), "The install result is unclear")
        return (f"Baihe took longer than 5 minutes to answer after installing {names}, "
                f"and is up now. {how}. Check Packages."), False
    if outcome == "stop_failed":
        return f"Baihe could not be stopped, so {names} were not installed. Nothing was changed.", False
    if outcome == "start_failed":
        return (f"Baihe did not start again after installing {names} at first. "
                "Check Packages; run Setup again if anything looks wrong."), False
    return (f"Baihe is back up, but the install of {names} did not finish cleanly. "
            "Check Packages."), False


def _helper_record(owed: dict, at: float):
    """The helper's record of this very restart, or None."""
    last = app_update_service.read_package_restart_result()
    if not isinstance(last, dict):
        return None
    if owed.get("created") is not None and last.get("queued_created") != owed["created"]:
        return None
    done = last.get("at")
    return last if isinstance(done, (int, float)) and done >= at else None


def announce_back_up(now=None) -> bool:
    """Once the server is up again after the restart announced above: say how
    the install went, for every outcome. Waits while an install still runs; a
    notice owed for more than a day is dropped. Never raises. True when a
    notice was sent."""
    from services import notification_service
    try:
        owed = db.get_app_setting(NOTICE_OWED_KEY, None)
        if not isinstance(owed, dict) or pending_install.apply_running():
            return False
        now = time.time() if now is None else now
        at = owed.get("at")
        if not isinstance(at, (int, float)) or now - at > 86400:
            db.set_app_setting(NOTICE_OWED_KEY, None)
            return False
        helper = _helper_record(owed, at)
        if helper is not None:
            text, ok = _helper_text(owed, helper)
            seconds = helper.get("downtime_seconds")
        else:
            status = pending_install.status()
            # A queue still waiting means the restart has not happened yet (or was cancelled).
            if status["pending"] is not None:
                return False
            result = status["result"]
            finished = (result or {}).get("finished")
            if isinstance(finished, (int, float)) and finished < at:
                result = None
            text, ok = _back_up_text(owed, result)
            seconds = now - at
        if ok and isinstance(seconds, (int, float)) and seconds >= 30:
            db.set_app_setting(LAST_DOWNTIME_KEY, int(seconds))
        db.set_app_setting(NOTICE_OWED_KEY, None)
        try:
            _record_check(owed, text, ok, now)
        except Exception as exc:
            log.warning("install check line not stored: %s", type(exc).__name__)
        notification_service.notify_install_restart(text, ok=ok)
        return True
    except Exception as exc:
        log.warning("install back-up notice failed: %s", type(exc).__name__)
        return False


def restart_and_apply(confirm: bool, stop_jobs: bool, actor_id=None) -> dict:
    """Restarts Baihe so the queued install runs before anything is loaded.
    Never stops a running job unless the owner said so (stop_jobs); a job in
    another process is never stopped."""
    if confirm is not True:
        raise InvalidInputError("Confirm to restart Baihe and install the queued packages.")
    if pending_install.read_pending()[0] is None:
        raise ConflictError("Nothing is waiting to be installed.")
    if pending_install.apply_running():
        raise ConflictError("An install is already running.")
    problem = _restart_problem()
    if problem:
        raise UnsupportedOperationError(problem)
    info = restart_info()
    if info["other_jobs"]:
        raise ConflictError("Another running Baihe process has a job. Let it finish first.")
    if info["running_jobs"] and stop_jobs is not True:
        raise ConflictError("Jobs are running: " + ", ".join(info["running_jobs"])
                            + ". Restarting stops them; confirm that too, or wait for them to finish.")
    announce_going_down((pending_install.read_pending()[0] or {}).get("packages", []))
    try:
        if service_can_restart():
            # The service has no running job to lose here, or the owner chose to stop them.
            app_update_service.request_package_restart()
            auth_service.write_audit(actor_id, "app.restart", "queued package install")
        else:
            source_update_service.restart_through_start_bat(actor_id, "queued package install")
    except Exception:
        _withdraw_notice()
        raise
    return {"restarting": True, "stopped_jobs": info["running_jobs"] if stop_jobs else []}


def auto_apply_tick(now=None) -> None:
    """From the background poller: a queued install the owner confirmed is
    applied by restarting the service once nothing is running. Waits for jobs
    and Live sessions (both are jobs), an install or restore in progress, and
    the cancel grace; one attempt per queued install per hour. Never raises."""
    now = time.time() if now is None else now
    announce_back_up(now)
    try:
        if not service_can_restart():
            return
        settle_after_helper()
        payload, _problem = pending_install.read_pending()
        if payload is None or pending_install.apply_running():
            return
        if now - payload["created"] < AUTO_GRACE_SECONDS:
            return
        if _auto["created"] == payload["created"] and now - _auto["at"] < AUTO_RETRY_SECONDS:
            return
        if job_launch.exclusive_held() or background_jobs.active_job_ids() or _jobs_running():
            return
        _auto.update(created=payload["created"], at=now)
        announce_going_down(payload["packages"], now)
        try:
            app_update_service.request_package_restart(keep_owner=False)
        except Exception:
            _withdraw_notice()
            raise
        auth_service.write_audit(None, "app.restart", "queued package install (automatic)")
    except ServiceError as exc:
        log.warning("automatic package install restart waits: %s", type(exc).__name__)
    except Exception as exc:
        log.warning("automatic package install restart failed: %s", type(exc).__name__)


def _visible_restart():
    """The helper's last outcome unless the owner dismissed that very run."""
    last = app_update_service.read_package_restart_result()
    dismissed = db.get_app_setting(DISMISSED_RESTART_KEY, None)
    if last and dismissed is not None and last.get("at") == dismissed:
        return None
    return last


def settle_after_helper() -> None:
    """The helper ran this queued install: its files in the data folder are the
    app's to remove, since the helper never deletes there. This is also what stops
    the automatic restart from asking again for the same install."""
    payload, _problem = pending_install.read_pending()
    last = app_update_service.read_package_restart_result()
    if pending_install.apply_running():
        return
    if payload is None:
        app_update_service.remove_package_restart_request()
    elif last and last.get("queued_created") == payload["created"]:
        pending_install.cancel()
        app_update_service.remove_package_restart_request()


def get_status() -> dict:
    state = pending_install.status()
    pending = state["pending"] or {}
    return {"packages": pending.get("packages", []), "created": pending.get("created"),
            "before": pending.get("before", {}),
            "problem": _PROBLEMS.get(state["problem"]),
            "result": state["result"], "applying": state["applying"], "restart": restart_info(),
            "last_restart": _visible_restart(),
            "last_check": db.get_app_setting(LAST_CHECK_KEY, None)}

"""
`python -m api` -- start the Baihe API server with the settings from
`BAIHE_API_*` (see `api/api_config.py`). Loopback-only unless
`BAIHE_API_HOST` says otherwise, and a non-loopback host is refused
unless `BAIHE_API_AUTH=on`. With `BAIHE_API_HOUSEHOLD_PORT` set it also
serves the household app on that loopback port, in the same process (one
job list); stopping either stops both.

Local user administration. These touch the library database
directly, so only someone at the PC (with file access) can run them; they
print no tokens or hashes:

    python -m api grant-admin <email>   # allowlist/reactivate as admin (also recovery)
    python -m api add-user <email> [--name "Display name"]
                                        # allowlist a household member (default permissions);
                                        # their first Google sign-in binds their account
    python -m api deactivate <email>    # block sign-in and end their sessions
    python -m api revoke-admin <email>  # make an admin a normal member (not the last admin)
    python -m api grant <email> <permission>   # e.g. media.stream, engines.paid
    python -m api clear-pc-pin          # forget a lost PC window PIN
    python -m api list-users
"""

# Must stay above every library import: the Fortran runtime reads it at load.
import process_guard
process_guard.disable_fortran_ctrl_handler()
import portable


def _refuse_missing_data_dir():
    # Not _refuse_to_start: its log would be created inside the missing folder.
    message = portable.missing_data_dir_message()
    if message:
        raise SystemExit(f"ERROR: {message}")


# Before the next line, which creates the model cache inside the data folder.
_refuse_missing_data_dir()
portable.activate_portable_mode()
import app_tools
app_tools.activate()

import argparse
import contextlib
import os
import sys
from dataclasses import replace


# Set by the installed launcher: its server console closes when this process
# exits, so the sentence is left in this file for the launcher's message box.
START_REFUSAL_FILE_ENV = "BAIHE_START_REFUSAL_FILE"
# A server that was just stopped can need about ten seconds to end its jobs.
SERVER_LOCK_SECONDS = 30
ALREADY_RUNNING = ("Baihe is already running with this library, or still starting, which can take several "
                   "minutes after an update. Wait a little, then open it again.")


def _refuse_to_start(message, log=True):
    # One readable line instead of a traceback; also in the log, unless the
    # log's folder may not be created yet (an unfinished restore).
    if log:
        try:
            import applog
            applog.get_logger().error(message)
        except OSError:
            pass   # the console line below has it
    _leave_for_launcher(message)
    raise SystemExit(f"ERROR: {message}")


def _leave_for_launcher(message):
    path = os.environ.get(START_REFUSAL_FILE_ENV, "").strip()
    if not path:
        return
    try:
        from engine_backends.shared import redact_secrets
        with open(path, "w", encoding="utf-8") as f:
            f.write(redact_secrets(message))
    except (OSError, ImportError):
        pass   # the launcher falls back to its own message


def _log_error(message, error: BaseException | bool = True):
    try:
        import applog
        applog.get_logger().error(message, exc_info=error)   # applog redacts the traceback
    except OSError:
        pass   # an unwritable log must not hide the refusal


def _step_back_from_unused_upgrade(db):
    """Puts the library back as it was when another version began to change it
    but never came up. Before anything opens it: after an app-only update's
    failed trial the old version is not refused, so nothing else would tell.
    Returns what to tell the person, or None."""
    import sqlite3
    from db import upgrade_snapshot
    upgrade_snapshot.look_for_other_users()
    try:
        info = upgrade_snapshot.restore_latest(db._running_code_version())
    except (OSError, sqlite3.OperationalError) as e:
        # Starting would mark the copy as used, and no later start would put it back.
        _log_error("Putting back the library copy from before the update failed")
        _refuse_to_start(_step_back_refusal(db, e))
    except Exception:
        # The copy itself is no use: refusing would keep the person out for good.
        _log_error("Putting back the library copy from before the update failed")
        return None
    if not info:
        return None
    message = (f"Baihe {info['to']} changed the library but never started, so Baihe put back the "
               f"copy from before that update ({str(info.get('taken_at'))[:10]}). The library it replaced is kept as "
               f"the folder {info['replaced']}, in pre-upgrade inside the library's backups folder."
               + _proxy_signin_note(info))
    _note(message)
    return message


def _step_back_refusal(db, error) -> str:
    from lib import storage_errors
    problem = storage_errors.classify(error)
    if problem in (storage_errors.DB_BUSY, storage_errors.FILE_IN_USE):
        reason = "It is open in another program, such as a database viewer. Close that program, then start Baihe again."
    elif problem is storage_errors.DISK_FULL:
        reason = "The disk is full. Free some space, then start Baihe again."
    else:
        reason = ((problem.message if problem else "The app log has the reason.")
                  + " Start Baihe again to retry." + _where_the_copy_is(db)
                  + " To put it back by hand, first move library.db, library.db-wal and library.db-shm out of "
                    "the library folder.")
    return f"An update changed the library but never started, and the library couldn't be put back as it was. {reason}"


def _where_the_copy_is(db) -> str:
    from db import upgrade_snapshot
    copy = upgrade_snapshot.copy_for(db._running_code_version())
    if not copy:
        return ""
    name, taken = copy
    return (f" The copy Baihe made just before an update on {taken} is the folder {name}, in "
            "pre-upgrade inside the library's backups folder.")


def _proxy_signin_note(info) -> str:
    """The copies keep the Sources proxy's address without its sign-in, and
    the library just replaced held it whole: it is on disk nowhere now."""
    if not info.get("proxy_signin_cut"):
        return ""
    return (" The sign-in of the Sources proxy was stored with its address, which the copy keeps "
            "without it: enter the proxy with its sign-in again in Sources settings.")


def _undo_failed_upgrade(error):
    """Refuses to start with the old library back in place. Returns when this
    start ran no upgrade or the copy can't be put back; the copy stays."""
    import sqlite3
    from db import upgrade_snapshot
    if isinstance(error, sqlite3.OperationalError) and "locked" in str(error):
        upgrade_snapshot.confirm_upgrade(tries=5)   # another process is writing: its work is not in the copy
        return
    try:
        info = upgrade_snapshot.restore_taken()
    except Exception:
        _log_error("Putting back the library copy from before the update failed")
        return
    if info is None:
        return
    _log_error("Updating the library failed", error)
    if info.get("from") == info["to"]:   # a source checkout: only its code changed, not its version
        _refuse_to_start("The updated code could not change the library, so Baihe put back the copy from before the "
                         "update. Nothing from before the update was lost. Start Baihe again after the next update, "
                         "or go back to the code you had before." + _proxy_signin_note(info))
    old = f"Baihe {info['from']}" if info.get("from") else "the version you had before"
    _refuse_to_start(f"Updating the library to Baihe {info['to']} failed, so Baihe put back the copy from before "
                     "the update. Nothing from before the update was lost. "
                     f"Go back to {old}, or install Baihe {info['to']} again." + _proxy_signin_note(info))


def _open_library(db):
    import sqlite3
    from lib import sqlite_check
    from lib.errors import NewerDatabaseError
    stepped_back = _step_back_from_unused_upgrade(db)
    try:
        db.open_for_server()
    except NewerDatabaseError as e:
        _refuse_to_start(e.message + _where_the_copy_is(db))
    except Exception as e:
        # A locked or unreadable file is not damage; only a failed check is
        # worth the one-line advice instead of the traceback.
        if isinstance(e, sqlite3.DatabaseError) and sqlite_check.damaged(db.DB_PATH):
            _refuse_to_start(db.DAMAGED_LIBRARY_MESSAGE)
        _undo_failed_upgrade(e)
        raise
    from db import upgrade_snapshot
    from services import local_model_cleanup_service, notification_service
    for text in (stepped_back, upgrade_snapshot.skipped_note()):
        if text:   # hardly anyone reads the console window, where it also stands
            notification_service.record_event("resource", text)
    local_model_cleanup_service.run_once()
    db.pack_old_translation_versions()
    from db import compact
    compact.compact_if_worthwhile(notify=lambda m: print(f"NOTE: {m}", flush=True))
    from services import confidence_backfill_service
    confidence_backfill_service.start_in_background()


def _serve():
    """One server per data folder: a second one's start-up sweeps would close the
    first one's running jobs and stop its queue, long before it found the port taken."""
    from lib import file_lock
    lock = portable.server_lock_path()
    with contextlib.ExitStack() as held:
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(os.path.dirname(lock))
            held.enter_context(file_lock.hold(lock, timeout=SERVER_LOCK_SECONDS))
        except file_lock.LockTimeout:
            _refuse_to_start(ALREADY_RUNNING, log=False)   # the log is in the other server's library
        except OSError as e:
            print(f"NOTE: couldn't check for another server ({type(e).__name__}).", file=sys.stderr, flush=True)
        _serve_library()


def _serve_library():
    import uvicorn
    import cuda_runtime_path
    import db
    from lib.errors import LibraryMissingError, UnfinishedRestoreError
    try:
        # First: the log below lives in the library folder, and a folder
        # created for it must not hide a library a restore set aside.
        for note in db.library_startup_notes(db.LIBRARY_DIR):
            print(f"NOTE: {note}", flush=True)
    except (UnfinishedRestoreError, LibraryMissingError) as e:
        _refuse_to_start(e.message, log=False)
    _open_library(db)
    # A warning, not a refusal: the library itself is fine and the rest of
    # the app works without sources.db.
    from sources import store as src_store
    sources_problem = src_store.integrity_problem()
    if sources_problem:
        _warn(sources_problem)
    cuda_runtime_path.ensure_cuda_runtime_on_path()
    from api.api_config import (check_bind_safety, check_household_bind_safety, is_loopback_host,
                               load_settings)
    try:
        settings = load_settings()
        check_bind_safety(settings)
    except ValueError as e:
        _refuse_to_start(str(e))
    # Refused, loudly, as before: a household port next to sign-in on the
    # admin listener or a non-loopback host would weaken the PC's own listener.
    if settings.household_port and (settings.auth_enabled or not is_loopback_host(settings.host)):
        try:
            check_household_bind_safety(settings)
        except ValueError as e:
            _refuse_to_start(str(e))
    # Sign-in and other household problems only turn the household listener
    # off: the PC's own listener always starts, since a typo in .env must not
    # lock the owner out of the app.
    if settings.public_url_error:
        _warn(f"{settings.public_url_error} Sign-in is treated as not configured.")
    if settings.household_port:
        try:
            if settings.public_url_error:
                raise ValueError("BAIHE_PUBLIC_URL is not valid.")
            check_household_bind_safety(settings)
        except ValueError as e:
            _warn(f"The household listener was not started: {e}")
            settings = replace(settings, household_port=0)
    _warn_single_port_sign_in(settings)
    # Every refusal is behind us; ffmpeg, pip and the browser must not inherit it.
    os.environ.pop(START_REFUSAL_FILE_ENV, None)
    if settings.is_development:
        uvicorn.run("api.server:app", host=settings.host, port=settings.port, reload=True,
                    access_log=not settings.auth_enabled)
        return
    # Stopping stops everything. On Windows every child process (ffmpeg,
    # Playwright's Node driver and Chromium, pip...) is in this process's
    # kill-on-close Job Object, so it ends with this one however that
    # happens (process_guard), and closing the console window runs the
    # clean stop first. The installed launcher's clean-stop route can make
    # the server exit (shutdown_service). No-ops off Windows.
    import process_guard
    from api.background import stop_gpu_queue_poller
    from services import shutdown_service
    if not process_guard.contain_children() and sys.platform == "win32":
        print("WARNING: couldn't tie child processes to the server; if it is ended "
              "abruptly, some (ffmpeg, the browser) may keep running.", file=sys.stderr)
    process_guard.install_console_close_handler(
        lambda: shutdown_service.clean_shutdown(shutdown_service.CONSOLE_GRACE_SECONDS))
    # Neither value is for the processes the server starts.
    shutdown_service.take_token_from_environment()
    os.environ.pop(process_guard.GROUP_NAME_ENV, None)
    shutdown_service.register_background_stopper(stop_gpu_queue_poller)
    if settings.household_port:
        _serve_with_household(settings)
        return
    # timeout_graceful_shutdown: an open connection (a media stream the app
    # window holds) can't keep a clean stop past the launcher's grace period.
    # No access log with sign-in on: the callback's request line carries the
    # Google code and state in its query string.
    from api import steady_listener
    server = steady_listener.SteadyServer(uvicorn.Config("api.server:app", host=settings.host,
                                                         port=settings.port, timeout_graceful_shutdown=3,
                                                         access_log=not settings.auth_enabled,
                                                         loop=steady_listener.LOOP))
    shutdown_service.register_stopper(lambda: setattr(server, "should_exit", True))
    try:
        server.run()
    except KeyboardInterrupt:
        pass   # Ctrl+C: a normal stop, as with uvicorn.run
    # However the server stopped (Ctrl+C included): cancel what's still
    # running before the process, and with it the job's children, ends.
    shutdown_service.clean_shutdown()
    shutdown_service.leave_without_teardown(0)


def _warn_single_port_sign_in(settings):
    """A warning, not a refusal: the single-port sign-in setup still runs.
    Printed to the console and written to the app log (redacted there), so
    Diagnostics' log tail shows it too."""
    from api.api_config import single_port_sign_in_warning
    warning = single_port_sign_in_warning(settings)
    if warning:
        _warn(warning)


def _note(message):
    print(f"NOTE: {message}", flush=True)
    try:
        import applog
        applog.get_logger().warning(message)
    except OSError:
        pass


def _warn(warning):
    from engine_backends.shared import redact_secrets
    print(f"WARNING: {redact_secrets(warning)}", file=sys.stderr)
    try:
        import applog
        applog.get_logger().warning(warning)
    except OSError:
        pass   # an unwritable library folder must not stop startup; the console has it


def _serve_with_household(settings):
    """The admin app on BAIHE_API_PORT and the household app on
    BAIHE_API_HOUSEHOLD_PORT, as two uvicorn servers in one event loop, so
    they share the in-memory job list. Only the admin app's lifespan runs
    the background services and their shutdown work."""
    import uvicorn
    from api.server import app as admin_app, create_app
    from services import shutdown_service
    household_app = create_app(settings, listener="household")
    # Pinned, not left to FORWARDED_ALLOW_IPS: the household app's HSTS and
    # client address rely on uvicorn taking X-Forwarded-* only from the
    # proxy on this PC. No uvicorn access log for the household app: its
    # lines carry the query string, which on the sign-in callback holds the
    # Google code and state.
    servers = [_quiet_server(uvicorn.Config(app, host=settings.host, port=port,
                                            proxy_headers=True, forwarded_allow_ips="127.0.0.1",
                                            timeout_graceful_shutdown=3, access_log=access_log))
               for app, port, access_log in ((admin_app, settings.port, True),
                                             (household_app, settings.household_port, False))]
    shutdown_service.register_stopper(lambda: _stop_all(servers))
    failed = _run_servers(servers)
    shutdown_service.clean_shutdown()
    shutdown_service.leave_without_teardown(1 if failed else 0)


def _quiet_server(config):
    """A uvicorn.Server that leaves signal handling to _run_servers: two
    servers each installing (and on exit restoring and re-raising) their
    own handlers would stop only one of them on Ctrl+C."""
    import contextlib
    from api.steady_listener import SteadyServer

    class QuietServer(SteadyServer):
        @contextlib.contextmanager
        def capture_signals(self):
            yield
    return QuietServer(config)


def _stop_all(servers, force=False):
    for s in servers:
        s.should_exit = True
        if force:
            s.force_exit = True


def _run_servers(servers) -> bool:
    """Runs every server until any one of them stops (a clean stop, Ctrl+C,
    or a failed start such as a port already in use), then stops the rest.
    A second Ctrl+C forces the stop. Returns True if any failed to start."""
    import asyncio
    import signal
    import threading
    failed = []

    async def run_one(server):
        try:
            await server.serve()
        except SystemExit:   # uvicorn exits this way when it can't start
            failed.append(server)
        finally:
            _stop_all(servers)

    async def run_all():
        await asyncio.gather(*(run_one(s) for s in servers))

    def on_signal(sig, frame):
        _stop_all(servers, force=sig == signal.SIGINT and all(s.should_exit for s in servers))

    handled = [signal.SIGINT, signal.SIGTERM] + (
        [getattr(signal, "SIGBREAK")] if hasattr(signal, "SIGBREAK") else [])
    previous = {}
    if threading.current_thread() is threading.main_thread():
        previous = {sig: signal.signal(sig, on_signal) for sig in handled}
    from api import steady_listener
    try:
        asyncio.run(run_all(), loop_factory=steady_listener.new_event_loop)
    except KeyboardInterrupt:
        pass
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    return bool(failed)


def _apply_pending_install():
    """The Windows service has no launcher in front of it, so the install
    queued from Diagnostics runs here, before anything heavy is imported."""
    try:
        import pending_install
        if not pending_install.site_packages_writable():
            print("Queued install left for the BaiheUpdate helper (the install folder is locked).",
                  flush=True)
            return
        pending_install.apply(echo=True)
    except Exception as exc:        # the server start comes first
        print(f"Queued install skipped: {type(exc).__name__}", flush=True)


def _grant_admin(email: str) -> int:
    from services import auth_service
    from lib.errors import ServiceError
    try:
        user = auth_service.grant_admin_local(email)
    except ServiceError as e:
        print(f"ERROR: {e.message}", file=sys.stderr)
        return 2
    print(f"{user['email']} is now an active admin (user id {user['id']}).")
    return 0


def _clear_pc_pin() -> int:
    from services import pc_profile_service
    pc_profile_service.clear_pin(None, forgot=True)
    print("The PC window PIN is cleared; profiles are off.")
    return 0


def _run(fn) -> int:
    from lib.errors import ServiceError
    try:
        message = fn()
    except ServiceError as e:
        print(f"ERROR: {e.message}", file=sys.stderr)
        return 2
    print(message)
    return 0


def _user_id(email: str) -> int:
    from services import auth_service
    from lib.errors import NotFoundError
    user = auth_service.find_user_by_email(email)
    if user is None:
        raise NotFoundError("No such user. Add them first with: python -m api add-user <email>")
    return user["id"]


def _add_user(email: str, name: str) -> int:
    from services import auth_service

    def go():
        user = auth_service.add_user(email, name or "")
        return (f"{user['email']} is allowlisted (user id {user['id']}) with: "
                f"{', '.join(user['permissions'])}. Their first Google sign-in links the account.")
    return _run(go)


def _deactivate(email: str) -> int:
    from services import auth_service

    def go():
        user = auth_service.deactivate_user(_user_id(email))
        return f"{user['email']} is deactivated; their sessions were ended."
    return _run(go)


def _revoke_admin(email: str) -> int:
    from services import auth_service

    def go():
        user = auth_service.revoke_admin(_user_id(email), at_pc=True)
        if not user["is_active"]:
            return f"{user['email']} is no longer an admin (the account stays deactivated)."
        return (f"{user['email']} is no longer an admin; they stay an active member with: "
                f"{', '.join(user['permissions'])}. Their sessions were ended.")
    return _run(go)


def _grant(email: str, permission: str) -> int:
    from services import auth_service

    def go():
        user = auth_service.grant_permission(_user_id(email), permission)
        return f"{user['email']} now has: {', '.join(user['permissions'])}"
    return _run(go)


def _list_users() -> int:
    from services import auth_service
    users = auth_service.list_users()
    if not users:
        print("No users. Add the first admin with: python -m api grant-admin <email>")
        return 0
    for u in users:
        flags = ", ".join(f for f, on in (("admin", u["is_admin"]),
                                           ("inactive", not u["is_active"]),
                                           ("google-bound", u["has_google_binding"])) if on)
        print(f"{u['id']:>4}  {u['email']}  [{flags or 'user'}]  "
              f"{', '.join(u['permissions']) or '(no permissions)'}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m api",
                                     description="Run the Baihe API, or manage its users locally.")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the API server (the default)")
    grant = sub.add_parser("grant-admin", help="allowlist an email as an active admin")
    grant.add_argument("email")
    add = sub.add_parser("add-user", help="allowlist an email with the household defaults")
    add.add_argument("email")
    add.add_argument("--name", default="", help="display name shown in the app")
    deactivate = sub.add_parser("deactivate", help="block a user and end their sessions")
    deactivate.add_argument("email")
    revoke_admin = sub.add_parser("revoke-admin",
                                  help="remove a user's admin rights (they stay a member)")
    revoke_admin.add_argument("email")
    grant_perm = sub.add_parser("grant", help="grant one permission to a user")
    grant_perm.add_argument("email")
    grant_perm.add_argument("permission")
    sub.add_parser("clear-pc-pin", help="forget a lost PC window PIN and turn profiles off")
    sub.add_parser("list-users", help="list allowlisted users and their permissions")
    args = parser.parse_args(argv)
    if args.command == "grant-admin":
        return _grant_admin(args.email)
    if args.command == "add-user":
        return _add_user(args.email, args.name)
    if args.command == "deactivate":
        return _deactivate(args.email)
    if args.command == "revoke-admin":
        return _revoke_admin(args.email)
    if args.command == "grant":
        return _grant(args.email, args.permission)
    if args.command == "clear-pc-pin":
        return _clear_pc_pin()
    if args.command == "list-users":
        return _list_users()
    if os.environ.get("BAIHE_APPLY_PENDING") == "1":
        _apply_pending_install()
    _serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())

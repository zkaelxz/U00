"""
api/background.py -- the background pieces of the app, started once when the
API process starts (FastAPI lifespan in `api/server.py`):
- the chapter-check scheduler (`services.chapter_check_service.ensure_scheduler_started`):
  always started. It is a no-op loop unless `check_interval_hours` > 0 and a
  series is tracked.
- the browser-extension endpoint (`page_server.ensure_server_started`, loopback
  port 8756): only while the Sources setting `page_server_enabled` is on.

Also at startup: the automatic-backup due-check
(`services/auto_backup_service.check_and_run`, a no-op unless the owner
turned automatic backups on) and the sweep of stale `.deleting-*`
drama folders older than a day (`drama_service.cleanup_stale_tombstones`), plus
leftover partial snapshots and restore staging folders
(`auto_backup_service.cleanup_stale_leftovers`), and lightnovel-crawler work
folders a crash left behind (`lncrawl_service.cleanup_stale_workdirs`), and
update installers no longer needed, and, when the last update check failed,
a check in its own thread (`update_service.at_start`).
Bulk batches a stopped app left mid-apply are recovered, never applied twice
(`bulk_poll.reconcile_stranded_applies`; it contacts no provider).
Also, pending bulk batches on a free or local engine are resumed through the
manual resume's code path (`translate_run_service.resume_interrupted_at_startup`).
The due-check then repeats hourly from the GPU-queue poller thread below
(`auto_backup_service.periodic_tick`), so no extra thread is added; so does
the once-a-day update check, only when the owner turned it on
(`update_service.periodic_tick`; it never downloads).

Both `ensure_*` functions are once-per-process and safe to call again, so
this is idempotent. Off when `ApiSettings.background_services` is False:
the dataclass default (every test that builds `ApiSettings(...)`) and
`BAIHE_API_BACKGROUND=0` (tests/conftest.py sets it for `load_settings`).
Both are daemon threads; the clean stop (`services/shutdown_service.py`,
run when `python -m api` stops) stops the scheduler, the extension endpoint
and the poller below.

The extension's translation engine is saved as an app setting
(`services/extension_service.py`, routes under `/api/extension/engine`) and
`extension_service.push_translation_config` hooks it into page_server here at
startup, resolving the key from .env on every request.
"""

import threading
from engine_backends.redaction import redact_secrets

_started = None

# GPU-queue nudge: background_jobs never re-checks its GPU queue on its own
# (a job queued behind GPU load Baihe didn't start is re-checked only when
# another GPU job finishes). The API calls job_runner.recheck_gpu_queue
# on a timer, only while background services are on, and stops it at shutdown. The call is a cheap no-op when nothing is queued.
# Each tick also runs the GPU guard (jobs/gpu_guard.py): one nvidia-smi reading
# that holds, unloads or stops GPU work while the card is short of memory or hot.
GPU_QUEUE_POLL_SECONDS = 20.0
_gpu_poller = None          # (thread, stop_event) while running
_gpu_lock = threading.Lock()


def start_gpu_queue_poller(interval: float | None = None) -> bool:
    """Starts the periodic GPU-queue re-check; returns False if one is
    already running in this process."""
    global _gpu_poller
    interval = GPU_QUEUE_POLL_SECONDS if interval is None else float(interval)
    with _gpu_lock:
        if _gpu_poller is not None and _gpu_poller[0].is_alive():
            return False
        stop = threading.Event()

        def loop():
            while not stop.wait(interval):
                try:
                    # Before the re-check, so a hold that just cleared lets a queued job start now.
                    from jobs import gpu_guard
                    gpu_guard.tick()
                except Exception as exc:
                    log_warning("GPU guard tick failed: %s", exc)
                try:
                    from jobs import job_runner
                    job_runner.recheck_gpu_queue()
                except Exception as exc:
                    log_warning("GPU queue re-check failed: %s", exc)
                try:
                    from services import auto_backup_service
                    auto_backup_service.periodic_tick()
                except Exception as exc:
                    log_warning("automatic backup check failed: %s", exc)
                try:
                    from services import log_copy_service
                    log_copy_service.periodic_tick()
                except Exception as exc:
                    log_warning("weekly log copy failed: %s", exc)
                try:
                    from services import update_service
                    update_service.periodic_tick()
                except Exception as exc:
                    log_warning("update check failed: %s", exc)
                try:
                    from services import pending_install_service
                    pending_install_service.auto_apply_tick()
                except Exception as exc:
                    log_warning("queued install restart check failed: %s", exc)
                try:
                    from services import device_token_service
                    device_token_service.periodic_tick()
                except Exception as exc:
                    log_warning("remote access key expiry check failed: %s", exc)
                try:
                    from services import quick_video_service
                    quick_video_service.periodic_tick()
                except Exception as exc:
                    log_warning("watch-once sweep failed: %s", exc)

        thread = threading.Thread(target=loop, daemon=True, name="api-gpu-queue-poller")
        _gpu_poller = (thread, stop)
        thread.start()
        return True


def stop_gpu_queue_poller(timeout: float = 5.0) -> None:
    global _gpu_poller
    with _gpu_lock:
        poller, _gpu_poller = _gpu_poller, None
    if poller is not None:
        poller[1].set()
        poller[0].join(timeout)


# Scheduled model re-evaluation. The loop only asks
# model_reeval_service.run_if_due(), which does nothing unless the user turned
# the schedule on (which needs a monthly cap or a per-run limit), added a
# candidate and the interval has passed, and never while another job is
# running or queued; the run itself is an ordinary Benchmark Lab run, and
# nothing is ever promoted by it.
REEVAL_POLL_SECONDS = 3600.0
REEVAL_FIRST_CHECK_SECONDS = 120.0
_reeval_poller = None       # (thread, stop_event) while running


def start_reeval_scheduler(interval: float | None = None) -> bool:
    global _reeval_poller
    interval = REEVAL_POLL_SECONDS if interval is None else float(interval)
    with _gpu_lock:
        if _reeval_poller is not None and _reeval_poller[0].is_alive():
            return False
        stop = threading.Event()

        def loop():
            # First look soon after startup (a short desktop session would
            # otherwise never reach the first hourly tick), then hourly.
            wait = min(interval, REEVAL_FIRST_CHECK_SECONDS)
            while not stop.wait(wait):
                wait = interval
                try:
                    from services import model_reeval_service
                    model_reeval_service.run_if_due()
                except Exception as exc:
                    log_warning("model re-evaluation check failed: %s", exc)

        thread = threading.Thread(target=loop, daemon=True, name="api-model-reeval")
        _reeval_poller = (thread, stop)
        thread.start()
        return True


def stop_reeval_scheduler(timeout: float = 5.0) -> None:
    global _reeval_poller
    with _gpu_lock:
        poller, _reeval_poller = _reeval_poller, None
    if poller is not None:
        poller[1].set()
        poller[0].join(timeout)


# Remote-access health (services/remote_health_service.py): started only when
# remote access is on (an https BAIHE_PUBLIC_URL and a household listener), so
# with it off there is no thread and no call out. A first check shortly after
# startup, then every CHECK_INTERVAL_SECONDS; alerts go out only on a change.
_remote_health_poller = None   # (thread, stop_event) while running


def start_remote_health_monitor(settings, interval: float | None = None,
                                first: float | None = None) -> bool:
    global _remote_health_poller
    from services import remote_health_service as rhs
    # Without sign-in settings `python -m api` does not start the household
    # listener, so there is nothing to probe or alert about.
    if not (settings.sign_in_configured
            and rhs.remote_access_enabled(settings.public_url, settings.household_port)):
        return False
    interval = rhs.CHECK_INTERVAL_SECONDS if interval is None else float(interval)
    first = rhs.FIRST_CHECK_SECONDS if first is None else float(first)
    with _gpu_lock:
        if _remote_health_poller is not None and _remote_health_poller[0].is_alive():
            return False
        stop = threading.Event()

        def loop():
            # Before any wait: link imports must know the home's own address
            # from the start, not only after the first check.
            try:
                rhs.learn_home_addresses(settings.public_url, stop=stop)
            except Exception as exc:
                log_warning("home address lookup failed: %s", type(exc).__name__)
            wait = min(interval, first)
            while not stop.wait(wait):
                wait = interval
                try:
                    # `stop` makes a running cycle give up at once, writing
                    # and sending nothing, so it can't outlive the join below.
                    rhs.refresh_home_addresses(settings.public_url, stop=stop)
                    rhs.run_check(settings.public_url, settings.household_port, settings.host,
                                  stop=stop)
                except Exception as exc:
                    log_warning("remote access health check failed: %s", type(exc).__name__)

        from lib import url_guard
        url_guard.expect_home_addresses()
        thread = threading.Thread(target=loop, daemon=True, name="api-remote-health")
        try:
            thread.start()
        except BaseException:
            url_guard.home_lookup_done()
            raise
        _remote_health_poller = (thread, stop)
        return True


def stop_remote_health_monitor(timeout: float = 5.0) -> None:
    global _remote_health_poller
    with _gpu_lock:
        poller, _remote_health_poller = _remote_health_poller, None
    if poller is not None:
        poller[1].set()
        poller[0].join(timeout)
    from lib import url_guard
    url_guard.home_lookup_done()   # a lookup stopped before it finished


# Resource alerts (services/resource_monitor_service.py): GPU temperature and
# throttling, RAM, CPU, GPU memory and free disk, sampled every
# SAMPLE_SECONDS. Only while background services are on.
_resource_monitor = None   # (thread, stop_event) while running


def start_resource_monitor(settings, interval: float | None = None) -> bool:
    global _resource_monitor
    from services import resource_monitor_service as rms
    if not settings.background_services:
        return False
    interval = rms.SAMPLE_SECONDS if interval is None else float(interval)
    with _gpu_lock:
        if _resource_monitor is not None and _resource_monitor[0].is_alive():
            return False
        stop = threading.Event()

        def loop():
            rms.sample()   # the CPU reading needs a first sample to compare with
            while not stop.wait(interval):
                try:
                    rms.run_cycle()
                except Exception as exc:
                    log_warning("resource monitor cycle failed: %s", exc)

        thread = threading.Thread(target=loop, daemon=True, name="api-resource-monitor")
        _resource_monitor = (thread, stop)
        thread.start()
        return True


def stop_resource_monitor(timeout: float = 5.0) -> None:
    global _resource_monitor
    with _gpu_lock:
        monitor, _resource_monitor = _resource_monitor, None
    if monitor is not None:
        monitor[1].set()
        monitor[0].join(timeout)


# Keeping the PC awake (lib/keep_awake.py): Windows counts neither CPU nor GPU
# load as activity, so an overnight queue or a long run would freeze when the
# power plan's sleep timer ends. Held while this process has a queued or
# running job (Live sessions, queue items and phone runs are jobs too).
_keep_awake = None


def start_keep_awake(settings) -> bool:
    global _keep_awake
    if not settings.background_services:
        return False
    import applog
    import background_jobs
    from lib.keep_awake import KeepAwake
    # lib/ can't import applog; opening the app log here gives the "baihe"
    # logger its handler before the first keep-awake line is written.
    applog.get_logger()
    with _gpu_lock:
        if _keep_awake is not None:
            return False
        keeper = KeepAwake(lambda: bool(background_jobs.active_job_ids()))
        if not keeper.start():
            return False
        _keep_awake = keeper
    return True


def stop_keep_awake(timeout: float = 5.0) -> None:
    global _keep_awake
    with _gpu_lock:
        keeper, _keep_awake = _keep_awake, None
    if keeper is not None:
        keeper.stop(timeout)


def _repair_library_access(folder, repair) -> None:
    try:
        fixed = repair(folder)
        log_warning("library access check done: %d files and folders got their inherited access back", fixed)
    except Exception as exc:
        log_warning("library file access was not repaired: %s", redact_secrets(str(exc)))


def _start_library_access_repair() -> None:
    """Off the startup path: it reads every library file's access list once."""
    try:
        import db
        from lib import inherited_access
        threading.Thread(target=_repair_library_access, args=(db.DRAMAS_DIR, inherited_access.repair_tree),
                         daemon=True, name="library-access-repair").start()
    except Exception as exc:
        log_warning("library file access was not repaired: %s", redact_secrets(str(exc)))


def start_background_services(features_off=frozenset()) -> dict:
    """Starts what is due (and runs the startup sweeps above); returns
    {"chapter_scheduler": bool, "page_server": bool} (True = running after this call). Never raises: a
    failure is logged and the API still starts."""
    global _started
    if _started is not None:
        return dict(_started)
    state = {"chapter_scheduler": False, "page_server": False}
    try:
        from services import drama_service
        drama_service.cleanup_stale_tombstones()
    except Exception as exc:
        log_warning("leftover deleted-drama folders were not swept: %s", exc)
    try:
        from services import quick_video_service
        quick_video_service.sweep_temporary()
    except Exception as exc:
        log_warning("leftover watch-once titles were not swept: %s", exc)
    try:
        from services import quick_video_service
        # So Library tools lists the Default profile before anyone has opened the Add box.
        quick_video_service.chosen_profile_id()
    except Exception as exc:
        log_warning("the Default One-click translate profile was not made: %s", redact_secrets(str(exc)))
    try:
        from translate import translation_finish
        translation_finish.repair_stale_aligned_statuses()
    except Exception as exc:
        log_warning("stale 'aligned' statuses were not corrected: %s", exc)
    try:
        import storage
        storage.stop_orphaned_job_children()
    except Exception as exc:
        log_warning("leftover job processes were not stopped: %s", redact_secrets(str(exc)))
    try:
        import storage
        storage.sweep_stale_temp()
        storage.sweep_screen_temp()
    except Exception as exc:
        log_warning("leftover temp files were not swept: %s", redact_secrets(str(exc)))
    _start_library_access_repair()
    try:
        import storage
        storage.sweep_legacy_system_temp()
    except Exception as exc:
        log_warning("old Baihe folders in the system temp were not swept: %s", redact_secrets(str(exc)))
    try:
        from services import media_upload_service
        media_upload_service.recover_all_stale_uploads()
    except Exception as exc:
        log_warning("leftover uploads were not moved to kept_media: %s", redact_secrets(str(exc)))
    try:
        from services import lncrawl_service
        lncrawl_service.cleanup_stale_workdirs()
    except Exception as exc:
        log_warning("leftover lightnovel-crawler folders were not swept: %s", exc)
    try:
        from services import auto_backup_service
        auto_backup_service.cleanup_stale_leftovers()
        auto_backup_service.periodic_tick()   # the startup due-check
    except Exception as exc:
        log_warning("automatic backup check failed: %s", exc)
    try:
        from services import update_service
        update_service.at_start()
    except Exception as exc:
        log_warning("leftover update installers were not swept, or the update check didn't start: %s", exc)
    try:
        from bulk import bulk_poll
        bulk_poll.reconcile_stranded_applies()
    except Exception as exc:
        log_warning("bulk batches left mid-apply were not recovered: %s", redact_secrets(str(exc)))
    try:
        from services import translate_run_service
        translate_run_service.resume_interrupted_at_startup()
    except Exception as exc:
        log_warning("bulk batches were not resumed: %s", exc)
    try:
        if "sources" not in features_off:
            from services import chapter_check_service
            chapter_check_service.ensure_scheduler_started()
            state["chapter_scheduler"] = True
    except Exception as exc:
        log_warning("chapter-check scheduler did not start: %s", exc)
    _sync_extension_folder(features_off)
    try:
        from sources import store as src_store
        if "extension" not in features_off and bool(src_store.get_setting("page_server_enabled")):
            from services import page_server
            try:
                from services import extension_service
                extension_service.push_translation_config()
            except Exception as exc:
                log_warning("browser-extension engine was not set: %s", exc)
            page_server.ensure_server_started()
            state["page_server"] = page_server.server_running()
    except Exception as exc:
        log_warning("browser-extension endpoint did not start: %s", exc)
    _started = state
    return dict(state)


def _sync_extension_folder(features_off):
    try:
        if "extension" not in features_off:
            from services import extension_service
            extension_service.sync_extension_folder()
    except Exception as exc:
        log_warning("browser-extension folder was not updated: %s", redact_secrets(str(exc)))


def log_warning(fmt, *args):
    try:
        from applog import get_logger
        # Only text is redacted: turning a number into text made "%d" fail, which lost the whole line.
        get_logger().warning(fmt, *(redact_secrets(a) if isinstance(a, str) else a for a in args))
    except Exception:
        pass


# Feature-use counts are buffered in memory (services/usage_counts_service.py) and written here about once a
# minute, so a page open never waits on the database the two listeners share.
USAGE_FLUSH_SECONDS = 60.0
_usage_flusher = None       # (thread, stop_event) while running
_usage_lock = threading.Lock()


def start_usage_flusher(interval: float | None = None) -> bool:
    global _usage_flusher
    interval = USAGE_FLUSH_SECONDS if interval is None else float(interval)
    with _usage_lock:
        if _usage_flusher is not None and _usage_flusher[0].is_alive():
            return False
        stop = threading.Event()

        def loop():
            from services import usage_counts_service
            while not stop.wait(interval):
                usage_counts_service.flush()

        thread = threading.Thread(target=loop, daemon=True, name="api-usage-flusher")
        _usage_flusher = (thread, stop)
        thread.start()
        return True


def stop_usage_flusher(timeout: float = 5.0) -> None:
    """Stops the timer, then writes what is left."""
    global _usage_flusher
    with _usage_lock:
        flusher, _usage_flusher = _usage_flusher, None
    if flusher is not None:
        flusher[1].set()
        flusher[0].join(timeout)
    from services import usage_counts_service
    usage_counts_service.flush()

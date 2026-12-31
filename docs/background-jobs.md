# Background jobs

How long-running work (transcribe, translate, dub, export, imports, backups) runs
outside the HTTP request, and how the GPU guard, cancel, holds and the Jobs API
fit around it. The code is the authority: this page cites modules and functions,
so re-check against them before relying on a detail.

Modules, after the `background_jobs.py` split (a pure move; callers import the piece they need):
`background_jobs.py` (progress, results, status, cancel, clearing and the drama-job prefixes),
`jobs/job_table.py` (the in-memory `_jobs` dict, its lock, change listeners, the mirror and heartbeat),
`jobs/job_launch.py` (`start_job`, `start_process_job`, the exclusive/maintenance/stopping holds),
`jobs/job_runner.py` (running a started job, thread or process, and how it ends),
`jobs/gpu_queue.py` (this process's GPU wait line), `jobs/gpu_slots.py` (the cross-process `gpu_lock` slots),
`jobs/job_store.py` (every write and close of a `job_records` row), `jobs/job_settings.py`,
`jobs/user_caps.py`, `jobs/process_worker.py` (what a process job's child calls), `jobs/job_force_stop.py`,
`jobs/job_process_kill.py` and `jobs/job_process_result.py`. Around them: `services/jobs_service.py`
(what a client sees), `db/job_records.py` (`job_records`), `services/shutdown_service.py`,
`api/background.py` and `job_timing.py`.

One machine, one process owning each job. This is not a distributed queue.

## The job model

A job is an entry in the module-level `_jobs` dict in `jobs/job_table.py`, keyed by
job id. Two kinds, recorded as `job["kind"]`:

| Kind | Started with | Runs in | Cancel |
|---|---|---|---|
| thread | `job_launch.start_job(job_id, target, *args, gpu_touching=, description=)` | a daemon thread (`job_runner._spawn`) | cooperative: the job must check for it |
| process | `job_launch.start_process_job(job_id, target, args=, gpu_touching=, description=, on_done=, on_finish=, kill_whole_tree=, start_method=)` | a `multiprocessing.Process`, watched by a thread in the server (`job_runner._process_watcher`) | the watcher kills the process |

Use a process job for work with no safe point to stop at (one opaque model call), so
cancel can really stop it, and for CUDA work (`start_method="spawn"`: a forked child of
a process that already initialised CUDA cannot use the GPU).

Both return `False` without starting anything when the id is already `queued` or
`running` (a double click never starts a duplicate), and when an exclusive hold is
active (see Holds). `start_job` runs `target(*args, **kwargs)`. A process `target`
must be a top-level picklable function whose last parameter is a
`multiprocessing.Queue`; `start_process_job` appends the queue itself.

### Authority and the mirror

- The in-memory `_jobs` dict is the authority for jobs this process owns. The API polls
  it through `get_status()`.
- Every status change is also written to the `job_records` table by `_mirror_locked`,
  which hands the job to `jobs/job_store.write_transition`: one write per transition. Other
  processes and a restarted server see the row; they never see the dict.
- Only status transitions are mirrored. `update_progress` changes the dict only, so
  `jobs_service._with_live_progress` overlays the live progress and message from
  `background_jobs.get_status` while the job runs in this process.
- Text going into `job_records` (it lands in backups) passes `job_store._storage_text`
  (`engine_backends.shared.redact_for_storage`); the result is stored as the allow-listed
  projection (`jobs/job_results.project_result_json`).
- A write also notifies change listeners (`add_change_listener`), which is how
  the SSE stream (`services/event_stream_service.py`) learns a job changed.

### The store (`jobs/job_store.py`)

The row is the cross-process record of a job; the dict stays the authority for a job
this process runs. Besides the public fields the row carries `kind` (`thread`,
`process`), `owner_pid` and `owner_instance` (`job_store.INSTANCE_ID`, random per process,
so a restarted server that reuses a pid is never the live owner of an old row; after a
dot it carries the owner's OS start stamp, `lib.pid.process_start_token`: the creation
FILETIME on Windows, boot id plus start ticks on Linux, none on macOS),
`cancel_requested_at` (the requester's time, which the owner adopts when it hears the
cancel, so Force stop is judged from the moment the user asked),
`detail_state` (why a final state was reached by someone other than the worker:
`interrupted`, `lost` worker; a Force stop is told by its message) and `sync_error`. None of these
reach a client (`jobs_service._redact`).

- **No swallowed writes.** A transition write runs under `job_table._lock`, so
  it gets one try. One that fails never breaks the job: the job gets `sync_error`
  (redacted) and `detail_state = "unknown"`, the failure is logged once, and
  `job_store.heartbeat_tick` retries it until it lands. A retry writes a copy of the job
  outside the lock (three tries on "database is locked") and applies the outcome only
  if no newer transition wrote meanwhile; otherwise it writes again.
- **One transaction per write.** The status columns and `owner_instance` are written
  in one `BEGIN IMMEDIATE` transaction, so a sweep keyed on the old owner never closes
  a new run. Meanwhile the row keeps its last written status and the
  job's message in the Jobs API ends with "Job state could not be saved (...); showing
  the in-memory state". When the row is still an earlier run's (or missing), or says the run
  is active after it finished, the API answers
  from this process's run instead (`jobs_service._unsaved_run`), so a new run never shows the
  old one's result or owner. A finished run whose last write failed can be deleted (its leftover
  row goes with it), and the queue counts read such a run from this process too.
- **Closing someone else's row** is only ever one conditional `UPDATE ... WHERE status
  IN ('queued', 'running') AND owner_instance = ?` (or `owner_pid = ?` for a row from
  before `owner_instance`), so a live owner's write, heartbeat or new run always wins.
- **Exit.** `job_store.flush_at_exit` (registered with `atexit` by the API lifespan
  through `job_store.register_exit_flush`, never at import, and called by
  `shutdown_service.stop_services` after the jobs' grace wait) retries failed writes,
  closes this instance's still-active rows as `interrupted` and deletes the
  `ui:<job id>` `gpu_lock` rows of its running jobs, all within
  `EXIT_FLUSH_SECONDS` (each wait and busy timeout gets only the time left). A hard kill skips it; the next start's sweep closes
  those rows instead.

### States

`queued`, `running`, `done`, `error`, `cancelled`. There is no `interrupted` state:

- **Interrupted after a restart** is a `job_records` row left `queued`/`running` by a
  dead process. `jobs_service.sweep_stale_job_records` (`job_store.sweep_dead_owners`)
  closes it as `cancelled` with `error = background_jobs.INTERRUPTED_MESSAGE` and
  `detail_state = "interrupted"`, which the job list reports as outcome `interrupted`
  (Jobs: "Interrupted"). It runs at startup (`api/server.py`)
  and on every `jobs_service.list_jobs`. The in-memory dict is empty after a restart,
  so nothing resumes: records have no resume.
- A thread job that stops for a cancel ends `cancelled` with the progress it reached,
  whether it raised `JobCancelled` or (Translate) returned with its work kept and then
  raised it. A worker that returns a `failed_reason` from
  `job_results.FAILED_REASON_MESSAGES` ends `error` with that sentence; partial
  reasons (`no_lines`, `no_text`, `empty_kept_existing`) end `done`.
- "Is such a job still on?" is `job_store.fresh_active`: live here, or a
  queued/running row heartbeated within `STALE_JOB_SECONDS`.
- A worker that died without reporting back (thread gone, status still `running`) is
  marked `error` with `WORKER_LOST_MESSAGE` by `reconcile_dead_workers`.
- A queued job that is cancelled ends `cancelled` and never starts.

A job only records its outcome over `running` (`_still_running_locked`). A job already
cancelled, cleared or marked lost keeps that state when a late worker returns.

### Job ids, reuse and the run token

Ids are strings the service chooses, and they are the identity of a job:

- Per drama: `<prefix><drama_id>`, e.g. `transcribe_12`, `translate_12`, `diarize_12`,
  `dub_12`, `resegment_12`. The prefixes are listed in
  `background_jobs.DRAMA_JOB_PREFIXES`; `any_job_running_for_drama` checks them before a
  whole-title action such as delete. A new per-drama prefix must be added there.
- Fixed: one job of that kind in the app, e.g. `library_backup`, `library_export_zip`,
  `bulk_series_translate`, `sources_search`, `deno_install` (constants named
  `*_JOB_ID` in the services).
- A job id is reused: starting `transcribe_12` again replaces the finished entry in
  `_jobs` (and its `job_records` row). Only the latest run per id is kept in memory.

Because ids are reused, an old run can still be winding down when a new one with the
same id starts. The protections:

- `run=`: `_spawn` and `_process_watcher` carry the run's own job dict. A run's cleanup
  (`_release_gpu_slot`) leaves the GPU lock row alone when the id's current entry is a
  different, running run. `reconcile_dead_workers` and `_workers` key on the dict, not
  the id.
- `job_timing.start_run` returns a token (the run's start time) and
  `finish_run(token=)` only closes that run.
- `db.save_job_record` hands the owner to the new run when `started_at` changes, and
  resets `cancel_requested` when the row is not active, so a stale flag does not cancel
  the next run.
- Services that need to tell runs apart add their own id: the glossary extraction jobs
  carry a `run_id` (`services/glossary_service.py`), so an apply names the run it is
  applying.

### Heartbeat and the stale sweep

- While this process has queued/running jobs, the daemon `job-heartbeat` thread
  (`_ensure_heartbeat`, started by the first write) runs `job_store.heartbeat_tick` every
  `HEARTBEAT_INTERVAL` (60 s): `db.touch_job_records`, `reconcile_dead_workers`, and
  the retry of failed writes and of failed GPU slot releases
  (`gpu_queue.retry_unreleased_gpu_slots`).
- A GPU job also refreshes its `gpu_lock` row from `update_progress`, at most once
  per `HEARTBEAT_INTERVAL` (`gpu_slots.heartbeat`).
- The slot row is taken and freed under `_lock` with a short busy wait
  (`gpu_queue.GPU_ROW_BUSY_SECONDS`): a job that cannot take it in time queues, and
  the API's GPU-queue poller retries it.
- `GET /api/jobs` skips the sweep while its active rows and this process's active
  jobs are unchanged since a sweep that closed nothing, for up to
  `jobs_service._SWEEP_REPEAT_SECONDS` (10 s).
- A `queued`/`running` row is stale when its owner pid is gone (`owner_pid`, via
  `owner_process_alive`), or now names a different process than the start stamp in
  `owner_instance` says (`job_store.pid_reused`; no clocks are compared, so a clock
  change can't make a live owner look gone), or when `updated_at` is older than `STALE_JOB_SECONDS` (15 min)
  and its owner pid is not another live process (`job_store.owner_alive_elsewhere`): a
  paused owner (laptop lid, debugger) rewrites its row when it wakes, so heartbeat age
  alone closes only a row with no `owner_pid`. That protection lasts
  `STALE_ALIVE_CEILING_SECONDS` (6 h): a row quiet for longer closes even though its
  pid is alive, because after a hard kill and reboot Windows can reuse the dead server's pid.
  It matters only for rows with no start stamp (written by an older version, or where the
  OS refused the probe); the stamp is kept in `owner_instance` rather than a new column so
  the schema is unchanged and a rolled-back version still opens the library.
  `jobs_service.is_stale` and the sweep skip any job live in this process. Each close
  is one conditional `UPDATE` (`job_store.close_if_owner_gone`, `job_store.close_stale`),
  so a live owner's heartbeat, `done` or new run always wins.

### Threads that outlive the status

A job's status turns final before its thread finishes: the thread still writes the
notification, the timing row and the GPU-lock release. `wait_for_job_threads(timeout,
job_ids=None)` joins those threads. Callers that replace the database file or stop the
server use it (`library_admin_service`, `shutdown_service.wait_for_jobs`).

## The GPU guard

Applies to jobs started with `gpu_touching=True`, and only while the GPU limit setting
is on (`get_gpu_limit_enabled`, `app_settings.gpu_limit_enabled`, default on). It is a
soft guard against two jobs fighting for VRAM, not a model manager.

Per-user caps (`jobs/user_caps.py`) apply to every job, GPU or not: a signed-in user
may have `MAX_RUNNING_JOBS_PER_USER` (2) running and `MAX_QUEUED_JOBS_PER_USER` (10)
queued jobs they started (`owner_user_id`), whatever the job ids; past either,
`start_job`/`start_process_job` raise `RateLimitedError` (429). The count and the new
entry happen under `_lock`, and a force-stopped job's worker that is still running
counts as running. While the GPU limit setting is on, a GPU job whose starter is at the
running cap is queued rather than refused; promotion skips it (it keeps its place) and
other users' jobs go ahead of it until one of the starter's jobs ends, and every job's
end runs a promotion. With the GPU limit off there is no GPU queue, so it is refused
(429) like any other job. The job queue runner (`services/queue_service.py`) starts
items inside `user_caps.refuse_at_cap()`: an item whose adder is at the running cap is
refused instead of queued, goes back to waiting with a reason and the runner tries the
next item, and a GPU job the runner starts is never held back for its starter's cap, so
one member can't stall the shared queue. Starter None (the PC owner, auth off,
jobs started by jobs, older records) is never capped.

A GPU job is queued instead of started when an earlier GPU job is already waiting
(`gpu_queue._gpu_queue_waiting_locked`: first come, first served) or no slot is free
(`gpu_queue._gpu_slot_available_locked`). Three layers:

1. **In-process FIFO queue.** `gpu_queue._gpu_queue` holds the waiting entries (target, args,
   `on_done`/`on_finish`, kind). When any GPU job ends (`_release_gpu_slot` then
   `_promote_next_queued_gpu_job`), the first entry whose starter is under the running
   cap is started if a slot is free. Entries whose
   job was cleared or cancelled are dropped (their `on_finish` still runs). The queue
   is per process on purpose: each process manages only the jobs it started.
2. **Cross-process slots.** `jobs/gpu_slots.py` is the only code that reads or writes
   the `gpu_lock` table, for every process: `acquire(holder, description, job_id=,
   check_external_load=)` claims a row (`BEGIN IMMEDIATE`, so the read-then-write is
   atomic across processes), `release`, `heartbeat`, `reap`, `status`. Holders are
   `"<scope>:<name>"`: `ui:<job_id>` and `live-whisper:<pid>` (an abandoned
   Live decode). Each row records its
   `owner_pid`, `owner_instance` (`job_store.INSTANCE_ID`) and, for `ui:`, `job_id`, and
   whether it still counts is decided from those, never from the holder string: it is
   dead when its pid has exited, when the pid is this process's but the instance is not
   (an earlier server had the pid), or when it has not been heartbeated for
   `GPU_LOCK_STALE_SECONDS` (10 min). A dead row is ignored by `acquire` and deleted by
   `reap`, which the server runs once at startup. `reap` never deletes a row this server
   instance wrote or one whose job id it still lists (a cleared or abandoned worker may
   still be on the GPU), and deletes only a row unchanged since it was read. A row from before those columns existed
   has only the heartbeat rule; while only such `ui:` rows hold the GPU, a queued job says
   it is waiting for a previous run (`previous_run_wait_message`). `release` and
   `heartbeat` touch only this process's rows, so two servers sharing a job id never free
   or refresh each other's slot. The table has at most `GPU_LOCK_MAX_SLOTS` (4) rows.
3. **External load.** For the first holder (`check_external_load=True`, which UI jobs
   pass), `gpu_probe.external_gpu_is_busy` reads nvidia-smi totals. A program Baihe
   did not start (a game, a transcoder) keeps the job queued, with a message that says
   so (`gpu_wait_message.external_gpu_wait_message`: numbers only, never process names). The
   memory test is free VRAM under `diagnostics_torch.external_busy_min_free_mb`: the Keep free
   graphics memory reserve, never under 1 GB. No nvidia-smi, or a failing check, is ignored
   for the first job.

The "GPU jobs at once" setting (`get_gpu_max_parallel`, `app_settings.gpu_max_parallel`,
1 to `GPU_MAX_PARALLEL_LIMIT` = 4) is the parallel rule. With a cap above 1, a job joins
a running one only if all of these hold:

- fewer than the cap holders (live `gpu_lock` rows, any process);
- at least `GPU_PARALLEL_RESERVE_MB` (2048) free VRAM per nvidia-smi
  (`gpu_slots._vram_room_for_another_gpu_job`; no reading means no join);
- the newest holder has held its slot `GPU_PARALLEL_SETTLE_SECONDS` (30 s), checked
  inside the same transaction so two processes cannot both join on one reading.

A job also respects `_running_gpu_job_count_locked`, the count of GPU jobs running in
this process. A failing `gpu_lock` read fails closed: the job queues.

What a waiting job shows: always the plain `GPU_WAIT_MESSAGE` ("Waiting for the GPU
(another job is running)"), with its place in line from the second entry on
(`_queue_message`), or the external-load text for the first. That text names Jellyfin when
the connector, pointed at a server on this PC, reports a hardware video transcode (`jellyfin_service.transcoding_video`, read on a
background thread and cached in `jobs/gpu_wait_message.py`, never under `_lock`). It never names the job
holding the GPU: the message is visible to anyone who can see the waiting job and is
mirrored to `job_records`.

Nothing polls by itself; a queue is re-checked when a GPU job ends, and by
`recheck_gpu_queue` on a timer from `api/background.start_gpu_queue_poller` (every
`GPU_QUEUE_POLL_SECONDS` = 20 s, only while background services are on). A job queued behind another process's lock therefore resumes within about that interval, not instantly.

### Giving way to other programs (`jobs/gpu_guard.py`)

Another program on the PC (Jellyfin's transcodes) can't be seen or limited by Baihe,
and the owner does not want it capped, so Baihe yields. `gpu_guard.tick` runs at the top
of every GPU-queue poll (20 s) while the `gpu_guard` preference is on (default on). It
reads the first GPU's free memory and temperature with one nvidia-smi call. The card is
*short* when free VRAM is under `external_busy_min_free_mb` and *hot* when the GPU
temperature is at or above `gpu_guard_temp_c` (85 °C). The CPU temperature is not read. Either starts a hold at once; the hold ends only after every
reading has stayed 1 GB / 5 °C clear for 60 s, so a value at the limit doesn't flap; in
that minute the held message says what the card reads now ("GPU memory is free again …,
checking it stays free"). A changed memory or GPU temperature limit is judged on the next
reading: a card already clear of the new limit isn't held for the old one's clear minute.
No reading, or a state older than 90 s, means no hold.

While held:

- `gpu_slots.acquire(check_external_load=True)` refuses, so new and queued GPU jobs
  wait, first in line showing "Held: low GPU memory (… GB free, … GB kept free)" or
  "Held: the GPU is hot (…)". Needs the GPU limit on: with it off nothing queues.
- While short and no Baihe job runs, idle models are unloaded (`whisper_models.release_gpu_models`),
  at most once a minute.
- After `gpu_guard_stop_minutes` (2; 0 = never) of one unbroken hold, or at once when free
  memory is under half the reserve (`CRITICAL_SHARE`: on the V100, four streams left 1.9 GB
  of a 5 GB reserve during the 2-minute wait), and never during the clear minute, every running GPU
  job that registered a restart is stopped with `request_cancel` (the same stop as the
  Stop button) and started again through the call that started it, under its starter's
  principal. A job registers by starting inside `gpu_guard.restartable`, which records the
  run as it is created, before it can be refused memory and end Failed. With the GPU limit on the new run queues held at once;
  with it off it waits for the card to clear first. A restart refused as busy (a stopped
  translation's last Ollama request still running) is retried for 15 min. After
  `MAX_RESTARTS` (3) restarts in a row a further stop is final, and the job says so.
  Until it starts again, `gpu_guard.restart_pending(job_id)` is true and the job queue
  (`queue_service._job_outcome`) keeps the item that started it running, so a run on the
  queue goes on with its next step instead of ending as cancelled.
- A registered job whose model `memory_headroom` refused (`HeadroomError.vram_need_mb`,
  carried in a process job's result) doesn't end Failed: as the run ends, `job_runner`
  asks `gpu_guard.wait_for_room_locked`, which puts it back to "queued" (no notification)
  saying "Waiting for GPU memory: …". It starts again once free memory covers the reserve
  plus that need and the card is neither short nor hot. Only then, or if it can't wait, does
  it end Failed with its own sentence and the usual failure notification: after an hour
  (`ROOM_WAIT_SECONDS`), when the guard is turned off, or when the guard has no fresh
  reading or the job used its restarts (it fails at once, as before). Cancel ends it as any
  queued job, and a run already cancelled when it is refused ends cancelled without waiting.
- A Cancel ends the pending restart at any point (`gpu_guard.cancel_restart`). If the guard is
  already preparing the start, that start is refused at admission
  (`refuse_cancelled_restart_locked`); once the new run exists, the Cancel goes to that run.

Which jobs register (checked per type, 2026-11-15):

| Job | Restarts | Why it is clean |
| --- | --- | --- |
| Transcription (`start_transcribe_run`, any mode) | yes | the result is applied only by a finished run; a plain Whisper decode resumes from its checkpoints, other modes start over |
| Speaker detection (`start_diarization_run`, and the one chained after a transcription) | yes | speakers are applied only by a finished run; it starts over |
| Local-model translation (`start_translate_run`) | only a plain run: not forced, not Reflect, no chosen lines | each batch is saved as it goes, and a new run translates only lines still empty |
| Everything else (re-segment, re-split, retime, narration and voices, comic OCR, Live, Benchmark Lab, glossary jobs) | no: held while queued, never stopped | short jobs, lines captured at launch, or real-time work a stop would lose |

Known limits: the guard can't tell Baihe's own memory from another program's, so a job
whose model is bigger than its estimate can push the card short itself (the restart cap
ends that loop). A job that hits CUDA out-of-memory inside its worker still falls back to
the CPU (below) rather than waiting. A stream that starts in the seconds before Baihe lets
go can still fail; the reserve is what protects it.

### CPU fallback notices

The guard decides when a job may start, not what device it uses. When a model cannot
load on the GPU, the job falls back to CPU, finishes `done`, and says so in its result:
`gpu_fallback` (a short redacted reason) and `device_notice`
(`whisper_models.gpu_fallback_notice`: "<Task> ran on the CPU because the GPU couldn't be used
(...)"). `job_results.derive_outcome` reports such a job as `partial`, not `ok`.

## The heavy-job line

`jobs/heavy_slots.py` keeps a one-at-a-time line for heavy jobs that need free RAM, in the `heavy_lock` table of library.db. A job starts only when no other heavy job holds the line and free RAM minus its need stays above the larger of the Keep free RAM setting and the caller's own floor. A row with a dead owner or a heartbeat older than `HEAVY_LOCK_STALE_SECONDS` is taken over. An unreadable RAM figure never blocks. Outside scripts join with `python tools/heavy_wait.py --name N --need-gb G -- <command>`, which waits, heartbeats while the command runs and frees the line at the end; a hard kill of the wrapper (not Ctrl-C) frees the line but leaves the command running. The wrapper uses the library.db of the checkout it runs from, so it must point at the server's library for the line to be shared. The line is separate from the GPU guard: a job that needs both takes both.

## Cancel

`background_jobs.request_cancel(job_id)` sets `cancel_requested` and then:

- **Queued:** the job ends `cancelled` immediately, leaves `_gpu_queue`, and a process
  job's `on_finish` runs before the call returns. Nothing was started, so nothing to stop.
- **Running thread job:** the message becomes `CANCELLING_MESSAGE`. The job must notice
  and raise `JobCancelled`, which `_spawn` records as `cancelled`. Check with
  `is_cancel_requested(job_id)` between units of work; external commands go through
  `run_cancellable` (ffmpeg and friends, killed as a process tree). Inside `job_workdir(job_id)`
  it notes the command (pid, start time, command digest) in the folder, so if the server dies
  without stopping it the next start stops it, only while it is still that same process, and
  removes the folder (`storage.stop_orphaned_job_children`). A job that starts a process another
  way (the link download's yt-dlp child, and Export video's ffmpeg, which `lib.proc.stream_tree`
  reads for its progress) passes `background_jobs.note_child` as its `on_start`;
  a job whose ffmpeg writes outside a work folder (video upload's audio extraction) still holds
  one, only to carry the note (and runs without it if the temp folder can't be made). On Windows
  the server's Job Object (`process_guard.py`) already ends these children with the server;
  elsewhere this next-start stop is the only cleanup. Only the noted process is identity-checked:
  on Linux its process group goes with it (yt-dlp's own ffmpeg included) while it is alive, but
  if yt-dlp has already exited and its ffmpeg still runs, or on Windows when the Job Object was
  refused, that grandchild is not stopped, and a folder it still has open is left to the
  age-based sweep.
- **Running process job:** `_process_watcher` sees the flag, stops the child
  (`_stop_process`: terminate, then kill; or `kill_tree` for `kill_whole_tree=True`),
  and marks the job `cancelled` ("Cancelled."). `on_done` is not called. A cancel that
  arrives after the child already returned its result also ends `cancelled` and applies
  nothing.
- **Another process:** `jobs_service.cancel_job` calls `request_cancel` and also sets
  `job_records.cancel_requested` and `cancel_requested_at` (`job_store.request_cancel`).
  The owning process
  reads the flag in `is_cancel_requested` (and the watcher), at most every
  `_DB_CANCEL_CHECK_INTERVAL` (2 s) per job, so a cross-process cancel takes up to
  about that long. If no live owner exists (pid gone or no heartbeat for
  `STALE_JOB_SECONDS`), `cancel_job` closes the row itself as `cancelled`.

Related: `cancel_queued` ends a still-queued job as `cancelled` and keeps its record, so
the Jobs page lists the cancelled run (re-checking under the lock that it was not just
promoted); `clear_job` removes a finished record, and for a live process job
also stops the process; `cancel_line_jobs(drama_id)` cancels the line-writing jobs
(`LINE_WRITING_JOB_PREFIXES`) before something replaces all of a title's lines.

A GPU job's worker is started through `services/gpu_process_job.py`: `run_in_child` for a thread job whose GPU stage must be killable and whose next stage needs the parent (`comparetx_`, `fixflag_`); the worker may send each finished unit as `("item", x)` so a cancel or timeout keeps what was done. It runs the body under `run_worker` (own process group, a deadline watchdog that closes the result queue before `os._exit`, scratch folder as the temp dir). The child never reads the database: the parent resolves settings and passes plain values.

Every process-job worker hands its result back through `jobs/job_process_result.py`: small items go on the queue, a large final result is written to a file and only a short marker is queued, so a child killed mid-write cannot leave the parent blocked on a half-written message. A done job has already removed its result file. A thread job that waits for the pipeline lock takes it with `lib/cancellable_lock.hold(lock, cancel_check)`, which polls the cancel check between acquire attempts so Cancel works while it waits. A URL-media download runs yt-dlp in a killable child (`services/ytdlp_child.py`, started through `lib/proc.stream_tree`), so Cancel and the time cap kill extraction, challenge solving and ffmpeg post-processing together. URL downloads queue inside `services/url_media_service.py`, not in the GPU queue: each request's job starts at once and waits in its own thread (message "Queued: Nth in line", status running) until a slot frees, so the Jobs page and Cancel treat it like any running job.

The job store in `jobs/job_store.py` is the only writer of `job_records` rows; the in-memory dict still decides what a job this process runs does next.

A worker whose server dies is not left running: a process job started with
`start_own_process_group()` ends itself when its parent is gone
(`exit_if_parent_gone`, from each progress report and a watchdog thread).

## Holds

Three controls stop new jobs from starting. All are in `jobs/job_launch.py`.

| Hold | Taken with | Blocks | Used by |
|---|---|---|---|
| exclusive | `acquire_exclusive(label)` / `release_exclusive()` | `start_job` and `start_process_job` return `False` | restore, library reset, dependency install, model cache delete, disk-usage clear/move |
| maintenance | `enter_maintenance()` / `exit_maintenance()` | an exclusive hold (and refuses while one is active) | short non-job library work: bulk delete, storage cleanup (`library_admin_service`) |
| stopping | `refuse_new_jobs()`, once, never undone | `start_job` and `start_process_job` raise `ConflictError` (`STOPPING_MESSAGE`) | `shutdown_service` at the start of a clean stop |

- `acquire_exclusive` is atomic: it refuses (returns `False`) if any job in this process
  is queued or running, if another exclusive hold is active, or if the maintenance count
  is above zero. Callers then wait for job threads (`wait_for_job_threads`) before
  touching the database file.
- Exclusive and maintenance are mutually exclusive, so a restore never swaps the library
  under a bulk delete.
- `refuse_new_jobs` is set under the same lock as the start checks. A start either
  finished before it (so `active_job_ids()` sees it and the stop cancels it) or is
  refused, so nothing started during the grace wait is killed mid-write. The clean stop
  then cancels every active job through `jobs_service.cancel_job`, queued ones first
  (`cancel_queued`), and `wait_for_jobs` waits up to `JOB_GRACE_SECONDS`.

## How services start jobs

Business logic stays in a `services/*_service.py` function that validates, builds the
arguments, and calls `start_job` / `start_process_job`. It returns `{"job_id": ...}`, or
raises `ConflictError` when the start returned `False`. The router only calls the service.

### The pure worker plus `on_done`

For a process job the child writes nothing. It computes and puts plain Python on the
queue; the parent applies the result:

```
service.start_xxx()                      # validate, build args, start_process_job(...)
  -> worker(*args, result_queue)         # child: no DB, no files outside scratch, no torch objects out
       report_progress(q, frac, msg)     #   ("progress", frac, msg), optional
       report_stage(q, msg)              #   ("stage", frac, msg) for a stage with no progress
       report_checkpoint_unit(q, scope, unit, payload)  # ("unit", ...): the watcher stores it (db.record_checkpoint_unit)
       q.put(("ok", result)) | q.put(("error", type_name, message))
  -> _process_watcher (parent thread)    # drains the queue while the child runs
       on_done(job_id, result)           #   parent applies: _apply_*; return value, if not None, becomes the result
  -> status "done"                       # set only after on_done returns, so a poller never sees
                                         # "done" while the result is still being applied
  -> on_finish(job_id)                   # last, once, whatever the outcome: remove scratch files
```

Rules that follow from the code:

- `on_done` runs in the watcher thread, outside `_lock`. If it raises, the job ends
  `error` ("Completion hook failed: ..."). It is not called on error or cancel.
- `on_finish` is for cleanup a killed child cannot do. It runs once for every call that
  returned `True` (also for a job cancelled or cleared while still queued) and never for
  one that returned `False` or raised; the caller still owns that cleanup.
- The watcher drains the queue while the child is alive. A child that `put()`s more than
  an OS pipe buffer holds cannot exit until the parent reads, so waiting for exit first
  deadlocks on a large result.
- The apply step is where field-scoped writes happen. Examples:
  `services/transcribe_service._apply_on_done` -> `_apply_transcription`,
  `services/diarization_service.make_apply_on_done` -> `apply_diarization_result`,
  `services/resegmentation_service._make_on_done` -> `_apply_resegmented`,
  `services/listen_service.apply_narration_result`.
- Thread jobs follow the same shape in one function: a pure core computes, then the job
  applies at the end (`transcribe_service._run_transcribe_and_apply_job`,
  `resegmentation_service._run_resegment_job`).

### Field-scoped writes

A job writes only the fields it owns so it cannot overwrite the user's edits or another
job's work: `db.save_lines(drama_id, lines, fields=("en",))`. Lines are matched back by
permanent line id, never by list position. `fields=None` is a full replace (the list
becomes the drama's lines) and is reserved for jobs that replace everything, such as a new
transcription. Jobs that write only their own fields can run beside each other
(`LINE_WRITING_JOB_PREFIXES`); a wholesale replace cancels them first (`cancel_line_jobs`).
Build lines with `core.line_from_row` so flags and speaker are not wiped.

## Progress, ETA and the speed record

- Report progress from inside the job with `update_progress(job_id, frac, message)`; a
  process worker uses `report_progress(result_queue, frac, message)`, which the watcher
  applies. Messages from a worker are redacted (`_apply_progress_item`). While cancel is
  pending the message stays `CANCELLING_MESSAGE`. A running job should not report 1.0:
  completion sets `progress = 1.0` (transcribe caps at `RUNNING_MAX` = 0.99).
- A stage that cannot report progress (a model download or load) uses `stage_ticker` (a
  context manager) or `report_stage` from a worker. It shows elapsed time and a "no
  progress is available" note, and does not count as progress.
- `job_may_be_stalled` is advisory only: a running job with no progress for
  `JOB_STALL_SECONDS` (5 min), or `JOB_STALL_NO_PROGRESS_SECONDS` (15 min) in a no-progress
  stage. `jobs_service` surfaces it as `stalled` and appends a note to the message.
- `set_result(job_id, result, mirror=False)` stores the result payload. `mirror=True` also
  writes it to `job_records` at once, for a result other pollers need while the job runs.
- Per-stage durations and spend per run: `job_timing.py`.
  `background_jobs` starts and finishes each run; a job may call `mark_stage`. A job that
  does not gets one "Whole job" row. Last `RUNS_KEPT_PER_JOB` (10) runs are kept. Exposed
  by `GET /api/jobs/{id}/stages` (`jobs_service.get_job_stages`).
- The speed record feeds the estimates shown before a run. `transcribe_service.
  record_transcribe_speed` and `record_diarize_speed` store audio-seconds per work-second
  (and per-stage seconds) per (model, device) in `app_settings.transcribe_speed`, keeping
  the last `_SPEED_RUNS_KEPT` (5) runs. `measured_transcribe_speed`,
  `measured_stage_seconds` and `measured_diarize_speed` read the median. Runs under 5 s of
  work or outside the sane range are ignored; recording never raises, so bookkeeping
  cannot fail a finished job. Speaker detection needs `_DIARIZE_MIN_RUNS` (3) runs before
  its estimate is used; until then the caption is a range scaled from the audio length
  (`diarizeEstimate` in `frontend/src/pages/workspace/stages/transcribeEstimate.ts`).

## Job types today

A representative list, not a full registry (the service that starts a job is the source).
Thread unless marked process.

| Id | Service | Kind | GPU |
|---|---|---|---|
| `transcribe_<id>` | `transcribe_service` | process; thread for hardsub OCR | yes |
| `diarize_<id>` | `diarization_service` (also chained from transcribe) | process | yes |
| `autotune_<id>` | `transcribe_service` | process | yes |
| `retranscribe_<id>` | `transcribe_service` (one line), `retranscribe_many_service` (the ticked lines or a gap's added lines, one model load) | process | yes |
| `dub_<id>` | `listen_service` | process | when a local clone/TTS model is used |
| `resegment_<id>`, `resegpreview_<id>` | `resegmentation_service` | thread | no |
| `resplit_<id>` | `resplit_service` | thread | yes |
| `picsub_<id>` | `picture_subtitle_service` | thread | yes |
| `translate_<id>`, `bulk_translate_<id>` | `translate_run_service`, `workspace_job_service` | thread | with Ollama |
| `comparetx_<id>`, `fixflag_<id>` | `compare_transcription_service`, `fixflag_transcribe` (the hear step in `compare_hear_worker`, via `gpu_process_job.run_in_child`) | thread with a process stage | yes |
| `flag_<id>`, `consistency_`, `emotion_`, `notes_` and their `bulk_*` | `review_jobs_service` and others | thread | no |
| `sensevoice_<id>` | `review_extras_service` | thread | yes |
| `narration_<id>`, `audiobook_<id>`, `burned_video_<id>`, `softsub_video_<id>`, `dubbed_video_<id>`, `export_video_<id>` | `narration_service`, `media_export_service` | thread | no |
| `voiceref_<id>` | `voice_clone_service` | thread | no |
| `ocrchapter_<id>`, `scanlate_<id>` | `novel_attach_service`, `scanlate_pages_service` | thread | yes |
| `novel_glossary_<id>`, `lines_glossary_<id>` | `glossary_service` | thread | with Ollama |
| `extract_audio_<id>`, `lncrawl_<id>` | media upload and lncrawl services | thread | no |
| `urlmedia_<id>` | `url_media_service` (the download itself runs in the `ytdlp_child` process) | thread | no |
| Sources: `sources_search`, `sources_save`, `sourceimport_<id>`, `sources_series_*`, `sources_signin_*` | `sources_*_service` | thread | no |
| Library: `library_backup`, `library_db_backup`, `library_user_backup`, `library_auto_backup`, `library_export_zip`, `bulk_series_translate` | `library_admin_service`, `library_backup_service`, `library_user_backup_service`, `auto_backup_service` | thread | no |
| `deno_install`, `upgrade_check` | diagnostics services | thread | no |
| Live capture | `live_service` | thread | with local Whisper |
| Benchmark runs | `benchmark_lab_service` | thread | for local-model stages |

## The Jobs API and what a client sees

Routes in `api/routers/jobs_routes.py`, logic in `services/jobs_service.py`:

| Route | Permission | Does |
|---|---|---|
| `GET /api/jobs` | `library.read` | every visible `job_records` row, newest started first (sweeps stale rows first) |
| `GET /api/jobs/{id}` | `library.read` | one record |
| `GET /api/jobs/queue-summary` | `library.read` | `queue_summary`: running and waiting counts for everyone, and the place in the GPU queue of each of the caller's own waiting jobs |
| `POST /api/jobs/{id}/cancel` | `jobs.cancel` | `cancel_job`: 404 unknown or not visible, 403 visible but not the caller's to stop (`may_cancel_job`), 409 already finished or restarted by someone else, else `{cancel_requested, status}`; asynchronous |
| `POST /api/jobs/{id}/force-stop` | `jobs.cancel` | `force_stop_job`: 404 unknown or not visible, 403 as cancel, 409 unless a thread job has been Cancelling for over a minute, else closes the record as `cancelled` and returns `{force_stopped, status, worker_still_running}`; the thread itself cannot be killed |
| `POST /api/jobs/{id}/delete` | `local_only()` | removes one finished record (needs `confirm=true`; 409 if still active) |
| `POST /api/jobs/clear-finished` | `local_only()` | removes every finished record (needs `confirm=true`) |

`GET /api/events` (SSE) carries the same records, re-read through the GET route's own
service call with the stream's principal.

The client reads the `job_records` row, never the in-memory dict, with these changes
(`jobs_service._redact`, `_for_caller`):

- **Result allow-list.** `RESULT_ALLOWED_KEYS` are the only result keys stored or
  returned. Values are scalars or short lists of scalars: strings are capped
  (`MAX_STR` 500) and URLs replaced with `[URL]`; lists are capped (`_MAX_LIST` 20); the
  JSON is capped (`_MAX_JSON` 8000 bytes). A key not on the list is dropped, also from
  older stored rows (re-projected on read). A new result key a client needs must be added
  to `RESULT_ALLOWED_KEYS`.
- **Redaction.** `message`, `error` and the outcome text go through
  `diagnostics_report.redact_for_support` (secrets removed, absolute paths collapsed to
  `.../name`). `owner_pid` and the store's own columns are dropped, and the response carries `owned_by_me`, never an
  owner id.
- **Normalised outcome.** `derive_outcome` adds `outcome` (`ok`, `failed`, `cancelled`,
  `interrupted`, `partial`, `kept_existing`) and `outcome_message`, so a client does not need each job's
  result shape. A `done` job with warnings (CPU fallback, capped spend, partial work)
  reads `partial`.
- **Flags.** `stale` (an active row with no live owner, judged on the server's clock) and
  `stalled` (no progress for a while).
- **Visibility.** `ownership_service.can_see_job`: the PC owner, admins and auth-off see
  every job. Otherwise a `<prefix><drama_id>` job follows its title's visibility and any
  other job is visible only to its starter. A job you may not see is a 404. The list
  reads its titles' ownership once (`ownership_service.job_drama_ownership`), not per job.
- **Who may stop it.** `ownership_service.may_cancel_job`: admins, the PC owner and auth-off
  stop any job; a member only their own (`owns_job`, the response's `owned_by_me`): ones
  they started, and any job on a title they own. See `remote-access-ownership.md` ("Jobs").

A job closed by a restart reads `cancelled` with an `Interrupted: ...` error and outcome
`interrupted`.

## Rules learned from bugs

- Jobs write only the fields they own (`fields=...`); match results to lines by id.
- Pass any error text through `engine_backends.redaction.redact_secrets` before it is stored,
  shown or logged. `job_records` and every response are redacted again on the way out.
- Do not hold `_lock` while doing slow work (database, files, `join`, hooks); `on_done`
  and `on_finish` run outside it.
- A final status does not mean the thread is done (see Threads that outlive the status).
- In tests, wait for job threads before asserting (`job_runner.wait_for_job_threads`,
  or poll the status). Tests are mocked: no network, GPU or real models.
- Poll a background process with `kill -0 <pid>` (PowerShell: `Get-Process -Id <pid> -ErrorAction SilentlyContinue`). Never use `pgrep -f <pattern>` when
  the pattern also appears in your own command line: it matches itself and never ends
  (`docs/testing-and-ci.md`).

## Adding a new job type

1. Pick the id: `<prefix><drama_id>` for a title's job (add the prefix to
   `DRAMA_JOB_PREFIXES`, and to `LINE_WRITING_JOB_PREFIXES` only if it writes its own
   line fields and is safe beside other jobs) or a fixed `*_JOB_ID` constant.
2. Put the logic in a `services/*_service.py` function: check ownership
   (`services/ownership_service.py`), validate, raise the `lib.errors` types, and
   turn a `False` from the start into `ConflictError`.
3. Choose thread or process. Process if there is no cancel checkpoint or it needs CUDA
   (then `start_method="spawn"`, and `kill_whole_tree=True` plus
   `start_own_process_group()` if it starts ffmpeg or similar).
4. Set `gpu_touching=True` when it loads a local model, and a short `description`
   (never another job's name).
5. Keep the worker pure: plain Python in and out. Apply the result in `on_done` (process)
   or at the end of the job (thread), writing only your fields. Use `on_finish` to remove
   scratch files.
6. Report progress (`update_progress` / `report_progress`; `stage_ticker` / `report_stage`
   for stages without progress). Check `is_cancel_requested` between units of work, and
   use `run_cancellable` for external commands.
7. If a client needs result fields, put them in `set_result` and add the keys to
   `jobs/job_results.RESULT_ALLOWED_KEYS`; add a `derive_outcome` case if the result means
   `partial` or `failed`.
8. Redact anything stored or shown (`redact_secrets`); never put keys, paths or URLs in
   results.
9. Tests: mock the worker, use the `isolated_db` fixture, wait for job threads before
    asserting. Register new routes with a permission (`tests/test_api_permissions.py`).

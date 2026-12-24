"""Single-prompt LLM calls for features other than a translation batch:
speaker tagging, pacing, consistency, summaries and flagging."""

import contextlib
import contextvars
import threading

from en_cleanup import drop_em_dashes
import time
from .fallback import (FALLBACK_BACKOFF_BASE_SECONDS, FALLBACK_BACKOFF_CAP_SECONDS,
                       FALLBACK_TRANSIENT_RETRIES, FallbackEngine, SlowSwitchEngine)
from .flag_reasons import FLAG_REASONS
from .gemini import GeminiEngine, gemini_reply
from .local import (OllamaEngine, _ollama_chat, abort_check_var, is_ollama_cloud_model,
                    ollama_max_request_seconds, ollama_task_reply)
from .openai_compat import OpenAIEngine
from .paid_calls import TranslateRunStopped, current_limits
from .prompts import page_data_block
from .shared import (
    _empty_usage,
    _backoff_wait_var,
    ContentModerationBlocked,
    MAX_REQUESTS_PER_BATCH,
    _cancel_check_var,
    _id_keyed_batch_request,
    LLMTaskTimeout,
    call_with_backoff,
    claude_usage,
    redact_secrets,
    request_translations_with_retry,
    scrub_url_credentials,
    SDK_REQUEST_TIMEOUT,
    usable_reply,
    TranslationCancelled,
)
from .line_text import build_numbered_lines, extract_first_json_value, parse_flag_entries, parse_json_array
from .thinking import deepseek_extra_body
from . import stream_recipe
import job_timing

# DeepSeek's per-request bound. It is only a per-read idle timeout, so
# LLM_TASK_DEADLINE_SECONDS is what actually ends a call whose server keeps the
# connection alive while it queues or reasons. Other engines keep their own
# client timeout: Claude's 300 s is deliberate (a shorter one re-sends and
# re-bills a reply that was still coming).
LLM_TASK_REQUEST_TIMEOUT = 120
LLM_TASK_DEADLINE_SECONDS = 180
# Past the client timeout so the engine's own error surfaces before the
# deadline cuts in.
_DEADLINE_MARGIN_SECONDS = 30
# Conservative: DeepSeek's chat models refuse a larger max_tokens with a 400,
# and callers size theirs by line count (scanlate asks for 10000 on a big page).
DEEPSEEK_MAX_OUTPUT_TOKENS = 8192


class _BoundedScope:
    def __init__(self, job_id, cancel_check, deadline, no_thinking, lenient_empty=False,
                 closes_ollama=True):
        self.job_id = job_id
        self.cancel_check = cancel_check
        self.deadline = deadline
        self.no_thinking = no_thinking
        # Callers written before calls were bounded (Reflect, line tools...)
        # parse an empty reply into their own default instead of failing.
        self.lenient_empty = lenient_empty
        # False for a scope nobody opened: with no cancel source to honour, the
        # request is left to Ollama's own timeout instead of the abortable path.
        self.closes_ollama = closes_ollama


_scope_var: contextvars.ContextVar["_BoundedScope | None"] = contextvars.ContextVar("llm_task_scope", default=None)
# True inside the worker thread of a bounded call, so a nested call runs
# directly instead of stacking a second worker and deadline.
_in_worker_var = contextvars.ContextVar("llm_task_in_worker", default=False)
# Calls with no job id (request threads) can't be limited per job, so the
# limit is on how many workers per engine may be alive at once, abandoned ones
# included. A worker takes its slot under the lock before it starts, so two
# calls checking together can't both pass with one slot left.
# Eight lets Quick read keep six pages at a hosted model (measured fastest on the V100) with room
# for a second reader. A model on this PC answers one call at a time per loaded copy, so more
# calls there would only queue inside Ollama and run into their deadlines.
_MAX_ABANDONED_JOBLESS = 8
_MAX_JOBLESS_ON_LOCAL_OLLAMA = 4
_abandoned_jobless = {}  # engine key -> worker threads alive or not yet pruned
# A full set of slots is usually calls about to finish (Quick read pages side by side, or the
# phone and the extension at once), so a request waits this long for one instead of failing a
# page outright. Only workers abandoned past their deadline hold slots for longer.
JOBLESS_SLOT_WAIT_SECONDS = 30.0
# job id -> worker thread of a call this job stopped waiting for. A python
# thread can't be killed, so the rule is one such thread per job id: a new
# call is refused while it lives, instead of piling more up.
_abandoned = {}
_abandoned_lock = threading.Lock()
_jobless_slot_freed = threading.Condition(_abandoned_lock)


@contextlib.contextmanager
def bounded_llm_calls(job_id: str | None, cancel_check, on_wait=None,
                      deadline: float | None = None, no_thinking: bool = False,
                      lenient_empty: bool = False):
    """Inside this block every call_llm_json waits at most `deadline` seconds
    in total (retries included) and gives up within a moment of cancel_check()
    turning true. The blocking call runs in a worker thread so the job can
    stop waiting; its late result is discarded. on_wait(delay, next_attempt,
    max_retries) is told about each retry.

    deadline=None picks one per engine (_deadline_for). no_thinking switches
    DeepSeek's reasoning off for short JSON tasks; it is opt-in because
    Reflect's translation passes also call call_llm_json and keep the
    provider's default."""
    tokens = (_scope_var.set(_BoundedScope(job_id, cancel_check, deadline, no_thinking, lenient_empty)),
              _cancel_check_var.set(cancel_check),
              _backoff_wait_var.set(on_wait))
    try:
        yield
    finally:
        _backoff_wait_var.reset(tokens[2])
        _cancel_check_var.reset(tokens[1])
        _scope_var.reset(tokens[0])


@contextlib.contextmanager
def bounded_job_calls(job_id: str, cancel_check, deadline: float | None = None,
                      lenient_empty: bool = False, on_wait=None, no_thinking: bool = False):
    """bounded_llm_calls for a thread job that ends "cancelled": a cancel
    inside a call or its retry wait raises TranslationCancelled, which
    background_jobs would record as an error."""
    import background_jobs
    try:
        with bounded_llm_calls(job_id, cancel_check, on_wait=on_wait, deadline=deadline,
                               no_thinking=no_thinking, lenient_empty=lenient_empty):
            yield
    except TranslationCancelled:
        raise background_jobs.JobCancelled(job_id) from None


_BATCH_REQUESTS = MAX_REQUESTS_PER_BATCH  # the most one batch's retries and halvings send


def _request_timeout_for(engine) -> float:
    # A usage-metering wrapper hides the engine's class, and a slow Ollama
    # model would otherwise get the short SDK timeout.
    engine = getattr(engine, "unwrapped_engine", engine)
    if isinstance(engine, OllamaEngine):
        return ollama_max_request_seconds(engine.model)
    return SDK_REQUEST_TIMEOUT


def request_deadline_for(engine) -> float:
    """Total seconds one request to this engine may take: its client timeout
    plus the margin. DeepSeek with thinking on keeps the connection alive
    while it reasons, so its idle timeout never fires and a scope that runs
    one request per call (a Reflect pass, a Scanlate page) must allow at
    least this much rather than LLM_TASK_DEADLINE_SECONDS."""
    if isinstance(engine, FallbackEngine):
        return max(request_deadline_for(e) for e in engine.engines)
    return _request_timeout_for(engine) + _DEADLINE_MARGIN_SECONDS


def _fallback_backoff_total() -> float:
    return sum(min(FALLBACK_BACKOFF_CAP_SECONDS, FALLBACK_BACKOFF_BASE_SECONDS * (2 ** i))
               for i in range(FALLBACK_TRANSIENT_RETRIES))


def batch_deadline_for(engine) -> float:
    """Total seconds one engine.translate_batch call may take, retries inside
    it included. A fallback chain gets one window per engine so a hung first
    engine still leaves time for the next: that window covers every attempt
    FallbackEngine makes on the same engine before switching, plus the
    backoff between them."""
    if isinstance(engine, SlowSwitchEngine):
        # The active engine's window; on the fallback also the primary's, since a fallback
        # that can't serve hands that same call to the primary.
        used = engine.engines[:engine.active + 1]
        return sum(_BATCH_REQUESTS * _request_timeout_for(e) for e in used) + _DEADLINE_MARGIN_SECONDS
    if isinstance(engine, FallbackEngine):
        attempts = FALLBACK_TRANSIENT_RETRIES + 1
        return sum(attempts * _BATCH_REQUESTS * _request_timeout_for(e) + _fallback_backoff_total()
                   for e in engine.engines) + _DEADLINE_MARGIN_SECONDS
    return _BATCH_REQUESTS * _request_timeout_for(engine) + _DEADLINE_MARGIN_SECONDS


def llm_tasks_scope_active() -> bool:
    return _scope_var.get() is not None


def _deadline_for(scope: _BoundedScope, engine) -> float:
    if scope.deadline is not None:
        return scope.deadline
    if getattr(engine, "name", "") == "deepseek":
        return LLM_TASK_DEADLINE_SECONDS
    # Ollama's own chat timeout is the bound (up to 900 s for the big models,
    # which legitimately take that long); the deadline must not cut a local
    # run short. Other clients' timeout surfaces first, then the deadline.
    return max(LLM_TASK_DEADLINE_SECONDS, request_deadline_for(engine))


def abandoned_request_alive(job_id: str) -> bool:
    """True while a request this job gave up on (Cancel, or its deadline) is still running at the provider."""
    with _abandoned_lock:
        return _abandoned_alive_locked(job_id)


def _abandoned_alive_locked(job_id) -> bool:
    worker = _abandoned.get(job_id)
    while worker is not None:
        if worker.is_alive():
            return True
        worker = getattr(worker, "earlier_abandoned", None)
    return False


PREVIOUS_REQUEST_MESSAGE = "The previous AI request is still finishing. Wait a minute and try again."


def _engine_key(engine) -> str:
    return getattr(engine, "name", None) or type(engine).__name__


def _jobless_slots_for(engine) -> tuple[list, int]:
    """The slot list a jobless call on `engine` takes a place in, and how many places it has.
    A fallback chain counts as the engine it currently leads with. A model on this PC and a
    hosted one keep separate lists even under one engine name, so busy hosted calls never hold
    up a local one, nor the other way round."""
    lead = engine
    if isinstance(engine, FallbackEngine):
        with contextlib.suppress(Exception):
            lead = engine.engines[engine.active]
    local = isinstance(lead, OllamaEngine) and not is_ollama_cloud_model(getattr(lead, "model", ""))
    cap = min(_MAX_ABANDONED_JOBLESS, _MAX_JOBLESS_ON_LOCAL_OLLAMA) if local else _MAX_ABANDONED_JOBLESS
    key = f"{_engine_key(engine)}:{'local' if local else 'hosted'}"
    return _abandoned_jobless.setdefault(key, []), cap


def _wait_for_jobless_slot_locked(slots: list, cap: int, cancel_check) -> bool:
    """True once fewer than `cap` workers hold `slots`, False after JOBLESS_SLOT_WAIT_SECONDS.
    Called and returns with _abandoned_lock held. Raises TranslationCancelled on a cancel."""
    give_up = time.monotonic() + JOBLESS_SLOT_WAIT_SECONDS
    while True:
        slots[:] = [w for w in slots if w.is_alive()]
        if len(slots) < cap:
            return True
        left = give_up - time.monotonic()
        if left <= 0:
            return False
        # A worker hands its slot back as it finishes (_free_jobless_slot); the timeout also
        # catches one that died without reaching that, and lets a cancel be seen.
        _jobless_slot_freed.wait(min(left, 1.0))
        # The caller's cancel check is foreign code: it must not run while this lock is held.
        _abandoned_lock.release()
        try:
            cancelled = bool(cancel_check())
        finally:
            _abandoned_lock.acquire()
        if cancelled:
            raise TranslationCancelled("cancelled")


def _free_jobless_slot(slots: list, worker) -> None:
    with _abandoned_lock:
        with contextlib.suppress(ValueError):
            slots.remove(worker)
        _jobless_slot_freed.notify_all()


def _late_result_recorder(on_late_result, ctx: contextvars.Context, box: dict):
    late_once = threading.Lock()

    def record():
        if on_late_result is not None and late_once.acquire(blocking=False):
            try:
                # In the caller's context, or the spend is logged as the PC owner's
                # instead of the member's who asked for it.
                ctx.run(on_late_result, "error" in box)
            except Exception as exc:
                import applog
                applog.get_logger().warning(
                    "usage of an abandoned AI call was not logged: %s", redact_secrets(str(exc)))
    return record


def _run_bounded(scope: _BoundedScope, fn, engine=None, deadline: float | None = None,
                 on_late_result=None):
    """on_late_result(failed) is called once, from whichever thread notices first,
    when fn returns or raises after the call was abandoned: the outcome is discarded
    but the request may have been billed, so the caller can still log its usage."""
    box = {}
    scope_on_wait = _backoff_wait_var.get()
    ctx = contextvars.copy_context()
    abandon = threading.Event()
    # Once the job lets go, the worker's retry loop must stop at its next
    # backoff check and write nothing: job ids repeat per drama, so a late
    # progress update or a cancel check would land on the next run.
    ctx.run(_cancel_check_var.set, lambda: abandon.is_set() or bool(scope.cancel_check()))
    if scope_on_wait is not None:
        def on_wait(*args):
            if not abandon.is_set():
                scope_on_wait(*args)
        ctx.run(_backoff_wait_var.set, on_wait)
    ctx.run(_scope_var.set, scope)
    ctx.run(_in_worker_var.set, True)
    # Lets cancel and the deadline close an Ollama request (also one inside a
    # fallback chain), which makes it stop generating; otherwise it holds the
    # GPU after the job has let go. Other engines never read it.
    if scope.closes_ollama:
        ctx.run(abort_check_var.set, lambda: abandon.is_set() or bool(scope.cancel_check()))
    # The job's stage cost is keyed by a thread-local the job thread set; the
    # worker inherits it so usage logged inside the call still reaches the job.
    timing_job = job_timing.current_job()
    record_late_result = _late_result_recorder(on_late_result, ctx, box)

    def work():
        try:
            job_timing.set_current_job(timing_job)
            try:
                box["value"] = ctx.run(fn)
            except BaseException as exc:
                box["error"] = exc
            if abandon.is_set():
                record_late_result()
        finally:
            if slots is not None:
                _free_jobless_slot(slots, worker)

    worker = threading.Thread(target=work, daemon=True, name=f"llm-task-{scope.job_id}")
    slots: list | None = None
    with _abandoned_lock:
        if scope.job_id is None:
            slots, cap = _jobless_slots_for(engine)
            busy = not _wait_for_jobless_slot_locked(slots, cap, scope.cancel_check)
        else:
            busy = _abandoned_alive_locked(scope.job_id)
            if not busy:
                _abandoned.pop(scope.job_id, None)
        if busy:
            raise LLMTaskTimeout(PREVIOUS_REQUEST_MESSAGE)
        if slots is not None:
            slots.append(worker)
        worker.start()
    if deadline is None:
        deadline = _deadline_for(scope, engine)
    end = time.monotonic() + deadline
    while True:
        worker.join(0.25)
        if not worker.is_alive():
            break
        cancelled = scope.cancel_check()
        if cancelled or time.monotonic() >= end:
            abandon.set()
            # Gives a closed Ollama request a moment to unwind so the GPU is
            # free before the job reports back.
            worker.join(2.0)
            if worker.is_alive():
                if scope.job_id is not None:
                    with _abandoned_lock:
                        # Lanes of one chapter-parallel run share the job id; a second
                        # abandoned request is chained to the first so it cannot hide it.
                        setattr(worker, "earlier_abandoned", _abandoned.get(scope.job_id))
                        _abandoned[scope.job_id] = worker
            else:
                # Returned between the check and abandon.set(); the worker may
                # have missed the flag, so the discarded result is logged here.
                record_late_result()
            if cancelled:
                raise TranslationCancelled("cancelled")
            raise LLMTaskTimeout(
                f"The AI engine did not answer within {int(deadline)} seconds. "
                "Try again, or pick a different engine.")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _limited(run, usage_cb):
    """Runs a request under the job's CallLimits; a worker's is counted outside."""
    limits = current_limits()
    if limits is None or _in_worker_var.get():
        return run(usage_cb)
    return limits.call(run, usage_cb)


def call_llm_json(engine, prompt: str, max_tokens: int = 2000, fallback: str | None = "[]",
                   usage_cb=None, system: str | None = None, expect: str = "json_object",
                   translation_of: str | None = None) -> str:
    """
    Shared single-prompt LLM call for every feature that isn't a
    translation batch: emotion tagging, translation notes, glossary
    extraction, adaptive style analysis, story tools, the universe wiki,
    line tools, Q&A, dictionary's LLM fallback, Scanlate's page
    translation, metadata lookup, and bulk import.

    Until this existed, each of those ~11 call sites carried its own
    copy of this function, and every copy only handled two of this
    app's three LLM call shapes: Claude's Messages API and an
    OpenAI-compatible chat client (DeepSeek/etc.). GeminiEngine has
    neither -- it calls Gemini's REST endpoint directly with `requests`
    -- so picking Gemini as the engine made every one of these features
    silently return nothing (an empty result, not an error) instead of
    a real answer. Confirmed directly: `hasattr(engine, "client")` is
    False for GeminiEngine, so every copy fell through to its "decline
    quietly" branch.

    usage_cb, if given, is called with (input_tokens, output_tokens)
    after a successful call, the same shape already used by the main
    Translate job's own usage_cb -- so a caller can log real spend here
    too, instead of only translation ever reaching the cost dashboard.

    system: instructions that are the same on every call of a run. They go in
    the provider's system slot so a prefix cache can serve them; on Claude
    the call then reports (input, output, cache_read, cache_write) to usage_cb
    instead of two numbers, so only a caller whose usage_cb takes four passes it.

    expect: the reply's shape -- "json_object", "json_array" or "text"; and
    translation_of: the source line when the text reply is its English. Only
    Ollama uses them (see local.ollama_task_reply): its JSON mode can only
    produce an object, and a weak model's text needs checking.

    Always has a total deadline; inside bounded_llm_calls it can also be
    cancelled and reports retries.
    """
    def run(callback, on_late_result=None):
        return _bounded(lambda: _call_llm_json(engine, prompt, max_tokens, fallback, callback, system,
                                               expect, translation_of),
                        engine, on_late_result=on_late_result)

    return _limited(run, usage_cb)


def _bounded(fn, engine, deadline: float | None = None, on_late_result=None):
    if _in_worker_var.get():
        return fn()
    scope = _scope_var.get()
    if scope is None:
        # Whoever called has no job to cancel; a cancel check set for the
        # backoff waits still applies.
        scope = _BoundedScope(None, _cancel_check_var.get() or (lambda: False), None, False,
                              lenient_empty=True, closes_ollama=False)
    return _run_bounded(scope, fn, engine, deadline, on_late_result)


def bound_batches(engine):
    """Makes every engine.translate_batch call on this engine instance run
    under call_batch_bounded, for code that calls it directly. Instance-level
    on purpose: the engine keeps its class, its client and its last_usage."""
    original = getattr(engine, "translate_batch", None)
    if original is None:
        return engine
    engine.translate_batch = lambda *a, **kw: call_batch_bounded(
        engine, lambda: original(*a, **kw))
    return engine


def call_batch_bounded(engine, fn, on_late_result=None):
    """Runs one engine.translate_batch-style call (fn, no arguments) under the
    batch deadline, so a hung engine ends the call and Cancel is noticed within
    a moment instead of after the SDK's own timeouts. on_late_result(failed)
    runs once if fn ends after the call was abandoned (see _run_bounded).

    Inside paid_calls.logged_calls the tokens the engine reports are logged there;
    any other caller logs them itself."""
    def run(callback, late_result=None):
        def batch():
            try:
                return fn()
            finally:
                usage = getattr(engine, "last_usage", None)
                if callback is not None and isinstance(usage, dict):
                    callback(*(usage.get(k, 0) or 0 for k in _empty_usage()))
        return _bounded(batch, engine, batch_deadline_for(engine), late_result or on_late_result)

    return _limited(run, None)


def _is_deepseek(engine) -> bool:
    return getattr(engine, "name", "") == "deepseek"


def _deepseek_kwargs(engine, max_tokens) -> dict:
    """Request arguments only DeepSeek gets: its keep-alive connection needs
    the tighter read timeout, and thinking is off only when the bounded call
    asked for it.

    max_tokens is sent only with thinking off: with thinking on (the default)
    hidden reasoning counts toward it, so a cap sized for the visible JSON cuts
    the reply off and returns empty content."""
    scope = _scope_var.get()
    kwargs = {"timeout": LLM_TASK_REQUEST_TIMEOUT}
    if scope is not None:
        if scope.no_thinking:
            kwargs["max_tokens"] = min(max_tokens, DEEPSEEK_MAX_OUTPUT_TOKENS)
            kwargs.update(deepseek_extra_body({"reply_without_thinking": True}))
    return kwargs


def _strict() -> bool:
    scope = _scope_var.get()
    return scope is not None and not scope.lenient_empty


def _call_llm_json(engine, prompt, max_tokens, fallback, usage_cb, system=None,
                   expect="json_object", translation_of=None) -> str:
    if isinstance(engine, FallbackEngine):
        # The isinstance checks below need the real engine: a chain proxies attributes such as
        # `client` but is none of the engine classes, so Gemini, OpenAI and Ollama behind a
        # chain used to reach the "can't run this feature" error.
        engine = engine.engines[engine.active]
    client = getattr(engine, "client", None)
    chat_messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}]
    if client is not None and hasattr(client, "messages"):
        extra = ({"system": [{"type": "text", "text": system,
                              "cache_control": {"type": "ephemeral"}}]} if system else {})
        resp = call_with_backoff(lambda: client.messages.create(
            model=engine.model, max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}], **extra,
        ))
        if usage_cb and hasattr(resp, "usage"):
            if system:
                # Claude's own input_tokens leaves out cached tokens, so the
                # bill would be undercounted without the cache fields.
                u = claude_usage(resp.usage)
                usage_cb(u["input_tokens"], u["output_tokens"],
                         u["cache_read_tokens"], u["cache_write_tokens"])
            else:
                usage_cb(getattr(resp.usage, "input_tokens", 0),
                         getattr(resp.usage, "output_tokens", 0))
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        stop_reason = getattr(resp, "stop_reason", None)
        return usable_reply("claude", text, ContentModerationBlocked("claude", "refusal")
                            if stop_reason == "refusal" else stop_reason, "", _strict())

    if client is not None:
        resp = call_with_backoff(lambda: client.chat.completions.create(
            model=engine.model, messages=chat_messages,
            **(_deepseek_kwargs(engine, max_tokens) if _is_deepseek(engine)
               else {"max_tokens": max_tokens}),
        ))
        if usage_cb and getattr(resp, "usage", None):
            usage_cb(getattr(resp.usage, "prompt_tokens", 0),
                     getattr(resp.usage, "completion_tokens", 0))
        choices = getattr(resp, "choices", None) or []
        content = (choices[0].message.content or "").strip() if choices else ""
        return usable_reply(getattr(engine, "name", "chat"), content,
                            getattr(choices[0], "finish_reason", None) if choices else "no choices",
                            "", _strict())

    if isinstance(engine, GeminiEngine):
        data, usage = call_with_backoff(lambda: engine.generate(engine.prompt_body(prompt, system)))
        if usage_cb:
            usage_cb(usage["input_tokens"], usage["output_tokens"])
        try:
            text, why = gemini_reply(data)
        except ContentModerationBlocked as blocked:
            text, why = "", blocked
        return usable_reply("gemini", text, why, fallback, _strict())

    if isinstance(engine, OpenAIEngine):
        return call_with_backoff(lambda: engine.chat(chat_messages, usage_cb=usage_cb))

    if isinstance(engine, OllamaEngine):
        return ollama_task_reply(_ollama_chat, engine, chat_messages, max_tokens, expect,
                                 usage_cb, translation_of)

    if getattr(engine, "client", True) is None:
        # An engine with an empty LLM client slot declines cleanly: fallback
        # is already a valid, correctly-shaped "nothing found" result for
        # every caller (an empty list/object or string).
        return fallback

    raise RuntimeError(f"{getattr(engine, 'name', type(engine).__name__)} can't run this feature.")


# Part of narration tagging's checkpoint key -- bump it when the
# prompt below changes, so labels from the old prompt aren't reused.
TAG_SPEAKERS_PROMPT_VERSION = "1"


def tag_speakers_by_id(id_to_zh: dict, engine, known_characters=None, batch_size: int = 15,
                       usage_cb=None, done=None, on_batch=None, cancel_check=None):
    """For novel narration mode (no audio, no diarization available):
    asks the translation engine to guess who's speaking each chunk --
    a character name, or 'Narrator' for descriptive prose. Works with
    any LLM-capable engine (Claude, DeepSeek); pure-MT engines (NLLB)
    can't do this and will return 'Narrator' for everything.

    id_to_zh maps each chunk's own id (its line idx) to its text. Returns
    {id: label} with an entry for EVERY id given: a label the model
    didn't return for an id (after one retry) is "Narrator", and ids the
    model invented are ignored -- a label can only ever land on the chunk
    it was keyed to, never by list position.
    This is a best-effort heuristic -- always let the user correct
    labels in the review table afterwards.

    Resume: `done` ({id: label}) holds labels an earlier,
    interrupted run already paid for -- a batch whose ids are all in it is
    not sent again. `on_batch({id: label})` is called after each new batch
    (the caller checkpoints it). `cancel_check` is called before each batch
    that would be sent; it may raise to stop the run."""
    if not getattr(engine, "supports_reference", False):
        return {i: "Narrator" for i in id_to_zh}

    known = ", ".join(known_characters) if known_characters else "(none known yet)"
    labels = {}
    done = done or {}
    all_ids = list(id_to_zh)
    for start in range(0, len(all_ids), batch_size):
        batch_ids = all_ids[start:start + batch_size]
        if all(i in done for i in batch_ids):
            labels.update({i: done[i] for i in batch_ids})
            continue
        if cancel_check:
            cancel_check()

        def call_model(numbered, known=known):
            prompt = (
                "For each numbered chunk of Chinese novel text below, identify who is "
                "speaking. If it's dialogue attributed to a specific character, return "
                "that character's name (romanized consistently). If it's narration/"
                "description with no speaking character, return 'Narrator'. "
                f"Known characters so far: {known}. Prefer reusing a known name over "
                "inventing a new one when it's clearly the same person.\n\n"
                'Return ONLY a JSON object mapping each number to its speaker label, e.g. '
                '{"1": "Xiaoling", "2": "Narrator"}. Include EVERY number you were given, '
                "and no numbers you weren't. No preamble, no markdown fences.\n\n" + numbered
            )
            # Reuse whichever engine's underlying client is available for a raw completion.
            return call_llm_json(engine, prompt, max_tokens=2000, fallback="{}", usage_cb=usage_cb)

        # Id-keyed, same reasoning/mechanism as translation's own fix: a
        # plain positional array silently misassigns a chunk's label to
        # the wrong chunk if the response comes back short, long, or
        # reordered. Missing ids retry once, then default to "Narrator"
        # (the safe fallback for novel narration) rather than staying
        # blank.
        result_map = _id_keyed_batch_request(
            batch_ids,
            lambda ids: build_numbered_lines(ids, [id_to_zh[i] for i in ids]),
            call_model)
        for i in batch_ids:
            labels[i] = (result_map.get(str(i)) or "").strip() or "Narrator"
        if on_batch is not None:
            on_batch({i: labels[i] for i in batch_ids})
    return labels


def rewrite_for_pacing_llm(lines_to_fix, engine, batch_size: int = 15, usage_cb=None):
    """For lines flagged as too long to say in their time slot: asks
    the LLM to rewrite them more concisely while preserving meaning,
    so the dub actually fits. Only touches .en; leaves .zh untouched.
    lines_to_fix: list of Line objects (already has .en set)."""
    if not getattr(engine, "supports_reference", False) or not lines_to_fix:
        return lines_to_fix
    for start in range(0, len(lines_to_fix), batch_size):
        batch = lines_to_fix[start:start + batch_size]

        def call_model(numbered):
            prompt = (
                "These English subtitle lines need to be shortened so they can be spoken "
                "naturally within their time slot. Rewrite each one more concisely -- cut "
                "filler words, tighten phrasing -- while keeping the same meaning and tone. "
                'Return ONLY a JSON object mapping each number to its rewritten line, e.g. '
                '{"1": "Shortened line.", "2": "Another one."}. Include EVERY number you '
                "were given, and no numbers you weren't. No preamble, no markdown fences.\n\n"
                + numbered
            )
            return call_llm_json(engine, prompt, max_tokens=2000, fallback="{}", usage_cb=usage_cb)

        # Id-keyed for the same reason as translation itself: a plain
        # positional array silently misassigns a rewrite to the wrong
        # line if the response comes back short, long, or reordered.
        # Missing ids retry once, then fall back to leaving that line's
        # existing .en untouched rather than blanking it.
        rewritten = request_translations_with_retry([ln.en for ln in batch], None, call_model)
        for ln, new_text in zip(batch, rewritten):
            if new_text.strip():
                ln.en = drop_em_dashes(new_text.strip(), ln.zh)
    return lines_to_fix


def check_consistency_llm(lines, engine, batch_size: int = 60, usage_cb=None, cancel_check=None,
                          source_language=None):
    """Reviews already-translated lines for consistency issues: the same
    Chinese term/name translated differently in different places. Works
    on the .zh/.en pairs already present -- doesn't call any external
    dictionary, just asks the LLM to spot drift across the batch it's
    given. Returns (issues, failed_batches, total_batches):
    issues is a list of {"term", "variants": [...], "note"} for review --
    doesn't auto-fix anything, since the "right" choice depends on
    context you'd want to confirm yourself. failed_batches/total_batches
    let the caller tell "nothing to flag" apart from "some
    batches silently couldn't be checked at all" -- previously a batch
    that errored or came back empty was skipped with no trace, so a run
    that failed on every batch looked identical to one that genuinely
    found nothing.

    Only meaningful with an LLM-capable engine; pure-MT engines return
    ([], 0, 0) (they don't reason about the whole set at once).
    cancel_check: called before each batch; it may raise to stop the
    run between batches (a batch already sent still finishes)."""
    if not getattr(engine, "supports_reference", False):
        return [], 0, 0
    translated = [ln for ln in lines if ln.en.strip()]
    if not translated:
        return [], 0, 0

    issues = []
    failed_batches = 0
    total_batches = 0
    for start in range(0, len(translated), batch_size):
        if cancel_check:
            cancel_check()
        batch = translated[start:start + batch_size]
        total_batches += 1
        prompt = build_consistency_prompt(batch, source_language)
        try:
            text = call_llm_json(engine, prompt, max_tokens=2000, fallback=None,
                                  usage_cb=usage_cb, expect="json_array")
            if text is None:
                failed_batches += 1
                continue
        except TranslateRunStopped:
            break
        except Exception as e:
            failed_batches += 1  # a check failing shouldn't block anything -- just skip that batch
            import applog
            applog.get_logger().warning(
                f"consistency check batch {total_batches} failed: {redact_secrets(str(e))}")
            continue
        batch_issues = parse_json_array(text, 0)
        if isinstance(batch_issues, list):
            issues.extend(i for i in batch_issues if isinstance(i, dict) and i.get("term"))
    return issues, failed_batches, total_batches


# Sonnet's JSON reply for a long episode ran past 500 tokens and was cut off, which left no summary.
EPISODE_SUMMARY_MAX_TOKENS = 1400


def generate_episode_summary(lines, engine, usage_cb=None, character_names=None) -> str:
    """One LLM call per finished episode (never once per
    translation batch) producing a short running summary for cross-
    episode narrative continuity -- distinct from glossary/translation
    memory's terminology-only continuity. Stored on the drama row
    (dramas.episode_summary) by the caller; this function only generates
    the text.

    Declines quietly (returns "") for a pure-MT engine that can't reason
    about a whole episode's text (same supports_reference guard as
    check_consistency_llm/flag_uncertain_lines above), when there's
    nothing translated yet to summarize, or when the call itself fails --
    a missing/unreachable summary engine must never block or fail the
    translation run that just finished."""
    if not getattr(engine, "supports_reference", False):
        return ""
    translated = [ln for ln in lines if (ln.en or "").strip()]
    if not translated:
        return ""
    prompt = build_episode_summary_prompt(translated, character_names)
    try:
        text = call_llm_json(engine, prompt, max_tokens=EPISODE_SUMMARY_MAX_TOKENS, fallback=None, usage_cb=usage_cb)
        if text is None:
            return ""
    except Exception as e:
        import applog
        applog.get_logger().warning(f"episode summary generation failed: {redact_secrets(str(e))}")
        return ""
    data = extract_first_json_value(text, expect=dict)
    if isinstance(data, dict) and isinstance(data.get("summary"), str):
        return data["summary"].strip()
    return ""


def generate_topic_chapters(lines, engine, duration: float, usage_cb=None) -> list:
    """One LLM call over the whole timed transcript; [] for an engine that cannot follow a
    prompt, no text, or a failed or unreadable reply (the caller says why)."""
    from . import topic_chapters
    if not getattr(engine, "supports_reference", False) or not any(
            (ln.en or ln.zh or "").strip() for ln in lines):
        return []
    try:
        text = call_llm_json(engine, topic_chapters.build_prompt(lines, duration),
                             max_tokens=topic_chapters.TOPIC_CHAPTERS_MAX_TOKENS, fallback=None,
                             usage_cb=usage_cb)
    except Exception as e:
        import applog
        applog.get_logger().warning(f"topic chapter generation failed: {redact_secrets(str(e))}")
        return []
    return topic_chapters.parse_reply(text or "", duration)


# One pre-read must fit a single request; a very long episode is cut here
# rather than refused, and the brief is cut to what a prompt can carry in every batch.
EPISODE_BRIEF_SOURCE_CHARS = 24000
EPISODE_BRIEF_MAX_CHARS = 1500
# At most this many glossary names, and this much of the series note (its newest end), go into the pre-read.
EPISODE_BRIEF_MAX_NAMES = 40
EPISODE_BRIEF_NOTE_CHARS = 1200


def _episode_brief_source(rows: list) -> str:
    """The episode's text for the pre-read: all of it, or windows spread across it when it is
    over the cap, so a name first said in the last third still reaches the brief."""
    from glossary.glossary_extract import _sample_across_text
    text = "\n".join(rows)
    return "\n[...]\n".join(_sample_across_text(text, EPISODE_BRIEF_SOURCE_CHARS))


def _episode_brief_names(source: str, glossary_terms) -> list:
    """(source, English) for the series' name terms the episode holds."""
    from .glossary_check import NAME_CATEGORIES
    named = [t for t in glossary_terms or []
             if t.get("category") in NAME_CATEGORIES and (t.get("term_translation") or "").strip()]
    return [(t["term_original"], t["term_translation"].strip())
            for t in matching_glossary_terms(source, named)][:EPISODE_BRIEF_MAX_NAMES]


# Far above what a 1,500-character brief needs: a model that thinks first spends part of this before
# any visible text, and a cap sized for the brief alone left Sonnet 5.5 with an empty or cut-off reply.
EPISODE_BRIEF_MAX_TOKENS = 2000


def generate_episode_brief(lines, engine, drama_meta=None, character_names=None,
                           usage_cb=None, plain_stream_prompt: bool = False, glossary_terms=None) -> str:
    """One LLM call over a whole untranslated episode that returns a short brief
    for the batch translation calls to carry. Returns "" for an engine that
    cannot follow a prompt, an episode with no text, or an answer that is not the
    expected JSON: a missing brief must never stop the run. Errors from the call
    itself (cancel, memory refusal, timeout) propagate to the caller."""
    if not getattr(engine, "supports_reference", False) or getattr(engine, "client", True) is None:
        return ""
    names = character_names or {}
    rows = []
    for ln in lines:
        text = (ln.zh or "").strip()
        if text and not getattr(ln, "sfx", False):
            speaker = names.get(ln.speaker) if ln.speaker else None
            rows.append(f"[{speaker}] {text}" if speaker else text)
    source = _episode_brief_source(rows)
    if not source:
        return ""
    fixed_names = _episode_brief_names("\n".join(rows), glossary_terms)
    reference = ((drama_meta or {}).get("site_captions") or "").strip()
    if reference:
        source += ("\n\n[Reference only, not part of the episode: the video site's own captions, which "
                   "may be machine-made and wrong. Use them only to settle how names and terms are "
                   "spelled.]\n" + page_data_block("site_captions", scrub_url_credentials(
                       reference.replace("[", "(").replace("]", ")"))))
    language = (drama_meta or {}).get("source_language") or "zh"
    # The stream brief leaves names out on purpose (measured that way), so it gets neither list.
    earlier = ((drama_meta or {}).get("series_note") or "")[-EPISODE_BRIEF_NOTE_CHARS:]
    prompt = (stream_recipe.build_brief_prompt(source, language) if plain_stream_prompt
              else build_episode_brief_prompt(source, language, fixed_names, earlier))
    text = call_llm_json(engine, prompt, max_tokens=EPISODE_BRIEF_MAX_TOKENS, fallback=None, usage_cb=usage_cb)
    if not text:
        return ""
    data = extract_first_json_value(text, expect=dict)
    brief = data.get("brief") if isinstance(data, dict) else None
    if not isinstance(brief, str):
        # Without this a reply cut off mid-string left no brief and no trace of why.
        import applog
        applog.get_logger().warning("Episode brief reply had no usable JSON brief (%d characters, it may have "
                                    "been cut off).", len(text))
        return ""
    return brief.strip()[:EPISODE_BRIEF_MAX_CHARS]


def flag_uncertain_lines(lines, engine, batch_size: int = 30, progress_cb=None, usage_cb=None,
                         cancel_check=None, source_language=None, stats=None):
    """
    Reviews already-translated lines and flags the ones worth a second
    look -- the review-queue idea: instead of scanning a whole multi-hour
    transcript line by line, review just the handful the model itself
    wasn't confident about. Doesn't touch the translation itself, just
    annotates .flag/.flag_note on the Line objects it's given (mutated in
    place, same convention as translate_lines_with_engine).

    Only meaningful with an LLM-capable engine; pure-MT engines (NLLB)
    can't reason about their own confidence and are left
    untouched -- every line's .flag stays whatever it already was.
    cancel_check: called before each batch; it may raise to stop the
    run between batches (a batch already sent still finishes).
    stats, if given, gets unparsable_entries / failed_batches / total_batches.
    """
    if stats is not None:
        stats.update(unparsable_entries=0, failed_batches=0, total_batches=0)
    if not getattr(engine, "supports_reference", False):
        return lines
    translated = flaggable_lines(lines)
    if not translated:
        return lines

    n_batches = (len(translated) + batch_size - 1) // batch_size
    failed_batches = 0
    unparsable = 0

    for bi, start in enumerate(range(0, len(translated), batch_size)):
        if cancel_check:
            cancel_check()
        batch = translated[start:start + batch_size]
        prompt = build_flag_prompt(batch, source_language=source_language)
        try:
            text = call_llm_json(engine, prompt, max_tokens=2000, fallback="[]",
                                  usage_cb=usage_cb, expect="json_array")
        except TranslateRunStopped:
            break
        except Exception:
            text = "[]"  # a check failing shouldn't block anything -- just skip that batch
            failed_batches += 1

        if progress_cb:
            progress_cb((bi + 1) / n_batches)

        flagged, bad = parse_flag_entries(parse_json_array(text, 0))
        unparsable += bad
        for ln in batch:
            f = flagged.get(ln.idx)
            if f is None:
                continue
            reason = f.get("reason") if f.get("reason") in FLAG_REASONS else "uncertain_translation"
            ln.flag = reason
            ln.flag_note = f.get("note", "")
    if stats is not None:
        stats.update(unparsable_entries=unparsable, failed_batches=failed_batches,
                     total_batches=n_batches)
    if failed_batches:
        # Those batches were not checked, which is not the same as "no issues".
        import applog
        applog.get_logger().warning(
            "flag check failed for %d of %d batches; their lines were not checked",
            failed_batches, n_batches)
    return lines


# Defined in the modules below; re-exported so `engine_backends.llm_tasks.<name>` keeps working.
from .llm_feature_prompts import (  # noqa: E402,F401
    smart_segment_lines, build_consistency_prompt, build_episode_summary_prompt,
    build_episode_brief_prompt,
    matching_glossary_terms, build_flag_prompt, flaggable_lines)

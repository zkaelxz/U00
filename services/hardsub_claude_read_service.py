"""The money side of the paid "Claude read" of burned-in captions: the engine, the spending limits and the estimate. UI-free."""
import collections
import functools
import math
import threading

import db
import media_inspect
import paid_limits
from engine_backends import engine_registry, paid_calls, pricing
from lib.errors import (DependencyUnavailableError, ForbiddenError, InvalidInputError, MissingKeyError,
                        UnsupportedOperationError)
from services import auth_service, settings_service, translate_run_service, translate_service

OPERATION = "hardsub_claude_read"
# Per frame, on the high side: the estimate is shown as the most a run costs.
_PROMPT_TOKENS_PER_FRAME = 65
_OUTPUT_TOKENS_PER_FRAME = 200

CAP_NOTE = "The read stopped at your monthly spending cap (${cap:.2f}). Raise it in Settings to read the rest."
MEMBER_LIMIT_NOTE = "The read stopped at your own monthly spending limit."


def _claude_read():
    # Needs OpenCV, which an install without the OCR extras lacks; the API must still start.
    try:
        from image_ocr import claude_read
    except ImportError:
        raise DependencyUnavailableError(
            "Reading captions needs OpenCV, which isn't installed. Open Diagnostics to install it.") from None
    return claude_read


def _engine():
    key = translate_service.resolve_api_key("claude")
    if key is None:
        raise MissingKeyError("claude")
    return engine_registry.get_engine("claude", key)


# Shared by every gate, so two reads at once see what the other may still cost.
_lock = threading.Lock()
_held = collections.defaultdict(float)


class _Gate:
    """Checks the monthly cap (and a member's own limit) before each request and logs what it used.
    Requests run side by side, so what one may still cost is held until its usage row is written."""

    def __init__(self, engine, drama_id: int):
        self._engine = engine
        self._log = paid_calls.usage_logger(drama_id, "claude", engine, OPERATION)
        # Read now: a run started by an upload's job has no starter of its own, so later this
        # would name the PC owner and skip the member's limit.
        self._user_id = db.current_spender()
        self._job_id = f"transcribe_{drama_id}"

    def reserve(self, input_tokens: int, output_tokens: int) -> tuple:
        worst = pricing.estimate_cost_for_engine(self._engine, input_tokens, output_tokens)
        user_id = self._user_id
        with _lock:
            monthly = translate_run_service.month_cap_usd()
            if monthly and db.get_month_spend() + sum(_held.values()) + worst > monthly:
                return None, CAP_NOTE.format(cap=monthly)
            limit = paid_limits.paid_limit_usd(user_id)
            if user_id is not None and limit is not None and db.get_user_month_spend(user_id) + _held[user_id] + worst > limit:
                return None, MEMBER_LIMIT_NOTE
            _held[user_id] += worst
        return worst, None

    def settle(self, hold: float, tokens) -> None:
        try:
            if tokens is not None:
                with db.spending_for(self._user_id, self._job_id):
                    self._log(*tokens)
        finally:
            with _lock:
                _held[self._user_id] -= hold


def reader_for_run(drama_id: int):
    """The read(frames, language, interval, ...) a run uses. Raises before the job starts for a missing
    key or package, when the cap or the member's limit is already used up, or for a member without
    paid engines."""
    claude_read = _claude_read()
    engine = _engine()
    translate_run_service.refuse_when_cap_spent("claude", False, engine.model)
    user_id = db.current_spender()
    auth_service.refuse_if_paid_limit_reached(user_id)
    # The routes check too, but the title's mode can be changed between their check and this start.
    if user_id is not None and auth_service.PAID_PERMISSION not in auth_service.working_permissions(user_id):
        raise ForbiddenError("Reading captions with Claude needs permission to use paid engines.")
    return functools.partial(claude_read.read, engine=engine, gate=_Gate(engine, drama_id))


def estimate(drama_id: int, video_path, interval: float) -> dict:
    """The most a read can cost: every sampled frame sent. Only frames where the on-screen text changed
    are, so a run usually costs much less."""
    claude_read = _claude_read()
    if video_path is None:
        raise InvalidInputError("This title has no video to read yet.")
    seconds = media_inspect.duration_seconds(video_path)
    if seconds is None:
        raise UnsupportedOperationError("The video's length couldn't be read, so there is no estimate.")
    engine = _engine()
    frames = math.ceil(seconds / interval)
    cost = pricing.estimate_cost_for_engine(
        engine, frames * (claude_read.FRAME_INPUT_TOKENS + _PROMPT_TOKENS_PER_FRAME),
        frames * _OUTPUT_TOKENS_PER_FRAME)
    monthly = settings_service.get_monthly_cap_usd()
    left = max(monthly - db.get_month_spend(), 0.0) if monthly else None
    user_id = db.current_spender()
    limit = paid_limits.paid_limit_usd(user_id)
    if user_id is not None and limit is not None:
        own = max(limit - db.get_user_month_spend(user_id), 0.0)
        left = own if left is None else min(left, own)
    return {"model": engine.model, "frames_at_most": frames, "estimated_usd": round(cost, 4),
            "cap_left_usd": None if left is None else round(left, 4),
            "fits_cap": left is None or cost <= left}

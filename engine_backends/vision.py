"""
engine_backends/vision.py -- one request that sends a picture to an engine and
returns the text written in it (Quick translate's "Read from a screenshot").

Each provider takes the image in its own shape, so this is separate from
call_llm_json, whose messages are text only. DeepSeek's chat API takes no
images and is refused here rather than sent a request it would ignore.
"""
import base64
import logging
import threading
import time
from collections import Counter

from .gemini import GeminiEngine, gemini_reply
from .llm_tasks import _bounded
from .local import OLLAMA_NUM_CTX_STEPS, OllamaEngine, _ollama_chat, strip_ollama_thinking
from .openai_compat import OpenAIEngine
from .shared import (ContentModerationBlocked, LLMTaskTimeout, TranslationCancelled, call_with_backoff,
                     post_json)
from .temperature import ollama_sampling
from .thinking import ollama_chat_with_think

log = logging.getLogger(__name__)

VISION_ENGINES = ("claude", "gemini", "openai", "ollama")

# A subtitle or two; a longer reply means the model is describing the picture.
MAX_REPLY_TOKENS = 600
# OpenAI's reasoning tokens count inside max_completion_tokens, so a reasoning
# model needs room beyond the visible reply or it answers with nothing.
OPENAI_MAX_COMPLETION_TOKENS = 1500

_LANGUAGE_NAMES = {"zh": "Chinese", "ja": "Japanese", "ko": "Korean"}

# "Do not translate" is the point: the owner wants the raw characters to check
# them, and a model asked to be helpful otherwise answers in English.
_PROMPT = (
    "This picture is a screenshot of a video frame or a page. Copy out the {language}text "
    "written in it, exactly as it appears, character by character. Subtitles burned into the "
    "video are the text to copy. One subtitle per line. Do not translate, explain, romanize or "
    "add anything. If there is no readable text, reply with nothing at all.")


def build_prompt(language: str = "") -> str:
    name = _LANGUAGE_NAMES.get(language)
    return _PROMPT.format(language=f"{name} " if name else "")


def read_image_text(engine, image: bytes, mime: str, language: str = "", on_done=None) -> tuple:
    """(text, {"input_tokens", "output_tokens"}) for the text in `image`.
    Raises RuntimeError for an engine that takes no images; provider errors
    propagate for the caller to turn into a plain message.

    on_done(usage) runs on the request's own thread when the provider call
    ends, with zero counts when it failed. The deadline can abandon a request
    that is still running and billed, so the caller logs from here rather than
    after this function returns."""
    return ask_about_image(engine, build_prompt(language), image, mime, on_done=on_done)


class PicturesNotSupported(RuntimeError):
    """The engine has no way to take a picture, found before any request was sent."""


# Reference pictures that may go with one picture request. Every provider takes more (Claude 20
# before it limits their size, Gemini and OpenAI over a thousand), so this bounds what each page
# costs again and how thinly the model spreads its attention.
MAX_REFERENCES = 8
# Input tokens one reference picture (comic.cast_pictures.MAX_SIDE a side) can cost at most: about
# 200 at Claude and 260 at OpenAI, while Gemini 3 and Gemma may count 1,120 for any picture.
_REFERENCE_TOKENS = {"gemini": 1120, "ollama": 1120}
_REFERENCE_TOKENS_OTHERS = 400
# A model that refuses a page with reference pictures and answers it without them may read only one
# picture a request, or may have refused just these. This many refusals before it ever took any mean
# the first, and asking it again on every page would only waste the time.
_REFUSALS_THAT_TELL = 3
# By (engine, model), for as long as the app runs.
_took_references: set = set()
_reference_refusals: Counter = Counter()


def _model_key(engine) -> tuple:
    return getattr(engine, "name", None), getattr(engine, "model", None)


def refuses_references(engine) -> bool:
    """Whether this model has shown that it reads no reference pictures beside a page."""
    key = _model_key(engine)
    return key not in _took_references and _reference_refusals[key] >= _REFUSALS_THAT_TELL


def reference_limit(engine) -> int:
    """How many reference pictures this engine may be sent beside a page; 0 when it takes none."""
    reads = getattr(engine, "name", None) in VISION_ENGINES
    return MAX_REFERENCES if reads and not refuses_references(engine) else 0


def reference_tokens(engine) -> int:
    return _REFERENCE_TOKENS.get(getattr(engine, "name", None) or "", _REFERENCE_TOKENS_OTHERS)


def _refused_outright(exc: BaseException | None) -> bool:
    # A 500 that names images counts: a server running the model itself may break on them
    # rather than refuse them.
    status = _status(exc)
    return status in (400, 413, 422) or (status == 500 and "image" in str(exc).lower())


def may_refuse_references(exc: BaseException) -> bool:
    """Whether a failed request could be about the reference pictures (too many, too big, or one
    the provider blocks), so it is worth one more try without them. A refused key or a rate limit
    would fail the same way again."""
    return isinstance(exc, ContentModerationBlocked) or _refused_outright(exc)


def note_references_taken(engine) -> None:
    _took_references.add(_model_key(engine))


def note_references_refused(engine, failure: BaseException | None) -> None:
    """Records that a page was answered only without its reference pictures. `failure` is how the
    request with them ended; None when a reply came but held no answer."""
    if _refused_outright(failure):
        _reference_refusals[_model_key(engine)] += 1
    why = f"{type(failure).__name__} {_status(failure) or ''}".strip() if failure else "no answer"
    log.warning("%s answered a page only without its reference pictures (%s)",
                getattr(engine, "model", None) or getattr(engine, "name", None), why)


def ask_about_image(engine, prompt: str, image: bytes, mime: str,
                    max_tokens: int = MAX_REPLY_TOKENS, on_done=None, references=()) -> tuple:
    """(text, usage) for one request that sends `prompt` with `image`. The
    caller sets max_tokens: a page translation needs far more than a subtitle
    read. `references` is [(bytes, mime)] sent before `image`, every picture then
    numbered from 1 with `image` last, which is how the prompt can name them. Raises and
    calls on_done exactly as read_image_text does."""
    data = base64.b64encode(image).decode("ascii")
    earlier = [(base64.b64encode(ref).decode("ascii"), ref_mime) for ref, ref_mime in references]
    name = getattr(engine, "name", type(engine).__name__)
    if name not in VISION_ENGINES:
        raise PicturesNotSupported(f"{name} can't read pictures.")

    def run():
        usage, sent = {}, True
        try:
            text, usage = _dispatch(engine, prompt, data, mime, max_tokens, earlier)
            return text, usage
        except PicturesNotSupported:
            sent = False  # refused before any request: nothing was billed
            raise
        finally:
            if sent and on_done is not None:
                on_done(usage)

    return _bounded(run, engine)


# Input tokens a picture can cost at most, for a request that failed before the
# provider said what it billed.
FAILED_READ_IMAGE_TOKENS = 1600


def _may_have_been_billed(exc: BaseException) -> bool:
    """False for a failure that cannot have cost anything: refused before sending, or
    answered with a 4xx (bad key, bad request, rate limit)."""
    if isinstance(exc, (PicturesNotSupported, TypeError)):
        return False
    status = _status(exc)
    return not (isinstance(status, int) and 400 <= status < 500)


def _status(exc: BaseException | None):
    return getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)


def ask_about_image_logged(engine, prompt: str, image: bytes, mime: str, usage_cb=None,
                           max_tokens: int = MAX_REPLY_TOKENS, references=()) -> tuple:
    """ask_about_image that reports usage to usage_cb(input, output) exactly once: the real
    tokens when the request ends, or a worst case for a failure that may have been billed
    (a timeout, a 5xx, a dropped connection) because the caller's fallback pays again. One
    abandoned at its deadline is reported at once; its own late result is then ignored."""
    from .pricing import estimate_text_tokens
    lock = threading.Lock()
    reported = []

    def report(usage: dict) -> None:
        with lock:
            if reported or usage_cb is None:
                return
            reported.append(True)
        usage_cb(usage.get("input_tokens", 0) or 0, usage.get("output_tokens", 0) or 0)

    def worst_case() -> dict:
        return {"input_tokens": int(estimate_text_tokens(prompt)) + FAILED_READ_IMAGE_TOKENS
                + len(references) * reference_tokens(engine),
                "output_tokens": max_tokens}

    try:
        text, usage = ask_about_image(engine, prompt, image, mime, max_tokens=max_tokens,
                                      on_done=lambda u: u and report(u), references=references)
    except (LLMTaskTimeout, TranslationCancelled):
        report(worst_case())
        raise
    except BaseException as exc:
        if _may_have_been_billed(exc):
            report(worst_case())
        raise
    report(usage or {})
    return text, usage


def _dispatch(engine, prompt: str, data: str, mime: str, max_tokens: int, references=()) -> tuple:
    client = getattr(engine, "client", None)
    if client is not None and hasattr(client, "messages"):
        return _claude(engine, client, prompt, data, mime, max_tokens, references)
    if isinstance(engine, GeminiEngine):
        return _gemini(engine, prompt, data, mime, max_tokens, references)
    if isinstance(engine, OpenAIEngine):
        return _openai(engine, prompt, data, mime, max_tokens, references)
    if isinstance(engine, OllamaEngine):
        return _ollama(engine, prompt, data, max_tokens, references)
    raise PicturesNotSupported(f"{getattr(engine, 'name', type(engine).__name__)} can't read pictures.")


def _picture_parts(references, data: str, mime: str, text_part, image_part) -> list:
    """The picture parts of a message: `data` alone, or every reference picture and then `data`,
    each after its number so the prompt's "Image 2" can't be taken for another one."""
    if not references:
        return [image_part(data, mime)]
    parts = []
    for number, (picture, picture_mime) in enumerate([*references, (data, mime)], 1):
        parts += [text_part(f"Image {number}:"), image_part(picture, picture_mime)]
    return parts


def _claude(engine, client, prompt, data, mime, max_tokens, references=()):
    def text_part(text):
        return {"type": "text", "text": text}

    pictures = _picture_parts(references, data, mime, text_part, lambda d, m: {
        "type": "image", "source": {"type": "base64", "media_type": m, "data": d}})
    resp = call_with_backoff(lambda: client.messages.create(
        model=engine.model, max_tokens=max_tokens,
        messages=[{"role": "user", "content": [*pictures, text_part(prompt)]}]))
    usage = getattr(resp, "usage", None)
    return ("".join(b.text for b in resp.content if b.type == "text").strip(),
            {"input_tokens": getattr(usage, "input_tokens", 0) or 0,
             "output_tokens": getattr(usage, "output_tokens", 0) or 0})


def _gemini(engine, prompt, data, mime, max_tokens, references=()):
    def text_part(text):
        return {"text": text}

    pictures = _picture_parts(references, data, mime, text_part,
                              lambda d, m: {"inlineData": {"mimeType": m, "data": d}})
    body = {"contents": [{"parts": [*pictures, text_part(prompt)]}],
            "generationConfig": {"maxOutputTokens": max_tokens}}
    reply, usage = call_with_backoff(lambda: engine.generate(body, post=post_json))
    counts = {"input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"]}
    text, _finish_reason = gemini_reply(reply)
    return text, counts


def _openai(engine, prompt, data, mime, max_tokens, references=()):
    def text_part(text):
        return {"type": "text", "text": text}

    pictures = _picture_parts(references, data, mime, text_part, lambda d, m: {
        "type": "image_url", "image_url": {"url": f"data:{m};base64,{d}"}})
    counted = {}
    text = call_with_backoff(lambda: engine.chat(
        [{"role": "user", "content": [text_part(prompt), *pictures]}],
        usage_cb=lambda i, o, *_: counted.update(input_tokens=i, output_tokens=o),
        extra={"max_completion_tokens": max_tokens + OPENAI_MAX_COMPLETION_TOKENS - MAX_REPLY_TOKENS,
               "reasoning_effort": "low"}))
    return str(text), {"input_tokens": counted.get("input_tokens", 0),
                       "output_tokens": counted.get("output_tokens", 0)}


def _ollama(engine, prompt, data, max_tokens, references=()):
    # The chat message has no place for a caption: Ollama puts its pictures before the text in
    # this order, and the prompt says which number is whom.
    images = [picture for picture, _mime in references] + [data]
    # A page with its answer can fill the smallest window, so the references need room of their own.
    needed = OLLAMA_NUM_CTX_STEPS[0] + len(references) * reference_tokens(engine) if references else 4096
    payload = {"model": engine.model, "stream": False,
               "messages": [{"role": "user", "content": prompt, "images": images}],
               "options": {"num_ctx": engine.num_ctx_for(needed), "num_predict": max_tokens,
                           **ollama_sampling()}}
    started = time.monotonic()
    reply = ollama_chat_with_think(_ollama_chat, engine.base_url, payload)
    _log_ollama_timing(engine.model, time.monotonic() - started, reply)
    return (strip_ollama_thinking((reply.get("message") or {}).get("content") or "").strip(),
            {"input_tokens": reply.get("prompt_eval_count") or 0,
             "output_tokens": reply.get("eval_count") or 0})


def _log_ollama_timing(model: str, wall: float, reply: dict) -> None:
    # The page log has one number for the hosted call; Ollama's own durations
    # split it into upload/queue (wall minus total), reading the picture and
    # prompt, and writing, which says which part a speed change has to cut.
    def seconds(key):
        value = reply.get(key)
        return f"{value / 1e9:.2f}s" if isinstance(value, (int, float)) else "?"
    import applog
    applog.get_logger().info(
        "Picture call %s: wall %.2fs, server total %s, load %s, read %s (%s tokens), "
        "write %s (%s tokens)", model, wall, seconds("total_duration"),
        seconds("load_duration"), seconds("prompt_eval_duration"),
        reply.get("prompt_eval_count", "?"), seconds("eval_duration"), reply.get("eval_count", "?"))

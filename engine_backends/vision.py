"""
engine_backends/vision.py -- one request that sends a picture to an engine and
returns the text written in it (Quick translate's "Read from a screenshot").

Each provider takes the image in its own shape, so this is separate from
call_llm_json, whose messages are text only. DeepSeek's chat API takes no
images and is refused here rather than sent a request it would ignore.
"""
import base64
import threading
import time

from .gemini import GeminiEngine, gemini_reply
from .llm_tasks import _bounded
from .local import OllamaEngine, _ollama_chat, strip_ollama_thinking
from .openai_compat import OpenAIEngine
from .shared import LLMTaskTimeout, TranslationCancelled, call_with_backoff, post_json
from .temperature import ollama_sampling
from .thinking import ollama_chat_with_think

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


def ask_about_image(engine, prompt: str, image: bytes, mime: str,
                    max_tokens: int = MAX_REPLY_TOKENS, on_done=None) -> tuple:
    """(text, usage) for one request that sends `prompt` with `image`. The
    caller sets max_tokens: a page translation needs far more than a subtitle
    read. Raises and calls on_done exactly as read_image_text does."""
    data = base64.b64encode(image).decode("ascii")
    name = getattr(engine, "name", type(engine).__name__)
    if name not in VISION_ENGINES:
        raise PicturesNotSupported(f"{name} can't read pictures.")

    def run():
        usage, sent = {}, True
        try:
            text, usage = _dispatch(engine, prompt, data, mime, max_tokens)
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
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    return not (isinstance(status, int) and 400 <= status < 500)


def ask_about_image_logged(engine, prompt: str, image: bytes, mime: str, usage_cb=None,
                           max_tokens: int = MAX_REPLY_TOKENS) -> tuple:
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
        return {"input_tokens": int(estimate_text_tokens(prompt)) + FAILED_READ_IMAGE_TOKENS,
                "output_tokens": max_tokens}

    try:
        text, usage = ask_about_image(engine, prompt, image, mime, max_tokens=max_tokens,
                                      on_done=lambda u: u and report(u))
    except (LLMTaskTimeout, TranslationCancelled):
        report(worst_case())
        raise
    except BaseException as exc:
        if _may_have_been_billed(exc):
            report(worst_case())
        raise
    report(usage or {})
    return text, usage


def _dispatch(engine, prompt: str, data: str, mime: str, max_tokens: int) -> tuple:
    client = getattr(engine, "client", None)
    if client is not None and hasattr(client, "messages"):
        return _claude(engine, client, prompt, data, mime, max_tokens)
    if isinstance(engine, GeminiEngine):
        return _gemini(engine, prompt, data, mime, max_tokens)
    if isinstance(engine, OpenAIEngine):
        return _openai(engine, prompt, data, mime, max_tokens)
    if isinstance(engine, OllamaEngine):
        return _ollama(engine, prompt, data, max_tokens)
    raise PicturesNotSupported(f"{getattr(engine, 'name', type(engine).__name__)} can't read pictures.")


def _claude(engine, client, prompt, data, mime, max_tokens):
    resp = call_with_backoff(lambda: client.messages.create(
        model=engine.model, max_tokens=max_tokens,
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}},
            {"type": "text", "text": prompt}]}]))
    usage = getattr(resp, "usage", None)
    return ("".join(b.text for b in resp.content if b.type == "text").strip(),
            {"input_tokens": getattr(usage, "input_tokens", 0) or 0,
             "output_tokens": getattr(usage, "output_tokens", 0) or 0})


def _gemini(engine, prompt, data, mime, max_tokens):
    body = {"contents": [{"parts": [{"inlineData": {"mimeType": mime, "data": data}},
                                    {"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_tokens}}
    reply, usage = call_with_backoff(lambda: engine.generate(body, post=post_json))
    counts = {"input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"]}
    text, _finish_reason = gemini_reply(reply)
    return text, counts


def _openai(engine, prompt, data, mime, max_tokens):
    counted = {}
    text = call_with_backoff(lambda: engine.chat(
        [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}]}],
        usage_cb=lambda i, o, *_: counted.update(input_tokens=i, output_tokens=o),
        extra={"max_completion_tokens": max_tokens + OPENAI_MAX_COMPLETION_TOKENS - MAX_REPLY_TOKENS,
               "reasoning_effort": "low"}))
    return str(text), {"input_tokens": counted.get("input_tokens", 0),
                       "output_tokens": counted.get("output_tokens", 0)}


def _ollama(engine, prompt, data, max_tokens):
    payload = {"model": engine.model, "stream": False,
               "messages": [{"role": "user", "content": prompt, "images": [data]}],
               "options": {"num_ctx": engine.num_ctx_for(4096), "num_predict": max_tokens,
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

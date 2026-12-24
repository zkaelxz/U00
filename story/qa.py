"""
qa.py -- in-app Q&A grounded in a drama's own transcript+translation.
Ask things like "who is Character X to Character Y at this point?" or
"did I translate this consistently?" without leaving the app. Useful
for proofing continuity and catching context you might have missed --
not a general chatbot, it only knows what's in the lines you give it.
"""

from engine_backends.shared import ContentModerationBlocked, call_with_backoff, claude_usage, post_json
from engine_backends.local import chat_target, OllamaEngine, estimate_ollama_num_ctx, ollama_usage
from engine_backends.gemini import GeminiEngine, gemini_reply
from engine_backends.openai_compat import OpenAIEngine
from engine_backends.prompts import page_data_block
from sources.ai_extract import prompt_safe

EMPTY_ANSWER = "The engine sent back an empty answer."


# dispatch_chat returns this as if it were the answer; a caller that must not show it as one compares against it.
UNSUPPORTED_ENGINE_REPLY = "This engine doesn't support free-form Q&A -- use Claude, DeepSeek, or Ollama."
UNSUPPORTED_CHAT_REPLY = "This engine doesn't support chat-style Q&A."


# Lines of a title one question reads, from the start: the whole of a long title in every
# question would cost too much.
ASK_MAX_LINES = 300


def ask_about_drama(question: str, lines, drama_meta: dict, engine, max_lines: int = ASK_MAX_LINES,
                     chat_history=None, usage_cb=None):
    """
    lines: the drama's Line objects (zh + en) to use as grounding context.
    Capped at max_lines to keep the prompt a reasonable size -- for a
    very long drama, pass just the current Reader page's lines plus a
    summary, rather than the whole thing.
    chat_history: optional list of {"role": "user"|"assistant", "content": str}
    for a multi-turn conversation; each call is still stateless on the
    engine side, so history is replayed as context every time.
    """
    context_lines = lines[:max_lines]
    transcript = "\n".join(
        f"[{ln.idx}] ({ln.speaker or '?'}) {ln.zh} -> {ln.en}" for ln in context_lines
    )
    meta_bits = ", ".join(f"{k}: {v}" for k, v in drama_meta.items()
                          if k in ("title_en", "title_zh", "author", "summary") and v)

    system_prompt = (
        "You answer questions about a specific drama/novel using ONLY the transcript "
        "provided below -- don't invent plot details that aren't there, and say so "
        "plainly if the transcript doesn't cover something asked about. Line numbers "
        "in brackets refer to the transcript so the person can find the line themselves.\n\n"
        + ("Drama info:\n" + page_data_block("drama_info", prompt_safe(meta_bits)) + "\n\n"
           if meta_bits else "")
        + f"Transcript (Chinese -> English), lines 0-{len(context_lines)-1}"
        + (f" of {len(lines)} total -- ask about a later part if it's not in this range"
           if len(lines) > max_lines else "")
        + f":\n\n{transcript}"
    )

    messages = list(chat_history or [])
    messages.append({"role": "user", "content": question})

    return dispatch_chat(system_prompt, messages, engine, usage_cb=usage_cb)


def dispatch_chat(system_prompt: str, messages: list, engine, max_tokens: int = 1000,
                  usage_cb=None) -> str:
    """Shared multi-engine chat dispatch: Claude/OpenAI-shaped/Gemini/Ollama
    request handling (auth shape, free-tier throttling, Ollama's num_ctx
    estimate); only the system_prompt/grounding differs per caller.
    usage_cb(usage dict in the app's shape) is called once per reply that
    reported tokens, before an empty or refused reply is raised: it was billed."""
    report = usage_cb or (lambda _usage: None)
    if not getattr(engine, "supports_reference", False):
        return UNSUPPORTED_ENGINE_REPLY

    client = getattr(engine, "client", None)
    if client is not None and hasattr(client, "messages"):
        resp = call_with_backoff(lambda: client.messages.create(
            model=engine.model, max_tokens=max_tokens, system=system_prompt, messages=messages,
        ))
        report(claude_usage(getattr(resp, "usage", None)))
        if getattr(resp, "stop_reason", None) == "refusal":
            raise ContentModerationBlocked("claude", "refusal")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise RuntimeError(EMPTY_ANSWER)
        return text
    if client is not None:
        full_messages = [{"role": "system", "content": system_prompt}] + messages
        resp = call_with_backoff(lambda: client.chat.completions.create(
            model=engine.model, messages=full_messages,
        ))
        usage = getattr(resp, "usage", None)
        report({"input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                "output_tokens": getattr(usage, "completion_tokens", 0) or 0})
        content = resp.choices[0].message.content if resp.choices else None
        if not content:
            raise RuntimeError(EMPTY_ANSWER)
        return content.strip()
    if isinstance(engine, GeminiEngine):
        # Gemini has no .client (its translate_batch calls the REST endpoint
        # directly) -- same request shape, folding the running chat history
        # into one prompt since generateContent's own multi-turn "contents"
        # format isn't worth the extra plumbing for this one caller.
        history_text = "\n\n".join(
            f"{'You' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in messages)
        data, usage = call_with_backoff(lambda: engine.generate(
            engine.prompt_body(history_text, system_prompt)))
        report(usage)
        text, _finish_reason = gemini_reply(data)
        if not text:
            raise RuntimeError(EMPTY_ANSWER)
        return text
    if isinstance(engine, OpenAIEngine):
        full_messages = [{"role": "system", "content": system_prompt}] + messages
        return call_with_backoff(lambda: engine.chat(
            full_messages, usage_cb=lambda inp, out: report(
                {"input_tokens": inp, "output_tokens": out})))
    if isinstance(engine, OllamaEngine):
        # Same reasoning as Gemini above: no .client, so it fell through
        # to the generic decline message and Q&A silently didn't work
        # with Ollama at all.
        history_text = "\n\n".join(
            f"{'You' if m['role'] == 'user' else 'Assistant'}: {m['content']}" for m in messages)
        url, headers, model = chat_target(engine.base_url, engine.model)
        data, _ = call_with_backoff(lambda: post_json(url, {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": history_text},
            ],
            "stream": False,
            "options": {"num_ctx": estimate_ollama_num_ctx(system_prompt, history_text)},
        }, timeout=300, headers=headers,
            label="Your Ollama account (your own key)" if headers else "Ollama"))
        report(ollama_usage(data))
        content = (data.get("message") or {}).get("content")
        if not content:
            raise RuntimeError(EMPTY_ANSWER)
        return content.strip()
    return UNSUPPORTED_CHAT_REPLY

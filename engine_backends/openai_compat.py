"""DeepSeek, OpenAI and OpenAI-compatible engines (OpenAI-style chat APIs)."""

import json
import re

from lib import http
from lib.errors import InvalidInputError, MissingKeyError

from . import compatible_server
from .pricing import OPENAI_CHAT_URL, OPENAI_MODELS, openai_model_or_default, openai_listed_extra_models
from .prompts import build_batch_user_message, build_stable_system_text
from .local import _THINK_OPEN_RE, strip_ollama_thinking
from .temperature import temperature_of
from .thinking import deepseek_extra_body, openai_reasoning_params
from .shared import (
    ContentModerationBlocked,
    SDK_REQUEST_TIMEOUT,
    TruncatedReply,
    _add_usage,
    _empty_usage,
    make_openai_client,
    post_json,
    provider_error,
    request_checked_translations,
    request_translations_with_retry,
)

# An error reply is a short JSON object; only its message is kept.
ERROR_BODY_MAX_BYTES = 64 * 1024
MODEL_NOT_OFFERED = "That model isn't offered for this engine."


# ---------------------------------------------------------------------------
# DeepSeek (OpenAI-compatible chat API) -- cheap, strong on Chinese
# ---------------------------------------------------------------------------

class DeepSeekEngine:
    name = "deepseek"
    supports_reference = True

    def __init__(self, api_key: str, model: str = "deepseek-flash"):
        self.client = make_openai_client(api_key, base_url="https://api.deepseek.com")
        self.model = model
        self.last_usage = _empty_usage()

    def translate_batch(self, zh_lines, context: dict):
        system_text = build_stable_system_text(context)
        self.last_usage = _empty_usage()

        def call_model(numbered):
            resp = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_text},
                    {"role": "user", "content": build_batch_user_message(context, numbered)},
                ],
                **deepseek_extra_body(context),
                **({"temperature": t} if (t := temperature_of(context, "deepseek")) is not None else {}),
            )
            usage = getattr(resp, "usage", None)
            if usage:
                # DeepSeek reports its automatic prefix-cache hits as
                # prompt_cache_hit_tokens; the OpenAI-standard field is
                # prompt_tokens_details.cached_tokens. Either way it's a
                # subset of prompt_tokens.
                details = getattr(usage, "prompt_tokens_details", None)
                cached = (getattr(usage, "prompt_cache_hit_tokens", None)
                          or getattr(details, "cached_tokens", None) or 0)
                _add_usage(self.last_usage, {
                    "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                    "output_tokens": getattr(usage, "completion_tokens", 0) or 0,
                    "cache_read_tokens": cached or 0})
            if not resp.choices:
                raise ContentModerationBlocked("deepseek", "no choices returned")
            choice = resp.choices[0]
            message = choice.message
            finish_reason = getattr(choice, "finish_reason", None)
            # The OpenAI-compatible refusal shape -- content is
            # None/empty and a separate `refusal` field explains why,
            # rather than the requested translation. A real, documented
            # signal, not a guess; guards the bare .content.strip() this
            # replaced, which crashed with a raw AttributeError on this
            # exact shape (None has no .strip()).
            refusal = getattr(message, "refusal", None)
            if not message.content and refusal:
                raise ContentModerationBlocked("deepseek", refusal)
            # Reasoning arrives in a separate `reasoning_content` field that is
            # never read; the strip covers a gateway that inlines it as <think>.
            if not message.content and finish_reason == "content_filter":
                raise ContentModerationBlocked("deepseek", "content_filter")
            text = strip_ollama_thinking(message.content or "")
            return TruncatedReply(text) if finish_reason == "length" else text

        return request_translations_with_retry(zh_lines, context.get("speaker_labels"), call_model,
                                                engine_name="deepseek",
                                                line_languages=context.get("line_languages"),
                                                sentence_groups=context.get("sentence_groups"))


# ---------------------------------------------------------------------------
# OpenAI -- Chat Completions REST call through lib.http, key in an Authorization header
# ---------------------------------------------------------------------------

class OpenAIEngine:
    """OpenAI's Chat Completions endpoint called through lib.http (no SDK, so
    no extra dependency). It has no `.client` on purpose: call_llm_json and
    qa._dispatch_chat reach it through chat()."""
    name = "openai"
    supports_reference = True

    def __init__(self, api_key: str, model: str = "gpt-6-luna", url: str = OPENAI_CHAT_URL):
        # OpenAI accepts models (o-series, gpt-4) priced well above anything in
        # PRICING_PER_MILLION_TOKENS; a client-chosen name that reached here would
        # be costed too low (or at $0) and slip past the spending caps. Only the
        # built-in list and GPT-6+ models OpenAI itself listed are taken.
        model = openai_model_or_default(model)
        if model not in OPENAI_MODELS and model not in openai_listed_extra_models():
            raise InvalidInputError(MODEL_NOT_OFFERED)
        self.api_key = api_key
        self.model = model
        self.url = url
        self.last_usage = _empty_usage()

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def build_request_body(self, messages: list) -> dict:
        return {"model": self.model, "messages": messages}

    def _request(self, payload: dict) -> dict:
        data, _ = post_json(self.url, payload, timeout=SDK_REQUEST_TIMEOUT,
                            headers=self._headers(), label="OpenAI",
                            error_detail_bytes=ERROR_BODY_MAX_BYTES)
        return data

    def chat(self, messages: list, usage_cb=None, extra: dict | None = None) -> str:
        """One Chat Completions call: the reply text. Raises
        ContentModerationBlocked on a refusal or a content_filter stop, and
        requests.HTTPError (message already redacted, response kept so rate
        limits are still recognised) on an HTTP error."""
        data = self._request({**self.build_request_body(messages), **(extra or {})})
        usage = data.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        parsed = {"input_tokens": usage.get("prompt_tokens") or 0,
                  "output_tokens": usage.get("completion_tokens") or 0,
                  "cache_read_tokens": cached}
        _add_usage(self.last_usage, parsed)
        if usage_cb:
            usage_cb(parsed["input_tokens"], parsed["output_tokens"])
        choices = data.get("choices") or []
        if not choices:
            raise ContentModerationBlocked(self.name, "no choices returned")
        message = choices[0].get("message") or {}
        content = message.get("content") or ""
        if not content and message.get("refusal"):
            raise ContentModerationBlocked(self.name, message["refusal"])
        if not content and choices[0].get("finish_reason") == "content_filter":
            raise ContentModerationBlocked(self.name, "content_filter")
        text = content.strip()
        return TruncatedReply(text) if choices[0].get("finish_reason") == "length" else text

    def translate_batch(self, zh_lines, context: dict):
        system_text = build_stable_system_text(context)
        self.last_usage = _empty_usage()

        def call_model(numbered):
            return self.chat([
                {"role": "system", "content": system_text},
                {"role": "user", "content": build_batch_user_message(context, numbered)},
            ], extra=openai_reasoning_params(self.model, context))

        return request_translations_with_retry(zh_lines, context.get("speaker_labels"), call_model,
                                                engine_name=self.name,
                                                line_languages=context.get("line_languages"),
                                                sentence_groups=context.get("sentence_groups"))


# ---------------------------------------------------------------------------
# OpenAI-compatible -- the same API on a server the PC owner picked
# ---------------------------------------------------------------------------

def _tokens(value) -> int:
    return value if isinstance(value, int) and value > 0 else 0


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


# Everything up to the last closing tag. The opening one can be missing: a chat template that
# writes it into the prompt leaves only the closing one in the reply.
_THOUGHTS_RE = re.compile(r"\A.*</(?:think|thinking|reasoning)>", re.DOTALL | re.IGNORECASE)


def _reply_text(content) -> str:
    if isinstance(content, list):  # parts, with a reasoning model's thoughts among them
        content = "".join(str(p.get("text") or "") for p in content
                          if isinstance(p, dict) and p.get("type") == "text")
    if not isinstance(content, str):
        return ""
    # An opening tag left now starts thoughts that were cut off. strip_ollama_thinking looks for the
    # end of each one, which would hold up the whole app on a reply that repeats the tag.
    return strip_ollama_thinking(_THINK_OPEN_RE.sub("", _THOUGHTS_RE.sub("", content)))


def _in_openai_shape(data, sent_headers: dict) -> dict:
    """A compatible server's reply as OpenAIEngine.chat reads it, or the error it stands for."""
    reply = _object(data)
    choices = reply.get("choices")
    choice = _object(choices[0]) if isinstance(choices, list) and choices else {}
    error = reply.get("error") or choice.get("error")
    if error:
        # OpenRouter answers 200 and reports a failure of the model behind it in the body.
        code = _object(error).get("code")
        status = code if isinstance(code, int) and 400 <= code < 600 else 502
        body = json.dumps({"error": error}).encode()[:ERROR_BODY_MAX_BYTES]
        raise provider_error(http.Response(status, {}, body, ""), compatible_server.LABEL, sent_headers)
    if not isinstance(choices, list):
        raise ValueError("no choices")
    message, usage = _object(choice.get("message")), _object(reply.get("usage"))
    refusal = message.get("refusal")
    if refusal:  # kept with every line it was given for, so it is cleaned like an error
        refusal = compatible_server.quoted(str(refusal), sent_headers) or "refused"
    return {"usage": {k: _tokens(usage.get(k)) for k in ("prompt_tokens", "completion_tokens")},
            "choices": [{"message": {"content": _reply_text(message.get("content")),
                                     "refusal": refusal},
                         "finish_reason": choice.get("finish_reason")}] if choices else []}


class OpenAICompatibleEngine(OpenAIEngine):
    """Any server with OpenAI's Chat Completions API, at the address saved in Settings."""
    name = compatible_server.NAME

    def __init__(self, api_key: str | None = None, model: str | None = None):
        # api_key is not used: saved_server reads the key together with its address.
        server, saved_model = compatible_server.saved_server(), compatible_server.saved_model()
        if server is None or saved_model is None:
            raise MissingKeyError(self.name)
        # Baihe knows none of this server's prices, so nobody but the PC owner picks its model.
        if model not in (None, saved_model):
            raise InvalidInputError(MODEL_NOT_OFFERED)
        self.server = server
        self.model = saved_model
        self.last_usage = _empty_usage()
        self.last_rejected = {}

    def translate_batch(self, zh_lines, context: dict):
        self.last_usage = _empty_usage()
        system_text = build_stable_system_text(context)

        def call_model(numbered_lines, _ids):
            return self.chat([
                {"role": "system", "content": system_text},
                {"role": "user", "content": build_batch_user_message(context, numbered_lines)},
            ])

        return request_checked_translations(self, zh_lines, context, call_model)

    def _request(self, payload: dict) -> dict:
        def send():
            data, _ = post_json(f"{self.server.address}/chat/completions", payload,
                                timeout=compatible_server.CHAT_TIMEOUT, headers=self.server.headers,
                                label=compatible_server.LABEL, error_detail_bytes=ERROR_BODY_MAX_BYTES,
                                **self.server.request_rules)
            return _in_openai_shape(data, self.server.headers)
        return compatible_server.reach(self.server, send)

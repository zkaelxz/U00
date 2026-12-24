"""The OpenAI-compatible server saved in Settings: its address, key and model, and the model list it offers."""

import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

import env_reader
import stored_settings
from lib import http, settings_schema, url_guard
from lib.errors import InvalidInputError

from .local import is_ollama_cloud_model, scrub_error_text
from .shared import SDK_REQUEST_TIMEOUT, ProviderRedirected, provider_error

NAME = "openai_compatible"
LABEL = "The OpenAI-compatible server"

_URL_ENV = settings_schema.BY_KEY["openai_compatible_url"].store_key
_KEY_ENV = settings_schema.BY_KEY[NAME].store_key
_MODEL_PATTERN = settings_schema.BY_KEY["openai_compatible_model"].pattern or ""

UNREACHABLE = f"{LABEL} did not answer. Check that it is running and that its address in Settings is right."
REDIRECTED = f"{LABEL} answered with a redirect, which is not followed. Check its address in Settings: it may need https://."
LEADS_HOME = f"{LABEL}'s name leads to your home network. In Settings, use its IP address instead of the name."
NOT_COMPATIBLE = f"{LABEL} did not answer in OpenAI's format. Check its address in Settings: most end in /v1."
_HINTS = {401: "Check its key in Settings.",
          404: "Check its address (most end in /v1) and its model in Settings."}

# (connect, read): a server that is switched off is noticed in seconds, while a slow local
# model gets as long to answer as any other engine.
CHAT_TIMEOUT = (10, SDK_REQUEST_TIMEOUT)
MODEL_LIST_TIMEOUT = 15
# OpenRouter's list describes hundreds of models at length.
MODEL_LIST_MAX_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True)
class Server:
    address: str
    key: str = field(repr=False)
    at_home: bool

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    @property
    def request_rules(self) -> dict:
        """How lib.http may reach this server. A public name is checked and pinned on every
        request, so it can't come to mean a machine on the home network. A home address
        has no name DNS could change. A proxy would look the name up itself, and could not
        reach the home network."""
        return {"guard": None if self.at_home else http.check_public, "trust_env": False}


def saved_server(env_path: str | None = None) -> Optional[Server]:
    """The saved address with its key, from one read of .env: a key looked up on its own could
    end up with the address that replaced the one it was saved for. None without a usable address."""
    env = env_reader.read_env_file(env_path)
    address, key = (env.get(name) or os.environ.get(name) or "" for name in (_URL_ENV, _KEY_ENV))
    try:
        return Server(address.rstrip("/"), key, url_guard.is_home_server(address))
    except url_guard.UnsafeURLError:
        return None


def saved_model() -> Optional[str]:
    return str(stored_settings.read("openai_compatible_model") or "") or None


def is_set_up(env_path: str | None = None) -> bool:
    """Whether the engine can run. The key is optional: many local servers have none."""
    return saved_server(env_path) is not None and saved_model() is not None


def runs_free(env_path: str | None = None) -> bool:
    """Whether the saved server bills nobody: one on this PC or the home network does not,
    unless it is Ollama passing a hosted model on to Ollama's own paid service."""
    server = saved_server(env_path)
    return server is not None and server.at_home and not is_ollama_cloud_model(saved_model())


def explained(error):
    """A provider_error with what to check. A member can see a job's error, so the server's
    address and file paths come out of its text."""
    import requests
    text = scrub_error_text(str(error))
    hint = _HINTS.get(error.response.status_code)
    return requests.HTTPError(f"{text}{'' if text.endswith('.') else '.'} {hint}" if hint else text,
                              response=error.response)


def reach(send):
    """send(), one lib.http or post_json call to the server, with each way it can fail put in
    words the PC owner can act on."""
    import requests
    try:
        return send()
    except requests.HTTPError as exc:
        raise explained(exc) from None
    except InvalidInputError:
        raise InvalidInputError(LEADS_HOME) from None
    except ProviderRedirected:
        raise ProviderRedirected(REDIRECTED) from None
    except http.FetchError:
        raise http.FetchError(UNREACHABLE) from None
    except ValueError:  # the reply is not JSON
        raise http.FetchError(NOT_COMPATIBLE) from None


def list_models(server: Server) -> tuple[list, int]:
    """(the models the server lists, how many of them have a name Baihe can't use)."""
    def ask():
        resp = http.get(f"{server.address}/models", timeout=MODEL_LIST_TIMEOUT, deadline=2 * MODEL_LIST_TIMEOUT,
                        max_bytes=MODEL_LIST_MAX_BYTES, headers=server.headers, allow_redirects=False,
                        max_error_bytes=64 * 1024, **server.request_rules)
        if resp.status >= 400:
            raise provider_error(resp, LABEL, server.headers)
        if resp.status >= 300:
            raise ProviderRedirected(REDIRECTED)
        return json.loads(resp.body)

    data = reach(ask)
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise http.FetchError(NOT_COMPATIBLE)
    names = list(dict.fromkeys(r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)))
    usable = [n for n in names if re.fullmatch(_MODEL_PATTERN, n)]
    return usable, len(names) - len(usable)

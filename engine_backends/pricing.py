"""Model lists, per-million-token prices and cost estimation."""

import datetime
import importlib
import json
import re


# Rough per-million-token pricing in USD, for cost estimation only --
# these change over time and vary by exact model tier, so treat this as
# an approximation, not a bill. Update if pricing changes materially.
# USD per million tokens. Verified against provider pricing pages in
# July 2026. Providers reprice frequently -- treat these as estimates for
# the dashboard, not as a billing source of truth, and re-check before
# budgeting a large batch.
# Selectable Claude models, current as of this writing. Anthropic updates
# this lineup periodically -- if a model here stops working, check
# https://docs.claude.com for the current list and update both this and
# PRICING_PER_MILLION_TOKENS below.
CLAUDE_MODELS = {
    "claude-sonnet-5-5": "Sonnet 5.5 -- balanced quality and cost (recommended default)",
    "claude-opus-5-5": "Opus 5.5 -- highest quality",
    # Kept selectable so a saved preset, title or promoted benchmark model that
    # names one of these still runs instead of being refused as "not offered".
    "claude-sonnet-5": "Sonnet 5 -- previous generation",
    "claude-opus-4-8": "Opus 4.8 -- previous generation, costs more than Opus 5.5",
    "claude-sonnet-4-6": "Sonnet 4.6 -- previous generation",
}

# Selectable Gemini models. Google's naming/lineup changes at least as
# often as Anthropic's -- if a model here starts 404ing, check
# https://ai.google.dev/gemini-api/docs/models for the current list and
# update both this and PRICING_PER_MILLION_TOKENS below. Verified against
# ai.google.dev/gemini-api/docs/pricing in September 2026.
GEMINI_MODELS = {
    "gemini-flash-lite-latest": "Flash-Lite -- cheapest, recommended default for bulk subtitle translation",
    "gemini-flash-latest": "Flash -- stronger nuance than Flash-Lite, still inexpensive",
    "gemini-pro-latest": "Pro -- highest quality, most expensive",
    # Opt-in only, never the default: confirmed as a stable model id and
    # priced at ai.google.dev in September 2026, but there's no CJK-specific
    # quality benchmark for it yet, so no quality claim is made here.
    "gemini-3.1-flash-lite": "3.1 Flash-Lite -- cheaper, lighter tier (no quality claim yet)",
    # Opt-in only: in one small zh->en test it came closest to Sonnet on idioms and
    # tone, but it thinks before answering, so it costs more and is slower.
    "gemini-3.8-flash": "3.8 Flash -- close to Sonnet on idioms and tone in a small test; slower, costs more (thinks first)",
}

# OpenAI's Chat Completions endpoint, the one place its address is set.
OPENAI_CHAT_URL = "https://api.openai.com/v1/chat/completions"

# Selectable OpenAI models. The default is the first-listed (cheapest) tier;
# the lineup changes often, so check platform.openai.com/docs/models if a run
# starts failing, and update this and PRICING_PER_MILLION_TOKENS together.
OPENAI_MODELS = {
    "gpt-6-luna": "GPT-6 Luna -- cheapest, high-volume (recommended default)",
    "gpt-6.1-terra": "GPT-6.1 Terra -- better tone, names and context",
    "gpt-6.1-sol": "GPT-6.1 Sol -- top tier for hard lines, most expensive",
}

# GPT-5 ids a saved preset or title may still name. OpenAI is retiring them
# (gpt-5-mini is deprecated), so they run as the default model instead of
# failing the run; see openai_model_or_default.
OPENAI_RETIRED_MODELS = ("gpt-5-mini", "gpt-5-nano", "gpt-5")


def openai_model_or_default(model):
    return next(iter(OPENAI_MODELS)) if model in OPENAI_RETIRED_MODELS else model


# Newer OpenAI models the provider itself lists (the manual model check in
# services/model_registry_service) can be used without an edit here. Only the
# GPT-6-and-later chat models: older ids (gpt-4, o-series) cost far more than
# any rate estimate_cost could fall back to, and the others are not Chat
# Completions models. Newer releases can also cost more than gpt-6.1-sol,
# so an unpriced one is costed at OPENAI_EXTRA_MODEL_CEILING instead.
PROVIDER_CHECK_CACHE_KEY = "model_registry_provider_check"
# Above the dearest OpenAI list price seen (an astra tier: 10 in, 50 out) so a newer model the
# provider lists cannot be counted under the monthly cap.
OPENAI_EXTRA_MODEL_CEILING = {"input": 12.0, "output": 60.0}
_OPENAI_EXTRA_RE = re.compile(r"gpt-(?:[6-9]|[1-9][0-9])[a-z0-9._-]{0,60}")
_OPENAI_EXCLUDED_WORDS = re.compile(
    r"(?:^|[-.])(?:pro|codex|realtime|search|research|instruct|audio|image|tts|"
    r"transcribe|embedding|moderation|diarize)(?:[-.]|$)")


def is_openai_extra_model(model) -> bool:
    return (isinstance(model, str) and bool(_OPENAI_EXTRA_RE.fullmatch(model))
            and not _OPENAI_EXCLUDED_WORDS.search(model))


def openai_listed_extra_models() -> list:
    """GPT-5+ chat models OpenAI listed in the last manual check that the app
    does not list itself; [] when no check has succeeded. Reads the cached
    answer only, never the network."""
    try:
        import db
        raw = db.get_app_setting(PROVIDER_CHECK_CACHE_KEY)
        data = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(data, dict):
            return []
        provider = (data.get("engines") or {}).get("openai") or {}
        models = provider.get("models") if provider.get("ok") else []
        if not isinstance(models, list):
            return []
        return [m for m in dict.fromkeys(models)
                if is_openai_extra_model(m) and m not in OPENAI_MODELS]
    except Exception:
        return []


PRICING_PER_MILLION_TOKENS = {
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0},
    "claude-sonnet-5": {"input": 2.0, "output": 10.0},
    "claude-haiku-4-5-20251001": {"input": 1.0, "output": 5.0},
    "claude-opus-4-8": {"input": 5.0, "output": 25.0},
    # Anthropic's pricing page, October 2026. 5-minute cache writes are 125% of
    # input, as CACHE_WRITE_PRICE_FACTOR encodes. Cache reads on these two are
    # 5% of input, so CACHE_READ_PRICE_FACTOR's 10% over-estimates them.
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0},
    "claude-fable-5-1": {"input": 10.0, "output": 50.0},
    # Haiku 5.5 bills prompts over HAIKU_5_5_LONG_PROMPT_TOKENS at a higher
    # rate; see _long_prompt_rates.
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    # Corrected against api-docs.deepseek.com/quick_start/pricing's
    # raw page source (checked directly, not a summarized fetch) -- these
    # previous flat figures didn't match DeepSeek's real pricing structure
    # at all, which splits every price by peak/off-peak (peak: 01:00-04:00
    # and 06:00-10:00 UTC, Mon-Fri, excluding Chinese holidays; off-peak is
    # exactly half) and separately by cache hit/miss. Priced here at PEAK,
    # CACHE-MISS rates -- the most expensive real case -- since this is a
    # single flat estimate with no time-of-day or cache-hit awareness of
    # its own; same "never undercut a spending cap" direction as
    # CACHE_READ_PRICE_FACTOR below. A DeepSeek Bulk job (schedule_offpeak_
    # translation) always actually runs off-peak, so its real cost will
    # typically come in under this estimate -- a safe direction to be
    # wrong in, never the reverse. Real cache-hit input price is far
    # cheaper than this (Flash: $0.006 peak / $0.003 off-peak per 1M vs.
    # the $0.3/$0.15 cache-miss prices below; Pro: $0.044/$0.022 vs.
    # $1.32/$0.66) -- CACHE_READ_PRICE_FACTOR's flat 10% already
    # over-estimates that case too, conservatively.
    "deepseek-flash": {"input": 0.3, "output": 1.2},
    # Still accepted by DeepSeek and billed as deepseek-flash; presets and usage rows may carry it.
    "deepseek-v4-flash": {"input": 0.3, "output": 1.2},
    "deepseek-v4-pro": {"input": 1.32, "output": 3.96},
    # Legacy aliases, retired July 2026 -- kept so old usage_log rows still
    # cost out instead of silently reporting $0.
    "deepseek-chat": {"input": 0.28, "output": 0.42},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
    "gemini-flash-lite-latest": {"input": 0.30, "output": 2.50},
    "gemini-flash-latest": {"input": 0.75, "output": 3.75},
    "gemini-pro-latest": {"input": 2.0, "output": 12.0},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50},
    # Pinned ids: the research lookup uses both; 3.8 Flash is also offered for translation.
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75},
    # OpenAI standard-tier list prices, read from developers.openai.com/api/docs/pricing
    # on 2026-11-11.
    "gpt-6-luna": {"input": 0.10, "output": 0.50},
    "gpt-6.1-terra": {"input": 1.00, "output": 5.00},
    "gpt-6.1-sol": {"input": 2.00, "output": 10.00},
    # Ollama cloud list prices (ollama.com/pricing, 2026-11-09); free use ended, so
    # these tags are billed per token and must count toward the spend caps.
    "gemma4:31b-cloud": {"input": 0.14, "output": 0.40},
    # No longer offered in the picker, but a saved setting, model override or job
    # record can still name it; unpriced it would run on Ollama's cloud at $0 and
    # slip past the spend caps.
    "gemma4:cloud": {"input": 0.14, "output": 0.40},
}


# Cache reads are billed at a fraction of the input price: 10% on Claude,
# less than that on Gemini and DeepSeek. One conservative figure for all
# of them -- a spending cap should never be undercut by an estimate that
# came out cheaper than the real bill.
CACHE_READ_PRICE_FACTOR = 0.1
# Models whose cache reads are billed below that 10%, so a cap is not tripped
# by an estimate twice the real bill.
CACHE_READ_PRICE_FACTOR_BY_MODEL = {
    "claude-sonnet-5-5": 0.05,
    "claude-opus-5-5": 0.05,
    "claude-fable-5-1": 0.025,
}
# Claude charges 25% extra on the tokens it writes to the cache.
CACHE_WRITE_PRICE_FACTOR = 1.25


# Providers announce price changes ahead of time; a rate listed here replaces
# the one in PRICING_PER_MILLION_TOKENS from its date on, so the estimate
# changes on the day the bill does without a release.
SCHEDULED_PRICE_CHANGES = {
    # Google's pricing page, checked on PRICES_VERIFIED_ON.
    "gemini-flash-latest": [(datetime.date(2027, 1, 1), {"input": 1.50, "output": 7.50})],
    "gemini-3.8-flash": [(datetime.date(2027, 1, 1), {"input": 1.50, "output": 7.50})],
}

# Date the tables above were last compared with the providers' pricing pages;
# tests/test_engine_costs.py fails once it is old, as the reminder to
# re-check them (there is no automatic refresh).
PRICES_VERIFIED_ON = datetime.date(2026, 11, 2)

HAIKU_5_5_LONG_PROMPT_TOKENS = 100_000
HAIKU_5_5_LONG_PROMPT_RATES = {"input": 0.50, "output": 2.50}


# Set by services/pricing_pack_service: returns a checked content-pack overlay of the tables above
# ({"prices", "cache_read_factor_by_model", "scheduled", "haiku_long_rates"}, already merged over the
# shipped ones) or None. Kept as a callback because this module sits below services.
_overlay_source = None


def set_overlay_source(source) -> None:
    global _overlay_source
    _overlay_source = source


_overlay_load_tried = False


def _load_overlay_source() -> None:
    """Any process that estimates a cost (job workers, bulk, tools) loads the pack service itself, so no
    process depends on the API routers having been imported. importlib, not an import statement: this
    module sits below services, which the layer contract forbids it to import."""
    global _overlay_load_tried
    _overlay_load_tried = True
    try:
        importlib.import_module("services.pricing_pack_service")
    except Exception:  # noqa: BLE001 - without it the shipped prices stay in force
        pass


def _tables() -> dict:
    if _overlay_source is None and not _overlay_load_tried:
        _load_overlay_source()
    try:
        overlay = _overlay_source() if _overlay_source else None
    except Exception:  # noqa: BLE001 - a pack problem must leave the shipped prices in force
        overlay = None
    return overlay or {"prices": PRICING_PER_MILLION_TOKENS,
                       "cache_read_factor_by_model": CACHE_READ_PRICE_FACTOR_BY_MODEL,
                       "scheduled": SCHEDULED_PRICE_CHANGES,
                       "haiku_long_rates": HAIKU_5_5_LONG_PROMPT_RATES}


# Engines whose server sets its own price: a model name that matches a row above says
# nothing about what it costs there, so their calls are logged with tokens and no cost.
UNPRICED_ENGINES = frozenset({"openai_compatible"})


def is_priced(model) -> bool:
    return model in _tables()["prices"]


def _current_rates(model: str, input_tokens: int):
    tables = _tables()
    rates = tables["prices"].get(model)
    today = datetime.datetime.now(datetime.timezone.utc).date()
    for effective, new_rates in sorted(tables["scheduled"].get(model, ()), key=lambda c: c[0]):
        if today >= effective:
            rates = new_rates
    if model == "claude-haiku-5-5" and input_tokens > HAIKU_5_5_LONG_PROMPT_TOKENS:
        rates = tables["haiku_long_rates"]
    return rates


# Provider families whose unpriced models fall back to that family's highest
# known rates (see estimate_cost).
_PRICED_FAMILY_PREFIXES = ("claude-", "gemini-", "deepseek-", "gpt-")


# Tier words per provider, most specific first ("flash-lite" before "flash").
_FAMILY_TIERS = {
    "claude-": ("sonnet", "opus", "haiku"),
    "gemini-": ("flash-lite", "flash", "pro"),
}


def _model_tier(prefix: str, model: str):
    for tier in _FAMILY_TIERS.get(prefix, ()):
        if re.search(rf"(?:^|[-.]){tier}(?:[-.]|$)", model):
            return tier
    return None


def _is_ollama_cloud_tag(model: str) -> bool:
    # Same test as engine_backends.local.is_ollama_cloud_model; not imported
    # because local pulls in the engine stack this module sits below.
    return model.lower().endswith(("-cloud", ":cloud"))


def _highest_family_rates(model: str, prices=None):
    prices = PRICING_PER_MILLION_TOKENS if prices is None else prices
    if is_openai_extra_model(model):
        return dict(OPENAI_EXTRA_MODEL_CEILING)
    prefix = next((p for p in _PRICED_FAMILY_PREFIXES if model.startswith(p)), None)
    family = [(m, r) for m, r in prices.items() if prefix and m.startswith(prefix)]
    if not prefix and _is_ollama_cloud_tag(model):
        # A hosted Ollama tag has no family prefix, so without this it cost $0
        # and ran past the spend caps.
        family = [(m, r) for m, r in prices.items() if _is_ollama_cloud_tag(m)]
    # A new Sonnet must not be costed at Opus rates (~7x too high, which
    # inflates the spend caps), so prefer priced models of the same tier and
    # only widen to the whole family when the id names no known tier.
    tier = _model_tier(prefix, model) if prefix else None
    same_tier = [r for m, r in family if tier and prefix and _model_tier(prefix, m) == tier]
    rates = same_tier or [r for _, r in family]
    if not rates:
        return None
    return {"input": max(r["input"] for r in rates), "output": max(r["output"] for r in rates)}


def estimate_cost(model: str, input_tokens: int, output_tokens: int,
                  cache_read_tokens: int = 0, cache_write_tokens: int = 0) -> float:
    """input_tokens is the whole prompt; cache_read_tokens/cache_write_tokens
    are the parts of it that were served from / written to a prompt cache."""
    rates = _current_rates(model, input_tokens)
    if not rates and isinstance(model, str):
        # A Claude/Gemini/DeepSeek/hosted Ollama model the app has no price for (one offered
        # from the provider's list): price it at that provider's highest known
        # rates so the cost cap still protects, rather than reporting $0.
        rates = _highest_family_rates(model, _tables()["prices"])
    if not rates:
        return 0.0
    uncached = max(0, input_tokens - cache_read_tokens - cache_write_tokens)
    read_factor = _tables()["cache_read_factor_by_model"].get(model, CACHE_READ_PRICE_FACTOR)
    effective_input = (uncached + cache_read_tokens * read_factor
                       + cache_write_tokens * CACHE_WRITE_PRICE_FACTOR)
    return (effective_input / 1_000_000 * rates["input"]) + (output_tokens / 1_000_000 * rates["output"])


def estimate_cost_for_engine(engine, input_tokens: int, output_tokens: int,
                             cache_read_tokens: int = 0, cache_write_tokens: int = 0) -> float:
    """Same as estimate_cost, but $0 for a Gemini engine running under its
    free tier -- PRICING_PER_MILLION_TOKENS prices the paid tier, which
    doesn't apply once free_tier is set on the engine instance -- and for an
    engine whose price is not known (UNPRICED_ENGINES)."""
    if getattr(engine, "free_tier", False) or getattr(engine, "name", None) in UNPRICED_ENGINES:
        return 0.0
    return estimate_cost(getattr(engine, "model", ""), input_tokens, output_tokens,
                         cache_read_tokens, cache_write_tokens)


# Models that bill hidden reasoning tokens as output. The Benchmark Lab's
# pre-run estimate ran 2-5x below the real spend on these, so the Lab (not
# a normal Translate estimate) scales their output tokens by this factor.
REASONING_OUTPUT_MULTIPLIER = 4
_REASONING_MODELS = frozenset({"deepseek-v4-pro", "deepseek-reasoner",
                               "gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol"})


def is_reasoning_model(model) -> bool:
    return isinstance(model, str) and (model in _REASONING_MODELS or is_openai_extra_model(model))


_CJK_CHAR = re.compile("[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")


def estimate_text_tokens(text: str) -> float:
    """Tokenizer-free input estimate: a token per CJK character, about 3.5
    characters per token for everything else. Dividing a CJK text by 3.5
    undercounts it several times over."""
    cjk = len(_CJK_CHAR.findall(text))
    return cjk + (len(text) - cjk) / 3.5


def estimate_translation_cost(engine, zh_lines: list, batch_size: int | None = None) -> float:
    """Rough pre-run estimate of a normal single-pass translation run with the
    bare instructions (estimate_run_tokens: the real reply size, and every batch
    re-sending the instructions when batch_size is given). Tokenizer-free, so an
    estimate, not a bill; a title's own glossary and style guide are not known here."""
    inp, out, _ = estimate_run_tokens(zh_lines, batch_size or len(zh_lines) or 1)
    return estimate_cost_for_engine(engine, inp, out)


def estimate_translation_tokens(zh_lines: list, batch_size: int | None = None) -> tuple:
    """(input, output) tokens for translating zh_lines in batches of
    batch_size (one request when omitted)."""
    from .prompts import build_stable_system_text
    chars = sum(len(z) for z in zh_lines)
    # Hosted tokenizers spend about a token per CJK character, so chars / 3.5
    # undercounts a CJK title's input several times over.
    source_tokens = sum(estimate_text_tokens(z) for z in zh_lines)
    batches = -(-len(zh_lines) // batch_size) if batch_size and zh_lines else 1
    # The bare instructions are measured; the 300 stands for the framing and
    # context lines around them. A style guide, glossary or novel excerpt is
    # not known here, so a run that sets them still costs more than this.
    per_batch_prompt = int(len(build_stable_system_text({})) / 3.5) + 300
    input_tokens = int(source_tokens) + batches * per_batch_prompt
    output_tokens = int(chars / 2.5)  # English translations tend to run a bit longer than CJK source
    return input_tokens, output_tokens


# A translate run's real output ran about 2.5x the reply text it saved (11 finished
# Sonnet 5.5 runs in the usage log: 2.2-3.2x, median 2.7): hidden reasoning, batch
# retries and the pronoun re-check all bill as output, and output costs 5x input.
RUN_OUTPUT_FACTOR = 2.5
# Per line: the JSON key and quotes around its translation in the reply.
REPLY_TOKENS_PER_LINE = 6
# Per line: its number in the request.
REQUEST_TOKENS_PER_LINE = 3


def estimate_run_tokens(zh_lines: list, batch_size: int, stable_text: str | None = None,
                        context_lines: tuple = (0, 0)) -> tuple:
    """(input, output, repeated) tokens for a translate run as it really sends
    it, which estimate_translation_tokens does not know about: the title's own
    prompt (stable_text: style guide, glossary, summary of the last episode; the
    bare instructions when omitted), the neighbouring lines each batch carries
    (context_lines = (lines before, lines after)) and the reply's extra output.
    `repeated` is the part of the input that is the same in every batch, which
    an engine with a prompt cache bills at a tenth after the first."""
    from .prompts import build_stable_system_text
    if not zh_lines:
        return 0, 0, 0
    source_tokens = sum(estimate_text_tokens(z) for z in zh_lines)
    batches = -(-len(zh_lines) // max(batch_size or len(zh_lines), 1))
    stable_tokens = int(estimate_text_tokens(
        stable_text if stable_text is not None else build_stable_system_text({})))
    per_line = source_tokens / len(zh_lines)
    before, after = context_lines
    # A preceding line is shown with its English, which runs about as long as the source.
    per_batch_context = int(per_line * (2 * before + after))
    input_tokens = (int(source_tokens) + REQUEST_TOKENS_PER_LINE * len(zh_lines)
                    + batches * (stable_tokens + 300 + per_batch_context))
    reply = source_tokens + REPLY_TOKENS_PER_LINE * len(zh_lines)
    return input_tokens, int(reply * RUN_OUTPUT_FACTOR), (batches - 1) * stable_tokens


def estimate_episode_brief_tokens(zh_lines: list) -> tuple:
    """(input, output) of the whole-episode pre-read, which llm_tasks.generate_episode_brief
    cuts at EPISODE_BRIEF_SOURCE_CHARS; its answer is capped at 700 tokens and a
    real one was 512."""
    from .llm_tasks import EPISODE_BRIEF_SOURCE_CHARS
    text = "\n".join(z for z in zh_lines)[:EPISODE_BRIEF_SOURCE_CHARS]
    return int(estimate_text_tokens(text)) + 300, 600


def estimate_episode_summary_tokens(zh_lines: list) -> tuple:
    """(input, output) of the once-per-episode summary written at the end of a run:
    the prompt plus the whole finished English (about a token per source character),
    and a few sentences back (a real one ran 90-140 tokens, the call allows 500)."""
    source_tokens = sum(estimate_text_tokens(z) for z in zh_lines)
    return int(source_tokens) + REPLY_TOKENS_PER_LINE * len(zh_lines) + 250, 200


def resolve_cost_cap(job_cap_usd=None, monthly_cap_usd=None, month_spend_usd: float = 0.0):
    """(cap, refusal) for a job about to start. cap is the tighter of the
    per-job cap and whatever is left of the monthly cap, or None when
    neither is set (0 or None both mean "no cap"). refusal is a plain
    message when the monthly cap is already used up -- don't start."""
    caps = []
    if job_cap_usd:
        caps.append(float(job_cap_usd))
    if monthly_cap_usd:
        remaining = float(monthly_cap_usd) - float(month_spend_usd or 0)
        if remaining <= 0:
            return None, (f"This month's spending cap (${float(monthly_cap_usd):.2f}) is already "
                          f"used up (${float(month_spend_usd):.2f} logged so far). Raise it in "
                          "Settings to keep going.")
        caps.append(remaining)
    return (min(caps) if caps else None), None

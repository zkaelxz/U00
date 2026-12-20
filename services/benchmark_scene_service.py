"""
services/benchmark_scene_service.py -- Benchmark Lab translation arms that translate the way a
title is translated: the cases of one title run as batches in order through the same pipeline a
title's Translate uses (batch size, context window, Reflect, style preset), optionally with a
series' glossary, learned style and character hints. An arm without `options` keeps the older
one-case-at-a-time run, so earlier results stay comparable. The run loop, scoring and
persistence stay in benchmark_lab_service.
"""

import math
import time

from translate import adaptive_style
import db
from engine_backends import engine_registry, llm_tasks, translate_pipeline
from engine_backends import pricing as engine_pricing
from translate import translation_guide as tguide
from translate import translation_memory
from core import SOURCE_LANGUAGES, Line
from engine_backends import paid_calls, pricing
from engine_backends.temperature import MAX_TEMPERATURE, MIN_TEMPERATURE, TEMPERATURE_ENGINES
from services import ownership_service, transcribe_options_service
from services.benchmark_case_service import redact
from lib.errors import InvalidInputError

DEFAULT_STYLE_PRESET = "audio_drama"
# What one episode-brief request costs besides the scene's own text: its instructions, and the most the reply carries.
BRIEF_PROMPT_TOKENS = 300
BRIEF_REPLY_TOKENS = 700
# The ranges a saved profile accepts (profile_service), so a swept winner can be saved as one.
_INT_RANGES = {"batch_size": (1, 200), "context_window": (0, 100), "context_window_ahead": (0, 100)}
# On/off switches of the title's Translate form, with the value a Lab arm had before they were options.
_SWITCHES = {"episode_brief": False, "female_pronouns": False, "genre_notes": True}
OPTION_KEYS = (*_INT_RANGES, "reflect", "style_preset", "series_id", "memory_examples", "temperature", *_SWITCHES)
OPTION_LABELS = {"batch_size": "Batch size", "context_window": "Context lines before",
                 "context_window_ahead": "Context lines after", "reflect": "Reflect",
                 "style_preset": "Style preset", "series_id": "Series",
                 "memory_examples": "Translation-memory examples", "temperature": "Temperature",
                 "episode_brief": "Read the whole episode first", "female_pronouns": "She/her for unclear pronouns",
                 "genre_notes": "Genre notes"}



def defaults(engine: str, model) -> dict:
    """What a title's Translate starts with for this engine and model."""
    base = engine_registry.default_translate_options(engine, model or engine_registry.effective_default_model(engine))
    return {**base, "reflect": False, "style_preset": DEFAULT_STYLE_PRESET, "series_id": None,
            "memory_examples": False, "temperature": None, **_SWITCHES}


def resolve_options(engine: str, model, raw) -> dict:
    """The complete option set of an arm: a value left out takes the app's default, anything
    unknown or out of range is refused."""
    if not isinstance(raw, dict):
        raise InvalidInputError("Translation options must be an object of setting: value.")
    if set(raw) & set(transcribe_options_service.lab_option_defaults()):
        raise InvalidInputError("Transcription options apply to transcription runs only.")
    unknown = set(raw) - set(OPTION_KEYS)
    if unknown:
        raise InvalidInputError("Unknown translation option: " + ", ".join(sorted(map(str, unknown))[:5]))
    options = defaults(engine, model)
    for key, value in raw.items():
        if value is None:
            continue
        if key in _INT_RANGES:
            low, high = _INT_RANGES[key]
            if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                raise InvalidInputError(f"{OPTION_LABELS[key]} must be a whole number from {low} to {high}.")
        elif key == "reflect":
            if not isinstance(value, bool):
                raise InvalidInputError("Reflect must be on or off.")
        elif key == "style_preset":
            if value not in tguide.STYLE_PRESETS:
                raise InvalidInputError("Unknown style preset.")
        elif key == "memory_examples" or key in _SWITCHES:
            if not isinstance(value, bool):
                raise InvalidInputError(f"{OPTION_LABELS[key]} must be on or off.")
        elif key == "temperature":
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or not MIN_TEMPERATURE <= value <= MAX_TEMPERATURE:
                raise InvalidInputError(f"Temperature must be a number from {MIN_TEMPERATURE:g} to {MAX_TEMPERATURE:g}.")
        elif isinstance(value, bool) or not isinstance(value, int) or not any(
                s["id"] == value for s in db.list_series()):
            raise InvalidInputError("That series doesn't exist.")
        options[key] = value
    if options["memory_examples"] and not options["series_id"]:
        raise InvalidInputError("Translation-memory examples come from a series: choose one.")
    if options["temperature"] is not None and engine not in TEMPERATURE_ENGINES:
        raise InvalidInputError("This engine doesn't take a temperature.")
    return options


def changes(engine: str, model, options: dict) -> dict:
    """What the arm changed from the defaults: what tells two arms of one model apart in a list."""
    base = defaults(engine, model)
    return {k: v for k, v in options.items() if v != base[k]}


def stored_options(options: dict) -> dict:
    """The options as a run records them. Memory examples, temperature and the switches are left out
    while at the value earlier runs had, so a run that sets none keeps the setup key it had before they
    existed and stays comparable with those earlier runs."""
    return {k: v for k, v in options.items()
            if not (k == "memory_examples" and v is False) and not (k == "temperature" and v is None)
            and not (k in _SWITCHES and v == _SWITCHES[k])}


def run_context(cfg: dict) -> dict:
    return {"translate_options": stored_options(cfg["options"]), "translate_scenes": True,
            "translate_changes": changes(cfg["engine"], cfg["model"], cfg["options"])}


def scenes(cases: list) -> list:
    """The cases grouped into scenes, each in its place order. A title is one scene per set and
    language (one scene is sent in one language, and two sets' copies of a line must not be each
    other's context); a case without a title is a scene of its own, so a hand-typed case is
    translated alone as before."""
    groups = {}
    for case in cases:
        title = (case.get("title") or "").strip()
        key = (case.get("set_name") or "", case.get("source_language") or "", title) if title else ("", case["id"])
        groups.setdefault(key, []).append(case)
    return [sorted(group, key=lambda c: (c.get("scene_order") is None, c.get("scene_order") or 0, c["id"]))
            for group in groups.values()]


def memory_examples(options: dict, scene: list) -> list:
    """The series' remembered translations closest to a scene's lines. A line of any Lab case is never
    offered as an example, so no case is shown its own answer."""
    entries = db.list_translation_memory(options["series_id"])
    cases = db.list_benchmark_cases()
    return translation_memory.example_matches(
        [c.get("source_text") or "" for c in scene], entries, [c.get("source_text") or "" for c in cases],
        exclude_translations=[c.get("reference_text") or "" for c in cases])


def style_context(options: dict, examples=None) -> tuple:
    """(glossary terms, style guidelines) for the arm. Only a chosen series adds its glossary,
    learned style and character hints: the Lab has no title to read them from. The run starts
    on the PC (a PC-only route), so the learned style is not held back as it is from members."""
    series_id = options["series_id"]
    glossary = db.list_effective_glossary_terms(series_id) if series_id else None
    notes = []
    if series_id:
        profile = db.get_style_profile(f"series:{series_id}")
        if profile:
            notes.append(adaptive_style.profile_to_prompt_block(profile.get("profile", {})))
        notes.append(tguide.build_character_gender_hints(db.list_series_characters(series_id), None, options["female_pronouns"]))
    guidelines = tguide.build_style_guidelines(
        options["style_preset"], glossary_terms=glossary, include_genre_notes=options["genre_notes"],
        default_female_pronouns=options["female_pronouns"], custom_notes="\n\n".join(n for n in notes if n), examples=examples)
    return glossary, guidelines


def estimate_cost(probe, options: dict, cases: list) -> float:
    """Pre-run cost of one arm: the plain estimate per scene, plus the context lines and the style
    block every batch re-sends, three times over for Reflect."""
    base_guidelines = style_context(options)[1]
    total = briefs = 0.0
    for scene in scenes(cases):
        guidelines = style_context(options, memory_examples(options, scene))[1] \
            if options["memory_examples"] else base_guidelines
        lines = [c.get("source_text") or "" for c in scene]
        batches = math.ceil(len(lines) / options["batch_size"])
        average = sum(engine_pricing.estimate_text_tokens(z) for z in lines) / len(lines)
        tokens_in, tokens_out = pricing.estimate_translation_tokens(lines, options["batch_size"])
        if not engine_pricing.is_reasoning_model(probe.model):
            tokens_out = engine_pricing.estimate_run_tokens(lines, options["batch_size"])[1]
        context = batches * (options["context_window"] + options["context_window_ahead"]) * average
        tokens_in += int(context + batches * engine_pricing.estimate_text_tokens(guidelines))
        if engine_pricing.is_reasoning_model(probe.model):
            tokens_out *= engine_pricing.REASONING_OUTPUT_MULTIPLIER
        total += engine_pricing.estimate_cost_for_engine(probe, tokens_in, tokens_out)
        if options["episode_brief"]:
            # The pre-read sends the scene's text once and gets a brief of at most 700 tokens back;
            # Reflect repeats the batches, not the pre-read.
            briefs += engine_pricing.estimate_cost_for_engine(
                probe, int(average * len(lines)) + BRIEF_PROMPT_TOKENS, BRIEF_REPLY_TOKENS)
    return total * (3 if options["reflect"] else 1) + briefs


def is_reasoning_arm(cfg: dict) -> bool:
    return engine_pricing.is_reasoning_model(cfg["model"] or engine_registry.effective_default_model(cfg["engine"]))


def estimate_per_case_cost(probe, cases: list) -> float:
    """One call per case, so the fixed instructions overhead is paid per case."""
    reasoning = engine_pricing.is_reasoning_model(probe.model)
    total = 0.0
    for case in cases:
        lines = [case.get("source_text") or ""]
        tokens_in, tokens_out = pricing.estimate_translation_tokens(lines)
        tokens_out = (tokens_out * engine_pricing.REASONING_OUTPUT_MULTIPLIER if reasoning
                      else engine_pricing.estimate_run_tokens(lines, 1)[1])
        total += engine_pricing.estimate_cost_for_engine(probe, tokens_in, tokens_out)
    return total


class SceneRunner:
    """Translates a run's cases scene by scene, the first time a case of the scene is asked for,
    and hands each case its own result in the shape the run loop expects."""

    def __init__(self, engine, cfg: dict, cases: list, is_cancelled, api_key=None):
        self.engine, self.cfg, self.is_cancelled, self.api_key = engine, cfg, is_cancelled, api_key
        self.scene_of = {c["id"]: scene for scene in scenes(cases) for c in scene}
        self.results = {}
        # Real spend of every scene translated so far: a scene is paid for when it is translated, not
        # when its cases are consumed, so the run's cap has to be measured against this.
        self.total = 0.0
        self.glossary, self.guidelines = style_context(cfg["options"])

    def result(self, case: dict, remaining_usd=None) -> dict:
        """remaining_usd: what the run may still spend, None for no cap; the scene stops after the
        batch that reaches it."""
        if case["id"] not in self.results:
            self.results.update(self._translate(self.scene_of[case["id"]], remaining_usd))
        return self.results.pop(case["id"])

    def _brief(self, lines: list, meta: dict, usage_cb) -> str:
        """The scene's brief from one pre-read, as a title's Translate writes it. A failed pre-read
        gives no brief, as there: the arm is then scored without one rather than stopped."""
        try:
            with llm_tasks.bounded_llm_calls(None, self.is_cancelled, lenient_empty=True,
                                             deadline=llm_tasks.request_deadline_for(self.engine)):
                return llm_tasks.generate_episode_brief(lines, self.engine, meta, usage_cb=usage_cb,
                                                       glossary_terms=self.glossary)
        except Exception:
            return ""

    def _translate(self, scene: list, remaining_usd) -> dict:
        options, name = self.cfg["options"], self.cfg["engine"]
        lang = scene[0].get("source_language") if scene[0].get("source_language") in SOURCE_LANGUAGES else "zh"
        lines = [Line(idx=i, start=float(i), end=i + 0.5, zh=c.get("source_text") or "", id=c["id"])
                 for i, c in enumerate(scene)]
        spent, refused = [0.0], []

        def usage_cb(tokens_in, tokens_out, cache_read=0, cache_write=0):
            cost = engine_pricing.estimate_cost_for_engine(self.engine, tokens_in, tokens_out, cache_read, cache_write)
            spent[0] += cost
            db.log_usage(None, name, getattr(self.engine, "model", self.cfg["model"]) or "", "benchmark",
                         tokens_in, tokens_out, cost, cache_read_tokens=cache_read)

        guidelines = style_context(options, memory_examples(options, scene))[1] \
            if options["memory_examples"] else self.guidelines
        started = time.monotonic()
        errors, failure, stop_reason = [], None, ""
        meta = {"source_language": lang}
        if options["episode_brief"]:
            meta["episode_brief"] = self._brief(lines, meta, usage_cb)
        try:
            _, errors = translate_pipeline.translate_lines_with_engine(
                lines, self.engine, drama_meta=meta, batch_size=options["batch_size"],
                locale="en-US", glossary_terms=self.glossary, style_guidelines=guidelines,
                context_window=options["context_window"], context_window_ahead=options["context_window_ahead"],
                reflect=options["reflect"] and engine_registry.REFLECT_RUNS_ENABLED, scene_aware_batches=False, translate_by_sentence=False,
                cost_cap_usd=None if remaining_usd is None else max(remaining_usd - spent[0], 0.0),
                cancel_check_cb=self.is_cancelled, usage_cb=usage_cb,
                cap_cb=refused.append, temperature=options["temperature"])
        except Exception as exc:
            failure, stop_reason = redact(exc, self.api_key), paid_calls.stop_reason_for(exc)
        # Matched back to the case by its id, never by position.
        failed = {i: e.get("error") for e in errors or [] for i in e.get("line_ids") or []}
        # A run-ending error (a bad key, a timeout) stops the batches after it, and a glossary or
        # pronoun re-ask records its reason with no lines: lines left unsent carry that reason.
        last_failed = max((p for p, ln in enumerate(lines) if ln.id in failed), default=-1)
        no_lines = [e.get("error") for e in errors or [] if not e.get("line_ids")]
        # Only a batch after which nothing was translated stopped the run; a cancel is not an error.
        stopped = last_failed >= 0 and not any(ln.en for ln in lines[last_failed + 1:]) and not self.is_cancelled()
        stopped_by = redact(failed[lines[last_failed].id] if stopped else None, self.api_key)
        run_error = redact(no_lines[-1] if no_lines and not self.is_cancelled() else None, self.api_key)
        # A batch priced above what is left is never sent, so the cap can stop a scene before
        # its spend reaches it, even before its first batch.
        capped = bool(refused) or (remaining_usd is not None and spent[0] >= remaining_usd)
        weight = {ln.id: max(len(ln.zh), 1) for ln in lines}
        elapsed = time.monotonic() - started
        self.total += spent[0]
        out = {}
        for p, ln in enumerate(lines):
            share = weight[ln.id] / sum(weight.values())
            error, over_budget = None, False
            if not ln.en:
                unsent = (stopped_by if 0 <= last_failed < p else None) or run_error
                error = failure or redact(failed.get(ln.id), self.api_key)
                over_budget = capped and not error
                error = error or (
                    "Stopped at the spending cap." if capped else
                    f"Not translated: the run stopped after an error ({unsent})." if unsent else
                    "The engine returned no translation for this line.")
            out[ln.id] = {"output_text": ln.en or "", "error": error, "cost_usd": spent[0] * share, "usage": {},
                          "duration_seconds": elapsed * share, "stop_reason": stop_reason, "usage_logged": True,
                          "over_budget": over_budget}
        return out


def option_choices() -> dict:
    """What the Lab form offers for a translation arm: the style presets, the series whose
    glossary can be used, and the defaults a title starts with."""
    from services import translate_service
    engines = translate_service.list_engines()
    return {"style_presets": [{"key": k, "label": v["label"]} for k, v in tguide.PICKER_STYLE_PRESETS.items()],
            "series": [{"id": s["id"], "name": s["name"]} for s in db.list_series(visible_to=ownership_service.visible_to_filter(None))],
            "defaults": {**engine_registry.default_translate_options(), "reflect": False,
                         "style_preset": DEFAULT_STYLE_PRESET, "memory_examples": False, **_SWITCHES},
            "temperature_engines": list(TEMPERATURE_ENGINES),
            "batch_size_defaults": engine_registry.batch_size_defaults(engines)}

"""
scanlate_condense.py -- shortens the English of signs and speech balloons whose text is too long
for the space it sits in, so a sign can be read and speech stays in its balloon.
"""
import json
import re

from scanlate import scanlate_tuning
# A long English sentence on a sign whose Chinese is a few characters: the band is one line high, and
# the typesetter would shrink it until it can't be read. A small balloon with a long line can hold it at no
# size. Only the text itself is rewritten.
_NOTE = (" Keep every fact: each name, number, place and what happens. Drop only filler words and "
         "soft phrasing, add nothing, and keep the tone of {tone}.")
_KINDS = {"sign": ("signs", "a sign or notice", "the sign's band"),
          "bubble": ("speech balloons", "the speaker, in natural complete sentences someone would "
                                        "say aloud, never a headline or fragment", "the balloon")}
# Speech is trimmed, never cut (owner's choice): a balloon keeps at least this share of its text, and an
# answer that cut more is not used.
_MIN_KEPT_SHARE = 0.6
# It is asked for with some room above the least share, or most answers would come back just under it.
_ASKED_SHARE = 0.7
# When the answer still runs out it is asked once more, close to the least share.
_ASKED_SHARE_THE_SECOND_TIME = 0.63


# A budget this small is a sound word or an exclamation ("Guh...") on a tiny band: there is
# nothing to condense without losing it, and the call would be wasted.
_SMALLEST_USEFUL_BUDGET = 12


def condense_long_signs(bubbles: list, measure, ask) -> list:
    """Replaces, in place, the translated text of each sign that `measure` says would be set below the
    readable size with the shorter text `ask` returns for it. `measure(bubble)` is the size the text would
    be set at, or None when there is no space to measure; `ask({key: (text, max_chars)})` is
    {key: shorter text}. Returns the changed signs."""
    comfort = scanlate_tuning.TYPESET_COMFORT_PX
    wanted = {}
    for key, b in enumerate(bubbles):
        text = _text_of(b, "sign")
        fitted = measure(b) if text else None
        if fitted is None or fitted >= comfort:
            continue
        # Room for text grows with the square of the size, so this is the share that fits at the
        # readable size.
        budget = int(len(text) * (fitted / comfort) ** 2)
        if budget >= _SMALLEST_USEFUL_BUDGET:
            wanted[str(key)] = (text, budget)
    return [bubbles[int(key)] for key in _shortened(bubbles, wanted, ask, {})] if wanted else []


def trim_overflowing_speech(bubbles: list, overflowing, ask) -> list:
    """Trims, in place, the translated text of the balloons at the places `overflowing()` returns, those whose
    English does not fit them. Trimming costs meaning, so a line that fits only small keeps its words.
    `ask` as in condense_long_signs. Returns the changed balloons."""
    full = {str(i): text for i in overflowing() if (text := _text_of(bubbles[i], "bubble"))}
    wanted = {key: (text, int(len(text) * _ASKED_SHARE)) for key, text in full.items()}
    wanted = {key: want for key, want in wanted.items() if want[1] >= _SMALLEST_USEFUL_BUDGET}
    if not wanted:
        return []
    least = {key: _MIN_KEPT_SHARE * len(text) for key, text in full.items()}
    changed = _shortened(bubbles, wanted, ask, least)
    # A model often trims less than it was asked to, and then the text still runs out of its balloon.
    still = overflowing() if changed else ()
    again = {key: (bubbles[int(key)]["translated_text"], round(len(full[key]) * _ASKED_SHARE_THE_SECOND_TIME))
             for key in changed if int(key) in still}
    again = {key: (text, budget) for key, (text, budget) in again.items() if len(text) > budget}
    if again:
        _shortened(bubbles, again, ask, least)
    return [bubbles[int(key)] for key in changed]


def _text_of(b: dict, kind: str) -> str:
    """The English of `b` when it is a region of `kind` that is lettered, else an empty text."""
    return "" if b.get("skip") or (b.get("kind") or "bubble") != kind else (b.get("translated_text") or "").strip()


def _shortened(bubbles: list, wanted: dict, ask, least: dict) -> list:
    """Puts the answers `ask` gives for `wanted` in place, and returns the keys of the usable ones: shorter than
    the text, not empty, and no shorter than `least`, by key."""
    changed = []
    for key, short in (ask(wanted) or {}).items():
        short = short.strip() if isinstance(short, str) else ""
        # The floor is checked on the answer too: a model asked to trim can still cut whole clauses.
        if key in wanted and short and least.get(key, 0) <= len(short) < len(wanted[key][0]):
            bubbles[int(key)]["translated_text"] = short
            changed.append(key)
    return changed


# Shown only when the model is also given each line's source and neighbours. It lists what may be cut instead
# of what must stay because a general "keep the meaning" let a model drop "many people" and "scary" (owner's
# blind marks, 12-31).
_SEEN_NOTE = (" Check each text against its source_text and keep what it says; make it read on from line_before "
              "and into line_after. Only these may be cut: filler (really, actually, just, so, well), soft phrasing "
              "and repeated words. Every other word stays: names, numbers, degree words (too, very, extremely), "
              "all, only, many, negations, time words (this time, now), each person, place or thing mentioned, "
              "what is felt, wanted or feared, who does what to whom, cause and effect, and the question word. "
              "A line may end longer than max_chars rather than lose one of them. If it cannot be shortened "
              "without losing any, return it unchanged.")

def surroundings(bubbles: list, keys, page: list | None = None) -> dict:
    """{key: {"source", "before", "after"}} for the regions at `keys` (indexes into `bubbles`): the source
    text and the nearest lettered English on each side. Without them the model shortens the English alone
    and drops what the Japanese says ("Despite how I look," became "Despite looks,"). `page` is every region
    of the page when `bubbles` holds only the ones this run translated, so a neighbour kept from an
    earlier run is still seen."""
    page = bubbles if page is None else page

    def lettered(i):
        b = page[i]
        return "" if b.get("skip") else (b.get("translated_text") or "").strip()

    def nearest(i, step):
        i += step
        while 0 <= i < len(page) and not lettered(i):
            i += step
        return lettered(i) if 0 <= i < len(page) else ""

    out = {}
    for k in keys:
        b = bubbles[int(k)]
        at = next((i for i, other in enumerate(page) if other is b), None)
        out[str(k)] = {"source": (b.get("source_text") or "").strip(),
                       "before": nearest(at, -1) if at is not None else "",
                       "after": nearest(at, 1) if at is not None else ""}
    return out


def ask_for_shorter(engine, source_name: str, wanted: dict, usage_cb=None, kind: str = "sign",
                    around: dict | None = None) -> dict:
    """{key: shorter English} from one engine call for the texts in `wanted` ({key: (text,
    max_chars)}); answers are matched by key, and anything not an exact key is dropped. `around`
    ({key: surroundings()}) lets the model see each line's source text and its neighbours."""
    from engine_backends.llm_tasks import call_llm_json
    from engine_backends.line_text import extract_first_json_value
    things, tone, space = _KINDS[kind]
    items = {k: {"text": t, "max_chars": n} for k, (t, n) in wanted.items()}
    seen = ""
    if around:
        for k, item in items.items():
            item.update({"source_text": around[k]["source"], "line_before": around[k]["before"],
                         "line_after": around[k]["after"]} if k in around else {})
        seen = _SEEN_NOTE
    payload = json.dumps(items, ensure_ascii=False)
    prompt = (f"These are English texts for {things} in a {source_name} comic. Each is too long for "
              f"{space}, so rewrite each to at most its max_chars characters." + _NOTE.format(tone=tone) + seen
              + f"\n\n{things.capitalize()} (JSON):\n{payload}\n\n"
              'Return ONLY a JSON object: {"shortened": {"<key>": "<shorter English>", ...}}. '
              "Use each key as given. No preamble, no markdown fences.")
    text = call_llm_json(engine, prompt, max_tokens=min(max(1500, 200 * len(wanted)), 8192),
                         fallback=None, usage_cb=usage_cb)
    if not text:
        return {}
    data = extract_first_json_value(re.sub(r"^```json|^```|```$", "", text.strip(), flags=re.MULTILINE).strip(),
                                    expect=dict)
    answer = data.get("shortened") if isinstance(data, dict) else None
    answers = {str(k): v for k, v in answer.items()} if isinstance(answer, dict) else {}
    return _only_those_that_keep_everything(engine, source_name, wanted, answers, around, usage_cb) if around else answers


def _only_those_that_keep_everything(engine, source_name: str, wanted: dict, answers: dict, around: dict,
                                     usage_cb=None) -> dict:
    """`answers` without the ones a second request says dropped or changed something the full line says. A
    prompt rule alone still let a model cut "many people" and "scary", and a line kept in full is always safe, so
    an answer the check does not clearly pass is not used."""
    from engine_backends.llm_tasks import call_llm_json
    from engine_backends.line_text import extract_first_json_value
    items = {k: {"source": around[k]["source"], "full": wanted[k][0], "short": v}
             for k, v in answers.items() if k in wanted and k in around and isinstance(v, str) and v.strip()}
    if not items:
        return {}
    prompt = (f"Each item has a comic line's {source_name} source, its full English and a shortened English. Say whether the "
              "short one keeps everything the full one says: it is \"keep\" only when the short one dropped "
              "nothing but filler or soft phrasing; it is \"lose\" when it dropped or changed a person, thing, "
              "number, degree word (too, very, extremely), all/only/many, negation, time word, cause or effect, "
              "the question word, or what someone feels, wants or fears.\n\nItems (JSON):\n"
              f"{json.dumps(items, ensure_ascii=False)}\n\n"
              'Return ONLY a JSON object: {"checked": {"<key>": "keep" or "lose", ...}}.')
    text = call_llm_json(engine, prompt, max_tokens=min(max(1000, 100 * len(items)), 4096),
                         fallback=None, usage_cb=usage_cb)
    data = extract_first_json_value(re.sub(r"^```json|^```|```$", "", (text or "").strip(), flags=re.MULTILINE).strip(),
                                    expect=dict) if text else None
    checked = data.get("checked") if isinstance(data, dict) else None
    if not isinstance(checked, dict):
        return {}
    return {k: answers[k] for k in items if checked.get(k) == "keep"}

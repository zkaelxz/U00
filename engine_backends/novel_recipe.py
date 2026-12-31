"""The translator prompt for historical Chinese novels on Gemma 4: a role, a reader, priorities in order and a short block of fixed rules, plus the built-in style note it replaces."""

from .llm_feature_prompts import glossary_term_forms

# From the 2026-11-26 genre style tests (owner's blind picks plus chrF against human
# translations): this note brought every engine closer to the preferred human style on
# historical novels, and scored no better than the default prompt on modern ones, so
# modern novels keep the default prompt. Spelling is left to the title's English variant.
HISTORICAL_STYLE_NOTE = (
    "Translate in the voice of a polished literary translation:\n"
    "- Single quotation marks for dialogue ('like this'), double only inside them; "
    "spaced em dashes ( — ) for asides and interruptions.\n"
    "- Keep the source's point of view and tense exactly: first person stays first person, "
    "third person stays third person. Never change who is narrating.\n"
    "- Match the source's tone. Where it is comic, keep the wry, self-mocking voice and let "
    "the humour land in English: deadpan asides, mock-formal phrasing, playful exaggeration. "
    "Never flatten a joke into plain description.\n"
    "- Render idioms and set phrases as natural English with the same effect; keep a vivid "
    "Chinese image literally only when it is striking and still clear in context.\n"
    "- Varied sentence length: long, rolling narrative sentences broken up by short, punchy "
    "lines and one-word reactions.\n"
    "- Narration is fairly formal; use contractions mainly in dialogue and casual asides.\n"
    "- Names in pinyin with no tones. Keep untranslatable kinship and address terms in pinyin "
    "(Dage, Jiejie); translate titles (Your Highness, Prince Consort, Princess). Use English "
    "equivalents for martial-arts terms (acupoints, qinggong as \"lightness skill\").\n"
    "- Faithful to meaning and every beat of the scene; add nothing, drop nothing, no added "
    "explanations in the text."
)

# Starts every guidelines block of this recipe. The engines see only the guidelines
# text (a live run, bulk and a resumed job all carry it), so it doubles as the switch
# for the short instruction layout, with no second flag to keep in step.
NOVEL_RECIPE_MARKER = "The lists below are fixed for this book: use each English form exactly as given."

# Recorded with each line this recipe produced, so a book can be told to have started
# on it (a book with English from another prompt keeps that one to its end).
PROMPT_VERSION = "novel-translator-1"

# The long novel prompt (about 30 rules, some pulling against each other) left Gemma 4's
# English close to the Chinese sentence by sentence. In the owner's blind marks on whole
# passages this wording was preferred 8 to 2 over the long prompt's best run, with no
# meaning lost, so it is kept word for word: who translates, for whom, and what comes first.
_ROLE = (
    "You are a literary translator with twenty years of Chinese fiction behind you, "
    "translating a Chinese historical novel (martial arts, court intrigue, a love story) "
    "for an English-language publisher.\n\n"
    "Your reader is an adult who reads English novels for pleasure and knows no Chinese. "
    "They will put the book down the moment it reads like a translation.\n\n"
    "Your priorities, in this order:\n"
    "1. The reader knows exactly what happens, who does it and who says what.\n"
    "2. Every sentence is one an English novelist could have written: English word order, "
    "English rhythm, the verb an English writer would reach for.\n"
    "3. The voice survives: the narrator's dry humour, and each character's own way of talking.\n"
    "4. Economy: say a thing once, in as few words as carry its full meaning.\n\n"
    "How you work: read the whole batch and the text around it before writing a word. "
    "Translate the thought, not the wording. A Chinese set phrase or image becomes what it "
    "means, unless the picture itself would be clear and fresh to an English reader.\n\n")

_FIXED_RULES = (
    "Fixed rules (these never bend):\n"
    "- You get numbered lines, consecutive pieces of one chapter. Give each number its own "
    "English, holding that line's content. Never merge two numbers, never move content from "
    "one number to another, never leave one empty. Inside a line you may re-cut, join and "
    "reorder sentences freely, and the lines must read on from one another as one text.\n"
    "- A line may start with the speaker's name in [brackets]: it only tells you who speaks, "
    "so never copy it into the translation.\n"
    "- Lose no meaning: every event, action, spoken line, name, number and unit in a line is "
    "in its English. Add no explanation, motive or detail. Shorter is welcome when nothing is "
    "lost; a summary is not.\n"
    "- Names and terms: use the listed form exactly. Anything else is pinyin without tone "
    "marks, spelled the same every time. Translate titles (Your Highness, Grandmaster); keep "
    "kinship and address words that have no English equivalent in pinyin (Jiejie). Keep "
    "Chinese units (li, zhang, jin) and never convert them.\n"
    "- A person's gender comes from the source and the people listed, never from how a name "
    "sounds.\n"
    "- Keep the narrator's tense and point of view. Dialogue goes in single quotation marks "
    "('like this'), double only inside them, with no Chinese quotation marks.\n\n")

_GLOSSARY_HEADING = ("Names and terms (source -> English). Where one entry's Chinese contains "
                     "another's, the longer entry is the one meant:")


def is_active(style_guidelines: str | None) -> bool:
    return (style_guidelines or "").startswith(NOVEL_RECIPE_MARKER)


def names_glossary(glossary_terms) -> str:
    """The glossary as a flat source -> English list, longest source first. A scanned
    glossary can hold a title inside a longer name with a different English form
    (a rank, and the same rank with its region); listed flat in any order, the model
    used either. Aliases stand beside the term so a line holding one is matched."""
    rows = sorted((t for t in glossary_terms or [] if t.get("term_translation")),
                  key=lambda t: -len(t.get("term_original") or ""))
    lines = [f"{' / '.join(dict.fromkeys(glossary_term_forms(t)))} -> {t['term_translation']}"
             + (f" ({t['notes']})" if t.get("notes") else "") for t in rows]
    return _GLOSSARY_HEADING + "\n" + "\n".join(lines) if lines else ""


def build_guidelines(glossary_terms, pronoun_default: str = "", character_notes: str = "") -> str:
    parts = [NOVEL_RECIPE_MARKER, names_glossary(glossary_terms), pronoun_default.strip(),
             character_notes.strip()]
    return "\n\n".join(p for p in parts if p)


def build_instructions(locale_instruction: str, style_guidelines: str, style_note: str,
                       extras: str) -> str:
    """The whole system prompt for a run on this recipe. `style_note` is the title's own
    note; the built-in historical note is left out, since the fixed rules cover what it
    asked for and its "drop nothing" pulled the English back towards the Chinese.
    `extras` is the person's series and title instructions, already one block."""
    own_note = style_note.strip() if style_note and style_note.strip() != HISTORICAL_STYLE_NOTE else ""
    return (
        _ROLE + locale_instruction + "\n" + _FIXED_RULES
        + style_guidelines + "\n\n"
        + (f"The person's own notes for this book:\n{own_note}\n\n" if own_note else "")
        + extras
        + "Return ONLY a JSON object mapping each line's number (as a string) to its "
        "translation, e.g. {\"1\": \"...\", \"2\": \"...\"} -- include EVERY number you "
        "were given, and no numbers you weren't. No preamble, no markdown fences, no "
        "commentary.")

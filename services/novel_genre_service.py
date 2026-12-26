"""Built-in defaults for historical Chinese novels: telling a historical title from a modern one, and the style note and engine a run gets when nobody chose one."""
import db
from engine_backends import engine_registry, local
from engine_backends.novel_recipe import HISTORICAL_STYLE_NOTE, PROMPT_VERSION
from services import settings_service

# Words that are common in one setting and rare in the other, in simplified and
# traditional script. A title is called historical only on a clear majority, so a
# mixed or unclear text (a transmigration story, a short sample) keeps the default.
_HISTORICAL = (
    "公主 殿下 陛下 皇上 皇帝 朕 本宫 本宮 王爷 王爺 侯爷 侯爺 将军 將軍 师姐 師姐 师兄 師兄 "
    "师尊 師尊 师父 師父 宗门 宗門 江湖 丫鬟 奴婢 驸马 駙馬 寨主 京城 京师 京師 娘娘 太子 微臣 "
    "姑娘 公子 府中 宫中 宮中").split()
_MODERN = (
    "手机 手機 电话 電話 公司 学校 學校 大学 大學 老师 老師 同学 同學 电脑 電腦 微信 汽车 汽車 "
    "地铁 地鐵 医院 醫院 总裁 總裁 经理 經理 酒店 咖啡 网上 網上 视频 視頻 机场 機場 短信 "
    "出租车 出租車 高中 外卖 外賣 学长 學長 学姐 學姐 宿舍").split()
_SAMPLE_LINES = 400
_MIN_HITS = 3
_MAJORITY = 3


def detect_setting(text: str) -> str | None:
    """'historical', 'modern', or None when the text doesn't clearly say."""
    historical = sum(text.count(w) for w in _HISTORICAL)
    modern = sum(text.count(w) for w in _MODERN)
    if historical >= _MIN_HITS and historical >= _MAJORITY * modern:
        return "historical"
    if modern >= _MIN_HITS and modern >= _MAJORITY * historical:
        return "modern"
    return None


def title_setting(drama: dict) -> str | None:
    """detect_setting over the start of a Chinese novel title's source text; None for
    any other title."""
    if drama.get("content_mode") != "novel_narration" or (drama.get("source_language") or "zh") != "zh":
        return None
    _, rows = db.load_line_page(drama["id"], 0, _SAMPLE_LINES)
    return detect_setting("".join(r.get("zh") or "" for r in rows))


def default_style_note(drama: dict, settings_note: str) -> str:
    """The style note for a run nobody wrote one for: the Settings default when there is
    one, else the historical note for a historical novel, else none."""
    if settings_note:
        return settings_note
    return HISTORICAL_STYLE_NOTE if title_setting(drama) == "historical" else ""


def keeps_earlier_voice(drama: dict) -> bool:
    """A title with English already, none of it from the translator prompt. Changing the
    engine or the prompt partway would change the book's voice mid-read, so such a title
    stays as it is; one that started on the translator prompt goes on with it."""
    drama_id = drama.get("id")
    return (bool(drama_id) and db.drama_has_translated_lines(drama_id)
            and not db.has_line_provenance_prompt(drama_id, PROMPT_VERSION))


def default_engine(drama: dict) -> str | None:
    """Ollama for a historical Chinese novel whose default model there is Gemma 4, else
    None. The owner preferred Gemma 4 with the translator prompt to the everyday engine on
    this genre, so it comes before the Settings default; a title's own engine still wins
    (the callers check that first). None for a part-translated book that did not start on
    that prompt (keeps_earlier_voice), when a hosted default is not allowed for this
    caller, or when Ollama is not answering: a PC without it keeps translating on the
    Settings engine instead of failing every historical title."""
    if drama.get("content_mode") != "novel_narration" or (drama.get("source_language") or "zh") != "zh":
        return None
    model = engine_registry.effective_default_model("ollama")
    if not engine_registry.is_gemma4("ollama", model) or engine_registry.hosted_default_blocked("ollama", model):
        return None
    if title_setting(drama) != "historical" or keeps_earlier_voice(drama):
        return None
    return "ollama" if local.check_ollama_reachable(settings_service.ollama_url()) else None

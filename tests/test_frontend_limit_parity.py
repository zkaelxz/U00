"""Client-side size limits that mirror server caps must carry the same number."""

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from api.schemas import AdminAddUserRequest, TranslateRequest
from services import novel_attach_service

SRC = Path(__file__).resolve().parent.parent / "frontend" / "src"


def _ts_number(path, name):
    text = (SRC / path).read_text(encoding="utf-8")
    m = re.search(rf"export const {name} = ([0-9_. *]+)\n", text)
    assert m, f"{name} not found in {path}"
    return eval(m.group(1).replace("_", ""), {"__builtins__": {}})


def test_translate_text_cap_matches_the_schema():
    max_length = next(m.max_length for m in TranslateRequest.model_fields["text"].metadata
                      if hasattr(m, "max_length"))
    assert _ts_number("api/translate.ts", "MAX_TRANSLATE_TEXT_CHARS") == max_length


def test_min_silence_bounds_match_core():
    import whisper_transcribe
    assert _ts_number("pages/workspace/sourceForm.ts", "MIN_SILENCE_MS_MIN") == whisper_transcribe.MIN_SILENCE_MS_MIN
    assert _ts_number("pages/workspace/sourceForm.ts", "MIN_SILENCE_MS_MAX") == whisper_transcribe.MIN_SILENCE_MS_MAX


def test_min_pause_bounds_and_default_match_core():
    import segment_splitting
    ts = "pages/workspace/sourceForm.ts"
    assert _ts_number(ts, "MIN_PAUSE_SEC_MIN") == segment_splitting.MIN_WORD_GAP_SECONDS_MIN
    assert _ts_number(ts, "MIN_PAUSE_SEC_MAX") == segment_splitting.MIN_WORD_GAP_SECONDS_MAX
    assert _ts_number(ts, "MIN_PAUSE_SEC_DEFAULT") == segment_splitting.MIN_WORD_GAP_SECONDS


def test_novel_epub_cap_matches_the_attach_service():
    assert (_ts_number("pages/workspace/stages/novelFile.ts", "MAX_NOVEL_EPUB_BYTES")
            == novel_attach_service.MAX_EPUB_BYTES)


def _ts_extensions(path, name):
    text = (SRC / path).read_text(encoding="utf-8")
    m = re.search(rf"const {name} = \[([^\]]*)\]", text)
    assert m, f"{name} not found in {path}"
    return re.findall(r"'(\.[a-z0-9]+)'", m.group(1))


def test_media_extension_lists_match_the_upload_service():
    from services import media_upload_service as mus
    path = "pages/workspace/sourceForm.ts"
    assert tuple(_ts_extensions(path, "AUDIO_EXTENSIONS")) == mus.AUDIO_EXTENSIONS
    assert tuple(_ts_extensions(path, "VIDEO_EXTENSIONS")) == mus.VIDEO_EXTENSIONS


def test_the_comic_folder_pick_skips_the_same_junk_as_the_scans_on_the_pc():
    from lib import folder_junk
    text = (SRC / "pages/comic/addComicLogic.ts").read_text(encoding="utf-8")
    listed = re.search(r"const JUNK_NAMES = new Set\(\[([^\]]*)\]\)", text)
    assert listed, "JUNK_NAMES not found"
    assert set(re.findall(r"'([^']+)'", listed.group(1))) == folder_junk.JUNK_NAMES


def test_followed_channel_input_cap_matches_the_schema():
    from api.schemas import LiveFollowAdd
    max_length = next(m.max_length for m in LiveFollowAdd.model_fields["channel"].metadata
                      if hasattr(m, "max_length"))
    assert _ts_number("api/liveFollows.ts", "MAX_CHANNEL_INPUT") == max_length


def test_asr_backend_choices_match_the_server():
    from services import asr_options_service
    text = (SRC / "api/asrOptions.ts").read_text(encoding="utf-8")
    listed = re.search(r"export function asrBackendOptions\(\): string\[\] \{\s*return \[([^\]]*)\]", text)
    assert listed, "asrBackendOptions not found"
    assert tuple(re.findall(r"'(\w+)'", listed.group(1))) == asr_options_service.ASR_BACKEND_CHOICES
    only = re.search(r"const LANGUAGE_ONLY_BACKENDS: Record<string, string> = \{([^}]*)\}", text)
    assert only, "LANGUAGE_ONLY_BACKENDS not found"
    assert dict(re.findall(r"(\w+): '(\w+)'", only.group(1))) == {
        backend: lang for backend, (lang, _msg) in asr_options_service.LANGUAGE_ONLY_ASR_BACKENDS.items()}
    whisper_only = re.search(r"const WHISPER_ONLY_LANGUAGES: string\[\] = \[([^\]]*)\]", text)
    assert whisper_only, "WHISPER_ONLY_LANGUAGES not found"
    assert tuple(re.findall(r"'(\w+)'", whisper_only.group(1))) == asr_options_service.WHISPER_ONLY_LANGUAGES


def test_add_a_person_caps_match_the_schema():
    def cap(field):
        return next(m.max_length for m in AdminAddUserRequest.model_fields[field].metadata
                    if hasattr(m, "max_length"))
    ts = "pages/diagnostics/adminUsers.ts"
    assert _ts_number(ts, "MAX_EMAIL_CHARS") == cap("email")
    assert _ts_number(ts, "MAX_DISPLAY_NAME_CHARS") == cap("display_name")


def test_find_replace_apply_chunk_matches_the_server_cap():
    from api.schemas import LinesFindReplaceApplyRequest
    from services import lines_service
    max_length = next(m.max_length for m in LinesFindReplaceApplyRequest.model_fields["matches"].metadata
                      if hasattr(m, "max_length"))
    assert _ts_number("api/review.ts", "MAX_APPLY_MATCHES") == max_length == lines_service.MAX_MATCHES


def test_review_search_page_is_within_the_server_cap():
    from services import review_lines_service
    assert _ts_number("api/review.ts", "SEARCH_LIMIT") == review_lines_service.MAX_SEARCH_LIMIT

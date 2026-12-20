"""A Quick read page is remembered per look: the same style finds it again, another style does not."""

from services import extension_bridge_service as svc


def _key(style, language="ko", media_type=None):
    job = {"drama_id": 0, "source_language": language, "typeset": True, "typeset_style": style,
           "typeset_max_width": 1080, "glossary_version": "g", "cover_pages": frozenset(), "media_type": media_type}
    return svc._key_settings(job, {"engine": "e", "model": "m"})


def test_the_same_style_gives_the_same_key_each_time(isolated_db):
    first = _key(svc._typeset_style({"min_font": 22, "stroke": True, "font": "bangers"}))
    again = _key(svc._typeset_style({"min_font": 22, "stroke": True, "font": "bangers"}))
    assert first == again


def test_a_different_style_or_none_gives_another_key(isolated_db):
    base = _key(svc._typeset_style({"min_font": 22}))
    assert _key(svc._typeset_style({"min_font": 30})) != base
    assert _key(svc._typeset_style({"min_font": 22, "stroke": True})) != base
    assert _key(None) != base


def test_a_chinese_title_typed_manga_gets_another_key_than_typed_manhua(isolated_db):
    style = svc._typeset_style({})
    assert _key(style, "zh", "manga") != _key(style, "zh", "manhua")
    assert _key(style, "zh", "manhua") == _key(style, "zh")


def test_a_japanese_title_keeps_its_key_whatever_its_type(isolated_db):
    style = svc._typeset_style({})
    assert _key(style, "ja", "manga") == _key(style, "ja", "manhua") == _key(style, "ja")

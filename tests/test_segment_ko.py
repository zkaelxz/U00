"""Korean reader segmentation keeps the text as written."""
import segment


def test_segment_ko_keeps_surface_text(monkeypatch):
    """Kiwi reports 갔 as morphemes 가+었 over one span; the reader must show 갔."""
    from types import SimpleNamespace as T

    text = "학교에 갔다."
    toks = [T(form="학교", start=0, end=2), T(form="에", start=2, end=3),
            T(form="가", start=4, end=5), T(form="었", start=4, end=5),
            T(form="다", start=5, end=6), T(form=".", start=6, end=7)]
    monkeypatch.setattr(segment, "_kiwi", T(tokenize=lambda t: toks))
    out = segment.segment_ko(text)
    assert "".join(w for w, _ in out) == text

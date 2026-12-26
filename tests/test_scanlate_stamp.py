"""Synthetic stamp on synthetic pages: detection, and that only stamp-shaped pixels ever change."""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from scanlate import scanlate_stamp as st  # noqa: E402

W, H = 760, 1100
# A real site stamps a few favourite spots most often; each needs enough pages to be learned.
SPOTS = (0, 4, 8)


def _page(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    base = cv2.GaussianBlur(rng.normal(150, 40, (H, W, 3)).astype(np.float32), (0, 0), 6)
    page = np.clip(base + rng.normal(0, 3, base.shape), 0, 255).astype(np.uint8)
    cv2.rectangle(page, (100, 300), (400, 360), (20, 20, 20), 2)
    return page


def _stamp() -> np.ndarray:
    s = np.zeros((210, 190), np.uint8)
    cv2.circle(s, (95, 105), 70, 255, 6)
    cv2.putText(s, "SS", (45, 125), cv2.FONT_HERSHEY_SIMPLEX, 3, 255, 8)
    return s > 0


def _stamped(seed: int, anchor: int) -> np.ndarray:
    page = _page(seed)
    x, y = st._anchors(W, H)[anchor]
    roi = page[y:y + 210, x:x + 190].astype(np.int16)
    roi[_stamp()] += 40
    page[y:y + 210, x:x + 190] = np.clip(roi, 0, 255).astype(np.uint8)
    return page


def _fill(roi, mask):
    return cv2.inpaint(roi, mask, 3, cv2.INPAINT_TELEA)


@pytest.fixture(scope="module")
def chapter():
    pages = [_stamped(i, SPOTS[i % 3]) if i % 4 else _page(i) for i in range(32)]
    clean = [_page(100 + i) for i in range(4)]
    return pages, clean


def test_stamp_is_detected_only_where_present(chapter):
    pages, _ = chapter
    learned = st.learn(pages)
    assert learned is not None
    for i, page in enumerate(pages):
        score = st.detect(st.detail_layer(page), learned.template)[0]
        assert (score >= st.MIN_DETECT_SCORE) == bool(i % 4)


def test_unstamped_pages_are_left_alone(chapter):
    pages, clean = chapter
    out = st.clean_chapter(pages + clean, inpaint=_fill)
    for i, page in enumerate(pages + clean):
        if i >= len(pages) or not i % 4:
            assert out[i] is None


def test_stamped_pages_change_only_inside_the_stamp_shape(chapter):
    pages, _ = chapter
    out = st.clean_chapter(pages, inpaint=_fill)
    cleaned = [i for i, o in enumerate(out) if o is not None]
    assert len(cleaned) >= 20
    for i in cleaned:
        x, y = st._anchors(W, H)[SPOTS[i % 3]]
        changed = (out[i] != pages[i]).any(axis=2)
        outside = changed.copy()
        outside[max(0, y - 12):y + 222, max(0, x - 12):x + 202] = False
        assert not outside.any()
        assert changed.sum() > 0
        stamp = np.zeros_like(changed)
        stamp[y:y + 210, x:x + 190] = _stamp()
        assert (changed & stamp).sum() >= 0.95 * stamp.sum()
        assert changed.sum() < 0.4 * 210 * 190


def test_stamp_is_weaker_after_cleaning(chapter):
    pages, _ = chapter
    out = st.clean_chapter(pages, inpaint=_fill)
    i = next(i for i, o in enumerate(out) if o is not None)
    x, y = st._anchors(W, H)[SPOTS[i % 3]]
    clean = _page(i)[y:y + 210, x:x + 190].astype(int)
    # The stamp lightens the page, so its leftover shows as a mean brightness excess.
    before = (pages[i][y:y + 210, x:x + 190].astype(int) - clean)[_stamp()].mean()
    after = (out[i][y:y + 210, x:x + 190].astype(int) - clean)[_stamp()].mean()
    assert abs(after) < before / 3


def test_small_chapter_or_missing_fill_changes_nothing(chapter):
    pages, _ = chapter
    assert st.clean_chapter(pages[:10], inpaint=_fill) == [None] * 10
    assert all(o is None for o in st.clean_chapter(pages, inpaint=lambda roi, mask: None))


def test_guard_rejects_a_fill_that_leaks_outside_the_mask():
    page = _page(1)
    result = page.copy()
    result[0, 0] += 1
    mask = np.zeros((210, 190), bool)
    mask[5:10, 5:10] = True
    assert not st._art_safe(page, result, mask, (15, 0, 190, 210))


def test_clean_images_keeps_unstamped_bytes_and_encodes_cleaned_pages_losslessly(chapter, monkeypatch):
    pages, clean = chapter
    monkeypatch.setattr(st, "default_inpaint", _fill)
    images = [(cv2.imencode(".jpg", p)[1].tobytes(), ".jpg") for p in pages + clean]
    out = st.clean_images(images)
    assert len(out) == len(images)
    for i, (data, ext) in enumerate(out):
        if i >= len(pages) or not i % 4:
            assert (data, ext) == images[i]
    assert any(ext == ".png" for _, ext in out)
    assert st.clean_images(images[:5]) == images[:5]


def test_run_learner_cleans_pages_that_arrive_after_it_has_learned(chapter, monkeypatch):
    pages, clean = chapter
    monkeypatch.setattr(st, "default_inpaint", _fill)
    run = st.RunStamp()
    encoded = [cv2.imencode(".png", p)[1].tobytes() for p in pages + clean]
    results = [run.clean(b) for b in encoded]
    assert all(r is None for r in results[:st.MIN_PAGES - 1])
    late = [(i, r) for i, r in enumerate(results) if i >= st.MIN_PAGES]
    assert any(r is not None for _, r in late)
    for i, r in late:
        if i >= len(pages) or not i % 4:
            assert r is None


def test_bridge_replaces_page_bytes_by_run(chapter, monkeypatch):
    from services import extension_bridge_service as bridge
    pages, clean = chapter
    monkeypatch.setattr(st, "default_inpaint", _fill)
    decoded = [{"content": cv2.imencode(".png", p)[1].tobytes(), "content_type": "image/png"}
               for p in pages + clean]
    for chunk in (decoded[:12], decoded[12:24], decoded[24:]):
        bridge._without_site_stamp(chunk, "run-stamp-test")
    assert any(d["content_type"] == "image/png" and d["content"] != cv2.imencode(".png", pages[i])[1].tobytes()
               for i, d in enumerate(decoded[:len(pages)]))
    assert all(d["content"] == cv2.imencode(".png", p)[1].tobytes()
               for d, p in zip(decoded[len(pages):], clean))


def test_long_chapter_is_learned_from_a_sample(chapter, monkeypatch):
    pages, _ = chapter
    monkeypatch.setattr(st, "MAX_LEARN_PAGES", 32)
    long_chapter = pages + [p.copy() for p in pages]
    learned = st.learn(long_chapter)
    assert learned is not None and len(learned.crops) <= 32
    assert len(long_chapter) > 32
    assert any(o is not None for o in st.clean_chapter(long_chapter, inpaint=_fill))


def test_cleaned_page_bigger_than_the_image_cap_is_kept_as_downloaded(chapter, monkeypatch):
    pages, _ = chapter
    monkeypatch.setattr(st, "MAX_PNG_BYTES", 1000)
    images = [(cv2.imencode(".jpg", p)[1].tobytes(), ".jpg") for p in pages]
    monkeypatch.setattr(st, "default_inpaint", _fill)
    assert st.clean_images(images) == images


def test_a_learn_that_raises_is_not_retried_on_every_page(chapter, monkeypatch):
    pages, _ = chapter
    calls = []

    def boom(_pages):
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(st, "learn", boom)
    run = st.RunStamp()
    for p in pages:
        assert run.clean(cv2.imencode(".png", p)[1].tobytes()) is None
    assert len(calls) <= 3


def test_opaque_header_on_every_page_is_not_learned_as_a_stamp():
    pages = []
    for i in range(30):
        page = _page(i)
        cv2.putText(page, "HEADER", (20, 90), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (0, 0, 0), 12)
        pages.append(page)
    assert st.learn(pages) is None
    assert st.clean_chapter(pages, inpaint=_fill) == [None] * 30


def test_stamp_that_sits_a_few_pixels_differently_on_each_page_is_learned():
    pages = []
    for i in range(30):
        page = _page(i)
        ax, ay = st._anchors(W, H)[(3, 4, 5)[i % 3]]
        dx, dy = (i * 3) % 9 - 4, (i * 5) % 9 - 4
        roi = page[ay + dy:ay + dy + 210, ax + dx:ax + dx + 190].astype(np.int16)
        roi[_stamp()] += 40
        page[ay + dy:ay + dy + 210, ax + dx:ax + dx + 190] = np.clip(roi, 0, 255).astype(np.uint8)
        pages.append(page)
    learned = st.learn(pages)
    assert learned is not None and len(learned.hits) >= 25


def test_japanese_chapters_are_never_cleaned(chapter, monkeypatch):
    from services import sources_save_service as save
    pages, _ = chapter
    monkeypatch.setattr(st, "default_inpaint", _fill)
    images = [(cv2.imencode(".png", p)[1].tobytes(), ".png") for p in pages]
    assert save._without_site_stamp(images, "ja", True) is images
    assert save._without_site_stamp(images, "ja-JP", True) is images
    assert save._without_site_stamp(images, "zh", True) is not images
    assert save._without_site_stamp(images, "zh", False) is images


def test_pattern_repeating_at_one_spot_only_is_not_learned():
    pages = []
    for i in range(30):
        page = _page(i)
        ax, ay = st._anchors(W, H)[4]
        roi = page[ay:ay + 210, ax:ax + 190].astype(np.int16)
        roi[_stamp()] += 40
        page[ay:ay + 210, ax:ax + 190] = np.clip(roi, 0, 255).astype(np.uint8)
        pages.append(page)
    assert st.learn(pages) is None


def test_spot_that_the_learning_sample_misses_still_counts():
    pages = []
    for i in range(54):
        if i % 6 == 0:
            pages.append(_page(i))
        else:
            spot = 4 if i % 2 else (0 if i % 4 else 8)
            pages.append(_stamped(i, spot))
    assert st.learn(pages) is not None


def test_watermark_removal_is_on_per_source_unless_turned_off(chapter, isolated_db, monkeypatch):
    from services import sources_save_service as save
    from sources import store
    pages, _ = chapter
    monkeypatch.setattr(st, "default_inpaint", _fill)
    images = [(cv2.imencode(".png", p)[1].tobytes(), ".png") for p in pages]
    assert store.watermark_auto("comicx") is True
    assert save._without_site_stamp(images, "zh", None, "comicx") is not images
    store.set_watermark_auto("comicx", False)
    assert store.watermark_auto("comicx") is False and store.watermark_auto("other") is True
    assert save._without_site_stamp(images, "zh", None, "comicx") is images
    assert save._without_site_stamp(images, "zh", True, "comicx") is not images
    store.set_watermark_auto("comicx", True)
    assert store.watermark_auto("comicx") is True


FW = 1000


def _flat_art(seed: int) -> np.ndarray:
    # Blocks of pure black, pure white and mid grey: a chapter's art reaches both extremes at a corner.
    rng = np.random.default_rng(seed)
    base = rng.choice([0, 255, 90, 170], size=(FW // 20, FW // 20, 1)).astype(np.uint8)
    art = cv2.resize(np.repeat(base, 3, axis=2), (FW, FW), interpolation=cv2.INTER_NEAREST)
    return np.clip(art.astype(np.int16) + rng.integers(-3, 4, art.shape), 0, 255).astype(np.uint8)


def _overlay(art: np.ndarray) -> np.ndarray:
    page = art.astype(np.float32)
    y0, x0, size = FW - 280, 30, 220
    colour = np.zeros((size, size, 3), np.float32)
    cv2.circle(colour, (size // 2, size // 2), 60, (200, 200, 200), -1)
    region = page[y0:y0 + size, x0:x0 + size]
    page[y0:y0 + size, x0:x0 + size] = 0.6 * region + 0.4 * colour
    return page.astype(np.uint8)


@pytest.fixture(scope="module")
def corner_chapter():
    arts = [_flat_art(i) for i in range(30)]
    return arts, [_overlay(a) for a in arts]


def test_corner_stamp_is_learned_and_the_art_under_it_restored(corner_chapter):
    from scanlate import scanlate_stamp_fixed as fx
    arts, stamped = corner_chapter
    learned = fx.learn_fixed(stamped)
    assert learned is not None and learned.corner == 2
    done = 0
    for art, page in zip(arts, stamped):
        out = learned.apply(page)
        if out is None:
            continue
        done += 1
        changed = (out != page).any(axis=2)
        assert changed.sum() > 0.5 * 220 * 220
        assert not changed[:FW - 300].any() and not changed[:, 260:].any()
        before = np.abs(page.astype(int) - art.astype(int))[changed].mean()
        after = np.abs(out.astype(int) - art.astype(int))[changed].mean()
        assert after < before / 4
    assert done >= 25


def test_chapter_without_a_corner_stamp_is_not_touched(corner_chapter):
    from scanlate import scanlate_stamp_fixed as fx
    arts, _ = corner_chapter
    assert fx.learn_fixed(arts) is None
    assert st.clean_chapter(arts, inpaint=_fill) == [None] * len(arts)


def test_page_with_bright_art_under_the_corner_is_not_treated_as_stamped(corner_chapter):
    from scanlate import scanlate_stamp_fixed as fx
    arts, stamped = corner_chapter
    learned = fx.learn_fixed(stamped)
    clean = np.full((FW, FW, 3), 255, np.uint8)
    assert learned is not None and learned.apply(clean) is None


def test_run_learner_handles_a_corner_stamp(corner_chapter, monkeypatch):
    _, stamped = corner_chapter
    run = st.RunStamp()
    results = [run.clean(cv2.imencode(".png", p)[1].tobytes()) for p in stamped]
    assert any(r is not None for r in results[st.MIN_PAGES:])


def test_small_repeating_blob_is_not_a_corner_stamp():
    from scanlate import scanlate_stamp_fixed as fx
    pages = []
    for i in range(30):
        art = _flat_art(i)
        cv2.rectangle(art, (40, FW - 120), (110, FW - 60), (0, 0, 0), -1)
        page = art.astype(np.float32)
        page[FW - 120:FW - 60, 40:110] = 0.55 * page[FW - 120:FW - 60, 40:110] + 0.45 * 200
        pages.append(page.astype(np.uint8))
    assert fx.learn_fixed(pages) is None


def test_corner_stamp_with_mixed_page_heights(corner_chapter):
    from scanlate import scanlate_stamp_fixed as fx
    arts, stamped = corner_chapter
    short = [p[FW - 420:] for p in stamped[:6]]
    tiny = [p[FW - 100:] for p in stamped[:2]]
    learned = fx.learn_fixed(stamped + short + tiny)
    assert learned is not None
    assert all(learned.apply(p) is not None for p in short)
    assert all(learned.apply(p) is None for p in tiny)
    for p, art in zip(short, arts):
        out = learned.apply(p)
        changed = (out != p).any(axis=2)
        assert not changed[:-300].any()


def test_page_that_overshoots_the_learned_range_slightly_still_counts_as_stamped(corner_chapter):
    from scanlate import scanlate_stamp_fixed as fx
    _, stamped = corner_chapter
    learned = fx.learn_fixed(stamped)
    assert learned is not None
    page = stamped[0].copy()
    y0 = FW - learned.size
    region = np.nonzero(learned.mask)
    # 1% of the stamp's pixels land a little beyond the range: tail noise, not clean art.
    pick = np.random.default_rng(3).choice(len(region[0]), len(region[0]) // 100, replace=False)
    ys, xs = region[0][pick], region[1][pick]
    page[y0 + ys, xs] = np.clip(learned.high[ys, xs] + 25, 0, 255).astype(np.uint8)
    assert learned.is_stamped(page)


def test_clean_page_with_mostly_white_under_the_corner_is_not_stamped(corner_chapter):
    from scanlate import scanlate_stamp_fixed as fx
    _, stamped = corner_chapter
    learned = fx.learn_fixed(stamped)
    clean = stamped[0].copy()
    y0 = FW - learned.size
    clean[y0:, :learned.size][learned.mask] = 255
    assert learned is not None and not learned.is_stamped(clean)


def _with_block(seed: int, alpha: float, colour: int) -> np.ndarray:
    page = _flat_art(seed).astype(np.float32)
    y0, x0, size = FW - 280, 30, 220
    page[y0:y0 + size, x0:x0 + size] = (1 - alpha) * page[y0:y0 + size, x0:x0 + size] + alpha * colour
    return page.astype(np.uint8)


def test_solid_block_that_is_the_same_on_every_page_is_not_a_stamp():
    from scanlate import scanlate_stamp_fixed as fx
    assert fx.learn_fixed([_with_block(i, 1.0, 255) for i in range(30)]) is None


def test_faint_mark_is_not_learned_as_a_stamp():
    from scanlate import scanlate_stamp_fixed as fx
    assert fx.learn_fixed([_with_block(i, 0.1, 0) for i in range(30)]) is None


def test_clean_images_decodes_one_page_at_a_time_and_cleans_a_long_chapter(monkeypatch):
    images = [(cv2.imencode(".png", _overlay(_flat_art(i)))[1].tobytes(), ".png") for i in range(60)]
    monkeypatch.setattr(st, "MAX_LEARN_PAGES", 20)
    out = st.clean_images(images)
    assert len(out) == len(images) and sum(d != o[0] for (d, _), o in zip(out, images)) > 50


def test_stamp_over_drawn_detail_is_left_visible_rather_than_filled(chapter, monkeypatch):
    pages, _ = chapter
    learned = st.learn(pages)
    assert learned is not None
    index = next(i for i in range(len(pages)) if i % 4 and SPOTS[i % 3] == 0)
    x, y = st._anchors(W, H)[0]
    drawn = pages[index].copy()
    # Hair-like strokes across the whole frame, so the stamp's mask lies on detail.
    for k in range(0, 210, 4):
        cv2.line(drawn, (x, y + k), (x + 190, y + k + 6), (20, 20, 20), 1)
    assert st.remove_stamp(pages[index], learned, index, _fill) is not None
    assert st.remove_stamp(drawn, learned, index, _fill) is None
    monkeypatch.setattr(st, "BUSY_MASK_SHARE", 1.1)
    assert st.remove_stamp(drawn, learned, index, _fill) is not None

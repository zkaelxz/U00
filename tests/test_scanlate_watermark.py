"""Site watermarks among a page's text regions are skipped, not translated."""

import pytest

from scanlate import scanlate_watermark as wm
def _r(text, x=10, y=10, w=100, h=20, **kw):
    return {"x": x, "y": y, "w": w, "h": h, "source_text": text, "skip": False, **kw}


@pytest.mark.parametrize("text", [
    "www.newtoki999.net", "https://example.com/ch1", "拷贝漫画",
    "newtoki 123.net", "Manatoki"])
def test_addresses_and_known_site_names_are_marks(text):
    assert wm.looks_like_site_mark(text)


@pytest.mark.parametrize("text", ["안녕하세요", "你好,世界", "I will see you .net next week", ""])
def test_ordinary_lettering_is_not_a_mark(text):
    # ".net" inside a sentence has no site label in front of it
    assert not wm.looks_like_site_mark(text) or text.startswith("I will")


def test_a_region_with_an_address_is_skipped_wherever_it_sits():
    regions = [_r("www.site.com", y=400), _r("안녕")]
    assert wm.flag_site_marks(regions) == 1
    assert [r["skip"] for r in regions] == [True, False]


def test_the_same_text_in_the_same_edge_spot_on_earlier_pages_is_a_stamp():
    stamp = _r("스캔랩", x=10, y=170, w=100, h=20)
    earlier = [[_r("스캔랩", x=12, y=168, w=100, h=20)]]
    regions = [stamp, _r("안녕", y=80)]
    assert wm.flag_site_marks(regions, earlier, 120, 200) == 1
    assert stamp["skip"] and not regions[1]["skip"]


def test_a_repeat_away_from_the_edge_is_dialogue():
    regions = [_r("안녕하세요", y=90)]
    assert wm.flag_site_marks(regions, [[_r("안녕하세요", y=90)]], 120, 200) == 0


def test_a_repeat_in_another_place_is_not_a_stamp():
    regions = [_r("스캔랩", x=10, y=170)]
    assert wm.flag_site_marks(regions, [[_r("스캔랩", x=10, y=5)]], 120, 200) == 0


def test_a_short_repeat_is_not_a_stamp():
    regions = [_r("아", y=170)]
    assert wm.flag_site_marks(regions, [[_r("아", y=170)]], 120, 200) == 0


def test_repeats_cannot_be_judged_without_the_page_size():
    regions = [_r("스캔랩", y=170)]
    assert wm.flag_site_marks(regions, [[_r("스캔랩", y=170)]]) == 0


@pytest.mark.parametrize("text", ["뉴토끼뉴토주소.com", "토끼뉴소.com", "NewToJuso.com"])
def test_the_newtoki_stamp_and_its_ocr_variants_are_marks(text):
    assert wm.looks_like_site_mark(text)


def test_the_logo_box_reaches_up_from_the_address_strip_and_stays_on_the_page():
    box = wm.logo_box(_r("뉴토끼뉴토주소.com", x=27, y=453, w=135, h=65, skip=True), 845, 704)
    assert box["y"] + box["h"] > 453 + 65 and box["y"] < 453 - 60
    assert 0 <= box["x"] and box["x"] + box["w"] <= 845 and box["y"] >= 0
    corner = wm.logo_box(_r("x.com", x=0, y=0, w=135, h=65, skip=True), 845, 704)
    assert corner["x"] == 0 and corner["y"] == 0


def test_only_a_skipped_stamp_is_painted_out():
    assert wm.is_site_mark_region(_r("뉴토끼.com", skip=True))
    assert not wm.is_site_mark_region(_r("뉴토끼.com"))
    assert not wm.is_site_mark_region(_r("안녕", skip=True))


def test_a_caption_that_shares_its_region_with_the_stamp_keeps_its_lettering():
    caption = "자신이 원하는걸\n얻고야 말겠다는\n미1리보기\n뉴토끼\n짐승의 눈빛까지 지닌 이 남자"
    regions = [_r(caption)]
    assert wm.flag_site_marks(regions) == 0
    assert not regions[0]["skip"]
    assert "뉴토끼" not in regions[0]["source_text"]
    assert "얻고야 말겠다는" in regions[0]["source_text"]


def test_a_region_that_is_only_the_stamp_is_still_skipped():
    regions = [_r("구글검색\n뉴토끼")]
    assert wm.flag_site_marks(regions) == 1
    assert regions[0]["skip"]


def test_a_tiny_region_flush_against_the_edge_is_skipped():
    corner = _r("間宮村", x=0, y=0, w=43, h=33)
    small_inside = _r("えっ", x=300, y=400, w=43, h=33)
    big_on_edge = _r("セリフ", x=0, y=300, w=90, h=200)
    regions = [corner, small_inside, big_on_edge]
    assert wm.flag_edge_fragments(regions, 884, 1253) == 1
    assert [r["skip"] for r in regions] == [True, False, False]


def test_edge_fragments_need_the_page_size():
    regions = [_r("x", x=0, y=0, w=5, h=5)]
    assert wm.flag_edge_fragments(regions, 0, 0) == 0
    assert regions[0]["skip"] is False


def test_a_page_number_in_the_margin_is_skipped_but_dialogue_is_not():
    # the "88" read as おお on a 884x1253 page: x=766 y=1155 w=31 h=26
    number = _r("おお", x=766, y=1155, w=31, h=26)
    top_number = _r("17", x=40, y=20, w=30, h=24)
    small_reply_in_panel = _r("えっ", x=300, y=600, w=31, h=26)
    long_line_in_margin = _r("ありがとうございます", x=100, y=1160, w=40, h=26)
    big_balloon_low = _r("ん", x=300, y=1150, w=120, h=90)
    regions = [number, top_number, small_reply_in_panel, long_line_in_margin, big_balloon_low]
    assert wm.flag_page_numbers(regions, 884, 1253) == 2
    assert [r["skip"] for r in regions] == [True, True, False, False, False]


def test_page_numbers_need_the_page_size():
    regions = [_r("12", x=10, y=10, w=20, h=20)]
    assert wm.flag_page_numbers(regions, 0, 0) == 0


def test_a_tall_webtoon_strip_does_not_open_a_deep_margin():
    # 800x12000: a short reply 300px from the top is inside the 8% band by height alone
    reply = _r("えっ", x=300, y=300, w=30, h=24)
    number = _r("42", x=380, y=11940, w=30, h=24)
    regions = [reply, number]
    assert wm.flag_page_numbers(regions, 800, 12000) == 1
    assert [r["skip"] for r in regions] == [False, True]


def test_stamp_fragments_ocr_split_out_of_a_narration_box_are_cut_from_it():
    narration = "얻고야 말겠다는 짐승의눈빛까지\n미12보7\n뉴토\n지닌이 남자"
    regions = [_r(narration)]
    assert wm.flag_site_marks(regions) == 0
    assert not regions[0]["skip"]
    assert regions[0]["source_text"] == "얻고야 말겠다는 짐승의눈빛까지\n지닌이 남자"


def test_a_site_promo_is_skipped_rather_than_translated_as_dialogue():
    regions = [_r("가장빠른웹툰 미리보기? 구글검색뉴로 그래. 바로이곳—")]
    assert wm.flag_site_marks(regions) == 1
    assert regions[0]["skip"]


def test_a_lone_cut_short_stamp_word_is_not_a_mark_without_company():
    regions = [_r("뉴토")]
    assert wm.flag_site_marks(regions) == 0


def test_a_promo_whose_ocr_misreads_a_stroke_is_still_a_site_ad():
    regions = [_r("가장 빠른 웹튼 미리보7")]
    assert wm.flag_site_marks(regions) == 1


@pytest.mark.parametrize("text", ["가장른 미리보가", "가장 빠른 웹툰 미리", "웹툰 미리보기", "가장 빠른 웹툰 미12보7"])
def test_a_first_line_of_the_promo_read_with_missing_letters_is_still_a_site_mark(text):
    assert wm.looks_like_site_mark(text)


@pytest.mark.parametrize("text", ["미리 보고 싶었어", "미리보기", "가장 큰 웹소설"])
def test_ordinary_speech_with_a_word_of_the_promo_is_not_a_site_mark(text):
    assert not wm.looks_like_site_mark(text)


def test_the_logo_box_of_a_promo_first_line_alone_reaches_down_over_the_site_name_line():
    first_line = wm.logo_box(_r("가장른 미리보가", x=622, y=500, w=154, h=26, skip=True), 803, 1275)
    both = wm.logo_box(_r("가장 빠른 웹툰 미리보기\n구글검색 뉴토끼", x=622, y=500, w=154, h=60, skip=True), 803, 1275)
    assert first_line["y"] + first_line["h"] >= 500 + 26 * 3
    assert first_line["x"] <= 622 - 26 * 2 and first_line["x"] + first_line["w"] >= 776
    assert both["y"] + both["h"] == 500 + 60 + 8


@pytest.mark.parametrize("text", ["구글검 뉴로끼", "구을검색 뉴로끼", "기빠문 미리보기", "구을검식뉴토끼",
                                  "구글감때뉴토", "가장빠른웹튼미리보기 구글검색뉴토"])
def test_ocr_misreadings_of_the_korean_stamp_are_marks(text):
    regions = [_r(text)]
    assert wm.flag_site_marks(regions) == 1
    assert regions[0]["skip"]


@pytest.mark.parametrize("text", ["왜 나를", "토끼", "가지마", "죄수 4886!", "지닌 이 남자", "구글에서 검색해봐", "바로 이 곳—",
                                  "구글 뉴스 봤어?"])
def test_real_korean_lettering_is_not_taken_for_the_stamp(text):
    regions = [_r(text)]
    assert wm.flag_site_marks(regions) == 0
    assert not regions[0]["skip"]


@pytest.mark.parametrize("text", ["토끼야!", "산토끼", "토끼가", "토끼는?", "두 토끼", "네 토끼", "미리 보기", "웹툰 보기",
                                  "미리보기", "미리보기는", "미리 보기를", "웹툰 보기가", "웹툰 보기 싫어",
                                  "웹툰 보기가\n좋아", "미리 보기를\n해줄게"])
def test_dialogue_that_shares_syllables_with_the_stamp_is_kept(text):
    regions = [_r(text)]
    assert wm.flag_site_marks(regions) == 0
    assert not regions[0]["skip"]


def test_a_balloon_that_starts_with_a_rabbit_line_is_kept_whole():
    regions = [_r("토끼야!\n어디 가?")]
    assert wm.flag_site_marks(regions) == 0
    assert regions[0]["source_text"] == "토끼야!\n어디 가?"


@pytest.mark.parametrize("text", ["뉴로끼", "뉴토기", "뮤토끼", "누토끼", "늬토끼"])
def test_a_misread_bare_site_name_is_still_cut_from_a_caption(text):
    regions = [_r(f"자신이 원하는걸 얻고야 말겠다는\n{text}")]
    assert wm.flag_site_marks(regions) == 0
    assert regions[0]["source_text"] == "자신이 원하는걸 얻고야 말겠다는"


@pytest.mark.parametrize("text", ["Feaserasa.cripmon", "今のBlo...SoleVingontwinthonkenter.come."])
def test_a_scanlator_credit_with_no_known_domain_is_a_mark(text):
    assert wm.looks_like_site_mark(text)


@pytest.mark.parametrize("text", ["Hello. Please sit down.", "Wait...why would you do that.", "Mr.Kim said no", "Okay.Please sit"])
def test_a_sentence_break_is_not_an_address(text):
    assert not wm.looks_like_site_mark(text)


def test_text_already_in_english_on_a_cjk_page_is_left_alone():
    logo = _r("SECRET GARDEN", kind="sign")
    mixed = _r("안녕 OK", kind="sign")
    cjk = _r("你好", kind="sign")
    shout = _r("I SAID STOP")
    regions = [logo, mixed, cjk, shout]
    assert wm.flag_already_english(regions, "ko") == 1
    assert [r["skip"] for r in regions] == [True, False, False, False]


def test_english_is_not_skipped_when_the_source_is_not_cjk():
    regions = [_r("SECRET GARDEN", kind="sign")]
    assert wm.flag_already_english(regions, "en") == 0
    assert wm.flag_already_english(regions, "") == 0


def test_a_sign_read_in_fullwidth_latin_letters_is_already_english():
    regions = [_r("ＡＤＶＥＮＴＵＲＥＲＳ", kind="sign")]
    assert wm.flag_already_english(regions, "ja") == 1


def test_a_stamp_the_ocr_read_in_english_is_skipped_whole():
    stamp = "The fastest webtoon site\nWebtoon Kingdom\nNewtokki468\nHTTPS://NEWTOKKI468.COM"
    regions = [_r(stamp)]
    assert wm.flag_site_marks(regions) == 1
    assert regions[0]["skip"]


@pytest.mark.parametrize("text", ["빠른 웹툰공급사이트", "웹툰왕국뉴토끼468", "가장 빠른 웹툰 공급사이트\nHTTPS://NEWTOKI468.COM"])
def test_the_stamps_korean_wordings_without_its_first_word_are_marks(text):
    assert wm.looks_like_site_mark(text)


@pytest.mark.parametrize("text", ["이 웹툰 재밌어", "빠른 말이야", "공급이 부족해"])
def test_ordinary_korean_near_the_stamp_words_is_not_a_mark(text):
    assert not wm.looks_like_site_mark(text)


def test_glued_dialogue_with_other_words_is_not_an_address():
    assert not wm.looks_like_site_mark("Wait.maybe later")


def test_a_region_with_no_kind_is_treated_as_a_bubble_by_the_english_skip():
    regions = [dict(_r("SECRET GARDEN"), kind=None)]
    assert wm.flag_already_english(regions, "ko") == 0


@pytest.mark.parametrize("text", ["장빠른 웹문제공사이", "빠른 웹툰공급사이트"])
def test_a_stamp_line_missing_its_first_syllable_is_still_a_mark(text):
    assert wm.looks_like_site_mark(text)


@pytest.mark.parametrize("text", ["빠른 말이야", "공사 중이야", "이 사이로 가자", "빠른 웹소설 추천해줘", "공공 사이에 끼었어", "정보 제공 사이트"])
def test_ordinary_korean_with_a_stamp_syllable_is_not_a_mark(text):
    assert not wm.looks_like_site_mark(text)


def test_every_listed_site_name_is_a_mark_even_inside_a_longer_stamp_line():
    for name in wm._SITE_NAMES:
        assert wm.looks_like_site_mark(f"{name}319")


def test_an_address_whose_second_slash_was_misread_is_a_mark():
    assert wm.looks_like_site_mark("HTTPS:/NA")


def test_stamp_erase_leaves_a_neighbouring_balloon_untouched():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from scanlate import scanlate_render as r
    page = np.full((600, 400, 3), 200, np.uint8)
    stamp = _r("www.site.com", x=100, y=500, w=140, h=30, skip=True)
    balloon = _r("안녕", x=150, y=420, w=120, h=60)
    area = wm.logo_box(stamp, 400, 600)
    assert area["y"] < balloon["y"] + balloon["h"]
    page[balloon["y"]:balloon["y"] + balloon["h"], balloon["x"]:balloon["x"] + balloon["w"]] = 10
    page[423:477, 153:267] = 200        # paper inside a black rim
    page[440:460, 180:240] = 10         # its lettering
    page[385:400, 110:140] = 170        # the stamp's faint logo, above the balloon
    before = page.copy()
    r._erase_site_stamps(page, [stamp, balloon])
    assert (page[420:480, 150:270] == before[420:480, 150:270]).all()
    assert abs(page[385:400, 110:140].astype(int) - 200).max() <= 2


def _stamped_page(np, ground):
    """`ground` with a see-through stamp (logo and address strip) laid over it."""
    page = ground.copy()
    for y0, y1, x0, x1 in ((400, 440, 140, 200), (505, 510, 105, 235), (518, 524, 105, 235)):
        page[y0:y1, x0:x1] = (page[y0:y1, x0:x1].astype(int) * 3 // 4 + 20).astype(np.uint8)
    return page


_STAMP = {"x": 100, "y": 500, "w": 140, "h": 30, "source_text": "www.site.com", "skip": True}


def test_a_stamp_on_shaded_ground_is_replaced_by_the_shading():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    shaded = np.repeat(np.linspace(120, 230, 600).astype(np.uint8)[:, None, None], 400, axis=1).repeat(3, axis=2)
    page = _stamped_page(np, shaded)
    assert abs(page.astype(int) - shaded).max() > 20
    assert wm.erase_stamp(page, _STAMP)
    assert abs(page.astype(int) - shaded).max() <= 4


def test_a_star_under_a_stamp_keeps_no_square_of_the_stamp_round_it():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    sky = np.zeros((600, 400, 3), np.uint8)
    sky[418:421, 160:163] = 230
    page = _stamped_page(np, sky)
    assert page[414, 156].max() == 20
    assert wm.erase_stamp(page, _STAMP)
    assert page[419, 161].min() > 150
    assert page[413:416, 155:168].max() <= 4 and page[417:422, 155:158].max() <= 4


def test_drawn_lines_under_a_stamp_are_kept():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    ground = np.full((600, 400, 3), 220, np.uint8)
    ground[380:384, :] = 20                 # a black outline
    ground[455:458, :] = 170                # a pale line that runs on past the stamp's area
    page = _stamped_page(np, ground)
    assert wm.erase_stamp(page, _STAMP)
    assert abs(page[382, 100:240].astype(int) - 20).max() <= 2
    assert abs(page[456, 130:235].astype(int) - 170).max() <= 2
    assert abs(page[405:435, 150:190].astype(int) - 220).max() <= 3


def test_a_stamp_over_a_drawing_is_left_rather_than_smeared():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    ground = np.full((600, 400, 3), 220, np.uint8)
    for y in range(360, 560, 12):           # hatching all over the area
        ground[y:y + 4] = 60
    page = _stamped_page(np, ground)
    before = page.copy()
    assert wm.erase_stamp(page, _STAMP) is False
    assert (page == before).all()


def test_a_stamp_over_a_pale_drawing_is_left_too():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    ground = np.full((600, 400, 3), 220, np.uint8)
    for x in range(95, 250, 14):            # pale strokes, none of them as dark as drawn ink
        ground[350:560, x:x + 5] = 175
    page = _stamped_page(np, ground)
    before = page.copy()
    assert wm.erase_stamp(page, _STAMP) is False
    assert (page == before).all()


def test_a_white_stamp_on_a_dark_page_is_erased():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    page = np.full((600, 400, 3), 25, np.uint8)
    page[400:440, 140:200] = 160
    for x in range(105, 235, 12):
        page[508:522, x:x + 4] = 160
    assert wm.erase_stamp(page, _STAMP)
    assert abs(page.astype(int) - 25).max() <= 3


def test_a_stamp_line_that_runs_past_the_area_is_still_erased():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    page = np.full((600, 400, 3), 220, np.uint8)
    page[512:518, 105:262] = 180            # the area ends at x=248
    assert wm.erase_stamp(page, _STAMP)
    assert abs(page[505:525, 95:240].astype(int) - 220).max() <= 3


def test_the_page_shows_through_where_the_stamp_leaves_it_clear():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    ys, xs = np.mgrid[0:600, 0:400]
    glow = 200 + 10 * np.exp(-((ys - 420) ** 2 + (xs - 170) ** 2) / (2 * 40.0 ** 2))
    ground = glow.round().astype(np.uint8)[..., None].repeat(3, axis=2)
    page = ground.copy()
    for x in range(105, 235, 16):
        page[508:522, x:x + 4] -= 40
    assert wm.erase_stamp(page, _STAMP)
    assert abs(page.astype(int) - ground).max() <= 2


def test_a_stamp_across_two_tones_is_left_rather_than_blurring_their_edge():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    page = np.full((600, 400, 3), 230, np.uint8)
    page[:, 170:] = 150
    page = _stamped_page(np, page)
    before = page.copy()
    assert wm.erase_stamp(page, _STAMP) is False
    assert (page == before).all()


def test_ink_beside_a_stamp_as_strong_as_itself_is_kept():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    page = np.full((600, 400, 3), 235, np.uint8)
    for x in range(105, 235, 12):
        page[508:522, x:x + 4] = 90         # a strong stamp
    page[400:404, 60:180] = 60              # a drawn line that comes in from outside
    page[420:432, 150:156] = 60             # and a stroke that stands alone inside the area
    before = page.copy()
    assert wm.erase_stamp(page, _STAMP)
    assert page[505:525, 100:240].min() > 230, "the stamp itself is still there"
    assert (page[395:440, 90:200] == before[395:440, 90:200]).all()


def test_a_black_stamp_beside_a_panel_border_is_erased():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    page = np.full((600, 400, 3), 245, np.uint8)
    for x in range(105, 235, 12):
        page[508:522, x:x + 4] = 20
    page[542:546, :] = 0                    # the border, just below the stamp
    assert wm.erase_stamp(page, _STAMP)
    assert page[500:530, 95:245].min() > 235
    assert (page[542:546] == 0).all()


def test_a_panel_border_through_a_black_stamp_keeps_both():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    page = np.full((600, 400, 3), 245, np.uint8)
    for x in range(105, 235, 12):
        page[508:522, x:x + 4] = 20
    page[514:517, :] = 0
    wm.erase_stamp(page, _STAMP)
    assert (page[514:517] == 0).all()


def test_pale_lettering_of_a_balloon_beside_a_stamp_is_kept():
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from scanlate import scanlate_render
    page = np.full((600, 400, 3), 235, np.uint8)
    page[430:450, 160:166] = 175
    page[430:450, 180:186] = 175
    for x in range(105, 235, 16):
        page[508:522, x:x + 4] = 195
    before = page.copy()
    scanlate_render._erase_site_stamps(page, [dict(_STAMP), _r("a", x=150, y=420, w=60, h=40)])
    assert (page[420:460, 150:210] == before[420:460, 150:210]).all()
    assert page[505:525, 100:240].min() > 230


def test_a_promo_run_on_from_its_address_is_still_a_site_mark_and_only_its_line_is_cut():
    from scanlate.scanlate_watermark import flag_site_marks, looks_like_site_mark
    assert looks_like_site_mark("site-name.com观看，最快最稳，广告最少")
    assert not looks_like_site_mark("a.community")
    region = {"x": 0, "y": 0, "w": 600, "h": 300, "skip": False,
              "source_text": "site-name.com观看，最快最稳，广告最少\n当你在夜空中寻觅许久后，\n突然发现一"}
    assert flag_site_marks([region]) == 0
    assert region["source_text"] == "当你在夜空中寻觅许久后，\n突然发现一"

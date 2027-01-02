"""
scanlate_tuning.py -- the tunable numbers of the Scanlate pipeline, in one place.

The values were set against the synthetic-page bench (`python -m
tools.scanlate_bench`); its `--set NAME=VALUE` tries
another value for one run without editing this file. Pipeline code reads them
as `scanlate_tuning.NAME` at call time, never as a default argument, so an
override reaches the next page.
"""

# --- Bubble detection, OpenCV heuristic (scanlate_detect.detect_bubbles_cv) ---
# A bubble's inside is at least this light, whatever Otsu picks on a dark page. Faint coloured
# lettering greys to about 178-188, so a lower floor counts it as paper and the balloon as empty;
# above about 185 scanned paper starts dropping out and plain balloons shrink (bench, kind "colour").
CV_LIGHT_FLOOR = 183
# Dark lines are thickened by this many pixels before the light regions are
# labelled, so a scan's broken, anti-aliased outline still closes a bubble off.
CV_SEAL_PX = 1
# A balloon shaded grey inside is found by retrying at this level when nothing
# is as light as CV_LIGHT_FLOOR; at least this share of the rim of the region it
# finds must be darker than CV_GREY_RIM_LEVEL (a drawn outline), or it is a patch
# of art fading out, which a blur leaves lighter than any outline.
CV_GREY_PAPER_FLOOR = 110
CV_GREY_RIM_LEVEL = 80
CV_GREY_RIM_DARK_SHARE = 0.7
CV_MIN_AREA_FRAC = 0.0015
CV_MAX_AREA_FRAC = 0.2
CV_MAX_ASPECT = 12.0
CV_MIN_FILL = 0.55              # region area / its bounding box: bubbles are convex-ish
# Outline length over its convex hull's: line art crossing a white panel cuts
# deep notches into it, while a balloon's outline (tail included) stays smooth.
CV_MAX_RAGGEDNESS = 1.3
# A burst balloon's rim is a ring of hairline spikes, which reads as ragged; it is a balloon when
# there are many notches all round and the outline with them filled in is an oval.
CV_BURST_MIN_NOTCHES = 12
CV_BURST_NOTCH_PX = 3
CV_MIN_W = 25
CV_MIN_H = 18
# Share of the inside that is lettering: an empty white shape is artwork.
CV_MIN_INK = 0.015
# Lettering keeps clear of a bubble's outline; screentone, hatching and line
# art reach it. The rim is the outer CV_RIM_FRAC of the way to the centre.
CV_RIM_FRAC = 0.25
CV_MAX_RIM_INK = 0.02
# The box around everything dark inside, over the region's area: lettering is
# a block in the middle, line art on a white panel is spread across it.
CV_MAX_INK_SPREAD = 0.75
# A region with no lettering is kept only as an empty balloon: oval (this IoU
# with the ellipse fitted to it) and this much lighter than the ring just
# outside its outline.
CV_EMPTY_OVAL_IOU = 0.9
CV_EMPTY_CONTRAST = 40

# --- Bubble detection, ML model (scanlate_detect.detect_bubbles_ml) ---
ML_CONFIDENCE = 0.25
# A lettering box the model scores from this up to ML_CONFIDENCE is kept when it is a cell of a
# form beside a kept one (scanlate_box_merge._form_cells): the four labels of one form on S library
# p68 scored 0.15-0.31.
ML_FORM_CELL_CONFIDENCE = 0.1
# Two boxes are one balloon when they overlap this much (IoU), or when the
# smaller lies this far inside the larger: the model reports a balloon and the
# text inside it as separate classes.
ML_MERGE_IOU = 0.5
ML_MERGE_CONTAINED = 0.8
ML_MERGE_CONTAINED_LARGE = 0.5
ML_MERGE_LARGE_RATIO = 4.0

# --- Fragments of one balloon (scanlate_box_merge.merge_fragment_boxes) ---
# Two boxes of one class are one region when the smaller lies this far inside
# the other: the model draws stacked, partly overlapping boxes on one balloon.
FRAGMENT_OVERLAP = 0.4
# Lettering outside balloons in a line (a vertical title read as one box per character) is one
# region when they share this much of the narrower one's extent across the
# line and the gap between them is under FRAGMENT_GAP of that narrower
# extent. A real balloon's outline keeps two neighbouring balloons further apart.
FRAGMENT_ALIGNED = 0.6
FRAGMENT_GAP = 0.3
# A ruled line between two cells of a form (scanlate_box_merge._ruled_line_between) is at least this much
# darker than the paper, runs across at least RULE_SPAN of the area the two boxes cover, and is
# broken by no gap over RULE_MAX_GAP_PX. The rules on S library p68 are about 25-60 levels darker
# than their grey cells.
RULE_CONTRAST = 15
RULE_SPAN = 0.8
RULE_MAX_GAP_PX = 3
# A small balloon that the model gave only its lettering's box, beside a caption
# (scanlate_box_merge._beside_captions): the caption is at least OWN_BALLOON_LENGTH_RATIO times as long, since the
# letters of a title have a white rim each, which looks the same, and are alike in size, and
# the balloon's paper ends within OWN_BALLOON_REACH of the lettering's width round it. It covers OWN_BALLOON_MIN_SHARE
# of the lettering's box or more, and OWN_BALLOON_ROUNDNESS of its hull; a gap in a drawing is ragged. The one on the
# test pages covers 0.83 and 0.95; the boxes that belong together there reach 0.33 and 0.48.
OWN_BALLOON_LENGTH_RATIO = 2.0
OWN_BALLOON_REACH = 0.6
OWN_BALLOON_MIN_SHARE = 0.6
OWN_BALLOON_ROUNDNESS = 0.9

# --- Two balloons in one box (scanlate_joined_balloons.split_joined_balloons) ---
# One balloon is nowhere narrower between two of its lines than round them. A box is cut where its
# paper narrows to this share or less.
JOINED_BALLOON_MAX_WAIST = 0.89
# ... and the notch there is NECK times as deep as the balloon's OTHER_NOTCHES-th deepest notch elsewhere;
# one within SAME_NOTCH of the balloon's size (the root of its area) from the cut is the cut's own.
JOINED_BALLOON_NECK = 2.0
JOINED_BALLOON_OTHER_NOTCHES = 4
JOINED_BALLOON_SAME_NOTCH = 0.2
JOINED_BALLOON_WORK_SIDE = 320
# Two balloons far into each other are cut from notch to notch instead: both at least NOTCH of the balloon's
# size deep, any other at most OTHER_NOTCH as deep, their distance at most NOTCH_WAIST of the smaller lobe's
# reach, and at least NOTCH_SIDE of each text on its own side. Tails and points narrower than THIN of the size
# are left out.
JOINED_BALLOON_NOTCH = 0.1
JOINED_BALLOON_THIN = 0.2
JOINED_BALLOON_OTHER_NOTCH = 0.65
JOINED_BALLOON_NOTCH_WAIST = 0.75
JOINED_BALLOON_NOTCH_SIDE = 0.8
JOINED_BALLOON_TIGHT_TRIM = 0.2
# Two text boxes sharing this much of the smaller are the same lines.
JOINED_BALLOON_SAME_TEXT = 0.3
JOINED_BALLOON_TEXT_TRIM = 0.12
# A text with at least INSIDE of its area in the balloon's box is the balloon's; one with less, down to
# ACROSS, is lettering drawn over the balloon's edge.
JOINED_BALLOON_TEXT_INSIDE = 0.75
JOINED_BALLOON_TEXT_ACROSS = 0.3
# The balloon's ground: a text's median below DARK_GROUND is a dark balloon; paper is within TONE of the
# ground, or at least LIGHT.
JOINED_BALLOON_DARK_GROUND = 110
JOINED_BALLOON_TONE = 40
JOINED_BALLOON_LIGHT = 215
# A balloon's paper covers at least MIN_RING of the band round its text, RING of the text's short side
# wide; a text with less lies on the art beside the balloon.
JOINED_BALLOON_RING = 0.25
JOINED_BALLOON_MIN_RING = 0.6

# Two boxes touching or this close (as a share of the narrower one's width, or
# height when stacked) are the columns of one balloon when this share of each
# lies inside the one balloon found around them.
BALLOON_COLUMN_GAP = 0.6
BALLOON_COLUMN_INSIDE = 0.7
# Columns of one balloon line up: side by side they share most of their height, stacked most of
# their width. Two soft-edged balloons that overlap form one white region, and boxes offset
# diagonally from each other were taken for columns of it and merged into one box.
BALLOON_COLUMN_MIN_ALIGN = 0.5
# The smaller of two boxes taken for columns of one balloon is at least this share of the larger's area.
BALLOON_COLUMN_MIN_AREA = 0.5
# ...unless it is this share as wide across as the other (a short last column or line of one balloon).
BALLOON_COLUMN_SAME_ACROSS = 0.8
# Most of the pair's crop edge may not be balloon interior; more means the fill leaked out onto page paper.
BALLOON_COLUMN_MAX_LEAK = 0.2
BALLOON_COLUMN_VIEW_PADS = (0.3, 0.6, 1.0)
# A sound effect larger than this share of the page is display lettering (a cover title) whose
# erase left a blotchy patch on real pages, so it stays untouched rather than risk a smear.
SFX_AUTO_MAX_PAGE_SHARE = 0.03
# The same for one letter of a sound effect in kana: a word of two such letters is under the limit above, but
# erasing it blurred the people it was drawn across.
SFX_MAX_LETTER_PAGE_SHARE = 0.008
# As many boxes with the same single kana are a crowd's shout spread over the picture, not stray letters.
LONE_KANA_CROWD = 3
# A word this short round one of those is a second reading of the same letters; a longer line is speech.
LONE_KANA_WORD = 3
# As many lone letters round a box are strewn over the picture; one or two can be strokes of the art misread.
SCATTERED_KANA_MIN = 3
# The gap between two panels: frame lines this dark and paper this light, each along so much of a box.
GUTTER_FRAME_MAX_GRAY = 110
GUTTER_PAPER_MIN_GRAY = 200
GUTTER_MIN_SHARE = 0.95
GUTTER_MAX_WIDTH_SHARE = 0.05
SFX_START_MAX_PX = 120
# Margin kept clear of a sound effect's box edge, as a share of its width and height, so the
# lettering does not touch the ribbon or label's rim.
SFX_BOX_INSET = 0.1
# A balloon interior covering this share of its box means the box lies within
# the balloon (there is no outline in it to spare).
BALLOON_FILLS_BOX = 0.9
# Gaps (px) tried when closing a shout balloon's spikes into one band, and the least share of the box the
# paper inside that band must cover; spike spacing scales with the page.
BALLOON_SPIKE_CLOSE_PX = (9, 13, 17, 21, 25)
BALLOON_SPIKE_MIN_AREA = 0.3
# Separate marks that must lie outside the spike ring: a burst has a spike each, while a plain box's
# border (with any lettering fused into it) is one or two.
BALLOON_SPIKE_MIN_STROKES = 12
# A spike is at least this many px, this much longer than wide, within this angle of pointing away
# from the centre; this share of the marks outside the ring must be such spikes.
BALLOON_SPIKE_MIN_PX = 6
BALLOON_SPIKE_ELONGATION = 2.5
BALLOON_SPIKE_MAX_TILT_DEG = 30
BALLOON_SPIKE_RADIAL_SHARE = 0.7
# A mark outside the ring that is no spike and at least this long (px) may be lettering, so the ring is
# rejected; shorter ones are erased along with the inside.
BALLOON_SPIKE_LETTER_PX = 12
# Below this share of a box, outside paper is a speck, not a measurable surround.
BALLOON_OUTSIDE_MIN_SHARE = 0.01
# Tone this much darker than a balloon's paper, joined to it through a neck under this share of its own
# width, is the page's tone outside a gap in the outline (scanlate_balloons._leaked_tone).
BALLOON_TONE_DROP = 15
BALLOON_TONE_MIN_SHARE = 0.01
BALLOON_TONE_NECK = 0.5
# A dark patch with a disc this wide (px) inside it is art or the outside of the balloon, not a
# stroke of lettering.
BALLOON_STROKE_MAX_PX = 6
# Lettering drawn with a thin pure-white halo on a tone or dark ground (the halo is the only
# thing tying it to a balloon): the halo is at least this light and no wider than this many px
# from edge to centre, and the strokes it rings are no thicker than BALLOON_STROKE_MAX_PX.
BALLOON_HALO_LEVEL = 225
BALLOON_HALO_MAX_PX = 5
# Haloed lettering counts only within this many px of the balloon's interior.
BALLOON_HALO_REACH_PX = 14
# The page this many px beyond the box is looked at to tell a dark patch that is the outside of the
# balloon from heavy lettering cut by the box edge, and how close in grey the two must be.
BALLOON_OUTSIDE_LOOK_PX = 3
BALLOON_OUTSIDE_LIKE = 40
# Grey art beside a balloon counts as outside it when it survives an opening of
# this size: screentone's grey fringes round its dots do not, and lettering that
# touches screentone would otherwise be left half-erased.
ERASE_FLAT_TONE_PX = 7
# Ink or tone at least this many px across, reaching the box edge, is art the
# balloon is drawn over, not lettering joined to its outline: a burst outline
# is thinner than this.
ERASE_SOLID_ART_PX = 11

# --- Region kinds (scanlate_balloons.classify_text_regions) ---
# A box at least this share light (gray above the level) is a balloon or a
# caption box rather than lettering on the art.
CLASSIFY_LIGHT_LEVEL = 200
CLASSIFY_MIN_LIGHT_SHARE = 0.55
# A box this much filled by an outlined balloon interior is a balloon whatever its shade.
CLASSIFY_BALLOON_FILL = 0.5
# A light interior ringed by a dark outline that fills this much of its box is a burst or spiky
# balloon: its points leave art in the box's corners, so it fills less than CLASSIFY_BALLOON_FILL.
CLASSIFY_BURST_MIN_FILL = 0.3
# The kind_confidence of a region whose kind came from the ML detector's balloon class.
CLASSIFY_DETECTOR_KIND_CONFIDENCE = 0.8
# Same-size short balloons in one row that are page furniture (buttons, ribbons), not dialogue.
FURNITURE_ROW_MIN = 3
# A light box whose darkest 1% is no darker than this holds grey lettering only. Pale
# dialogue and floating text reach 106-155 too, so a grey box is a watermark only when OCR read
# nothing from it.
STAMP_MIN_INK_FLOOR = 90
# A box this small, touching two of the page's edges (a corner), is a site's mark or a page number
# mark, not dialogue: its sides are at most this share of the page's smaller side, and it lies
# within CORNER_MARK_EDGE_PX of each of the two edges.
CORNER_MARK_MAX_SIDE_SHARE = 0.08
CORNER_MARK_EDGE_PX = 4
# A sign or art caption whose characters are this share of the page's width or more is a title or a big
# effect. Narration set loose on the art reached 11% on the test pages.
TITLE_MIN_GLYPH_SHARE = 0.18
# A magazine's margin print lies within this share of the page's width from the side and is this much
# taller than wide. Within MARGIN_REACH_SHARE of it come a gap of clean paper and then the panels' edge,
# each at least this share of the page's height: over 0.99 and 0.87 beside every blurb on the test pages.
MARGIN_BLURB_WIDTH_SHARE = 0.10
SURE_BALLOON_CONFIDENCE = 0.7
THIN_COLUMN_MIN_ASPECT = 5
MARGIN_BLURB_MIN_ASPECT = 1.5
MARGIN_REACH_SHARE = 0.04
MARGIN_GAP_MIN_HEIGHT_SHARE = 0.9
PANEL_EDGE_MIN_HEIGHT_SHARE = 0.7
# A box this much of the page's height tall that starts in the margin is margin print, whatever it was joined with.
MARGIN_JOINED_MIN_HEIGHT_SHARE = 0.5
# The magazine's name lies within this share of the page's height from the top and is this much wider than tall.
HEADER_HEIGHT_SHARE = 0.08
HEADER_MIN_ASPECT = 2
HEADER_MAX_HIRAGANA_SHARE = 0.35
# The panels' top edge below it: balloons and figures that rise over it cut it to 0.6 on the test pages.
PANEL_EDGE_MIN_WIDTH_SHARE = 0.55
MARGIN_GAP_TOLERANCE = 60
# Below this the brightest part of the page is art, so a dark page has no paper to compare with.
MARGIN_PAPER_MIN_GRAY = 200
# Taller than this is a scrolling strip, which has story text in its white margins.
MAGAZINE_PAGE_MAX_ASPECT = 2
# A dark balloon with white lettering: the box is mostly dark pixels of one flat tone with a
# minority of light lettering. Tuned on a flat dark-brown balloon. A busy ground stays a sign; white
# lettering on a flat dark-grey wall is indistinguishable from this by pixels and is read as a balloon.
CLASSIFY_DARK_GRAY = 130
CLASSIFY_DARK_BALLOON_MIN_SHARE = 0.5
CLASSIFY_DARK_BALLOON_MAX_SPREAD = 13
CLASSIFY_DARK_BALLOON_LIGHT_SHARE = (0.08, 0.27)
# Black is not a balloon's tone: white lettering on a black panel is a sound effect or a caption.
CLASSIFY_DARK_BALLOON_MIN_TONE = 60
# A text box in a dark balloon is looked at with this share of its size added on each side, to find
# the balloon's inside: it must cover at least BOX_COVER of the box (a box may stick out a few pixels
# past the outline), be at least SOLIDITY of its convex hull, and have RING_LIGHT of the pixels just
# outside it light, which is the outline.
CLASSIFY_OUTLINE_SEARCH_PAD = 1.5
CLASSIFY_OUTLINE_BOX_COVER = 0.85
CLASSIFY_OUTLINE_RING_LIGHT = 0.5
# Gaps in a thin outline up to twice this wide are closed before its inside is traced.
CLASSIFY_OUTLINE_SEAL_PX = 4
# The inside is near black (real balloons read 8-13): purple-outlined lettering on mid-grey, whose
# outline passes every other test, read 70.
CLASSIFY_OUTLINE_MAX_TONE = 40
# A balloon that fades from near black to grey has a median above that, but each row of it is even:
# the middle of a row's pixels sit within this many levels of the row's median.
CLASSIFY_OUTLINE_GRADIENT_ROW_SPREAD = 8
# A near-black balloon's lettering is erased flat, only inside its inside shrunk by this share of
# its smaller side so the rim stays; lettering is what is this much lighter than the balloon's tone,
# grown by GLOW_PX for its glow.
DARK_BALLOON_ERASE_INSET = 0.06
DARK_BALLOON_LETTERING_ABOVE = 45
DARK_BALLOON_GLOW_PX = 6
# The erase's retry on a near-black balloon the strict check rejects treats light marks that lie wholly inside the
# box shrunk by this share of each side as lettering; the rim and outline touch that edge.
DARK_BALLOON_RETRY_INSET = 0.12
# Text in a near-black balloon keeps this far from its outline.
DARK_BALLOON_TEXT_MARGIN_PX = 14
# A part of a near-black balloon narrower than this share of its width or height is its tail or a
# bump, no room for text.
DARK_BALLOON_TAIL_SHARE = 0.4
# A see-through grey or brown balloon inside a light outline: no lighter than MAX_TONE, with at least MIN_SHARE of
# its inside within SPREAD of its tone; its lettering, the glow round that and the art behind it take the rest.
TINTED_BALLOON_MAX_TONE = 190
TINTED_BALLOON_SPREAD = 12
TINTED_BALLOON_MIN_SHARE = 0.6
# The detector's box takes in a burst's points and the part that a bright picture shows through.
TINTED_BALLOON_BOX_COVER = 0.6
# Its lettering differs from its tone by at least MARK_CONTRAST; what is this close to the lettering and more
# than GLOW_CONTRAST off the tone is the lettering's soft halo.
TINTED_BALLOON_MARK_CONTRAST = 45
TINTED_BALLOON_GLOW_PX = 16
TINTED_BALLOON_GLOW_CONTRAST = 4
# Light marks at the page's edge are a cut balloon's own lettering while their strokes are no thicker than this
# share of its smaller side; hair or a face that crosses it there is.
CUT_LETTERING_MAX_STROKE = 0.1
# In the middle of a balloon, a tone darker than this is easier to read in white than in black.
BALLOON_WHITE_TEXT_BELOW = 117
# A light balloon on a black panel: one light area fills at least this share of the box's middle half
# (real ones read 0.72 and 0.93), is at least this much paper rather than ink (0.90 and 0.96), and holds
# at least this many separate ink marks (15 and 15). The marks keep out a dark balloon with one heavy
# glyph, whose own holes number a few, so a white balloon with only a character or two is not caught.
PAPER_BALLOON_MIN_CENTRE = 0.6
PAPER_BALLOON_MIN_SOLID = 0.8
PAPER_BALLOON_MIN_MARKS = 8
PAPER_BALLOON_MARK_PX = 4
# A dark balloon's outline is often less convex (a tail, a bump); the erase stays inside the inset.
DARK_BALLOON_SOLIDITY = 0.80
# Lettering on dark, busy art is first guessed to be a sound effect. Once it
# is read, a sound effect is a few big characters: more characters than this,
# or more lines, is a caption or sign on the art and is translated like one.
SFX_MAX_CHARS = 12
SFX_MAX_LINES = 2
# A guessed sign (kind confidence at or below the first value) whose lettering mask covers more
# than the second share of its box is art the detector boxed (a boot, a face), not lettering:
# real lettering leaves paper showing between the strokes. Measured on 615 real regions: the
# four mistaken boxes cover 85.5-95.5%.
ART_SIGN_MAX_CONFIDENCE = 0.5
ART_SIGN_MIN_MASK_SHARE = 0.85
# A box wider than this many times its height is a caption strip (real lettering over art, as
# #108's was); the boxes taken for a boot or an effect were tall.
ART_SIGN_MAX_ASPECT = 2.0

# --- Narration box trim (scanlate_regions.trim_to_lettering) ---
# A caption box the detector stretched over a watermark is cut back to the
# lettering when the lettering sits off-centre by this share of the box width.
TRIM_OFF_CENTRE = 0.1
# Ink is darker than the darkest shade plus this share of the way to the median.
TRIM_INK_LEVEL = 0.25
# Lettering columns closer than this share of the box height are one block.
TRIM_BRIDGE = 0.25

# --- Text direction (scanlate_regions.estimate_text_orientation) ---
# Lettering this many times wider than tall is horizontal, as tall as wide
# vertical; anything squarer goes by its widest gap.
ORIENTATION_ASPECT = 1.8

# --- Panels (scanlate_panels.detect_panels) ---
# Gutters are anything within this many gray levels of the page's margin.
PANEL_PAPER_MARGIN = 15

# --- Reading order (scanlate_regions.analyze_page_regions) ---
# Japanese manga reads right to left; Chinese manhua and Korean manhwa left to right.
RIGHT_TO_LEFT_LANGUAGES = ("ja",)
# Two regions share a row when their vertical overlap is at least this share
# of the shorter one; otherwise the higher one is read first.
READING_ROW_OVERLAP = 0.3

# --- OCR crop (scanlate.ocr_box_region) ---
OCR_INSET_FRAC = 0.10
OCR_INSET_MIN = 4
OCR_INSET_MAX = 15
# Pixels added round the detector box before a reader other than Tesseract reads the crop (gate
# run on 263 crops: no inset, a small pad, read the text a 10% inset had cut off).
OCR_PAD_PX = 6
# A padded read below this confidence on a box that could be a site watermark is checked against the
# old inset read: the pad garbled the watermarks' text (confidence 0.72 to 0.84, against 0.85 to 0.99
# inset), which hid them from the site-mark and grey-stamp rules, while real dialogue the pad
# recovered read at 0.95.
OCR_WATERMARK_RECHECK_CONF = 0.9
# For these backends, a crop whose paper varies by more than this (standard
# deviation, gray levels) is a noisy scan and is denoised before OCR; a clean
# crop is not. Tesseract and manga-ocr read the noisy crops better as they are.
OCR_DENOISE_BACKENDS = ("paddle",)
OCR_DENOISE_MIN_NOISE = 3.0

# --- Typesetting (scanlate_render) ---
# A column or line of the source lettering thinner than this share of the
# thickest is punctuation, not a glyph row, and is left out of its size.
LETTERING_RUN_OF_LARGEST = 0.6
# The English starts at the source lettering's size (column width or line
# height) times this, kept within START_MIN..START_MAX, and shrinks until it
# fits, down to SMALLEST; DEFAULT when the lettering can't be measured. The
# render only shrinks, so a start below what the balloon holds leaves small
# words floating in it: 1.6 lets the text fill a roomy balloon, and the fit
# plus the sibling rule below keep a cramped one from outgrowing its neighbours.
TYPESET_FONT_PER_SOURCE_PX = 1.6
TYPESET_DEFAULT_FONT_PX = 18
# With no measurable lettering the start size is this share of the box's short
# side (never below DEFAULT), so a big balloon starts big.
TYPESET_UNMEASURED_PER_BOX_SIDE = 0.11
TYPESET_START_MIN_PX = 12
TYPESET_START_MAX_PX = 50
# A balloon box with at least this share of its area inside another is a piece of that balloon, not a
# neighbour tucked against it (scanlate_render._clear_of_neighbouring_balloons).
TYPESET_NEIGHBOUR_INSIDE = 0.5
# Room kept between the texts of two such balloons, as a share of the smaller one's shorter side.
TYPESET_NEIGHBOUR_GAP = 0.08
# A box set in its rectangle is cut clear of a neighbour only if that costs at most this share of its
# width or height, and by the vertical cut unless the horizontal one is smaller by more than the margin.
TYPESET_NEIGHBOUR_MAX_CUT = 0.4
TYPESET_NEIGHBOUR_PREFER_VERTICAL = 0.1
TYPESET_KO_MAX_PER_BOX_SIDE = 0.17
# Korean English starts at the source lettering's size, not 1.6 times it: a Korean syllable block is
# wide for its height and the capitals are not, so the same pixel size reads about twice as big in
# English. Gate review: dark balloons drawn at 1.1 to 1.3 times the source looked too big beside base.
TYPESET_KO_FONT_PER_SOURCE_PX = 1.0
# Floating Korean lettering of at most this many letters is a sound word, sized from its own lettering.
SHORT_SOUND_WORD_LETTERS = 4
# Lettering whose block takes less than GROW_BELOW_FILL of its box starts the
# English larger, by up to GROW_MAX times, so a short line fills its balloon.
TYPESET_GROW_BELOW_FILL = 0.25
TYPESET_GROW_MAX = 1.8
TYPESET_SMALLEST_PX = 8
TYPESET_MIN_READABLE_PX = 10
# Below this height English is hard to read, so a word too wide for its
# balloon is hyphenated before the text shrinks past it.
TYPESET_COMFORT_PX = 13
# Text set in a balloon shape takes at most this share of its area (the lines' widths times the line height over
# the area; a round balloon with four short lines is about 0.2, a tall oval packed edge to edge about 0.65), and a
# hyphenated fit is kept only if whole words fit no more than this ratio smaller.
TYPESET_MAX_FILL = 0.45
TYPESET_HYPHEN_GAIN = 1.25
# Width factors tried, in order, when a bubble's text fits only under the comfortable size: the lettering is laid out in
# the balloon stretched by 1/factor and drawn back squeezed, so it cannot leave the balloon. Empty = off (a TypesetStyle with squeeze=False also turns it off). A squeezed fit
# is kept only if it reaches the comfortable size and its ink share (stretched) stays within the second value.
TYPESET_SQUEEZE_FACTORS: tuple = (0.92, 0.85)
TYPESET_SQUEEZE_MAX_FILL = 1.0
# English that fits its balloon at no size ran on over the art below it. Small letters inside the balloon can be zoomed
# in on; a text over the drawing spoils both. Sizes and width factors tried for it, in order.
TYPESET_LAST_RESORT_PX = (8, 7, 6)
TYPESET_LAST_RESORT_FACTORS = (0.92, 0.85, 0.75)
# Halo behind lettering over art: how textured the cleaned area must be, the median luma
# below which the lettering is light, and how strong the glow is.
HALO_MIN_TEXTURE = 8.0
# Lettering is over art only if the strip this wide round its box is textured as well; smooth fill all
# round it means a balloon the outline finder missed.
HALO_RING_PX = 12
HALO_LIGHT_TEXT_BELOW = 150
HALO_STRENGTH = 0.85
# How far the glow leans from the background colour toward the contrasting one (0 to 1).
HALO_SHADOW = 0.7
HALO_TINT = 0.25
# Source glow round light lettering (saturation 0-255): the strokes are at least INK_MIN bright and
# under INK_MAX_SAT saturated; the glow is the ring within REACH_PX of them that is at least MIN_SAT
# saturated, covers 30% of the ring and beats the wider ground's saturation by SAT_GAP, so coloured
# art alone is not read as a glow. GLOW_TINT leans harder than HALO_TINT: the colour is the look.
HALO_GLOW_INK_MIN = 200
HALO_GLOW_INK_MAX_SAT = 60
HALO_GLOW_MIN_INK_PX = 30
HALO_GLOW_REACH_PX = 4
HALO_GLOW_MIN_SAT = 90
HALO_GLOW_MIN_RING_PX = 40
HALO_GLOW_SAT_GAP = 50
HALO_GLOW_TINT = 0.55
# Light lettering has a dark edge of its own when its ring is this much darker (HSV value) than the ground beyond.
HALO_EDGE_GAP = 40
# Corner against centre brightness that marks a box as a balloon on other ground, not floating text.
HALO_BALLOON_CONTRAST = 80
# The middle of such a balloon is plain fill; more grey variation there than this is a picture.
HALO_FILL_MAX_TEXTURE = 25.0
# A sign's English is wrapped to where its original lettering stood when that spans under this share
# of the box, padded by LETTERING_BOX_PAD each side; marks over the share are the rim or art.
LETTERING_BOX_MAX_SHARE = 0.85
LETTERING_BOX_PAD = 0.2
LETTERING_BOX_PAD_Y = 0.06
LETTERING_BOX_MAX_MARK_SHARE = 0.25
# Space between lines, and between the text and a balloon's outline.
# English is lettered in a few sizes: NORMAL is this share of the page width, SMALL and BIG are
# multiples of it, and LAST (of SMALL, never under MIN_READABLE) is the floor a text that does not fit
# even at SMALL falls to. A text whose source lettering is under SMALL_BELOW of the page's median takes
# SMALL, over BIG_ABOVE takes BIG. Boxes within JOINED_GAP of their short side share one size.
TYPESET_STEP_PER_PAGE_WIDTH = 0.030
TYPESET_STEP_SMALL = 0.8
TYPESET_STEP_BIG = 1.4
TYPESET_STEP_LAST = 0.8
TYPESET_STEP_SMALL_BELOW = 0.75
TYPESET_STEP_BIG_ABOVE = 1.4
TYPESET_STEP_JOINED_GAP = 0.25
TYPESET_LINE_GAP_PX = 4
TYPESET_OUTLINE_MARGIN_PX = 2
# A drawing in a balloon is at least this big and solid; smaller or thinner marks are what an erase left.
BALLOON_DRAWING_CONTRAST = 60
BALLOON_DRAWING_MIN_PX = 14
BALLOON_DRAWING_MIN_FILL = 0.25
BALLOON_DRAWING_GAP_PX = 3
# Of the balloon's room must be left, or what stands out is its tone or hatching and not a drawing.
BALLOON_DRAWING_MIN_ROOM = 0.7
# English counts as running out of its room past this many pixels: a slanted letter or a rounded line end sticks
# out by less and harms nothing.
TYPESET_OVERFLOW_PX = 4
# Floating lettering whose English fits its box only under this size may use the blank paper round the box.
FLOATING_ROOM_BELOW_PX = 16
# How far, on each side, as a share of the box's longer side.
FLOATING_ROOM_MAX_SHARE = 0.5
FLOATING_ROOM_STEP_PX = 4
# A box this many times taller than wide held a column of letters.
FLOATING_ROOM_COLUMN = 1.5
FLOATING_ROOM_LONG_COLUMN = 3
# How sure the page reader is of an outline it guesses from the picture, and of a sign that blends into the art
# round it: the library keeps these, not the rules.
GUESSED_OUTLINE_CONFIDENCE = 0.6
ON_ART_SIGN_CONFIDENCE = 0.5
# Of its own width that a long column drawn on the picture gains on each side when its text is tiny.
FLOATING_COLUMN_WIDER = 0.6
# The room must let the letters grow this much before English is set over the art its original stood on.
FLOATING_OVER_ART_MIN_GAIN = 1.15
# Of the box that such English takes, once the balloons beside it are cut off.
FLOATING_BOX_MIN_SHARE = 0.7
# Of the ground under the line ends outside such a box, darker than the box's own: more is a drawing or a frame.
FLOATING_END_MAX_INK = 0.03
# Blank paper is this even, noise of a saved picture included.
FLOATING_ROOM_PAPER_SPREAD = 20
# A mark no larger, with no more than this share of such marks in the square round it, is a leftover speck.
FLOATING_ROOM_SPECK_PX = 24
FLOATING_ROOM_SPECK_VIEW_PX = 61
FLOATING_ROOM_SPECK_SHARE = 0.004
# In a balloon with a notch, lobe or tail, each line keeps this share of its lettering's height
# clear of the outline on both sides; with the outline margin alone, one long line ran from edge to
# edge of a round lobe. Ovals get none: there it only shrank text that already fitted.
TYPESET_SIDE_PAD_EM = 0.25
# Text whose line ends come within RIM_CLEAR_EM letter heights of the outline is set again with these wider
# paddings (lobed balloons, round ones) when that keeps its size: a line running to the rim reads as cramped
# (owner, 2027-01-02), but padding every balloon made most of them wrap to more lines for no gain.
TYPESET_RIM_CLEAR_EM = 0.5
TYPESET_WIDE_SIDE_PAD_EM = 0.6
TYPESET_OVAL_SIDE_PAD_EM = 0.75
# Lettering is followed when the angle at which its ink lines up into the sharpest rows is
# between MIN and MAX degrees and lines it up at least MIN_GAIN times better than level
# does; a flatter slant is scan noise and a steeper one is a vertical column. A mark
# touching the box edge is outline or art when longer than GLYPH_MAX_OF_BOX of the box, and
# so is a long mark more than LINE_MIN_ELONGATION times longer than thick anywhere in it.
# The tilted text may leave the balloon by at most MAX_OUTSIDE_SHARE of its ink, else it
# is set level.
TILT_MIN_DEG = 10.0
TILT_MAX_DEG = 45.0
TILT_MIN_GAIN = 1.25
# At TILT_MAX_DEG itself: level and vertical lettering reached 2.26 there on the test pages, a line that
# does slant that far 2.5 to 6.
TILT_END_MIN_GAIN = 2.5
TILT_MIN_INK_PX = 40
TILT_MIN_CHARS = 3
TILT_GLYPH_MAX_OF_BOX = 0.4
TILT_LINE_MIN_ELONGATION = 8.0
TILT_MAX_OUTSIDE_SHARE = 0.005

# --- Cleanup (scanlate_inpaint) ---
# A balloon whose paper (gray levels, among the lighter half of its pixels)
# varies by no more than this is flat white, and is repainted in one colour.
INPAINT_FLAT_PAPER_STD = 6.0
# Paper further than the halo from any lettering that is darker than the rest by
# more than SHADE_DEPTH, in more than this share of its pixels, is sky, cloud or
# tone, not paper: whitening it printed a hard-edged white box. Real balloons
# measured 0 to 0.01 there, a sky 0.15.
INPAINT_FLAT_PAPER_MAX_SHADED = 0.05
INPAINT_FLAT_PAPER_SHADE_DEPTH = 6

# --- OCR line layout (ocr_layout) ---
# A line thinner than this share of a larger line beside it is furigana. Ruby
# is about half the base glyph, and its box is padded, so 0.6 separates it
# from a base line while leaving small narration (which has no larger
# neighbour) alone.
FURIGANA_MAX_THICKNESS_RATIO = 0.6


def reads_right_to_left(language: str, media_type: str | None = None) -> bool:
    """A title typed manga reads right to left in any language (a Chinese or Korean translation of a
    Japanese manga keeps its layout, as the reader's pages already do); otherwise the language decides."""
    return media_type == "manga" or language in RIGHT_TO_LEFT_LANGUAGES


def apply_overrides(values: dict) -> None:
    """Sets each NAME to VALUE (strings, as typed on a command line), converted
    to the type the value already has. ValueError for an unknown name or a
    value that does not convert."""
    module = globals()
    for name, raw in values.items():
        if not name.isupper() or name not in module:
            raise ValueError(f"Unknown scanlate_tuning value: {name}")
        current = module[name]
        try:
            if isinstance(current, bool):
                value = str(raw).lower() in ("1", "true", "yes", "on")
            elif isinstance(current, tuple):
                value = tuple(v.strip() for v in str(raw).split(",") if v.strip())
            else:
                value = type(current)(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name}: {raw!r} is not a {type(current).__name__}") from exc
        module[name] = value

# --- Lettering on a pale band over busy art (scanlate_inpaint._strokes_on_a_line) ---
# When the lettering mask covers more than this share of a sign's box the paper-relative cut-off
# is reading the art as lettering (a white caption band set over black-and-white art).
LINE_ONLY_MASK_SHARE = 0.85
# A glyph is a dark mark (below INK_LEVEL) of at least MIN_AREA pixels, MIN_SPAN to MAX_SPAN (a
# share of the crop height) across, whose 9 px ring is at least RING_PALE_SHARE paper (at or
# above PAPER_LEVEL).
LINE_INK_LEVEL = 140
LINE_PAPER_LEVEL = 200
LINE_RING_PALE_SHARE = 0.6
LINE_GLYPH_MIN_AREA = 6
LINE_GLYPH_MIN_SPAN = 5
LINE_GLYPH_MAX_SPAN = 0.4
# The line is fitted through glyphs of at least ANCHOR_AREA; it needs MIN_GLYPHS of them
# spread over MIN_LENGTH_IN_GLYPHS glyph heights, and a glyph joins it within REACH heights.
LINE_ANCHOR_AREA = 25
# and at least ANCHOR_THICKNESS thick both ways: thin stripes of hatching are not letters.
LINE_ANCHOR_THICKNESS = 4
LINE_MIN_GLYPHS = 4
LINE_MIN_LENGTH_IN_GLYPHS = 3.0
LINE_REACH = 0.5
# The strip the English is set in is the lettering line closed over its gaps (CLOSE glyph heights)
# and widened (MARGIN glyph heights) so the text has a little air round it.
LINE_CORRIDOR_CLOSE = 2.5
LINE_CORRIDOR_MARGIN = 1.0
# Dark marks up to SPECK_MAX_OF_GLYPH of a glyph across that lie within SPECK_REACH glyph heights
# of the line are leftovers of the lettering and are erased with it.
LINE_SPECK_MAX_OF_GLYPH = 0.6
LINE_SPECK_REACH = 1.0
# The English is started at this share of the original glyph size: the strip is one glyph high,
# and the typesetter's own start size (set for the whole box) does not shrink into it.
LINE_TEXT_SIZE_OF_GLYPH = 1.0

# Lettering joined to a balloon's outline is ringed by the balloon's paper; art beside the
# outline is not. A joined mark is kept only when this share of its surrounding ring is interior.
BALLOON_JOINED_RING_PX = 3
BALLOON_JOINED_INSIDE_SHARE = 0.6

# A balloon's interior must fill this share of its bottom row for the page's bottom edge to count as cutting it.
CUT_BALLOON_EDGE_SHARE = 0.3

# A detector box under this confidence that holds no outlined balloon is a guess at lettering on the art.
GUESS_MAX_CONFIDENCE = 0.5

# A guess is read only when something in it is built like lettering (scanlate_text_gate): a connected part
# whose stroke is this share of its longer side (hatching is thinner, a leaf or a shadow thicker) and this
# many times as long as the part's diagonal (a straight line is 1). So few straight strokes can still be
# kana (い, シーン, ハッハッハッ), so they pass on their width alone. Parts under MIN_PART px are specks, a crop with
# a side under MIN_SIDE px is too small to judge and is read, and a cut that makes less or more of the crop
# ink than this shows nothing. Set so that no lettering a person can read is turned away.
TEXT_GATE_MIN_STROKE = 0.05
TEXT_GATE_MAX_STROKE = 0.5
TEXT_GATE_MIN_BEND = 1.1
TEXT_GATE_FEW_PARTS = 20
TEXT_GATE_MIN_PART = 6
TEXT_GATE_MIN_SIDE = 16
TEXT_GATE_MIN_INK = 0.01
TEXT_GATE_MAX_INK = 0.75

# A balloon region with this share of its box inside a bigger one, and a text that is part of the bigger one's, is the
# same lettering read twice (scanlate_regions.drop_read_again_fragments).
READ_AGAIN_OVERLAP = 0.5
# A text of at least this many characters that starts or ends a longer one's, in a box with this share inside
# the longer one's, is one balloon boxed twice. Short replies that repeat a word ("No" beside "No, I won't")
# are shorter than this and stay apart.
READ_AGAIN_PARTIAL_MIN_CHARS = 4
READ_AGAIN_PARTIAL_OVERLAP = 0.3
# A sign or caption box that has the balloon's text as its head or tail stands for the balloon only when this
# share of the balloon's box lies inside it.
READ_AGAIN_COVERED_SHARE = 0.9


# The coloured rim of a dark balloon (scanlate_halo.rim_colour): a band this wide just outside its inside,
# of which at least BRIGHT_SHARE is lighter than MIN_VALUE (0-255), the same colour to within MAX_SPREAD per
# channel, with at least MIN_CHROMA between its strongest and weakest channel (a grey or white rim has none).
# The lettering gets a glow of that colour at RIM_GLOW (0 to 1).
RIM_BAND_PX = 6
RIM_MIN_PX = 200
RIM_MIN_VALUE = 120
RIM_BRIGHT_SHARE = 0.4
RIM_MAX_SPREAD = 45
RIM_MIN_CHROMA = 40
RIM_GLOW = 0.8

# After a region's lettering is erased, bits of it that are still on flat ground are painted out (scanlate_mopup).
# A pixel is a leftover when its grey is more than DEVIATION from the ground's median; the ground is flat
# when leftovers are at most MAX_SHARE of the area, and a leftover patch larger than MAX_PATCH_SHARE of it
# is art or a real mark, so then nothing is painted. Painted patches grow by GROW_PX to take their soft edge.
MOPUP_DEVIATION = 10
MOPUP_MAX_SHARE = 0.15
MOPUP_MAX_PATCH_SHARE = 0.08
MOPUP_GROW_PX = 2
# Leftovers count only this close to the pixels the erase changed: ghosts sit beside the strokes it painted out.
MOPUP_REACH_PX = 14
MOPUP_MIN_AREA_PX = 400
# An untouched mark longer than this, in px and as a share of the area's short side, is a drawing, not a
# dot, stroke or character of lettering the erase missed.
MOPUP_SPECK_PX = 24
MOPUP_SPECK_SHARE = 0.35
# A small face drawn in a balloon lost the part of its hair that was in reach: a missed letter or heart lies in
# reach with at least this share of itself.
MOPUP_BESIDE_SHARE = 0.5

# Censor bars and mosaic (scanlate_censor). A bar is one dark tone with straight edges, at least MIN_SIDE px
# thick so that no pen line is one, either stretched or a block of a middling share of the page, with no
# lettering in it (a dark narration box has some) and with art on two sides (a black panel or gutter has none).
CENSOR_BAR_MAX_LEVEL = 40
CENSOR_BAR_MAX_SPREAD = 6.0
CENSOR_BAR_MIN_SIDE = 11
CENSOR_BAR_MIN_STRETCH = 2.5
CENSOR_BLOCK_MIN_SHARE = 0.0005
CENSOR_BLOCK_MAX_SHARE = 0.03
CENSOR_EDGE_SLACK_PX = 2
CENSOR_BAR_STRAIGHT_SHARE = 0.85
CENSOR_BAR_MAX_LIGHT = 0.01
CENSOR_BAR_LIGHT_PIXELS = 12
CENSOR_BOX_SLACK_PX = 8
CENSOR_AROUND_PX = 10
CENSOR_BAR_MAX_DARK_AROUND = 0.35
CENSOR_BUSY_SPREAD = 9
# A mosaic is flat square cells on one grid: the change between neighbouring pixels falls on lines CELLS px
# apart and nowhere else (GRID: how far past chance), the cells keep to one tone (RESIDUAL) and differ from
# their neighbours by more than STEP. Screentone has two lines to a dot and one tone throughout.
CENSOR_MOSAIC_CELLS = (4, 4.5, 5, 5.5, 6, 6.5, 7, 7.5, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24)
CENSOR_MOSAIC_MIN_CELLS = 4
CENSOR_MOSAIC_MIN_SIDE = 32
CENSOR_MOSAIC_STEP = 8
CENSOR_PAPER_LEVEL = 245
CENSOR_MOSAIC_GRID = 0.5
CENSOR_MOSAIC_RESIDUAL = 6
CENSOR_MOSAIC_MIN_FILL = 0.5


# A caption lettered smaller than this may use the blank ground round its box, if that sets it this much larger.
CAPTION_READABLE_PX = 16
CAPTION_ROOM_MIN_GAIN = 1.25
# What surrounds the room on the copy a trial lettering is drawn on.
CAPTION_TRIAL_PAD_PX = 8

# Lettering that the page's dark ink measures under this share of what the text mask measures is coloured or pale:
# its English starts from the mask's size.
INK_MEASURE_MIN_OF_MASK = 0.6

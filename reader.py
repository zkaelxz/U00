"""
reader.py -- renders the interactive Reader view: raw text with ruby
annotations (pinyin/furigana) above each word, English translation
alongside, and click-to-define popups. All definition/reading data is
precomputed in Python and baked into the HTML as JSON, so the
in-browser interactivity (click a word -> see its definition) is pure
client-side JS with no round-trip back to the server needed.

The React Reader page shows it in an iframe (services/reader_service.py).
"""

import json
import re
import types
import html


THEMES = {
    "light": {"bg": "#fafafa", "fg": "#1a1a1a", "sub": "#444", "border": "#e5e5e5",
              "hover": "#ffe9a8", "active": "#ffd35c", "rt": "#595959"},
    "sepia": {"bg": "#f4ecd8", "fg": "#3a3226", "sub": "#5b5040", "border": "#ddd0b4",
              "hover": "#e8d9a8", "active": "#dcc37a", "rt": "#5b5040"},
    "dark":  {"bg": "#1c1c1e", "fg": "#e8e8ea", "sub": "#b0b0b6", "border": "#3a3a3e",
              "hover": "#4a4320", "active": "#6b5d20", "rt": "#9a9aa0"},
}

FONT_STACKS = {
    "system": "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    "serif": "Georgia, 'Songti SC', 'SimSun', serif",
    "sans-serif": "'Helvetica Neue', Arial, 'PingFang SC', sans-serif",
    "monospace": "'SF Mono', Consolas, monospace",
}


def _json_for_script(value) -> str:
    """JSON that is safe inside an inline <script>: no `</script>`, `<!--`
    or HTML-significant characters, and no U+2028/U+2029 line terminators.
    The escapes are valid JSON/JS string escapes, so the value is unchanged."""
    return (json.dumps(value, ensure_ascii=False)
            .replace("&", "\\u0026").replace("<", "\\u003c")
            .replace(">", "\\u003e").replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029"))


# Every word is its own <ruby> element with an onclick, so a line this long
# makes a page of megabytes that takes seconds to build and the browser longer
# to lay out; no subtitle line comes near it, so it is a pasted wall of text,
# which reads as plain text.
MAX_ANNOTATED_LINE_CHARS = 20_000
# A page holds up to 200 lines, so the per-line cap alone still allows
# megabytes of markup; past this total the remaining lines are plain too.
# Ordinary pages (200 paragraphs of ~1,000 characters) fit well inside it.
MAX_ANNOTATED_PAGE_CHARS = 200_000


def _row_layout_css(c_border: str, c_sub: str, font_size: int, line_height: float, en_size: int,
                    prose: bool = False) -> str:
    """Source beside translation, except on a phone-wide iframe, which cannot
    hold two columns of text side by side. Prose stacks them with the English
    as the main text, with no rule between paragraphs."""
    if prose:
        return f"""
  .line-row {{ display: flex; flex-direction: column; gap: 6px; padding: 0 0 1.2em; }}
  .en-text {{ order: -1; font-size: {int(font_size * 0.9)}px; line-height: 1.8; }}
  .raw-text {{ font-size: {en_size}px; line-height: 1.8; color: {c_sub}; }}"""
    return f"""
  .line-row {{ display: flex; gap: 24px; align-items: flex-start;
              padding: 14px 0; border-bottom: 1px solid {c_border}; }}
  .raw-text {{ flex: 1.2; font-size: {font_size}px; line-height: {line_height}; }}
  .en-text {{ flex: 1; font-size: {en_size}px; line-height: 1.6; color: {c_sub};
             padding-top: 6px; }}
  @media (max-width: 600px) {{
    .line-row {{ flex-direction: column; gap: 4px; }}
    .en-text {{ padding-top: 0; }}
  }}"""


# chunk_novel_text splits after these and strips the space that followed, so
# a Korean chunk that ends with one needs it back; a chunk cut at the length
# limit lands mid-word, where a space would split the word.
_SPLIT_ENDS = tuple(".!?…～。！？")


def _join_source(pieces, source_language):
    if source_language != "ko":
        return "".join(pieces)
    text = ""
    for piece in pieces:
        text += (" " if text.endswith(_SPLIT_ENDS) else "") + piece
    return text


def _join_paragraphs(lines, paragraph_ends, source_language="zh"):
    """One line per paragraph (the first line's idx and start, the last's end),
    so a novel reads as prose instead of as numbered chunks. A page edge that
    cuts a paragraph just shows the part on this page."""
    joined, group = [], []
    for ln in lines:
        group.append(ln)
        if ln.idx in paragraph_ends or ln is lines[-1]:
            joined.append(types.SimpleNamespace(
                idx=group[0].idx, start=group[0].start, end=group[-1].end,
                zh=_join_source([g.zh or "" for g in group], source_language),
                en=" ".join(g.en.strip() for g in group if (g.en or "").strip())))
            group = []
    return joined


# Editing happens in the host page: the frame's CSP allows no network, so a
# pencil click only tells the parent which line to open.
_EDIT_SCRIPT = """function editLine(lineId) {
    const row = document.querySelector('[data-line-id="' + lineId + '"]');
    const en = row ? row.querySelector('.en-text').textContent : '';
    parent.postMessage({ baiheReader: 'edit', lineId: lineId, en: en }, '*');
  }"""

_EDIT_CSS = """.edit-btn { border: none; background: rgba(128,128,128,.25); border-radius: 50%; width: 28px;
              height: 28px; cursor: pointer; flex-shrink: 0; margin-top: 6px; color: inherit; }
  .edit-btn:hover { filter: brightness(0.92); }"""


def _show_css(font_size: int) -> str:
    """The host's Both / English / Original choice, set on <body> by a message. Showing English alone
    makes it the main text, since in the two-column layout it is the small side."""
    return f"""body[data-show="en"] .raw-text, body[data-show="raw"] .en-text {{ display: none; }}
  body[data-show="en"] .en-text {{ font-size: {int(font_size * 0.9)}px; line-height: 1.8; color: inherit; padding-top: 0; }}"""


# The host page reloads the frame while a translation adds English, which resets
# the scroll; it needs the position out beforehand and puts it back after.
# `selecting` lets it hold the reload while text is highlighted.
_SCROLL_SCRIPT = """let scrollQueued = false;
  function reportScroll() {
    if (scrollQueued) return;
    scrollQueued = true;
    requestAnimationFrame(function () {
      scrollQueued = false;
      const sel = window.getSelection();
      parent.postMessage({ baiheReader: 'scroll', y: window.scrollY, selecting: !!sel && !sel.isCollapsed }, '*');
    });
  }
  window.addEventListener('scroll', reportScroll);
  document.addEventListener('selectionchange', reportScroll);
  window.addEventListener('message', function (e) {
    const m = e.data;
    if (e.source === parent && m && m.baiheReader === 'restore' && typeof m.y === 'number') window.scrollTo(0, m.y);
    if (e.source === parent && m && m.baiheReader === 'show' && ['both', 'en', 'raw'].includes(m.mode)) document.body.dataset.show = m.mode;
  });"""


_NAME_CATEGORIES = ("person_name", "courtesy_name")


def _term_kind(term: dict) -> str:
    return "name" if term.get("category") in _NAME_CATEGORIES else "term"


def _term_matchers(terms):
    """(english_regex, english_lookup, source_lookup) for the glossary terms the
    Reader highlights. The earlier term wins when two share a text, and longer
    texts are tried first so "Auntie Wang" is not cut at "Auntie"."""
    english, source = {}, {}
    for t in terms or ():
        if not isinstance(t.get("id"), int):
            continue
        en = (t.get("term_translation") or "").strip()
        zh = (t.get("term_original") or "").strip()
        if len(en) >= 2:
            english.setdefault(en.casefold(), t)
        if zh:
            source.setdefault(zh.casefold(), t)
    pattern = None
    if english:
        alts = "|".join(re.escape(k) for k in sorted(english, key=len, reverse=True))
        pattern = re.compile(r"(?<!\w)(?:" + alts + r")(?!\w)", re.IGNORECASE)
    return pattern, english, source


def _term_mark(text: str, term: dict, tag: str = "mark") -> str:
    return (f'<{tag} class="term term-{_term_kind(term)}" data-term-id="{int(term["id"])}" '
            f'onclick="termClick({int(term["id"])})">{html.escape(text)}</{tag}>')


def _highlight_english(text: str, matcher) -> str:
    pattern, english, _ = matcher
    if pattern is None:
        return html.escape(text)
    out, last = [], 0
    for m in pattern.finditer(text):
        out.append(html.escape(text[last:m.start()]))
        out.append(_term_mark(m.group(0), english[m.group(0).casefold()]))
        last = m.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


_TERM_CSS = """mark.term, span.term { cursor: pointer; border-radius: 4px; padding: 0 2px; color: inherit; }
  .term-name { background: rgba(59,130,246,.14); border-bottom: 1px dotted rgb(59,130,246); }
  .term-term { background: rgba(249,115,22,.16); border-bottom: 1px dotted rgb(249,115,22); }"""

# Same constraint as editing: the frame has no network, so it only reports what was tapped or selected.
_TERM_SCRIPT = """function termClick(termId) {
    parent.postMessage({ baiheReader: 'term', termId: termId }, '*');
  }
  document.addEventListener('mouseup', function () { reportSelection(); });
  document.addEventListener('touchend', function () { setTimeout(reportSelection, 50); });
  function reportSelection() {
    const sel = window.getSelection();
    const text = sel ? sel.toString().trim() : '';
    if (!text || text.length > 200 || sel.isCollapsed) return;
    const node = sel.anchorNode && (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement);
    if (!node || !node.closest('.en-text')) return;
    parent.postMessage({ baiheReader: 'select', text: text }, '*');
  }"""


def _word_spans(segments, readings: bool, matcher) -> str:
    """One line's source text as clickable words; a word that is a glossary term opens the term editor instead."""
    spans = []
    for word, reading in segments:
        if not word.strip():
            spans.append(html.escape(word))
            continue
        source_term = matcher[2].get(word.casefold()) if matcher else None
        if source_term is not None:
            spans.append(_term_mark(word, source_term, "span"))
            continue
        key = html.escape(word, quote=True)  # dataset.word reads it back verbatim
        # Without readings the words stay <ruby> so click-to-define still works.
        ruby = f"<rt>{html.escape(reading)}</rt>" if reading and readings else ""
        spans.append(f'<ruby class="word" data-word="{key}" onclick="showDef(this)">'
                     f'{html.escape(word)}{ruby}</ruby>')
    return "".join(spans)


def _row_html(ln, raw_html: str, en_html: str, seek_btn: str, editable: bool) -> str:
    """One line's row. Editing adds the line's saved id and a pencil, but only for a line that has an id."""
    id_attr = edit_btn = ""
    if editable and getattr(ln, "id", None) is not None:
        id_attr = f' data-line-id="{int(ln.id)}"'
        edit_btn = (f'<button class="edit-btn" onclick="editLine({int(ln.id)})" '
                    f'aria-label="Edit" title="Edit">&#9998;</button>')
    return f"""
        <div class="line-row" data-start="{ln.start}" data-end="{ln.end}" id="ln{ln.idx}"{id_attr}>
          {seek_btn}
          <div class="raw-text">{raw_html}</div>
          <div class="en-text">{en_html}</div>
          {edit_btn}
        </div>"""


def build_reader_html(lines, source_language: str, definitions: dict,
                       audio_data_uri: str | None = None, theme: str = "light",
                       font_size: int = 22, line_height: float = 2.4,
                       max_width: int = 1200, font: str = "system",
                       readings: bool = True, paragraph_ends=None,
                       editable: bool = False, terms=None) -> str:
    """
    terms: glossary terms to highlight (editable pages only: a tap opens the
    host page's term editor, which a read-only page has no use for).
    lines: list of Line-like objects with .zh (raw) and .en (translation)
    source_language: 'zh' | 'ja' | 'ko'
    definitions: {word: {"reading": str|None, "definitions": [str]}}
    audio_data_uri: optional base64 data: URI for this page's audio
    span, enabling click-to-seek (clicking a line jumps playback to
    that line's timestamp). Only embed audio for the CURRENT PAGE's
    span, not a whole multi-hour file -- base64 inflates size by ~33%,
    so a full-length file would bloat the page badly. Reader.py handles
    slicing the right span before calling this.
    """
    import segment

    lines = _join_paragraphs(lines, paragraph_ends, source_language) if paragraph_ends else lines

    # These land in <style>; coerce so a string can't inject CSS/HTML.
    font_size = int(font_size)
    line_height = float(line_height)
    max_width = int(max_width)

    matcher = _term_matchers(terms) if editable else None
    term_script = _TERM_SCRIPT if editable else ""
    rows_html = []
    missing_segmenters = []
    annotated_chars = 0
    for ln in lines:
        size = len(ln.zh or "")
        plain = size > MAX_ANNOTATED_LINE_CHARS or annotated_chars + size > MAX_ANNOTATED_PAGE_CHARS
        if not plain:
            annotated_chars += size
        try:
            segments = None if plain else segment.segment_and_annotate(ln.zh, source_language)
        except ImportError as e:
            # The word splitter (jieba/pypinyin, sudachipy/pykakasi, kiwipiepy)
            # is an optional install: show the line unsplit rather than no page.
            name = e.name or "a word-splitting package"
            if name not in missing_segmenters:
                missing_segmenters.append(name)
            segments = None
        raw_html = html.escape(ln.zh or "") if segments is None else _word_spans(segments, readings, matcher)
        en_html = _highlight_english(ln.en or "", matcher) if matcher else html.escape(ln.en or "")
        seek_btn = (f'<button class="seek-btn" onclick="seekTo({ln.start})" title="Play from here">▶</button>'
                    if audio_data_uri else "")
        rows_html.append(_row_html(ln, raw_html, en_html, seek_btn, editable))

    if missing_segmenters:
        # The failing import names only the first gap; list the rest of what the language needs.
        for name in segment.missing_reader_packages(source_language):
            if name not in missing_segmenters:
                missing_segmenters.append(name)
    defs_json = _json_for_script(definitions)
    segmenter_note = (
        f'<p class="segmenter-note">Word readings and lookups need '
        f'{", ".join(f"<code>{html.escape(m)}</code>" for m in missing_segmenters)}'
        f' (see Diagnostics).</p>'
        if missing_segmenters else "")
    t = THEMES.get(theme, THEMES["light"])
    c_bg, c_fg, c_sub = t["bg"], t["fg"], t["sub"]
    c_border, c_hover, c_active, c_rt = t["border"], t["hover"], t["active"], t["rt"]
    c_accent = "#7C5CBF" if theme != "dark" else "#A98BE8"
    c_accent_soft = "#EFEAFA" if theme != "dark" else "#2A2338"
    c_surface = "#FFFFFF" if theme != "dark" else "#1E1E24"
    font_stack = FONT_STACKS.get(font, FONT_STACKS["system"])
    en_size = max(12, int(font_size * 0.68))
    rt_size = max(9, int(font_size * 0.5))
    page_start_offset = lines[0].start if (audio_data_uri and lines) else 0.0
    audio_html = f'<audio id="player" controls style="width:100%; margin-bottom:12px;"><source src="{html.escape(audio_data_uri or "", quote=True)}"></audio>' if audio_data_uri else ""
    follow_html = ('<div id="followbar"><label><input type="checkbox" id="followchk" checked> '
                    'Follow along while playing</label>'
                    '<span id="followstatus" style="opacity:.7"></span></div>'
                    if audio_data_uri else "")

    return f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; media-src data: blob:; img-src data:">
<style>
  body {{ font-family: {font_stack}; margin: 0 auto; padding: 12px;
         max-width: {max_width}px;
         background: {c_bg}; color: {c_fg}; }}
  {_row_layout_css(c_border, c_sub, font_size, line_height, en_size, bool(paragraph_ends))}
  ruby.word {{ cursor: pointer; border-radius: 4px; padding: 0 1px; }}
  ruby.word:hover {{ background: {c_hover}; }}
  ruby.word.active {{ background: {c_active}; }}
  rt {{ font-size: {rt_size}px; color: {c_rt}; user-select: none; }}
  /* The muted reading colour drops under 4.5:1 on the highlight (dark theme most), so a highlighted word's reading takes the text colour. */
  ruby.word:hover rt, ruby.word.active rt {{ color: {c_fg}; }}
  .seek-btn {{ border: none; background: {c_border}; border-radius: 50%; width: 28px;
              height: 28px; cursor: pointer; flex-shrink: 0; margin-top: 10px;
              color: {c_fg}; }}
  .seek-btn:hover {{ background: {c_active}; }}
  {_EDIT_CSS}
  {_show_css(font_size)}
  {_TERM_CSS}
  .line-row.playing {{
      background: {c_accent_soft};
      box-shadow: inset 3px 0 0 {c_accent};
      border-radius: 4px;
  }}
  #followbar {{
      position: sticky; top: 0; z-index: 11; padding: 6px 10px;
      background: {c_surface}; border: 1px solid {c_border};
      border-radius: 8px; margin-bottom: 8px; font-size: 13px;
      display: flex; align-items: center; gap: 10px;
  }}
  #popup {{
    position: sticky; top: 0; background: #222; color: #fff;
    padding: 10px 14px; border-radius: 8px; margin-bottom: 10px;
    font-size: 14px; display: none; z-index: 10;
  }}
  #popup b {{ font-size: 16px; }}
  #popup .reading {{ color: #ffd35c; margin-left: 8px; }}
  #popup .defs {{ margin-top: 4px; color: #ddd; }}
</style>
</head>
<body>
  {audio_html}
  {follow_html}
  <div id="popup"></div>
  {segmenter_note}
  <div id="rows">{"".join(rows_html)}</div>

<script>
  const DEFS = {defs_json};
  // The embedded clip covers only this page, so its t=0 is the page's first
  // line. Absolute line timestamps need that offset added back.
  const PAGE_START_OFFSET = {page_start_offset};
  let activeEl = null;

  {_EDIT_SCRIPT}
  {term_script}
  {_SCROLL_SCRIPT}

  function showDef(el) {{
    if (activeEl) activeEl.classList.remove('active');
    el.classList.add('active');
    activeEl = el;

    const word = el.dataset.word;
    const entry = DEFS[word];
    const popup = document.getElementById('popup');

    // Built with textContent only: word, reading and definitions can be
    // LLM output and must never be parsed as HTML.
    popup.replaceChildren();
    const b = document.createElement('b');
    b.textContent = word;
    popup.appendChild(b);
    if (!entry) {{
      const span = document.createElement('span');
      span.className = 'reading';
      span.textContent = '(no definition available)';
      popup.appendChild(span);
    }} else {{
      if (entry.reading) {{
        const span = document.createElement('span');
        span.className = 'reading';
        span.textContent = String(entry.reading);
        popup.appendChild(span);
      }}
      const defsDiv = document.createElement('div');
      defsDiv.className = 'defs';
      (entry.definitions || []).forEach((d, i) => {{
        if (i) defsDiv.appendChild(document.createElement('br'));
        defsDiv.appendChild(document.createTextNode('\u2022 ' + String(d)));
      }});
      popup.appendChild(defsDiv);
    }}
    popup.style.display = 'block';
  }}

  // Follow-along: highlight the line matching the current playback position
  // and keep it in view. Entirely client-side: the iframe's host page can't
  // observe the <audio> element's position, so this lives in the page itself.
  (function setupFollow() {{
    const player = document.getElementById('player');
    if (!player) return;
    const rows = Array.from(document.querySelectorAll('.line-row[data-start]'));
    const chk = document.getElementById('followchk');
    const status = document.getElementById('followstatus');
    let current = null;

    player.addEventListener('timeupdate', function () {{
      const t = player.currentTime + PAGE_START_OFFSET;
      const row = rows.find(r => t >= parseFloat(r.dataset.start) && t <= parseFloat(r.dataset.end));
      if (status) {{
        const i = row ? rows.indexOf(row) + 1 : 0;
        status.textContent = i ? `line ${{i}} of ${{rows.length}}` : '';
      }}
      if (!row || row === current) return;
      if (current) current.classList.remove('playing');
      row.classList.add('playing');
      current = row;
      if (chk && chk.checked) {{
        row.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
      }}
    }});
  }})();

  function seekTo(seconds) {{
    const player = document.getElementById('player');
    if (!player) return;
    player.currentTime = Math.max(0, seconds - PAGE_START_OFFSET);
    player.play();
  }}
</script>
</body>
</html>
"""

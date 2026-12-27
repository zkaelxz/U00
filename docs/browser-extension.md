# Translate the page you're reading

A browser extension that sends what you're looking at into Baihe: either a comic page, with the translation drawn over it in place, or a block of page text, translated in a panel on the page.

This does **not** replace the source adapters in `sources/` (bulk import, chapter tracking, an offline library). This is "translate what I'm looking at right now."

## Why it's worth having

It reaches pages the adapters can't (blob-protected chapters, tile-scrambled readers, sessions that need a sign-in, and sites with no adapter) **without this app touching a protection mechanism**. Your own browser has already decrypted, descrambled and authenticated the page because you're reading it legitimately, and the extension reads what is already on your screen. It also reads text-heavy pages such as a web novel chapter.

## Setting it up

1. In Baihe: **Settings → Browser extension** → turn on the **Extension
   bridge** switch. It's off by default because it opens a port
   (`127.0.0.1:8756`). Turning it off again closes that port straight away.
2. Pick the engine extension pages should be translated with. It uses
   that engine's configured key. Until you pick one, it follows Scanlate's
   default engine (OpenAI when its key works, otherwise the cheapest engine
   that can run); choose "None" to keep it OCR only. With no key set, pages
   still come back with their original text read by OCR, clearly marked
   as untranslated.
3. Copy the **token** shown there.
4. In Chrome or Edge: `chrome://extensions` → **Developer mode** → **Load
   unpacked** → choose the folder that **Open extension folder** opens in
   Settings → Browser extension (`browser-extension` in Baihe's data folder).
   Baihe refreshes it at every start, so an app update brings the new files and
   the extension reloads itself the next time it talks to Baihe with nothing
   being sent. Loading
   `extension/` from a source checkout still works but is never refreshed.
5. Open the extension's **options** and paste the token. There is no port
   setting: Baihe always serves the bridge on 8756, and the extension's only
   host permission is `http://127.0.0.1:8756/*`. It'll say *Connected* and
   how many dramas it can see. If the bridge switch is off the extension
   says it couldn't reach Baihe and names the switch to turn on.
   Only one Baihe install can hold 8756 (whichever starts first). A test copy running beside the real app should set `BAIHE_FEATURES_OFF=extension` in its `.env`, so it never takes the port.

## Using it

Click the extension on a page you're reading:

- **Translate this page** — the largest page-sized image on screen.
- **Everything visible** — a spread, or a whole visible strip. For a whole chapter in a scrolling reader, see *Capturing a whole chapter* below.
- **Send pages to** — which drama they land in. Remembered per site as soon
  as you pick it (picking Auto forgets it), so reading a long series isn't a
  per-page decision.
- **Auto (the default when no drama is picked)** — the app finds or
  creates the title the page belongs to, so nothing needs picking first.
  The page's titles (sharing title, first heading, tab title) are cleaned
  of chapter numbers and the site's name; the one in CJK script becomes
  the *Original title*, the one in Latin script the *English title*, never
  the other way round. The page address is kept as the *Source link*. A
  title is reused when its source link matches, or when it has a link on
  the same site and the same original or English name, so later chapters
  of a series land in the same title. A reused title only has its blank
  fields filled; nothing you typed is overwritten. Another user's private title, or one in their private series, is never matched, and neither is any title you can't change (a new one of your own is made instead), and a series someone else owns or one more or less private than the title is never joined. A new title also joins a
  series named like the title in English (the page's English name, or the one translated at creation; the raw name if there is none; an existing series under either name is joined, a series you chose is
  never replaced). An automatic title is not remembered for the site.
  **Automatic title options** (the popup's **Auto** tab, saved in the extension; the popup has Page, Chapter, Text and Auto tabs under the shared drama picker):
  *Create a new title when none matches* (off: Auto only reuses a match,
  otherwise it says to pick a title), *Fill blank details (name, link, author, summary, cover) from the
  page* (off: a placeholder named after the site, with the page link kept so later chapters reuse it), *Put the title in a
  series*. A drama picked by hand always wins over Auto. Merging two titles
  or moving chapters between titles is not done here: move a title to
  another series in its details in Baihe.
- **Also save into that drama (and text history)** — untick to translate for
  reading only, without importing anything. The result line says where
  the pages went: "Sent N pages to *title*", or, with saving off, that
  they were drawn on the page only and not saved. Pages already
  translated in this tab show as "M already translated, not sent
  again". After a save, **Open in Baihe** opens that drama's comic page
  (`http://127.0.0.1:8600/#/comic/<id>`, on the app's port, 8600 by default; the
  bridge's health answer reports it; the link holds only the drama id). The picker repeats the full title of the
  chosen drama below it, since a dropdown truncates long titles. It
  doesn't show saved page counts: the `/health` list the popup reads has
  none.
- **Draw over page** / **Show / hide** — the
  overlay toggle. Click any overlaid bubble to see the original text
  underneath it.
- **Clean and typeset pages** — when this is on and **Also save the
  page** is off, translating one page draws Baihe's cleaned, typeset redraw
  over the reader's image instead of plain boxes. The PC redraws the page
  without storing it and sends it back as a JPEG; if that fails, or the
  result is over 1.5 MB, the page keeps its plain boxes and says why.
- **Font, Text alignment, Minimum font size, Outline the text, Erase strength, Balloon fill** — shape that redrawn page
  when it is not saved (they are not applied to pages saved into a title). The
  defaults (Default, Auto, 0, off, 1, 0) are the plain render. Erase strength widens
  the area erased around the lettering (for ghosts left behind); Balloon fill
  blends a balloon's inside toward its paper colour.

### Capturing a whole chapter

Some readers (vertical-scroll ones with a "5 / 70" counter) mount only the pages near the screen, so **Everything visible** sees a handful. Use:

- **Capture whole chapter** — scrolls to the top, then down the reader about 0.9 of a screen per step, pausing 250–600 ms between steps like a person reading.
- **Capture from here** — the same, starting from where you are.

After each step it waits for the reader to mount and load new pages, reads those that are new, and sends them in order, 12 at a time, drawing the translation as each batch comes back. Progress reads "Page 24 of 70" when the reader shows its own counter, otherwise a count. The page also shows a small box with **Cancel**, because the popup closes the moment you click away (the capture carries on without it); the popup's **Cancel capture** does the same. Cancel also tells the app (`POST /cancel`, with a random id for that run) to stop working on the rest of the batch it is already translating; before, dropping the connection left the app working. The page being worked on at that moment may still finish. Your scroll position is put back afterwards.

It stops, and says why, when it reaches the end of the chapter, finds no new pages for 6 steps in a row, hits the 300-page limit, is cancelled, or a send fails. Pages already translated stay saved and drawn.

How it behaves:

- **Order.** Pages are ordered by the reader's own index when its elements carry one (`data-index`, `data-page`, `aria-posinset`), otherwise by position in the scrolled content, and sent in that order, so the saved pages land in the drama in chapter order.
- **Cost.** A capture can send up to 300 pages, each a separate engine call. The bridge's `/health` only says whether an engine is configured, not whether it is paid, so the popup can't warn about it; check your engine's pricing before capturing a long chapter with a paid one. While a capture runs, the popup's Translate buttons are disabled and the page refuses a plain translate, so no page is saved twice.
- **Duplicates.** Pages are de-duplicated by content hash, so two identical pages in a chapter (say, blank ones) count once. Running it again on the same tab skips everything already translated; after a reload the cache is empty, so a second capture into the same drama saves the pages again.
- **The site is left alone.** It makes no requests of its own and never touches the site's APIs or tokens: it only reads pixels the reader's own JavaScript has already drawn for you, one step at a time. It needs no extra permissions, except in the tainted-image case below (and the optional screenshot fallback, which only uses the click on the toolbar icon).
- **Images the browser won't let a page read.** Many readers (for example twmanga.com) show a page from an image server on another domain, with no CORS header. The browser then refuses to let any script read those pixels (`Tainted canvases may not be exported`). The extension finds the image's address (the `<img>` itself, or for a canvas a sibling `<img>` sitting exactly where the canvas is (several candidates, or none aligned, count as not found), a `data-src`-style attribute or a CSS background) and has its service worker download that file. The first time, the popup says so and shows **Allow this site**; one click grants the extension access to that one image origin (a page that needs several gets one button each; single-word names such as `http://nas` and `.lan`, `.internal`, `.home.arpa` style names are refused like other private addresses, and granted sites are revoked at `chrome://extensions` → the extension → Site access) (`optional_host_permissions`, asked per origin, never `<all_urls>`), and it repeats the action. The download is accepted only if the bytes are a PNG, JPEG or WebP of at most 12 MB within 20 s; the download sends no cookies and refuses redirects, so a granted origin cannot be used with the person's login or bounced to another address. Named hosts only are granted (no IP literals, no wildcards), and literal loopback, private, link-local, shared (100.64/10), benchmark, multicast and reserved addresses, `localhost`, `.local` and the wildcard-DNS names `.nip.io`, `.sslip.io` and `.localtest.me` are refused; a public name that resolves to a private address (DNS rebinding) cannot be excluded from inside an extension. The request carries only the page's origin as its Referer, which a browser may ignore for a worker's cross-origin request. When the image server answers 403 anyway, the download is tried once more with the Referer set to the page's origin by a temporary header rule (the `declarativeNetRequestWithHostAccess` permission in the manifest). The rule covers only that image host and only the extension's own requests, is removed as soon as the request ends, and only works for a host you have already granted with **Allow this site**; if the browser lacks the API, the retry is the same plain request. A CDN that needs cookies still fails with the original "wouldn't let this page's image be read" message, as does a canvas whose image can't be found or whose file has different proportions from what is drawn. A canvas read this way is reported as taken from the page's source image: a reader that reassembles scrambled tiles can have the same proportions, so the text may be in the scrambled order. Chapter capture does the same per page. If you switch on **Use a screenshot when a page can't be read** in the popup (off by default), a page that still can't be read is taken from a picture of the visible window instead, cropped to the page's image. It needs the click on the toolbar icon on that page, takes one picture per page (the browser allows about two a second, so capture is slower), hides Baihe's own boxes while it does, and takes a page taller than the window in pieces, scrolling it through the window. The picture is of what is on screen, so a reader that scrambles tiles shows them in the order they are drawn.
- **Overlays.** A virtualised reader throws pages away when they scroll far off, and their overlays go with them. The translation is already sent and saved; scrolling back does not redraw it.

Paging back to something already translated is instant: results are
cached by image content hash, so nothing is ever translated twice.

### Capturing chapter after chapter

**Save and continue to next chapters** (a novel) and **Capture and continue** (a comic) save or capture this chapter, follow the site's own next-chapter link, and repeat, with a count of up to 50 chapters (5 by default) and a progress line you can cancel.

- It runs in the extension's background worker, so it carries on if the popup closes; reopening the popup shows where it is. It navigates the tab itself and takes one run at a time.
- Only a link on the same site counts, and only one whose own short label says next chapter (`Next`, `Next chapter`, `다음화`, `次の話`, `下一章` and similar, or a `rel="next"` link), never a sentence that contains the word, and never a "next page" link, which on some sites moves within a chapter.
- A novel chapter already saved is skipped and counted. A comic chapter uses the same whole-chapter capture as above, with the same **Also save** setting.
- It stops, and says why, at: the chapter limit, no next link on the last chapter, a sign-in or purchase page (a visible password field, or a page with no pages or text and a short sign-in or purchase notice), a link that leads back to a chapter already done, a chapter that failed, or Cancel. It makes no attempt to get past a sign-in or purchase page.
- **Cost.** Each comic chapter is translated like a single capture, so with a paid engine the cost grows with the chapter count.

### Translating a page's text

A separate section of the popup, for prose rather than comic pages:

- Pick a direction (**zh/ja/ko → English**, or **English → zh/ja/ko**) —
  the same directions the **Translate** page in Baihe itself supports,
  since this reuses that exact pipeline.
- **Translate text** — if you've selected text on the page,
  that selection is what gets sent. With nothing selected, the extension
  captures the page's own largest contiguous block of paragraph text
  (skipping `<nav>`/`<header>`/`<footer>`/`<aside>` and anything too
  short to be real prose), a simple heuristic rather than a full
  readability implementation.
- The translation appears in a small panel drawn onto the page itself —
  not the popup, which is too narrow for a page-length passage and closes
  the moment it loses focus, exactly when you want to keep reading. The
  panel has a **Show original** toggle and a close button, and it's
  reused on the next translate rather than stacking a second one.
- The translation is also saved into the **Translate** page's history,
  the same table that page writes to, unless the popup's save switch is
  off; then it is only shown on the page.

The extension has no engine picker or key of its own; it uses the engine
set in Settings → Browser extension. Page OCR follows the same saved settings
as Comic Scanlate (Tesseract path, OCR backend
and the Hugging Face token), read by the app on every request; none of them
reach the extension.

## Two things it checks for before capturing

- **A page that's still descrambling/reassembling isn't captured mid-way.**
  Before reading an element's pixels, the extension takes a cheap sample,
  waits, and takes another; it only proceeds once two samples in a row
  match (bounded to 1.5s, then it proceeds anyway rather than hang
  forever). This matters for a tile-scrambling reader like mangaz.com's, whose JS
  reassembles a tile-scrambled page onto a canvas after it loads --
  capturing the instant you click, rather than once that's settled, could
  grab a half-drawn frame. An already-static image settles in well under
  a fifth of a second, so this adds no noticeable delay to the ordinary
  case.
- **A verification/CAPTCHA interstitial is recognized and refused, not
  mistranslated.** If the page you click on looks like a Cloudflare/bot
  challenge (by title, visible text, or a known CAPTCHA widget actually
  on screen — not just present somewhere in the DOM), the extension says
  so plainly instead of silently sending whatever image-sized element
  happens to be on that page off for OCR. It never tries to solve or pass
  the challenge, the same posture `sources/http.py`'s `ChallengeDetected`
  already takes server-side — recognize and hand off, never fight it.

## What it can't do

- **A cross-origin image the site draws without CORS can't be read in the
  page.** The browser refuses to let a script read those pixels, so the
  extension has its service worker download the image instead, after a
  one-click per-origin grant (**Allow this site**, see above). Without the
  grant, or when the image can't be found, you get a plain message saying so.
- **Chrome won't let an extension run on some pages at all** — the
  extensions gallery, the built-in PDF viewer, `chrome://` pages.
- **Canvas-only viewers** give no `<img>` to anchor an overlay to, so
  positioning falls back to the canvas element's own box.
  During a chapter capture, a canvas is re-hashed before bubbles are drawn, and skipped if
  the reader repainted it with another page meanwhile.
- **Two-page spreads and right-to-left order** affect which box belongs
  to which page; the app derives reading order per page, but a spread
  sent as one image is treated as one page.
- **Webtoon strips** are long single images. The extension's path does
  not slice them (Scanlate's upload does): a very tall strip goes to the
  bubble detector whole, so it is best sent with the reader scrolled to
  the part you care about. A JPEG's EXIF rotation is applied first, so
  boxes match the page as the browser shows it.
- **Firefox is not supported yet.** MV3 covers Chrome and Edge; Firefox
  differs enough to be its own work.
- **The free bubble detector is not usable on colour artwork.** On a real colour 4-koma page it found no bubbles where the ML backend found 63 regions. If pages come back with nothing overlaid, that's usually this. The extension uses Auto, which picks the ML model once its weights are downloaded: on a comic, open **Translate pages → Advanced → Text detector → ML model** and run one page to fetch them.
- **For Japanese, use `manga_ocr`, not Tesseract.** Manga is vertical text; Tesseract returned unreadable fragments on the same page. Auto already picks `manga_ocr` for Japanese.
- **The "largest paragraph block" heuristic can pick the wrong
  block on an unusual layout** — a page with no real `<p>` tags (some
  sites lay out prose in bare `<div>`s), or one where a comment section
  happens to out-weigh the actual chapter. Select the passage yourself
  when that happens; an explicit selection always wins.
- **`/text` only translates one side of a pair with English**,
  the same limit the Translate page already has — a
  non-English-to-non-English page (say, a Japanese site's Chinese fan
  translation) isn't a supported direction.

## How it's put together

```
extension/                     the browser side
  manifest.json                MV3; loopback host permission only
  background.js                the service worker: holds the token, makes the calls
  content.js                   injected on a click: collects images/text, draws overlays/panel
  popup.html / popup.js        pick a drama, send, toggle
  options.html / options.js    paste the token
services/page_server.py        the endpoint, on a thread started by the API
services/extension_service.py  the opt-in switch, the token, the engine setting
api/routers/extension_routes.py  /api/extension/*, PC-only except the zip download; UI in Settings → Browser extension
```

The endpoint's routes:

| Route | What it does |
|---|---|
| `GET /health` | Confirms the app is up, lists the dramas to send to, and advertises `max_images_per_request` (the extension batches to it). |
| `POST /page` | One image. |
| `POST /pages` | Several, up to the advertised cap per request. Answers `pages`, `skipped`, `failed`, `received`, `stored`, `already_stored` and, when a run stops early, `stopped`. With `"stream": true` (the extension from 1.2.8 sends it) the answer is `application/x-ndjson`: one `{"page": ...}` line as each page finishes, then `{"done": ...}` with everything but `pages`; a failure after the first line ends with `{"error", "status"}`, and a refusal before it is an ordinary error answer. Two pages are worked on at once, but each is read after the one before it was read and translated after it was translated, so stored order and each page's previous-page context are unchanged. |
| `POST /text` | A block of raw page text. |
| `POST /novel` | A web-novel page's text, appended to a novel title as a new raw chapter. |
| `POST /title` | Finds or creates the title (and series) for a page: `url`, `titles` (page title candidates), `language`, `kind` (`comic` or `novel`) and the `create`, `fill`, `series` switches. Answers ids, booleans, the stored display name and which blank fields were filled; never the address. |
| `POST /video`, `POST /live` | The popup's Subtitle this video and Start Live captions, as the device-token routes below do them (only the link, no saved logins), as the PC owner. |

A page whose bytes already match one in the drama is reused, not added again,
and counts in `already_stored`. Its saved bubbles are never re-read or
overwritten; only bubbles still untranslated are translated, or a note points
to Scanlate when no engine is set. Capture sends no chapter labels, so an
identical page shared by two chapters (credits) is reused too, not duplicated.

A translated page gets what a Scanlate run sends with it: the series cast's names, pronouns and voice notes, and, while *Show the comic page to the translator* is on, the page's picture (with the cast's own pictures, while *Show the cast's pictures to the translator* is on too), read as Scanlate reads it: by Gemma 4 31B on Ollama's servers when the engine is a cloud one (DeepSeek included) and Ollama is signed in, else by the engine itself (Claude as Haiku 5.5; DeepSeek then sends text only). That setting's cost note applies: a page with its picture costs several times the text alone. If the picture request fails, the page is translated from its text.

Everything funnels into the existing, tested pipeline
(`scanlate.detect_and_ocr_page` → `scanlate_translate.translate_page_bubbles`) and
the same `sources.pipeline.add_page_images` import path Scanlate's own
manual upload uses. There is deliberately no second translation path, and
which images count as real pages is decided by
`sources/generic_import.py`'s existing filter rather than a second
implementation in JavaScript that would drift from it.

`/text` follows the same "one pipeline" rule from the other side: it
funnels into `engine_backends.standalone.standalone_translate`, the exact function
`services/translate_service.py` calls for the Translate page, rather
than a second translation path for text captured by the extension. It
does no detection or OCR -- the extension already sends real text, not
pixels -- so it's a much thinner route than `/page`/`/pages`: validate
the input, translate it, save it to history, return it.

Stdlib `http.server`, so no new dependency and nothing to register in
`diagnostics.py`'s `OPTIONAL_DEPENDENCIES`.

## Security

The endpoint accepts images and runs OCR, and **any page in any browser
tab can make requests to localhost**. So:

- It binds `127.0.0.1` only, never `0.0.0.0`, and re-checks the peer
  address on every request — so a later change to the bind address can't
  silently open it up.
- Every route, `/health` included, requires the token in the
  `X-Baihe-Token` header, compared with `secrets.compare_digest`. Never
  in a URL, a log line or a stored error, per this repo's existing secret
  rule (`engine_backends.redaction.redact_secrets`).
- **Requiring a custom header is itself the cross-site defence.** A web
  page can't set one on a cross-origin request without a successful CORS
  preflight, so the endpoint answers no preflight and sends no
  `Access-Control-Allow-Origin` at all. That's why the extension fetches
  from its *service worker*, which isn't subject to page CORS. If you
  ever hit a CORS error here, move the request into the worker — **never**
  add a permissive header to the server.
- The token lives only in the service worker. The content script, which
  shares a page's world, never sees it. That's still true of the text
  path: `content.js` never imports or reads the token, and gathering the
  page's text and sending it happen in two different worlds, the same
  split as the image path.
- Body size, per-image size and image count are capped, only real image
  content types are accepted, and every connection has a timeout.
- `/text` carries the same posture, sized to what it actually accepts:
  captured text is capped at `MAX_TEXT_CHARS` (20,000 characters, a
  generous chapter), the source/target language pair is validated against
  a fixed set rather than passed through freely, and it shares `/page`'s
  body-size cap, peer check, token check, and lack of a CORS preflight.
- API keys are never written to disk by any of this. The engine choice is
  an app setting (`extension_translation_engine`); the endpoint resolves it
  and reads the key from `.env` on each request (`services/extension_service.py`).

`tests/test_extension_manifest.py` pins the browser-side half of that
statically, because none of it can be checked by running the app.

## Remote mode

On the PC the extension talks to the bridge (127.0.0.1:8756, one shared
token). Remote mode lets a household member's own computer (desktop Chrome or
Edge) reach Baihe through the household address, in three parts:

1. **Per-device tokens (built).** Settings > Sharing and devices > Extension and Grab devices: a
   signed-in member with the `extension.send` permission names a device
   and gets a token once (`baihe_dt_…`, 256 random bits; Baihe stores only
   its SHA-256). They see when each was last used (time and a coarse
   network prefix) and revoke one at once; at most 10 active per person,
   5 new per hour, expiry (30 days, 90 when none is given, a year or
   never, which must be chosen explicitly). The owner at the PC (or an admin there) sees and revokes
   everyone's; an admin can still revoke their own from anywhere, but adds
   one only at the PC. Losing `extension.send`, the account, or ending
   their sessions (Sign out all other devices included) revokes a person's
   tokens. `api.auth.require_device_token()` checks a token: only from
   `Authorization: Bearer`, never a cookie or URL; one 401 for any bad
   token, failures throttled per address; the person must still hold
   `extension.send`; the token acts with member rights only, even for an
   admin account. Only the `/api/ext-bridge/*` routes accept one, and no other
   route ever does (`tests/test_device_tokens.py`).
2. **Bridge routes in the API (built).** `/api/ext-bridge/health`, `/page`,
   `/pages`, `/text`, `/novel` and `/title` (`api/routers/extension_bridge_routes.py`)
   run `page_server`'s own functions behind `require_device_token()`, with
   the same size and count caps (bodies counted as they arrive; Caddy lifts
   its 8 MB cap for `/page` and `/pages` only). The caller sends only into
   a title they can edit (anything else is a 404), sees only titles they
   can see, a title made for them is theirs, text history is theirs, the
   monthly spending cap applies, and the only URLs the PC fetches are the picture addresses (`fetch_url`) of a no-save Quick read, public hosts only (`services/quick_read_fetch.py`); a saved send must carry its pictures. A member's extension (one with a server address saved) sends a plain `<img>`'s address instead of its bytes for a no-save read and uploads the picture itself only for what comes back in `unfetched`; the PC's own extension keeps uploading over loopback. The PC keeps those answers in a temporary results cache (`services/quick_read_cache.py`, 400 MB, 14 days, left out of backups) that every member shares, except pages fetched with a cookie.
   `/live` (Grab's Start Live here: starts Live on a link with the PC's defaults, no delayed player and no saved logins) needs `media.import_url` and the engine rights of Live.
   `/follow` (Grab's Track this series: tracks the series of the page being read so its new chapters raise the usual alert; needs `sources.import`; the page address is only matched to a source, and the PC fetches that source's own series page, one follow at a time).
   `/last-page` and `/last-pages` (Grab's Pick up where I left off) keep, per account and per site, the last public https page (scheme, host and path only, no query) the phone finished loading, in `sources.db` (`grab_last_pages`, so it is in library backups; a deleted member's rows go with them). They need only the device token and touch nothing but the caller's own rows.
   `/video` (Grab's Send video: starts Quick video translate for a link, which the PC's yt-dlp downloads from a public host without the saved logins) needs `media.import_url` and `jobs.start` instead.
   `/subs` (the popup's Show Baihe subs, also on the PC's loopback bridge) needs `library.read` and `lines.read`: it answers with the English lines (start, end, text, speaker name) of the oldest title the caller can see whose saved link is that page and whose media is that link's whole download, never a part, upload or replacement (the oldest with English lines when there are several). A YouTube video matches by its id from any of its addresses (`watch?v=`, `youtu.be`, `/shorts/`, `/live/`, the mobile site), a Bilibili one by its BV or av id and part (no `?p` is part 1), and any other page by its link with the `?v=`, `?id=` or `?p=` id; no link, id or path goes back.
   `/page`, `/pages`, `/text`, `/novel`, `/title` and `/capture-summary` (it keeps a
   note on the title) also need `lines.edit`, and the three that run the engine need
   `jobs.start`, so taking either away from a member
   stops the extension writing for them too (403). `/title` makes a new title only for a
   member who also holds `library.create`, as on the Library screen; finding an existing
   one needs only `lines.edit`, and files it into a series only with `library.create`. `/health` and `/cancel` need only `extension.send`, and
   `/health` lists the member's titles only when they hold `library.read`.
   `/title` may also fill a blank cover from the page's declared picture (`cover_url`, https,
   downloaded by the PC through `lib.http` with every hop checked as public, one download at a
   time and one try per title per run, re-encoded by `cover_art_service`). That is the one
   image a member's token can put on a title without `media.upload`, and only on a title they
   can edit that has no cover: like the pages it sends, it is governed by `lines.edit`.
   The early session gate lets these paths through so the bearer token is
   checked by the route. `tests/test_extension_bridge_routes.py`.
3. **Extension (built).** The options page has a **Baihe address** next to the
   token. Blank keeps the loopback bridge with the shared token. An `https://`
   address (anything else is refused; only the origin is kept) is granted at
   save time with `chrome.permissions.request` for that one origin
   (`optional_host_permissions`; the manifest's standing permission stays
   loopback only), and the worker then calls `<address>/api/ext-bridge/*` with
   `Authorization: Bearer <device token>`, no cookies and no redirects. "Open
   in Baihe" opens that address. Remote setup: a signed-in member makes a token
   under Settings > Sharing and devices > Extension and Grab devices, downloads the
   extension there (`GET /api/extension/download`: any signed-in member with `extension.send`; the
   zip holds no token), loads it unpacked, and pastes the household address and token. That copy is
   not updated by itself: the popup and options say when Baihe ships a newer version and give the
   download address.

The PC-only shared token above is unchanged and still what the extension
on the PC itself uses. Port 8756 is never routed by the reverse proxy.

## What was actually verified

**Mock-tested only:** the screenshot fallback, the Referer retry (and its permission), chapter-after-chapter capture, the typeset one-page overlay and the server-side Cancel have been run against mocked browsers and a mocked app (`tests/test_extension_tainted_canvas.py`, `tests/test_extension_auto_title_ui.py`, `tests/test_extension_typeset.py`, `tests/test_extension_batching.py`) and never against a real reader on a real site. In particular, nothing yet shows that the browser keeps the extension's access to the tab across the navigations of a long run, that the background worker survives a 50-chapter run, or that a real CDN accepts the Referer retry.

Mocked tests: `tests/test_page_server.py`, including every refusal above.

The extension was also run for real, repeatably:

```
python extension/verify_end_to_end.py
```

It loads the extension unpacked into a real Chromium, points it at a real running endpoint, and drives a page holding a normal `<img>` and a `blob:`-backed one. It needs Playwright with a **full** Chromium build (the headless shell can't load extensions), exits 77 (skipped, not passed) without one or when port 8756 is in use, touches no real site and needs no API key. Run it after changing anything in `extension/` or `services/page_server.py`. It establishes:

- A `blob:`-backed page image is translated end to end and lands in the library.
- Overlay boxes scale correctly and stay exact after a resize; click-to-see-original and the overlay toggle work.
- The same image twice on a page is sent once, and re-translating a translated page comes from the cache.
- With nothing selected, the largest paragraph block is captured and a `<nav>` is not; an explicit selection overrides it; the text runs through the real `standalone_translate` and is saved to history.
- A page titled `"Just a moment..."` is refused with `CHALLENGE_DETECTED`.

### Against a real mangaz.com chapter

A real Chromium and mangaz.com's own reader, one page load. The captured page was 1190x1684 (a descrambled page; a scrambled strip would be ~4760x421), read from the reader's `blob:` and saved as a 4.3MB PNG. On that page the ML detector found 63 regions and `manga_ocr` returned correct Japanese dialogue, while the free OpenCV detector found none and Tesseract produced garbage. Translation itself was not run (no API key there).

**Also not verified:** Bilibili Manga, and the real toolbar-click flow. Clicking the icon grants `activeTab`, which Playwright can't do, so that grant was simulated with a throwaway copy of the extension; the shipped manifest stays loopback-only.

Chapter capture was checked with a throwaway Playwright page that mounts and unmounts 70 images as it scrolls, like a virtualised reader (the extension's messaging stubbed): chapter order kept even with a shuffled DOM, a repeated page sent once, batches of at most 12, only a window of pages in the DOM at once, cancel, the stall stop, the 300 cap on 320 pages, and a second run sending nothing. A real Bilibili Manga chapter in real Chrome has not been tried.

The browser-side test suite is static only. No automated test drives the
extension in a real browser (`extension/verify_end_to_end.py` is run by hand);
CI's browser tests cover the web app only.

## Marking a source as extension-only

If a site only works through the extension (its automated Static and Browser tests fail), open **Sources > Manage sources > Sites > Details** and switch on **Works only with the browser extension**. It is your own note: the tests keep their real results, and the source shows *Extension only* instead of *Untested*. Pasted links, search, series and chapter imports, tracking and scheduled checks then stop before reading that site and point you here. If a later Static or Browser test passes, Details offers to clear the marker; it is never cleared automatically.


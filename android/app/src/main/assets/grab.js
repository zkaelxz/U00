// Runs inside the comic page's own JavaScript world, so a hostile page could read the
// per-grab secret __NONCE__. It only limits feeding the bridge to the time a grab runs;
// the app takes the page address from the web view, never from this script.
(async function () {
  var nonce = "__NONCE__";
  var MIN_SIDE = 200;
  var seen = {};
  // Readers draw pages only as they scroll into view, so walk down the page first; the
  // step and the count are capped so an endless feed cannot hold the grab open.
  // Many readers scroll an inner box, not the window, so the tallest scrollable element is
  // scrolled instead of the page when one is taller than the page itself.
  function scrollBox() {
    var best = document.scrollingElement || document.documentElement;
    var gap = best.scrollHeight - best.clientHeight;
    var all = document.querySelectorAll("div, main, section, article, ul");
    for (var n = 0; n < all.length && n < 4000; n++) {
      var el = all[n];
      var room = el.scrollHeight - el.clientHeight;
      var overflow = getComputedStyle(el).overflowY;
      // A reader on a custom scrollbar (Bilibili Manga) hides the native one with overflow:hidden
      // but still scrolls by scrollTop; only a box about as tall as the screen counts.
      var byScript = overflow === "hidden" && el.clientHeight >= window.innerHeight * 0.5;
      if (room > gap + 50 && el.clientHeight > 200 && (/(auto|scroll)/.test(overflow) || byScript)) {
        best = el;
        gap = room;
      }
    }
    return best;
  }
  // Waits briefly after each step, and longer only while a picture on screen is still loading,
  // so a fast connection is not held back and a slow one is not skipped past.
  function stillLoading() {
    var list = document.images;
    for (var k = 0; k < list.length; k++) {
      var r = list[k].getBoundingClientRect();
      if (!list[k].complete && r.bottom > 0 && r.top < window.innerHeight * 2) return true;
    }
    return false;
  }
  // In page order: loaded pictures, pictures a lazy loader has not filled in yet (their real
  // address is in a data attribute), and canvases a reader draws onto.
  var LAZY = ["data-src", "data-original", "data-lazy-src", "data-lazy"];
  function lazyAddress(img) {
    for (var k = 0; k < LAZY.length; k++) {
      var v = img.getAttribute(LAZY[k]);
      if (v) {
        try { var u = new URL(v, location.href); if (/^https?:$/.test(u.protocol)) return u.href; } catch (e) { /* not an address */ }
      }
    }
    return "";
  }
  var items = [];
  var seenUrls = {};
  // Elements already taken, so collecting after every scroll step does not repeat a picture.
  var known = new Set();
  // img, canvas and amp-img: some readers (baozimh mirrors) use amp-img elements, whose address
  // is in src and which hold no img until the AMP runtime loads.
  // Pictures in open shadow roots and same-site frames, after the page's own: some readers draw
  // there, where a plain querySelectorAll on the page does not reach.
  function allMedia() {
    var out = Array.prototype.slice.call(document.querySelectorAll("img, canvas, amp-img"));
    var roots = [document], seenRoots = 0;
    while (roots.length && seenRoots < 40) {
      var root = roots.shift();
      seenRoots++;
      var all = root.querySelectorAll("*");
      for (var n = 0; n < all.length && n < 6000; n++) {
        var el = all[n];
        if (el.shadowRoot) {
          roots.push(el.shadowRoot);
          Array.prototype.push.apply(out, el.shadowRoot.querySelectorAll("img, canvas"));
        } else if (el.tagName === "IFRAME") {
          try {
            if (el.contentDocument) {
              roots.push(el.contentDocument);
              Array.prototype.push.apply(out, el.contentDocument.querySelectorAll("img, canvas"));
            }
          } catch (e) { /* another site's frame */ }
        }
      }
    }
    return out;
  }
  // Readers that paint each page as a CSS background: only looked for while little was found.
  function backgrounds() {
    var all = document.querySelectorAll("div, section, li, figure, span");
    for (var n = 0; n < all.length && n < 4000; n++) {
      var el = all[n];
      if (known.has(el) || el.offsetWidth < 300 || el.offsetHeight < 300) continue;
      var m = /url\(["']?(https?:[^"')]+)["']?\)/.exec(getComputedStyle(el).backgroundImage || "");
      if (m && !seenUrls[m[1]]) {
        seenUrls[m[1]] = true;
        known.add(el);
        items.push({ kind: "url", url: m[1] });
      }
    }
  }
  function collect() {
  Array.prototype.slice.call(allMedia()).forEach(function (el) {
    if (known.has(el)) return;
    if (el.tagName === "AMP-IMG") {
      var ampUrl = lazyAddress(el) || (function () {
        try { var u = new URL(el.getAttribute("src") || "", location.href); return /^https?:$/.test(u.protocol) ? u.href : ""; } catch (e) { return ""; }
      })();
      if (ampUrl && !seenUrls[ampUrl] && !el.querySelector("img")) { seenUrls[ampUrl] = true; items.push({ kind: "url", url: ampUrl }); known.add(el); }
    } else if (el.tagName === "CANVAS") {
      if (el.width >= MIN_SIDE && el.height >= MIN_SIDE) { items.push({ kind: "canvas", el: el }); known.add(el); }
    } else if (el.naturalWidth >= MIN_SIDE && el.naturalHeight >= MIN_SIDE) {
      items.push({ kind: "img", el: el });
      known.add(el);
    } else if (el.naturalWidth < MIN_SIDE) {
      var later = lazyAddress(el);
      if (!later && !el.complete && /^https?:/.test(el.currentSrc || el.src || "") &&
          !(el.width > 0 && el.width < MIN_SIDE)) later = el.currentSrc || el.src;
      if (later && !seenUrls[later]) { seenUrls[later] = true; items.push({ kind: "url", url: later, el: el }); known.add(el); }
    }
  });
  if (items.length < 3) backgrounds();
  }
  // For readers that ignore a changed scrollTop (their own scroller listens for wheel, keys or
  // scrollIntoView): the last picture is brought into view and a wheel and key press are sent.
  function nudge(box) {
    var imgs = document.querySelectorAll("img, canvas, amp-img");
    if (imgs.length) {
      try { imgs[imgs.length - 1].scrollIntoView({ block: "end" }); } catch (e) { /* detached */ }
    }
    try { window.scrollBy(0, Math.max(400, window.innerHeight * 0.9)); } catch (e) { /* ignore */ }
    var target = document.elementFromPoint(window.innerWidth / 2, window.innerHeight / 2) || document.body;
    try {
      target.dispatchEvent(new WheelEvent("wheel", { deltaY: Math.max(400, window.innerHeight * 0.9), bubbles: true, cancelable: true }));
    } catch (e) { /* ignore */ }
    ["ArrowDown", "PageDown"].forEach(function (key) {
      try {
        target.dispatchEvent(new KeyboardEvent("keydown", { key: key, code: key, bubbles: true, cancelable: true }));
      } catch (e) { /* ignore */ }
    });
  }
  // Everything already in the page (loaded or with a lazy address) is taken before the walk, so
  // it is not lost if the page stops loading when the app is put away mid-walk.
  collect();
  var box = scrollBox();
  // A grab started after an earlier one (or after reading) finds the reader scrolled down; walking from
  // there collects only the pages below, and a reader that keeps just the pages near the screen
  // in the document shows two pages of a chapter of sixty.
  if (box.scrollTop > 0) {
    try { box.scrollTo({ top: 0, behavior: "instant" }); } catch (e) { box.scrollTop = 0; }
    await new Promise(function (r) { setTimeout(r, 400); });
    collect();
  }
  // Walks down the chapter one screen at a time, collecting what each screen shows, until the end or `until`.
  async function walkDown(until) {
    var lastHeight = -1;
    var stale = 0;
    var lastGrowthStep = 0;
    // A long chapter is a hundred screens, so the walk is bounded by time as well as by steps.
    for (var step = 0; step < 800 && Date.now() < until; step++) {
      if (step % 10 === 0) box = scrollBox();
      var topBefore = box.scrollTop;
      // A page with CSS smooth scrolling would glide for half a second per step and look stuck
      // (scrollTop has not moved yet), so the jump is made instant.
      var nextTop = box.scrollTop + Math.max(300, box.clientHeight * 0.7);
      try { box.scrollTo({ top: nextTop, behavior: "instant" }); } catch (e) { box.scrollTop = nextTop; }
      await new Promise(function (r) { setTimeout(r, 90); });
      var room = box.scrollHeight - box.clientHeight;
      // A box that cannot be scrolled by scrollTop (or did not move) may still be driven by its
      // reader's own wheel and key handling.
      if (room < 50 || box.scrollTop === topBefore) {
        nudge(box);
        await new Promise(function (r) { setTimeout(r, 250); });
      }
      for (var waited = 0; waited < 800 && stillLoading(); waited += 100) {
        await new Promise(function (r) { setTimeout(r, 100); });
      }
      // Some readers keep only the pictures near the screen in the page, so they are taken as
      // the walk passes instead of once at the end.
      var before = items.length;
      collect();
      var grew = items.length > before;
      if (grew) lastGrowthStep = step;
      var atEnd = room >= 50 && box.scrollTop + box.clientHeight >= box.scrollHeight - 4;
      var stuck = room < 50 || (atEnd && box.scrollHeight === lastHeight);
      if (grew || !stuck) {
        stale = 0;
      } else {
        // The next pictures of a reader that adds them on reaching the end need a moment to come.
        await new Promise(function (r) { setTimeout(r, 600); });
        collect();
        if (++stale >= 4) break;
      }
      // A page whose height keeps shifting at the bottom (a footer or ad that loads late) never
      // looks "stuck" above, so reaching the end with nothing new for a while also finishes.
      if (atEnd && step - lastGrowthStep >= 8) break;
      lastHeight = box.scrollHeight;
    }
  }
  // A long chapter is a hundred screens, so the walk is bounded by time as well as by steps.
  await walkDown(Date.now() + 6 * 60 * 1000);
  collect();
  // A reader that is still fetching its pages looks stuck: the walk above ends with a handful of
  // pictures while it says it is loading, or says it holds more pages than were found. Wait for it,
  // bounded, so a slow connection does not cost half the chapter.
  var LOADING_TEXT = /载入中|加载中|載入中|読み込み中|로딩 중/;
  function pageTotalHint() {
    var text = (document.body && document.body.innerText) || "";
    var counter = text.match(/\b(\d{1,3})\s*\/\s*(\d{1,3})\b/);
    var total = text.match(/\b(\d{1,3})\s*P\b/);
    return Math.max(counter ? Number(counter[2]) : 0, total ? Number(total[1]) : 0);
  }
  function readerLoading() {
    return LOADING_TEXT.test((document.body && document.body.innerText) || "");
  }
  var settleUntil = Date.now() + 20 * 1000;
  var quiet = 0;
  while (Date.now() < settleUntil && (readerLoading() || (items.length < pageTotalHint() && quiet < 6))) {
    box = scrollBox();
    try { box.scrollTo({ top: box.scrollHeight, behavior: "instant" }); } catch (e) { box.scrollTop = box.scrollHeight; }
    await new Promise(function (r) { setTimeout(r, 700); });
    var found = items.length;
    collect();
    quiet = items.length > found ? 0 : quiet + 1;
  }
  // A reader that loads a page only while it is near the screen can still be missing pages after one pass
  // (the settle wait above only jumps to the end). When it says it holds more pages than were found, or still
  // says it is loading, go back to the top and walk down once more, slowly enough for it to load them.
  // A page present in the document but not yet loaded (a spinner, an undrawn canvas) also means the first walk
  // went past it faster than the reader could fetch it; it is not counted until it has loaded.
  function pageNotLoaded() {
    return Array.prototype.some.call(document.querySelectorAll("canvas, img"), function (c) {
      if (known.has(c)) return false;
      var r = c.getBoundingClientRect();
      if (r.width < 100 || r.height < 100) return false;
      return c.tagName === "CANVAS" ? (c.width < MIN_SIDE || c.height < MIN_SIDE) : (!c.complete || c.naturalWidth < MIN_SIDE);
    });
  }
  if (items.length < pageTotalHint() || readerLoading() || pageNotLoaded()) {
    box = scrollBox();
    try { box.scrollTo({ top: 0, behavior: "instant" }); } catch (e) { box.scrollTop = 0; }
    await new Promise(function (r) { setTimeout(r, 400); });
    var beforeSecond = items.length;
    await walkDown(Date.now() + 2 * 60 * 1000);
    putInPageOrder(beforeSecond);
  }
  // A reader that sizes a page's canvas only when it draws it, near the screen, leaves some pages
  // uncounted however the walk went, and the count then changes from run to run. Each canvas that
  // is in the page but not yet counted is brought on screen and given a moment to draw.
  // Found late, a page would be filed after the ones that follow it. Elements outside the main
  // document (shadow roots, frames, detached ones) have no order against it, so those keep the
  // order they were found in.
  function putInPageOrder(countBefore) {
    var ordered = items.every(function (item) { return item.el && item.el.isConnected && item.el.getRootNode() === document; });
    if (items.length > countBefore && ordered) {
      items.sort(function (a, b) { return a.el.compareDocumentPosition(b.el) & 4 ? -1 : 1; });
    }
  }
  async function drawUnsized() {
    var until = Date.now() + 60 * 1000;
    var before = items.length;
    var unsized = Array.prototype.filter.call(document.querySelectorAll("canvas"), function (c) {
      // Icons and counters are small by design; only a canvas laid out at page size is waiting to draw.
      return !known.has(c) && (c.width < MIN_SIDE || c.height < MIN_SIDE) && c.getBoundingClientRect().width >= 100;
    });
    var misses = 0;
    for (var k = 0; k < unsized.length && k < 150 && Date.now() < until && misses < 8; k++) {
      try { unsized[k].scrollIntoView({ block: "center" }); } catch (e) { continue; }
      for (var waited = 0; waited < 1500 && (unsized[k].width < MIN_SIDE || unsized[k].height < MIN_SIDE); waited += 150) {
        await new Promise(function (r) { setTimeout(r, 150); });
      }
      var found = items.length;
      collect();
      misses = items.length > found ? 0 : misses + 1;
    }
    putInPageOrder(before);
  }
  await drawUnsized();
  box.scrollTop = 0;
  var CHAPTER_TEXT = /第\s*[\d０-９一二三四五六七八九十百零]+\s*[章话話回集卷期]|(?:chapter|chap|ch|episode|ep|vol)\.?\s*[\d.]+|[\d.]+\s*[화話话章]|^\s*#?\d+\s*$/i;
  var NEXT_TEXT = /^\s*(下一章|下一话|下一話|下一回|下章|下一頁|下一页|次の話|次へ|次話|다음\s*화|다음화|next\s*(chapter|ch\.?|episode)?|next\s*›|›|»)\s*$/i;
  function chapterLinks() {
    var out = [], keys = {};
    var anchors = document.querySelectorAll("a[href]");
    for (var i = 0; i < anchors.length && out.length < 500; i++) {
      var a = anchors[i];
      var text = (a.textContent || "").replace(/\s+/g, " ").trim().slice(0, 120);
      if (!text || !CHAPTER_TEXT.test(text)) continue;
      var u;
      try { u = new URL(a.href); } catch (e) { continue; }
      if (u.host !== location.host || !/^https?:$/.test(u.protocol)) continue;
      var key = u.origin + u.pathname;
      if (keys[key] || key === location.origin + location.pathname) continue;
      keys[key] = true;
      out.push({ title: text, url: key });
    }
    return out;
  }
  // rel=next is the site's own statement; the link text is the fallback. Java re-checks
  // that the address is on the same site.
  // Novel pages label the link with the next chapter's name and put "下一章:" before it as plain text.
  var NEXT_LABEL = /(下一章|下一话|下一話|下一回|下一頁|下一页|次の話|다음\s*화)\s*[:：]\s*$/;
  function nextChapter() {
    var el = document.querySelector('a[rel~="next"][href], link[rel~="next"][href]');
    if (!el) {
      var anchors = document.querySelectorAll("a[href]");
      for (var i = 0; i < anchors.length; i++) {
        if (NEXT_TEXT.test((anchors[i].textContent || "").replace(/\s+/g, " "))) { el = anchors[i]; break; }
      }
      for (var j = 0; !el && j < anchors.length; j++) {
        var before = anchors[j].previousSibling;
        if (before && before.nodeType === 3 && NEXT_LABEL.test(before.nodeValue)) el = anchors[j];
      }
    }
    return el ? el.href : "";
  }
  function first(selector, attr) {
    var el = document.querySelector(selector);
    return el ? (attr ? el.getAttribute(attr) : el.textContent) || "" : "";
  }
  // Reaction emotes, avatars and ads sit among the pages (a reader can end each chapter with a
  // row of emoji pictures). They are named by their own or their wrappers' class or id, or by the
  // file name, never by the series' own words (a comic can be called "Avatar"); or dropped for
  // being far smaller than the chapter's pages, square where they are tall, and repeated at one
  // size, which a unique small or square page such as a credits page is not.
  var NOISE = /emoji|emoticon|emote|reaction|avatar|gravatar|sticker|favicon|sponsor|advert/i;
  function markup(item) {
    var address = item.url || (item.el && (item.el.currentSrc || item.el.src)) || "";
    var text = address.split("?")[0].split("/").pop();
    var el = item.el;
    for (var up = 0; el && up < 4; up++, el = el.parentElement) {
      text += " " + (el.id || "") + " " + (typeof el.className === "string" ? el.className : "");
    }
    return text;
  }
  function sizeOf(item) {
    var el = item.el;
    if (!el) return null;
    var w = el.naturalWidth || el.width, h = el.naturalHeight || el.height;
    return w > 0 && h > 0 ? { w: w, h: h } : null;
  }
  function median(values) {
    return values.slice().sort(function (a, b) { return a - b; })[Math.floor(values.length / 2)];
  }
  var droppedSizes = [];
  // A series thumbnail above the chapter's title keeps the full-size file behind a small box, so the
  // natural-size rule below cannot tell it from a page; the width it is laid out at can.
  function shownWidth(item) {
    // A lazy page still in a spinner or placeholder box has no picture yet, so its box says nothing.
    if (item.kind !== "img" || !item.el || !item.el.getBoundingClientRect || !item.el.complete || !(item.el.naturalWidth > 0)) return 0;
    return item.el.getBoundingClientRect().width || 0;
  }
  function pagesOnly(list) {
    var sizes = list.map(sizeOf);
    var drop = list.map(function (item) { return NOISE.test(markup(item)); });
    var shown = list.map(shownWidth);
    var laidOut = shown.filter(function (w) { return w > 0; });
    if (laidOut.length >= 5) {
      var shownMedian = median(laidOut);
      shown.forEach(function (w, i) { if (w > 0 && w < shownMedian * 0.6) drop[i] = true; });
    }
    var known = sizes.filter(Boolean);
    // Fewer than five sized pictures give no reliable idea of what a page looks like.
    if (known.length >= 5) {
      var area = median(known.map(function (s) { return s.w * s.h; }));
      var width = median(known.map(function (s) { return s.w; }));
      var ratio = median(known.map(function (s) { return s.w / s.h; }));
      var sameSize = {};
      known.forEach(function (s) { sameSize[s.w + "x" + s.h] = (sameSize[s.w + "x" + s.h] || 0) + 1; });
      sizes.forEach(function (s, i) {
        if (!s) return;
        var small = s.w * s.h < area / 4 && s.w < width * 0.6;
        var square = s.w * s.h < area / 2 && s.w / s.h > 0.8 && s.w / s.h < 1.25 && ratio < 0.9 &&
          sameSize[s.w + "x" + s.h] >= 2;
        if (small || square) drop[i] = true;
      });
    }
    // A rule that would take out half the chapter is wrong for this site, not right.
    var dropped = drop.filter(Boolean).length;
    if (dropped * 2 > list.length) return list;
    // Their sizes go in the closing line: only a picture's size says whether it was a page.
    droppedSizes = list.map(function (item, i) { return drop[i] ? (sizes[i] ? sizes[i].w + "x" + sizes[i].h : "?") : ""; })
      .filter(Boolean).slice(0, 6);
    return list.filter(function (item, i) { return !drop[i]; });
  }
  var beforeShape = items.length;
  items = pagesOnly(items);
  var byShape = beforeShape - items.length;
  var titles = [document.title, first('meta[property="og:title"]', "content"), first("h1")]
    .map(function (t) { return t.replace(/\s+/g, " ").trim(); })
    .filter(function (t) { return t; });
  // The page's own words say what language its comic is in; the PC has no other way to know
  // for a Quick read, and a guess sends Japanese and Korean pages to the Chinese reader.
  var sample = titles.join("\n") + "\n" + ((document.body && document.body.innerText) || "").slice(0, 4000);
  // Where the chapter's number is most likely written: a reader's headings name the chapter, the
  // tab and social titles add the series and site. The PC reads the number from the first that has one.
  var chapterTitles = [first("h1"), first("h2"), first("h3"), first('meta[property="og:title"]', "content"), document.title]
    .map(function (t) { return (t || "").replace(/\s+/g, " ").trim().slice(0, 300); })
    .filter(function (t, i, all) { return t && all.indexOf(t) === i; });
  // What the page declares about the work, for the PC to fill a new title's blank author, summary
  // and cover. Novel sites often use og:novel:*; the cover is only an https address the PC checks.
  function meta(selectors) {
    for (var m = 0; m < selectors.length; m++) {
      var value = first(selectors[m], "content").replace(/\s+/g, " ").trim();
      if (value) return value;
    }
    return "";
  }
  var cover = meta(['meta[property="og:novel:cover"]', 'meta[property="og:image"]', 'meta[name="twitter:image"]']);
  Baihe.begin(nonce, JSON.stringify({ titles: titles, count: items.length, chapters: chapterLinks(), next: nextChapter(),
    lang: document.documentElement.lang || "", sample: sample, chapter_titles: chapterTitles,
    author: meta(['meta[property="og:novel:author"]', 'meta[property="book:author"]', 'meta[name="author"]']).slice(0, 200),
    summary: meta(['meta[property="og:novel:description"]', 'meta[property="og:description"]', 'meta[name="description"]']).slice(0, 2000),
    cover: /^https:\/\//.test(cover) && cover.length <= 2048 ? cover : "" }));
  // Counts only: a chapter that reports far fewer pictures than the reader's own page count is
  // explained by canvases not yet sized (the reader draws them as they come near) or by the shape filter.
  var unsized = 0;
  Array.prototype.forEach.call(document.querySelectorAll("canvas"), function (c) {
    if (!known.has(c) && (c.width < MIN_SIDE || c.height < MIN_SIDE)) unsized++;
  });
  Baihe.leftOut(nonce, unsized, byShape);
  Baihe.shapeSizes(nonce, droppedSizes.join(", "));
  // A novel chapter has no comic pictures: its prose is the container with the most text of its own
  // (text nodes and paragraphs directly inside it), so menus and comment lists around it are not taken.
  function chapterText() {
    var best = null, bestLen = 0;
    var all = document.querySelectorAll("article, main, section, div");
    for (var n = 0; n < all.length && n < 4000; n++) {
      var el = all[n], len = 0;
      for (var c = el.firstChild; c; c = c.nextSibling) {
        if (c.nodeType === 3) len += c.nodeValue.trim().length;
        else if (c.tagName === "P") len += (c.textContent || "").trim().length;
      }
      if (len > bestLen) { best = el; bestLen = len; }
    }
    if (!best || bestLen < 400) return "";
    return (best.innerText || best.textContent || "").split("\n")
      .map(function (t) { return t.trim(); })
      .filter(function (t) { return t.length > 1 && !/^(上一章|下一章|上一页|下一页)\s*[:：]/.test(t); }).join("\n");
  }
  if (items.length < 3) {
    var prose = chapterText();
    if (prose) {
      Baihe.text(nonce, prose);
      Baihe.done(nonce);
      return;
    }
  }

  function toBase64(blob) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(String(reader.result).split(",")[1] || ""); };
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }
  // Bytes the page lets this script read, or null when the site blocks it (a picture from
  // another host without CORS headers makes the canvas unreadable); the app then downloads it
  // itself with the page's cookies.
  async function bytesOf(img) {
    var src = img.currentSrc || img.src;
    // A host that never answers would otherwise hold "Reading pages" open forever; the abort
    // also covers a body that stops arriving.
    var abort = new AbortController();
    var timer = setTimeout(function () { abort.abort(); }, 30000);
    try {
      var response = await fetch(src, { credentials: "include", signal: abort.signal });
      if (response.ok) {
        var blob = await response.blob();
        return { type: blob.type || "image/jpeg", data: await toBase64(blob) };
      }
    } catch (e) { /* cross-origin, blocked or timed out: fall back to the pixels already on screen */
    } finally { clearTimeout(timer); }
    try {
      var canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      canvas.getContext("2d").drawImage(img, 0, 0);
      var url = canvas.toDataURL("image/png");
      return { type: "image/png", data: url.split(",")[1] || "" };
    } catch (e) {
      return null;
    }
  }

  // Pictures of the web view's own screen, asked of the app one strip at a time. The app crops
  // each strip, joins them and files the page itself: a site that disables reading canvases
  // disables it for every canvas this script could make, so nothing is joined here. The app
  // answers by calling the function below, which only this grab's secret name reaches.
  var snapWaiters = {};
  var snapCount = 0;
  // The answer is 1 when the strip was kept, 2 when it looked like a page not drawn yet, 3 when the
  // photo could not hold the whole box (kept it would join with rows missing), else 0.
  window["__baiheSnap" + nonce] = function (id, code) {
    var waiter = snapWaiters[id];
    if (waiter) { delete snapWaiters[id]; waiter(Number(code) || 0); }
  };
  var timedOut = false;
  function ask(send) {
    return new Promise(function (resolve) {
      var id = "s" + (++snapCount);
      var timer = setTimeout(function () { delete snapWaiters[id]; timedOut = true; resolve(0); }, 20000);
      snapWaiters[id] = function (code) { clearTimeout(timer); resolve(code); };
      send(id);
    });
  }
  // The phone cannot photograph the screen while Baihe is not in front (answer 4), and a page left in
  // the background may be frozen until the person returns, so its 20 s timer answers late. Either way
  // the photo is asked for again, for up to ten minutes, and that time is not charged to the walk.
  var AWAY_LIMIT_MS = 10 * 60 * 1000;
  var pausedTotal = 0, lastPause = 0;
  async function askOnScreen(send) {
    // One allowance for the whole walk: a person who never comes back must not cost ten minutes per page.
    var gaveUpAt = Date.now() + Math.max(0, AWAY_LIMIT_MS - pausedTotal);
    var away = 0;
    lastPause = 0;
    for (;;) {
      var started = Date.now();
      timedOut = false;
      var code = await ask(send);
      if (code === 0 && timedOut && Date.now() - started > 25000) code = 4;
      if (code !== 4 || Date.now() > gaveUpAt) {
        lastPause = away;
        pausedTotal += away;
        return code === 4 ? 0 : code;
      }
      await new Promise(function (resolve) { setTimeout(resolve, 1500); });
      away += Date.now() - started;
    }
  }
  // Toolbars, page counters and floating buttons sit over the pages on screen and would be
  // pictured with them, so they are hidden while strips are taken and shown again after.
  var hidden = [];
  // Only what lies outside the box the pages scroll in: nothing inside it is overlay.
  // A control bar's icons are pictures too; only a page-sized one marks a fixed element as the pages.
  function holdsPage(el) {
    var pictures = el.querySelectorAll("canvas, img, amp-img");
    for (var k = 0; k < pictures.length; k++) if (pictures[k].getBoundingClientRect().width >= MIN_SIDE) return true;
    return false;
  }
  function hideOverlays(box, except) {
    var all = document.querySelectorAll("body *");
    for (var n = 0; n < all.length && n < 6000; n++) {
      var el = all[n];
      if (el.contains(box) || el.contains(except)) continue;
      var style = getComputedStyle(el);
      // Inside the scroll box only a fixed element is an overlay (a reader's control bar stays on
      // screen while the pages move); an absolute one may be a page's own wrapper.
      if (box.contains(el) && (style.position !== "fixed" || holdsPage(el))) continue;
      if (/^(fixed|sticky|absolute)$/.test(style.position) && style.visibility !== "hidden") {
        hidden.push([el, el.style.visibility]);
        el.style.setProperty("visibility", "hidden", "important");
      }
    }
  }
  function showOverlays() {
    hidden.forEach(function (h) { if (h[1]) h[0].style.visibility = h[1]; else h[0].style.removeProperty("visibility"); });
    hidden = [];
  }
  // A reader draws a page after its picture arrives and marks it loading until then; on a slow
  // connection a picture taken sooner would be blank.
  // Waiting for slow pictures shares one budget across the chapter, so a bad connection costs
  // a bounded amount of time in total and the grab ends inside the app's time limit.
  var drawBudget = 120000;
  // Whole class words only: "lazyloading" and "lazyloaded" are a lazy loader's own marks on the
  // picture, not a reader's sign that the page is still being drawn.
  var LOADING = /(^|[\s_-])loading($|[\s_-])/, LOADED = /(^|[\s_-])loaded($|[\s_-])/;
  // The first ancestor holding another page-wide picture is the list of pages, where a
  // placeholder further down would hold every drawn page back. Icons, badges, spinners and the
  // img inside an amp-img are not another page.
  function isPageList(n, el) {
    var pictures = n.querySelectorAll("img, canvas, amp-img");
    for (var k = 0; k < pictures.length; k++) {
      var p = pictures[k];
      if (p === el || el.contains(p) || p.contains(el)) continue;
      if (p.getBoundingClientRect().width >= MIN_SIDE) return true;
    }
    return false;
  }
  function stillDrawing(el) {
    for (var n = el, d = 0; n && d < 3; n = n.parentElement, d++) {
      var cls = String(n.className || "");
      if (LOADED.test(cls)) return false;
      if (LOADING.test(cls)) return true;
      if (n === el) continue;
      if (isPageList(n, el)) return false;
      var marked = n.querySelectorAll('[class*="loading"]');
      for (var k = 0; k < marked.length; k++) if (LOADING.test(String(marked[k].className || ""))) return true;
    }
    return false;
  }
  async function waitDrawn(el) {
    for (var waited = 0; waited < 20000 && drawBudget > 0 && stillDrawing(el); waited += 500) {
      await new Promise(function (resolve) { setTimeout(resolve, 500); });
      drawBudget -= 500;
    }
  }
  // A reader that scrolls smoothly or re-lays out as neighbours draw is still moving after a fixed
  // wait, and a strip measured then would be photographed somewhere else, losing rows at the join.
  async function settle(el) {
    var last = el.getBoundingClientRect().top;
    for (var waited = 0; waited < 2000; waited += 100) {
      await new Promise(function (resolve) { setTimeout(resolve, 100); });
      var now = el.getBoundingClientRect().top;
      if (Math.abs(now - last) < 0.5 && waited >= 300) return;
      last = now;
    }
  }
  // Why the last page could not be photographed: the app counts the reasons for the closing summary.
  var why = "";
  function fail(reason) { why = reason; return false; }
  // A canvas taller than the screen is scrolled a screen at a time. False when the page cannot be
  // shown whole.
  // Pinched in, the page's measurements are in the layout viewport but the photo shows the zoomed
  // one, so every crop would land on the wrong rows. Compared with the layout width, not scale 1: a
  // desktop page fitted to the screen starts well below scale 1.
  function viewScale() {
    return (window.visualViewport && window.visualViewport.scale) || 1;
  }
  function zoomedIn() {
    return !!window.visualViewport && document.documentElement.clientWidth > window.visualViewport.width + 2;
  }
  // Where row `done` of the page is on screen. A page laid out at a fractional position cannot be
  // scrolled to exactly: the scroll lands on a whole pixel and leaves the page's top a fraction above
  // the screen, which failed every such page as "off screen above". Less than a pixel off is on screen.
  function screenRow(r, done) {
    var y = r.top + done;
    return y < 0 && y > -1 ? 0 : y;
  }
  // Brings the first row not yet taken to the top of the screen. Some readers ignore a script
  // scroll or re-lay out once their neighbours draw, so a miss is retried another way before the
  // page is given up on. At the end of the chapter the reader stops short and the row stays lower
  // down, which the caller's y accounts for.
  async function align(el, box, done) {
    var r, y;
    for (var tries = 0; tries < 3; tries++) {
      r = el.getBoundingClientRect();
      if (tries === 0) {
        box.scrollTop = Math.max(0, box.scrollTop + r.top + done);
      } else if (tries === 1) {
        el.scrollIntoView({ block: "start" });
        box.scrollTop = Math.max(0, box.scrollTop + el.getBoundingClientRect().top + done);
      } else {
        try {
          var target = document.elementFromPoint(window.innerWidth / 2, window.innerHeight / 2) || document.body;
          target.dispatchEvent(new WheelEvent("wheel", { deltaY: r.top + done, bubbles: true, cancelable: true }));
        } catch (e) { /* the reader does not take wheel scrolling either */ }
      }
      await settle(el);
      await waitDrawn(el);
      r = el.getBoundingClientRect();
      y = screenRow(r, done);
      if (y >= 0 && y < window.innerHeight) return { r: r, y: y };
    }
    return { r: r, y: y, side: y < 0 ? "above" : "below" };
  }
  // Strips kept for the page being photographed; a failed attempt gives them back before the next one.
  // One page that keeps moving or never draws must not hold the whole chapter.
  var PAGE_LIMIT_MS = 25 * 1000;
  var keptStrips = 0;
  // A strip that could not be removed stays in the join, so that page is never photographed again.
  var dropFailed = false;
  async function photographOnce(el, box, key) {
    keptStrips = 0;
    dropFailed = false;
    if (zoomedIn()) return fail("zoomed in");
    // The page is brought on screen first: a reader only fetches the pages it is near.
    el.scrollIntoView({ block: "center" });
    await waitDrawn(el);
    var first = el.getBoundingClientRect();
    if (first.width > window.innerWidth + 2) return fail("wider than screen");
    var height = first.height, done = 0, strips = 0, moves = 0, resizes = 0;
    // What the walk saw, for the closing line's shape check: the app compares the joined picture with it.
    var scale0 = viewScale(), trace = [];
    var pageUntil = Date.now() + PAGE_LIMIT_MS;
    hideOverlays(box, el);
    try {
      for (var guard = 0; guard < 40; guard++) {
        // A reader may lay a page out at a placeholder size and grow it when the picture is drawn,
        // so rows taken against the old height no longer cover the page: they are all taken again.
        var nowHeight = el.getBoundingClientRect().height;
        if (Math.abs(nowHeight - height) > 1) {
          for (; keptStrips > 0; keptStrips--) {
            if ((await ask(function (id) { Baihe.drop(nonce, id, key); })) !== 1) { dropFailed = true; return fail("photo failed"); }
          }
          if (++resizes > 3) return fail("kept resizing");
          height = nowHeight; done = 0; strips = 0; trace = [];
          // The restart is not charged to the step cap or the page's time, or a tall page that grew late could never be redone.
          guard = -1;
          pageUntil = Date.now() + PAGE_LIMIT_MS;
          continue;
        }
        if (done >= height - 1) break;
        if (Date.now() > pageUntil) return fail("too slow");
        var at = await align(el, box, done);
        if (zoomedIn()) return fail("zoomed in");
        var r = at.r, y = at.y;
        if (at.side) return fail("off screen " + at.side);
        var rows = Math.min(height - done, window.innerHeight - y);
        // A page that looks undrawn is asked for again, up to about eight seconds, then taken as it is.
        var code = 2;
        for (var attempt = 0; code === 2; attempt++) {
          if (attempt > 0) {
            // The reader may have swapped its placeholder for the picture, which moves the page.
            r = el.getBoundingClientRect();
            y = screenRow(r, done);
            if (y < 0 || y >= window.innerHeight) return fail("off screen " + (y < 0 ? "above" : "below"));
            rows = Math.min(height - done, window.innerHeight - y);
          }
          code = await askOnScreen(function (id) { Baihe.snap(nonce, id, key, r.left, y, r.width, rows, window.innerWidth, attempt >= 6 || drawBudget <= 0); });
          pageUntil += lastPause;
          if (code === 2) {
            await new Promise(function (resolve) { setTimeout(resolve, 1300); });
            drawBudget -= 1300;
          }
        }
        if (code === 3) return fail("cut short");
        if (code !== 1) return fail("photo failed");
        // The photo must show the rows that were measured: if the page moved meanwhile the strip is
        // discarded and taken again, and a page that keeps moving is skipped rather than joined with a gap.
        if (Math.abs(el.getBoundingClientRect().top + done - y) > 1) {
          // A strip that could not be removed would be joined twice, so the page is given up on.
          if ((await ask(function (id) { Baihe.drop(nonce, id, key); })) !== 1) { dropFailed = true; return fail("photo failed"); }
          if (++moves > 3) return fail("kept moving");
          guard--;
          continue;
        }
        moves = 0;
        strips++;
        trace.push(Math.round(y) + "+" + Math.round(rows));
        keptStrips = strips;
        done += rows;
      }
    } finally {
      // The scroll is not put back to where the page was found: that jump back to the previous page
      // before every next page was the view going back and forth, and each page is brought on screen anyway.
      // Shown again after every page, not once at the end: a grab that is cancelled or fails never reaches the end.
      showOverlays();
    }
    if (strips === 0 || done < height - 1) return fail("incomplete");
    Baihe.pageInfo(nonce, key, [Math.round(first.width), Math.round(height), Math.round(window.innerHeight),
      scale0.toFixed(2), viewScale().toFixed(2)].join(",") + "|" + trace.slice(0, 40).join(","));
    return (await ask(function (id) { Baihe.stitch(nonce, id, key); })) === 1 || fail("join failed");
  }
  // A page that fails leaves no strips behind, so the second attempt cannot join onto the first's rows.
  async function screenshotOf(el, box, key) {
    if (await photographOnce(el, box, key)) return true;
    var reason = why;
    for (; keptStrips > 0; keptStrips--) {
      if ((await ask(function (id) { Baihe.drop(nonce, id, key); })) !== 1) dropFailed = true;
    }
    why = reason;
    return false;
  }

  // Pictures are read four at a time, but handed over in page order.
  var reads = {};
  function ensureRead(upTo) {
    for (var j = 0; j <= upTo && j < items.length; j++) {
      if (!reads[j] && items[j].kind === "img") reads[j] = bytesOf(items[j].el);
    }
  }
  var retry = [];
  var canvasCount = 0;
  for (var c = 0; c < items.length; c++) if (items[c].kind === "canvas") canvasCount++;
  var canvasSeen = 0;
  // Some readers draw only the pages near their position and ignore a script scroll to the rest; the
  // reader's own page slider moves them. A tap at the page's share of the slider's length is that jump.
  async function jumpBySlider(slot) {
    var bar = document.querySelector("div.page-slider .slider-component .slider-body");
    if (!bar) return false;
    var rect = bar.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    var share = Math.min(1, Math.max(0, slot / Math.max(1, canvasCount - 1)));
    var across = rect.width >= rect.height;
    var x = rect.left + (across ? rect.width * share : rect.width / 2);
    var y = rect.top + (across ? rect.height / 2 : rect.height * share);
    var kinds = ["pointerdown", "mousedown", "pointerup", "mouseup", "click"];
    for (var k = 0; k < kinds.length; k++) {
      var Ctor = kinds[k].indexOf("pointer") === 0 && typeof PointerEvent === "function" ? PointerEvent : MouseEvent;
      bar.dispatchEvent(new Ctor(kinds[k], { bubbles: true, cancelable: true, clientX: x, clientY: y, view: window }));
    }
    await new Promise(function (resolve) { setTimeout(resolve, 800); });
    return true;
  }
  var walkStartedAt = Date.now();
  // Time for the photographing pass grows with the page count but is bounded: a reader that keeps
  // moving would otherwise loop for minutes and produce nothing. Pages not reached are named as missing.
  var photoUntil = walkStartedAt + Math.min(5 * 60 * 1000, Math.max(90 * 1000, 4000 * items.length));
  var RETRY_WINDOW_MS = Math.min(6 * 60 * 1000, photoUntil - walkStartedAt + 45 * 1000);
  for (var i = 0; i < items.length; i++) {
    ensureRead(i + 3);
    var item = items[i];
    try {
      if (item.kind === "url") {
        if (!seen[item.url]) { seen[item.url] = true; Baihe.pending(nonce, "p" + i, item.url); }
        continue;
      }
      if (item.kind === "canvas") {
        var slot = canvasSeen++;
        var shot = item.el.toDataURL("image/png");
        if (typeof shot === "string" && shot.indexOf("data:image") === 0) {
          Baihe.image(nonce, "p" + i, "", "image/png", shot.split(",")[1] || "");
          continue;
        }
        // The site disabled reading its canvas: take what the web view shows on screen instead.
        // A page that could not be photographed is tried again once the walk is over, not given up on.
        if (Date.now() > photoUntil + pausedTotal) { Baihe.why(nonce, "out of time"); Baihe.skipped(nonce, "p" + i); continue; }
        if (!(await screenshotOf(item.el, scrollBox(), "p" + i))) {
          // A photo that cannot hold the strip is a fixed geometry problem: a second look fails the same way.
          if (dropFailed || why === "cut short") { Baihe.why(nonce, why); Baihe.skipped(nonce, "p" + i); } else retry.push({ i: i, el: item.el, slot: slot });
        }
        continue;
      }
      var img = item.el;
      var src = img.currentSrc || img.src;
      if (seen[src]) continue;
      seen[src] = true;
      var got = await reads[i];
      if (got) Baihe.image(nonce, "p" + i, src.indexOf("http") === 0 ? src : "", got.type, got.data);
      else if (src.indexOf("http") === 0) Baihe.pending(nonce, "p" + i, src);
      else Baihe.skipped(nonce, "p" + i);
    } catch (e) {
      Baihe.skipped(nonce, "p" + i);
    }
  }
  // The reader redraws neighbours and re-lays out while the first walk goes past, which is what most
  // misses are; a second look at each missed page, in page order, finds them settled. A page that fails
  // twice is named, so the closing line can say which pages are missing.
  // The app gives up on a grab after nine minutes and would then keep nothing, so the second look
  // stops well before that and names the pages it did not reach.
  var retryUntil = walkStartedAt + RETRY_WINDOW_MS;
  for (var r = 0; r < retry.length; r++) {
    if (Date.now() > retryUntil + pausedTotal) { Baihe.why(nonce, "out of time"); Baihe.skipped(nonce, "p" + retry[r].i); continue; }
    try {
      var again = await screenshotOf(retry[r].el, scrollBox(), "p" + retry[r].i);
      // A page the reader would not scroll to is tried once more after jumping there by its slider.
      if (!again && /^off screen/.test(why) && Date.now() < retryUntil && await jumpBySlider(retry[r].slot)) {
        again = await screenshotOf(retry[r].el, scrollBox(), "p" + retry[r].i);
      }
      if (!again) { Baihe.why(nonce, why); Baihe.skipped(nonce, "p" + retry[r].i); }
    } catch (e) {
      Baihe.skipped(nonce, "p" + retry[r].i);
    }
  }
  Baihe.done(nonce);
})();

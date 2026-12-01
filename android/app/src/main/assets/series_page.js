// Reads a title's details and chapter list off a site's series page, recognised by its markup so no site is named here.
// Returns a JSON string: {"title", "cover", "summary", "total", "chapters": [{url, title, badge}], "loading"}.
(function () {
  var MAX = 1000;
  function clean(text) { return (text || "").replace(/\s+/g, " ").trim(); }
  // One entry per piece of text, in page order: inline neighbours ("Ch. 49" and "Episode 49") run together
  // in innerText, but they are separate text nodes.
  function lines(el) {
    var out = [], walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    for (var n = walker.nextNode(); n; n = walker.nextNode()) {
      var t = clean(n.nodeValue);
      if (t && t !== "·") out.push(t);
    }
    return out;
  }
  function coverOf(img) {
    var src = img.getAttribute("data-original") || img.currentSrc || img.src || "";
    // The cover is a real picture; site icons and platform logos are not, nor are pictures in pop-up panels.
    return src && !/favicon|\/style\/img\//i.test(src) && img.naturalWidth >= 100 && !img.closest(".modal") ? src : "";
  }
  // The title is the page's own heading; other titles listed in pop-up panels come after it.
  var heading = document.querySelector("h1");
  if (!heading) {
    var heads = document.querySelectorAll("h3");
    for (var h = 0; h < heads.length && !heading; h++) if (!heads[h].closest(".modal")) heading = heads[h];
  }
  var title = clean(heading && heading.textContent);
  var cover = "";
  // Look for the cover near the heading first, so a recommended title's picture further down is not taken for it.
  var scope = heading ? heading.parentElement : null;
  for (var depth = 0; scope && depth < 4 && !cover; depth++, scope = scope.parentElement) {
    var near = scope.querySelectorAll("img");
    for (var n = 0; n < near.length && !cover; n++) cover = coverOf(near[n]);
  }
  var imgs = document.querySelectorAll("img");
  for (var i = 0; i < imgs.length && !cover; i++) cover = coverOf(imgs[i]);
  var meta = document.querySelector('meta[property="og:description"], meta[name="description"]');
  var summary = clean(meta && meta.getAttribute("content"));
  var total = 0;
  // Only the first heading-sized line counts: "Latest 5 chapters" lines and other titles' cards come later or are not alone.
  var all = clean(document.body ? document.body.innerText : "").match(/(?:^|\s)(\d[\d,]*) chapters?\b/i);
  if (!all) all = clean(document.body ? document.body.innerText : "").match(/총\s*(\d[\d,]*)\s*화/);
  if (all) total = parseInt(all[1].replace(/,/g, ""), 10) || 0;

  // A chapter link points into the title's own address and ends in a reader page; a comment link on the same row
  // carries a #fragment, so it is skipped.
  var links = document.querySelectorAll('a[href*="/reader/"]');
  // Another markup puts each chapter at /<title>/<chapter> under a list row of its own.
  if (!links.length) links = document.querySelectorAll('.toon-link-s a[href], a[href*="/webtoons/"]');
  var seen = {}, chapters = [], lastLink = null;
  for (var j = 0; j < links.length && chapters.length < MAX; j++) {
    var a = links[j], url = a.href;
    if (a.hash || seen[url]) continue;
    seen[url] = true;
    var row = a.parentElement;
    var own = lines(a);
    // Some sites wrap the whole row in the link; then its own text pieces are the row.
    if (own.length >= 2) row = a;
    // The row is the nearest container that holds the chapter's words, not the whole list.
    for (var up = 0; row && row !== a && up < 3 && lines(row).length < 2; up++) {
      // Never climb to a container holding other chapters, or this chapter would borrow their words.
      if (row.parentElement && row.parentElement.querySelectorAll('a[href*="/reader/"]').length > 2) break;
      row = row.parentElement;
    }
    // Status badges such as "UP" are not part of the chapter's name.
    var parts = (row ? lines(row) : []).filter(function (t) { return !/^(UP|NEW|HOT)$/i.test(t); });
    var label = parts[0] || clean(a.textContent);
    var name = parts.length > 1 && !/\bago\b|^\d+\s*p\.?$|^\d{4}-\d\d-\d\d$/i.test(parts[1]) && parts[1].length <= 60 ? parts[1] : "";
    var when = "";
    for (var k = 1; k < parts.length; k++) if (/\bago\b|^\d{4}-\d\d-\d\d$/i.test(parts[k])) { when = parts[k]; break; }
    lastLink = a;
    chapters.push({ url: url, title: name && name !== label ? label + " · " + name : label, badge: when });
  }
  // A long list is often cut off at a "Load more" button after it. Each look presses it once while the site says
  // it has more; the loader looks again until nothing more arrives. Only a button that comes after the last chapter
  // counts (a summary or comments expander comes before or elsewhere), and a count that stops growing ends it.
  var progress = window.__baiheMore || (window.__baiheMore = { count: -1, stalls: 0 });
  progress.stalls = chapters.length === progress.count ? progress.stalls + 1 : 0;
  progress.count = chapters.length;
  var loading = false;
  if (lastLink && total > chapters.length && progress.stalls < 6) {
    var box = lastLink;
    for (var hop = 0; box && hop < 4 && !loading; hop++) {
      box = box.parentElement;
      var buttons = box ? box.querySelectorAll('button, [role="button"]') : [];
      for (var b = 0; b < buttons.length && !loading; b++) {
        var btn = buttons[b], words = clean(btn.textContent);
        if (/^(load|show|view|see)\s+more\b|more chapters|더\s*보기|加载更多|更多章节|もっと見る/i.test(words) &&
            !/comment|review|recommend|summary|synopsis|description|reply|replies|댓글|评论|コメント/i.test(words) &&
            !btn.disabled && btn.getAttribute("aria-disabled") !== "true" &&
            (lastLink.compareDocumentPosition(btn) & 4)) {
          btn.click();
          loading = true;
        }
      }
    }
  }
  return JSON.stringify({ title: title, cover: cover, summary: summary, total: total, chapters: chapters, loading: loading });
})();

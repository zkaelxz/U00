// Reads a title's details and chapter list off a site's series page, recognised by its markup so no site is named here.
// Returns a JSON string: {"title", "cover", "summary", "total", "chapters": [{url, title, badge}]}.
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
  var title = clean((document.querySelector("h1") || {}).textContent);
  var cover = "";
  var imgs = document.querySelectorAll("img");
  for (var i = 0; i < imgs.length && !cover; i++) {
    var src = imgs[i].getAttribute("data-original") || imgs[i].currentSrc || imgs[i].src || "";
    // The cover is the first real picture; site icons are not.
    if (src && !/favicon|\/style\/img\//i.test(src) && imgs[i].naturalWidth >= 100) cover = src;
  }
  var meta = document.querySelector('meta[property="og:description"], meta[name="description"]');
  var summary = clean(meta && meta.getAttribute("content"));
  var total = 0;
  // Only the first heading-sized line counts: "Latest 5 chapters" lines and other titles' cards come later or are not alone.
  var all = clean(document.body ? document.body.innerText : "").match(/(?:^|\s)(\d[\d,]*) chapters?\b/i);
  if (all) total = parseInt(all[1].replace(/,/g, ""), 10) || 0;

  // A chapter link points into the title's own address and ends in a reader page; a comment link on the same row
  // carries a #fragment, so it is skipped.
  var links = document.querySelectorAll('a[href*="/reader/"]');
  var seen = {}, chapters = [];
  for (var j = 0; j < links.length && chapters.length < MAX; j++) {
    var a = links[j], url = a.href;
    if (a.hash || seen[url]) continue;
    seen[url] = true;
    var row = a.parentElement;
    // The row is the nearest container that holds the chapter's words, not the whole list.
    for (var up = 0; row && up < 3 && lines(row).length < 2; up++) {
      // Never climb to a container holding other chapters, or this chapter would borrow their words.
      if (row.parentElement && row.parentElement.querySelectorAll('a[href*="/reader/"]').length > 2) break;
      row = row.parentElement;
    }
    var parts = row ? lines(row) : [];
    var label = clean(a.textContent) || parts[0] || "";
    var name = parts.length > 1 && !/\bago\b|^\d+\s*p\.?$/i.test(parts[1]) && parts[1].length <= 60 ? parts[1] : "";
    var when = "";
    for (var k = 1; k < parts.length; k++) if (/\bago\b/i.test(parts[k])) { when = parts[k]; break; }
    chapters.push({ url: url, title: name && name !== label ? label + " · " + name : label, badge: when });
  }
  return JSON.stringify({ title: title, cover: cover, summary: summary, total: total, chapters: chapters });
})();

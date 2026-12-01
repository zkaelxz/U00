// Reads a chapter's page pictures in reading order. The hidden page is scrolled a little further on every call so
// lazy pictures load; "atEnd" says the bottom was reached and nothing more is coming.
// Returns a JSON string: {"urls": [address], "atEnd": true|false}.
(function () {
  var MIN_SIDE = 200;
  var NOISE = /emoji|emoticon|emote|reaction|avatar|gravatar|sticker|favicon|sponsor|advert/i;
  var scroller = document.scrollingElement || document.documentElement;
  var before = scroller.scrollTop;
  window.scrollBy(0, Math.max(window.innerHeight, 400) * 2);
  var atEnd = scroller.scrollTop === before || scroller.scrollTop + window.innerHeight >= scroller.scrollHeight - 4;

  function source(img) {
    return img.getAttribute("data-original") || img.currentSrc || img.src || img.getAttribute("data-src") || "";
  }
  function markup(img, src) {
    var text = src.split("?")[0].split("/").pop();
    for (var el = img, up = 0; el && up < 4; up++, el = el.parentElement) {
      text += " " + (el.id || "") + " " + (typeof el.className === "string" ? el.className : "");
    }
    return text;
  }
  var found = [], seen = {};
  var imgs = document.images;
  for (var i = 0; i < imgs.length; i++) {
    var img = imgs[i], src = source(img);
    if (!src || seen[src] || img.closest(".modal")) continue;
    // A picture that has not loaded yet has no size to judge; it is seen again on a later call.
    if (!img.complete || !img.naturalWidth) continue;
    seen[src] = true;
    if (img.naturalWidth < MIN_SIDE || img.naturalHeight < MIN_SIDE) continue;
    if (NOISE.test(markup(img, src))) continue;
    found.push({ url: src, w: img.naturalWidth, h: img.naturalHeight });
  }
  // Ad banners run a page's full width but are only a few hundred px tall; judged against the chapter's own pages.
  var ratios = found.map(function (f) { return f.w / f.h; }).sort(function (a, b) { return a - b; });
  var portrait = ratios.length >= 5 && ratios[Math.floor(ratios.length / 2)] < 1;
  var urls = found.filter(function (f) { return !(portrait && f.w / f.h >= 2.5); }).map(function (f) { return f.url; });
  return JSON.stringify({ urls: urls, atEnd: atEnd });
})();

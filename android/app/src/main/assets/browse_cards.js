// Reads the title cards off a site's list page, recognised by their markup so no site is named here.
// Returns a JSON string: {"shape": "series" | "toon" | "", "cards": [{url, title, cover, badge}]}.
(function () {
  var MAX = 300;
  function pictureOf(root) {
    var imgs = root ? root.querySelectorAll("img") : [];
    for (var i = 0; i < imgs.length; i++) {
      var src = imgs[i].getAttribute("data-original") || imgs[i].currentSrc || imgs[i].src || imgs[i].getAttribute("data-src") || "";
      // Site icons and platform logos sit inside cards too; a cover is never one of them.
      if (src && !/favicon|\/style\/img\//i.test(src)) return src;
    }
    return "";
  }
  function clean(text) { return (text || "").replace(/\s+/g, " ").trim(); }
  var seen = {}, cards = [], shape = "";

  var toon = document.querySelectorAll('a.toon-link[href*="/webtoon/"]');
  if (toon.length) {
    shape = "toon";
    for (var i = 0; i < toon.length && cards.length < MAX; i++) {
      var a = toon[i], url = a.href;
      if (seen[url]) continue;
      var card = a.closest('[id^="toon_"]') || a.parentElement;
      var title = clean(a.getAttribute("title"));
      if (!title) continue;
      seen[url] = true;
      var badge = card ? card.querySelector(".badge-dark") : null;
      cards.push({ url: url, title: title, cover: pictureOf(card), badge: clean(badge && badge.textContent) });
    }
  } else {
    var links = document.querySelectorAll('a[href*="/series/"]');
    for (var j = 0; j < links.length && cards.length < MAX; j++) {
      var link = links[j], href = link.href;
      if (/\/reader\//.test(href) || seen[href]) continue;
      var name = clean(link.textContent);
      if (!name) continue;
      seen[href] = true;
      shape = "series";
      // Start above the link itself: its own classes can name a card (a hover style) and hold no picture.
      var box = link.parentElement.closest('article, li, [class*="card"]');
      // A container that holds several titles would give every card the first picture in the grid.
      var cover = box && box.querySelectorAll('a[href*="/series/"]').length <= 4 ? pictureOf(box) : "";
      cards.push({ url: href, title: name, cover: cover, badge: "" });
    }
  }
  return JSON.stringify({ shape: shape, cards: cards });
})();

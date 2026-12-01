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
  // The chapter count and score a card states, as one short line.
  function factsOf(box) {
    var text = clean(box.innerText || box.textContent);
    var parts = [];
    var chapters = text.match(/(\d[\d,.]*)\s*(?:ch\b|chapters?\b)/i);
    if (chapters) parts.push(chapters[1] + " ch");
    var score = text.match(/Score\s*([\d.]+)/i);
    if (score) parts.push("\u2605 " + score[1]);
    return parts.join(" \u00b7 ");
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
      var age = clean(badge && badge.textContent);
      cards.push({ url: url, title: title, cover: pictureOf(card), badge: age ? "Updated " + age : "" });
    }
  } else {
    // A card can hold several links to one title (the title itself, the cover, a full-card overlay), so
    // the shortest text is the title and the longer ones are the whole card's words.
    var links = document.querySelectorAll('a[href*="/series/"]');
    var best = {}, order = [];
    for (var j = 0; j < links.length; j++) {
      var link = links[j], href = link.href;
      if (/\/reader\//.test(href)) continue;
      var name = clean(link.textContent);
      if (!name) continue;
      if (!(href in best)) { order.push(href); best[href] = { name: name, link: link }; }
      else if (name.length < best[href].name.length) best[href] = { name: name, link: link };
    }
    for (var k = 0; k < order.length && cards.length < MAX; k++) {
      var entry = best[order[k]];
      shape = "series";
      var box = entry.link.parentElement.closest('article, li, [class*="card"]');
      // A container that holds several titles would give every card the first picture in the grid.
      var single = box && box.querySelectorAll('a[href*="/series/"]').length <= 4;
      cards.push({ url: order[k], title: entry.name, cover: single ? pictureOf(box) : "", badge: single ? factsOf(box) : "" });
    }
  }
  return JSON.stringify({ shape: shape, cards: cards });
})();

// Returns a JSON string with the open page's markup and the same-site scripts it loads, so a site's
// list data can be read from a real capture. Synchronous requests are used on purpose: the result goes
// back through evaluateJavascript, which cannot wait for a promise.
(function () {
  var MAX_FILE = 1500000, MAX_FILES = 8, MAX_HTML = 600000;
  var files = [];
  var seen = {};
  var scripts = document.querySelectorAll("script[src]");
  for (var i = 0; i < scripts.length && files.length < MAX_FILES; i++) {
    var src = scripts[i].src;
    if (!src || seen[src]) continue;
    seen[src] = true;
    try {
      if (new URL(src).origin !== location.origin) continue;
      var req = new XMLHttpRequest();
      req.open("GET", src, false);
      req.send();
      files.push({ url: src, status: req.status, text: (req.responseText || "").slice(0, MAX_FILE) });
    } catch (e) {
      files.push({ url: src, error: String(e) });
    }
  }
  return JSON.stringify({
    page: location.href,
    html: document.documentElement.outerHTML.slice(0, MAX_HTML),
    files: files
  });
})();

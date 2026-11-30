// Closes a full-screen pop-up ad while browsing in Grab. It only clicks a plain close
// button, and only inside a screen-covering fixed box that also has a "don't show today" button.
(function () {
  if (window.__baihePopupTries > 3) return;
  window.__baihePopupTries = (window.__baihePopupTries || 0) + 1;
  var CLOSE = /^[\s×✕✖xX]*(close|닫기|閉じる|关闭|關閉)[\s]*$/i;
  var SKIP_TODAY = /오늘|하루|today|今日|今天|不再|다시/i;
  function label(el) { return (el.textContent || "").trim(); }
  function covers(el) {
    var r = el.getBoundingClientRect();
    return r.width >= window.innerWidth * 0.5 && r.height >= window.innerHeight * 0.4;
  }
  // The nearest ancestor that is both fixed and screen-sized is the pop-up; a header's own
  // "close" button sits in a small box and is left alone.
  function popupOf(el) {
    for (var up = el; up && up !== document.body; up = up.parentElement) {
      if (getComputedStyle(up).position === "fixed" && covers(up)) return up;
    }
    return null;
  }
  var all = document.querySelectorAll("button, a, [role=button], span, div");
  for (var n = 0; n < all.length && n < 4000; n++) {
    var el = all[n];
    var text = label(el);
    if (text.length > 12 || !CLOSE.test(text) || SKIP_TODAY.test(text)) continue;
    // A wrapper has its button's text too, and clicking the wrapper would not reach the button.
    var inner = false;
    for (var c = 0; c < el.children.length; c++) if (label(el.children[c]) === text) inner = true;
    if (inner) continue;
    var box = popupOf(el);
    if (!box) continue;
    var others = box.querySelectorAll("button, a, [role=button], span, div");
    var hasSkipToday = false;
    for (var k = 0; k < others.length; k++) {
      var t = label(others[k]);
      if (t.length <= 16 && SKIP_TODAY.test(t)) { hasSkipToday = true; break; }
    }
    if (!hasSkipToday) continue;
    el.click();
    return;
  }
})();

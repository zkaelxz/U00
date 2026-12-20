// popup.js -- picks the target drama and kicks off a translate.
//
// The content script is injected here, on a click, rather than declared
// in the manifest: with activeTab that means this extension has no
// standing access to any site, and touches a page only when asked.

const els = {
  status: document.getElementById("status"),
  drama: document.getElementById("drama"),
  store: document.getElementById("store"),
  modeQuick: document.getElementById("modeQuick"),
  modeSave: document.getElementById("modeSave"),
  modeHint: document.getElementById("modeHint"),
  dramaPick: document.getElementById("dramaPick"),
  overlay: document.getElementById("overlay"),
  translate: document.getElementById("translate"),
  translateAll: document.getElementById("translateAll"),
  toggle: document.getElementById("toggle"),
  captureChapter: document.getElementById("captureChapter"),
  captureFromHere: document.getElementById("captureFromHere"),
  cancelCapture: document.getElementById("cancelCapture"),
  retryMissed: document.getElementById("retryMissed"),
  textDirection: document.getElementById("textDirection"),
  translateText: document.getElementById("translateText"),
  siteSubs: document.getElementById("siteSubs"),
  sendVideo: document.getElementById("sendVideo"),
  startLive: document.getElementById("startLive"),
  liveLanguage: document.getElementById("liveLanguage"),
  novelSection: document.getElementById("novelSection"),
  saveNovel: document.getElementById("saveNovel"),
  continueNovel: document.getElementById("continueNovel"),
  continueComic: document.getElementById("continueComic"),
  continueQuickNote: document.getElementById("continueQuickNote"),
  seriesCountRow: document.getElementById("seriesCountRow"),
  seriesCount: document.getElementById("seriesCount"),
  dramaTitle: document.getElementById("dramaTitle"),
  typeset: document.getElementById("typeset"),
  typesetAlign: document.getElementById("typesetAlign"),
  typesetMinFont: document.getElementById("typesetMinFont"),
  typesetStroke: document.getElementById("typesetStroke"),
  typesetFont: document.getElementById("typesetFont"),
  typesetErase: document.getElementById("typesetErase"),
  typesetFill: document.getElementById("typesetFill"),
  screenshot: document.getElementById("screenshot"),
  progress: document.getElementById("progress"),
  autoCreate: document.getElementById("autoCreate"),
  autoFill: document.getElementById("autoFill"),
  autoSeries: document.getElementById("autoSeries"),
  openLink: document.getElementById("openInBaihe"),
  allowSites: document.getElementById("allowSites"),
  notice: document.getElementById("notice"),
  noticeText: document.getElementById("noticeText"),
  noticeAction: document.getElementById("noticeAction"),
  controls: [...document.querySelectorAll(".pane select, .pane input, .pane button")],
};

// The service worker words this error; matching its opening is the only way to tell "no token" from
// "unreachable" without the popup reading the token itself.
const NO_TOKEN_PREFIX = "No token yet";
let noticeHandler = null;

// The Baihe app (not the extension bridge on 8756) serves the comic page. This is the default port
// (api/api_config.DEFAULT_PORT); /health reports the real one, which BAIHE_API_PORT or the service's
// set-port can move. Opening a tab to it needs no host permission, and the link carries only a drama id.
let APP_URL = "http://127.0.0.1:8600";
const dramaTitles = new Map();
const dramaMedia = new Map();

// The worker's saved "Automatic title options"; its defaults all on.
let auto = { create: true, fill: true, series: true };

function autoPickLabel(createEnabled) {
  return createEnabled ? "Auto: create or reuse from this page" : "Auto: reuse a matching title only";
}

const AUTO_FIELD_NAMES = { title_zh: "original title", title_en: "English title", source_url: "source link",
                           author: "author", summary: "summary" };

function describeAutoTitle({ created, title, series_id: seriesId, filled = [] }) {
  const name = `“${title}”`;
  if (created) return `Created ${name}${seriesId ? " in a series" : ""}.`;
  const added = filled.map((f) => AUTO_FIELD_NAMES[f]).filter(Boolean);
  if (!added.length) return `Using the existing ${name}.`;
  const list = added.length > 1 ? `${added.slice(0, -1).join(", ")} and ${added[added.length - 1]}` : added[0];
  return `Using the existing ${name}; filled its blank ${list}.`;
}

function showAutoOptions() {
  els.autoCreate.checked = auto.create;
  els.autoFill.checked = auto.fill;
  els.autoSeries.checked = auto.series;
  els.drama.options[0].textContent = autoPickLabel(auto.create);
}

function addDramaOption(id, title, mediaType) {
  const value = String(id);
  if (![...els.drama.options].some((o) => o.value === value)) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = mediaType ? `${title} (${mediaType})` : title;
    option.title = title;
    els.drama.appendChild(option);
  }
  dramaTitles.set(value, title);
  dramaMedia.set(value, mediaType || "");
}

// With no drama picked the app finds or creates the title this page belongs to; the picker then
// shows it, so the next send in this popup goes to the same one. A pick made by hand always wins.
// The title the app picked on its own. It stays out of the per-site memory, or every later series
// on the site would go into it without a prompt; a hand pick in the list clears it.
let autoPickedId = "";

// Whether page 1 is a cover cannot be told from the picture, so the person says; a cover is left as drawn.
function askFirstPageCover() {
  return window.confirm("Is page 1 a cover?\n\nOK = yes, leave it as it is.\nCancel = no, translate it.");
}

async function autoTitle(tab, kind) {
  say("Finding the title for this page…");
  await ensureContentScript(tab.id);
  const facts = await chrome.tabs.sendMessage(tab.id, { type: "pageFacts" });
  if (!facts || !facts.ok) return say((facts && facts.error) || "Couldn't read this page's title.", true);
  const made = await chrome.runtime.sendMessage({ type: "resolveTitle", ...facts.data, kind });
  if (!made || !made.ok) return say((made && made.error) || "Couldn't set up a title for this page.", true);
  const data = made.data;
  addDramaOption(data.drama_id, data.title, data.media_type);
  els.drama.value = String(data.drama_id);
  autoPickedId = String(data.drama_id);
  showDramaTitle();
  return { dramaId: data.drama_id, note: describeAutoTitle(data) };
}

async function saveAutoOption(name, value) {
  auto = { ...auto, [name]: value };
  showAutoOptions();
  await chrome.runtime.sendMessage({ type: "setAutoTitle", options: { [name]: value } });
}

function setControlsEnabled(enabled) {
  for (const el of els.controls) el.disabled = !enabled;
}

function showNotice(text, actionLabel, handler) {
  els.noticeText.textContent = text;
  els.noticeAction.textContent = actionLabel;
  noticeHandler = handler;
  els.notice.hidden = false;
  setControlsEnabled(false);
}

// Set while the "Allow <site>" buttons are showing: the action to repeat once one is granted.
let pendingRetry = null;

// The permission prompt can close the popup on some platforms, which would lose the in-memory retry.
// What to repeat is therefore kept in session storage (never in a content script's reach) and
// offered again the next time the popup opens on the same tab.
const PENDING_ACCESS_KEY = "pendingSiteAccess";

function retryFor(action) {
  return action.kind === "capture" ? () => runCapture(!!action.fromHere) : () => run(!!action.all);
}

async function rememberPendingAccess(tabId, origins, action) {
  try {
    await chrome.storage.session.set({ [PENDING_ACCESS_KEY]: { tabId, origins, action } });
  } catch (e) {
    // Without it the buttons still work while this popup stays open.
  }
}

async function forgetPendingAccess() {
  try {
    await chrome.storage.session.remove(PENDING_ACCESS_KEY);
  } catch (e) {
    // Nothing stored, or no session storage: nothing to forget.
  }
}

async function restorePendingAccess() {
  try {
    const stored = (await chrome.storage.session.get(PENDING_ACCESS_KEY))[PENDING_ACCESS_KEY];
    const tab = await activeTab();
    if (!stored || !tab || tab.id !== stored.tabId) return;
    say("Allow the site below to finish translating this page.", true);
    offerSiteAccess({ origins: stored.origins }, stored.action);
  } catch (e) {
    // A popup that cannot read the stored request just opens clean.
  }
}

// One button per origin, never one request for all of them: the origins come from the page, so a
// hostile page could otherwise bundle a real CDN with names it wants the person to approve unseen.
function offerSiteAccess(result, action) {
  pendingRetry = retryFor(action);
  els.allowSites.replaceChildren();
  const origins = [...new Set(result.origins || [])].filter(sitePattern);
  for (const origin of origins) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "primary";
    button.textContent = `Allow ${origin}`;
    button.addEventListener("click", () => allowSite(origin));
    els.allowSites.append(button);
  }
  els.allowSites.hidden = !origins.length;
  activeTab().then((tab) => {
    if (tab && tab.id && origins.length) return rememberPendingAccess(tab.id, origins, action);
  });
}

// chrome.permissions.request needs the click that happens here, which is why the worker only reports
// the need and never asks itself. The optional permission is per origin, so nothing broader is granted.
async function allowSite(origin) {
  const retry = pendingRetry;
  const pattern = sitePattern(origin);
  if (!retry || !pattern) return;
  try {
    const granted = await chrome.permissions.request({ origins: [pattern] });
    if (!granted) {
      say("Not allowed, so the page's images still can't be read.", true);
      els.allowSites.hidden = false;
      return;
    }
  } catch (e) {
    say(`Couldn't ask for that permission (${e.message}).`, true);
    els.allowSites.hidden = false;
    return;
  }
  pendingRetry = null;
  forgetPendingAccess();
  els.allowSites.hidden = true;
  retry();
}

// The status line shows two lines, so a longer message keeps its full text behind an (i) instead of pushing the popup past Chrome's 600 px cap.
function syncStatusHelp() {
  document.getElementById("statusHelp").hidden = els.status.scrollHeight <= els.status.clientHeight + 1;
  document.getElementById("help-status").textContent = els.status.textContent;
}

function say(message, bad = false) {
  showStatus(els.status, message, bad);
  syncStatusHelp();
  els.allowSites.hidden = true;
  // A new message replaces the result it described, so its link goes too.
  els.openLink.hidden = true;
}

function showDramaTitle() {
  // A <select> truncates long titles with no way to wrap them, so the full title is repeated
  // here (and as a tooltip) once one is picked.
  const title = dramaTitles.get(els.drama.value) || "";
  els.dramaTitle.textContent = title;
  els.dramaTitle.hidden = !title;
  els.drama.title = title;
  els.saveNovel.textContent = novelButtonLabel(title, dramaMedia.get(els.drama.value));
}

// The button names where the text will go, so a wrong pick shows before the click.
function novelButtonLabel(title, mediaType) {
  if (!title) return "Save text into a title";
  if ((mediaType || "").toLowerCase() !== "novel") return "Pick a novel title to save text";
  return `Save text into ${title}`;
}

// Offered only where the page reads as prose or the person has selected text; on a comic
// page the comic actions above are the ones that apply.
async function showNovelSection() {
  try {
    const tab = await activeTab();
    if (!tab || !tab.id) return;
    await ensureContentScript(tab.id);
    const status = await chrome.tabs.sendMessage(tab.id, { type: "status" });
    // A saved chapter needs a title, so quick translate leaves it out; the Text tab covers novels.
    els.novelSection.hidden = !els.store.checked || !(status && status.ok &&
                                (status.data.textPage || status.data.hasSelection));
    if (status && status.ok) els.siteSubs.checked = !!status.data.siteSubs;
  } catch (e) { /* a page the browser keeps extensions out of */ }
}

function showOpenLink(dramaId) {
  els.openLink.href = `${APP_URL}/#/comic/${dramaId}`;
  els.openLink.hidden = false;
}

// The result line has to say where pages went: a bare count left it unclear whether anything
// was saved.
function describeDestination({ sent, cached, store, dramaId }) {
  const title = dramaTitles.get(String(dramaId)) || "the title";
  const parts = [];
  if (!store) {
    if (sent) parts.push(`Drew ${sent} page${sent === 1 ? "" : "s"} on the page only, not saved`);
  } else if (sent) {
    parts.push(`Sent ${sent} page${sent === 1 ? "" : "s"} to ${title}`);
  }
  if (cached) {
    parts.push(store
      ? `${cached} already translated, not sent again`
      : `${cached} already translated, redrawn only`);
  }
  return parts;
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

function siteOf(url) {
  try {
    return new URL(url).host;
  } catch (e) {
    return "";
  }
}

async function ensureContentScript(tabId) {
  // Injecting twice is harmless -- content.js returns early if it is
  // already there.
  await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] });
}

// Names the exact place, because "Settings" alone sent people to the wrong section.
const NO_ENGINE_NOTE =
  "Connected, but no translation engine is chosen yet, so pages come back with their " +
  "original text only. In Baihe, open Settings → Browser extension and pick one under " +
  "“Translation engine”. Ollama is the one engine that needs no key in Baihe; it runs " +
  "Gemma 4 on Ollama's servers and is billed per token.";
// A copy on another computer can't open that card: it is shown only at the PC, and the engine is the PC's choice.
const NO_ENGINE_NOTE_REMOTE =
  "Connected, but the Baihe PC has no translation engine chosen for the extension yet, so pages " +
  "come back with their original text only. Ask whoever runs the Baihe PC to pick one in " +
  "Settings → Browser extension.";

const MAX_NAMED_PROBLEMS = 3;

// One line that accounts for every page, so a shortfall shows up as a
// mismatch between the counts instead of a quietly smaller total.
function summarizeCapture(data, { store, dramaId }) {
  const pages = (data.pages || []).length;
  const cached = data.cached || 0;
  const skipped = data.skipped || [];
  const failed = data.failed || [];
  const unreadable = data.unreadable || [];
  const saving = !!(store && dramaId);
  const notes = (data.pages || []).flatMap((p) => p.notes || []);

  const parts = [];
  if (data.captured !== undefined) {
    parts.push(`${data.captured} captured`);
    if (data.sent !== undefined) parts.push(`${data.sent} sent`);
    if (data.received !== undefined) parts.push(`${data.received} received`);
  }
  const reused = data.alreadyStored || 0;
  parts.push(`${pages - reused} translated`);
  if (saving && data.stored !== undefined) {
    parts.push(`${data.stored} stored in ${dramaTitles.get(String(dramaId)) || "the title"}`);
  }
  if (cached) parts.push(`${cached} already done`);
  if (reused) parts.push(`${reused} already in library`);
  if (skipped.length) parts.push(`${skipped.length} skipped as not a page`);
  if (data.unverified) {
    parts.push(`${data.unverified} read from the page's source image, so the text may not match what is drawn`);
  }

  const problems = [
    ...unreadable.map((u) => `page ${u.position}: ${u.error}`),
    ...failed.map((f) => `page ${f.position || "?"}: ${f.error}`),
  ];
  if (problems.length) {
    const shown = problems.slice(0, MAX_NAMED_PROBLEMS).join("; ");
    const more = problems.length > MAX_NAMED_PROBLEMS
      ? `; and ${problems.length - MAX_NAMED_PROBLEMS} more` : "";
    parts.push(`${problems.length} not delivered (${shown}${more})`);
  }

  const short = (data.sent !== undefined && data.received !== undefined &&
                 data.received < data.sent) ||
                (saving && data.stored !== undefined && data.stored < pages);
  const stopped = data.stopped && data.stopped.message;
  if (stopped) parts.push(stopped);
  // A cancel is the person's own choice, not a problem to colour red.
  const stoppedBad = !!stopped && data.stopped.reason !== "cancelled";
  const bad = problems.length > 0 || short || stoppedBad || notes.some((n) => n[0] === "error");
  return {
    text: parts.join(" · ") + (notes.length ? ` — ${notes[0][1]}` : ""),
    bad,
  };
}

async function load() {
  els.notice.hidden = true;
  say("Checking the app…");
  const health = await chrome.runtime.sendMessage({ type: "health" });
  if (!health || !health.ok) {
    if (health && health.error && health.error.startsWith(NO_TOKEN_PREFIX)) {
      showNotice("Paste your token to get started.", "Open options", () => chrome.runtime.openOptionsPage());
      say("Actions are off until a token is saved.");
    } else if (health && health.status === 401) {
      showNotice("Baihe didn't accept this token.", "Open options", () => chrome.runtime.openOptionsPage());
      say("Paste a new token from Baihe's Settings (Browser extension on the PC, Extension and Grab devices on another computer).");
    } else if (health && health.status === 403) {
      // The token is good but the account lacks the right, so a new token would not help: show Baihe's own reason.
      showNotice("Baihe refused this browser.", "Retry", load);
      say(health.error || "Ask the PC owner to turn on “Browser extension and Baihe Grab” for you in People and access.");
    } else {
      showNotice("Can't reach Baihe.", "Retry", load);
      // The Browser extension switch is on the PC's own Settings and does not gate a copy on another computer.
      const saved = (await chrome.runtime.sendMessage({ type: "getSettings" }))?.data || {};
      say(saved.serverUrl
        ? "Check that the Baihe PC is on and that the address in the extension's options is right."
        : "Check that Baihe is running and that Settings > Browser extension is switched on.");
    }
    return;
  }
  setControlsEnabled(true);
  const { data } = health;
  const settings = (await chrome.runtime.sendMessage({ type: "getSettings" })).data || {};
  if (settings.serverUrl) APP_URL = settings.serverUrl;
  else if (Number.isInteger(data.app_port)) APP_URL = `http://127.0.0.1:${data.app_port}`;
  els.drama.length = 1;
  auto = { ...auto, ...(settings.autoTitle || {}) };
  els.typeset.checked = settings.typeset === true;
  const look = settings.typesetStyle || {};
  els.typesetAlign.value = look.align || "auto";
  els.typesetMinFont.value = String(look.minFont || 0);
  els.typesetStroke.checked = look.stroke === true;
  els.typesetFont.value = look.font || "default";
  els.typesetErase.value = String(look.eraseGrow || 1);
  els.typesetFill.value = String(look.bubbleFill || 0);
  els.screenshot.checked = settings.screenshot === true;
  showAutoOptions();
  const tab = await activeTab();
  const site = siteOf(tab && tab.url);

  for (const drama of data.dramas || []) {
    const option = document.createElement("option");
    option.value = String(drama.id);
    option.textContent = drama.media_type
      ? `${drama.title} (${drama.media_type})`
      : drama.title;
    option.title = drama.title;
    dramaTitles.set(option.value, drama.title);
    dramaMedia.set(option.value, drama.media_type || "");
    els.drama.appendChild(option);
  }
  // Reading a long series shouldn't be a per-page decision.
  const remembered = (settings.dramaBySite || {})[site];
  if (remembered) els.drama.value = String(remembered);
  showDramaTitle();
  els.overlay.checked = settings.overlay !== false;
  setSaveMode(settings.quickTranslate !== true, { remember: false });

  const direction = settings.textDirection || { source: "zh", target: "en" };
  const directionValue = `${direction.source}:${direction.target}`;
  if ([...els.textDirection.options].some((o) => o.value === directionValue)) {
    els.textDirection.value = directionValue;
  }

  const stale = staleExtensionNote(data, settings.serverUrl);
  if (stale) say(stale, true);
  else say(data.engine_configured ? "Connected. Ready to translate." : settings.serverUrl ? NO_ENGINE_NOTE_REMOTE : NO_ENGINE_NOTE);
}

let pageRunInFlight = false;

// Quick translate sends with store=false, so a title picked earlier must not ride along: it
// would make a no-save read look like it belonged to that title.
function pickedDrama() {
  return !els.store.checked || !els.drama.value ? null : Number(els.drama.value);
}

async function run(all) {
  // Claimed before any await: a second click lands while activeTab() is pending.
  if (pageRunInFlight || captureInFlight) return;
  pageRunInFlight = true;
  els.cancelCapture.hidden = false;
  // A capture started now would send the same pages a second time.
  els.captureChapter.disabled = true;
  els.captureFromHere.disabled = true;
  try {
    const tab = await activeTab();
    if (!tab || !tab.id) return say("No active tab.", true);
    let dramaId = pickedDrama();
    let autoNote = "";
    if (els.store.checked && !dramaId) {
      const made = await autoTitle(tab, "comic");
      if (!made) return;
      ({ dramaId, note: autoNote } = made);
    }
    say(all ? "Reading every visible page…" : "Reading this page…");
    forgetPendingAccess();
    await ensureContentScript(tab.id);
    // Prefer the host the page reports about itself: `tab.url` is only
    // populated when this extension has access to that tab, and keying
    // the per-site memory on an empty string would make every site share
    // one remembered drama.
    let site = siteOf(tab.url);
    if (!site) {
      const status = await chrome.tabs.sendMessage(tab.id, { type: "status" });
      if (status && status.ok) site = status.data.host || "";
    }
    // An automatic title is not remembered for the site: the next series there needs its own.
    if (dramaId && site && String(dramaId) !== autoPickedId) {
      await chrome.runtime.sendMessage({ type: "rememberDrama", site, dramaId });
    }
    await chrome.tabs.sendMessage(tab.id, {
      type: "setOverlays", visible: els.overlay.checked });
    await chrome.storage.local.set({ overlay: els.overlay.checked });

    const result = await chrome.tabs.sendMessage(tab.id, {
      type: "translateVisible", dramaId, store: els.store.checked, all });
    if (!result || !result.ok) {
      say((result && result.error) || "That didn't work.", true);
      if (result && result.code === "NEEDS_SITE_ACCESS") offerSiteAccess(result, { kind: "run", all });
      return;
    }
    const summary = summarizeCapture(result.data, { store: els.store.checked, dramaId });
    const saved = (result.data.pages || []).filter((p) => p.stored).length;
    say(autoNote ? `${autoNote} ${summary.text}` : summary.text, summary.bad);
    if (result.data.origins) offerSiteAccess(result.data, { kind: "run", all });
    if (els.store.checked && dramaId && saved) showOpenLink(dramaId);
  } catch (e) {
    // The usual cause is a page the browser won't let an extension into
    // (the Chrome Web Store, a PDF viewer, chrome:// pages).
    say(`Couldn't run on this page (${e.message}).`, true);
  } finally {
    pageRunInFlight = false;
    els.cancelCapture.hidden = true;
    els.captureChapter.disabled = false;
    els.captureFromHere.disabled = false;
  }
}

// Interim status from a long translateVisible run in the page.
chrome.runtime.onMessage.addListener((message) => {
  if (message && message.type === "progress" && message.text) {
    say(message.text);
    const fraction = Number.isFinite(message.fraction) ? message.fraction : null;
    els.progress.hidden = fraction === null;
    if (fraction !== null) els.progress.value = fraction;
  }
});

// Scrolls the reader and translates every page it mounts. The work runs in
// the page, so it carries on if this popup closes; the page shows its own
// progress and Cancel for that case.
function showCapturing(running) {
  if (!running) els.progress.hidden = true;
  els.cancelCapture.hidden = !running;
  els.captureChapter.disabled = running;
  els.captureFromHere.disabled = running;
  els.continueComic.disabled = running;
  els.continueNovel.disabled = running;
  // The page refuses a plain translate during a capture; disabling the buttons says why up front.
  els.translate.disabled = running;
  els.translateAll.disabled = running;
}

let captureInFlight = false;

async function runCapture(fromHere) {
  if (pageRunInFlight || captureInFlight) return;
  captureInFlight = true;
  try {
    await startCapture(fromHere);
  } finally {
    captureInFlight = false;
  }
}

async function startCapture(fromHere) {
  const tab = await activeTab();
  if (!tab || !tab.id) return say("No active tab.", true);
  let dramaId = pickedDrama();
  let autoNote = "";
  if (els.store.checked && !dramaId) {
    const made = await autoTitle(tab, "comic");
    if (!made) return;
    ({ dramaId, note: autoNote } = made);
  }
  say("Looking for the chapter's pages…");
  els.retryMissed.hidden = true;
  forgetPendingAccess();
  showCapturing(true);
  try {
    await ensureContentScript(tab.id);
    if (dramaId && String(dramaId) !== autoPickedId) {
      const status = await chrome.tabs.sendMessage(tab.id, { type: "status" });
      const site = siteOf(tab.url) || (status && status.ok ? status.data.host : "");
      if (site) await chrome.runtime.sendMessage({ type: "rememberDrama", site, dramaId });
    }
    await chrome.tabs.sendMessage(tab.id, { type: "setOverlays", visible: els.overlay.checked });
    await chrome.storage.local.set({ overlay: els.overlay.checked });
    const result = await chrome.tabs.sendMessage(tab.id, {
      type: "captureChapter", dramaId, store: els.store.checked, fromHere,
      firstPageIsCover: fromHere ? false : askFirstPageCover() });
    if (!result || !result.ok) {
      say((result && result.error) || "That didn't work.", true);
      if (result && result.code === "NEEDS_SITE_ACCESS") offerSiteAccess(result, { kind: "capture", fromHere });
      return;
    }
    const { message, translated = 0, stored = 0 } = result.data;
    const store = els.store.checked;
    const destination = describeDestination({
      sent: store ? stored : translated, cached: 0, store, dramaId }).join(", ");
    const line = destination ? `${message} ${destination}.` : message;
    say(autoNote ? `${autoNote} ${line}` : line, result.data.reason === "error" || result.data.failed > 0);
    els.retryMissed.hidden = !(result.data.missedCount > 0);
    if (result.data.origins) offerSiteAccess(result.data, { kind: "capture", fromHere });
    if (store && dramaId && stored) showOpenLink(dramaId);
  } catch (e) {
    say(`Couldn't run on this page (${e.message}).`, true);
  } finally {
    showCapturing(false);
  }
}

// Carries on chapter after chapter in the active tab. The run lives in the service worker, so it
// goes on if this popup closes; its closing line arrives as seriesDone, or is read back on reopening.
async function runContinue(kind) {
  if (pageRunInFlight || captureInFlight) return;
  const tab = await activeTab();
  if (!tab || !tab.id) return say("No active tab.", true);
  let dramaId = pickedDrama();
  if (kind === "novel" && dramaId && (dramaMedia.get(els.drama.value) || "").toLowerCase() !== "novel") {
    return say("Pick a novel title to save the text into.", true);
  }
  if (!dramaId && (kind === "novel" || els.store.checked)) {
    const made = await autoTitle(tab, kind);
    if (!made) return;
    dramaId = made.dramaId;
  }
  const limit = Math.min(Math.max(Number(els.seriesCount.value) || 1, 1), 50);
  showCapturing(true);
  say("Starting the first chapter…");
  try {
    await ensureContentScript(tab.id);
    const result = await chrome.runtime.sendMessage({
      type: "startSeries", tabId: tab.id, kind, dramaId, store: els.store.checked, limit,
      firstPageIsCover: askFirstPageCover() });
    if (!result || !result.ok) {
      showCapturing(false);
      return say((result && result.error) || "That didn't work.", true);
    }
  } catch (e) {
    showCapturing(false);
    say(`Couldn't run on this page (${e.message}).`, true);
  }
}

chrome.runtime.onMessage.addListener((message) => {
  if (!message) return;
  if (message.type === "seriesProgress") say(message.text);
  if (message.type === "seriesDone") {
    showCapturing(false);
    say(message.text, !!message.failed);
  }
});

// A popup reopened mid-capture picks the run back up.
async function syncCaptureUi() {
  try {
    const series = await chrome.runtime.sendMessage({ type: "seriesStatus" });
    if (series && series.ok && series.data.running) {
      showCapturing(true);
      say(series.data.text);
      return;
    }
  } catch (e) { /* worker not reachable */ }
  try {
    const tab = await activeTab();
    const status = await chrome.tabs.sendMessage(tab.id, { type: "status" });
    const capture = status && status.ok && (status.data.capture || status.data.visibleRun);
    if (capture) {
      showCapturing(true);
      say(capture.text);
    }
  } catch (e) { /* no content script on this tab yet */ }
}

chrome.runtime.onMessage.addListener((message) => {
  if (!message || message.type !== "captureDone") return;
  showCapturing(false);
  // A popup that was closed during the run never saw the result; one that
  // started it says it itself, with the saved-destination detail.
  if (!captureInFlight && !pageRunInFlight && message.text) say(message.text, !!message.failed);
});

async function runText() {
  const tab = await activeTab();
  if (!tab || !tab.id) return say("No active tab.", true);
  const [sourceLanguage, targetLanguage] = els.textDirection.value.split(":");
  await chrome.storage.local.set({ textDirection: { source: sourceLanguage, target: targetLanguage } });
  say("Reading the page's text…");
  try {
    await ensureContentScript(tab.id);
    const result = await chrome.tabs.sendMessage(tab.id, {
      type: "translatePageText", sourceLanguage, targetLanguage, store: els.store.checked });
    if (!result || !result.ok) {
      return say((result && result.error) || "That didn't work.", true);
    }
    const notes = result.data.notes || [];
    const parts = [result.data.fromSelection
      ? "Translated the selected text" : "Translated the page's main text block"];
    if (result.data.truncated) parts.push("truncated to fit");
    say(parts.join(", ") + (notes.length ? ` — ${notes[0][1]}` : ""),
        notes.some((n) => n[0] === "error"));
  } catch (e) {
    // The usual cause is a page the browser won't let an extension into
    // (the Chrome Web Store, a PDF viewer, chrome:// pages).
    say(`Couldn't run on this page (${e.message}).`, true);
  }
}

// A second press while the first is on its way would queue a second title and a second paid run.
let videoInFlight = false;

async function runVideo(type, extra, busy, done) {
  if (videoInFlight) return;
  videoInFlight = true;
  els.sendVideo.disabled = els.startLive.disabled = true;
  try {
    const tab = await activeTab();
    if (!tab || !tab.url) return say("No active tab.", true);
    say(busy);
    const result = await chrome.runtime.sendMessage({ type, url: tab.url, ...extra });
    if (!result || !result.ok) return say((result && result.error) || "That didn't work.", true);
    const data = result.data || {};
    say(typeof done.text === "function" ? done.text(data) : done.text);
    els.openLink.href = `${APP_URL}/${done.route(data)}`;
    els.openLink.hidden = false;
  } catch (e) {
    say(`Couldn't reach the extension's background (${e.message}).`, true);
  } finally {
    videoInFlight = false;
    els.sendVideo.disabled = els.startLive.disabled = false;
  }
}

const runSendVideo = () => runVideo("sendVideo", {}, "Sending the video link to Baihe…", {
  text: "Sent. Baihe is downloading and subtitling it; follow it in Baihe's Jobs.",
  route: (data) => `#/drama/${data.drama_id}`,
});
const runStartLive = () => runVideo("startLive", { sourceLanguage: els.liveLanguage.value }, "Starting Live…", {
  text: (data) => (data.joined ? "Live was already running on this stream; you've joined it in Baihe's Live page."
                                : "Live started on the PC. Watch it in Baihe's Live page."),
  route: () => "#/live",
});

function describeSiteSubs(data) {
  if (!data.media) return "No video or audio on this page.";
  if (!data.found) return "Not in your library. “Subtitle this video” sends it to Baihe.";
  if (!data.count) return `${data.title || "Your title"} has no English lines yet.`;
  const lines = `${data.count} line${data.count === 1 ? "" : "s"}${data.cutOff ? ", the first part only" : ""}`;
  return `Showing ${data.title || "your title"} (${lines}).`;
}

async function runSiteSubs() {
  const on = els.siteSubs.checked;
  const tab = await activeTab();
  if (!tab || !tab.id) return say("No active tab.", true);
  try {
    await ensureContentScript(tab.id);
    if (on) say("Looking for this video in Baihe…");
    const result = await chrome.tabs.sendMessage(tab.id, { type: "showSiteSubs", on });
    if (!result || !result.ok) {
      els.siteSubs.checked = false;
      return say((result && result.error) || "That didn't work.", true);
    }
    if (!on) return say("Baihe subs off.");
    const data = result.data || {};
    // A later switch of the toggle already answered for this page.
    if (data.superseded) return;
    els.siteSubs.checked = !!(data.found && data.count);
    say(describeSiteSubs(data), !els.siteSubs.checked);
  } catch (e) {
    els.siteSubs.checked = false;
    say(`Couldn't run on this page (${e.message}).`, true);
  }
}

// One line for the save's outcome: whether a chapter was added, and from what.
function describeNovelSave(data) {
  const title = dramaTitles.get(String(data.drama_id)) || "the title";
  if (!data.saved) return `Already saved in ${title}; nothing was added.`;
  const from = data.fromSelection ? "the selected text" : "the page's main text";
  return `Saved ${from} (${data.chars} characters) into ${title} as a new chapter.`;
}

let novelSaveInFlight = false;

async function runSaveNovel() {
  if (novelSaveInFlight) return;
  let dramaId = pickedDrama();
  if (dramaId && (dramaMedia.get(els.drama.value) || "").toLowerCase() !== "novel") {
    return say("Pick a novel title to save the text into.", true);
  }
  novelSaveInFlight = true;
  els.saveNovel.disabled = true;
  try {
    const tab = await activeTab();
    if (!tab || !tab.id) return say("No active tab.", true);
    let autoNote = "";
    if (!dramaId) {
      const made = await autoTitle(tab, "novel");
      if (!made) return;
      ({ dramaId, note: autoNote } = made);
    }
    say("Saving the text…");
    await ensureContentScript(tab.id);
    const result = await chrome.tabs.sendMessage(tab.id, { type: "saveNovelText", dramaId });
    if (!result || !result.ok) return say((result && result.error) || "That didn't work.", true);
    const line = describeNovelSave({ ...result.data, drama_id: dramaId });
    say(autoNote ? `${autoNote} ${line}` : line);
  } catch (e) {
    say(`Couldn't run on this page (${e.message}).`, true);
  } finally {
    novelSaveInFlight = false;
    els.saveNovel.disabled = false;
  }
}

els.drama.addEventListener("change", () => {
  autoPickedId = "";
  showDramaTitle();
});
els.autoCreate.addEventListener("change", () => saveAutoOption("create", els.autoCreate.checked));
els.autoFill.addEventListener("change", () => saveAutoOption("fill", els.autoFill.checked));
els.autoSeries.addEventListener("change", () => saveAutoOption("series", els.autoSeries.checked));
els.screenshot.addEventListener("change", () =>
  chrome.runtime.sendMessage({ type: "setScreenshot", on: els.screenshot.checked }));
function saveTypesetStyle() {
  chrome.runtime.sendMessage({ type: "setTypesetStyle", style: {
    align: els.typesetAlign.value, minFont: els.typesetMinFont.value, stroke: els.typesetStroke.checked,
    eraseGrow: els.typesetErase.value, bubbleFill: els.typesetFill.value, font: els.typesetFont.value } });
}
for (const el of [els.typesetFont, els.typesetAlign, els.typesetMinFont, els.typesetStroke, els.typesetErase, els.typesetFill]) el.addEventListener("change", saveTypesetStyle);
els.typeset.addEventListener("change", () =>
  chrome.runtime.sendMessage({ type: "setTypeset", on: els.typeset.checked }));
els.translate.addEventListener("click", () => run(false));
els.translateAll.addEventListener("click", () => run(true));
els.captureChapter.addEventListener("click", () => runCapture(false));
els.captureFromHere.addEventListener("click", () => runCapture(true));
els.cancelCapture.addEventListener("click", async () => {
  const tab = await activeTab();
  try {
    await chrome.runtime.sendMessage({ type: "cancelSeries" });
    await chrome.tabs.sendMessage(tab.id, { type: "cancelCapture" });
    say("Cancelling…");
  } catch (e) {
    say(`Couldn't reach this page (${e.message}).`, true);
  }
});
els.retryMissed.addEventListener("click", async () => {
  const tab = await activeTab();
  els.retryMissed.disabled = true;
  say("Retrying the missed pages…");
  try {
    const result = await chrome.tabs.sendMessage(tab.id, { type: "retryMissed" });
    if (!result || !result.ok) return say((result && result.error) || "That didn't work.", true);
    say(result.data.message, result.data.missedCount > 0);
    els.retryMissed.hidden = !(result.data.missedCount > 0);
  } catch (e) {
    say(`Couldn't reach this page (${e.message}).`, true);
  } finally {
    els.retryMissed.disabled = false;
  }
});
els.translateText.addEventListener("click", runText);
els.siteSubs.addEventListener("change", runSiteSubs);
els.sendVideo.addEventListener("click", runSendVideo);
els.startLive.addEventListener("click", runStartLive);
els.saveNovel.addEventListener("click", runSaveNovel);
els.continueNovel.addEventListener("click", () => runContinue("novel"));
els.continueComic.addEventListener("click", () => runContinue("comic"));
// Applied at once, like Show / hide, so the switch is never a setting that waits for the next run.
els.overlay.addEventListener("change", async () => {
  const visible = els.overlay.checked;
  await chrome.storage.local.set({ overlay: visible });
  const tab = await activeTab();
  if (!tab || !tab.id) return;
  try {
    await ensureContentScript(tab.id);
    await chrome.tabs.sendMessage(tab.id, { type: "setOverlays", visible });
  } catch (e) {
    say(`Couldn't reach this page (${e.message}).`, true);
  }
});
els.toggle.addEventListener("click", async () => {
  const tab = await activeTab();
  if (!tab || !tab.id) return;
  try {
    await ensureContentScript(tab.id);
    const result = await chrome.tabs.sendMessage(tab.id, { type: "toggleOverlays" });
    if (result && result.ok) {
      els.overlay.checked = result.data.visible;
      await chrome.storage.local.set({ overlay: result.data.visible });
      say(result.data.visible ? "Translations shown." : "Translations hidden.");
    }
  } catch (e) {
    say(`Couldn't reach this page (${e.message}).`, true);
  }
});
els.openLink.addEventListener("click", (event) => {
  // An extension popup can't follow a plain link into a new tab on its own.
  event.preventDefault();
  chrome.tabs.create({ url: els.openLink.href });
});
els.noticeAction.addEventListener("click", () => noticeHandler && noticeHandler());

// The checkbox stays the single source of truth for "save or not" that the senders read; the
// two buttons only drive it, and the choice is remembered so a reader who only ever quick
// translates does not flip it on every open.
function setSaveMode(save, { remember = true } = {}) {
  els.store.checked = save;
  els.modeSave.setAttribute("aria-pressed", String(save));
  els.modeQuick.setAttribute("aria-pressed", String(!save));
  els.modeHint.hidden = save;
  els.dramaPick.hidden = !save;
  // Each chapter's drawing is lost when the tab moves to the next, so a quick run would pay for pages nobody sees.
  els.continueComic.hidden = !save;
  els.seriesCountRow.hidden = !save;
  els.continueQuickNote.hidden = save;
  showNovelSection();
  if (remember) chrome.storage.local.set({ quickTranslate: !save }).catch(() => {});
}
els.modeQuick.addEventListener("click", () => setSaveMode(false));
els.modeSave.addEventListener("click", () => setSaveMode(true));

// The lettering controls live on their own view so neither view needs to scroll inside Chrome's 600 px popup cap.
function showLettering(open) {
  document.getElementById("mainView").hidden = open;
  document.getElementById("letteringView").hidden = !open;
  (open ? document.getElementById("letteringBack") : document.getElementById("openLettering")).focus();
}
document.getElementById("openLettering").addEventListener("click", () => showLettering(true));
document.getElementById("letteringBack").addEventListener("click", () => showLettering(false));

const TAB_KEY = "popupTab";
const tabButtons = [...document.querySelectorAll('[role="tab"]')];

function selectTab(button, { focus = false } = {}) {
  for (const tab of tabButtons) {
    const on = tab === button;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    document.getElementById(tab.getAttribute("aria-controls")).hidden = !on;
  }
  if (focus) button.focus();
  try { localStorage.setItem(TAB_KEY, button.id); } catch (e) { /* the tab just isn't remembered */ }
}

tabButtons.forEach((tab, i) => {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (event) => {
    const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
    if (step) selectTab(tabButtons[(i + step + tabButtons.length) % tabButtons.length], { focus: true });
  });
});
try {
  const saved = tabButtons.find((tab) => tab.id === localStorage.getItem(TAB_KEY));
  if (saved) selectTab(saved);
} catch (e) { /* storage blocked: start on Page */ }

load().then(syncCaptureUi).then(restorePendingAccess).then(showNovelSection);

// Runs extension/content.js and extension/background.js against a fake
// browser (no network, no real DOM) and prints one JSON result per scenario.
// tests/test_extension_tainted_canvas.py drives it; see there for the intent.
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "extension");
const read = (name) => fs.readFileSync(path.join(root, name), "utf8");

const TAINT = Object.assign(
  new Error("Failed to execute 'toBlob' on 'HTMLCanvasElement': Tainted canvases may not be exported."),
  { name: "SecurityError" });

const JPEG = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3, 4, 5, 6, 7, 8]);
const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4]);

function fakeCanvas(width = 0, height = 0) {
  return {
    tagName: "CANVAS", width, height,
    getContext: () => ({ drawImage() {}, getImageData() { throw TAINT; } }),
    toBlob() { throw TAINT; },
    getAttribute: () => null, parentElement: null,
    getBoundingClientRect: () => ({ top: 0, left: 0, width, height }),
  };
}

function placed(el, top) {
  const { width, height } = el.tagName === "CANVAS" ? el : { width: el.naturalWidth, height: el.naturalHeight };
  el.getBoundingClientRect = () => ({ top, left: 0, width, height });
  return el;
}

function fakeImg(src, w = 800, h = 1200) {
  return {
    tagName: "IMG", naturalWidth: w, naturalHeight: h, width: w, height: h,
    currentSrc: src, src, complete: true, isConnected: true,
    getAttribute: () => null, parentElement: null,
    getBoundingClientRect: () => ({ top: 0, left: 0, width: w, height: h }),
  };
}

function container(children) {
  const parent = {
    getAttribute: () => null, parentElement: null,
    querySelectorAll: (sel) => children.filter((c) => (sel === "canvas") === (c.tagName === "CANVAS")),
  };
  for (const c of children) c.parentElement = parent;
  return parent;
}

function classes() {
  const on = new Set();
  return { toggle: (c, force) => ((force ?? !on.has(c)) ? on.add(c) : on.delete(c)), add: (c) => on.add(c),
           remove: (c) => on.delete(c), contains: (c) => on.has(c) };
}

function loadContent({ images = [], canvases = [], fetchImage, screenshot = null, onSend = null, frames = true, readable = false, serverUrl = "", sendReply = null, sendAnswer = null, pictureAddresses = true, onProgress = null }) {
  const sent = [];
  const shots = [];
  const marks = [];
  const progress = [];
  const summaries = [];
  const fetched = [];
  let listener = null;
  // Canvases the script makes itself can be exported when a screenshot is being cropped; the
  // page's own (tainted) canvases, made by the tests, never can.
  const cropCanvas = () => {
    const c = fakeCanvas();
    if (screenshot) c.toBlob = (cb) => cb(new Blob([PNG], { type: "image/png" }));
    if (readable) {
      // A same-origin picture: its pixels can be sampled and exported.
      c.getContext = () => ({ drawImage() {}, getImageData: () => ({ data: [10, 20, 30, 255, 200, 100, 50, 255, 90, 90, 90, 255] }) });
      c.toBlob = (cb) => cb(new Blob([PNG], { type: "image/png" }));
    }
    return c;
  };
  const document = {
    title: "", body: { innerText: "", appendChild: (node) => marks.push(`draw ${node.className || ""}`) },
    documentElement: { appendChild() {}, scrollHeight: 800,
      setAttribute: (name) => marks.push(`set ${name}`), removeAttribute: (name) => marks.push(`remove ${name}`) },
    images, head: { appendChild() {} },
    querySelectorAll: (sel) => (sel === "canvas" ? canvases : []),
    createElement: (tag) => (tag === "canvas" ? cropCanvas() : { style: {}, dataset: {}, children: [], setAttribute() {}, append() {}, addEventListener() {}, remove() {}, appendChild() {},
                                                                 classList: classes() }),
    getElementById: () => null,
  };
  const sandbox = {
    document, console, URL, clearTimeout, setInterval, clearInterval, performance, crypto: globalThis.crypto,
    // A whole-chapter capture paces its scroll steps and waits for each page to settle; the script's timers
    // run 20 times faster so those waits keep their order without taking real seconds. Date, performance
    // and setInterval stay on real time.
    // A hung-picture limit (15 s) is retried on every paint wait, so it runs much faster than the rest to keep that test short.
    setTimeout: (fn, ms = 0, ...args) => setTimeout(fn, ms >= 10000 ? ms / 500 : ms / 20, ...args),
    atob, btoa, Blob, Uint8Array, TextEncoder, Promise, Map, Set, WeakMap, WeakSet, Math, Number, String, Array, Error, Date,
    // A background tab never runs animation frames.
    requestAnimationFrame: (cb) => { if (frames) setTimeout(cb, 0); },
    getComputedStyle: () => ({ visibility: "visible", display: "block", opacity: "1", backgroundImage: "none", overflowY: "visible" }),
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    createImageBitmap: async (blob) => {
      const dims = sandbox.__bitmap;
      return { width: dims.width, height: dims.height, close() {} };
    },
    location: { href: "https://www.twmanga.com/comic/chapter/x/0_1.html", host: "www.twmanga.com" },
    chrome: {
      runtime: {
        id: "baihe",
        onMessage: { addListener: (fn) => { listener = fn; } },
        sendMessage: async (message) => {
          if (message.type === "fetchImage") {
            fetched.push(message.url);
            return fetchImage(message);
          }
          if (message.type === "getSettings") return { ok: true, data: { screenshot: !!(screenshot && screenshot.on), serverUrl } };
          if (message.type === "captureTab") {
            shots.push(marks.slice());
            return screenshot.reply || { ok: true, data: { data: Buffer.from(PNG).toString("base64") } };
          }
          if (message.type === "send") {
            sent.push(message);
            if (onSend) await onSend(message, (m) => new Promise((resolve) => listener(m, {}, resolve)));
            if (sendAnswer) return sendAnswer(message, sent.length);
            return { ok: true, data: sendReply ? sendReply(message, sent.length) : { pages: [] } };
          }
          if (message.type === "health") return { ok: true, data: { picture_addresses: pictureAddresses } };
          if (message.type === "progress") {
            progress.push(message);
            if (onProgress) onProgress(message);
          }
          if (message.type === "captureSummary") summaries.push(message);
          return { ok: true };
        },
      },
    },
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  document.loadListeners = [];
  document.addEventListener = (type, fn) => { if (type === "load") document.loadListeners.push(fn); };
  sandbox.innerHeight = 800;
  sandbox.scrollY = 0;
  sandbox.scrollTo = () => {};
  sandbox.__bitmap = { width: 800, height: 1200 };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read("content.js"), sandbox);
  const ask = (message, sender = {}) => new Promise((resolve) => { listener(message, sender, resolve); });
  sandbox.innerWidth = 800;
  // An extension reload where the new copy shares the old one's globals: the old one loses its runtime.
  const reinject = ({ orphan }) => {
    let added = null;
    const onMessage = { addListener: (fn) => { added = fn; listener = fn; } };
    if (orphan) {
      sandbox.chrome.runtime.id = undefined;
      sandbox.chrome = { runtime: { ...sandbox.chrome.runtime, id: "baihe", onMessage } };
    } else {
      sandbox.chrome.runtime.onMessage = onMessage;
    }
    vm.runInContext(read("content.js"), sandbox);
    return !!added;
  };
  return { reinject, ask, sent, fetched, progress, summaries, sandbox, shots, marks };
}

const okImage = (bytes = JPEG, type = "image/jpeg") => async () => ({
  ok: true, data: { data: Buffer.from(bytes).toString("base64"), content_type: type, url: "https://s1.bzcdn.net/p/1.jpg" },
});
const IMG_URL_2 = "https://s1.bzcdn.net/p/2.jpg";
const byUrl = async ({ url }) => ({
  ok: true, data: { data: Buffer.from(url === IMG_URL ? JPEG : PNG).toString("base64"), content_type: "image/jpeg", url },
});
const needsPermission = async () => ({
  ok: false, code: "NEEDS_PERMISSION", origin: "https://s1.bzcdn.net", error: "needs the site",
});

const IMG_URL = "https://s1.bzcdn.net/p/1.jpg";

async function content(scenario) {
  const visible = { type: "translateVisible", dramaId: null, store: false, all: false };
  const capture = { type: "captureChapter", dramaId: null, store: false, fromHere: true };
  const img = () => fakeImg(IMG_URL);
  const summary = (h, result) => ({
    ok: result.ok, code: result.code, origins: result.origins, error: result.error,
    message: result.data && result.data.message,
    progress: h.progress.map((m) => m.text),
    summaries: h.summaries,
    partialOrigins: result.data && result.data.origins, unverified: result.data && result.data.unverified,
    fetched: h.fetched,
    sent: h.sent.flatMap((m) => m.images.map((i) => ({ content_type: i.content_type, url: i.url, bytes: Buffer.from(i.data, "base64").length }))),
  });
  const run = async (message, opts) => {
    const h = loadContent(opts);
    if (opts.bitmap) h.sandbox.__bitmap = opts.bitmap;
    const result = await h.ask(message);
    return summary(h, result);
  };

  switch (scenario) {
    case "reinjection": {
      const h = loadContent({ images: [img()], fetchImage: okImage() });
      const whileAlive = h.reinject({ orphan: false });
      let removed = 0;
      const old = h.sandbox.__baihe;
      // A drawing left on the page, and an older copy whose teardown fails.
      h.sandbox.document.querySelectorAll = (sel) =>
        (sel.includes(".baihe-layer") ? [{ remove: () => { removed += 1; } }] : []);
      old.cancelCapture = () => { throw new Error("Extension context invalidated."); };
      const afterReload = h.reinject({ orphan: true });
      const reply = await h.ask({ type: "setOverlays", visible: false });
      return { whileAlive, afterReload, removed, answers: reply.ok, fresh: h.sandbox.__baihe !== old };
    }
    case "img_tainted_fetches_in_worker":
      return run(visible, { images: [img()], fetchImage: okImage() });
    case "hidden_tab_capture_finishes":
      return run(visible, { images: [img()], fetchImage: okImage(), frames: false, readable: true });
    case "member_sends_the_address_not_the_picture":
    case "member_uploads_what_the_app_could_not_fetch": {
      const unfetch = scenario === "member_uploads_what_the_app_could_not_fetch";
      const h = loadContent({ images: [img()], fetchImage: okImage(), serverUrl: "https://home.example",
        sendReply: (message, n) => (unfetch && n === 1
          ? { pages: [], unfetched: [{ key: message.images[0].key, url: IMG_URL, reason: "blocked" }], received: 1 }
          : { pages: [], received: message.images.length }) });
      const result = await h.ask(visible);
      return { ok: result.ok, received: result.data && result.data.received,
               sends: h.sent.map((m) => m.images.map((i) => ({ fetch_url: i.fetch_url || null, hasData: !!i.data, key: i.key }))) };
    }
    case "older_app_without_address_support_gets_uploads": {
      const h = loadContent({ images: [img()], fetchImage: okImage(), serverUrl: "https://home.example", pictureAddresses: false });
      const result = await h.ask(visible);
      return { ok: result.ok, sends: h.sent.map((m) => m.images.map((i) => ({ fetch_url: i.fetch_url || null, hasData: !!i.data }))) };
    }
    case "own_pc_and_saved_sends_still_upload": {
      const own = loadContent({ images: [img()], fetchImage: okImage() });
      await own.ask(visible);
      const saved = loadContent({ images: [img()], fetchImage: okImage(), serverUrl: "https://home.example" });
      await saved.ask({ ...visible, store: true });
      const shape = (h) => h.sent.map((m) => m.images.map((i) => ({ fetch_url: i.fetch_url || null, hasData: !!i.data })));
      return { own: shape(own), saved: shape(saved) };
    }
    case "img_tainted_needs_permission":
      return run(visible, { images: [img()], fetchImage: needsPermission });
    case "img_tainted_worker_rejects":
      return run(visible, { images: [img()], fetchImage: async () => ({ ok: false, error: "the address returned something that isn't a PNG, JPEG or WebP image" }) });
    case "canvas_tainted_url_from_sibling_img": {
      const canvas = fakeCanvas(800, 1200);
      container([canvas, fakeImg(IMG_URL)]);
      return run(visible, { canvases: [canvas], fetchImage: okImage(PNG, "image/png") });
    }
    case "canvas_tainted_url_from_data_attribute": {
      const canvas = fakeCanvas(800, 1200);
      canvas.getAttribute = (a) => (a === "data-src" ? IMG_URL : null);
      return run(visible, { canvases: [canvas], fetchImage: okImage() });
    }
    case "canvas_screenshot": {
      const shoot = async (opts, size = [800, 700]) => {
        const canvas = placed(fakeCanvas(...size), 40);
        canvas.scrollIntoView = () => {};
        container([canvas]);
        const h = loadContent({ canvases: [canvas], fetchImage: okImage(), bitmap: { width: 800, height: 800 }, ...opts });
        h.sandbox.__bitmap = { width: 800, height: 800 };
        const result = await h.ask(visible);
        return { ok: result.ok, error: result.error, shots: h.shots, marks: h.marks,
                 sent: h.sent.flatMap((m) => m.images.map((i) => ({ content_type: i.content_type, bytes: Buffer.from(i.data, "base64").length }))) };
      };
      return {
        on: await shoot({ screenshot: { on: true } }),
        off: await shoot({ screenshot: { on: false } }),
        tall: await shoot({ screenshot: { on: true } }, [800, 1200]),
        refused: await shoot({ screenshot: { on: true, reply: { ok: false, error: "the browser would not take a picture of the tab" } } }),
      };
    }
    case "page_mode_takes_the_page_in_view": {
      // A long strip keeps every page mounted; the one scrolled past sits above the screen.
      const [past, current] = [placed(fakeCanvas(800, 1200), -1500), placed(fakeCanvas(800, 1200), 100)];
      past.getAttribute = (a) => (a === "data-src" ? IMG_URL : null);
      current.getAttribute = (a) => (a === "data-src" ? IMG_URL_2 : null);
      container([past, current]);
      return run(visible, { canvases: [past, current], fetchImage: byUrl });
    }
    case "canvas_screenshot_tall_page_is_stitched": {
      // A 1500-tall page 100 down a window 800 tall: the reader scrolls, so two pictures cover it.
      const canvas = fakeCanvas(800, 1500);
      let scrollY = 0;
      canvas.getBoundingClientRect = () => ({ top: 100 - scrollY, left: 0, width: 800, height: 1500 });
      canvas.scrollIntoView = () => {};
      container([canvas]);
      const h = loadContent({ canvases: [canvas], fetchImage: okImage(), bitmap: { width: 800, height: 800 }, screenshot: { on: true } });
      h.sandbox.__bitmap = { width: 800, height: 800 };
      h.sandbox.scrollTo = (_x, y) => { scrollY = Math.max(0, Math.min(y, 800)); };
      Object.defineProperty(h.sandbox, "scrollY", { get: () => scrollY });
      const result = await h.ask(visible);
      return { ok: result.ok, error: result.error, shots: h.shots.length, sent: h.sent.flatMap((m) => m.images).length };
    }
    case "capture_keeps_reading_while_a_batch_is_out": {
      // Three pages at first; two more load while the first batch is out, and two more while the second is.
      const urls = [1, 2, 3, 4, 5, 6, 7].map((n) => `https://s1.bzcdn.net/p/${n}.jpg`);
      const distinct = async ({ url }) => ({
        ok: true, data: { data: Buffer.concat([Buffer.from(JPEG), Buffer.from(url)]).toString("base64"),
                          content_type: "image/jpeg", url } });
      const images = urls.slice(0, 3).map((u, i) => placed(fakeImg(u), i * 100));
      const readWhileOut = [];
      let h = null;
      const onSend = async () => {
        const n = h.sent.length;
        if (n > 2) return;
        const more = urls.slice(1 + 2 * n, 3 + 2 * n);
        more.forEach((u, k) => images.push(placed(fakeImg(u), (1 + 2 * n + k) * 100)));
        const until = Date.now() + 1500;
        while (Date.now() < until && !more.every((u) => h.fetched.includes(u))) {
          await new Promise((resolve) => setTimeout(resolve, 10));
        }
        readWhileOut.push(more.every((u) => h.fetched.includes(u)));
      };
      const sendReply = (message) => ({ pages: message.images.map((i) => ({ key: i.key, regions: [] })) });
      h = loadContent({ images, fetchImage: distinct, onSend, sendReply });
      const result = await h.ask(capture);
      return { ok: result.ok, readWhileOut, batches: h.sent.map((m) => m.images.map((i) => i.url)),
               progress: h.progress.map((m) => m.text) };
    }
    case "capture_answer_for_a_recycled_element_draws_when_its_picture_returns": {
      // A recycling reader moves the <img> on to the next page while its batch is out, then shows
      // the first page again later: its English is drawn then, and not while the picture still loads.
      const page = placed(img(), 0);
      page.getAttribute = (name) => (name === "src" ? page.src : null);
      const showPage = (url, complete) => Object.assign(page, { src: url, currentSrc: complete ? url : page.currentSrc, complete });
      const h = loadContent({ images: [page], fetchImage: okImage(),
        sendReply: (message) => {
          // The reader has set the next page's src, which has not loaded yet: currentSrc still names this page.
          showPage(IMG_URL_2, false);
          return { pages: message.images.map((i) => ({ key: i.key, regions: [{ translated_text: "Hi", box: [0, 0, 10, 10] }] })) };
        } });
      const result = await h.ask(capture);
      const drawnFor = () => [...h.sandbox.__baihe.state.active.values()].map((e) => e.picture);
      const afterAnswer = drawnFor();
      const load = () => h.sandbox.document.loadListeners.forEach((fn) => fn({ target: page }));
      showPage(IMG_URL, false);
      load();
      const whileLoading = drawnFor();
      showPage(IMG_URL, true);
      load();
      return { ok: result.ok, afterAnswer, whileLoading, returned: drawnFor() };
    }
    case "capture_reads_an_unreadable_canvas_by_screenshot_once": {
      // A long strip of canvases the site will not let anyone read, with no picture address: each
      // page is shot once, not again on every scroll step.
      let scrollY = 0;
      const canvases = [0, 1, 2, 3].map((n) => {
        const c = fakeCanvas(800, 700);
        c.getBoundingClientRect = () => ({ top: 40 + n * 700 - scrollY, left: 0, width: 800, height: 700 });
        c.scrollIntoView = () => {};
        return c;
      });
      const h = loadContent({ canvases, fetchImage: okImage(), screenshot: { on: true } });
      h.sandbox.document.documentElement.scrollHeight = 3200;
      h.sandbox.scrollTo = (_x, y) => { scrollY = Math.max(0, Math.min(y, 2400)); };
      Object.defineProperty(h.sandbox, "scrollY", { get: () => scrollY });
      const result = await h.ask(capture);
      return { ok: result.ok, shots: h.shots.length, message: result.data && result.data.message };
    }
    case "capture_a_canvas_that_never_answers_is_left_out": {
      const hung = fakeCanvas(800, 700);
      hung.toBlob = () => {};
      const h = loadContent({ canvases: [hung], fetchImage: okImage() });
      const result = await h.ask(capture);
      return { ok: result.ok, error: result.error, sent: h.sent.length };
    }
    case "capture_first_batch_size": {
      // Eight pages on screen: the first request is as many pages as the app translates at once.
      const sizes = {};
      for (const store of [false, true]) {
        const urls = Array.from({ length: 8 }, (_, n) => `https://s1.bzcdn.net/p/${n + 1}.jpg`);
        const distinct = async ({ url }) => ({
          ok: true, data: { data: Buffer.concat([Buffer.from(JPEG), Buffer.from(url)]).toString("base64"),
                            content_type: "image/jpeg", url } });
        const sendReply = (message) => ({ pages: message.images.map((i) => ({ key: i.key, regions: [] })) });
        const h = loadContent({ images: urls.map((u, i) => placed(fakeImg(u), i * 100)), fetchImage: distinct, sendReply });
        await h.ask(store ? { ...capture, dramaId: 5, store: true } : capture);
        sizes[store ? "saved" : "overlay"] = h.sent.map((m) => m.images.length);
      }
      return sizes;
    }
    case "page_drawn_before_its_batch_answers": {
      // The worker forwards a finished page while its batch is still out; the batch's own
      // answer then carries no pages. The page must be drawn before that answer arrives.
      let drawnWhileOut = null;
      const onSend = async (message, tell) => {
        await tell({ type: "pageReady", page: { key: message.images[0].key, regions: [],
                                               typeset_image: "data:image/jpeg;base64,AAAA" } });
        drawnWhileOut = h.marks.filter((m) => m.startsWith("draw ")).slice();
      };
      const h = loadContent({ images: [img()], fetchImage: okImage(), onSend });
      const result = await h.ask(visible);
      return { ok: result.ok, sends: h.sent.length, drawnWhileOut };
    }
    case "a_refused_later_batch_names_the_apps_reason":
    case "a_dropped_later_batch_names_only_the_place": {
      // A 413 that names a cap of 1 splits the two pages into two sends; the second is then refused
      // by the app (a status and its text) or lost on the way (no status).
      const refused = scenario === "a_refused_later_batch_names_the_apps_reason";
      const images = [placed(fakeImg(IMG_URL), 0), placed(fakeImg(IMG_URL_2), 1200)];
      container(images);
      const sendAnswer = (message, n) => (n === 1 ? { ok: false, status: 413, error: "at most 1 images" }
        : n === 2 ? { ok: true, data: { pages: message.images.map((i) => ({ key: i.key, regions: [] })), received: 1 } }
        : refused ? { ok: false, status: 429, error: "This month's limit for the extension is reached." }
        : { ok: false, error: "Failed to fetch" });
      const h = loadContent({ images, fetchImage: byUrl, sendAnswer });
      const result = await h.ask({ ...visible, all: true });
      return { ok: result.ok, sends: h.sent.length, stopped: result.data && result.data.stopped && result.data.stopped.message };
    }
    case "a_page_swapped_in_place_hides_the_old_english": {
      // The reader keeps the <img> and changes its src; the old page's boxes must not show over the new one,
      // and come back when a reader that unloads far pages puts the old picture back.
      const page = img();
      page.getAttribute = (name) => (name === "src" ? page.src : null);
      const h = loadContent({ images: [page], fetchImage: okImage(),
        sendReply: (message) => ({ pages: message.images.map((i) => ({ key: i.key, regions: [{ translated_text: "Hi", box: [0, 0, 10, 10] }] })) }) });
      const result = await h.ask(visible);
      const hidden = () => [...h.sandbox.__baihe.state.active.values()].map((e) => e.layer.classList.contains("baihe-hidden"));
      h.sandbox.__baihe.setOverlaysVisible(true);
      const shown = hidden();
      page.src = IMG_URL_2;
      h.sandbox.__baihe.setOverlaysVisible(true);
      const swapped = hidden();
      page.src = IMG_URL;
      h.sandbox.__baihe.setOverlaysVisible(true);
      const back = hidden();
      // Unloaded to a blank, zero-size picture, as long-strip readers do with far pages.
      Object.assign(page, { src: "", naturalWidth: 0, naturalHeight: 0, width: 0, height: 0 });
      h.sandbox.__baihe.setOverlaysVisible(true);
      return { ok: result.ok, shown, swapped, back, unloaded: hidden() };
    }
    case "a_page_swapped_while_its_batch_is_out_is_not_drawn": {
      const page = img();
      page.getAttribute = (name) => (name === "src" ? page.src : null);
      const h = loadContent({ images: [page], fetchImage: okImage(),
        sendReply: (message) => {
          page.src = IMG_URL_2;
          return { pages: message.images.map((i) => ({ key: i.key, regions: [{ translated_text: "Hi", box: [0, 0, 10, 10] }] })) };
        } });
      const result = await h.ask(visible);
      return { ok: result.ok, drawn: h.sandbox.__baihe.state.active.size };
    }
    case "canvas_tainted_no_url": {
      const canvas = fakeCanvas(800, 1200);
      container([canvas]);
      return run(visible, { canvases: [canvas], fetchImage: okImage() });
    }
    case "canvas_tainted_file_is_not_the_drawn_page": {
      const canvas = fakeCanvas(800, 1200);
      canvas.getAttribute = (a) => (a === "data-src" ? IMG_URL : null);
      return run(visible, { canvases: [canvas], fetchImage: okImage(), bitmap: { width: 800, height: 400 } });
    }
    case "two_canvases_map_to_their_own_images": {
      const [c1, c2] = [placed(fakeCanvas(800, 1200), 0), placed(fakeCanvas(800, 1200), 1200)];
      container([c1, placed(fakeImg(IMG_URL), 0), c2, placed(fakeImg(IMG_URL_2), 1200)]);
      return run({ ...visible, all: true }, { canvases: [c1, c2], fetchImage: byUrl });
    }
    case "ambiguous_images_map_to_no_canvas": {
      const [c1, c2] = [placed(fakeCanvas(800, 1200), 0), placed(fakeCanvas(800, 1200), 1200)];
      container([c1, placed(fakeImg(IMG_URL), 0), placed(fakeImg(IMG_URL_2), 0), c2]);
      return run({ ...visible, all: true }, { canvases: [c1, c2], fetchImage: byUrl });
    }
    case "an_image_elsewhere_is_not_the_canvas_image": {
      const canvas = placed(fakeCanvas(800, 1200), 0);
      container([canvas, placed(fakeImg(IMG_URL), 5000)]);
      return run(visible, { canvases: [canvas], fetchImage: okImage() });
    }
    case "partial_read_still_asks_for_the_site": {
      const [c1, c2] = [placed(fakeCanvas(800, 1200), 0), placed(fakeCanvas(800, 1200), 1200)];
      c1.getAttribute = (a) => (a === "data-src" ? IMG_URL : null);
      c2.getAttribute = (a) => (a === "data-src" ? IMG_URL_2 : null);
      const fetchImage = async (m) => (m.url === IMG_URL ? byUrl(m) : needsPermission());
      return run({ ...visible, all: true }, { canvases: [c1, c2], fetchImage });
    }
    case "capture_fetches_a_tainted_canvas_once": {
      const canvas = fakeCanvas(800, 1200);
      canvas.getAttribute = (a) => (a === "data-src" ? IMG_URL : null);
      return run(capture, { canvases: [canvas], fetchImage: byUrl });
    }
    case "capture_tainted_img_fetches_in_worker":
      return run(capture, { images: [img()], fetchImage: okImage() });
    case "capture_saved_into_a_title_sends_its_summary":
      return run({ ...capture, dramaId: 5, store: true }, { images: [img()], fetchImage: okImage() });
    case "capture_not_saved_sends_no_summary":
      return run(capture, { images: [img()], fetchImage: okImage() });
    case "capture_tainted_img_needs_permission":
      return run(capture, { images: [img()], fetchImage: needsPermission });
    case "capture_waits_for_a_page_still_loading":
    case "capture_gives_up_on_a_page_that_never_loads": {
      // At the end of the sweep a picture is still loading; the reader only mounts page 2 once it has.
      const arrives = scenario === "capture_waits_for_a_page_still_loading";
      const loading = Object.assign(fakeImg(""), { complete: false, naturalWidth: 0, addEventListener() {} });
      const images = [placed(fakeImg(IMG_URL), 0), loading];
      container(images);
      const onProgress = (m) => {
        if (!arrives || !/ — waiting for more pages/.test(m.text) || loading.complete) return;
        loading.complete = true;
        images.push(placed(fakeImg(IMG_URL_2), 1200));
      };
      const result = await run(capture, { images, fetchImage: byUrl, onProgress });
      return { ok: result.ok, fetched: result.fetched };
    }
    case "capture_tainted_canvas_no_url": {
      const canvas = fakeCanvas(800, 1200);
      container([canvas]);
      return run(capture, { canvases: [canvas], fetchImage: okImage() });
    }
  }
  throw new Error(`unknown scenario ${scenario}`);
}

function loadBackground({ granted, response, fetchImpl, stored = {}, chromeExtra = {}, sandboxExtra = {} }) {
  let listener = null;
  const fetchCalls = [];
  const sandbox = {
    console, setTimeout, clearTimeout, AbortController, URL, Uint8Array, btoa, Response, crypto: globalThis.crypto,
    fetch: async (url, options) => {
      fetchCalls.push({ url, options });
      if (fetchImpl) return fetchImpl(url, options);
      return response();
    },
    chrome: {
      ...chromeExtra,
      runtime: { onInstalled: { addListener() {} }, onMessage: { addListener: (fn) => { listener = fn; } },
                 ...(chromeExtra.runtime || {}) },
      storage: { local: { remove() {}, get: async () => stored, set: async () => {} } },
      permissions: { contains: async ({ origins }) => granted(origins) },
    },
    ...sandboxExtra,
  };
  sandbox.importScripts = (name) => vm.runInContext(read(name), sandbox);
  vm.createContext(sandbox);
  vm.runInContext(read("background.js"), sandbox);
  const ask = (message, sender = {}) => new Promise((resolve) => { listener(message, sender, resolve); });
  return { ask, fetchCalls, sandbox };
}

// The shared origin check, as the popup loads it (a plain script, no worker).
function loadSiteAccess() {
  const sandbox = { URL };
  vm.createContext(sandbox);
  vm.runInContext(read("site_access.js"), sandbox);
  return sandbox;
}

// taintedKey is private to content.js's closure, so it is lifted out by its source text.
function loadTaintedKey(findImageUrl) {
  const src = read("content.js");
  const start = src.indexOf("const taintedIds");
  const end = src.indexOf("// A canvas has no src, so its draw target");
  if (start < 0 || end < 0) throw new Error("taintedKey not found");
  const sandbox = { WeakMap, findImageUrl };
  vm.createContext(sandbox);
  vm.runInContext(`${src.slice(start, end)}; this.taintedKey = taintedKey;`, sandbox);
  return sandbox.taintedKey;
}

async function popup(scenario) {
  const { sitePattern } = loadSiteAccess();
  switch (scenario) {
    case "site_patterns": {
      const out = {};
      for (const origin of ["https://s1.bzcdn.net", "https://cdn.example:8443", "http://nas", "http://camera",
        "https://router.lan", "https://printer.internal", "https://x.home.arpa", "http://localhost", "http://127.0.0.1",
        "http://192.168.1.5", "https://8.8.8.8", "https://*.victim.com", "file:///etc/passwd", "not a url"]) {
        out[origin] = sitePattern(origin);
      }
      return out;
    }
    case "tainted_keys": {
      const urls = new Map();
      const a = { width: 800, height: 1200 };
      const b = { width: 800, height: 1200 };
      const resized = { width: 400, height: 600 };
      const blank = { width: 800, height: 1200 };
      urls.set(a, IMG_URL); urls.set(b, IMG_URL); urls.set(resized, IMG_URL); urls.set(blank, "");
      const key = loadTaintedKey((el) => urls.get(el));
      const first = key(a);
      urls.set(a, "https://s1.bzcdn.net/p/2.jpg");
      return {
        firstIsStable: first === (urls.set(a, IMG_URL), key(a)),
        twoCanvasesDiffer: key(a) !== key(b), resizedDiffers: key(resized) !== key(b),
        emptyUrl: key(blank),
      };
    }
  }
  throw new Error(`unknown scenario ${scenario}`);
}

async function background(scenario) {
  const url = "https://s1.bzcdn.net/p/1.jpg";
  const image = (bytes, type = "image/jpeg", headers = {}) => () =>
    new Response(bytes, { status: 200, headers: { "content-type": type, ...headers } });
  const go = async (opts, target = url) => {
    const h = loadBackground({ granted: () => true, ...opts });
    const r = await h.ask({ type: "fetchImage", url: target });
    return { ...r, fetchCalls: h.fetchCalls.length, options: h.fetchCalls[0] && h.fetchCalls[0].options };
  };
  switch (scenario) {
    case "video_and_live_send_only_the_link": {
      const sent = [];
      const reply = (body) => async (url, options) => {
        sent.push({ path: new URL(url).pathname, body: JSON.parse(options.body), credentials: options.credentials });
        return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
      };
      const video = loadBackground({ granted: () => true, stored: { token: "t" }, fetchImpl: reply({ drama_id: 9 }) });
      const v = await video.ask({ type: "sendVideo", url: "https://video.example.com/watch?v=abc#t=30" });
      const live = loadBackground({ granted: () => true, stored: { token: "t" }, fetchImpl: reply({ session_id: "s1" }) });
      const l = await live.ask({ type: "startLive", url: "https://live.example.com/room/7", sourceLanguage: "ja" });
      const local = loadBackground({ granted: () => true, stored: { token: "t" }, fetchImpl: reply({}) });
      const p = await local.ask({ type: "sendVideo", url: "http://192.168.1.20/video.mp4" });
      return { video: v, live: l, local: p, sent, localCalls: local.fetchCalls.length };
    }
    case "base64_matches_btoa": {
      const { base64Of } = loadBackground({ granted: () => true }).sandbox;
      const out = {};
      // 0x8000 is the chunk size; one byte over it exercises the join across chunks.
      for (const size of [0, 1, 5, 0x8000, 0x8001, 3 * 0x8000 + 7]) {
        const bytes = Uint8Array.from({ length: size }, (_, i) => (i * 31 + 7) & 0xff);
        out[size] = base64Of(bytes) === Buffer.from(bytes).toString("base64");
      }
      return out;
    }
    case "valid_jpeg": {
      const r = await go({ response: image(JPEG) });
      return { ok: r.ok, content_type: r.data && r.data.content_type, credentials: r.options.credentials,
        redirect: r.options.redirect, hasSignal: !!r.options.signal };
    }
    case "type_comes_from_the_bytes_not_the_header": {
      const r = await go({ response: image(PNG, "application/octet-stream") });
      return { ok: r.ok, content_type: r.data && r.data.content_type };
    }
    case "html_labelled_as_image":
      return go({ response: image("<html>not an image</html>", "image/jpeg") });
    case "svg_rejected":
      return go({ response: image("<svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml") });
    case "oversize_declared":
      return go({ response: image(JPEG, "image/jpeg", { "content-length": String(13 * 1024 * 1024) }) });
    case "oversize_streamed": {
      const big = new Uint8Array(12 * 1024 * 1024 + 10);
      big.set(JPEG);
      return go({ response: image(big) });
    }
    case "http_error":
      return go({ response: () => new Response("no", { status: 403 }) });
    case "timeout": {
      const fetchImpl = (u, options) => new Promise((_, reject) => {
        options.signal.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
      });
      // The real timer is 20 s; shorten it by running the worker's own clock faster.
      const realSetTimeout = globalThis.setTimeout;
      globalThis.setTimeout = (fn, ms) => realSetTimeout(fn, ms > 1000 ? 5 : ms);
      try {
        return await (async () => {
          const h = loadBackground({ granted: () => true, fetchImpl });
          return h.ask({ type: "fetchImage", url });
        })();
      } finally { globalThis.setTimeout = realSetTimeout; }
    }
    case "needs_permission": {
      const h = loadBackground({ granted: () => false, response: image(JPEG) });
      const r = await h.ask({ type: "fetchImage", url });
      return { ...r, fetchCalls: h.fetchCalls.length };
    }
    case "referrer_is_only_the_page_origin": {
      const h = loadBackground({ granted: () => true, response: image(JPEG) });
      await h.ask({ type: "fetchImage", url }, { url: "https://reader.example/ch/1?token=secret" });
      const o = h.fetchCalls[0].options;
      return { referrer: o.referrer, referrerPolicy: o.referrerPolicy };
    }
    case "tab_picture": {
      const ask = async (stored, sender, fail = false) => {
        let windowId = null;
        const h = loadBackground({
          granted: () => true, stored: { token: "t", ...stored },
          chromeExtra: { tabs: { captureVisibleTab: async (id) => { windowId = id; if (fail) throw new Error("no"); return "data:image/png;base64,QUJD"; } } },
        });
        const r = await h.ask({ type: "captureTab" }, sender);
        return { ...r, ...(r.ok ? { windowId } : {}) };
      };
      return {
        off: await ask({}, { tab: { id: 1, windowId: 7 } }),
        on: await ask({ screenshot: true }, { tab: { id: 1, windowId: 7 } }),
        noTab: await ask({ screenshot: true }, {}),
        blocked: await ask({ screenshot: true }, { tab: { id: 1, windowId: 7 } }, true),
      };
    }
    case "referer_retry": {
      const run = async ({ firstStatus, sender, rules = true }) => {
        const calls = [];
        let n = 0;
        const dnr = { updateSessionRules: async (change) => { calls.push(change); } };
        const h = loadBackground({
          granted: () => true,
          chromeExtra: rules ? { declarativeNetRequestWithHostAccess: undefined, declarativeNetRequest: dnr,
                                 runtime: { id: "extid" } } : { runtime: { id: "extid" } },
          fetchImpl: async () => { n += 1; return n === 1 ? new Response("", { status: firstStatus })
            : image(JPEG)(); },
        });
        const r = await h.ask({ type: "fetchImage", url }, sender);
        return { ok: r.ok, error: r.error, fetches: h.fetchCalls.length, rules: calls };
      };
      const page = { url: "https://reader.example/ch/1?token=secret" };
      return {
        retried: await run({ firstStatus: 403, sender: page }),
        notNeeded: await run({ firstStatus: 200, sender: page }),
        otherError: await run({ firstStatus: 404, sender: page }),
        noPage: await run({ firstStatus: 403, sender: {} }),
        noPermission: await run({ firstStatus: 403, sender: page, rules: false }),
      };
    }
    case "no_referrer_without_a_page": {
      const h = loadBackground({ granted: () => true, response: image(JPEG) });
      await h.ask({ type: "fetchImage", url });
      return { keys: Object.keys(h.fetchCalls[0].options).sort() };
    }
    case "permission_patterns": {
      const out = {};
      for (const target of ["https://*/x.jpg", "https://*.victim.com/x.jpg", "https://a%2eb/x.jpg",
        "https://u:p@host.example/x.jpg", "https://HOST.Example/x.jpg", "https://bücher.example/x.jpg",
        "https://xn--bcher-kva.example/x.jpg", "https://cdn.example:8443/x.jpg", "http://cdn.example:80/x.jpg",
        "https://cdn.example./x.jpg", "https://8.8.8.8/x.jpg"]) {
        const asked = [];
        const h = loadBackground({ granted: (origins) => { asked.push(...origins); return false; }, response: image(JPEG) });
        const r = await h.ask({ type: "fetchImage", url: target });
        out[target] = { code: r.code, asked, fetchCalls: h.fetchCalls.length };
      }
      return out;
    }
    case "private_hosts_refused": {
      const out = {};
      for (const target of ["http://127.0.0.1:8600/api", "http://localhost/x.jpg", "http://192.168.1.5/x.jpg",
        "http://169.254.169.254/x.jpg", "http://[::1]/x.jpg", "file:///etc/passwd", "blob:https://a/b",
        "http://localhost./x.jpg", "http://127.0.0.1.nip.io/x.jpg", "http://a.sslip.io/x.jpg",
        "http://a.localtest.me/x.jpg", "http://100.64.0.1/x.jpg", "http://198.18.0.1/x.jpg",
        "http://224.0.0.1/x.jpg", "http://240.0.0.1/x.jpg", "http://[::ffff:127.0.0.1]/x.jpg",
        "http://[fc00::1]/x.jpg", "http://[fe80::1]/x.jpg", "http://nas/x.jpg", "http://camera/snapshot.jpg",
        "http://router.lan/x.jpg", "http://printer.internal/x.jpg", "http://x.home.arpa/x.jpg",
        "http://a.intranet/x.jpg", "http://a.corp/x.jpg", "http://a.localdomain/x.jpg", "http://nas./x.jpg"]) {
        const r = await go({ response: image(JPEG) }, target);
        out[target] = { ok: r.ok, fetchCalls: r.fetchCalls };
      }
      return out;
    }
  }
  throw new Error(`unknown scenario ${scenario}`);
}

// A novel reader: paragraphs under one container, an optional selection, no page images
// unless given. Returns the content script's API and what it asked the worker to send.
function loadNovelPage({ paragraphs = [], selection = "", images = [], heading = "第三章 夜雨", og = "",
  tabTitle = null, lang = "", links = [], relNext = [], passwords = [], notices = [], h2 = "", metas = {} }) {
  const sent = [];
  const box = { tagName: "DIV", parentElement: null };
  const ps = paragraphs.map((text, i) => ({
    tagName: "P", textContent: text, parentElement: box, index: i,
    getBoundingClientRect: () => ({ top: i * 20, left: 0, width: 600, height: 20 }),
    compareDocumentPosition(other) { return other.index > this.index ? 4 : 2; },
  }));
  const h1 = { textContent: `  ${heading}  ` };
  const attrs = (item) => ({ childElementCount: 0, href: item.href, textContent: item.text || "",
    getAttribute: (name) => (name === "href" ? item.href : name === "aria-label" ? item.label || "" : ""),
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 10, height: 10 }) });
  const document = {
    title: tabTitle === null ? `${heading}_书名_小说网` : tabTitle, body: { innerText: "", appendChild() {} },
    documentElement: { appendChild() {}, lang }, images, head: { appendChild() {} },
    querySelectorAll: (sel) => {
      if (sel === "p") return ps;
      if (sel === 'a[rel~="next"], link[rel~="next"]') return relNext.map(attrs);
      if (sel === "a[href]") return links.map(attrs);
      if (sel === 'input[type="password"]') return passwords.map(attrs);
      if (sel.startsWith("a, button")) return notices.map(attrs);
      return [];
    },
    querySelector: (sel) => (sel === "h1" ? (heading ? h1 : null)
      : sel === "h2" ? (h2 ? { textContent: h2 } : null)
      : sel === 'meta[property="og:title"]' && og ? { content: og }
      : metas[sel] ? { content: metas[sel] } : null),
    createElement: () => ({ style: {}, dataset: {}, setAttribute() {}, classList: { add() {} }, append() {}, addEventListener() {}, remove() {}, appendChild() {} }),
    getElementById: () => null, addEventListener() {},
  };
  const sandbox = {
    document, console, URL, setTimeout, clearTimeout, setInterval, clearInterval, Promise, Map, Set, WeakMap, WeakSet, Math, Number,
    String, Array, Error, Date, Node: { DOCUMENT_POSITION_FOLLOWING: 4 },
    getSelection: () => ({ toString: () => selection }),
    getComputedStyle: () => ({ visibility: "visible", display: "block", opacity: "1" }),
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    location: { href: "https://novel.example/ch/3", host: "novel.example", origin: "https://novel.example",
                pathname: "/ch/3", search: "" },
    chrome: { runtime: { onMessage: { addListener() {} },
      sendMessage: async (message) => { sent.push(message); return { ok: true, data: { saved: true } }; } } },
  };
  sandbox.window = sandbox;
  sandbox.addEventListener = () => {};
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read("content.js"), sandbox);
  return { api: sandbox.__baihe, sent };
}

function loadPopupScript() {
  const el = () => ({ addEventListener() {}, classList: { toggle() {} }, appendChild() {},
    options: [], value: "", checked: true, textContent: "", hidden: false });
  const sandbox = {
    document: { getElementById: () => el(), querySelectorAll: () => [] },
    chrome: { runtime: { sendMessage: async () => ({ ok: false, error: "x" }), onMessage: { addListener() {} } },
              tabs: { query: async () => [] } },
    console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Map, Set,
  };
  vm.createContext(sandbox);
  vm.runInContext(`${read("site_access.js")}\n${read("popup.js")}\n;this.__popup = { novelButtonLabel, describeNovelSave, dramaTitles, autoPickLabel, describeAutoTitle };`, sandbox);
  return sandbox.__popup;
}

async function novel(scenario) {
  const prose = ["雨下了一整夜。".repeat(20), "他推开门，看见院子里的灯还亮着。".repeat(10), "她没有回头。".repeat(20)];
  switch (scenario) {
    case "classify":
      return {
        prose: loadNovelPage({ paragraphs: prose }).api.isTextPage(),
        comic: loadNovelPage({ paragraphs: prose, images: [fakeImg(IMG_URL)] }).api.isTextPage(),
        short: loadNovelPage({ paragraphs: ["一句很短的话，只有这一点点而已，不到三百个字符的样子。"] }).api.isTextPage(),
      };
    case "selection_wins": {
      const h = loadNovelPage({ paragraphs: prose, selection: "只要这一段。" });
      const r = await h.api.saveNovelText({ dramaId: 4 });
      return { sent: h.sent[0], fromSelection: r.data.fromSelection };
    }
    case "main_text": {
      const h = loadNovelPage({ paragraphs: prose });
      const r = await h.api.saveNovelText({ dramaId: 4 });
      return { sent: h.sent[0], fromSelection: r.data.fromSelection };
    }
    case "long_heading": {
      const h = loadNovelPage({ paragraphs: prose, heading: "a".repeat(199) + "😀" });
      await h.api.saveNovelText({ dramaId: 4 });
      return { heading: h.sent[0].heading };
    }
    case "over_cap": {
      const h = loadNovelPage({ paragraphs: prose, selection: "字".repeat(200001) });
      const r = await h.api.saveNovelText({ dramaId: 4 });
      return { ok: r.ok, sentCount: h.sent.length };
    }
    case "worker": {
      const post = async (url) => {
        const calls = [];
        const h = loadBackground({
          granted: () => true, stored: { token: "t" },
          fetchImpl: async (target, options) => {
            calls.push({ path: new URL(target).pathname, body: JSON.parse(options.body) });
            return new Response(JSON.stringify({ saved: true }), { status: 200 });
          },
        });
        await h.ask({ type: "saveNovelText", dramaId: 4, heading: "h", text: "正文", source: "s", url });
        return calls[0];
      };
      return { public: await post("https://novel.example/ch/3"), private: await post("http://192.168.1.5/ch/3") };
    }
    case "next_chapter": {
      const url = (opts) => loadNovelPage({ paragraphs: [], ...opts }).api.nextChapterUrl();
      const own = { href: "https://novel.example/ch/3", text: "Next" };
      return {
        rel: url({ relNext: [{ href: "/ch/4" }] }),
        text: url({ links: [{ href: "/ch/9", text: "Table of contents" }, { href: "/ch/4", text: "Next chapter »" }] }),
        korean: url({ links: [{ href: "/ch/4", text: "다음화" }] }),
        japanese: url({ links: [{ href: "/ch/4", text: "次の話" }] }),
        chinese: url({ links: [{ href: "/ch/4", text: "下一章" }] }),
        label: url({ links: [{ href: "/ch/4", text: "", label: "Next" }] }),
        sentence: url({ links: [{ href: "/ch/4", text: "Read the next chapter of our newsletter for more" }] }),
        nextPage: url({ links: [{ href: "/ch/3_2", text: "下一页" }, { href: "/ch/3_2", text: "下一頁" }, { href: "/ch/3_2", text: "Next page" }, { href: "/ch/3_2", text: "다음" }, { href: "/ch/3_2", text: "次へ" }] }),
        otherSite: url({ links: [{ href: "https://elsewhere.example/ch/4", text: "Next" }] }),
        samePage: url({ links: [own] }),
        none: url({}),
      };
    }
    case "gated": {
      const gated = (opts) => loadNovelPage({ paragraphs: [], ...opts }).api.looksGated();
      return {
        password: gated({ passwords: [{}] }),
        notice: gated({ notices: [{ text: "로그인이 필요합니다" }] }),
        purchase: gated({ notices: [{ text: "Purchase this chapter to keep reading" }] }),
        plain: gated({}),
        prose: loadNovelPage({ paragraphs: ["雨下了一整夜。".repeat(60)], notices: [{ text: "Sign in" }] }).api.looksGated(),
      };
    }
    case "page_facts": {
      const facts = (opts) => loadNovelPage({ paragraphs: [], ...opts }).api.pageFacts();
      return {
        full: facts({ og: "一人之下 第12话", heading: "第12话 追击", tabTitle: "一人之下 - 腾讯漫画", lang: "zh-CN" }),
        bare: facts({ heading: "", tabTitle: "" }),
        dupes: facts({ og: "同名", heading: "同名", tabTitle: "同名" }),
        many: facts({ heading: "h".repeat(5000), tabTitle: "t" }),
      };
    }
    case "page_meta": {
      const page = (opts) => loadNovelPage({ paragraphs: [], ...opts }).api;
      const declared = page({ metas: { 'meta[property="og:novel:author"]': "  Alex   Example ",
                                       'meta[name="author"]': "Site Team",
                                       'meta[property="og:description"]': "A story.",
                                       'meta[property="og:image"]': "https://cdn.example/cover.jpg" } });
      return {
        declared: declared.pageFacts(),
        plainCover: page({ metas: { 'meta[property="og:image"]': "http://cdn.example/cover.jpg" } }).pageFacts(),
        chapterTitles: page({ heading: "书名", h2: "第12话 重逢", og: "书名 第12话", tabTitle: "书名 第12话 - 站" }).chapterTitles(),
        bookFirstHeading: page({ heading: "书名", h2: "第12章 重逢", tabTitle: "书名" }).chapterHeading(),
        plainHeading: page({ heading: "夜雨", tabTitle: "夜雨_书名_小说网" }).chapterHeading(),
      };
    }
    case "worker_page_titles": {
      const run = async (store) => {
        const bodies = [];
        const h = loadBackground({
          granted: () => true, stored: { token: "t" },
          fetchImpl: async (target, options) => {
            const path = new URL(target).pathname;
            if (path === "/page" || path === "/pages") bodies.push(JSON.parse(options.body));
            return new Response(JSON.stringify({ pages: [], max_images_per_request: 12 }), { status: 200 });
          },
        });
        await h.ask({ type: "send", images: [{ key: "k", data: "AAAA", content_type: "image/png", url: "u" }],
                      dramaId: 1, store, sourceUrl: "https://s/c", pageTitles: ["第3话"], filterPages: false });
        return bodies[0];
      };
      const titled = async (extra) => {
        const calls = [];
        const h = loadBackground({
          granted: () => true, stored: { token: "t" },
          fetchImpl: async (target, options) => {
            calls.push(JSON.parse(options.body));
            return new Response(JSON.stringify({ drama_id: 9, created: true }), { status: 200 });
          },
        });
        await h.ask({ type: "resolveTitle", url: "https://s/c/1", titles: ["名"], language: "zh", kind: "comic", ...extra });
        return calls[0];
      };
      return { saved: await run(true), quick: await run(false),
               meta: await titled({ author: "Alex Example", summary: "A story.", coverUrl: "https://cdn.example/c.jpg" }),
               bare: await titled({ author: "", summary: "", coverUrl: "" }) };
    }
    case "worker_title": {
      const ask = async (message, stored = {}) => {
        const calls = [];
        const h = loadBackground({
          granted: () => true, stored: { token: "t", ...stored },
          fetchImpl: async (target, options) => {
            calls.push({ path: new URL(target).pathname, body: JSON.parse(options.body) });
            return new Response(JSON.stringify({ drama_id: 9, created: true }), { status: 200 });
          },
        });
        const reply = await h.ask(message);
        return { calls, reply, h };
      };
      const base = { type: "resolveTitle", url: "https://www.twmanga.com/c/1?x=1", titles: ["一人之下"], language: "zh", kind: "comic" };
      const defaults = await ask(base);
      const off = await ask(base, { autoTitle: { create: false, fill: false, series: false } });
      const lan = await ask({ ...base, url: "http://192.168.1.5/c/1" });
      const settings = await ask({ type: "getSettings" });
      return {
        path: defaults.calls[0].path, body: defaults.calls[0].body, reply: defaults.reply,
        off: off.calls[0].body, lanUrl: lan.calls[0].body.url,
        settings: settings.reply.data.autoTitle,
      };
    }
    case "worker_typeset": {
      const run = async (stored, store = true) => {
        const bodies = [];
        const h = loadBackground({
          granted: () => true, stored: { token: "t", ...stored },
          fetchImpl: async (target, options) => {
            const path = new URL(target).pathname;
            if (path === "/page" || path === "/pages") bodies.push(JSON.parse(options.body));
            return new Response(JSON.stringify({ pages: [], max_images_per_request: 12 }), { status: 200 });
          },
        });
        await h.ask({ type: "send", images: [{ key: "k", data: "AAAA", content_type: "image/png", url: "u" }],
                      dramaId: 1, store, sourceUrl: "https://s/c", filterPages: false });
        return bodies[0];
      };
      const saved = [];
      const h = loadBackground({ granted: () => true, stored: { token: "t" } });
      h.sandbox.chrome.storage.local.set = async (value) => { saved.push(value); };
      const reply = await h.ask({ type: "setTypeset", on: true });
      return {
        offBody: await run({ typeset: false }), defaultBody: await run({}), onBody: await run({ typeset: true }),
        notSaved: await run({ typeset: true }, false), reply, saved,
        settings: (await loadBackground({ granted: () => true, stored: { token: "t", typeset: true } })
          .ask({ type: "getSettings" })).data.typeset,
      };
    }
    case "worker_abort_send": {
      // A request that never answers until its signal is aborted, as a batch the app is still working on.
      let started;
      const begun = new Promise((resolve) => { started = resolve; });
      const bodies = {};
      const h = loadBackground({
        granted: () => true, stored: { token: "t" },
        fetchImpl: (target, options) => new Promise((resolve, reject) => {
          const path = new URL(target).pathname;
          if (path === "/health") return resolve(new Response(JSON.stringify({ max_images_per_request: 12 })));
          bodies[path] = JSON.parse(options.body);
          if (path === "/cancel") return resolve(new Response(JSON.stringify({ cancelled: true })));
          started();
          options.signal.addEventListener("abort", () => { const e = new Error("aborted"); e.name = "AbortError"; reject(e); });
        }),
      });
      const sending = h.ask({ type: "send", images: [{ key: "k", data: "AAAA", content_type: "image/png", url: "u" }],
                              dramaId: 1, store: true, sourceUrl: "https://s/c", filterPages: false });
      await begun;
      const aborted = await h.ask({ type: "abortSends" });
      const reply = await sending;
      await new Promise((r) => setTimeout(r, 20));
      return { aborted, reply, sentRun: (bodies["/page"] || {}).run_id, cancelledRun: (bodies["/cancel"] || {}).run_id };
    }
    case "worker_series": {
      // A site of numbered chapters; `pages` says what each chapter's page does when asked.
      const run = async ({ chapters, limit, kind = "novel", saved = new Set(), gatedAt = 0, brokenAt = 0, loop = false,
                           comicData = { stored: 12, translated: 12 } }) => {
        let at = 1;
        const calls = [];
        const updated = [];
        const messages = [];
        const h = loadBackground({
          granted: () => true, stored: { token: "t" },
          sandboxExtra: { setTimeout: (fn) => setTimeout(fn, 0) },
          chromeExtra: {
            runtime: { sendMessage: async (m) => { messages.push(m); } },
            scripting: { executeScript: async () => { calls.push(["inject", at]); } },
            tabs: {
              onUpdated: { addListener: (fn) => updated.push(fn), removeListener: (fn) => updated.splice(updated.indexOf(fn), 1) },
              update: async (tabId, { url }) => {
                at = loop ? 1 : Number(url.split("/").pop());
                calls.push(["goto", at]);
                for (const fn of [...updated]) fn(tabId, { status: "complete" });
              },
              sendMessage: async (tabId, m) => {
                calls.push([m.type, at]);
                if (m.type === "nextChapter") {
                  return { ok: true, data: { url: at < chapters ? `https://novel.example/ch/${at + 1}` : "",
                    here: `https://novel.example/ch/${at}`, heading: `Chapter ${at}`, gated: at === gatedAt } };
                }
                if (m.type === "saveNovelText") {
                  if (at === brokenAt) return { ok: false, error: "No chapter text found here." };
                  const fresh = !saved.has(at); saved.add(at);
                  return { ok: true, data: { saved: fresh } };
                }
                if (m.type === "captureChapter") return { ok: true, data: { ...comicData, reason: "end", message: "ok" } };
                return { ok: true, data: {} };
              },
            },
          },
        });
        const started = await h.ask({ type: "startSeries", tabId: 5, kind, dramaId: 4, store: true, limit });
        // The run goes on after the answer; wait for its closing message.
        for (let i = 0; i < 200 && !messages.some((m) => m.type === "seriesDone"); i += 1) {
          await new Promise((r) => setTimeout(r, 5));
        }
        return { started, done: messages.find((m) => m.type === "seriesDone"), calls };
      };
      const cancelled = await (async () => {
        let at = 1;
        const messages = [];
        let release;
        const gate = new Promise((r) => { release = r; });
        const h = loadBackground({
          granted: () => true, stored: { token: "t" },
          sandboxExtra: { setTimeout: (fn) => setTimeout(fn, 0) },
          chromeExtra: {
            runtime: { sendMessage: async (m) => { messages.push(m); } },
            scripting: { executeScript: async () => {} },
            tabs: {
              onUpdated: { addListener() {}, removeListener() {} }, update: async () => { at += 1; },
              sendMessage: async (tabId, m) => {
                if (m.type === "nextChapter") return { ok: true, data: { url: "https://novel.example/ch/9", here: `https://novel.example/ch/${at}`, heading: "h", gated: false } };
                if (m.type === "saveNovelText") { await gate; return { ok: true, data: { saved: true } }; }
                return { ok: true, data: {} };
              },
            },
          },
        });
        await h.ask({ type: "startSeries", tabId: 5, kind: "novel", dramaId: 4, limit: 5 });
        const second = await h.ask({ type: "startSeries", tabId: 5, kind: "novel", dramaId: 4, limit: 5 });
        await h.ask({ type: "cancelSeries" });
        release();
        for (let i = 0; i < 200 && !messages.some((m) => m.type === "seriesDone"); i += 1) {
          await new Promise((r) => setTimeout(r, 5));
        }
        return { second, done: messages.find((m) => m.type === "seriesDone") };
      })();
      return {
        three: await run({ chapters: 5, limit: 3 }),
        end: await run({ chapters: 2, limit: 5 }),
        duplicate: await run({ chapters: 3, limit: 3, saved: new Set([2]) }),
        gated: await run({ chapters: 5, limit: 5, gatedAt: 3 }),
        broken: await run({ chapters: 5, limit: 5, brokenAt: 2 }),
        loop: await run({ chapters: 5, limit: 5, loop: true }),
        comic: await run({ chapters: 2, limit: 2, kind: "comic" }),
        // Pages the library already has come back as stored too, with none newly translated.
        comicReused: await run({ chapters: 2, limit: 2, kind: "comic", comicData: { stored: 12, translated: 0, alreadyStored: 12 } }),
        comicEmpty: await run({ chapters: 2, limit: 2, kind: "comic", comicData: { stored: 0, translated: 0, alreadyStored: 0 } }),
        cancelled,
      };
    }
    case "worker_get_settings": {
      const h = loadBackground({ granted: () => true, stored: { token: "SECRET-TOKEN", serverUrl: "https://baihe.example" } });
      const reply = await h.ask({ type: "getSettings" }, { tab: { id: 1 } });
      return { reply };
    }
    case "worker_save_options": {
      const saved = [];
      const h = loadBackground({ granted: () => true, stored: { token: "t", autoTitle: { fill: false } } });
      h.sandbox.chrome.storage.local.set = async (value) => { saved.push(value); };
      const reply = await h.ask({ type: "setAutoTitle", options: { series: false, bogus: true } });
      return { reply, saved };
    }
    case "popup_auto": {
      const p = loadPopupScript();
      return {
        on: p.autoPickLabel(true), off: p.autoPickLabel(false),
        made: p.describeAutoTitle({ created: true, title: "一人之下", series_id: 3 }),
        madeNoSeries: p.describeAutoTitle({ created: true, title: "一人之下", series_id: null }),
        reused: p.describeAutoTitle({ created: false, title: "一人之下", series_id: 3, filled: [] }),
        filled: p.describeAutoTitle({ created: false, title: "一人之下", series_id: 3, filled: ["title_en", "source_url"] }),
      };
    }
    case "popup_health_failure": {
      const noop = () => {};
      const run = async (failure, settings = {}, line = false) => {
        const els = new Map();
        const el = (id) => {
          if (!els.has(id)) els.set(id, { addEventListener: noop, classList: { toggle: noop }, appendChild: noop,
            options: [], value: "", checked: true, textContent: "", hidden: true });
          return els.get(id);
        };
        const sandbox = {
          document: { getElementById: el, querySelectorAll: () => [] },
          chrome: { runtime: { sendMessage: async (m) => (m && m.type === "getSettings" ? { ok: true, data: settings } : failure),
                               onMessage: { addListener: noop } },
                    tabs: { query: async () => [] } },
          console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Map, Set,
        };
        vm.createContext(sandbox);
        vm.runInContext(`${read("shared.js")}\n${read("site_access.js")}\n${read("popup.js")}`, sandbox);
        await new Promise((resolve) => setTimeout(resolve, 20));
        return line ? el("status").textContent : el("noticeText").textContent;
      };
      return {
        revoked: await run({ ok: false, status: 401, error: "a valid token header is required" }),
        refused: await run({ ok: false, status: 403, error: "no" }),
        refusedLine: await run({ ok: false, status: 403, error: "Your account can't send pages from this device." }, {}, true),
        down: await run({ ok: false, error: "Couldn't reach Baihe" }),
        downLine: await run({ ok: false, error: "Couldn't reach Baihe" }, {}, true),
        downRemoteLine: await run({ ok: false, error: "Couldn't reach Baihe" }, { serverUrl: "https://baihe.example" }, true),
      };
    }
    case "popup_labels": {
      const p = loadPopupScript();
      p.dramaTitles.set("4", "书");
      return {
        none: p.novelButtonLabel("", ""), novel: p.novelButtonLabel("书", "novel"),
        comic: p.novelButtonLabel("漫", "comic"),
        saved: p.describeNovelSave({ saved: true, drama_id: 4, chars: 120, fromSelection: true }),
        repeat: p.describeNovelSave({ saved: false, drama_id: 4 }),
      };
    }
  }
  throw new Error(`unknown scenario ${scenario}`);
}

// The three runners below take their input from the calling test (an
// expression or a scenario) instead of a named scenario, so the older
// per-file inline harnesses could move here unchanged.
function popupExpression(expression) {
  const noop = () => {};
  const el = () => ({ addEventListener: noop, classList: { toggle: noop }, appendChild: noop,
    options: [], value: "", checked: true, textContent: "" });
  const sandbox = {
    document: { getElementById: () => el(), querySelectorAll: () => [] },
    chrome: { runtime: { sendMessage: async () => ({ ok: false, error: "x" }), onMessage: { addListener: noop } },
              tabs: { query: async () => [] } },
    console, JSON, URL, Promise, Math, Object, Array, Number, String, Error,
  };
  vm.createContext(sandbox);
  vm.runInContext(`${read("shared.js")}\n${read("popup.js")}\n;this.__out = JSON.stringify(${expression});`, sandbox);
  return JSON.parse(sandbox.__out);
}

// The popup's own controls, with their listeners kept so a test can fire them.
async function popupControls() {
  const noop = () => {};
  const byId = new Map();
  const el = (id) => {
    if (!byId.has(id)) byId.set(id, { id, listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; },
      classList: { toggle: noop }, appendChild: noop, setAttribute: noop,
      options: [], value: "", checked: true, textContent: "", hidden: false, disabled: false, href: "" });
    return byId.get(id);
  };
  const stored = [];
  const toTab = [];
  const sandbox = {
    document: { getElementById: el, querySelectorAll: () => [] },
    chrome: { runtime: { sendMessage: async () => ({ ok: false, error: "x" }), onMessage: { addListener: noop } },
              storage: { local: { set: async (v) => { stored.push(v); }, get: async () => ({}) } },
              scripting: { executeScript: async () => {} },
              tabs: { query: async () => [{ id: 7 }], sendMessage: async (tabId, m) => { toTab.push([tabId, m]); return { ok: true, data: {} }; } } },
    console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Map, Set,
  };
  vm.createContext(sandbox);
  vm.runInContext(`${read("shared.js")}\n${read("site_access.js")}\n${read("popup.js")}\n;this.__setSaveMode = setSaveMode;`, sandbox);
  await new Promise((r) => setTimeout(r, 20));
  const shown = () => ({ continueComic: !el("continueComic").hidden, seriesCountRow: !el("seriesCountRow").hidden,
                         continueQuickNote: !el("continueQuickNote").hidden });
  sandbox.__setSaveMode(false, { remember: false });
  const quick = shown();
  sandbox.__setSaveMode(true, { remember: false });
  const save = shown();
  stored.length = 0; toTab.length = 0;
  el("overlay").checked = false;
  await el("overlay").listeners.change();
  return { quick, save, stored, toTab };
}

// The real popup and worker over one store: picks are made, the popup closes without running anything (any click on the
// page closes it), and what the next one shows is read back.
async function popupPicks() {
  const stored = { token: "t" };
  const dramas = [{ id: 5, title: "Five" }, { id: 6, title: "Six" }];
  const reply = (data) => new Response(JSON.stringify({ ok: true, ...data }), { status: 200, headers: { "content-type": "application/json" } });
  const worker = loadBackground({ granted: () => true, stored,
    fetchImpl: async (url) => reply(url.endsWith("/title") ? { drama_id: 6, title: "Six", created: false } : { dramas, engine_configured: true }) });
  worker.sandbox.chrome.storage.local.set = async (values) => { Object.assign(stored, JSON.parse(JSON.stringify(values))); };

  const noop = () => {};
  const html = read("popup.html");
  const optionsOf = (id) => {
    const select = html.match(new RegExp(`<select id="${id}">([\\s\\S]*?)</select>`));
    return select ? [...select[1].matchAll(/<option value="([^"]*)"/g)].map((m) => ({ value: m[1] })) : [];
  };
  const open = async (site) => {
    const byId = new Map();
    const el = (id) => {
      if (!byId.has(id)) byId.set(id, { listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; }, options: optionsOf(id),
        classList: { toggle: noop }, appendChild(option) { this.options.push(option); }, setAttribute: noop, querySelector: () => null,
        value: "", checked: true, textContent: "", hidden: false, disabled: false });
      return byId.get(id);
    };
    const sandbox = {
      document: { getElementById: el, querySelectorAll: () => [], createElement: () => ({}) }, window: { confirm: () => false },
      chrome: { runtime: { sendMessage: (m) => worker.ask(m), onMessage: { addListener: noop }, getManifest: () => ({ version: "0" }) },
                storage: worker.sandbox.chrome.storage, scripting: { executeScript: async () => {} },
                tabs: { query: async () => [{ id: 3, url: `https://${site}/chapter/1` }],
                        sendMessage: async (_tab, m) => ({ ok: true, data: m.type === "pageFacts" ? { url: `https://${site}/`, titles: ["Six"] } : { pages: [] } }) } },
      console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Map, Set,
    };
    vm.createContext(sandbox);
    vm.runInContext(`${read("shared.js")}\n${read("site_access.js")}\n${read("popup.js")}\n;this.__run = run;`, sandbox);
    await new Promise((r) => setTimeout(r, 30));
    const pick = async (id, value) => { el(id).value = value; await el(id).listeners.change?.(); };
    return { pick, run: () => sandbox.__run(false), shows: () => Object.fromEntries(["drama", "textDirection", "typesetFont"].map((id) => [id, el(id).value])) };
  };

  const first = await open("comics.example.com");
  const before = first.shows();
  await first.pick("drama", "5");
  await first.pick("textDirection", "ja:en");
  await first.pick("typesetFont", "wild_words");
  const again = await open("comics.example.com");
  const kept = again.shows();
  const elsewhere = (await open("other.example.com")).shows().drama;
  await again.pick("drama", "");
  const auto = await open("comics.example.com");
  const backToAuto = auto.shows().drama;
  await auto.run();
  const autoFound = auto.shows().drama;
  const afterAutoRun = (await open("comics.example.com")).shows().drama;
  return { before, kept, elsewhere, backToAuto, autoFound, afterAutoRun };
}

// Two presses of "Subtitle this video" while the first is on its way, then the result line and link.
async function popupVideo() {
  const noop = () => {};
  const byId = new Map();
  const el = (id) => {
    if (!byId.has(id)) byId.set(id, { id, addEventListener: noop, classList: { toggle: noop }, appendChild: noop,
      options: [], value: "", checked: true, textContent: "", hidden: true, disabled: false, href: "" });
    return byId.get(id);
  };
  const sent = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const sandbox = {
    document: { getElementById: el, querySelectorAll: () => [] },
    chrome: { runtime: { onMessage: { addListener: noop }, sendMessage: async (message) => {
                if (message.type !== "sendVideo") return { ok: false, error: "x" };
                sent.push(message);
                await gate;
                return { ok: true, data: { drama_id: 12 } };
              } },
              storage: { local: { get: async () => ({}), set: async () => {} } },
              tabs: { query: async () => [{ id: 3, url: "https://video.example.com/watch?v=abc" }] } },
    localStorage: { getItem: () => null, setItem: noop },
    console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Map, Set,
  };
  vm.createContext(sandbox);
  vm.runInContext(`${read("shared.js")}\n${read("site_access.js")}\n${read("popup.js")}\n;this.__run = runSendVideo;`, sandbox);
  const first = sandbox.__run();
  const second = sandbox.__run();
  await new Promise((r) => setTimeout(r, 0));
  const disabledWhileSending = el("sendVideo").disabled && el("startLive").disabled;
  release();
  await Promise.all([first, second]);
  return { sends: sent.length, url: sent[0] && sent[0].url, disabledWhileSending,
           enabledAfter: !el("sendVideo").disabled && !el("startLive").disabled,
           status: el("status").textContent, link: el("openInBaihe").href, linkShown: !el("openInBaihe").hidden };
}

async function contentExpression(expression) {
  const noop = () => {};
  const el = () => ({ addEventListener: noop, appendChild: noop, style: {}, classList: { add: noop, remove: noop } });
  const window = { addEventListener: noop, location: { href: "https://s/c" } };
  const sandbox = {
    window, location: window.location,
    document: { addEventListener: noop, createElement: el, documentElement: el(), body: el(),
                querySelectorAll: () => [], querySelector: () => null, title: "" },
    chrome: { runtime: { sendMessage: async () => ({}), onMessage: { addListener: noop } } },
    MutationObserver: class { observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    IntersectionObserver: class { observe() {} disconnect() {} },
    console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Map, Set, WeakMap, WeakSet,
    setTimeout, clearTimeout, setInterval, clearInterval, getComputedStyle: () => ({}),
  };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(read("content.js"), sandbox);
  return JSON.stringify(await vm.runInContext(expression, sandbox));
}

// A streamed bridge answer: each line is its own chunk, split mid-line once to check the reassembly.
// `tail` is sent after the lines (a line cut short); `fail` makes the read after them throw
// (true: the connection reset; "timeout": the extension's time limit aborted it).
function streamedReply(lines, { tail = "", fail = false } = {}) {
  const text = lines.map((line) => JSON.stringify(line) + "\n").join("") + tail;
  const cut = Math.floor(text.length / 3);
  const chunks = [text.slice(0, cut), text.slice(cut)].map((part) => new TextEncoder().encode(part));
  const read = async () => {
    if (chunks.length) return { value: chunks.shift(), done: false };
    if (fail === "timeout") {
      const aborted = new Error("aborted");
      aborted.name = "AbortError";
      throw aborted;
    }
    if (fail) throw new TypeError("network error");
    return { done: true };
  };
  return {
    ok: true, status: 200,
    headers: { get: (name) => (name.toLowerCase() === "content-type" ? "application/x-ndjson" : null) },
    body: { getReader: () => ({ read }) },
  };
}

// The app ships `shipped`; this copy is `mine`; `reloadedFor` is what an earlier try stored.
async function reloadAfterUpdate(scenarioJson) {
  const { shipped, mine, reloadedFor, during } = JSON.parse(scenarioJson);
  const stored = { token: "t", reloadedFor };
  let reloads = 0;
  let startup = null;
  const { ask } = loadBackground({
    granted: () => true, stored,
    response: () => ({ ok: true, status: 200, json: async () => ({ ok: true, extension_version: shipped }) }),
    chromeExtra: { runtime: { getManifest: () => ({ version: mine }), reload: () => { reloads += 1; },
                              onStartup: { addListener: (fn) => { startup = fn; } } },
                   // One tab without the content script, and one that is capturing or not.
                   tabs: { query: async () => [{ id: 1 }, { id: 2 }],
                           sendMessage: async (id) => {
                             if (id === 1) throw new Error("Receiving end does not exist.");
                             if (during === "silent") return new Promise(() => {});
                             return { ok: true, data: { capture: during === "capture" ? { running: true } : null,
                                                        visibleRun: during === "page" ? { running: true } : null } };
                           } } },
  });
  // A send asks for health itself, to learn the batch size.
  const reply = await ask(during === "send"
    ? { type: "send", images: [{ key: "k", data: "AA==" }], store: false }
    : { type: "health" });
  return { ok: reply.ok, reloads, startupListener: typeof startup === "function" };
}

async function batching(scenarioJson) {
  const scenario = JSON.parse(scenarioJson);
  const requests = [];
  const forwarded = [];
  let listener = null;
  const sandbox = {
    chrome: {
      runtime: { onInstalled: { addListener() {} }, onMessage: { addListener(fn) { listener = fn; } } },
      storage: { local: { get: async () => ({ token: "t" }), set: async () => {}, remove() {} } },
      tabs: { sendMessage: async (tabId, message, options) => { forwarded.push({ tabId, type: message.type, key: message.page.key, frameId: options.frameId }); } },
    },
    fetch: async (url, init) => {
      const pathname = new URL(url).pathname;
      if (pathname === "/health") {
        return { ok: true, status: 200, json: async () => ({ max_images_per_request: scenario.cap }) };
      }
      if (pathname === "/cancel") return { ok: true, status: 200, json: async () => ({ cancelled: true }) };
      const body = JSON.parse(init.body);
      requests.push({ path: pathname, keys: body.images.map((i) => i.key), stream: body.stream === true,
                     run: body.run_id, positions: body.images.map((i) => i.position) });
      const reply = scenario.reply(requests.length, body);
      if (reply.lines) return streamedReply(reply.lines, reply);
      if (reply.abort) {
        const aborted = new Error("aborted");
        aborted.name = "AbortError";
        throw aborted;
      }
      return { ok: reply.status === 200, status: reply.status, json: async () => reply.body };
    },
    console, JSON, URL, Promise, Math, Object, Array, Number, String, Error, Set,
    setTimeout, clearTimeout, AbortController, TextDecoder, crypto: globalThis.crypto,
  };
  sandbox.globalThis = sandbox;
  sandbox.importScripts = (name) => vm.runInContext(read(name), sandbox);
  vm.createContext(sandbox);
  vm.runInContext(read("background.js"), sandbox);
  scenario.reply = eval(scenario.replySrc);
  const images = Array.from({ length: scenario.count }, (_, i) =>
    ({ key: "k" + i, data: "x".repeat(scenario.size || 4), content_type: "image/png", url: "u" + i,
       ...(scenario.positions ? { position: i + 1 } : {}) }));
  return new Promise((resolve) => {
    listener({ type: "send", images, dramaId: 1, store: true, ...(scenario.runId ? { runId: scenario.runId } : {}), sourceUrl: "https://s/c", filterPages: true },
              scenario.fromTab ? { tab: { id: 7 }, frameId: 3 } : {},
              (result) => resolve({ result, requests, forwarded }));
  });
}

const [kind, scenario] = process.argv.slice(2);
const handlers = {
  content, background, popup, novel,
  popup_expression: async (e) => popupExpression(e),
  popup_video: async () => popupVideo(),
  popup_controls: async () => popupControls(),
  popup_picks: async () => popupPicks(),
  content_expression: async (e) => JSON.parse(await contentExpression(e)),
  batching,
  reload_after_update: reloadAfterUpdate,
};
const result = await handlers[kind](scenario);
process.stdout.write(JSON.stringify(result));
process.exit(0);

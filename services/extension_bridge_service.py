"""
services/extension_bridge_service.py -- what the extension's requests do once they are
accepted, shared by the PC-only bridge (services/page_server.py, the shared loopback
token, the local owner) and the device-token routes
(api/routers/extension_bridge_routes.py, one household member).

`principal` is None for the PC's own token. A member's principal limits the
title list to what they can see and sends only into a title they can edit.
"""

import contextlib
import contextvars
import copy
import hashlib
import itertools
import json
import os
import queue
import re
import threading
import time
from collections import OrderedDict
from typing import Any

import db
from comic import page_capture_checks
from services import page_server
from comic import page_turns
from services import (auth_service, comic_options_service, ownership_service, quick_read_cache, quick_read_fetch, quick_read_keep,
                      quick_read_pairs, quick_read_runs, quick_read_seams, quick_read_stitch)
from engine_backends import paid_calls
from engine_backends.shared import redact_secrets
from lib import device_use
from lib.errors import (ConflictError, DependencyUnavailableError, ForbiddenError, InvalidInputError, NotFoundError,
                        RateLimitedError, ServiceError, UnsupportedOperationError)


def parse_json(body: bytes) -> dict:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise page_server.EndpointError(400, "the request body was not valid JSON") from None
    if not isinstance(payload, dict):
        raise page_server.EndpointError(400, "the request body must be a JSON object")
    return payload


def engine_name_if_ready():
    """The configured engine's name when it can run, else None."""
    config = page_server.get_translation_config()
    return (config.get("engine") or "").strip() if page_server._build_engine(config) is not None else None


def refuse_over_cap() -> None:
    """429 once the month's spending cap, or the sender's own limit, is used up."""
    name = engine_name_if_ready()
    if not name:
        return
    from services import translate_run_service   # lazy: heavy import
    config = page_server.get_translation_config()
    try:
        translate_run_service.refuse_when_cap_spent(
            name, bool(config.get("free_tier")) and name == "gemini", config.get("model"))
    except ServiceError as e:
        raise page_server.EndpointError(429, e.message) from None


def _user_id(principal):
    return (principal or {}).get("user_id")


def _reader(principal) -> str | None:
    """The cache label of the person a page is given to; None for the PC's own token, which has no account."""
    user_id = _user_id(principal)
    return None if user_id is None else quick_read_cache.reader_label(user_id)


def _cache_scope(principal) -> str | None:
    """Whose cached pages a clear or count covers: everyone's (None) for the PC's own token, the owner at
    the PC (Disk usage) and an admin account's phone, else only the pages this member was given
    (owner, 2026-12-20)."""
    if (principal is None or principal.get("is_local_owner")
            or comic_options_service.account_is_admin(principal["user_id"])):
        return None
    return quick_read_cache.reader_label(principal["user_id"])


def require_drama_access(principal, drama_id) -> None:
    """A device token's member sends only into a title they can edit; the
    refusal is the same 404 as a missing title so ids are not probed."""
    if principal is None or not drama_id:
        return
    try:
        allowed = ownership_service.can_edit_drama(principal, int(drama_id))
    except (TypeError, ValueError, OverflowError, ServiceError):
        # ServiceError: an id past sqlite's range (ownership_service._item_id);
        # OverflowError: a JSON 1e999 parses as inf.
        allowed = False
    if not allowed:
        raise page_server.EndpointError(404, "no such drama")


_MANIFEST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "extension", "manifest.json")


def bundled_extension_version() -> str | None:
    """Version of the extension files this app ships, so a copy loaded from an
    older download can say it is stale (a browser never updates an unpacked one)."""
    try:
        with open(_MANIFEST, encoding="utf-8") as f:
            return str(json.load(f)["version"])
    except (OSError, ValueError, KeyError):
        return None


def _site_kind(content_types) -> str:
    """The old three-way kind, kept for phones that still read it; grouping uses `content_type`."""
    types = {str(getattr(t, "value", t)) for t in content_types}
    if "video" in types:
        return "video"
    if types == {"novel"}:
        return "novel"
    return "comic"


def _labels(extension_only: bool, screenshot_only: bool) -> list:
    return (["Extension only"] if extension_only else []) + (["Screenshot only"] if screenshot_only else [])


def sites_payload() -> dict:
    """The listed, switched-on sources with a front page, plus the owner's private extension sites, for the
    phone's empty Grab screen. Each carries its language and type so the phone can group and label them."""
    from services import private_sites_service
    from sources import domains, registry
    sites = []
    for name, cls in registry.adapter_classes().items():
        if registry.is_unlisted(cls) or not registry.is_enabled(name):
            continue
        homepage = domains.current_homepage(cls)
        if not homepage.startswith("https://"):
            continue
        shot = bool(getattr(cls, "screenshot_only", False))
        types = [str(getattr(t, "value", t)) for t in cls.content_types]
        sites.append({"name": cls.display_name or name, "url": homepage, "kind": _site_kind(cls.content_types),
                      "lang": (cls.languages or [""])[0], "content_type": (types or [""])[0],
                      "labels": _labels(False, shot)})
    listed = {private_sites_service.host_of(s["url"]) for s in sites}
    for e in private_sites_service.entries():
        if not e["url"].startswith("https://") or private_sites_service.host_of(e["url"]) in listed:
            continue
        sites.append({"name": e["name"], "url": e["url"], "kind": _site_kind([e["content_type"]]),
                      "lang": e["lang"], "content_type": e["content_type"],
                      "labels": _labels(e["extension_only"], e["screenshot_only"])})
    sites.sort(key=lambda site: (site["lang"], site["content_type"], site["name"].lower()))
    return {"sites": sites}


def health_payload(principal=None, app_port=None, list_titles: bool = True) -> dict:
    """list_titles=False leaves the title list empty: the names are library content."""
    import db
    dramas = db.list_dramas() if list_titles else []
    if principal is not None:
        visible = set(ownership_service.filter_visible_drama_ids(
            principal, [d["id"] for d in dramas]))
        dramas = [d for d in dramas if d["id"] in visible]
    return {
        "ok": True,
        "app": "Baihe Studio",
        "extension_version": bundled_extension_version(),
        # The PC's "Open in Baihe" link must follow BAIHE_API_PORT; a member
        # opens the household address they typed, so the PC passes its port and a member's call does not.
        **({"app_port": app_port} if app_port is not None else {}),
        "engine_configured": page_server._build_engine(page_server.get_translation_config()) is not None,
        # The extension batches a whole chapter to this, so the
        # number is stated once, here, and cannot drift from its copy.
        "max_images_per_request": page_server.MAX_IMAGES_PER_REQUEST,
        # A member's extension sends picture addresses only to an app that says it can read them;
        # an older one would take the empty upload as a page and fail it.
        "picture_addresses": True,
        # A phone sends `stitch` only to an app that says it can join slices.
        "stitch_slices": True,
        # `title_en or title_zh` is the app's own display-title
        # convention, not a new one.
        "dramas": [{"id": d["id"],
                    "title": (d.get("title_en") or d.get("title_zh")
                              or f"drama #{d['id']}"),
                    "media_type": d.get("media_type") or "",
                    "source_language": d.get("source_language") or ""}
                   for d in dramas],
    }


def validate_image_batch(route_is_single: bool, images) -> None:
    if not isinstance(images, list) or not images:
        raise page_server.EndpointError(400, "at least one image is required")
    if route_is_single and len(images) != 1:
        raise page_server.EndpointError(400, "/page takes exactly one image; use /pages for more")
    if len(images) > page_server.MAX_IMAGES_PER_REQUEST:
        raise page_server.EndpointError(413, f"at most {page_server.MAX_IMAGES_PER_REQUEST} images per request")


def run_text(payload, principal=None) -> dict:
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise page_server.EndpointError(400, "text is required")
    if len(text) > page_server.MAX_TEXT_CHARS:
        raise page_server.EndpointError(413, f"text is longer than {page_server.MAX_TEXT_CHARS} characters")
    source_language = str(payload.get("source_language") or "zh")
    target_language = str(payload.get("target_language") or "en")
    if (source_language not in page_server.ALLOWED_TEXT_LANGUAGES
            or target_language not in page_server.ALLOWED_TEXT_LANGUAGES):
        raise page_server.EndpointError(400, "source/target language must be one of zh, ja, ko, en")
    if source_language == target_language:
        raise page_server.EndpointError(400, "source and target language must differ")
    if "en" not in (source_language, target_language):
        raise page_server.EndpointError(400, "one of source/target language must be English -- the same "
                                 "limit the Translate page has")
    store = bool(payload.get("store", True))
    # A Quick read of a novel part is remembered like a redrawn page, so reading the chapter again
    # costs no tokens. A saved send is not: its history row must be written.
    key = None
    if not store:
        config = page_server.get_translation_config()
        key = quick_read_cache.make_key("text", hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                        source_language, target_language, config.get("engine"),
                                        config.get("model"), quick_read_cache.read_version())
        hit = quick_read_cache.get(key)
        if hit is not None:
            quick_read_cache.add_labels(key, [_reader(principal)])
            return {**hit, "cached": True}
    result = page_server.translate_text_block(text, source_language, target_language, store=store,
                                              user_id=_user_id(principal), member=principal is not None)
    if key is not None and result.get("translated_text") and not result.get("notes"):
        reader = _reader(principal)
        quick_read_cache.put(key, result, labels=[reader] if reader else [])
    return result


def _record_chapter(drama_id, results: list, source_url: str, run_id, titles=()) -> None:
    """Files the pages this capture newly saved under their chapter, so the reader's chapter list
    shows them instead of "Chapter unknown". Never raises: a label is a convenience and must
    not fail the import."""
    import db
    from comic import comic_chapters
    from services import extension_title_service, sources_extension_service
    sources_extension_service.remember_rotating_host(source_url)
    try:
        page_ids = [r["page_id"] for r in results
                    if r.get("stored") and r.get("page_id") and not r.get("already_stored")]
        ref = (extension_title_service.capture_chapter_ref(
            source_url, run_id, extension_title_service.page_titles(titles)) if page_ids else None)
        if ref is None:
            return
        pages = [db.get_page(pid, int(drama_id)) for pid in page_ids]
        comic_chapters.record_pages(int(drama_id), ref, [p["filename"] for p in pages if p])
    except Exception as exc:
        page_capture_checks.log_page_failure(exc)


def _record_run_notes(result: dict) -> None:
    """Keeps on a newly saved page what the capture said about it, so a page that came back with
    no text (an OCR miss, or art with no lettering) can be told apart from one never reached."""
    from services import scanlate_pages_service as pages_svc
    import db
    page_id = result.get("page_id")
    if not (result.get("stored") and page_id) or result.get("already_stored"):
        return
    notes = [(n[0], n[-1]) for n in result.get("notes") or []]
    if result.get("read_with"):
        notes.append(("info", result["read_with"]))
    seconds = result.get("seconds") or {}
    if seconds:
        notes.append(("info", "Time: read text " + f"{seconds.get('read', 0)}s, translate "
                      f"{seconds.get('translate', 0)}s" +
                      (f", typeset {seconds['typeset']}s." if "typeset" in seconds else ".")))
    if not result.get("regions"):
        notes.append(("warning", "No text was found on this page when the extension saved it."))
    if notes:
        db.update_page(int(page_id), run_notes=pages_svc.notes_to_json(notes))


# A phone screen, from a small one to a tablet; anything else is ignored rather than refused, so
# an odd value only costs the smaller download.
_TYPESET_WIDTHS = range(320, 4097)


def _typeset_max_width(raw) -> int | None:
    """The width the redrawn page is scaled down to: the phone's screen width, which is all it
    can show, so the rest of a full-size page is only download time."""
    if isinstance(raw, int) and not isinstance(raw, bool) and raw in _TYPESET_WIDTHS:
        return raw
    return None


def cover_page_numbers(text) -> frozenset:
    """Page numbers from a range such as "1-3, 5". Anything unreadable is ignored: it is a
    preference typed by hand, and a typo must not stop a page being read."""
    pages = set()
    for part in str(text or "").replace(";", ",").split(","):
        first, dash, last = part.strip().partition("-")
        if not first.strip().isdigit() or (dash and not last.strip().isdigit()):
            continue
        low, high = int(first), int(last or first)
        if 1 <= low <= high <= low + 50:
            pages.update(range(low, high + 1))
    return frozenset(pages)


def _marked_cover(key, cover_pages) -> bool:
    """Grab names its pictures p0, p1, ... in page order, so p0 is page 1. A picture named any
    other way has no page number to match."""
    match = re.fullmatch(r"p(\d{1,5})", str(key or ""))
    return bool(match) and int(match.group(1)) + 1 in cover_pages


def _typeset_style(raw):
    """The look settings the popup sent, or None for the plain render. A bad value falls back
    to its default rather than refusing the page: it is a preference, not data."""
    if not isinstance(raw, dict):
        return None
    from scanlate import scanlate_fonts
    return scanlate_fonts.TypesetStyle(
        min_font=raw.get("min_font"), stroke=raw.get("stroke") is True,
        align=str(raw.get("align") or "auto"), erase_grow=raw.get("erase_grow"),
        bubble_fill=raw.get("bubble_fill"), font=str(raw.get("font") or "default"))


def _typeset_preview(drama_id: int, page: dict) -> str:
    """The page's typeset image as a data: URL, or "" when it cannot be sent."""
    from services import comic_view_service
    found = comic_view_service.safe_file(drama_id, page.get("rendered_filename"))
    if found is None:
        return ""
    return page_capture_checks.jpeg_data_url(found[0])


def _typeset_stored_page(result: dict, drama_id, member: bool) -> None:
    """Cleans and typesets a page the capture just saved, so Typeset is already on when the
    title opens, and attaches the result for the extension to draw. A page that already has a
    typeset image is left alone: it was drawn from the same regions, and a re-capture must not
    redo work or replace what was fixed in Scanlate. A failure keeps the saved page and its
    text and says so in the notes."""
    import db
    from services import scanlate_render_service as render_svc
    page_id = result.get("page_id")
    if not (result.get("stored") and page_id and drama_id):
        return
    page = db.get_page(int(page_id), int(drama_id))
    if page is None:
        return
    notes = []
    if not page.get("rendered_filename"):
        try:
            rendered = bool(render_svc.render_page(int(drama_id), int(page_id), notes)["rendered"])
        except Exception as e:
            page_capture_checks.log_page_failure(e)
            result["typeset"] = False
            # The detail (a path, a model name) stays in the log; only the PC's owner sees it.
            result.setdefault("notes", []).append(
                ["warning", "typeset failed: " + ("the page was kept" if member else
                 f"{type(e).__name__}; the page was kept")])
            return
        result["typeset"] = rendered
        page = db.get_page(int(page_id), int(drama_id)) or page
    else:
        result["typeset"] = True
    if result["typeset"]:
        try:
            preview = _typeset_preview(int(drama_id), page)
        except Exception as e:
            page_capture_checks.log_page_failure(e)
            preview = ""
        if preview:
            result["typeset_image"] = preview
    result.setdefault("notes", []).extend([n[0], n[-1]] for n in notes if not member)


# A cancelled batch keeps working on the app's side after the extension drops its connection, so
# the extension names the run (a random id it made up) and says when to stop. Ids are short-lived
# and unguessable, so remembering them for a while costs nothing and cannot be used to stop
# anyone else's work.
_RUN_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_CANCELLED_TTL_SECONDS = 3600
_MAX_CANCELLED_RUNS = 1000
_cancelled_runs: dict[str, float] = {}
_cancelled_lock = threading.Lock()


def _run_id(payload) -> str:
    value = (payload or {}).get("run_id")
    return value if isinstance(value, str) and _RUN_ID.match(value) else ""


# A phone sends a chapter as several requests that run side by side, so the per-request duplicate
# filter cannot see a picture the page listed twice (a hidden copy, or one address per size) when
# the copies land in different requests. Each Quick read run remembers the pictures it has taken.
_MAX_REMEMBERED_RUNS = 50
_runs_seen: "OrderedDict[str, dict]" = OrderedDict()
_runs_seen_lock = threading.Lock()


# One learner per run: a chapter's pages arrive in several requests, and the stamp is learned from
# the pages of the whole run. Small, because each learner holds up to 40 page files (2 MB or less
# each) until it learns.
_MAX_STAMP_RUNS = 3
_stamp_runs: "OrderedDict[str, Any]" = OrderedDict()
_stamp_runs_lock = threading.Lock()


# One name memory per Korean run, for the same reason: a chapter arrives as several requests, and a name
# Hayai misspells is put right from the RapidOCR reads of the pages before it, in any request of the run.
_MAX_NAME_RUNS = 6
_name_runs: "OrderedDict[str, Any]" = OrderedDict()
_name_runs_lock = threading.Lock()


def _name_memory(job: dict):
    """The Korean name memory of this job's run (of this request when it has no run id); None for other languages."""
    if job.get("source_language") not in ("ko", ""):
        return None
    from scanlate.ko_name_memory import KoreanNameMemory
    run_id = job.get("run_id")
    with _name_runs_lock:
        if not run_id:
            return job.setdefault("_name_memory", KoreanNameMemory())
        memory = _name_runs.get(run_id)
        if memory is None:
            memory = _name_runs[run_id] = KoreanNameMemory()
            while len(_name_runs) > _MAX_NAME_RUNS:
                _name_runs.popitem(last=False)
        else:
            _name_runs.move_to_end(run_id)
        return memory


def _without_site_stamp(decoded: list, run_id: str) -> None:
    """Replaces a page's bytes with the page minus the site's repeating stamp, where that is
    proven; any failure leaves the page as it came."""
    try:
        from scanlate import scanlate_stamp
        with _stamp_runs_lock:
            learner = _stamp_runs.get(run_id) if run_id else None
            if learner is None:
                learner = scanlate_stamp.RunStamp()
                if run_id:
                    _stamp_runs[run_id] = learner
                    while len(_stamp_runs) > _MAX_STAMP_RUNS:
                        _stamp_runs.popitem(last=False)
            elif run_id:
                _stamp_runs.move_to_end(run_id)
        for image in decoded:
            if image["content"] is None or image.get("photographed"):
                continue
            cleaned = learner.clean(image["content"])
            if cleaned is not None:
                image["content"], image["content_type"] = cleaned, "image/png"
    except Exception:
        pass


def _drop_repeats_in_run(decoded: list, run_id: str) -> tuple[list, list]:
    """(kept, repeats): the pictures whose bytes no earlier request of this run has taken. The
    claim is made under one lock so two requests holding the same picture cannot both keep it.
    A picture is remembered with the page key that sent it: the same key again is the phone
    asking once more for a page whose answer never reached it, not a copy, so it is kept."""
    if not run_id:
        return decoded, []
    kept, repeats = [], []
    with _runs_seen_lock:
        taken = _runs_seen.setdefault(run_id, {})
        _runs_seen.move_to_end(run_id)
        while len(_runs_seen) > _MAX_REMEMBERED_RUNS:
            _runs_seen.popitem(last=False)
        for image in decoded:
            # A cache-answered copy has no bytes, so its address stands in for them; a copy with bytes
            # claims both, so the two kinds of copy of one picture still meet.
            digests = []
            if image["content"] is not None:
                digests.append(hashlib.sha256(image["content"]).hexdigest())
            if image.get("fetch_url"):
                digests.append("url:" + str(image["fetch_url"]))
            if not digests:
                kept.append(image)
                continue
            owners = {taken[d] for d in digests if d in taken}
            if not owners:
                for d in digests:
                    taken[d] = image["key"]
                image["run_claim"] = digests
                kept.append(image)
            elif image["key"] and owners == {image["key"]}:
                # The claim stays with the request that made it, so this one never releases it.
                kept.append(image)
            else:
                repeats.append(image)
    return kept, repeats


def _release_unread(decoded: list, outcomes: list, run_id: str) -> None:
    """A picture that failed or was stopped is not "taken": the phone may send it again."""
    with _runs_seen_lock:
        taken = _runs_seen.get(run_id)
        if taken is None:
            return
        for image, (outcome, _value) in zip(decoded, outcomes):
            if outcome != "page":
                for digest in image.get("run_claim") or ():
                    taken.pop(digest, None)


def cancel_run(payload) -> dict:
    """POST /cancel: the remaining pages of a batch carrying this run id are not worked on."""
    run_id = _run_id(payload)
    if not run_id:
        raise page_server.EndpointError(400, "run_id must be 8 to 64 letters, digits or dashes")
    mark_cancelled(run_id)
    quick_read_runs.finish(run_id)
    from applog import get_logger
    # A phone's own Cancel left no line, so a run that ended short could not be told from one that finished.
    get_logger().info("Quick read run %s cancelled from the phone", run_id[:8])
    return {"cancelled": True}


def mark_cancelled(run_id: str) -> None:
    now = time.monotonic()
    with _cancelled_lock:
        for key in [k for k, at in _cancelled_runs.items() if now - at > _CANCELLED_TTL_SECONDS]:
            del _cancelled_runs[key]
        if len(_cancelled_runs) >= _MAX_CANCELLED_RUNS:
            del _cancelled_runs[min(_cancelled_runs, key=lambda k: _cancelled_runs[k])]
        _cancelled_runs[run_id] = now


# Longer than the phone takes to come back for a dropped batch (its stream retries after 3 s and
# 6 s, then the batch is asked again after 5, 20 and 45 s), so only a phone that is really gone
# (app swiped away, Wi-Fi lost) has its unstarted pages dropped.
STREAM_GONE_GRACE_SECONDS = 90
_streams: dict[str, dict] = {}
_streams_lock = threading.Lock()
# One count for every run, so a countdown left from a forgotten state never matches a new one.
_stream_events = itertools.count(1)


def stream_run_id(payload) -> str:
    """The run a streamed Quick read belongs to, or "". Only a caller that asked for the heartbeat
    (the phone) is watched: the desktop extension cuts its own calls at 4.5 minutes and sends the
    pages again later, so its pages must go on being read and remembered. A saved send goes on as
    it always has."""
    if bool(payload.get("store", True)) or payload.get("heartbeat") is not True:
        return ""
    return _run_id(payload)


def stream_opened(run_id: str) -> int:
    """The stream's number, which `stream_closed` takes."""
    with _streams_lock:
        state = _streams.setdefault(run_id, {"open": 0, "lost": False})
        state["open"] += 1
        state["lost"] = False
        state["heard"] = next(_stream_events)   # a drop still counting down for this run no longer applies
        return state["heard"]


def stream_closed(run_id: str, stream: int, lost: bool) -> None:
    """`lost`: the answer ended before its last line (the caller went away, or the heartbeat limit).
    Once no stream of the run is open and one was lost, the run is dropped unless the phone is
    heard from again within the grace. A stream older than the newest one opened is not counted
    as lost: the phone came back after it."""
    with _streams_lock:
        state = _streams.get(run_id)
        if state is None:
            return
        state["open"] = max(state["open"] - 1, 0)
        state["lost"] = state["lost"] or (lost and stream >= state["heard"])
        if state["open"]:
            return
        if not state["lost"]:
            del _streams[run_id]
            return
        heard = state["heard"]
    timer = threading.Timer(STREAM_GONE_GRACE_SECONDS, _drop_if_unheard, args=(run_id, heard))
    timer.daemon = True
    timer.start()


def _heard_from(run_id: str) -> None:
    """A request of the run that is not streamed (a lone page) also shows the phone is back."""
    with _streams_lock:
        state = _streams.get(run_id)
        if state is not None and not state["open"]:
            del _streams[run_id]


def _drop_if_unheard(run_id: str, heard: int) -> None:
    with _streams_lock:
        state = _streams.get(run_id)
        if state is None or state["open"] or state["heard"] != heard:
            return
        del _streams[run_id]
    quick_read_runs.drop_unheard(run_id, mark_cancelled)


MAX_SUMMARY_CHARS = 2000
_URL_IN_SUMMARY = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def record_capture_summary(payload, principal=None) -> dict:
    """POST /capture-summary: the closing line of a chapter capture, written to the app log so it
    outlives the popup message. Paths, link queries and key-like text are removed first (the
    line can carry a failure reason), and only the title's id is logged, never its name."""
    summary = payload.get("summary") if isinstance(payload, dict) else None
    if not isinstance(summary, str) or not summary.strip():
        raise page_server.EndpointError(400, "summary must be text")
    drama_id = payload.get("drama_id")
    require_drama_access(principal, drama_id)
    from applog import get_logger
    from services import scanlate_pages_service
    from engine_backends.shared import display_url
    # A failure reason can quote a link whose path holds a token: keep only what
    # display_url allows (scheme, host and a path that doesn't look like a secret).
    one_line = _URL_IN_SUMMARY.sub(lambda m: display_url(m.group(0)) or "[url]", " ".join(summary.split()))
    text = scanlate_pages_service.clean_note(one_line)[:MAX_SUMMARY_CHARS]
    get_logger().info("Extension capture (title %s%s): %s", int(drama_id) if isinstance(drama_id, int) else "?",
                      ", member" if principal is not None else "", text)
    if isinstance(drama_id, int) and not isinstance(drama_id, bool):
        try:
            if db.get_drama(drama_id):
                db.add_capture_note(drama_id, text)
        except Exception:
            # The note on the title is a nicety: the capture itself is already saved and logged.
            get_logger().warning("Could not keep the capture note for title %s", drama_id, exc_info=True)
    return {"logged": True}


_page_report_limiter = auth_service.SlidingWindowRateLimiter(10, 600)


def record_page_report(payload, principal=None) -> dict:
    """POST /report: a Quick read page the reader marked wrong, saved with the other reports
    on the PC. A device token always names a user, so every report counts against that user's
    cap, and sending is limited to 10 per 10 minutes."""
    from lib.errors import ConflictError, InvalidInputError, RateLimitedError
    from services import bug_report_service
    user_id = principal.get("user_id") if isinstance(principal, dict) else None
    reporter = f"user:{user_id}" if user_id is not None else "device"
    try:
        _page_report_limiter.hit(reporter)
        make = (bug_report_service.create_app_report
                if isinstance(payload, dict) and payload.get("kind") == "app"
                else bug_report_service.create_page_report)
        saved = make(payload, reporter=reporter)
    except InvalidInputError as e:
        raise page_server.EndpointError(400, e.message) from None
    except ConflictError as e:
        raise page_server.EndpointError(409, e.message) from None
    except RateLimitedError as e:
        raise page_server.EndpointError(429, e.message) from None
    return {"id": saved["id"]}


def _run_cancelled(run_id: str) -> bool:
    with _cancelled_lock:
        return bool(run_id) and run_id in _cancelled_runs


def _decode_images(images, allow_fetch: bool = False) -> list:
    import base64
    decoded = []
    for image in images:
        if not isinstance(image, dict):
            raise page_server.EndpointError(400, "each image must be a JSON object")
        # Checked before decoding so an oversized payload never allocates
        # the full decoded copy.
        data = image.get("data") or ""
        fetch_url = image.get("fetch_url")
        if not data and fetch_url:
            if not allow_fetch:
                # A saved send is an import, which a member needs sources.import for: the PC only
                # downloads the pictures of a no-save Quick read.
                raise page_server.EndpointError(400, "picture addresses are only read for Quick read, "
                                                     "so send the picture itself")
            # The phone sent the address instead of the picture: the PC downloads it (see _prefetch).
            decoded.append({"key": str(image.get("key") or ""),
                            "url": page_capture_checks.short_url(image.get("url") or fetch_url),
                            "content_type": "", "content": None, "fetch_url": str(fetch_url)})
            continue
        if isinstance(data, (str, bytes)) and len(data) * 3 // 4 > page_server.MAX_IMAGE_BYTES:
            raise page_server.EndpointError(413, f"image is larger than {page_server.MAX_IMAGE_BYTES // (1024 * 1024)}MB")
        try:
            content = base64.b64decode(data, validate=True)
        except Exception:
            raise page_server.EndpointError(400, "an image's data was not valid base64") from None
        decoded.append({
            "key": str(image.get("key") or ""),
            # A `data:` or `blob:` image's "URL" is the image itself,
            # which would otherwise be echoed back whole in every
            # response (a real 12-image send measured megabytes of
            # pure echo). It's only ever shown to a person, so it is
            # capped here rather than carried in full.
            "url": page_capture_checks.short_url(image.get("url")),
            "content_type": str(image.get("content_type") or ""),
            "content": content,
            "photographed": image.get("photographed") is True,
        })
    return decoded


# Quick read answers by image bytes: going back a page, or a phone sending the same chapter again,
# answers at once instead of paying for the page twice. In memory only, and small, because each
# answer carries its redrawn page (up to about 1.5 MB).
QUICK_READ_CACHE_PAGES = 20
_quick_read_cache: "OrderedDict[str, dict]" = OrderedDict()
_quick_read_cache_lock = threading.Lock()


def _glossary_version(drama_id) -> str:
    """Changes when the terms a page is translated with change (the title's glossary and the
    comic glossary), so an edited glossary is never answered from the cache."""
    from services import comic_glossary_service, settings_service
    drama = db.get_drama(int(drama_id)) if drama_id else None
    terms = db.list_run_glossary_terms(drama) if drama else []
    # The series' kept fixes are shown to the translator too, so an edit to one must miss the cache.
    series_id = drama.get("series_id") if drama else None
    fixes = db.translation_memory_stamp(series_id) if series_id else ""
    # So are the cast's names, pronouns, voice notes and reference pictures. The pictures join the
    # key only when there are some and pages are sent as pictures, so no page already paid for
    # without them is read again.
    cast = db.list_series_characters(series_id) if series_id else []
    sent = settings_service.get("scanlate_cast_pictures") and settings_service.get("scanlate_page_image")
    pictures = db.series_character_picture_versions(series_id) if series_id and sent else {}
    return quick_read_cache.make_key(sorted(terms, key=lambda t: str(t.get("term_original"))),
                                     comic_glossary_service.version(), fixes, cast,
                                     *([sorted(pictures.items())] if pictures else []))[:16]


def _quick_read_key(image: dict, job: dict) -> str | None:
    """None for a saved send: the library is that send's memory, and it must store the page."""
    if job["store"]:
        return None
    config = page_server.get_translation_config()
    # No member in the key: a page one household member read is the same answer for the next.
    # A chunk's cut edges change what is left as drawn, so the same bytes cut otherwise read otherwise.
    cut = ("cut", *image["cut_edges"]) if image.get("cut_edges") else ()
    return quick_read_cache.make_key("bytes", hashlib.sha256(image["content"]).hexdigest(),
                                     *_key_settings(job, config), *cut, *_cover_key(image, job))


def _read_key(image: dict, job: dict) -> str | None:
    """What reading and translating a page depends on, with nothing about how it is drawn (Look, width,
    colour match, sound-effect captions, DRAW_VERSION): a page read once is redrawn from this entry at
    another width or Look without paying again. None for a saved send, like the full key."""
    if job["store"]:
        return None
    from services import settings_service
    config = page_server.get_translation_config()
    cut = ("cut", *image["cut_edges"]) if image.get("cut_edges") else ()
    return quick_read_cache.READ_PREFIX + quick_read_cache.make_key(
        "read", hashlib.sha256(image["content"]).hexdigest(),
        bool(settings_service.get("scanlate_page_image")),
        config.get("ocr_backend"), config.get("detect_backend"),
        job["drama_id"], job["source_language"], job["glossary_version"], quick_read_cache.read_version(),
        config.get("engine"), config.get("model"), *_detector_key(job["source_language"]),
        *_reading_order_key(job), *cut, *_cover_key(image, job))


def _called_a_cover(image: dict, job: dict) -> bool:
    """The first page when the person confirmed it, or a page in their cover range (saved sends have none)."""
    key = image.get("key")
    return ((job.get("cover_key") is not None and key == job["cover_key"])
            or (not job["store"] and _marked_cover(key, job.get("cover_pages", ()))))


def _cover_key(image: dict, job: dict) -> tuple:
    """A page the person called a cover is cached apart: their answer is not something the page's bytes decide."""
    return ("cover",) if _called_a_cover(image, job) else ()


def _style_key(style) -> str:
    """The look settings as text. The style object has no repr of its own, so str() would put its
    memory address in the key and no styled page would ever be found again."""
    return json.dumps(vars(style) if style is not None else None, sort_keys=True)


def _key_settings(job: dict, config: dict) -> list:
    from services import settings_service
    # Sound-effect captions change the redraw, so a page cached without them must not answer once they are on.
    # The read and the redraw use these too: another detector, OCR engine or text-colour match gives another page.
    # The page picture sent with the request changes the translation.
    return [bool(settings_service.get("scanlate_sfx_gloss")), bool(settings_service.get("scanlate_page_image")),
            bool(settings_service.get("scanlate_match_text_color")),
            config.get("ocr_backend"), config.get("detect_backend"),
            job["drama_id"], job["source_language"], job["typeset"],
            _style_key(job["typeset_style"]), job["typeset_max_width"],
            job["glossary_version"], quick_read_cache.pipeline_version(),
            config.get("engine"), config.get("model")] + _detector_key(job["source_language"]) + _reading_order_key(job)


def _detector_key(language: str) -> list:
    """The detector that will read a page of this language, only when it is Koharu, so pages
    cached with the live detector are still found."""
    from services import settings_service
    return ["koharu"] if settings_service.resolve_detect_backend("auto", language) == "koharu" else []


def _reading_order_key(job: dict) -> list:
    """Marks a page read right to left because its title is typed manga, in a language that would read it
    left to right, so re-typing a title never serves the old order. Every other key stays as it was."""
    from scanlate import scanlate_tuning
    language = job["source_language"]
    return (["rtl"] if scanlate_tuning.reads_right_to_left(language, job.get("media_type"))
            and not scanlate_tuning.reads_right_to_left(language) else [])


def _quick_read_url_key(image: dict, job: dict) -> str | None:
    """The key a picture address answers to before anything is downloaded."""
    if job["store"] or not image.get("fetch_url") or image.get("fetch_cookie"):
        # A page fetched with someone's cookie may be one only they can see, so it is never
        # looked up or remembered by address; the bytes key still serves a later upload.
        return None
    return quick_read_cache.make_key("url", image["fetch_url"], image.get("fetch_origin", ""),
                                     *_key_settings(job, page_server.get_translation_config()),
                                     *_cover_key(image, job))


def _disk_cached(key: str | None) -> dict | None:
    hit = quick_read_cache.get(key)
    if hit and "alias" in hit:
        hit = quick_read_cache.get(hit["alias"])
    if not hit or "alias" in hit:
        return None
    return {**hit, "cached": True, "seconds": {}}


def _cached_quick_read(key: str | None) -> dict | None:
    if key is None:
        return None
    with _quick_read_cache_lock:
        hit = _quick_read_cache.get(key)
        if hit is None:
            return None
        _quick_read_cache.move_to_end(key)
        return {**copy.deepcopy(hit), "cached": True, "seconds": {}}


# A page whose retry still left lines untranslated is read again once, in case the gap was luck; a second
# identical outcome means the model keeps leaving those lines out, and rereading the page forever costs
# 10 to 40 s each time for the same result. The "redo" send still reads it again on demand.
_GAP_NOTE = "still had no translation after a retry"
_GAP_TRIES_KEPT = 2
_gap_tries: "OrderedDict[str, int]" = OrderedDict()
_gap_tries_lock = threading.Lock()


def _only_gap_warning(notes) -> bool:
    warnings = [n for n in notes or [] if n and n[0] == "warning"]
    return bool(warnings) and all(_GAP_NOTE in str(n[1]) for n in warnings)


def _why_not_kept(key: str, result: dict, notes=None) -> str:
    """"" when the page may be kept, else the reason, which the log line says. A page that failed or came
    back partly empty is tried again rather than repeating its failure, except that after
    _GAP_TRIES_KEPT fresh attempts ending with the same kind of gap the page is kept as it is."""
    notes = result.get("notes") if notes is None else notes
    warned = any(n and n[0] == "warning" for n in notes or [])
    if not result.get("untranslated_lines") and not warned:
        return ""
    if _only_gap_warning(notes) and _gap_tries.get(key, 0) >= _GAP_TRIES_KEPT:
        return ""
    if warned and not _only_gap_warning(notes):
        first = next(n for n in notes if n and n[0] == "warning")
        return "a warning: " + str(first[1])[:80]
    return f"{result.get('untranslated_lines')} line(s) untranslated"


def _remember_quick_read(key: str | None, result: dict) -> None:
    """Only a complete answer is kept (see _why_not_kept)."""
    if key is None:
        return
    if _only_gap_warning(result.get("notes")):
        with _gap_tries_lock:
            _gap_tries[key] = _gap_tries.get(key, 0) + 1
            _gap_tries.move_to_end(key)
            while len(_gap_tries) > 500:
                _gap_tries.popitem(last=False)
    reason = _why_not_kept(key, result)
    if reason:
        from applog import get_logger
        get_logger().info("Extension page not kept, so a reread reads it again: %s (try %d)", reason, _gap_tries.get(key, 0))
        return
    with _quick_read_cache_lock:
        _quick_read_cache[key] = copy.deepcopy(result)
        _quick_read_cache.move_to_end(key)
        while len(_quick_read_cache) > QUICK_READ_CACHE_PAGES:
            _quick_read_cache.popitem(last=False)


MAX_CLEAR_LINKS = 100


def clear_quick_read_cache(payload: dict, principal=None) -> dict:
    """Forgets the finished pages of the given chapters (chapters) and of the whole series each belongs to
    (series), so the next grab reads them again; every page when all is true, or those kept more than
    older_than_days days. A member clears only pages they were given, even ones someone else was given too.
    Saved titles in Studio are not touched."""
    def links(name: str) -> list:
        raw = payload.get(name) or []
        if not isinstance(raw, list) or len(raw) > MAX_CLEAR_LINKS or not all(
                isinstance(u, str) and 0 < len(u) <= 2048 for u in raw):
            raise page_server.EndpointError(400, f"{name} must be a list of up to {MAX_CLEAR_LINKS} links")
        return raw
    days = payload.get("older_than_days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= 3650):
        raise page_server.EndpointError(400, "older_than_days must be a whole number of days, 0 to 3650")
    scope = _cache_scope(principal)
    if payload.get("all") is True or days is not None:
        removed = quick_read_cache.clear_pages(None if payload.get("all") is True else days, reader=scope)
    else:
        removed = quick_read_cache.clear(links("chapters"), links("series"), reader=scope)
    with _quick_read_cache_lock:
        for key in removed:
            _quick_read_cache.pop(key, None)
    return {"cleared_pages": len(removed)}


def quick_read_cache_stats(payload: dict | None = None, principal=None) -> dict:
    return quick_read_cache.stats(_cache_scope(principal))


def _remember_on_disk(key: str | None, url_key: str | None, result: dict, source_url: str = "",
                      reader: str | None = None) -> None:
    """Same completeness rule as the in-memory cache; the address key only points at the bytes key,
    so the redrawn page is written once."""
    if key is None or _why_not_kept(key, result):
        return
    labels = quick_read_cache.labels_for(source_url) + ([reader] if reader else [])
    quick_read_cache.put(key, result, labels=labels)
    if url_key:
        quick_read_cache.put(url_key, {"alias": key}, labels=labels)


def _remember_read(read_key: str | None, kept_read: dict | None, result: dict, source_url: str = "",
                   reader: str | None = None, tries_key: str | None = None) -> None:
    """The read step's answer on its own, for a redraw at another Look or width. Judged by the read and
    translate notes and the untranslated lines only: a warning from the drawing (a font, a fit) says
    nothing about the read, and a page whose lettering warned would otherwise be paid for on every visit."""
    if read_key is None or kept_read is None or (
            _why_not_kept(tries_key or read_key, result, kept_read["notes"])):
        return
    kept = {key: copy.deepcopy(result[key]) for key in ("width", "height", "regions", "read_with",
                                                         "untranslated_lines", "drama_id") if key in result}
    quick_read_cache.put(read_key, {**kept, "notes": kept_read["notes"], "read_regions": kept_read["regions"]},
                         labels=quick_read_cache.labels_for(source_url) + ([reader] if reader else []))


def _relettered(image: dict, job: dict, cache_key: str | None) -> dict | None:
    """A page whose read is kept but whose finished picture is not (another Look, width or draw
    version), drawn again from the kept regions: no detector, OCR or model call. None when there is no
    read to start from. The result is remembered under the full key, so the next visit is a plain hit."""
    if job.get("redo") or cache_key is None:
        return None
    read_key = _read_key(image, job)
    entry = quick_read_cache.get(read_key)
    if not entry or "read_regions" not in entry:
        return None
    quick_read_cache.add_labels(read_key, [job.get("reader")])
    result = {key: copy.deepcopy(entry[key]) for key in ("width", "height", "regions", "read_with", "notes",
                                                          "untranslated_lines", "drama_id") if key in entry}
    result.update(page_id=None, stored=False, seconds={})
    if job["typeset"]:
        started = time.monotonic()
        try:
            picture, notes = page_server.reletter(image["content"], image["content_type"], entry["read_regions"],
                                                  job["typeset_style"], job["typeset_max_width"])
        except Exception as e:
            # The read stays; this page is simply read again, as if there were no entry.
            page_capture_checks.log_page_failure(e)
            return None
        result["notes"] = [*(result.get("notes") or []), *notes]
        if picture:
            result.update(typeset=True, typeset_image=picture)
        result["seconds"]["typeset"] = round(time.monotonic() - started, 2)
    _show_original_when_not_redrawn(result, image, job)
    _remember_quick_read(cache_key, result)
    _remember_on_disk(cache_key, _quick_read_url_key(image, job), result, job["source_url"], job.get("reader"))
    return {**result, "cached": True}


def _prefetch(decoded: list, payload: dict, job: dict, member=None) -> list:
    """Fills in the pictures the phone named by address. A picture whose answer is already cached is
    never downloaded; one that cannot be downloaded is dropped from the run and returned as
    {"key","url","reason"}, so the phone uploads just those."""
    from lib import url_guard
    referer = str(payload.get("fetch_referer") or "")
    wanted = {}
    for index, image in enumerate(decoded):
        if image["content"] is not None:
            continue
        # Part of the address key: a hotlink-protected CDN answers differently by referer.
        image["fetch_origin"] = url_guard.referer_origin(referer)
        image["fetch_cookie"] = bool(payload.get("fetch_cookie"))
        url_key = _quick_read_url_key(image, job)
        hit = None if job.get("redo") else _disk_cached(url_key)
        if hit is not None:
            quick_read_cache.add_labels(url_key, [job.get("reader")])
            image["cached_result"] = hit
        else:
            wanted[index] = image["fetch_url"]
    options = {"referer": str(payload.get("fetch_referer") or ""),
               "user_agent": str(payload.get("fetch_user_agent") or ""),
               "cookie": str(payload.get("fetch_cookie") or "")}
    fetched = quick_read_fetch.fetch_all(wanted, options, page_server.MAX_IMAGE_BYTES, member=member)
    unfetched = []
    for index, (content, reason) in fetched.items():
        image = decoded[index]
        if content is None:
            unfetched.append({"key": image["key"], "url": image["url"], "reason": reason})
            image["dropped"] = True
            continue
        image["content"] = content
        sniffed, _ = page_capture_checks.sniff_image(content)
        if sniffed is None:
            unfetched.append({"key": image["key"], "url": image["url"], "reason": quick_read_fetch.NOT_IMAGE})
            image["dropped"] = True
    decoded[:] = [image for image in decoded if not image.get("dropped")]
    return unfetched


def _log_page_time(result: dict, job: dict, started: float) -> None:
    from applog import get_logger
    seconds = result.get("seconds") or {}
    # Counts since the last page, so with pages in parallel they blur, but a step stuck on the CPU still shows.
    devices = device_use.take()
    get_logger().info("Extension page (%s%s): %.2fs in all; read %ss, translate %ss, typeset %ss; "
                      "%d regions%s", "saved" if job["store"] else "quick read",
                      ", from cache" if result.get("cached") else "", time.monotonic() - started,
                      seconds.get("read", "-"), seconds.get("translate", "-"),
                      seconds.get("typeset", "-"), len(result.get("regions") or []),
                      (f"; waited {seconds['waited']}s for the models" if seconds.get("waited") else "")
                      + _split_text(seconds)
                      + (f"; devices: {devices}" if devices else ""))


_SPLIT_KEYS = ("read_wait", "translate_wait", "extras", "reread", "reread_changed", "retry", "typeset_wait")


def _split_text(seconds: dict) -> str:
    """Where a page's time went inside each step, so stages can be ranked before speeding one up.
    read_wait and translate_wait are time queued behind other pages before a step starts, so they
    are on top of its total; typeset_wait, extras, reread and retry are parts of their step's total."""
    parts = [f"{key} {seconds[key]}" for key in _SPLIT_KEYS if key in seconds]
    return f"; split: {', '.join(parts)}" if parts else ""


def _show_original_when_not_redrawn(result: dict, image: dict, job: dict) -> None:
    """A Quick read page with nothing to redraw (no text, a cover, a failed redraw) goes back as the
    original picture. A phone that had the PC download its pictures holds no bytes of its own, so
    without this such a page was silently missing from the reader. It is set before the page is
    cached, so a cached answer carries it too."""
    if job["store"] or not job["typeset"] or result.get("typeset_image") or not image.get("content"):
        return
    try:
        import io
        picture = page_capture_checks.jpeg_data_url(io.BytesIO(image["content"]), job["typeset_max_width"])
    except Exception:
        return   # not a picture Pillow can open; the phone then keeps its own copy if it has one
    if picture:
        result["typeset_image"] = picture


# Quick read pages being read now, by cache key. A phone whose stream dropped asks again for the
# pages it did not get, and the ones still being read would otherwise be read (and paid for) twice.
_in_flight: dict[str, threading.Event] = {}
_in_flight_lock = threading.Lock()
_SHARE_CHECK_SECONDS = 1.0


def _claim_or_share(key: str, turn) -> tuple[threading.Event | None, dict | None]:
    """(claim, None): this request reads the page and must `_release_claim` it. (None, answer): a
    request that was already reading it answered. (None, None): this request stopped meanwhile."""
    stepped_aside = False
    while True:
        with _in_flight_lock:
            working = _in_flight.get(key)
            if working is None:
                claim = _in_flight[key] = threading.Event()
                return claim, None
        if not stepped_aside:
            # Only the read turn is let go: every other wait on a page is bounded, so a page waiting
            # here never holds up another request's page that it is itself waiting for.
            turn.step_aside()
            stepped_aside = True
        while not working.wait(_SHARE_CHECK_SECONDS):
            if turn.stopping():
                return None, None
        hit = _cached_quick_read(key) or _disk_cached(key)
        if hit is not None:
            # The next page's translation is given this page's lines, as if it had been read here.
            turn.keep([{**region, "skip": region.get("left_alone")} for region in hit.get("regions") or ()])
            return None, hit
        # The other request failed or got only part of the page, which is never remembered: read it here.


def _release_claim(key: str, claim: threading.Event) -> None:
    with _in_flight_lock:
        if _in_flight.get(key) is claim:
            del _in_flight[key]
    claim.set()


def _translate_one(image: dict, job: dict, turn):
    """One page of a request as (outcome, value): ("page", result), ("failed", entry),
    ("fatal", entry) when every later page would fail the same way, or ("stopped", None)."""
    started = time.monotonic()
    # Pages of one chapter arrive in several requests at once; the locks serve the earliest page first
    # so the one the reader waits on is not passed over by later ones.
    page_turns.set_priority(None if job["store"] else page_turns.page_priority(image["key"]))
    page_turns.take_waited()
    cached = image.get("cached_result")
    cache_key = None
    if cached is None:
        cache_key = _quick_read_key(image, job)
        # A redo reads the page again; the new answer then replaces the remembered one.
        cached = None if job.get("redo") else (_cached_quick_read(cache_key) or _disk_cached(cache_key))
    claim = None
    if cached is None and cache_key is not None and not job.get("redo"):
        claim, cached = _claim_or_share(cache_key, turn)
        if claim is None and cached is None:
            return "stopped", None
    try:
        if claim is not None:
            # The request that had it may have remembered its answer between our cache look and the claim.
            cached = _cached_quick_read(cache_key)
        if cached is None and not job.get("redo"):
            cached = _relettered(image, job, cache_key)
        if cached is not None:
            # The address entry too, so a member's clear does not leave it pointing at a removed page.
            quick_read_cache.add_labels(cache_key, [job.get("reader")])
            quick_read_cache.add_labels(_quick_read_url_key(image, job), [job.get("reader")])
            _log_page_time(cached, job, started)
            return "page", {**cached, "key": image["key"], "url": image["url"],
                            **({"merged_keys": image["merged_keys"]} if image.get("merged_keys") else {})}
        return _translate_fresh(image, job, turn, cache_key, started)
    finally:
        if claim is not None and cache_key is not None:
            _release_claim(cache_key, claim)


def _translate_fresh(image: dict, job: dict, turn, cache_key: str | None, started: float):
    # An earlier page on this thread that failed after its read step left its regions behind.
    quick_read_keep.take()
    try:
        if job["flat_pages"].undrawn(image):
            raise page_server.EndpointError(422, "the page was blank (the reader had not drawn it yet)")
        try:
            # Before each page, not only per request: one send can hold a whole chapter, and
            # the PC's own extension has no check in front of it.
            refuse_over_cap()
        except page_server.EndpointError as e:
            return "fatal", {"key": image["key"], "url": image["url"], "error": e.message}
        result = page_server.translate_image(
            image["content"], image["content_type"], drama_id=job["drama_id"],
            source_url=job["source_url"], source_language=job["source_language"], store=job["store"],
            member=job["member"], typeset=job["typeset"] and not job["store"],
            typeset_style=job["typeset_style"], turn=turn, typeset_max_width=job["typeset_max_width"],
            cover=image["key"] == "p0" and not job["store"], cut_edges=image.get("cut_edges") or (),
            cover_confirmed=_called_a_cover(image, job), name_memory=_name_memory(job))
        # Never part of an answer: the phone, the memory cache and the full-key entry get the trimmed regions.
        kept_read = result.pop("_kept_read", None)
        # Read by the older reader while Hayai's weights download: shown now, but not kept as the new reader's read.
        interim = result.pop("_interim_reader", False)
        if interim:
            # On the job too: a tall pair joins its two parts afterwards and would cache the joined pages.
            cache_key, kept_read, job["interim_reader"] = None, None, True
    except page_turns.Stopped:
        return "stopped", None
    except page_server.EndpointError as e:
        if job["single"] and e.status in (404, 413, 415):
            raise
        return "failed", {"key": image["key"], "url": image["url"], "error": e.message}
    except Exception as e:
        # The raw text can carry the OS user name or library path
        # and the extension shows it on the page being read, so
        # only a fixed message leaves; the detail stays in the log.
        page_capture_checks.log_page_failure(e)
        entry = {"key": image["key"], "url": image["url"], "error": page_capture_checks.page_failure_message(e)}
        # Every remaining page would fail the same way and each would leave a stored, empty page behind.
        return ("fatal" if page_capture_checks.is_request_fatal(e) else "failed"), entry
    if job["typeset"] and job["store"]:
        typeset_started = time.monotonic()
        _typeset_stored_page(result, job["drama_id"], member=job["member"])
        result.setdefault("seconds", {})["typeset"] = round(time.monotonic() - typeset_started, 2)
    _record_run_notes(result)
    result.setdefault("seconds", {}).update(waited=round(page_turns.take_waited(), 2),
                                            total=round(time.monotonic() - started, 2))
    _show_original_when_not_redrawn(result, image, job)
    if not job["store"] and not interim and quick_read_keep.enabled():
        quick_read_keep.save(cache_key or image["key"], image["content"], image["content_type"],
                             quick_read_keep.take(), result)
    _remember_quick_read(cache_key, result)
    _remember_on_disk(cache_key, _quick_read_url_key(image, job), result, job["source_url"], job.get("reader"))
    _remember_read(_read_key(image, job) if cache_key is not None else None, kept_read, result, job["source_url"],
                   job.get("reader"), tries_key=cache_key)
    _log_page_time(result, job, started)
    result["key"] = image["key"]
    result["url"] = image["url"]
    if image.get("merged_keys"):
        result["merged_keys"] = image["merged_keys"]
    return "page", result


# Two pages at a time: the model call is most of a page's time, so the next page is read (and the
# last one lettered) while one translates. Pages still read and translate in page order
# (page_turns.PageOrder), so a third worker would only wait behind the same turns.
PAGES_AT_ONCE = 2
# Quick read translates pages without waiting for the page before (nothing is saved, so speed
# wins over the tighter story link), so more pages can be at the model at once. Reading still
# takes turns, so this adds model calls in flight, not GPU work. Past 6 the redraw (LaMa on the
# GPU, one page at a time) becomes the limit. engine_backends.llm_tasks lets a hosted engine take
# this many calls at once; a local Ollama model takes 4 and the rest wait their turn.
QUICK_READ_PAGES_AT_ONCE = 6
# Chinese reads start a second torch+CUDA process for the text reader, and six pages at once took the
# server's main process 2.7 GB above its steady size in the first batch (a 55-page chapter stopped at
# 2.46 GB free); two at once kept the lowest free RAM at 5.4 GB and took no longer in the same chapter. Korean never
# went under 6.7 GB free and Japanese has no measurement, so both keep the wider pool.
QUICK_READ_ZH_PAGES_AT_ONCE = 2


def _pages_at_once(job: dict) -> int:
    """How many pages one request works on together. A language nobody named is read as Chinese until
    a page proves otherwise (page_server._page_source_language), so it gets the Chinese pool too."""
    if job["store"]:
        return PAGES_AT_ONCE
    drama = db.get_drama(int(job["drama_id"])) if job["drama_id"] else None
    language = page_server._page_source_language(drama, job["source_language"], job["source_url"])
    return QUICK_READ_ZH_PAGES_AT_ONCE if language == "zh" else QUICK_READ_PAGES_AT_ONCE


def _read_pair_of(upper: dict, lower: dict, job: dict, turns: tuple, first_done) -> list:
    """The two pages of a tall pair as `_translate_one` answers them, read as two parts (see quick_read_pairs)."""
    # A cover is left alone, and with no redraw asked for a pair has nothing to put back.
    allowed = job["typeset"] and not any(_called_a_cover(i, job) or i["key"] == "p0" for i in (upper, lower))

    def saved(image):
        key = _quick_read_key(image, job)
        return _cached_quick_read(key) or _disk_cached(key)

    def remember(image, result):
        if job.get("interim_reader"):
            return
        key = _quick_read_key(image, job)
        _remember_quick_read(key, result)
        _remember_on_disk(key, _quick_read_url_key(image, job), result, job["source_url"], job.get("reader"))
    return quick_read_pairs.read_pair(upper, lower, job, turns, lambda image, turn: _translate_one(image, job, turn),
                                      saved, remember, first_done, allowed=allowed)


def _read_seam_window(job: dict):
    """`read_window(png bytes)` for quick_read_seams: the window read and lettered like a picture of this run."""
    def read(content: bytes):
        order = page_turns.PageOrder(1, lambda: _run_cancelled(job["run_id"]), ordered_translation=False)
        try:
            result = page_server.translate_image(
                content, "image/png", drama_id=job["drama_id"], source_url=job["source_url"],
                source_language=job["source_language"], store=False, member=job["member"], typeset=job["typeset"],
                typeset_style=job["typeset_style"], turn=order.turn(0), typeset_max_width=job["typeset_max_width"],
                cover=False, cut_edges=(), cover_confirmed=False, name_memory=_name_memory(job))
        finally:
            order.finish(0)
        result.pop("_kept_read", None)
        # The window joined pages that the older reader read while Hayai's weights download: as for any page,
        # the run keeps none of it as the new reader's read.
        if result.pop("_interim_reader", False):
            job["interim_reader"] = True
        return result
    return read


def _translate_all(decoded: list, job: dict, on_page=None) -> list:
    """Each image's (outcome, value), in the images' order. `on_page(result)` is called as each
    page finishes, from a worker thread, one call at a time."""
    halted = threading.Event()
    order = page_turns.PageOrder(len(decoded), lambda: halted.is_set() or _run_cancelled(job["run_id"]),
                                 ordered_translation=job["store"])
    outcomes: list[tuple[str, dict | None]] = [("stopped", None)] * len(decoded)
    report_lock = threading.Lock()
    seam_token = object()
    quick_read_seams.expect(job["run_id"], decoded)

    def work(first):
        count = quick_read_pairs.unit_ends(decoded, first)
        indices = range(first, first + count)
        try:
            if count == 2:
                found = _read_pair_of(decoded[first], decoded[first + 1], job,
                                      (order.turn(first), order.turn(first + 1)), lambda: order.finish(first))
            else:
                found = [_translate_one(decoded[first], job, order.turn(first))]
            for index, outcome in zip(indices, found):
                outcomes[index] = outcome
                if outcome[0] == "fatal":
                    halted.set()
                elif outcome[0] == "page" and on_page is not None:
                    report = on_page

                    def emit(page):
                        with report_lock, contextlib.suppress(Exception):
                            # A listener that has gone (the extension closed the connection) must not stop
                            # the run: the app keeps working on a dropped batch, as it always has.
                            report(page)
                    if job["store"] or job.get("redo"):
                        emit(outcome[1])
                    else:
                        # A picture with text on a cut edge waits for its neighbour, so one balloon is never half English.
                        quick_read_seams.submit(job["run_id"], decoded[index], outcome[1], emit, seam_token,
                                                _read_seam_window(job))
        finally:
            for index in indices:
                order.finish(index)
            page_turns.set_priority(None)   # a reused request thread must not keep this page's place
            for index in indices:
                outcome = outcomes[index]
                quick_read_runs.page_finished(job["run_id"], cached=bool(outcome[1] and outcome[1].get("cached")),
                                              seconds=(outcome[1] or {}).get("seconds"))

    if len(decoded) == 1:
        work(0)
        quick_read_seams.wait(seam_token)
        return outcomes
    waiting = queue.SimpleQueue()
    index = 0
    while index < len(decoded):
        waiting.put(index)
        index += quick_read_pairs.unit_ends(decoded, index)
    errors = []

    def worker():
        while True:
            try:
                index = waiting.get_nowait()
            except queue.Empty:
                return
            try:
                work(index)
            except BaseException as e:   # re-raised below, on the request's own thread
                errors.append(e)

    # Daemon threads, like the bridge's own handler threads: the app's shutdown never waits
    # for a page still being worked on. Each runs in a copy of the request's context, which
    # carries the household member the pages are for (their key, spend and monthly limit); a
    # new thread would otherwise start with an empty one and bill the owner.
    workers = [threading.Thread(target=contextvars.copy_context().run, args=(worker,), daemon=True,
                                name="bridge-page")
               for _ in range(min(_pages_at_once(job), len(decoded)))]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()
    quick_read_seams.wait(seam_token)
    if errors:
        raise errors[0]
    return outcomes


# Sent with the 422 for a batch the page filter rejected whole; the phone keys on it (GrabActivity).
NO_PAGES_CODE = "no_comic_pages"


def _comic_language(raw) -> str:
    """The page language the sender named, when it is one comic reading handles; else "" so the
    title, the source or the page's own text decides (services/page_server)."""
    language = str(raw or "").strip().lower()
    return language if language in ("zh", "ja", "ko") else ""


def run_images(payload, images, principal=None, on_page=None) -> dict:
    """principal None is the PC's own token (the local owner); a device
    token passes its member, who may only send into a title they can edit.
    `on_page(result)` hears each page as soon as it is done; the answer
    still lists every page, in the order they were sent."""
    drama_id = payload.get("drama_id")
    store = bool(payload.get("store", True))
    from services import settings_service
    typeset_style = _typeset_style(payload.get("typeset_style"))
    require_drama_access(principal, drama_id)
    source_url = str(payload.get("source_url") or "")
    decoded = _decode_images(images, allow_fetch=not store)
    job = {"drama_id": drama_id, "source_url": source_url, "store": store,
           "source_language": _comic_language(payload.get("source_language")),
           # The phone's save sends no flag and wants the drawn page; only the extension, whose
           # "Clean and typeset" is off by default because it costs seconds, sends an explicit false.
           "typeset": payload.get("typeset") is True or (store and payload.get("typeset") is not False),
           "typeset_style": typeset_style,
           "typeset_max_width": _typeset_max_width(payload.get("typeset_max_width")),
           "cover_pages": cover_page_numbers(settings_service.get("quick_read_cover_pages")),
           "glossary_version": _glossary_version(drama_id),
           "media_type": (db.get_drama(int(drama_id)) or {}).get("media_type") if drama_id else None,
           "member": principal is not None, "reader": _reader(principal), "single": False,
           "run_id": _run_id(payload),
           "redo": payload.get("redo") is True and not store,
           # Keyed by the first image sent: the extension names pages by hash, the phone p0, p1...
           "cover_key": (decoded[0]["key"] if decoded and payload.get("first_page_is_cover") is True else None)}
    unfetched = _prefetch(decoded, payload, job, member=_user_id(principal)) if any(i["content"] is None for i in decoded) else []

    # Let the existing page-image filter decide what is a real page,
    # but only when there is a set worth clustering: filtering a
    # deliberate single "translate this one" send would just refuse
    # the very image the person picked. A picture answered from the cache was accepted when it
    # was first read and has no bytes to measure, so it passes through.
    skipped = []
    if len(decoded) > 1 and payload.get("filter_pages", True):
        measurable = [i for i in decoded if i["content"] is not None]
        kept, rejected = page_capture_checks.select_page_images(measurable, source_url)
        skipped = [{"key": image["key"], "url": image["url"], "reason": reason}
                   for image, reason in rejected]
        kept_ids = {id(i) for i in kept}
        decoded = [i for i in decoded if i["content"] is None or id(i) in kept_ids]
        if not decoded and not unfetched:
            # The code tells this apart from an older Baihe's refusal of picture addresses, which turns
            # PC download off on the phone for the rest of the chapter.
            raise page_server.EndpointError(422, "none of those images look like comic pages", code=NO_PAGES_CODE)
    # Only a Quick read: a saved send already reuses a stored page with the same bytes, and a
    # Redo asks for the same picture again on purpose.
    if not store and not job["redo"]:
        decoded, repeats = _drop_repeats_in_run(decoded, job["run_id"])
        skipped += [{"key": image["key"], "url": image["url"], "reason": "same picture as an earlier page of this read"}
                    for image in repeats]
    # Not in a Quick read: nothing is kept, the read ignores the stamp, and a removal that lands on
    # soft art leaves a grey patch that looks worse than the faint stamp (seen on a real chapter).
    if store and payload.get("remove_watermark") is not False and job["source_language"] != "ja":
        _without_site_stamp(decoded, job["run_id"])
    # Joined last, after the filters judged each slice on its own: a chunk is one picture to read,
    # and a seam bubble is whole in it. The phone opts in; an older one never sends the field.
    if not store and not job["redo"] and payload.get("stitch") is True and len(decoded) > 1:
        # Only the languages whose sites cut strips: a Japanese or unnamed-language run may be separate manga pages with black bleed, and joining two would read them as one.
        decoded = quick_read_stitch.stitch(decoded, page_server.MAX_IMAGE_BYTES,
                                           dark_seams=job["source_language"] in ("zh", "ko"))
    job["single"] = len(decoded) == 1
    # A saved page is kept for good, so a saved send refuses every flat page as before.
    job["flat_pages"] = page_capture_checks.FlatPages(decoded, keep_plain=not store)
    if not store:
        _heard_from(job["run_id"])
        quick_read_runs.begin(job["run_id"], _user_id(principal), source_url, len(decoded), mark_cancelled,
                              device=(principal or {}).get("device_token_id"))
    # One bad page must not discard the rest of a chapter: each failure
    # is named so the person sees a mismatch instead of a short count.
    results, failed, stopped = [], [], ""
    # The page workers are made inside the meter, so they copy it and every paid call of the run lands on it.
    with (paid_calls.metering(quick_read_runs.meter(job["run_id"])) if not store else contextlib.nullcontext()):
        outcomes = _translate_all(decoded, job, on_page) if decoded else []
    _release_unread(decoded, outcomes, job["run_id"])
    for outcome, value in outcomes:
        if outcome == "page":
            results.append(value)
        elif outcome in ("failed", "fatal"):
            failed.append(value)
            if outcome == "fatal":
                stopped = value["error"]
        elif not stopped:
            stopped = quick_read_runs.dropped_reason(job["run_id"]) or "cancelled by the extension"
    if store:
        _record_chapter(drama_id, results, source_url, job["run_id"], payload.get("page_titles"))
    return {"pages": results, "skipped": skipped, "failed": failed,
            "received": len(images),
            **({"unfetched": unfetched} if unfetched else {}),
            "stored": sum(1 for r in results if r.get("stored")),
            "already_stored": sum(1 for r in results if r.get("already_stored")),
            **({"stopped": stopped} if stopped else {})}


STREAM_CONTENT_TYPE = "application/x-ndjson"


def streamed_lines(payload, images, write, principal=None) -> None:
    """run_images for a request that asked for `stream`: `write` gets {"page": result} as each
    page finishes, then {"done": the answer without its pages}, which the extension already has."""
    answer = run_images(payload, images, principal=principal, on_page=lambda page: write({"page": page}))
    write({"done": {key: value for key, value in answer.items() if key != "pages"}})


# Plain refusals (no profile set, bad link, title limit, Live already running) are for the person to read.
_START_STATUS = ((InvalidInputError, 422), (NotFoundError, 404), (ConflictError, 409),
                 (DependencyUnavailableError, 503), (UnsupportedOperationError, 400),
                 (RateLimitedError, 429))


def _start_refusal(error: ServiceError) -> page_server.EndpointError:
    status = next((code for cls, code in _START_STATUS if isinstance(error, cls)), 500)
    return page_server.EndpointError(status, redact_secrets(error.message))


def _link(payload: dict) -> str:
    url = payload.get("url")
    if not isinstance(url, str) or not url.strip():
        raise page_server.EndpointError(400, "url is required")
    return url.strip()


def send_video(payload: dict, principal, holds_paid: bool) -> dict:
    """/video: Quick video translate on a page's link, fetched without the saved logins as from any device."""
    from services import quick_video_service
    url = _link(payload)
    try:
        started = quick_video_service.start(principal, url, None, False, holds_paid=holds_paid, at_pc=False,
                                              lend_login=False)
    except ForbiddenError:
        raise
    except ServiceError as e:
        raise _start_refusal(e) from None
    return {"drama_id": started["drama_id"]}


def live_choices(payload: dict) -> dict:
    """/live's options from the PC's own defaults: the form's language default Whisper model and chunking."""
    from services import live_service
    url = _link(payload)
    options = live_service.form_options()
    language = payload.get("source_language") or options["defaults"]["source_language"]
    if not isinstance(language, str):
        raise page_server.EndpointError(422, "source_language must be a language code")
    chunk = live_service.LANGUAGE_CHUNK_DEFAULTS.get(language, {})
    return {"url": url, "source_language": language,
            "whisper_size": options["language_whisper_defaults"].get(language) or options["defaults"]["whisper_size"],
            "segment_seconds": chunk.get("segment_seconds", options["defaults"]["segment_seconds"]),
            "overlap_seconds": chunk.get("overlap_seconds", options["defaults"]["overlap_seconds"])}


def start_live(choices: dict, engine, model, principal) -> dict:
    """Starts Live with live_choices on the engine the caller may use: no delayed player and no saved logins."""
    from services import live_service, model_readiness_service
    try:
        model_readiness_service.require_ready(False, model_readiness_service.for_whisper_size, choices["whisper_size"])
        started = live_service.start_session(
            choices["url"], source_language=choices["source_language"], whisper_size=choices["whisper_size"],
            segment_seconds=choices["segment_seconds"], overlap_seconds=choices["overlap_seconds"],
            engine=engine, model=model, use_gpu=live_service.gpu_available(),
            use_saved_cookies=False, principal=principal)
    except ForbiddenError:
        raise
    except ServiceError as e:
        raise _start_refusal(e) from None
    return {"session_id": started["session_id"], "joined": bool(started.get("joined"))}

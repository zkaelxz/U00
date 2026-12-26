"""
services/media_upload_service.py -- upload an audio/video file into a
drama's folder: the file is saved as `source<ext>` in the drama folder; a video also gets its audio
track extracted to `audio.flac` and both filenames recorded, an audio file
records `audio_filename` and clears `source_video_filename` (`-2`, `-3`... is
added while the old file is still there).

A drama that already has audio or a source video needs
`confirm_replace_audio` (422 with details.reason "confirm_replace_audio"
otherwise, the same rule as url_media_service). An existing file is never
overwritten: new media goes to a free `<stem>[-n]<ext>` name, one DB write
switches the drama to it (the commit point), and only then are the files the
drama no longer names moved to `kept_media/replaced-<UTC time><ext>` (a file
that can't be moved, e.g. open in a player on Windows, stays where it is,
unreferenced). A video is staged under a hidden `.upload_*` name and only put
in place after its audio was extracted; if extraction or saving fails or is
cancelled, the upload is kept as `kept_media/failed-upload-<UTC time><ext>`
and the drama is left as it was. A staged upload a crash left behind, and a
`source[-n]<ext>` / `audio[-n].flac` (or `.wav`, from before audio was stored as FLAC) the drama does not name (a crash between
placing files and the DB write, a failed rollback, an old file that was in
use), is moved there at the drama's next upload or at startup once it is
a few minutes old (recover_stale_uploads); until then the media status
counts it as kept.
Nothing in kept_media/ is referenced by the database, and the app never
deletes it on its own: it goes only when the user clears it in Storage or
deletes the title. "Remove audio/video" leaves it. Backups with media and
imports carry it with the rest of the drama folder; the media status reports
its file count and size.

A video's audio extraction (ffmpeg) runs in background job
`extract_audio_<drama_id>`, not in the request. The job owns the whole
step (extraction, then the field-scoped DB write) and, for
upload-and-transcribe, starts the transcribe run and follows it, so the
client still polls one job id. Cancel kills the ffmpeg process tree.

The client's filename is never used for storage or returned: only its
extension is read, and only if it is on the whitelist. The body is streamed
to a temp file in the drama folder (capped by `upload_limit_bytes`: the PC limit, or the smaller member limit). Every new
file is fsynced before it is put in place and recorded. No path is ever
returned.

No FastAPI import: takes a binary file-like object.
"""
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time

import audio_extract
import background_jobs
from jobs import job_launch
import db
import media_inspect
import storage
from lib.safe_paths import plain_file_in
import video_export
from lib import settings_schema
from services import cover_art_service, drama_service, media_fingerprint_service, ownership_service, settings_service, site_captions_service
from lib.errors import ConflictError, InvalidInputError

AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".flac", ".ogg")
VIDEO_EXTENSIONS = (".mp4", ".mkv", ".mov", ".webm")
_CHUNK = 1024 * 1024
_MB = 1024 * 1024
# Free space kept back after an upload, so a fill-to-the-brim upload doesn't
# leave the library's database unable to write.
_DISK_MARGIN_BYTES = 256 * _MB
UPLOAD_LIMIT_HINT = "Change it in Settings > Advanced > Uploads."
_NO_DISK_ROOM = ("There is not enough free disk space for this upload. Free up space on the "
                 "Baihe PC or upload a smaller file.")
# The content modes with an audio pipeline (source_service's
# `has_audio_pipeline`); keep in sync by hand.
UPLOAD_CONTENT_MODES = ("audio_drama", "streamer_vod")
NO_UPLOAD_MODE = ("This title has no audio to upload (it is set to work from a novel). "
                   "Change what you are working from to Audio drama or Streamer/VOD first.")
_BAD_TYPE = "Unsupported file type. Upload an audio or video file."
_NOT_AUDIO = ("That file isn't audio Baihe can read, though its name says it is. Nothing was "
              "changed. Upload the audio file itself.")
_KEPT_VIDEO = "The uploaded video was kept in this title's folder; the title's audio is unchanged."
SOUND_UNREADABLE = "Could not read audio from that video file."
_EXTRACT_FAILED = f"{SOUND_UNREADABLE} {_KEPT_VIDEO}"
FFMPEG_MISSING = "ffmpeg is not installed or not on PATH."
_SAVE_FAILED = ("Could not put the upload in place as this title's media. The uploaded file was "
                "kept in this title's folder and is counted with the old copies; the title's "
                "audio and video are unchanged.")
_CONFIRM_REPLACE = "This title already has audio. Confirm replacing it first."
KEPT_DIRNAME = "kept_media"
_MEDIA_FIELDS = ("audio_filename", "source_video_filename")
# A new title has no transcript_mode (it reads as have_transcript), which
# needs pasted text; a title that was reading burned-in subtitles has none,
# so it moves to the one audio mode that works without it.
AUDIO_TRANSCRIPT_MODE = "whisper"
# The in-place names install_media gives new media; one the drama doesn't
# name is a leftover (see recover_stale_uploads).
_IN_PLACE_RE = re.compile(r"(?:source(?:-\d+)?(?:%s)|audio(?:-\d+)?\.(?:wav|flac))\Z" % "|".join(
    re.escape(e) for e in AUDIO_EXTENSIONS + VIDEO_EXTENSIONS))
EXTRACT_JOB_PREFIX = "extract_audio_"
# Wall-clock cap on one ffmpeg extraction, so a stuck ffmpeg can't leave the
# job "running" forever; cancel kills it sooner. The same cap as the pipeline's
# own extraction, so a long video that one accepts isn't refused here.
EXTRACT_TIMEOUT_SECONDS = audio_extract.EXTRACT_AUDIO_TIMEOUT_SECONDS
_FOLLOW_POLL_SECONDS = 0.5
# The follow-up transcription's own watchdog is per worker; this bounds the
# wait for a run that never ends (a hung queue slot). The floor covers short
# media, where model loading dominates; the multiple covers slow CPU runs.
_FOLLOW_FLOOR_SECONDS = 2 * 60 * 60
_FOLLOW_PER_MEDIA_SECOND = 5
FOLLOW_TIMEOUT_MESSAGE = "Transcription took much longer than expected and was stopped."


def follow_deadline_seconds(media_seconds) -> float:
    return max(_FOLLOW_FLOOR_SECONDS, _FOLLOW_PER_MEDIA_SECOND * float(media_seconds or 0.0))
# An unnamed in-place file younger than this may be one another Baihe process
# has just put in place and not yet recorded (the upload claim is per
# process), so recovery leaves it for a later pass.
UNNAMED_MIN_AGE_SECONDS = 10 * 60
_BUSY = "A job is running for this title. Wait for it to finish or cancel it."
REPLACING_LIBRARY = "The library is being restored or reset. Upload the file again when that finishes."
# Per-drama upload claim: held from the running-job check until the
# file is in place and any extraction job is registered, so a concurrent
# upload is refused before it touches `source<ext>`. In-process only;
# another process is covered by job_running_for_drama's job_records check.
claims_lock = threading.Lock()
claimed = set()


def upload_in_progress(drama_id: int) -> bool:
    with claims_lock:
        return drama_id in claimed


@contextlib.contextmanager
def upload_claim(drama_id: int, busy_message: str):
    """Takes the per-drama upload claim, refusing with busy_message while an
    upload into the title's folder holds it."""
    with claims_lock:
        if drama_id in claimed:
            raise ConflictError(busy_message)
        claimed.add(drama_id)
    try:
        yield
    finally:
        with claims_lock:
            claimed.discard(drama_id)


# The duplicate check reads media_hash from the database, which install_media only
# writes after the file is in place (for a video, after extraction). Two titles
# receiving the same file at once would both pass the check, so the hash is held here
# until it is recorded or the upload fails.
_hashes_in_flight: dict = {}


def _claim_hash(media_hash, drama_id, principal=None) -> None:
    with claims_lock:
        holder = _hashes_in_flight.get(media_hash)
        # Naming a title the caller can't see would confirm it exists, as refuse_duplicate avoids;
        # such an upload goes ahead unclaimed and is checked against stored hashes like before.
        if holder is not None and holder != drama_id and not ownership_service.can_see_drama(principal, holder):
            return
        if holder is not None and holder != drama_id:
            raise ConflictError("That exact file is being uploaded into another title right now. "
                                "Wait for that upload to finish.",
                                details={"reason": "duplicate_media_in_progress"})
        _hashes_in_flight[media_hash] = drama_id


def _release_hash(media_hash, drama_id) -> None:
    with claims_lock:
        if _hashes_in_flight.get(media_hash) == drama_id:
            del _hashes_in_flight[media_hash]


@contextlib.contextmanager
def folder_write(drama_id: int):
    """The upload claim for any other upload into the title's folder (novel
    text, EPUB, chapter images): a delete holds the same claim, so once it is
    taken the title is checked again, and a write never recreates the folder
    of a title deleted after its first check."""
    with upload_claim(drama_id, "Another upload is in progress for this title."):
        ownership_service.require_drama(drama_id)
        yield


def _env_limit_mb():
    """BAIHE_MAX_UPLOAD_MB as a positive finite number, else None. A zero,
    negative or unparseable value is ignored rather than read as a 0-byte
    limit, which would silently block every upload."""
    try:
        mb = float(os.environ.get("BAIHE_MAX_UPLOAD_MB", ""))
    except ValueError:
        return None
    if not (math.isfinite(mb) and mb > 0):
        return None
    # 1e303 is finite, but int(mb * _MB) would overflow to inf.
    return min(mb, settings_schema.UPLOAD_MB_MAX)


def upload_limit_from_env() -> bool:
    return _env_limit_mb() is not None


def max_upload_bytes() -> int:
    """The environment variable wins over the saved setting so an owner who
    pinned a limit there isn't overridden from the UI. An upload from away
    from the PC (an admin, media.upload, or a member with media.upload_member, whose
    limit is further capped by upload_limit_bytes) is held to it before its body is
    read (api.auth.EarlyAuthGate)."""
    mb = _env_limit_mb()
    if mb is None:
        stored = settings_service.get("max_upload_mb")
        mb = stored if isinstance(stored, (int, float)) else settings_schema.UPLOAD_MB_DEFAULT
    return int(mb * _MB)


def member_upload_bytes() -> int:
    stored = settings_service.get("member_upload_mb")
    mb = stored if isinstance(stored, (int, float)) else settings_schema.MEMBER_UPLOAD_MB_DEFAULT
    return int(mb * _MB)


def upload_limit_bytes(principal=None) -> int:
    """The size limit for this caller. An admin, the PC owner and a job with
    no request (no principal) get the PC's upload limit; a member gets the
    smaller member limit, never more than the PC's own, because a phone's
    connection is the slow, shared link the member limit exists for."""
    limit = max_upload_bytes()
    if principal is None or principal.get("is_admin"):
        return limit
    return min(limit, member_upload_bytes())


def too_large_message(limit: int, member: bool = False) -> str:
    if member:
        return (f"That file is larger than the {limit // _MB} MB limit for uploads from members. "
                "Send a shorter or smaller file, or ask the person who runs this PC.")
    return f"That file is larger than the {limit // _MB} MB upload limit. {UPLOAD_LIMIT_HINT}"


def is_member_caller(principal) -> bool:
    return principal is not None and not principal.get("is_admin")


def _check_disk_room(folder, fileobj):
    """Refuses before copying when the drive can't hold the upload. Skipped
    when the size or free space can't be read, so an odd file object or a
    drive that doesn't report free space never blocks an upload."""
    try:
        here = fileobj.tell()
        size = fileobj.seek(0, os.SEEK_END) - here
        fileobj.seek(here)
    except (AttributeError, OSError, ValueError):
        return
    check_room_for(folder, size)


def _has_room(folder, size=0) -> bool:
    try:
        return shutil.disk_usage(folder).free >= size + _DISK_MARGIN_BYTES
    except OSError:
        return True


def check_room_for(folder, size):
    """Same refusal for a size known up front (a Content-Length)."""
    if not _has_room(folder, size):
        raise InvalidInputError(_NO_DISK_ROOM, details={"reason": "no_disk_room"})


def _safe_extension(client_filename) -> str:
    """Only the extension of the last path component, lowercased, and only
    if whitelisted; everything else in the client's name is discarded."""
    name = str(client_filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if any(ord(c) < 32 or ord(c) == 127 for c in name):  # includes NUL
        raise InvalidInputError(_BAD_TYPE)
    ext = os.path.splitext(name)[1].lower()
    if ext not in AUDIO_EXTENSIONS + VIDEO_EXTENSIONS:
        raise InvalidInputError(_BAD_TYPE)
    return ext


def _file_exists(folder: str, name) -> bool:
    path = plain_file_in(folder, name)
    return bool(path and os.path.exists(path))


def has_media(drama, drama_id) -> bool:
    ddir = db.drama_dir(drama_id)
    return any(_file_exists(ddir, name)
               for name in (drama.get("audio_filename"), drama.get("source_video_filename")))


def _fsync_file(path):
    # Before the DB names the file, so a power cut can't leave it pointing at
    # a file whose data never reached the disk. r+b: Windows fsync needs a
    # writable handle. Best effort, like _fsync_dir.
    with contextlib.suppress(OSError):
        with open(path, "r+b") as f:
            os.fsync(f.fileno())


def _fsync_dir(path):
    # Best effort: a folder that refuses fsync must not fail an upload whose
    # renames already happened.
    with contextlib.suppress(OSError):
        db.fsync_dir(path)


def _kept_dir(ddir) -> str:
    """kept_media/ in ddir, created on demand. A link or junction there could
    send kept originals (or their hard links) outside the title's folder, so
    anything but a plain folder directly inside ddir is refused."""
    kept = os.path.join(ddir, KEPT_DIRNAME)
    if os.path.islink(kept) or getattr(os.path, "isjunction", lambda _p: False)(kept):
        raise OSError("kept_media is a link")
    os.makedirs(kept, exist_ok=True)
    if os.path.dirname(os.path.realpath(kept)) != os.path.realpath(ddir):
        raise OSError("kept_media is outside the title's folder")
    return kept


def _kept_names(ddir, label, ext):
    kept = _kept_dir(ddir)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    return (os.path.join(kept, f"{label}-{stamp}{'' if n == 1 else f'-{n}'}{ext}")
            for n in range(1, 1000))


def _in_place_names(ddir, stem, ext):
    return (os.path.join(ddir, f"{stem}{'' if n == 1 else f'-{n}'}{ext}") for n in range(1, 1000))


def _move_no_clobber(src, candidates) -> str:
    """Moves src to the first free path in `candidates` and returns it; never
    replaces an existing file. A hard link plus unlink fails with
    FileExistsError on a taken name on every OS, where a POSIX rename would
    silently overwrite; the rename fallback (no hard links on this
    filesystem, or src is a symlink, which is moved itself, never followed)
    re-checks the name first and only races this process, which holds the
    drama's job. If src can't be unlinked (Windows: it is open) the new name
    is removed again so the file never has two names."""
    for dst in candidates:
        if os.path.lexists(dst):
            continue
        if not os.path.islink(src):
            try:
                os.link(src, dst)
            except FileExistsError:
                continue
            except OSError:
                pass
            else:
                try:
                    os.unlink(src)
                except OSError:
                    with contextlib.suppress(OSError):
                        os.unlink(dst)
                    raise
                return dst
        if os.path.lexists(dst):
            continue
        try:
            os.rename(src, dst)
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # `library/dramas` can be a link to another drive, and a download starts on the library's own.
            storage.move_into_place(src, dst)
        return dst
    raise OSError("no free file name")


# Which link the title's current media files were downloaded from, and each
# file's size and modified time then. The title's own source link can't say
# this: it is recorded once and stays when the owner later uploads a file.
ORIGIN_NAME = ".media_origin.json"


def _link_key(link: str) -> str:
    """What the record stores for a link: a share link can carry a token,
    and the folder is copied into backups and exports."""
    return hashlib.sha256(link.encode("utf-8", "surrogatepass")).hexdigest()


def _file_mark(path):
    st = os.lstat(path)
    return [st.st_size, st.st_mtime_ns]


def _record_origin(ddir, link, names) -> None:
    """Writes the record for media just installed from `link`, or removes it
    when the media came from anywhere else. Best effort: with no record,
    replaced files are kept, which is the safe side."""
    path = os.path.join(ddir, ORIGIN_NAME)
    with contextlib.suppress(OSError, ValueError):
        if not link:
            if os.path.lexists(path):
                os.remove(path)
            return
        record = {"link": _link_key(link), "files": {n: _file_mark(os.path.join(ddir, n)) for n in names}}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(record, fh)
        os.replace(tmp, path)


def _downloaded_from(ddir, link) -> dict:
    """{file name: [size, mtime_ns]} of the files recorded as downloaded from
    exactly `link`; empty when there is no record, it is unreadable or it
    names another link."""
    try:
        with open(os.path.join(ddir, ORIGIN_NAME), encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        return {}
    files = record.get("files") if isinstance(record, dict) else None
    if not isinstance(files, dict) or record.get("link") != _link_key(link):
        return {}
    return {n: m for n, m in files.items() if isinstance(n, str) and isinstance(m, list)}


def downloaded_whole_from(drama_id, link) -> bool:
    """Whether the title's media is the whole download of `link`: a part ("Only this part"), an
    upload or a later replacement leaves no record for it, and its times would not match the page."""
    return bool(link) and bool(_downloaded_from(db.drama_dir(drama_id), link))


def _still_that_file(ddir, name, mark) -> bool:
    """False when the file under a recorded name is no longer the one that
    was downloaded (swapped by hand, or by a path that keeps no record)."""
    try:
        return _file_mark(os.path.join(ddir, name)) == mark
    except OSError:
        return False


def _unreachable_after_swap(ddir, name, drama_id) -> bool:
    """True only when the drama, as just saved, no longer reaches `name`:
    Windows and macOS resolve `Source.mkv` to a new `source.mkv`, and a
    cover or other `*_filename` field can name the same file."""
    return _unnamed_media(ddir, db.get_drama(drama_id) or {}, [name]) == [name]


def _discard(ddir, name) -> bool:
    """Deletes a regular file the drama no longer names; False when it is
    not one or can't be deleted (Windows: it is still being played)."""
    if not name or name != os.path.basename(name):
        return False
    path = os.path.join(ddir, name)
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        os.remove(path)
    except OSError:
        return False
    return True


def _retire(ddir, name, label="replaced"):
    """Moves a file the drama no longer names into kept_media/. Best effort:
    the database already points at the new file, so a file that can't be
    moved (Windows: it is still being played) just stays where it is.
    Only a file or a link is moved: an imported title can name a folder
    (e.g. "pages"), which must never be carried off into kept_media."""
    if not name or name != os.path.basename(name):
        return
    try:
        mode = os.lstat(os.path.join(ddir, name)).st_mode
    except OSError:
        return
    if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
        return
    with contextlib.suppress(OSError):
        _move_no_clobber(os.path.join(ddir, name),
                         _kept_names(ddir, label, os.path.splitext(name)[1]))
        _fsync_dir(os.path.join(ddir, KEPT_DIRNAME))
        _fsync_dir(ddir)


@contextlib.contextmanager
def audio_mode_for_upload(drama_id, transcript_text):
    """Upload-and-transcribe with no transcript text on a title that never
    chose a transcript mode means "transcribe this audio": the unset mode
    reads as have_transcript, which would refuse the run for want of pasted
    text, so Make subtitles could never finish on a new title. The run's
    checks read the mode from the title, so it is saved for them, and
    cleared again if the upload is refused or its run fails to start. A
    mode the title already chose is left alone."""
    drama = ownership_service.require_drama(drama_id)
    adopted = not drama.get("transcript_mode") and not (transcript_text or "").strip()
    if adopted:
        db.update_drama(drama_id, transcript_mode=AUDIO_TRANSCRIPT_MODE)
    try:
        yield
    except BaseException:
        if adopted:
            db.update_drama(drama_id, transcript_mode=None)
        raise


def install_media(drama_id, new_files, transcribe_new_audio=False, origin_link=None,
                  discard_replaced=False, **fields):
    """Puts new media in place for drama_id. new_files maps a DB field
    (audio_filename / source_video_filename) to (path, stem, ext): each file
    is moved to a free `<stem>[-n]<ext>` in the drama folder, never over an
    existing file, so a file that is open elsewhere is never touched. One
    update_drama call then switches every field at once (with `fields`): the
    database is the commit point, so a crash or error at any step leaves the
    drama naming a consistent, complete set of files. new_files is the
    drama's whole media set: a media field it leaves out is cleared, so
    audio installed alone also unnames the old video. Only after the commit
    are the files the drama no longer names moved into kept_media/. On an
    error before the commit the new files are moved back to their paths and
    the error raised, with the drama unchanged. origin_link: the link the
    new files were downloaded from, recorded beside them (ORIGIN_NAME); any
    other install forgets the record. discard_replaced: a replaced file that
    the record says came from origin_link, and is still that very file, is
    deleted instead of kept when the new download has that kind of file too;
    one that can't be deleted is kept."""
    # Ear marks may be reading the old file (a Watch visit); on Windows an open file can't be
    # moved. A new one can't start meanwhile: the caller's job or title hold refuses it.
    if not background_jobs.stop_side_jobs(drama_id):
        raise ConflictError("Ear marks are still reading this title's sound and would not stop. "
                            "Try again in a minute.")
    ddir = db.drama_dir(drama_id)
    old = db.get_drama(drama_id) or {}
    # An old video kept beside new audio would be shown in Review and muxed
    # into exports with sound that isn't its own.
    for field in _MEDIA_FIELDS:
        if field not in new_files:
            fields.setdefault(field, None)
    # hardsub_ocr needs a video (source_service refuses to set it without
    # one), and every transcribe run of such a title fails once it is gone.
    if old.get("transcript_mode") == "hardsub_ocr" and "source_video_filename" not in new_files:
        fields.setdefault("transcript_mode", AUDIO_TRANSCRIPT_MODE)
    # A new title reads as have_transcript, whose tab only takes pasted text;
    # the first media on an empty title is for transcribing it. Only a caller
    # with no pasted transcript asks for this: an upload that carries one
    # keeps the unset mode, which is how it reads that text.
    if (transcribe_new_audio and "audio_filename" in new_files and not old.get("transcript_mode")
            and not any(old.get(f) for f in _MEDIA_FIELDS) and not db.load_line_ids(drama_id)):
        fields.setdefault("transcript_mode", AUDIO_TRANSCRIPT_MODE)
    placed = []
    try:
        for field, (src, stem, ext) in new_files.items():
            _fsync_file(src)
            dst = _move_no_clobber(src, _in_place_names(ddir, stem, ext))
            placed.append((dst, src))
            # recover_stale_uploads leaves an unnamed file alone while it is
            # young, but a link or rename keeps an old mtime and on Windows
            # its ctime too (the creation time there), so it is set to now.
            if not os.path.islink(dst):
                with contextlib.suppress(OSError):
                    os.utime(dst)
            fields[field] = os.path.basename(dst)
        _fsync_dir(ddir)
        db.update_drama(drama_id, **fields)
    except BaseException:
        for dst, src in reversed(placed):
            with contextlib.suppress(OSError):
                os.rename(dst, src)
        raise
    if fields.get("media_hash") is None:
        # A hash describes the file the title was made from; an install without one forgets it until the next scan.
        db.clear_media_hash(drama_id)
    named = {fields[f] for f in _MEDIA_FIELDS}
    refetchable = _downloaded_from(ddir, origin_link) if discard_replaced and origin_link else {}
    # An audio-only download brings no video, so the old video is not replaced by it.
    for field in _MEDIA_FIELDS:
        if field not in new_files:
            refetchable.pop(old.get(field) or "", None)
    for name in {old.get(f) for f in _MEDIA_FIELDS} - named:
        try:
            if not (name in refetchable and _still_that_file(ddir, name, refetchable[name])
                    and _unreachable_after_swap(ddir, name, drama_id) and _discard(ddir, name)):
                _retire(ddir, name)
        except Exception:  # committed: a retire hiccup must not report the swap as failed
            pass
    _record_origin(ddir, origin_link, sorted(n for n in named if n))
    if fields["audio_filename"] != old.get("audio_filename"):
        storage.drop_separated_vocals(ddir)
    # Captions describe the media they came with; a download saves new ones after this.
    site_captions_service.remove(drama_id)
    if fields.get("source_video_filename"):
        cover_art_service.make_cover_if_missing(drama_id)
    return {f: fields[f] for f in new_files}


def refuse_unreadable_audio(staged) -> None:
    """Refuses (and removes) an upload that ffprobe reads as not audio at all, such as
    a document renamed .mp3: put in place, it showed "Audio attached" and failed only at
    Transcribe. A missing or slow ffprobe lets it through, since Transcribe says why."""
    try:
        probe = media_inspect.run_ffprobe(staged)
    except media_inspect.ProbeError as exc:
        if exc.reason != "unreadable":
            return
        probe = {}
    except OSError:  # ffprobe there but can't be started (e.g. blocked by antivirus)
        return
    if any(s.get("codec_type") == "audio" for s in probe.get("streams") or []):
        return
    with contextlib.suppress(OSError):
        os.remove(staged)
    raise InvalidInputError(_NOT_AUDIO, details={"reason": "not_audio"})


def _keep_failed_upload(ddir, staged, ext):
    """Moves a video whose audio couldn't be extracted to kept_media/. If
    even that fails it stays at its hidden staged name, where
    recover_stale_uploads finds it later: never deleted."""
    if not os.path.lexists(staged):
        return
    with contextlib.suppress(OSError):
        _move_no_clobber(staged, _kept_names(ddir, "failed-upload", ext))
        _fsync_dir(os.path.join(ddir, KEPT_DIRNAME))


def _is_staged_upload(name) -> bool:
    return (name.startswith(".upload_")
            and os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS + VIDEO_EXTENSIONS)


def _unnamed_media(ddir, drama, names) -> list:
    """The regular files in `names` with an in-place media name that no
    `*_filename` field of the drama names. A field names a file by spelling
    or by identity: Windows and macOS resolve `Audio.wav` to `audio.wav`,
    so a file that is the same (st_dev, st_ino) as a named one is never a
    leftover."""
    named, named_ids = set(), set()
    for key, value in drama.items():
        if key.endswith("_filename") and isinstance(value, str) and value:
            # A stored path's last part counts too: never move a file the
            # drama might reach some other way.
            for ref in (value, value.replace("\\", "/").rsplit("/", 1)[-1]):
                named.add(os.path.normcase(ref))
                with contextlib.suppress(OSError, ValueError):
                    st = os.lstat(os.path.join(ddir, ref))
                    named_ids.add((st.st_dev, st.st_ino))
    out = []
    for name in names:
        if os.path.normcase(name) in named or not _IN_PLACE_RE.match(name):
            continue
        with contextlib.suppress(OSError):
            st = os.lstat(os.path.join(ddir, name))
            if stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) not in named_ids:
                out.append(name)
    return out


def recover_stale_uploads(drama_id, now=None) -> int:
    """Moves media that a crash, restart, failed job start or failed move
    left in the drama folder into kept_media/: staged uploads
    (`.upload_*<ext>`, only once older than EXTRACT_TIMEOUT_SECONDS) as
    failed-upload-*, and in-place media files the drama doesn't name (only
    once untouched for UNNAMED_MIN_AGE_SECONDS) as unreferenced-*. An upload
    of that age that was cut off (`.upload_*.part`) is deleted. Nothing
    while a job runs for the drama, so a live extraction's input or a job's
    not-yet-recorded file is never moved; the caller holds the drama's
    upload claim for the same reason. The claim only covers this process
    and an audio upload starts no job, so another process's just-placed
    file is protected by the age rule alone. Returns how many were moved."""
    if drama_service.job_running_for_drama(drama_id):
        return 0
    drama = db.get_drama(drama_id)
    ddir = db.drama_dir(drama_id)
    now = time.time() if now is None else now
    try:
        names = os.listdir(ddir)
    except OSError:
        return 0
    moved = 0
    for name in names:
        ext = os.path.splitext(name)[1].lower()
        path = os.path.join(ddir, name)
        cut_off = name.startswith(".upload_") and ext == ".part"
        if not cut_off and not _is_staged_upload(name):
            continue
        try:
            if os.path.islink(path) or now - os.lstat(path).st_mtime < EXTRACT_TIMEOUT_SECONDS:
                continue
            if cut_off:
                os.remove(path)
                continue
        except OSError:
            continue
        _keep_failed_upload(ddir, path, ext)
        moved += not os.path.lexists(path)
    # Without the drama's row nothing tells a leftover from its media.
    for name in _unnamed_media(ddir, drama, names) if drama is not None else ():
        try:
            st = os.lstat(os.path.join(ddir, name))
        except OSError:
            continue
        # ctime as well: a link or rename into place keeps the old mtime but
        # updates the POSIX ctime. (Windows ctime is the creation time;
        # install_media sets the mtime of what it places.)
        if now - max(st.st_mtime, st.st_ctime) < UNNAMED_MIN_AGE_SECONDS:
            continue
        _retire(ddir, name, "unreferenced")
        moved += not os.path.lexists(os.path.join(ddir, name))
    return moved


def recover_all_stale_uploads() -> int:
    """Startup pass of recover_stale_uploads over every drama folder. A
    drama with an upload in progress in this process is skipped: its new
    file may be in place before the DB names it (another process's upload
    is left alone by the age rule in recover_stale_uploads)."""
    try:
        names = os.listdir(db.DRAMAS_DIR)
    except OSError:
        return 0
    moved = 0
    for drama_id in (int(n) for n in names if n.isdigit()):
        with claims_lock:
            if drama_id in claimed:
                continue
            claimed.add(drama_id)
        try:
            moved += recover_stale_uploads(drama_id)
        finally:
            with claims_lock:
                claimed.discard(drama_id)
    return moved


def _save_upload(drama_id, client_filename, fileobj, confirm_replace_audio=False, principal=None):
    """Streams the body to a hidden file in the drama folder; returns
    (ext, size, staged path, sha256 hex). Nothing is put in place here."""
    ext = _safe_extension(client_filename)
    drama = ownership_service.require_drama(drama_id)
    if (drama.get("content_mode") or "audio_drama") not in UPLOAD_CONTENT_MODES:
        raise InvalidInputError(NO_UPLOAD_MODE)
    if has_media(drama, drama_id) and not confirm_replace_audio:
        raise InvalidInputError(_CONFIRM_REPLACE, details={"reason": "confirm_replace_audio"})
    limit = upload_limit_bytes(principal)
    ddir = db.drama_dir(drama_id)
    _check_disk_room(ddir, fileobj)
    fd, tmp_path = tempfile.mkstemp(prefix=".upload_", suffix=".part", dir=ddir)
    size = 0
    hasher = media_fingerprint_service.new_hasher()
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = fileobj.read(_CHUNK)
                if not chunk:
                    break
                hasher.update(chunk)
                size += len(chunk)
                if size > limit:
                    raise InvalidInputError(too_large_message(limit, is_member_caller(principal)))
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if size == 0:
            raise InvalidInputError("The uploaded file is empty.")
        # ffmpeg picks some demuxers by extension, so the staged video keeps it.
        staged = tmp_path[:-len(".part")] + ext
        os.replace(tmp_path, staged)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise
    return ext, size, staged, hasher.hexdigest()


# The end of ffmpeg's stderr names the failure; its start is the banner and stream list.
_STDERR_TAIL_CHARS = 1500


def _ffmpeg_gave_up(exc) -> bool:
    """Whether ffmpeg ended by itself with an error, which is a verdict on the file. Being killed, a crash or the
    time limit is none: 255 is its own answer to a signal, a negative code is a signal, and 0xC... is a crash on
    Windows, where its errors are negative numbers read as unsigned ones (0xFFFFFFEA)."""
    return (isinstance(exc, subprocess.CalledProcessError) and exc.returncode > 0
            and exc.returncode != 255 and exc.returncode >> 28 != 0xC)


def ffmpeg_missing(exc, cmd) -> bool:
    """True when running `cmd` failed because its program (ffmpeg) is not
    there, rather than because it could not read the file. Windows'
    CreateProcess failure carries no filename, only WinError 2."""
    if not isinstance(exc, FileNotFoundError):
        return False
    if exc.filename is None and getattr(exc, "winerror", None) == 2:
        return True
    return exc.filename == cmd[0]


def _log_media_failure(drama_id, exc) -> None:
    """Server-log the real reason behind an upload's fixed _EXTRACT_FAILED or
    _SAVE_FAILED sentence, which the user sees instead of ffmpeg's or the OS's text."""
    import applog
    from engine_backends.shared import redact_secrets
    detail = f"{type(exc).__name__}: {exc}"
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    if stderr and stderr.strip():
        detail += f"\nffmpeg said: {stderr.strip()[-_STDERR_TAIL_CHARS:]}"
    applog.get_logger().error(
        f"media upload for title {drama_id} failed: {redact_secrets(detail)}")


def upload_media(drama_id, client_filename, fileobj, transcribe_options=None,
                 confirm_replace_audio=False, principal=None) -> dict:
    """Only one upload per drama at a time, and none while a drama job runs.
    Replacing existing audio/video needs confirm_replace_audio (422
    details.reason "confirm_replace_audio"). Saves the upload. An audio
    file is put in place and recorded at once (job_id None).
    A video starts job `extract_audio_<id>` and returns its job_id before
    extraction runs (poll GET /api/jobs/{job_id}). With transcribe_options
    (kwargs for transcribe_service.start_transcribe_run), that same job
    starts and follows the transcribe run once the audio is extracted; for
    an audio file the run is started here, under the upload claim, and its
    id returned as "transcribe_job_id" (the upload is kept if it fails)."""
    if not isinstance(confirm_replace_audio, bool):
        raise InvalidInputError("confirm_replace_audio must be true or false.")
    ownership_service.require_own_drama(principal, drama_id)
    with job_launch.writing_library(REPLACING_LIBRARY):
        return _claim_and_save(drama_id, client_filename, fileobj, transcribe_options, confirm_replace_audio,
                               principal)


def _claim_and_save(drama_id, client_filename, fileobj, transcribe_options, confirm_replace_audio, principal):
    with claims_lock:
        if drama_id in claimed:
            raise ConflictError("Another upload is in progress for this title.")
        claimed.add(drama_id)
    media_hash = None
    hash_handed_to_job = False
    try:
        if drama_service.job_running_for_drama(drama_id):
            raise ConflictError(_BUSY)
        recover_stale_uploads(drama_id)
        ext, size, staged, media_hash = _save_upload(drama_id, client_filename, fileobj, confirm_replace_audio, principal)
        ddir = db.drama_dir(drama_id)
        try:
            _claim_hash(media_hash, drama_id, principal)
            try:
                media_fingerprint_service.refuse_duplicate(media_hash, drama_id, principal)
            except ConflictError:
                _release_hash(media_hash, drama_id)
                raise
        except ConflictError:
            # A refused duplicate is a copy of a file the Library already holds.
            with contextlib.suppress(OSError):
                os.remove(staged)
            raise
        if ext not in VIDEO_EXTENSIONS:
            refuse_unreadable_audio(staged)
            try:
                # Held, so ear marks (a Watch visit's job) is stopped and can't start again while
                # the old file is retired; on Windows an open file can't be moved.
                with job_launch.hold_title(drama_id, _BUSY):
                    name = install_media(drama_id, {"audio_filename": (staged, "source", ext)},
                                        transcribe_new_audio=transcribe_options is None,
                                        media_hash=media_hash)["audio_filename"]
            except BaseException as exc:
                _keep_failed_upload(ddir, staged, ext)
                if isinstance(exc, (OSError, sqlite3.Error)):
                    _log_media_failure(drama_id, exc)
                    raise ConflictError(_SAVE_FAILED, details={"reason": "save_failed"}) from None
                raise
            result = {"name": name, "size": size, "kind": "audio", "job_id": None}
            if transcribe_options is not None:  # started while the claim is still held
                from services import transcribe_service
                run = transcribe_service.start_transcribe_run(drama_id, **transcribe_options)
                result["transcribe_job_id"] = run["job_id"]
            return result
        job_id = f"{EXTRACT_JOB_PREFIX}{drama_id}"
        try:
            started = job_launch.start_job(
                job_id, _extract_audio_job, job_id, drama_id, ext, staged, transcribe_options, media_hash,
                description=f"Audio extraction (title #{drama_id})", line_fields=())
        except BaseException:
            _keep_failed_upload(ddir, staged, ext)
            raise
        if not started:  # unreachable while the claim and running-job check hold
            _keep_failed_upload(ddir, staged, ext)
            raise ConflictError(_BUSY)
        hash_handed_to_job = True  # the extract job releases it once the hash is recorded
        # The job picks the video's name when it puts it in place.
        return {"name": None, "size": size, "kind": "video", "job_id": job_id}
    finally:
        if media_hash is not None and not hash_handed_to_job:
            _release_hash(media_hash, drama_id)
        with claims_lock:
            claimed.discard(drama_id)


def _extract_audio_job(job_id, drama_id, ext, staged, transcribe_options=None, media_hash=None):
    try:
        _extract_audio(job_id, drama_id, ext, staged, transcribe_options, media_hash)
    finally:
        _release_hash(media_hash, drama_id)


def _extract_audio(job_id, drama_id, ext, staged, transcribe_options, media_hash):
    ddir = db.drama_dir(drama_id)
    part_path = os.path.join(ddir, ".audio.extract.flac")
    background_jobs.update_progress(job_id, 0.05, "Extracting audio from the video...")
    cmd = video_export.extract_audio_cmd(staged, part_path)
    failed = _EXTRACT_FAILED
    try:
        # ffmpeg writes into the title's folder, so this work folder only carries
        # the note that lets the next start stop it if the server dies first.
        # The note is a best-effort cleanup aid: a temp folder that can't be
        # made must not fail an extraction that never needed one.
        with contextlib.ExitStack() as note_holder:
            try:
                note_holder.enter_context(storage.job_workdir(job_id))
            except OSError:
                pass
            background_jobs.run_cancellable(job_id, cmd, cwd=ddir,
                                            timeout=EXTRACT_TIMEOUT_SECONDS)
        failed = _SAVE_FAILED
        from services import transcribe_pipeline, transcribe_service
        # Probed before install_media moves the file, and only when a
        # transcription will follow and need its deadline.
        media_seconds = (transcribe_pipeline._audio_duration_seconds(part_path)
                         if transcribe_options is not None else None)
        install_media(drama_id, {"source_video_filename": (staged, "source", ext),
                                 "audio_filename": (part_path, "audio", ".flac")},
                      transcribe_new_audio=transcribe_options is None, media_hash=media_hash)
        _release_hash(media_hash, drama_id)  # recorded now; a transcribe run below can take long
    except BaseException as exc:
        had_room = _has_room(ddir)  # asked before the partial file goes: a full disk ends ffmpeg too
        if os.path.exists(part_path):
            os.remove(part_path)
        # The upload may be the user's only copy, so a failure or cancel keeps it.
        _keep_failed_upload(ddir, staged, ext)
        if isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError,
                            sqlite3.Error)):
            _log_media_failure(drama_id, exc)
            # The watch folder reads the reason: only "not_audio" blames the video, anything else is tried again.
            if failed == _EXTRACT_FAILED and ffmpeg_missing(exc, cmd):
                background_jobs.set_result(job_id, {"failed_reason": "dependency_missing"})
                raise RuntimeError(f"{FFMPEG_MISSING} {_KEPT_VIDEO}") from None
            if failed == _EXTRACT_FAILED and had_room and _ffmpeg_gave_up(exc):
                background_jobs.set_result(job_id, {"failed_reason": "not_audio"})
            raise RuntimeError(failed) from None
        raise
    if transcribe_options is None:
        background_jobs.update_progress(job_id, 1.0, "Audio extracted.")
        return
    if background_jobs.is_cancel_requested(job_id):  # never start a GPU run after a cancel
        raise background_jobs.JobCancelled(job_id)
    background_jobs.update_progress(job_id, 0.1, "Audio extracted. Starting transcription...")
    run = transcribe_service.start_transcribe_run(drama_id, **transcribe_options)
    _follow_job(job_id, run["job_id"], follow_deadline_seconds(media_seconds))


def _follow_job(job_id, child_id, deadline_s):
    """Mirrors child_id's progress onto job_id until the child ends and
    forwards a cancel to it; a child error or cancel ends job_id the same way.
    A queued child ends cancelled through cancel_queued; one cleared
    meanwhile is gone, so once a cancel has been forwarded a vanished child
    also counts as cancelled. A child
    still going after deadline_s seconds of running is stopped and job_id ends
    as an error, so this job can't wait forever. Time spent queued behind
    another title's GPU job doesn't count: the clock starts when it runs."""
    forwarded = False
    give_up_at = time.monotonic() + deadline_s
    while True:
        child = background_jobs.get_status(child_id) or {}
        status = child.get("status")
        if status not in ("running", "queued"):
            break  # a child that ended just past the deadline still counts as ended
        if status == "queued":
            give_up_at = time.monotonic() + deadline_s
        elif time.monotonic() >= give_up_at:
            if not background_jobs.cancel_queued(child_id):
                background_jobs.request_cancel(child_id)
            raise RuntimeError(FOLLOW_TIMEOUT_MESSAGE)
        if background_jobs.is_cancel_requested(job_id) and not forwarded:
            forwarded = True
            if not background_jobs.cancel_queued(child_id):
                background_jobs.request_cancel(child_id)
            continue
        background_jobs.update_progress(job_id, 0.1 + 0.9 * float(child.get("progress") or 0.0),
                                        child.get("message") or "Transcribing...")
        time.sleep(_FOLLOW_POLL_SECONDS)
    if status == "cancelled" or (forwarded and status is None):
        raise background_jobs.JobCancelled(job_id)
    result = child.get("result")
    reported = isinstance(result, dict) and bool(result.get("failed_reason"))
    if status != "done" and not reported:
        raise RuntimeError(child.get("error") or "Transcription failed.")
    # A run that returned a failed_reason (ended done, or error for a failure)
    # passes it through; the job runner then ends this job the same way.
    background_jobs.set_result(job_id, result)


def kept_media_usage(drama_id) -> dict:
    """Count and total size of the files in the drama's kept_media/, plus
    the kept files recover_stale_uploads hasn't moved there yet (staged
    uploads and in-place media the drama doesn't name); numbers only, never
    a name. Links are not followed or counted. While a job runs those
    files may be its live input or not yet recorded, so they aren't counted."""
    ddir = db.drama_dir(drama_id)
    kept = os.path.join(ddir, KEPT_DIRNAME)
    files = size = 0
    names = []
    if not drama_service.job_running_for_drama(drama_id):
        with contextlib.suppress(OSError):
            names = os.listdir(ddir)
    leftovers = [n for n in names if _is_staged_upload(n)]
    leftovers += _unnamed_media(ddir, db.get_drama(drama_id) or {}, names)
    for name in leftovers:
        with contextlib.suppress(OSError):
            st = os.lstat(os.path.join(ddir, name))
            if stat.S_ISREG(st.st_mode):
                files += 1
                size += st.st_size
    if os.path.isdir(kept) and not os.path.islink(kept):
        for root, dirs, names in os.walk(kept):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            for name in names:
                with contextlib.suppress(OSError):
                    st = os.lstat(os.path.join(root, name))
                    if stat.S_ISREG(st.st_mode):
                        files += 1
                        size += st.st_size
    return {"kept_media_files": files, "kept_media_bytes": size}


def get_media_status(drama_id, principal=None) -> dict:
    """Booleans, counts and the upload cap only -- never a path or filename."""
    drama = ownership_service.require_drama(drama_id)
    audio = drama.get("audio_filename")
    return {
        "drama_id": drama_id,
        "has_audio": _file_exists(db.drama_dir(drama_id), audio),
        "has_source_video": bool(drama.get("source_video_filename")),
        "reads_burned_in_subtitles": drama.get("transcript_mode") == "hardsub_ocr",
        "upload_max_mb": upload_limit_bytes(principal) // _MB,
        **kept_media_usage(drama_id),
    }

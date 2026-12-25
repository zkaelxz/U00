"""services/backup_novel_text.py -- the novel text a database-only backup carries: which files, where they sit in the zip, and how a whole-library restore puts them back.

A novel's text is only in its title folder, which a database-only backup
leaves out with the media, while its chapters stay marked as imported: a
library restored without the text would call them done and never fetch them
again. In the zip the files have a folder of their own instead of dramas/,
because a restore takes any file under dramas/ for the library's media and
then leaves the current media behind.
"""

import contextlib
import logging
import os
import shutil
import sqlite3

from lib.atomic_write import atomic_write, remove_file
from novel.novel_text import NOVEL_SOURCE_FILENAME, PENDING_LINES_FILENAME
from services.library_restore_sql import _ro_uri
from sources.chapter_manifest import MANIFEST_FILENAME, RAW_NOVEL_FILENAME

log = logging.getLogger(__name__)

ZIP_DIR = "novel_text"
REFERENCE_FILENAME = "novel_reference.txt"
# {a text: the file that describes it, so the two go together}: where each chapter sits in the saved
# chapters, and how much of the text to translate has no lines yet.
_TEXTS = {RAW_NOVEL_FILENAME: MANIFEST_FILENAME, NOVEL_SOURCE_FILENAME: PENDING_LINES_FILENAME,
          REFERENCE_FILENAME: None}
FILES = tuple(name for pair in _TEXTS.items() for name in pair if name)


def titles_in(zf) -> set:
    """Ids of the titles whose text is in the zip's own folder for it."""
    found = set()
    for name in zf.namelist():
        parts = name.replace("\\", "/").split("/")
        if (len(parts) == 3 and parts[0] == ZIP_DIR and parts[2] in FILES
                and parts[1].isascii() and parts[1].isdigit() and str(int(parts[1])) == parts[1]):
            found.add(int(parts[1]))
    return found


def put_back(library_dir: str) -> bool:
    """Moves the text a restore extracted to <library>/novel_text into the
    folders of the titles the restored database holds, and drops the rest.
    False when some could not be put back: it then stays where it is."""
    brought = os.path.join(library_dir, ZIP_DIR)
    if not os.path.isdir(brought):
        return True
    try:
        # Not library_restore_sql.titles_in, which leaves out a title that has no date.
        with contextlib.closing(sqlite3.connect(_ro_uri(os.path.join(library_dir, "library.db")), uri=True)) as conn:
            titles = {str(did) for (did,) in conn.execute("SELECT id FROM dramas")}
        names = os.listdir(brought)
    except (OSError, sqlite3.Error):
        log.warning("Restore: the novel text could not be put back; it is in the library's %s folder.", ZIP_DIR)
        return False
    done = True
    for name in names:
        src = os.path.join(brought, name)
        try:
            if name in titles:
                _put_title(src, os.path.join(library_dir, "dramas", name))
            shutil.rmtree(src, ignore_errors=True)
        except OSError:
            log.warning("Restore: the novel text of title %s could not be put back; it is in the "
                        "library's %s folder.", name, ZIP_DIR)
            done = False
    if done:
        shutil.rmtree(brought, ignore_errors=True)
    return done


def _put_title(src: str, folder: str):
    os.makedirs(folder, exist_ok=True)
    for name, about in _TEXTS.items():
        text = _read(os.path.join(src, name))
        if text is None:
            continue
        replaced = _replace(folder, name, text)
        if about is None:
            continue
        told, live = _read(os.path.join(src, about)), os.path.join(folder, about)
        if told is not None:
            atomic_write(live, told, binary=True)
        elif replaced and os.path.lexists(live):
            remove_file(live)       # it describes the text that was replaced


def _read(path: str):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def _replace(folder: str, name: str, data: bytes) -> bool:
    """Puts the backup's file over the current one; whether they differed.
    The backup's text wins, as its database does, but text from after the
    backup is in no database any more, so it is kept in kept_media."""
    from services import media_upload_service  # imports the restore's own callers
    path = os.path.join(folder, name)
    current = _read(path)
    if current == data:
        return False
    if current is not None:
        stem, ext = os.path.splitext(name)
        free = next(p for p in media_upload_service._kept_names(folder, stem, ext) if not os.path.lexists(p))
        atomic_write(free, current, binary=True)
    atomic_write(path, data, binary=True)
    return True

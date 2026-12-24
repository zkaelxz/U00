"""What a scan of a person's folder leaves out: hidden entries and what a NAS, macOS or Windows keeps there."""

import os
import stat

# Lower case, because a share ignores case. The comic folder pick runs in the browser and carries the
# same names (JUNK_NAMES in frontend/src/pages/comic/addComicLogic.ts); a test holds the two equal.
JUNK_NAMES = frozenset({
    "@eadir", "#recycle", "#snapshot",              # Synology: thumbnails, recycle bin, snapshots
    ".@__thumb", "@recycle", "@recently-snapshot",  # QNAP: thumbnails, recycle bin, snapshots
    "$recycle.bin", "system volume information",    # Windows, at the top of a drive
    "thumbs.db", "desktop.ini",
    "__macosx",                                     # macOS, inside a ZIP
})


def is_junk(name: str) -> bool:
    """One file or folder name, or one part of a path inside a ZIP. The leading dot also covers
    macOS's `.DS_Store` and `._*`."""
    return name.startswith(".") or name.lower() in JUNK_NAMES


def is_hidden(entry: os.DirEntry) -> bool:
    """True for an entry Windows hides by an attribute, which its name doesn't show."""
    try:
        info = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN)

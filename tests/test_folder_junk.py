"""lib/folder_junk.py: the names and the hidden attribute that keep an entry out of a folder scan."""
import stat
from types import SimpleNamespace

import pytest

from lib import folder_junk


@pytest.mark.parametrize("name", [
    "@eaDir", "#recycle", "#snapshot", "@Recycle", ".@__thumb", "._ep1.mp3", ".DS_Store", ".hidden",
    "Thumbs.db", "desktop.ini", "DESKTOP.INI", "$RECYCLE.BIN", "System Volume Information", "__MACOSX"])
def test_junk_is_told_by_its_name_whatever_the_case(name):
    assert folder_junk.is_junk(name)


@pytest.mark.parametrize("name", ["ep1.mp3", "#1 Example", "@example", "Recycle", "eaDir", "Snapshot 01", "thumbs.db.jpg"])
def test_a_name_that_only_looks_like_junk_is_kept(name):
    assert not folder_junk.is_junk(name)


def _entry(attributes):
    return SimpleNamespace(stat=lambda follow_symlinks: SimpleNamespace(st_file_attributes=attributes))


def test_a_folder_windows_hides_is_told_by_its_attribute():
    assert folder_junk.is_hidden(_entry(stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_HIDDEN))
    assert not folder_junk.is_hidden(_entry(stat.FILE_ATTRIBUTE_DIRECTORY))


def test_an_entry_that_cannot_be_looked_at_is_not_called_hidden(tmp_path):
    def gone(follow_symlinks):
        raise FileNotFoundError
    assert not folder_junk.is_hidden(SimpleNamespace(stat=gone))

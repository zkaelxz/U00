"""Work folders inherit their parent's access and files with a private access list get the inherited one back."""

import os
import sys

import pytest

from lib import inherited_access


def test_make_dir_makes_a_fresh_folder_with_the_prefix(tmp_path):
    first = inherited_access.make_dir("job~", str(tmp_path))
    second = inherited_access.make_dir("job~", str(tmp_path))
    assert first != second
    assert os.path.isdir(first) and os.path.basename(first).startswith("job~")


def test_repair_resets_only_protected_files_and_skips_links(tmp_path):
    sub = tmp_path / "title"
    sub.mkdir()
    bad, good = sub / "source.mp4", sub / "cover.jpg"
    bad.write_bytes(b"x")
    good.write_bytes(b"x")
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    (outside / "other.bin").write_bytes(b"x")
    try:
        os.symlink(outside, tmp_path / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    reset = []
    fixed = inherited_access.repair_tree(
        str(tmp_path), is_protected=lambda p: p.endswith("source.mp4") or p.endswith("other.bin"),
        reset=lambda p: reset.append(p) or True)
    assert fixed == 1 and reset == [str(bad)]


def test_repair_counts_only_files_that_reset_worked_for(tmp_path):
    (tmp_path / "a.flac").write_bytes(b"x")
    assert inherited_access.repair_tree(str(tmp_path), is_protected=lambda p: True, reset=lambda p: False) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows access lists")
def test_real_private_file_is_found_and_repaired(tmp_path):
    folder = inherited_access.make_dir("job~", str(tmp_path))
    path = os.path.join(folder, "audio.flac")
    open(path, "wb").close()
    assert not inherited_access._is_protected(path)
    import subprocess
    subprocess.run([os.path.join(os.environ["SystemRoot"], "System32", "icacls.exe"), path, "/inheritance:r"],
                   check=True, capture_output=True)
    assert inherited_access._is_protected(path)
    assert inherited_access.repair_tree(str(tmp_path)) == 1
    assert not inherited_access._is_protected(path)

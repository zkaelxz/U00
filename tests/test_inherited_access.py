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


def test_repair_resets_what_needs_it_and_skips_links_and_second_names(tmp_path):
    sub = tmp_path / "title"
    sub.mkdir()
    bad, good, twin = sub / "source.mp4", sub / "cover.jpg", sub / "twin.bin"
    for f in (bad, good, twin):
        f.write_bytes(b"x")
    try:
        os.link(twin, tmp_path / "other-name.bin")
    except OSError:
        twin.unlink()
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    (outside / "other.bin").write_bytes(b"x")
    try:
        os.symlink(outside, tmp_path / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    reset = []
    fixed = inherited_access.repair_tree(
        str(tmp_path), needs=lambda p, parent: os.path.basename(p) in ("source.mp4", "other.bin", "twin.bin"),
        reset=lambda p: reset.append(p) or True)
    assert fixed == 1 and reset == [str(bad)]


def test_repair_compares_each_file_with_its_own_folder(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f.flac").write_bytes(b"x")
    seen = []
    inherited_access.repair_tree(str(tmp_path), needs=lambda p, parent: seen.append((p, parent)) and False,
                                 reset=lambda p: True)
    assert (str(tmp_path / "a" / "f.flac"), str(tmp_path / "a")) in seen


def test_repair_counts_only_what_reset_worked_for(tmp_path):
    (tmp_path / "a.flac").write_bytes(b"x")
    assert inherited_access.repair_tree(str(tmp_path), needs=lambda p, parent: True, reset=lambda p: False) == 0


def test_trustees_read_from_sddl_and_inheritable_only():
    sddl = "D:PAI(A;OICI;FA;;;S-1-5-21-1)(A;;FR;;;BA)(A;OICIID;0x1200a9;;;SY)"
    assert inherited_access._trustees(sddl) == {"S-1-5-21-1", "BA", "SY"}
    assert inherited_access._trustees(sddl, inheritable_only=True) == {"S-1-5-21-1", "SY"}


def test_creator_owner_and_inherit_only_flags_are_not_counted_as_missing():
    sddl = "D:(A;OICIIO;FA;;;CO)(A;CIIOID;FA;;;BA)(A;OICI;FA;;;SY)"
    assert inherited_access._trustees(sddl, inheritable_only=True) == {"SY"}

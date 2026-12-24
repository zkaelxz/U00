"""tools/ci_shard.py: every test file runs in exactly one shard, and the shards' timings merge."""
import json

import pytest

from tools import ci_shard


@pytest.mark.parametrize("splits", [1, 3, 4, 7])
def test_every_file_is_in_exactly_one_shard(splits, capsys):
    printed = []
    for group in range(1, splits + 1):
        ci_shard.main(["--splits", str(splits), "--group", str(group)])
        printed += capsys.readouterr().out.split()
    on_disk = {p.relative_to(ci_shard.ROOT).as_posix() for p in (ci_shard.ROOT / "tests").rglob("test_*.py")}
    guards = set((ci_shard.ROOT / "tests" / "ci_guards.txt").read_text(encoding="utf-8").split())
    assert len(printed) == len(set(printed))
    assert set(printed) == on_disk - guards


def test_a_new_file_and_one_in_a_subfolder_are_picked_up(tmp_path):
    (tmp_path / "tests" / "sub").mkdir(parents=True)
    (tmp_path / "tests" / "ci_guards.txt").write_text("tests/test_guard.py\n", encoding="utf-8")
    for name in ("test_guard.py", "test_new.py", "sub/test_deep.py", "helper.py"):
        (tmp_path / "tests" / name).write_text("", encoding="utf-8")
    assert ci_shard.suite_files(tmp_path) == ["tests/sub/test_deep.py", "tests/test_new.py"]


def test_long_files_are_spread_and_an_untimed_one_costs_the_average():
    shards = ci_shard.split_files(["a", "b", "c", "new"], {"a": 90, "b": 50, "c": 10}, 2)
    assert shards == [["a", "c"], ["b", "new"]]


@pytest.mark.parametrize("group", ["0", "5"])
def test_a_group_outside_the_split_is_an_error_not_an_empty_shard(group):
    with pytest.raises(SystemExit) as stopped:
        ci_shard.main(["--splits", "4", "--group", group])
    assert stopped.value.code


def test_merge_joins_the_shards_and_refuses_an_empty_folder(tmp_path):
    with pytest.raises(SystemExit):
        ci_shard.merge_durations(tmp_path)
    for n, timings in enumerate(({"tests/test_a.py::x": 1.0}, {"tests/test_b.py::y": 2.0}), 1):
        (tmp_path / f"durations-{n}").mkdir()
        (tmp_path / f"durations-{n}" / f"durations-{n}.json").write_text(json.dumps(timings), encoding="utf-8")
    assert ci_shard.merge_durations(tmp_path) == {"tests/test_a.py::x": 1.0, "tests/test_b.py::y": 2.0}

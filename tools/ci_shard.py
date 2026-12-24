"""Which test files each `test-shard` CI job runs, and the merge of the shards' timings into `.test_durations`.

    python tools/ci_shard.py --splits 4 --group 1        # that shard's files, one per line
    python tools/ci_shard.py --merge <folder>            # rewrite .test_durations from the shards' artifacts

Shards take whole files because every xdist worker imports and collects whatever its shard is given:
splitting by test made each of the 16 workers collect the whole suite first, about a minute a shard.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.check_change import file_costs  # noqa: E402


def suite_files(root=ROOT):
    """Every test file but the quick guards, which the `guards` job runs. Read from disk, so a new file is always in a shard."""
    guards = set((root / "tests" / "ci_guards.txt").read_text(encoding="utf-8").split())
    return sorted({p.relative_to(root).as_posix() for p in (root / "tests").rglob("test_*.py")} - guards)


def split_files(files, costs, splits):
    """Longest file first onto the emptiest shard. A file with no recorded time costs the average."""
    known = [costs[f] for f in files if f in costs]
    average = sum(known) / len(known) if known else 1.0
    shards = [[] for _ in range(splits)]
    totals = [0.0] * splits
    for name in sorted(files, key=lambda f: (-costs.get(f, average), f)):
        lightest = totals.index(min(totals))
        shards[lightest].append(name)
        totals[lightest] += costs.get(name, average)
    return shards


def merge_durations(folder):
    merged = {}
    for path in sorted(Path(folder).rglob("durations-*.json")):
        merged.update(json.loads(path.read_text(encoding="utf-8")))
    if not merged:
        raise SystemExit(f"no durations-*.json under {folder}")
    return merged


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--splits", type=int)
    parser.add_argument("--group", type=int)
    parser.add_argument("--merge", metavar="FOLDER")
    args = parser.parse_args(argv)
    if args.merge:
        merged = merge_durations(args.merge)
        (ROOT / ".test_durations").write_text(json.dumps(merged, sort_keys=True, indent=4), encoding="utf-8")
        print(f"{len(merged)} tests, {sum(merged.values()):.0f} s")
        return
    if not (args.splits and args.group and 1 <= args.group <= args.splits):
        parser.error("--group must be between 1 and --splits")
    print("\n".join(split_files(suite_files(), file_costs(), args.splits)[args.group - 1]))


if __name__ == "__main__":
    main()

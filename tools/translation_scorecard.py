"""Fixed translation scorecard: `python -m tools.translation_scorecard {score,compare} ...`.

Scores an engine or prompt change against frozen gold sets so two changes can be
compared on the same pages. It never calls an engine and holds no real text: the
gold and run files live outside the repo (the pages are private) and are named by
a manifest. chrF is spelling closeness, not meaning, so a verdict only says
"the text moved closer or further from the owner's wording".

    manifest.json  {"sets": [{"id": "sub-a", "gold": "sub-a.json"}, ...]}
    gold file      [{"id": "17", "ref": "English", "edited": true, "names": ["Alex Example"]}, ...]
                   ("names" is optional: the English names the line must keep)
    run file       RUNS/<set id>.json  {"17": "model English", ...}
"""
import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

from services.benchmark_scoring_service import gender_flip, names_missed


def _grams(s: str, n: int) -> Counter:
    s = " ".join(s.lower().split())
    return Counter(s[i:i + n] for i in range(len(s) - n + 1))


def _chrf(hyp: str, ref: str, beta: float = 2.0) -> float:
    """Character n-grams 1-6, 0-100. Self-contained so the scorecard runs on any PC and in the core CI shards;
    its numbers are comparable only with other scorecard runs, not with sacrebleu-based rows."""
    if not hyp.strip():
        return 0.0
    ps, rs = [], []
    for n in range(1, 7):
        h, r = _grams(hyp, n), _grams(ref, n)
        if not h or not r:
            continue
        ov = sum((h & r).values())
        ps.append(ov / sum(h.values()))
        rs.append(ov / sum(r.values()))
    if not ps:
        return 0.0
    p, r = sum(ps) / len(ps), sum(rs) / len(rs)
    return 0.0 if p + r == 0 else 100 * (1 + beta ** 2) * p * r / (beta ** 2 * p + r)


def _mean(xs: list) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def score_set(gold: list, hyps: dict) -> dict:
    """Match by id, never by position: a missing id is a blank, not a shifted line."""
    units = {}
    exact = blank = flips = missed = 0
    for g in gold:
        hyp = hyps.get(g["id"], "")
        if not hyp.strip():
            blank += 1
        else:
            flips += gender_flip(hyp, g["ref"])
            missed += len(names_missed(hyp, g["ref"], g.get("names")))
        exact += hyp.strip().lower() == g["ref"].strip().lower()
        units[g["id"]] = _chrf(hyp, g["ref"])
    edited = [units[g["id"]] for g in gold if g.get("edited")]
    return {"n": len(gold), "chrf": _mean(list(units.values())), "chrf_edited": _mean(edited) if edited else None,
            "n_edited": len(edited), "exact": exact, "blank": blank,
            "gender_flips": flips, "names_missed": missed, "units": units}


def score_all(manifest: Path, runs: Path) -> dict:
    out = {}
    for s in json.loads(manifest.read_text(encoding="utf-8"))["sets"]:
        gold = json.loads((manifest.parent / s["gold"]).read_text(encoding="utf-8"))
        run = runs / f"{s['id']}.json"
        if run.exists():
            out[s["id"]] = score_set(gold, json.loads(run.read_text(encoding="utf-8")))
    return out


def paired(a: dict, b: dict) -> dict:
    """b minus a on the ids both scored, with a 95% interval on the mean."""
    ids = sorted(set(a["units"]) & set(b["units"]))
    d = [b["units"][i] - a["units"][i] for i in ids]
    m = _mean(d)
    se = math.sqrt(sum((x - m) ** 2 for x in d) / (len(d) - 1) / len(d)) if len(d) > 1 else float("inf")
    return {"n": len(d), "diff": m, "ci": 1.96 * se, "up": sum(x > 0 for x in d), "down": sum(x < 0 for x in d)}


def verdict(p: dict, noise: float = 0.0) -> str:
    """Clear only when the interval excludes zero and the gap beats the base-vs-base spread."""
    if abs(p["diff"]) <= max(p["ci"], noise):
        return "same"
    return "better" if p["diff"] > 0 else "worse"


def compare(base: dict, cand: dict, control: dict | None = None) -> list:
    lines = []
    for sid in sorted(set(base) & set(cand)):
        p = paired(base[sid], cand[sid])
        noise = abs(paired(base[sid], control[sid])["diff"]) if control and sid in control else 0.0
        lines.append(f"{sid}: {verdict(p, noise)} chrF {p['diff']:+.2f} +- {p['ci']:.2f} on {p['n']} "
                     f"(up {p['up']}, down {p['down']}); blanks {base[sid]['blank']} -> {cand[sid]['blank']}; "
                     f"pronoun flips {base[sid].get('gender_flips', 0)} -> {cand[sid].get('gender_flips', 0)}; "
                     f"names missed {base[sid].get('names_missed', 0)} -> {cand[sid].get('names_missed', 0)}")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("score")
    sc.add_argument("manifest", type=Path)
    sc.add_argument("runs", type=Path)
    sc.add_argument("--out", type=Path, required=True)
    cp = sub.add_parser("compare")
    cp.add_argument("base", type=Path)
    cp.add_argument("candidate", type=Path)
    cp.add_argument("--control", type=Path, help="a second run of the base, to measure its own spread")
    a = ap.parse_args(argv)
    if a.cmd == "score":
        row = score_all(a.manifest, a.runs)
        a.out.write_text(json.dumps(row), encoding="utf-8")
        for sid, r in row.items():
            ed = f", edited {r['chrf_edited']:.1f} ({r['n_edited']})" if r["chrf_edited"] is not None else ""
            print(f"{sid}: {r['n']} units, chrF {r['chrf']:.1f}{ed}, exact {r['exact']}, blank {r['blank']}, "
                  f"pronoun flips {r['gender_flips']}, names missed {r['names_missed']}")
        return 0
    load = lambda p: json.loads(p.read_text(encoding="utf-8"))  # noqa: E731
    print("\n".join(compare(load(a.base), load(a.candidate), load(a.control) if a.control else None)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read-only timings for the Library, Find & Add and Online screens; prints a markdown table.

Usage:
  python tools/ui_timing.py library --synthetic 2000        # throw-away database, in this process
  python tools/ui_timing.py library --port 8640             # a running test instance
  python tools/ui_timing.py review --synthetic 20000        # one title of N lines: old read paths against the new ones
  python tools/ui_timing.py find --port 8640 [--long --reverse --gap-seed 1223 --seed-names]   # 24 searches, real gaps
  python tools/ui_timing.py online --port 8640 [--sites site-a,site-b]
  python tools/ui_timing.py trace --port 8640 --sites site-a      # where one site's time goes

It never talks to the live instances (8600, 8610) and changes nothing: plain requests, one at a time.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request

LIVE_PORTS = ("8600", "8610")
RUNS = 5

# Well-known public works; "expect" is a lowercase fragment (or fragments joined by "|", for another spelling) that a correct top-5 result's title contains.
FIND_QUERIES = [
    ("ja", "進撃の巨人", "進撃"),
    ("ja", "Spy x Family", "spy"),
    ("ko", "나 혼자만 레벨업", "레벨업"),
    ("ko", "Solo Leveling", "solo"),
    ("zh", "斗罗大陆", "斗罗"),
    ("zh", "Tomb Raider Notes", "tomb"),
]
# The 24-search set for the Find & Add proof: the 6 above plus 18 more well-known works, original and English names mixed.
FIND_QUERIES_LONG = FIND_QUERIES + [
    ("ja", "ワンピース", "ワンピース"),
    ("ja", "Attack on Titan", "attack"),
    ("ja", "鬼滅の刃", "鬼滅"),
    ("ja", "Demon Slayer", "demon"),
    ("ja", "呪術廻戦", "呪術|呪术|jujutsu"),
    ("ja", "Jujutsu Kaisen", "jujutsu"),
    ("ko", "전지적 독자 시점", "독자"),
    ("ko", "Omniscient Reader", "omniscient"),
    ("ko", "tower of god", "tower"),
    ("ko", "신의 탑", "신의"),
    ("ko", "외모지상주의", "외모"),
    ("ko", "Lookism", "lookism"),
    ("zh", "魔道祖师", "魔道"),
    ("zh", "Mo Dao Zu Shi", "mo dao"),
    ("zh", "全职高手", "全职"),
    ("zh", "The King's Avatar", "avatar"),
    ("zh", "一人之下", "一人之下"),
    ("zh", "Under One Person", "under one person|outcast"),
]
# Original/English pairs from the set above, stored in the Discover catalog of a test instance so the alias lookup has names to find.
FIND_NAME_PAIRS = [
    ("ja", "進撃の巨人", "Attack on Titan"), ("ja", "鬼滅の刃", "Demon Slayer"), ("ja", "呪術廻戦", "Jujutsu Kaisen"),
    ("ko", "나 혼자만 레벨업", "Solo Leveling"), ("ko", "전지적 독자 시점", "Omniscient Reader"),
    ("ko", "신의 탑", "Tower of God"), ("ko", "외모지상주의", "Lookism"),
    ("zh", "魔道祖师", "Mo Dao Zu Shi"), ("zh", "全职高手", "The King's Avatar"),
]
TOP_N = 5
GAP_SECONDS = (30, 60)  # idle time between searches; the per-site session breaks only show up with real gaps


def is_english_query(query: str) -> bool:
    return query.isascii()


def median_ms(fn, runs: int = RUNS) -> float:
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    return statistics.median(samples)


def table(title: str, header: list[str], rows: list[list[str]]) -> str:
    out = [f"### {title}", "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def _refuse_live(port: str) -> None:
    if port in LIVE_PORTS:
        sys.exit("Refusing: that is a live instance. Use the test instance.")


class Client:
    def __init__(self, port: str):
        _refuse_live(port)
        self.base = f"http://127.0.0.1:{port}/api"

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def get_json(self, path: str):
        status, raw = self.call("GET", path)
        if status != 200:
            raise RuntimeError(f"GET {path} answered {status}")
        return json.loads(raw)

    def job(self, path: str, body: dict, limit: float = 300):
        """Starts a Sources job and waits for it: (result, seconds, state)."""
        t0 = time.perf_counter()
        status, raw = self.call("POST", path, body)
        if status != 200:
            return None, time.perf_counter() - t0, f"start answered {status}"
        job_id = json.loads(raw)["job_id"]
        while time.perf_counter() - t0 < limit:
            _, raw = self.call("GET", f"/sources/jobs/{job_id}/result")
            res = json.loads(raw)
            if res.get("status") in ("done", "failed", "error", "cancelled"):
                return res.get("result"), time.perf_counter() - t0, res.get("status")
            time.sleep(0.3)
        return None, time.perf_counter() - t0, "timed out"


def library_http(port: str) -> str:
    client = Client(port)
    rows = []
    for label, path in [
        ("All titles with progress", "/library/dramas"),
        ("All titles without progress", "/library/dramas?progress=false"),
        ("Continue reading", "/library/continue"),
        ("Search 'a'", "/library/dramas?search=a"),
    ]:
        count = len(client.get_json(path).get("items", [])) if path.startswith("/library/dramas") else ""
        rows.append([label, str(count), f"{median_ms(lambda p=path: client.get_json(p)):.0f}"])
    return table(f"Library on port {port} (median of {RUNS}, ms)", ["Call", "Titles", "ms"], rows)


def library_synthetic(titles: int, lines_per_title: int) -> str:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import db
    from services import library_service

    parent = tempfile.mkdtemp(prefix="baihe_timing_")
    db.configure_library_dir(os.path.join(parent, "library"))
    db.init_db()
    for n in range(titles):
        db.create_drama(title_en=f"Sample Title {n}", source_language=("ja", "ko", "zh")[n % 3],
                        studio=f"Studio {n % 40}", media_type="audio")
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany(
            "INSERT INTO lines (drama_id, idx, start, end, zh, en, speaker) VALUES (?,?,?,?,?,?,?)",
            [(d, i, i * 2.0, i * 2.0 + 1.5, f"line {i}", f"line {i} translated" if i % 10 else None, "A")
             for d in range(1, titles + 1) for i in range(lines_per_title)])
        conn.commit()
    rows = []
    for label, fn in [
        ("List with progress", lambda: library_service.list_library_dramas()),
        ("List without progress", lambda: library_service.list_library_dramas(with_progress=False)),
        ("Continue reading", lambda: library_service.list_continue_reading(8)),
        ("Filter by studio", lambda: library_service.list_library_dramas(studio="Studio 7")),
        ("Search 'Title 19'", lambda: library_service.list_library_dramas(search="Title 19")),
    ]:
        rows.append([label, f"{median_ms(fn):.0f}"])
    return table(f"Library, synthetic: {titles} titles x {lines_per_title} lines (median of {RUNS}, ms)",
                 ["Call", "ms"], rows)


def review_synthetic(line_count: int) -> str:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import db
    from services import lines_service, review_lines_service

    parent = tempfile.mkdtemp(prefix="baihe_timing_")
    db.configure_library_dir(os.path.join(parent, "library"))
    db.init_db()
    did = db.create_drama(title_en="Sample Title", source_language="zh", media_type="audio")
    with contextlib.closing(db.get_conn()) as conn:
        conn.executemany(
            "INSERT INTO lines (drama_id, idx, start, end, zh, en, speaker) VALUES (?,?,?,?,?,?,?)",
            [(did, i, i * 2.0, i * 2.0 + 1.5, f"line {i}", f"line {i} translated", "A")
             for i in range(line_count)])
        conn.commit()
    middle = db.load_lines(did, ids=None)[line_count // 2]["id"]

    def read_every_line_for_one():
        # What every single-line write did before it read by id.
        return next(ln for ln in db.load_line_objects(did) if ln.id == middle)

    def read_every_line_in_pages():
        # What the screens did before the line index: pages of 200, each recomputing the whole-title counts.
        seen = 0
        page = 1
        while seen < line_count:
            got = review_lines_service.list_review_lines(did, page, 200, "all")["lines"]
            if not got:
                break
            seen += len(got)
            page += 1

    rows = [
        ["Every line, old (pages of 200)", f"{median_ms(read_every_line_in_pages):.0f}"],
        ["Every line, new (all-lines)", f"{median_ms(lambda: review_lines_service.list_all_lines(did)):.0f}"],
        ["Ids and positions only, new (line-index)",
         f"{median_ms(lambda: review_lines_service.list_line_index(did)):.0f}"],
        ["Read one line, old (load all, pick one)", f"{median_ms(read_every_line_for_one):.1f}"],
        ["Read one line, new (by id)", f"{median_ms(lambda: lines_service.load(did, middle)):.1f}"],
        ["Mark one line reviewed (whole call)",
         f"{median_ms(lambda: lines_service.set_reviewed(did, middle, True)):.1f}"],
    ]
    return table(f"Review, synthetic: one title of {line_count} lines (median of {RUNS}, ms)",
                 ["Call", "ms"], rows)


def seed_names(client: "Client") -> int:
    """Adds FIND_NAME_PAIRS to a test instance's catalog (an empty one gives the alias lookup nothing to read)."""
    added = 0
    for lang, original, english in FIND_NAME_PAIRS:
        status, _ = client.call("POST", "/discover/titles", {
            "title_original": original, "title_en": english, "language": lang,
            "media_type": {"ja": "manga", "ko": "manhwa", "zh": "manhua"}[lang]})
        added += status == 201
    return added


def find_http(port: str, long_set: bool = False, reverse: bool = False, gap_seed: int | None = None,
              seed: bool = False) -> str:
    client = Client(port)
    if seed:
        print(f"Catalog: {seed_names(client)} of {len(FIND_NAME_PAIRS)} name pairs added.", file=sys.stderr)
    queries = list(FIND_QUERIES_LONG if long_set else FIND_QUERIES)
    if reverse:
        queries.reverse()  # a site's rate limit after the first run must not favour the same searches twice
    gaps = random.Random(gap_seed) if gap_seed is not None else None
    rows, hits, clean, clean_hits = [], 0, 0, 0
    by_kind = {"original": [0, 0, 0, 0], "English": [0, 0, 0, 0]}  # searches, hits, clean searches, clean hits
    for n, (lang, query, expect) in enumerate(queries):
        if gaps is not None and n:
            time.sleep(gaps.uniform(*GAP_SECONDS))
        result, secs, state = client.job("/sources/search", {"query": query, "sources": None})
        entries = (result or {}).get("results") or []
        shown = [str(e.get("title", "")) for e in entries[:TOP_N]]
        ok = any(f in t.lower() for t in shown for f in expect.lower().split("|"))
        hits += ok
        # A site that never answered says nothing about whether it lists the title, so those searches are
        # also scored apart from the ones where every asked site answered.
        errors = (result or {}).get("errors") or {}
        silent = sum(1 for m in errors.values() if str(m).startswith("No answer"))
        tally = by_kind["English" if is_english_query(query) else "original"]
        tally[0] += 1
        tally[1] += ok
        if not silent:
            clean += 1
            clean_hits += ok
            tally[2] += 1
            tally[3] += ok
        slow = sorted(((result or {}).get("per_source_seconds") or {}).items(), key=lambda kv: -kv[1])[:3]
        rows.append([lang, query, state, str(len(entries)), f"{secs:.1f}", str(silent), str(len(errors) - silent),
                     "yes" if ok else "no",
                     ", ".join(f"{n} {t:.1f}" for n, t in slow) or "not recorded",
                     " / ".join(shown).replace("|", "/")])
    out = table("Find & Add search", ["Lang", "Query", "State", "Results", "Seconds", "No answer", "Other errors", f"Expected in top {TOP_N}",
                                      "Slowest sources (s)", "Top titles"], rows)
    kinds = "".join(f"\nBy {k} name: {t[1]} of {t[0]} found; where every asked site answered: {t[3]} of {t[2]}."
                    for k, t in by_kind.items())
    return (out + f"\n\nAccuracy: {hits} of {len(queries)} queries found the expected title in the top {TOP_N}."
            f"\nWhere every asked site answered: {clean_hits} of {clean} searches." + kinds)


def online_http(port: str, sites: list[str] | None) -> str:
    client = Client(port)
    summaries = {s["name"]: s for s in client.get_json("/sources") if s.get("enabled")}
    names = sites or list(summaries)
    rows = []
    for site in names:
        first = None
        for kind in ("latest", "popular"):
            # A source without that list answers 400 at once; that is not a slowdown, so it is not timed.
            if site in summaries and not summaries[site].get("supports", {}).get(kind):
                continue
            result, secs, state = client.job(f"/sources/{site}/browse", {"kind": kind, "page": 1})
            entries = (result or {}).get("entries", [])
            covers = sum(1 for e in entries if e.get("cover_url"))
            rows.append([site, f"{kind} list", state, str(len(entries)), str(covers), f"{secs:.1f}"])
            if kind == "latest" and entries:
                first = entries[0]["series_id"]
        if first:
            result, secs, state = client.job(f"/sources/{site}/series", {"series_id": first})
            rows.append([site, "series", state, str(len((result or {}).get("chapters", []))), "", f"{secs:.1f}"])
    return table("Online", ["Site", "Step", "State", "Items or chapters", "With cover address", "Seconds"], rows)


def trace_http(port: str, site: str) -> str:
    """Browse Latest then load the first series, then lists the site's recent access attempts with the gap
    between them: shows whether time goes to the site's own pace or to extra requests."""
    client = Client(port)
    result, secs, state = client.job(f"/sources/{site}/browse", {"kind": "latest", "page": 1})
    entries = (result or {}).get("entries", [])
    rows = [["browse latest", state, str(len(entries)), f"{secs:.1f}"]]
    if entries:
        result, secs, state = client.job(f"/sources/{site}/series", {"series_id": entries[0]["series_id"]})
        rows.append(["series", state, str(len((result or {}).get("chapters") or [])), f"{secs:.1f}"])
    attempts = sorted(client.get_json(f"/sources/{site}/attempts?limit=100"), key=lambda a: a.get("created_at") or 0)
    steps, last = [], None
    for a in attempts:
        at = a.get("created_at") or 0
        gap = "" if last is None else f"{at - last:.1f}"
        steps.append([gap, str(a.get("tier") or ""), "ok" if a.get("ok") else "no", str(a.get("url", "")).split("?")[0]])
        last = at
    return (table(f"{site}: jobs", ["Step", "State", "Items", "Seconds"], rows) + "\n\n"
            + table(f"{site}: recent access attempts, oldest first (the log keeps attempts, not every cached read)",
                    ["Seconds since the one before", "Tier", "Worked", "Address"], steps))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("screen", choices=["library", "review", "find", "online", "trace"])
    ap.add_argument("--port", default="8640")
    ap.add_argument("--synthetic", type=int, default=0, metavar="TITLES")
    ap.add_argument("--lines-per-title", type=int, default=200)
    ap.add_argument("--sites", default="")
    ap.add_argument("--long", action="store_true", help="find: the 24-search set")
    ap.add_argument("--reverse", action="store_true", help="find: run the set last to first")
    ap.add_argument("--gap-seed", type=int, default=None, help="find: wait 30-60 s between searches (seeded)")
    ap.add_argument("--seed-names", action="store_true", help="find: first add the name pairs to the test catalog")
    args = ap.parse_args(argv)
    if args.screen == "library":
        print(library_synthetic(args.synthetic, args.lines_per_title) if args.synthetic else library_http(args.port))
    elif args.screen == "review":
        print(review_synthetic(args.synthetic or 5000))
    elif args.screen == "trace":
        if not args.sites:
            sys.exit("trace needs --sites <one site name>")
        print(trace_http(args.port, args.sites.split(",")[0]))
    elif args.screen == "find":
        print(find_http(args.port, args.long, args.reverse, args.gap_seed, args.seed_names))
    else:
        print(online_http(args.port, [s for s in args.sites.split(",") if s] or None))
    return 0


if __name__ == "__main__":
    sys.exit(main())

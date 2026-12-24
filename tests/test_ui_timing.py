"""tools/ui_timing.py: refuses the live ports and prints a table from a throw-away library."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import ui_timing  # noqa: E402


@pytest.mark.parametrize("port", ["8600", "8610"])
def test_live_ports_are_refused(port):
    with pytest.raises(SystemExit):
        ui_timing.Client(port)


def test_synthetic_library_prints_a_table(isolated_db):
    out = ui_timing.library_synthetic(12, 5)
    assert "12 titles x 5 lines" in out
    assert "| List with progress |" in out
    assert out.count("\n| ") >= 6


def test_trace_lists_attempts_with_the_gap_between_them(monkeypatch):
    calls = {"/sources/site-a/attempts?limit=100": [
        {"created_at": 110.0, "tier": "http", "ok": True, "url": "https://x.invalid/b?q=1"},
        {"created_at": 100.0, "tier": "http", "ok": True, "url": "https://x.invalid/a"}]}

    class Fake(ui_timing.Client):
        def __init__(self):
            self.base = ""

        def job(self, path, body, limit=300):
            return ({"entries": [{"series_id": "s1"}], "chapters": [1, 2]}, 1.0, "done")

        def get_json(self, path):
            return calls[path]

    monkeypatch.setattr(ui_timing, "Client", lambda port: Fake())
    out = ui_timing.trace_http("8640", "site-a")
    assert "| 10.0 | http | ok | https://x.invalid/b |" in out
    assert out.index("https://x.invalid/a") < out.index("https://x.invalid/b")


def test_find_scores_searches_where_a_site_never_answered_apart(monkeypatch):
    answers = iter([
        ({"results": [{"title": "進撃の巨人"}], "errors": {}}, 2.0, "done"),
        ({"results": [], "errors": {"site-a": "No answer within 30 s", "site-b": "HTTP 500"}}, 30.0, "done")])

    class Fake(ui_timing.Client):
        def __init__(self):
            self.base = ""

        def job(self, path, body, limit=300):
            return next(answers, ({"results": [], "errors": {}}, 1.0, "done"))

    monkeypatch.setattr(ui_timing, "Client", lambda port: Fake())
    monkeypatch.setattr(ui_timing, "FIND_QUERIES", ui_timing.FIND_QUERIES[:2])
    out = ui_timing.find_http("8640")
    assert "| 1 | 1 |" in out
    assert "Where every asked site answered: 1 of 1 searches." in out


def test_find_long_set_reversed_and_scored_by_name_language(monkeypatch):
    asked = []

    class Fake(ui_timing.Client):
        def __init__(self):
            self.base = ""

        def job(self, path, body, limit=300):
            asked.append(body["query"])
            return {"results": [{"title": body["query"]}], "errors": {}}, 1.0, "done"

    monkeypatch.setattr(ui_timing, "Client", lambda port: Fake())
    monkeypatch.setattr(ui_timing.time, "sleep", lambda s: None)
    out = ui_timing.find_http("8640", long_set=True, reverse=True, gap_seed=1)
    assert len(asked) == 24 and asked[0] == ui_timing.FIND_QUERIES_LONG[-1][1]
    assert "By English name:" in out and "By original name:" in out
    assert "24 of 24 queries" in out


def test_find_seed_names_posts_every_pair_to_the_catalog(monkeypatch):
    posted = []

    class Fake(ui_timing.Client):
        def __init__(self):
            self.base = ""

        def call(self, method, path, body=None):
            posted.append((method, path, body["title_en"]))
            return 201, b"{}"

        def job(self, path, body, limit=300):
            return {"results": [], "errors": {}}, 1.0, "done"

    monkeypatch.setattr(ui_timing, "Client", lambda port: Fake())
    ui_timing.find_http("8640", seed=True)
    assert len(posted) == len(ui_timing.FIND_NAME_PAIRS)
    assert all(m == "POST" and p == "/discover/titles" for m, p, _ in posted)


def test_find_expected_title_accepts_any_listed_spelling(monkeypatch):
    class Fake(ui_timing.Client):
        def __init__(self):
            self.base = ""

        def job(self, path, body, limit=300):
            return {"results": [{"title": "呪术廻戦"}], "errors": {}}, 1.0, "done"

    monkeypatch.setattr(ui_timing, "Client", lambda port: Fake())
    monkeypatch.setattr(ui_timing, "FIND_QUERIES", [("ja", "呪術廻戦", "呪術|呪术")])
    assert "1 of 1 queries" in ui_timing.find_http("8640")

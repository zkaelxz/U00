"""Phone sync (followed titles and read marks kept per account): the newest followed title wins, read marks are merged
chapter by chapter; tombstones, limits and account isolation."""

import json
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from services import phone_sync_service as svc
from sources import phone_sync

NOW = int(time.time() * 1000)
URL = "/api/sources/phone-sync"


def row(key="t:1:/series/owl", kind="tracked", at=NOW, deleted=False, **payload):
    return {"key": key, "kind": kind, "payload": json.dumps(payload or {"title": "Owl Tales"}), "updated_ms": at, "deleted": deleted}


def test_rows_round_trip_and_the_cursor_returns_only_changes(client):
    first = client.post(URL, json={"since": 0, "rows": [row(), row("r:1:/series/owl", "reads", at=NOW, last="/c/2")]}).json()
    assert {r["key"] for r in first["rows"]} == {"t:1:/series/owl", "r:1:/series/owl"}
    again = client.post(URL, json={"since": first["seq"], "rows": []}).json()
    assert again["rows"] == [] and again["seq"] == first["seq"]


def test_the_newer_row_wins_and_a_tombstone_is_kept(client):
    client.post(URL, json={"rows": [row(at=NOW + 100, title="Old")]})
    client.post(URL, json={"rows": [row(at=NOW + 50, title="Older")]})
    [kept] = client.post(URL, json={"rows": []}).json()["rows"]
    assert json.loads(kept["payload"])["title"] == "Old"
    client.post(URL, json={"rows": [row(at=NOW + 200, deleted=True)]})
    [gone] = client.post(URL, json={"rows": []}).json()["rows"]
    assert gone["deleted"] is True
    client.post(URL, json={"rows": [row(at=NOW + 150, title="Back")]})
    [still] = client.post(URL, json={"rows": []}).json()["rows"]
    assert still["deleted"] is True


@pytest.mark.parametrize("bad", [
    row(key="t:1:series"), row(key="x:1:/a"), row(key="t:abc:/a"), row(key="t:1:/a b"),
    row(key="r:1:/a"), row(key="t:1:/" + "a" * 600),
    {**row(), "payload": "[1]"}, {**row(), "payload": "not json"},
    {**row(), "payload": json.dumps({"x": "y" * 40000})}, {**row(), "extra": 1},
])
def test_bad_rows_are_skipped_without_failing_the_sync(client, bad):
    good = row("t:1:/ok")
    if "extra" in bad:
        assert client.post(URL, json={"rows": [bad, good]}).status_code == 422
        return
    answer = client.post(URL, json={"rows": [bad, good]})
    assert answer.status_code == 200
    assert [r["key"] for r in answer.json()["rows"]] == ["t:1:/ok"]


def test_too_many_rows_in_one_call_are_refused(client):
    many = [row(f"t:1:/s{i}") for i in range(svc.MAX_ROWS_PER_CALL + 1)]
    assert client.post(URL, json={"rows": many}).status_code == 422


def test_an_account_cannot_hold_more_than_the_cap(isolated_db, monkeypatch):
    monkeypatch.setattr(phone_sync, "MAX_ROWS_PER_USER", 3)
    taken = phone_sync.apply(7, [row(f"t:1:/s{i}") for i in range(5)])
    assert taken == 3
    # A change to a row it already holds still goes through at the cap.
    assert phone_sync.apply(7, [row("t:1:/s0", at=NOW + 999)]) == 1


def test_accounts_do_not_see_or_overwrite_each_other(isolated_db):
    phone_sync.apply(1, [row(at=NOW + 100, title="Mine")])
    phone_sync.apply(2, [row(at=NOW + 500, deleted=True)])
    [mine], _, _ = phone_sync.rows_since(1, 0)
    assert mine["deleted"] is False and json.loads(mine["payload"])["title"] == "Mine"
    assert phone_sync.rows_since(3, 0)[0] == []


def test_the_body_cannot_name_an_account(client):
    assert client.post(URL, json={"rows": [], "user_id": 5}).status_code == 422


def test_old_tombstones_are_dropped(isolated_db):
    phone_sync.apply(1, [row(at=NOW - 100 * 86400 * 1000, deleted=True)])
    phone_sync.apply(1, [row("t:1:/other")])
    assert [r["key"] for r in phone_sync.rows_since(1, 0)[0]] == ["t:1:/other"]


def test_a_purged_tombstone_never_lets_a_sequence_number_be_reused(isolated_db):
    phone_sync.apply(1, [row("t:1:/old", at=NOW - 100 * 86400 * 1000, deleted=True)])
    _, top, _ = phone_sync.rows_since(1, 0)
    phone_sync.apply(1, [row("t:1:/new")])
    rows, top2, _ = phone_sync.rows_since(1, top)
    assert top2 > top and [r["key"] for r in rows] == ["t:1:/new"]


def test_a_phone_ahead_of_the_pc_is_told_to_start_over(isolated_db):
    phone_sync.apply(1, [row("t:1:/a")])
    rows, top, reset = phone_sync.rows_since(1, 99)
    assert reset and len(rows) == 1 and top == 1


def test_a_far_future_stamp_is_pulled_back(isolated_db):
    phone_sync.apply(1, [row(at=NOW + 10 * 365 * 86400 * 1000, title="Future")])
    phone_sync.apply(1, [row(at=NOW + 3 * 86400 * 1000, title="Real")])
    [kept], _, _ = phone_sync.rows_since(1, 0)
    assert kept["updated_ms"] < NOW + 2 * 86400 * 1000


def test_deleting_an_account_removes_its_rows(isolated_db):
    phone_sync.apply(1, [row()])
    phone_sync.apply(2, [row()])
    phone_sync.forget(1)
    assert phone_sync.rows_since(1, 0) == ([], 0, False)
    assert len(phone_sync.rows_since(2, 0)[0]) == 1


def stored(client):
    return {r["key"]: r for r in client.post(URL, json={"rows": []}).json()["rows"]}


def test_untracking_a_series_removes_its_read_marks(client):
    client.post(URL, json={"rows": [row(at=NOW), row("r:1:/series/owl", "reads", at=NOW, last="/c/2"),
                                    row("r:1:/series/other", "reads", at=NOW, last="/c/9")]})
    seq = client.post(URL, json={"rows": []}).json()["seq"]
    client.post(URL, json={"rows": [row(at=NOW + 100, deleted=True)]})
    have = stored(client)
    assert have["r:1:/series/owl"]["deleted"] is True and have["r:1:/series/owl"]["payload"] == "{}"
    assert have["r:1:/series/other"]["deleted"] is False
    # Phones that synced before the untrack are sent the removal.
    changed = client.post(URL, json={"since": seq, "rows": []}).json()["rows"]
    assert {r["key"] for r in changed} == {"t:1:/series/owl", "r:1:/series/owl"}


def test_read_marks_from_before_an_untrack_do_not_come_back(client):
    # A phone sends its tracked removal and its older read marks in one call, removal first.
    client.post(URL, json={"rows": [row(at=NOW + 100, deleted=True),
                                    row("r:1:/series/owl", "reads", at=NOW, last="/c/2")]})
    assert "r:1:/series/owl" not in stored(client)


def test_reading_after_an_untrack_is_kept(client):
    client.post(URL, json={"rows": [row(at=NOW, deleted=True)]})
    client.post(URL, json={"rows": [row("r:1:/series/owl", "reads", at=NOW + 100, last="/c/3")]})
    assert stored(client)["r:1:/series/owl"]["deleted"] is False


def test_a_stale_untrack_leaves_newer_read_marks(client):
    client.post(URL, json={"rows": [row("r:1:/series/owl", "reads", at=NOW + 100, last="/c/3")]})
    client.post(URL, json={"rows": [row(at=NOW, deleted=True)]})
    assert stored(client)["r:1:/series/owl"]["deleted"] is False


OWL = "r:1:/series/owl"


def marks(at, read=(), **payload):
    """One phone's copy of a series' marks; `read` is chapter paths, or each with the time it was read."""
    return row(OWL, "reads", at=at, read=read if isinstance(read, dict) else dict.fromkeys(read, at), **payload)


def held(client):
    return json.loads(stored(client)[OWL]["payload"])


def test_a_phone_that_knows_one_chapter_does_not_replace_the_marks_of_the_others(client):
    sixty = {f"/c/{n}": NOW - n for n in range(60)}
    first = client.post(URL, json={"rows": [marks(NOW, sixty, last="/c/0", lastAt=NOW, title="Owl Tales")]}).json()
    # Another phone, or the same one after its storage was cleared.
    answer = client.post(URL, json={"rows": [marks(NOW + 100, ["/c/60"], last="/c/60", lastAt=NOW + 100, title="")]}).json()
    later = client.post(URL, json={"since": first["seq"], "rows": []}).json()
    for [got] in (answer["rows"], later["rows"]):
        assert json.loads(got["payload"]) == {"read": {**sixty, "/c/60": NOW + 100}, "marked": {}, "last": "/c/60",
                                              "lastAt": NOW + 100, "title": "Owl Tales"}


def test_marks_a_phone_sends_late_are_added(client):
    client.post(URL, json={"rows": [marks(NOW, ["/c/2"], last="/c/2", lastAt=NOW)]})
    client.post(URL, json={"rows": [marks(NOW - 500, ["/c/1"], last="/c/1", lastAt=NOW - 500)]})
    assert set(held(client)["read"]) == {"/c/1", "/c/2"} and held(client)["last"] == "/c/2"


@pytest.mark.parametrize("on, off, at", [("read", "unread", 1), ("marked", "unmarked", True)])
def test_a_mark_taken_off_stays_off_until_it_is_set_again(client, on, off, at):
    client.post(URL, json={"rows": [marks(NOW, **{on: {"/c/1": at, "/c/2": at}})]})
    client.post(URL, json={"rows": [marks(NOW + 10, **{on: {"/c/1": at}, off: {"/c/2": NOW + 10}})]})
    # Another phone, which still has the mark.
    client.post(URL, json={"rows": [marks(NOW + 20, **{on: {"/c/2": at, "/c/3": NOW + 20}})]})
    assert set(held(client)[on]) == {"/c/1", "/c/3"}
    client.post(URL, json={"rows": [marks(NOW + 30, **{on: {"/c/2": NOW + 30}})]})
    assert set(held(client)[on]) == {"/c/1", "/c/2", "/c/3"} and off not in held(client)


def test_where_a_series_was_moved_goes_by_the_newer_copy(client):
    client.post(URL, json={"rows": [marks(NOW, ["/c/1"], movedTo="2:/t/owl", known=12)]})
    client.post(URL, json={"rows": [marks(NOW - 500, ["/c/2"])]})
    assert (held(client)["movedTo"], held(client)["known"]) == ("2:/t/owl", 12)
    client.post(URL, json={"rows": [marks(NOW + 500, ["/c/1"])]})
    assert "movedTo" not in held(client)


def test_an_undone_move_leaves_recently_read(client):
    client.post(URL, json={"rows": [marks(NOW, ["/c/1"], last="/c/1", lastAt=NOW)]})
    client.post(URL, json={"rows": [marks(NOW + 1, ["/c/1"], last="/c/1", lastAt=0)]})
    assert held(client)["lastAt"] == 0


def test_the_same_marks_again_are_no_change(client):
    sent = marks(NOW, ["/c/1"], marked={"/c/2": True}, last="/c/1", lastAt=NOW)
    first = client.post(URL, json={"rows": [sent]}).json()
    assert client.post(URL, json={"since": first["seq"], "rows": [sent]}).json() == {**first, "rows": []}


def test_every_mark_of_a_long_series_is_kept(client):
    many = {f"/series/a-title-of-some-length/chapter-{n}/": NOW - n for n in range(3000)}
    client.post(URL, json={"rows": [marks(NOW, many)]})
    client.post(URL, json={"rows": [marks(NOW + 1, {f"/again/a-title-of-some-length/chapter-{n}/": NOW for n in range(3000)})]})
    assert len(held(client)["read"]) == 6000


def test_an_account_cannot_fill_the_disk(isolated_db, monkeypatch):
    monkeypatch.setattr(phone_sync, "MAX_BYTES_PER_USER", 1000)
    assert phone_sync.apply(7, [row(f"t:1:/s{i}", title="x" * 300) for i in range(5)]) == 3
    # The other accounts' rows are their own.
    assert phone_sync.apply(8, [row(title="x" * 300)]) == 1


def test_a_phone_clock_that_is_ahead_does_not_win_over_a_later_change(isolated_db, monkeypatch):
    phone_sync.apply(1, [row(at=NOW + 7200_000, title="Two hours ahead")])
    monkeypatch.setattr(phone_sync.time, "time", lambda: NOW / 1000 + 300)
    phone_sync.apply(1, [row(at=NOW + 300_000, title="Five minutes later")])
    [kept], _, _ = phone_sync.rows_since(1, 0)
    assert json.loads(kept["payload"])["title"] == "Five minutes later"


@pytest.fixture
def pc_time(monkeypatch):
    monkeypatch.setattr(svc.time, "time", lambda: NOW / 1000)


@pytest.mark.parametrize("ahead", [0, 120_000, -7200_000, 366 * 86400_000])
def test_a_moved_series_keeps_the_marks_of_every_phone(client, pc_time, ahead):
    """The phone that moves it may not have the others' marks yet, and its clock may be off."""
    new, t = "r:2:/t/owl", NOW + ahead
    client.post(URL, json={"rows": [row(at=NOW - 9000), marks(NOW - 9000, ["/c/1", "/c/2"])]})
    answer = client.post(URL, json={"now": t, "rows": [
        row("t:2:/t/owl", at=t), {**marks(t, {"/n/3": t - 8000}), "key": new},
        marks(t + 1, {"/c/3": t - 8000}, movedTo="2:/t/owl", last="/c/3", lastAt=t - 8000), row(at=t, deleted=True)]}).json()
    old = held(client)
    assert (set(old["read"]), old["movedTo"]) == ({"/c/1", "/c/2", "/c/3"}, "2:/t/owl")
    # The PC keeps its own time, and the phone gets back what it sent.
    assert old["read"]["/c/3"] == old["lastAt"] == NOW - 8000 == stored(client)[new]["updated_ms"] - 8000
    back = {r["key"]: r for r in answer["rows"]}
    assert (back[OWL]["updated_ms"], json.loads(back[OWL]["payload"])["read"]["/c/3"]) == (t + 1, t - 8000)


def test_a_phone_whose_clock_is_ahead_hears_of_what_came_later(client, pc_time):
    ahead, t = 7200_000, NOW - 5000
    first = client.post(URL, json={"now": NOW + ahead, "rows": [
        row(at=t + ahead), row("t:1:/fox", at=t + ahead), marks(t + ahead, last="/c/10", lastAt=t + ahead)]}).json()
    client.post(URL, json={"now": NOW, "rows": [marks(NOW, last="/c/11", lastAt=NOW), row("t:1:/fox", at=NOW, deleted=True)]})
    assert held(client)["last"] == "/c/11"
    changed = client.post(URL, json={"since": first["seq"], "now": NOW + ahead, "rows": []}).json()["rows"]
    # By the phone's own clock these are newer than what it has.
    assert [(r["key"], r["updated_ms"], r["deleted"]) for r in changed] == [
        (OWL, NOW + ahead, False), ("t:1:/fox", NOW + ahead, True)]


def test_a_mark_from_a_clock_that_was_ahead_does_not_outlast_a_later_change(client, pc_time):
    client.post(URL, json={"rows": [marks(NOW, {"/c/1": NOW + 7200_000})]})
    assert held(client)["read"]["/c/1"] == NOW + 60_000


def test_a_title_no_text_can_hold_does_not_stop_the_sync(client):
    half = {**marks(NOW, ["/c/1"]), "payload": '{"read": {"/c/1": 1}, "title": "Owl \\ud83d"}'}
    client.post(URL, json={"rows": [marks(NOW - 1, ["/c/2"])]})
    assert client.post(URL, json={"rows": [half]}).status_code == 200
    assert set(held(client)["read"]) == {"/c/1", "/c/2"}


def test_one_series_cannot_grow_without_end(client, monkeypatch):
    monkeypatch.setattr(phone_sync, "MAX_MERGED_BYTES", 600)
    for i in range(5):
        client.post(URL, json={"rows": [marks(NOW + i, [f"/c/{i}/{'x' * 150}"])]})
    assert len(held(client)["read"]) == 3
    # A phone sends a series once per call; more would only cost time.
    seq = client.post(URL, json={"rows": []}).json()["seq"]
    assert client.post(URL, json={"rows": [marks(NOW + 9 + i, ["/c/9"]) for i in range(4)]}).json()["seq"] == seq + 1

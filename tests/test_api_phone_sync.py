"""Phone sync (followed titles and read marks kept per account): newest wins, tombstones, limits and account isolation."""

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

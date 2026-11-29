"""Followed Live channels: channel input, ownership, limits and options
(services/live_follow_service.py). No network: DNS is faked, nothing is
checked (the poller's request_check only queues)."""
import json
import socket

import pytest

from services import live_follow_poller, live_follow_service as svc
from lib.errors import (ConflictError, DependencyUnavailableError, ForbiddenError,
                                     InvalidInputError, NotFoundError, RateLimitedError)
from sources import live_follow_store

PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.72.14", 443))]
OWNER = {"user_id": None, "is_admin": True, "is_local_owner": True, "admin_override": True}
PC_ADMIN = {"user_id": 1, "is_admin": True, "is_local_owner": False, "admin_override": True}
REMOTE_ADMIN = {"user_id": 2, "is_admin": True, "is_local_owner": False, "admin_override": False}
ALICE = {"user_id": 11, "is_admin": False, "is_local_owner": False}
BOB = {"user_id": 12, "is_admin": False, "is_local_owner": False}
CHANNEL_ID = "UC" + "a" * 22


class _Thread:
    def is_alive(self):
        return True


@pytest.fixture
def follows(isolated_db, monkeypatch):
    """No thread really starts here: the poller's own tests run them."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: PUBLIC)
    live_follow_poller.reset_for_tests()
    spawned = []
    monkeypatch.setattr(live_follow_poller, "_spawn",
                        lambda target, name: spawned.append(name) or _Thread())
    monkeypatch.setattr(live_follow_poller, "_thread", None)
    monkeypatch.setattr(live_follow_poller, "_worker", None)
    yield spawned
    live_follow_poller.reset_for_tests()


@pytest.mark.parametrize("text, url, label", [
    ("@SomeStreamer", "https://www.youtube.com/@SomeStreamer/live", "@SomeStreamer"),
    ("https://www.youtube.com/@name", "https://www.youtube.com/@name/live", "@name"),
    ("https://youtube.com/@name/streams?x=1#t", "https://www.youtube.com/@name/live", "@name"),
    ("http://m.youtube.com/@name/live", "https://www.youtube.com/@name/live", "@name"),
    ("www.youtube.com/@name", "https://www.youtube.com/@name/live", "@name"),
    (f"https://www.youtube.com/channel/{CHANNEL_ID}/videos",
     f"https://www.youtube.com/channel/{CHANNEL_ID}/live", f"channel/{CHANNEL_ID}"),
    ("https://www.youtube.com/c/SomeName", "https://www.youtube.com/c/SomeName/live", "c/SomeName"),
    ("@白鹤频道", "https://www.youtube.com/@%E7%99%BD%E9%B9%A4%E9%A2%91%E9%81%93/live", "@白鹤频道"),
    ("https://www.twitch.tv/SomeStreamer", "https://www.twitch.tv/somestreamer",
     "twitch/somestreamer"),
    ("twitch.tv/name_1/", "https://www.twitch.tv/name_1", "twitch/name_1"),
    ("http://m.twitch.tv/name?sr=a", "https://www.twitch.tv/name", "twitch/name"),
])
def test_channel_input_is_reduced_to_one_canonical_url(text, url, label):
    assert svc.normalize_channel(text) == (url, label)


@pytest.mark.parametrize("text", [
    "", "   ", "name", "@ab", "@" + "a" * 31, "@..", "@a b", "@<script>",
    "https://evil.example/@name", "https://youtube.com.evil.example/@name",
    "https://www.youtube.com.evil.example/@name", "https://evilyoutube.com/@name",
    "https://user:pw@www.youtube.com/@name", "https://evil.example@www.youtube.com/@name",
    "https://www.youtube.com:8443/@name", "https://www.youtube.com:443/@name",
    "https://www.youtube.com:bad/@name",
    "javascript:alert(1)//www.youtube.com/@name", "file:///www.youtube.com/@name",
    "ftp://www.youtube.com/@name", "//www.youtube.com/@name",
    "https://www.youtube.com/watch?v=abcdefghijk", "https://www.youtube.com/",
    "https://www.youtube.com/channel/UCshort", "https://www.youtube.com/c/..",
    "https://www.youtube.com\\@evil.example/@name",
    "https://www.youtube.com/@" + "x" * 300,
    "https://twitch.tv.evil.example/name", "https://www.twitch.tv/", "https://www.twitch.tv/videos/123",
    "https://www.twitch.tv/directory", "https://www.twitch.tv/wallet", "https://www.twitch.tv/drops", "https://www.twitch.tv/name/videos",
    "https://www.twitch.tv/ab", "https://www.twitch.tv/na-me", "https://user@www.twitch.tv/name",
    "https://www.twitch.tv:8443/name",
    None, 5,
])
def test_hostile_or_unknown_channel_input_is_refused(text):
    with pytest.raises(InvalidInputError):
        svc.normalize_channel(text)


def test_private_address_is_refused_by_the_url_guard(follows, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))])
    with pytest.raises(InvalidInputError):
        svc.add_follow("@name", principal=ALICE)
    assert live_follow_store.list_all() == []


def test_unresolvable_host_is_a_503(follows, monkeypatch):
    def fail(*a, **k):
        raise socket.gaierror("no")
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(DependencyUnavailableError):
        svc.add_follow("@name", principal=ALICE)


def test_view_carries_no_url_and_nothing_is_checked_by_default(follows):
    v = svc.add_follow("https://www.youtube.com/@name/featured", principal=ALICE)
    assert v["channel"] == "@name" and v["mode"] == "notify" and v["mine"] is True
    assert v["auto_check"] is False and v["checking"] is False
    assert "http" not in json.dumps(v) and "youtube.com" not in json.dumps(v)
    # Manual by default: no check queued, no thread started.
    assert live_follow_poller._requested == [] and follows == []
    row = live_follow_store.get(v["id"])
    assert row["channel_url"] == "https://www.youtube.com/@name/live"
    assert row["owner_user_id"] == 11 and row["pc_owner"] == 0


def test_members_see_only_their_own_follows_and_others_are_404(follows):
    a = svc.add_follow("@alice_ch", principal=ALICE)
    b = svc.add_follow("@bob_ch", principal=BOB)
    assert [f["id"] for f in svc.list_follows(ALICE)["items"]] == [a["id"]]
    assert [f["id"] for f in svc.list_follows(BOB)["items"]] == [b["id"]]
    for call in (lambda: svc.update_follow(b["id"], options={"whisper_size": "tiny"},
                                           principal=ALICE),
                 lambda: svc.remove_follow(b["id"], principal=ALICE),
                 lambda: svc.check_now(b["id"], principal=ALICE),
                 lambda: svc.start_from_follow(b["id"], principal=ALICE),
                 lambda: svc.follow_engine(b["id"], principal=ALICE),
                 lambda: svc.remove_follow(999, principal=ALICE),
                 lambda: svc.remove_follow("x", principal=ALICE),
                 lambda: svc.remove_follow(2 ** 70, principal=ALICE)):
        with pytest.raises(NotFoundError):
            call()
    assert live_follow_store.get(b["id"]) is not None


def test_the_owner_lists_only_the_owners_follows(follows, monkeypatch):
    """A member's channels never fill the owner's list: the PC, auth off
    and the admin accounts are the owner, everyone else is someone else."""
    import db
    monkeypatch.setattr(db, "auth_list_users", lambda: [
        {"id": 1, "is_admin": 1}, {"id": 2, "is_admin": 1}, {"id": 11, "is_admin": 0}])
    pc = svc.add_follow("@pc_ch", principal=OWNER)["id"]
    away = svc.add_follow("@away_ch", principal=REMOTE_ADMIN)["id"]
    svc.add_follow("@alice_ch", principal=ALICE)
    for who in (OWNER, PC_ADMIN, REMOTE_ADMIN, None):
        items = svc.list_follows(who)["items"]
        assert sorted(f["id"] for f in items) == [pc, away]
    assert [f["channel"] for f in svc.list_follows(ALICE)["items"]] == ["@alice_ch"]


def test_an_admin_away_from_the_pc_changes_only_their_own(follows):
    b = svc.add_follow("@bob_ch", principal=BOB)
    with pytest.raises(ForbiddenError):
        svc.remove_follow(b["id"], principal=REMOTE_ADMIN)
    assert svc.remove_follow(b["id"], principal=OWNER)["removed"] is True


def test_no_cap_on_follows_but_a_member_adds_a_hundred_an_hour_and_an_admin_any_number(follows):
    for i in range(svc.MAX_ADDS_PER_HOUR):
        svc.add_follow(f"@alice{i:03}", principal=ALICE)
    with pytest.raises(RateLimitedError):
        svc.add_follow("@alice999", principal=ALICE)
    for i in range(25):
        svc.add_follow(f"@owner{i:03}", principal=OWNER)
    svc.add_follow("@bob_ch", principal=BOB)
    for i in range(svc.MAX_ADDS_PER_HOUR + 5):
        svc.add_follow(f"@admin{i:03}", principal=REMOTE_ADMIN)
    assert live_follow_store.count(any_owner=True) == 2 * svc.MAX_ADDS_PER_HOUR + 31


def test_the_same_channel_twice_is_refused_for_one_user_only(follows):
    svc.add_follow("@name", principal=ALICE)
    with pytest.raises(ConflictError):
        svc.add_follow("https://www.youtube.com/@name/live", principal=ALICE)
    assert svc.add_follow("@name", principal=BOB)["channel"] == "@name"


def test_auto_start_is_the_pc_owners_only_and_only_on_their_own(follows):
    with pytest.raises(ForbiddenError):
        svc.add_follow("@name", mode="auto", principal=ALICE)
    with pytest.raises(ForbiddenError):
        svc.add_follow("@name", mode="auto", principal=REMOTE_ADMIN)
    a = svc.add_follow("@name", principal=ALICE)
    with pytest.raises(ForbiddenError):
        svc.update_follow(a["id"], mode="auto", principal=ALICE)
    # The owner may not turn a member's follow into an automatic start either.
    with pytest.raises(ForbiddenError):
        svc.update_follow(a["id"], mode="auto", principal=OWNER)
    assert live_follow_store.get(a["id"])["mode"] == "notify"
    mine = svc.add_follow("@owner_ch", mode="auto", auto_check=True, principal=OWNER)
    assert mine["mode"] == "auto" and live_follow_store.get(mine["id"])["pc_owner"] == 1
    at_pc = svc.add_follow("@admin_ch", principal=PC_ADMIN)
    assert svc.update_follow(at_pc["id"], mode="auto", auto_check=True,
                             principal=PC_ADMIN)["mode"] == "auto"
    assert svc.list_follows(OWNER)["can_auto_start"] is True
    assert svc.list_follows(ALICE)["can_auto_start"] is False
    assert svc.list_follows(REMOTE_ADMIN)["can_auto_start"] is False


def test_a_follow_can_have_no_time_limit(follows, isolated_db):
    v = svc.add_follow("@name", principal=OWNER, options={"engine": "fake", "max_minutes": None})
    assert v["options"]["max_minutes"] is None


def test_a_follow_that_never_chose_uses_the_gpu_only_where_there_is_one(monkeypatch):
    from services import live_service
    monkeypatch.setattr(live_service, "gpu_available", lambda: True)
    assert svc.clean_options({})["use_gpu"] is True
    assert svc.clean_options({"use_gpu": False})["use_gpu"] is False
    monkeypatch.setattr(live_service, "gpu_available", lambda: False)
    assert svc.clean_options({})["use_gpu"] is False


def test_options_are_bounded_like_a_live_start(follows, isolated_db):
    v = svc.add_follow("@name", principal=OWNER, options={
        "source_language": "ja", "whisper_size": "tiny", "engine": "fake", "max_minutes": 999,
        "use_gpu": True})
    assert v["options"]["max_minutes"] == 240 and v["options"]["source_language"] == "ja"
    for bad in ({"source_language": "xx"}, {"whisper_size": "huge"}, {"engine": "nope"},
                {"model": "m" * 101}, {"use_gpu": "yes"}, {"glossary_drama_id": True},
                {"url": "https://x"}, ["x"]):
        with pytest.raises(InvalidInputError):
            svc.update_follow(v["id"], options=bad, principal=OWNER)


def test_a_glossary_title_the_member_cannot_see_is_404(follows, isolated_db):
    import db
    did = db.create_drama(title_zh="Private one", owner_user_id=12, is_private=1)
    with pytest.raises(NotFoundError):
        svc.add_follow("@name", principal=ALICE, options={"glossary_drama_id": did})
    v = svc.add_follow("@name", principal=BOB, options={"glossary_drama_id": did})
    assert v["options"]["glossary_drama_id"] == did
    db.delete_drama(did)
    # A deleted title drops out of the options; the rest are kept.
    assert svc.list_follows(BOB)["items"][0]["options"]["glossary_drama_id"] is None


def test_auto_start_needs_the_hourly_check(follows):
    with pytest.raises(InvalidInputError):
        svc.add_follow("@owner_ch", mode="auto", principal=OWNER)
    v = svc.add_follow("@owner_ch", principal=OWNER)
    with pytest.raises(InvalidInputError):
        svc.update_follow(v["id"], mode="auto", principal=OWNER)
    assert svc.update_follow(v["id"], mode="auto", auto_check=True, principal=OWNER)["mode"] == "auto"
    # Turning the hourly check off turns the automatic start back into Notify me.
    off = svc.update_follow(v["id"], auto_check=False, principal=OWNER)
    assert (off["auto_check"], off["mode"]) == (False, "notify")
    with pytest.raises(InvalidInputError):
        svc.update_follow(v["id"], mode="auto", auto_check=False, principal=OWNER)


def test_the_hourly_toggle_starts_the_scheduler(follows):
    v = svc.add_follow("@name", principal=ALICE)
    assert follows == []
    assert svc.update_follow(v["id"], auto_check=True, principal=ALICE)["auto_check"] is True
    assert follows == ["live-follow-poller"]
    svc.add_follow("@other", auto_check=True, principal=BOB)
    assert follows.count("live-follow-poller") >= 1


def test_check_now_queues_once_and_refuses_right_after_a_check(follows):
    v = svc.add_follow("@name", principal=ALICE)
    assert svc.check_now(v["id"], principal=ALICE) == {"id": v["id"], "queued": True}
    assert live_follow_poller._requested == [v["id"]] and follows == ["live-follow-checks"]
    # A second click while it is queued changes nothing.
    assert svc.check_now(v["id"], principal=ALICE)["queued"] is True
    assert live_follow_poller._requested == [v["id"]]
    assert svc.list_follows(ALICE)["items"][0]["checking"] is True
    live_follow_poller.reset_for_tests()
    live_follow_store.update(v["id"], last_checked_at=1000.0)
    with pytest.raises(RateLimitedError):
        svc.check_now(v["id"], principal=ALICE, now=1030.0)
    assert svc.check_now(v["id"], principal=ALICE, now=1061.0)["queued"] is True


def test_check_all_queues_only_what_the_caller_may_change(follows):
    a1 = svc.add_follow("@alice1", principal=ALICE)["id"]
    a2 = svc.add_follow("@alice2", principal=ALICE)["id"]
    b = svc.add_follow("@bob_ch", principal=BOB)["id"]
    live_follow_store.update(a2, last_checked_at=1000.0)
    assert svc.check_all(ALICE, now=1030.0) == {"queued": 1, "skipped": 1}
    assert live_follow_poller._requested == [a1]
    assert svc.check_all(REMOTE_ADMIN, now=1030.0) == {"queued": 0, "skipped": 0}
    # The owner's Check all covers the owner's list, not the members' channels.
    assert svc.check_all(OWNER, now=1030.0) == {"queued": 0, "skipped": 0}
    mine = svc.add_follow("@owner_ch", principal=OWNER)["id"]
    assert svc.check_all(OWNER, now=1030.0) == {"queued": 1, "skipped": 0}
    assert live_follow_poller._requested == [a1, mine]


def test_remove_forgets_the_poller_state(follows):
    v = svc.add_follow("@name", principal=ALICE)
    live_follow_poller._due[v["id"]] = 1.0
    svc.remove_follow(v["id"], principal=ALICE)
    assert v["id"] not in live_follow_poller._due and v["id"] not in live_follow_poller._requested
    assert live_follow_store.get(v["id"]) is None


def test_start_from_follow_is_a_normal_live_start(follows, monkeypatch):
    from services import live_service
    seen = {}
    monkeypatch.setattr(live_service, "start_session",
                        lambda url, **kw: seen.update(url=url, **kw) or {"session_id": "live_x"})
    v = svc.add_follow("@name", principal=ALICE, options={"engine": "fake", "max_minutes": 5})
    assert svc.start_from_follow(v["id"], principal=ALICE) == {"session_id": "live_x"}
    assert seen["url"] == "https://www.youtube.com/@name/live"
    assert seen["principal"] is ALICE and seen["use_saved_cookies"] is False
    assert seen["engine"] == "fake" and seen["max_minutes"] == 5
    # No chunk choice is saved with a follow, so the language's fast default is used.
    assert (seen["segment_seconds"], seen["overlap_seconds"]) == (6, 1.5)
    live_follow_store.update(v["id"], last_state="live", last_stream_id="abcdefghijk")
    svc.start_from_follow(v["id"], principal=ALICE)
    assert seen["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
    # A stored id that isn't a video id is never put in a URL.
    live_follow_store.update(v["id"], last_stream_id="../../x?y=1")
    svc.start_from_follow(v["id"], principal=ALICE)
    assert seen["url"] == "https://www.youtube.com/@name/live"


def test_the_followed_channels_table_has_its_columns(follows):
    from sources import store
    with store.connect() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(followed_channels)")}
    assert {"id", "owner_user_id", "channel_url", "channel_name", "mode", "options",
            "poll_minutes", "last_checked_at", "last_status", "last_stream_id",
            "created_at", "nickname"} <= cols
    with pytest.raises(ValueError):
        live_follow_store.update(1, channel_url="https://evil.example/")


def test_options_of_an_automatic_start_are_the_pc_owners_to_change(follows):
    at_pc = {"user_id": 1, "is_admin": True, "is_local_owner": False, "admin_override": True}
    away = dict(at_pc, admin_override=False)
    fid = svc.add_follow("@admin_ch", mode="auto", auto_check=True, principal=at_pc)["id"]
    with pytest.raises(ForbiddenError):
        svc.update_follow(fid, options={"whisper_size": "tiny"}, principal=away)
    assert live_follow_store.get(fid)["options"] != json.dumps({"whisper_size": "tiny"})
    # The same account away from the PC: its follow stops starting Live on its own.
    v = svc.update_follow(fid, auto_check=True, principal=away)
    row = live_follow_store.get(fid)
    assert v["mode"] == "notify" and row["pc_owner"] == 0


def test_remove_and_re_add_does_not_reset_the_check_cooldown(follows):
    fid = svc.add_follow("@name", principal=ALICE)["id"]
    svc.check_now(fid, principal=ALICE, now=5000.0)
    svc.remove_follow(fid, principal=ALICE)
    again = svc.add_follow("@name", principal=ALICE)["id"]
    with pytest.raises(RateLimitedError):
        svc.check_now(again, principal=ALICE, now=5030.0)
    # Another member following the same channel shares the server-wide cooldown.
    bob = svc.add_follow("@name", principal=BOB)["id"]
    with pytest.raises(RateLimitedError):
        svc.check_now(bob, principal=BOB, now=5030.0)
    assert svc.check_now(again, principal=ALICE, now=5061.0)["queued"] is True


def test_adds_per_hour_are_limited_for_a_member(follows):
    for i in range(svc.MAX_ADDS_PER_HOUR):
        fid = svc.add_follow(f"@churn{i:03}", principal=ALICE)["id"]
        svc.remove_follow(fid, principal=ALICE)
    with pytest.raises(RateLimitedError):
        svc.add_follow("@churn999", principal=ALICE)
    assert svc.add_follow("@other", principal=BOB)["channel"] == "@other"


def test_a_followed_channel_keeps_a_series_or_an_old_title_id(follows, isolated_db):
    import db
    did = db.create_drama(title_zh="T")
    sid = db.get_or_create_series("S", owner_user_id=12, is_private=True)
    old = svc.add_follow("@name", principal=BOB, options={"glossary_drama_id": did})
    assert old["options"]["glossary_drama_id"] == did and old["options"]["series_id"] is None
    v = svc.update_follow(old["id"], options={"series_id": sid}, principal=BOB)
    assert v["options"]["series_id"] == sid
    with pytest.raises(NotFoundError):
        svc.update_follow(old["id"], options={"series_id": sid}, principal=ALICE)
    with pytest.raises(InvalidInputError):
        svc.update_follow(old["id"], options={"series_id": sid, "glossary_drama_id": did}, principal=BOB)


def test_a_twitch_follow_starts_live_on_the_channel_page(follows, monkeypatch):
    from services import live_service
    seen = {}
    monkeypatch.setattr(live_service, "start_session",
                        lambda url, **kw: seen.update(url=url) or {"session_id": "live_x"})
    v = svc.add_follow("https://www.twitch.tv/SomeName", principal=ALICE)
    assert v["channel"] == "twitch/somename"
    live_follow_store.update(v["id"], last_state="live", last_stream_id="123456789")
    svc.start_from_follow(v["id"], principal=ALICE)
    assert seen["url"] == "https://www.twitch.tv/somename"


def test_every_saved_follow_setting_persists_and_reaches_the_started_session(follows, monkeypatch):
    from services import live_service
    seen = {}
    monkeypatch.setattr(live_service, "start_session",
                        lambda url, **kw: seen.update(url=url, **kw) or {"session_id": "live_x"})
    v = svc.add_follow("@name", principal=ALICE)
    assert v["options"]["captions"] is None
    changed = {"source_language": "ja", "whisper_size": "tiny", "engine": "fake", "model": "m1",
               "max_minutes": 9, "use_gpu": True, "captions": "balanced"}
    svc.update_follow(v["id"], options=changed, principal=ALICE)
    # Read back through a fresh listing, as a reload or another device would.
    stored = svc.list_follows(ALICE)["items"][0]["options"]
    assert {k: stored[k] for k in changed} == changed
    svc.start_from_follow(v["id"], principal=ALICE)
    assert (seen["source_language"], seen["whisper_size"], seen["engine"], seen["model"],
            seen["max_minutes"], seen["use_gpu"]) == ("ja", "tiny", "fake", "m1", 9, True)
    assert (seen["segment_seconds"], seen["overlap_seconds"]) == (8, 3)
    svc.update_follow(v["id"], options={**changed, "source_language": "zh", "whisper_size": "small",
                                        "captions": None}, principal=ALICE)
    assert svc.list_follows(ALICE)["items"][0]["options"]["captions"] is None
    svc.start_from_follow(v["id"], principal=ALICE)
    assert (seen["segment_seconds"], seen["overlap_seconds"]) == (6, 1.5)


def test_captions_must_be_fast_or_balanced(follows):
    v = svc.add_follow("@name", principal=ALICE)
    for bad in ("slow", 8, True):
        with pytest.raises(InvalidInputError):
            svc.update_follow(v["id"], options={"captions": bad}, principal=ALICE)

def test_a_nickname_is_the_accounts_own_and_shown_in_its_view(follows):
    a = svc.add_follow("@SomeStreamer", principal=ALICE)
    assert a["nickname"] == ""
    named = svc.update_follow(a["id"], nickname="  Late\nnight   host ", principal=ALICE)
    assert named["nickname"] == "Late night host"
    # Another account's follow of the same channel keeps its own (empty) name.
    b = svc.add_follow("@SomeStreamer", principal=BOB)
    assert b["nickname"] == ""
    with pytest.raises(NotFoundError):
        svc.update_follow(a["id"], nickname="x", principal=BOB)
    assert svc.update_follow(a["id"], nickname="", principal=ALICE)["nickname"] == ""
    with pytest.raises(InvalidInputError):
        svc.update_follow(a["id"], nickname="n" * 61, principal=ALICE)


def test_an_old_sources_db_gains_the_nickname_column(follows):
    import sqlite3
    from sources import store
    store.connect().close()
    fid = svc.add_follow("@name", principal=ALICE)["id"]
    conn = sqlite3.connect(store.db_path())
    try:
        conn.execute("ALTER TABLE followed_channels DROP COLUMN nickname")
        conn.commit()
    finally:
        conn.close()
    store._initialised.clear()   # the next process start: migrations run again
    for _ in range(2):
        with store.connect() as conn:
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(followed_channels)")]
        assert cols.count("nickname") == 1
    assert live_follow_store.get(fid)["nickname"] == ""
    assert svc.update_follow(fid, nickname="Host", principal=ALICE)["nickname"] == "Host"


def test_a_channels_word_list_is_cleaned_saved_and_used_by_its_live_start(follows, monkeypatch):
    from services import live_service
    seen = {}
    monkeypatch.setattr(live_service, "start_session",
                        lambda url, **kw: seen.update(url=url, **kw) or {"session_id": "live_x"})
    v = svc.add_follow("@name", principal=ALICE, options={"terms": [
        {"original": " 云朵 ", "translation": "Yunduo"}, {"original": "云朵", "translation": "Other"}]})
    assert v["options"]["terms"] == [{"original": "云朵", "translation": "Yunduo"}]
    svc.start_from_follow(v["id"], principal=ALICE)
    assert seen["own_terms"] == [{"original": "云朵", "translation": "Yunduo"}]
    # Editing other options keeps the list only when it is sent back; an omitted list is the empty default.
    assert svc.update_follow(v["id"], options={"max_minutes": 5}, principal=ALICE)["options"]["terms"] == []


@pytest.mark.parametrize("terms", [
    "云朵", [{"original": "a"}], [{"original": "a", "translation": ""}],
    [{"original": "a" * 31, "translation": "b"}], [{"original": "a", "translation": "b" * 41}],
    [{"original": f"w{i}", "translation": "x"} for i in range(51)],
    [{"original": "a", "translation": "b", "extra": 1}], [{"original": 1, "translation": "b"}]])
def test_a_bad_word_list_is_refused(follows, terms):
    with pytest.raises(InvalidInputError):
        svc.add_follow("@name", principal=ALICE, options={"terms": terms})


def test_a_full_word_list_of_cjk_words_fits_the_options_cap(follows):
    terms = [{"original": f"{i:02d}" + "高" * 28, "translation": "t" * 40} for i in range(50)]
    v = svc.add_follow("@name", principal=ALICE, options={"terms": terms})
    assert len(v["options"]["terms"]) == 50


def test_a_follow_with_a_captions_choice_and_a_word_list_keeps_and_applies_both(follows, monkeypatch):
    from services import live_service
    seen = {}
    monkeypatch.setattr(live_service, "start_session",
                        lambda url, **kw: seen.update(url=url, **kw) or {"session_id": "live_x"})
    words = [{"original": "云朵", "translation": "Yunduo"}]
    v = svc.add_follow("@name", principal=ALICE, options={"captions": "balanced", "terms": words})
    # Saving one setting alone must not drop the other: the panel sends both back.
    svc.update_follow(v["id"], options={"captions": "balanced", "terms": words, "max_minutes": 7}, principal=ALICE)
    stored = svc.list_follows(ALICE)["items"][0]["options"]
    assert stored["captions"] == "balanced" and stored["terms"] == words
    svc.start_from_follow(v["id"], principal=ALICE)
    assert seen["own_terms"] == words
    assert (seen["segment_seconds"], seen["overlap_seconds"]) == (8, 3)

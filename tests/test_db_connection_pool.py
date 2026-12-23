"""db.get_conn hands closed connections back out: nesting, restore and state leaks must not share one."""
import contextlib
import os
import sqlite3
import threading

import pytest


def _open(db):
    return contextlib.closing(db.get_conn())


def test_a_closed_connection_is_reused(isolated_db):
    db = isolated_db
    first = db.get_conn()
    first.close()
    second = db.get_conn()
    assert second is first
    second.close()


def test_a_caller_holding_one_connection_gets_another(isolated_db):
    db = isolated_db
    outer = db.get_conn()
    outer.execute("BEGIN IMMEDIATE")
    inner = db.get_conn()
    assert inner is not outer
    inner.close()
    outer.rollback()
    outer.close()


def test_an_open_transaction_does_not_reach_the_next_caller(isolated_db):
    db = isolated_db
    conn = db.get_conn()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("INSERT INTO app_settings(key, value) VALUES ('pool-leak', 'x')")
    conn.close()
    assert db.get_app_setting("pool-leak") is None
    with _open(db) as again:
        assert not again.in_transaction


def test_a_stale_second_close_leaves_the_new_holder_alone(isolated_db):
    db = isolated_db
    first = db.get_conn()
    first.close()
    taken, stale_close_done, result = threading.Event(), threading.Event(), {}

    def other_thread():
        conn = db.get_conn()
        result["same"] = conn is first
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("INSERT INTO app_settings(key, value) VALUES ('held', ?)", ('"x"',))
        taken.set()
        stale_close_done.wait(5)
        result["in_transaction"] = conn.in_transaction
        result["pooled"] = conn in db._idle
        conn.commit()
        conn.close()

    t = threading.Thread(target=other_thread)
    t.start()
    assert taken.wait(5)
    first.close()   # the first caller's second close, while the other thread holds it
    stale_close_done.set()
    t.join()
    assert result == {"same": True, "in_transaction": True, "pooled": False}
    assert db.get_app_setting("held") == "x"


def test_a_shortened_busy_timeout_does_not_reach_the_next_caller(isolated_db):
    db = isolated_db
    conn = db.get_conn()
    conn.execute("PRAGMA busy_timeout = 0")
    conn.close()
    with _open(db) as again:
        assert again.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_a_close_from_another_thread_after_the_opener_died_is_safe(isolated_db):
    db = isolated_db
    box = []
    t = threading.Thread(target=lambda: box.append(db.get_conn()))
    t.start()
    t.join()
    box[0].close()
    with _open(db) as again:
        assert again.execute("SELECT 1").fetchone()[0] == 1


def test_reset_library_releases_idle_connections(isolated_db):
    db = isolated_db
    db.get_conn().close()
    [before] = db._idle
    db.reset_library()
    assert before not in db._idle   # the pool may hold a connection to the new file
    with pytest.raises(sqlite3.ProgrammingError):
        sqlite3.Connection.execute(before, "SELECT 1")


def test_changed_connection_state_is_not_handed_on(isolated_db):
    db = isolated_db
    conn = db.get_conn()
    conn.row_factory = None
    conn.close()
    with _open(db) as fresh:
        assert fresh is not conn
        assert fresh.row_factory is sqlite3.Row


def test_a_replaced_library_file_gets_a_fresh_connection(isolated_db):
    db = isolated_db
    conn = db.get_conn()
    conn.close()
    path = db.DB_PATH
    os.replace(path, path + ".old")
    sqlite3.connect(path).close()   # a different file at the same path, as a restore leaves
    with _open(db) as fresh:
        assert fresh is not conn


def test_idle_connections_are_closed_on_request(isolated_db):
    db = isolated_db
    conn = db.get_conn()
    conn.close()
    db.close_idle_connections()
    assert not db._idle
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        pass
    else:
        raise AssertionError("the pooled connection was left open")


def test_another_thread_can_reuse_a_connection(isolated_db):
    db = isolated_db
    db.get_conn().close()
    seen = []

    def work():
        with _open(db) as conn:
            seen.append(conn.execute("SELECT 1").fetchone()[0])

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert seen == [1]

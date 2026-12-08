"""db.get_conn hands closed connections back out: nesting, restore and state leaks must not share one."""
import contextlib
import os
import sqlite3
import threading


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


def test_a_second_close_does_not_close_a_connection_someone_else_holds(isolated_db):
    db = isolated_db
    conn = db.get_conn()
    conn.close()
    taken = db.get_conn()
    assert taken is conn
    conn.close()   # the stale second close from the first caller
    # still usable, though only the first close counted: a real second close would be an error here
    taken.execute("SELECT 1").fetchone()
    taken.close()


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

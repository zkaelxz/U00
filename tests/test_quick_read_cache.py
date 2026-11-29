"""Quick read cache: an entry leaves the disk once past its own age limit."""
import json
import os
import time

from services import quick_read_cache as qrc


def _age(key, days_saved, days_untouched):
    path = qrc._path(key)
    with open(path, encoding="utf-8") as f:
        stored = json.load(f)
    stored["saved_at"] = time.time() - days_saved * 86400
    with open(path, "w", encoding="utf-8") as f:
        json.dump(stored, f)
    then = time.time() - days_untouched * 86400
    os.utime(path, (then, then))
    return path


def test_a_page_entry_past_its_own_limit_is_swept_while_title_memory_stays(isolated_db):
    qrc.put("page", {"pages": 1})
    qrc.put("memory", {"names": {}}, qrc.MEMORY_MAX_AGE_SECONDS)
    page = _age("page", 20, 20)
    memory = _age("memory", 20, 20)
    qrc._sweep()
    assert not os.path.exists(page)
    assert os.path.exists(memory) and qrc.get("memory") == {"names": {}}


def test_a_page_entry_served_lately_is_not_opened_by_the_sweep(isolated_db, monkeypatch):
    qrc.put("page", {"pages": 1})
    page = _age("page", 13, 1)
    opened = []
    monkeypatch.setattr(qrc, "_expired", lambda path, now: opened.append(path) or True)
    qrc._sweep()
    assert opened == [] and os.path.exists(page)


def test_an_unreadable_entry_is_swept_once_untouched_for_the_shortest_limit(isolated_db):
    path = qrc._path("broken")
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    then = time.time() - 15 * 86400
    os.utime(path, (then, then))
    qrc._sweep()
    assert not os.path.exists(path)

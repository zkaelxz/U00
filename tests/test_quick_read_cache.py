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


def test_a_page_entry_served_near_its_limit_goes_once_untouched_for_the_limit(isolated_db):
    qrc.put("fresh", {"pages": 1})
    qrc.put("late", {"pages": 2})
    _age("fresh", 13, 1)
    late = _age("late", 27, 15)
    qrc._sweep()
    assert qrc.get("fresh") == {"pages": 1}
    assert not os.path.exists(late)

def test_an_unreadable_entry_is_swept_once_untouched_for_the_shortest_limit(isolated_db):
    path = qrc._path("broken")
    with open(path, "w", encoding="utf-8") as f:
        f.write("{not json")
    then = time.time() - 15 * 86400
    os.utime(path, (then, then))
    qrc._sweep()
    assert not os.path.exists(path)


CH1 = "https://site.example/manga/some-title/chapter-1/?utm=a"
CH2 = "https://site.example/manga/some-title/chapter-2"
OTHER = "https://site.example/manga/other-title/chapter-1"


def test_clearing_a_chapter_removes_only_its_pages_and_the_address_aliases(isolated_db):
    qrc.put("p1", {"page": 1}, labels=qrc.labels_for(CH1))
    qrc.put("alias1", {"alias": "p1"}, labels=qrc.labels_for(CH1))
    qrc.put("p2", {"page": 2}, labels=qrc.labels_for(CH2))
    qrc.put("o", {"page": 3}, labels=qrc.labels_for(OTHER))
    removed = qrc.clear(chapter_urls=["https://site.example/manga/some-title/chapter-1"])
    assert removed == {"p1", "alias1"}
    assert qrc.get("p1") is None and qrc.get("p2") == {"page": 2} and qrc.get("o") == {"page": 3}


def test_clearing_a_series_removes_every_chapter_of_that_title_only(isolated_db):
    qrc.put("p1", {"page": 1}, labels=qrc.labels_for(CH1))
    qrc.put("p2", {"page": 2}, labels=qrc.labels_for(CH2))
    qrc.put("o", {"page": 3}, labels=qrc.labels_for(OTHER))
    assert qrc.clear(series_urls=[CH2]) == {"p1", "p2"}
    assert qrc.get("o") == {"page": 3}


def test_title_memory_and_unlabelled_entries_survive_a_clear(isolated_db):
    qrc.put("memory", {"names": {}}, qrc.MEMORY_MAX_AGE_SECONDS)
    qrc.put("old", {"page": 9})
    assert qrc.clear(chapter_urls=[CH1], series_urls=[CH1]) == set()
    assert qrc.get("memory") == {"names": {}} and qrc.get("old") == {"page": 9}


def test_the_cache_folder_holds_hashes_not_links(isolated_db):
    qrc.put("p1", {"page": 1}, labels=qrc.labels_for(CH1))
    with open(qrc._path("p1"), encoding="utf-8") as f:
        assert "site.example" not in f.read()


def test_a_chapter_link_with_and_without_www_is_one_chapter():
    assert qrc.chapter_label("https://www.site.example/c/1?x=1") == qrc.chapter_label("https://site.example/c/1/")


def test_the_same_bytes_cached_for_two_chapters_clear_with_either(isolated_db):
    qrc.put("shared", {"x": 1}, labels=qrc.labels_for(CH1))
    qrc.put("shared", {"x": 1}, labels=qrc.labels_for(CH2))
    assert qrc.clear(chapter_urls=[CH1]) == {"shared"}


def test_a_reader_added_to_an_address_entry_reaches_its_page_and_keeps_its_age(isolated_db):
    reader = qrc.reader_label(7)
    qrc.put("page", {"x": 1}, labels=qrc.labels_for(CH1))
    qrc.put("addr", {"alias": "page"}, labels=qrc.labels_for(CH1))
    _age("page", 3, 0)
    qrc.add_labels("addr", [reader])
    assert reader in qrc._labels_of(qrc._path("addr")) and reader in qrc._labels_of(qrc._path("page"))
    assert qrc.stats(reader) == {"bytes": sum(os.path.getsize(qrc._path(k)) for k in ("page", "addr")),
                                 "pages": 2, "oldest_days": 3}
    assert qrc.clear(chapter_urls=[CH1], reader=qrc.reader_label(8)) == set()
    assert qrc.clear_pages(reader=reader) == {"page", "addr"}


def test_stats_count_page_entries_and_the_oldest_age_but_not_title_memory(isolated_db):
    assert qrc.stats() == {"bytes": 0, "pages": 0, "oldest_days": 0}
    qrc.put("old", {"pages": 1}, labels=qrc.labels_for(CH1))
    qrc.put("new", {"pages": 2})
    qrc.put("memory", {"names": {}}, qrc.MEMORY_MAX_AGE_SECONDS)
    _age("old", 6, 0)
    found = qrc.stats()
    assert found["pages"] == 2 and found["oldest_days"] == 6
    assert found["bytes"] == sum(os.path.getsize(qrc._path(k)) for k in ("old", "new"))


def test_clearing_by_age_removes_only_pages_kept_longer_and_all_removes_every_page(isolated_db):
    for key, days in (("a", 9), ("b", 3), ("c", 0)):
        qrc.put(key, {"page": key})
        _age(key, days, 0)
    qrc.put("memory", {"names": {}}, qrc.MEMORY_MAX_AGE_SECONDS)
    assert qrc.clear_pages(older_than_days=5) == {"a"}
    assert qrc.get("b") and qrc.get("c")
    assert qrc.clear_pages() == {"b", "c"}
    assert qrc.get("memory") == {"names": {}}
    assert qrc.stats()["pages"] == 0


def test_a_corrupt_entry_is_a_miss_and_logged_but_a_missing_one_is_silent(isolated_db, caplog):
    with caplog.at_level("WARNING", logger=qrc.log.name):
        assert qrc.get("never-saved") is None
        assert caplog.text == ""
        qrc.put("bad", {"pages": 1})
        with open(qrc._path("bad"), "w", encoding="utf-8") as f:
            f.write("{not json")
        assert qrc.get("bad") is None
    assert "unreadable" in caplog.text


def test_the_size_cap_evicts_pages_not_title_memory(isolated_db, monkeypatch):
    qrc.put("memory", {"names": {}}, qrc.MEMORY_MAX_AGE_SECONDS)
    qrc.put("page", {"pages": 1})
    memory = _age("memory", 0, 0)
    page = _age("page", 0, 0)
    os.utime(memory, (time.time() - 1000,) * 2)   # the oldest file, so a plain oldest-first sweep would take it
    monkeypatch.setattr(qrc, "MAX_BYTES", os.path.getsize(memory))
    qrc._sweep()
    assert os.path.exists(memory) and not os.path.exists(page)


def test_a_novel_part_served_from_the_cache_becomes_the_second_readers_to_clear(isolated_db, monkeypatch):
    from services import extension_bridge_service as bridge, page_server
    calls = []
    monkeypatch.setattr(page_server, "translate_text_block",
                        lambda text, *a, **kw: calls.append(text) or {"translated_text": "Hello"})
    payload = {"text": "你好", "store": False}
    bridge.run_text(payload, principal={"user_id": 1})
    assert qrc.clear_pages(reader=qrc.reader_label(2)) == set()
    assert bridge.run_text(payload, principal={"user_id": 2})["cached"] is True and len(calls) == 1
    assert len(qrc.clear_pages(reader=qrc.reader_label(2))) == 1


def test_stats_leave_read_entries_out(isolated_db):
    qrc.put("page", {"pages": 1})
    qrc.put(qrc.READ_PREFIX + "one", {"read_regions": []})
    stats = qrc.stats()
    assert stats["pages"] == 1
    assert stats["bytes"] == sum(os.path.getsize(os.path.join(qrc._dir(), n)) for n in os.listdir(qrc._dir()))


def test_the_size_cap_drops_finished_pages_before_reads_even_when_the_read_is_older(isolated_db, monkeypatch):
    qrc.put(qrc.READ_PREFIX + "one", {"read_regions": []})
    qrc.put("page", {"pages": 1})
    read = _age(qrc.READ_PREFIX + "one", 0, 0)
    page = _age("page", 0, 0)
    os.utime(read, (time.time() - 1000,) * 2)
    monkeypatch.setattr(qrc, "MAX_BYTES", os.path.getsize(read))
    qrc._sweep()
    assert os.path.exists(read) and not os.path.exists(page)


def test_clearing_a_chapter_or_all_pages_removes_its_read_entries_too(isolated_db):
    url = "https://example.com/series/chapter-1"
    other = "https://example.com/series/chapter-2"
    qrc.put(qrc.READ_PREFIX + "one", {"read_regions": []}, labels=qrc.labels_for(url))
    qrc.put(qrc.READ_PREFIX + "two", {"read_regions": []}, labels=qrc.labels_for(other))
    qrc.put("page", {"pages": 1}, labels=qrc.labels_for(url))
    assert qrc.clear([url]) == {"page"}   # the count is of pages, not of the reads that go with them
    assert qrc.get(qrc.READ_PREFIX + "one") is None
    assert qrc.get(qrc.READ_PREFIX + "two") is not None
    # The count of cleared pages never includes reads.
    assert qrc.clear_pages() == set()
    assert qrc.get(qrc.READ_PREFIX + "two") is None


def test_equal_versions_keep_the_one_value_key_so_cached_chapters_stay_valid(monkeypatch):
    monkeypatch.setattr(qrc, "READ_VERSION", "4")
    monkeypatch.setattr(qrc, "DRAW_VERSION", "4")
    assert qrc.pipeline_version() == "4"
    monkeypatch.setattr(qrc, "DRAW_VERSION", "5")
    assert qrc.pipeline_version() == "4/5" and qrc.read_version() == "4"


def test_a_members_clear_takes_their_kept_reads_and_leaves_others(isolated_db):
    me, other = qrc.reader_label(1), qrc.reader_label(2)
    qrc.put(qrc.READ_PREFIX + "mine", {"read_regions": []}, labels=[me])
    qrc.put(qrc.READ_PREFIX + "theirs", {"read_regions": []}, labels=[other])
    assert qrc.stats(reader=me)["pages"] == 0 and qrc.stats(reader=me)["bytes"] > 0
    assert qrc.clear_pages(reader=me) == set()
    assert qrc.get(qrc.READ_PREFIX + "mine") is None
    assert qrc.get(qrc.READ_PREFIX + "theirs") is not None


class TestPageWithALeftOutLine:
    GAP = ["warning", "1 line still had no translation after a retry"]

    def _page(self, notes):
        return {"width": 10, "height": 10, "regions": [], "untranslated_lines": 1, "notes": [notes]}

    def test_a_page_the_retry_could_not_finish_is_kept_on_its_second_try(self, isolated_db):
        from services import extension_bridge_service as bridge
        bridge._gap_tries.clear()
        bridge._remember_quick_read("gap-page", self._page(self.GAP))
        bridge._remember_on_disk("gap-page", None, self._page(self.GAP), "")
        assert bridge._cached_quick_read("gap-page") is None and qrc.get("gap-page") is None
        bridge._remember_quick_read("gap-page", self._page(self.GAP))
        bridge._remember_on_disk("gap-page", None, self._page(self.GAP), "")
        assert bridge._cached_quick_read("gap-page") and qrc.get("gap-page")

    def test_a_failed_translation_is_never_kept(self, isolated_db):
        from services import extension_bridge_service as bridge
        bridge._gap_tries.clear()
        failed = ["warning", "translation failed (timeout); the source text below was still read"]
        for _ in range(4):
            bridge._remember_quick_read("failed-page", self._page(failed))
            bridge._remember_on_disk("failed-page", None, self._page(failed), "")
        assert bridge._cached_quick_read("failed-page") is None and qrc.get("failed-page") is None

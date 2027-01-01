"""tools/seed_youtube_watch_title.py never writes a library it wasn't pointed at, and makes a Watch-ready title."""
import importlib.util
import os
import sys

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "seed_youtube_watch_title", os.path.join(os.path.dirname(__file__), "..", "tools", "seed_youtube_watch_title.py"))
seed = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(seed)


def test_refuses_without_its_own_data_folder(monkeypatch, capsys):
    monkeypatch.delenv("BAIHE_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "argv", ["seed", "https://youtu.be/abcdefghijk"])
    assert seed.main() == 2
    assert "BAIHE_DATA_DIR" in capsys.readouterr().out


def test_refuses_a_link_that_is_not_one_youtube_video(isolated_db, monkeypatch, capsys):
    monkeypatch.setenv("BAIHE_DATA_DIR", "set")
    monkeypatch.setattr(sys, "argv", ["seed", "https://video.example/watch?v=abcdefghijk"])
    assert seed.main() == 2
    assert "one YouTube video" in capsys.readouterr().out


def test_makes_a_title_with_timestamp_lines_and_the_video_id(isolated_db, monkeypatch, capsys):
    from services import reader_service
    monkeypatch.setenv("BAIHE_DATA_DIR", "set")
    monkeypatch.setattr(sys, "argv", ["seed", "https://youtu.be/abcdefghijk", "--minutes", "1"])
    monkeypatch.setattr(seed, "_silent_audio", lambda path, seconds: False)
    assert seed.main() == 0
    drama_id = int(capsys.readouterr().out.split("#")[1].split(".")[0])
    lines = isolated_db.get_lines(drama_id)
    assert len(lines) == 6
    assert getattr(lines[1], "en", None) == "Line 2: 0:10 to 0:20"
    assert reader_service.get_media_availability(drama_id)["external_video"] == {"kind": "youtube", "id": "abcdefghijk"}

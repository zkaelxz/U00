"""Startup dependency warnings: fakes only, no real torch/GPU/deno."""
import datetime
import types

import pytest

import diagnostics
import diagnostics_torch


def _versions(monkeypatch, **installed):
    monkeypatch.setattr(diagnostics, "get_installed_version",
                        lambda name: installed.get(name))


def test_ytdlp_old_and_fresh(monkeypatch):
    monkeypatch.setattr("dependency_updates.required_min_versions", lambda *a, **k: {})
    _versions(monkeypatch, **{"yt-dlp": "2026.1.1"})
    assert diagnostics._warn_ytdlp_old(datetime.date(2026, 4, 2))  # 91 days
    assert diagnostics._warn_ytdlp_old(datetime.date(2026, 3, 31)) is None
    _versions(monkeypatch, **{"yt-dlp": "2026.01.01.123456"})  # nightly suffix
    assert diagnostics._warn_ytdlp_old(datetime.date(2026, 6, 1))
    _versions(monkeypatch)
    assert diagnostics._warn_ytdlp_old() is None


def test_ytdlp_below_the_apps_floor_warns_even_when_recent(monkeypatch):
    monkeypatch.setattr("dependency_updates.required_min_versions",
                        lambda *a, **k: {"yt-dlp": "2026.12.6"})
    _versions(monkeypatch, **{"yt-dlp": "2026.10.26"})
    msg = diagnostics._warn_ytdlp_old(datetime.date(2026, 12, 24))  # 59 days, under the age limit
    assert msg and "2026.12.6" in msg and "Update these" in msg
    _versions(monkeypatch, **{"yt-dlp": "2026.12.12"})
    assert diagnostics._warn_ytdlp_old(datetime.date(2026, 12, 24)) is None


@pytest.mark.parametrize("out,warn", [("deno 2.1.4 (stable)\nv8 13", True),
                                      ("deno 2.3.0 (stable)", False),
                                      ("deno 10.0.0", False), ("garbage", False)])
def test_deno_version(monkeypatch, out, warn):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda n: "/x/deno")
    monkeypatch.setattr(diagnostics.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout=out))
    assert bool(diagnostics._warn_deno_old()) is warn


def test_deno_absent(monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda n: None)
    assert diagnostics._warn_deno_old() is None


@pytest.mark.parametrize("pyannote,gpu,warn", [
    ("4.0.1", {"available": True, "vram_total_gb": 8.0}, True),
    ("4.0.1", {"available": True, "vram_total_gb": 12.0}, False),
    ("4.0.1", {"available": True, "vram_total_gb": 11.76}, False),   # a 12 GB RTX 3080 Ti as PyTorch reports it
    ("4.0.1", {"available": True, "vram_total_gb": 10.7}, True),    # an 11 GB card
    ("4.0.1", {"available": False, "message": "no gpu"}, False),
    ("3.3.2", {"available": True, "vram_total_gb": 8.0}, False),
    (None, {"available": True, "vram_total_gb": 8.0}, False)])
def test_low_vram_pyannote(monkeypatch, pyannote, gpu, warn):
    _versions(monkeypatch, **({"pyannote.audio": pyannote} if pyannote else {}))
    monkeypatch.setattr(diagnostics_torch, "get_gpu_status_isolated", lambda: gpu)
    assert bool(diagnostics._warn_low_vram_pyannote()) is warn


def test_startup_warnings_never_raise(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("C:\\secret\\path")
    monkeypatch.setattr(diagnostics, "get_installed_version", boom)
    monkeypatch.setattr(diagnostics.shutil, "which", boom)
    monkeypatch.setattr(diagnostics_torch, "get_gpu_status_isolated", boom)
    assert diagnostics.startup_warnings() == []


def test_startup_warnings_collects(monkeypatch):
    monkeypatch.setattr(diagnostics.shutil, "which", lambda n: None)
    monkeypatch.setattr(diagnostics.platform, "system", lambda: "Linux")
    _versions(monkeypatch, **{"yt-dlp": "2020.01.01"})
    assert len(diagnostics.startup_warnings()) == 1
    assert not hasattr(diagnostics, "_warn_qwen_transformers")


def test_warnings_quote_the_limits_they_check(monkeypatch):
    """Each message names the limit its check uses, so moving a limit can't leave stale text."""
    _versions(monkeypatch, **{"yt-dlp": "2026.1.1", "pyannote.audio": "4.0.1"})
    monkeypatch.setattr("dependency_updates.required_min_versions", lambda *a, **k: {})
    monkeypatch.setattr(diagnostics, "YTDLP_STALE_DAYS", 180)
    assert "6 months" in diagnostics._warn_ytdlp_old(datetime.date(2026, 12, 1))
    monkeypatch.setattr(diagnostics, "DENO_MIN_VERSION", (2, 5))
    monkeypatch.setattr(diagnostics.shutil, "which", lambda n: "/x/deno")
    monkeypatch.setattr(diagnostics.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(stdout="deno 2.4.0"))
    assert "older than 2.5" in diagnostics._warn_deno_old()
    monkeypatch.setattr(diagnostics, "PYANNOTE_MIN_VRAM_GB", 16)
    monkeypatch.setattr(diagnostics_torch, "get_gpu_status_isolated",
                        lambda: {"available": True, "vram_total_gb": 12.0})
    assert "less than 16 GB" in diagnostics._warn_low_vram_pyannote()

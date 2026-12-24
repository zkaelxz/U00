"""The free-RAM floor heavy developer and benchmark runs wait on."""
import pytest

import memory_headroom


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def ram(monkeypatch):
    """Sets the free RAM readings in GB (the last one repeats) with the floor at its default."""
    monkeypatch.delenv(memory_headroom.MIN_FREE_RAM_ENV, raising=False)
    monkeypatch.delenv(memory_headroom.RAM_WAIT_ENV, raising=False)
    monkeypatch.setattr(memory_headroom, "time", _Clock())
    readings = []

    def read(memory, at_load=False):
        gb = readings.pop(0) if len(readings) > 1 else readings[0]
        return None if gb is None else (32 * 1024, gb * 1024)

    monkeypatch.setattr(memory_headroom, "read_memory_mb", read)

    def set_readings(*gb):
        readings[:] = gb
    return set_readings


def _wait(**kwargs):
    said, released = [], []
    memory_headroom.wait_for_free_ram("case 1", say=said.append, release=lambda: released.append(True), **kwargs)
    return said, released


@pytest.mark.parametrize("free", [4.0, 20.0, None])
def test_enough_or_unreadable_ram_does_nothing(ram, isolated_db, free):
    ram(free)
    assert _wait() == ([], [])


def test_dropping_cached_models_can_be_enough(ram, isolated_db):
    ram(2.0, 6.0)
    assert _wait() == ([], [True])


def test_waits_then_continues_and_says_so(ram, isolated_db):
    ram(2.0, 2.0, 2.0, 5.0)
    said, _ = _wait()
    assert said == ["RAM floor: 2.0 GB free, under 4.0 GB; waiting up to 10 min before case 1.",
                    "RAM floor: 5.0 GB free; continuing with case 1."]


def test_stops_when_the_wait_runs_out(ram, isolated_db):
    ram(1.0)
    with pytest.raises(memory_headroom.LowRamError, match="stopping before case 1; still only 1.0 GB"):
        _wait()
    assert memory_headroom.time.now == 600


def test_cancel_ends_the_wait(ram, isolated_db):
    ram(1.0)
    _wait(cancelled=lambda: True)
    assert memory_headroom.time.now == 0


@pytest.mark.parametrize("value,low_at_3gb", [("0", False), ("2", False), ("8", True), ("nonsense", True)])
def test_the_floor_comes_from_the_environment(ram, isolated_db, monkeypatch, value, low_at_3gb):
    monkeypatch.setenv(memory_headroom.MIN_FREE_RAM_ENV, value)
    monkeypatch.setenv(memory_headroom.RAM_WAIT_ENV, "0")
    ram(3.0)
    if low_at_3gb:
        with pytest.raises(memory_headroom.LowRamError):
            _wait()
    else:
        assert _wait() == ([], [])

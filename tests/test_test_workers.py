"""`-n auto` starts only as many test workers as fit beside the RAM kept free."""

from tests.conftest import KEEP_FREE_MB, PER_WORKER_MB, auto_worker_count


def test_workers_fit_in_the_ram_above_the_keep_free_floor():
    available = KEEP_FREE_MB + 3 * PER_WORKER_MB + 100
    assert auto_worker_count(16, available, on_ci=False) == 3


def test_never_more_workers_than_cpus():
    assert auto_worker_count(4, KEEP_FREE_MB + 40 * PER_WORKER_MB, on_ci=False) == 4


def test_one_worker_when_free_ram_is_at_or_under_the_floor():
    assert auto_worker_count(8, KEEP_FREE_MB, on_ci=False) == 1
    assert auto_worker_count(8, 1024, on_ci=False) == 1


def test_ci_and_unreadable_ram_keep_xdists_own_count():
    assert auto_worker_count(8, 1024, on_ci=True) is None
    assert auto_worker_count(8, None, on_ci=False) is None

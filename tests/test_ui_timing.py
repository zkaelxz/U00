"""tools/ui_timing.py: refuses the live ports and prints a table from a throw-away library."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import ui_timing  # noqa: E402


@pytest.mark.parametrize("port", ["8600", "8610"])
def test_live_ports_are_refused(port):
    with pytest.raises(SystemExit):
        ui_timing.Client(port)


def test_synthetic_library_prints_a_table(isolated_db):
    out = ui_timing.library_synthetic(12, 5)
    assert "12 titles x 5 lines" in out
    assert "| List with progress |" in out
    assert out.count("\n| ") >= 6

"""constraints.txt exact pins must match installer/wheels.lock.txt."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _pins(path, pattern):
    lines = path.read_text(encoding="utf-8").splitlines()
    return {m.group(1).lower().replace("_", "-"): m.group(2)
            for m in (re.match(pattern, line) for line in lines) if m}


def test_exact_constraint_pins_equal_the_installer_lock():
    constraints = _pins(ROOT / "constraints.txt", r"^([A-Za-z0-9_.\-]+)==([^\s#]+)")
    lock = _pins(ROOT / "installer" / "wheels.lock.txt", r"^([A-Za-z0-9_.\-]+)==([^\s\\]+)")
    assert {"fastapi", "pydantic", "starlette", "python-multipart", "uvicorn"} <= set(constraints)
    wrong = {n: (v, lock.get(n)) for n, v in constraints.items() if lock.get(n) != v}
    assert not wrong, f"constraints.txt vs installer/wheels.lock.txt (constraints, lock): {wrong}"


def test_av_is_capped_below_19():
    text = (ROOT / "constraints.txt").read_text(encoding="utf-8")
    assert re.search(r"^av<19\b", text, re.MULTILINE)


def test_rfdetr_stays_on_the_versions_that_load_the_koharu_checkpoint():
    """The strict load of the real checkpoint passed on 1.7.0 and 1.7.1 and failed on each of 1.8.0,
    1.8.3, 1.9.0, 1.12.1 and 1.13.2. The checkpoint is too big for CI, so raise the cap only after
    loading it on the new version. Retire this when a checkpoint for a newer rfdetr is pinned."""
    from dependency_updates import constraint_specifiers

    allowed = constraint_specifiers(str(ROOT))["rfdetr"][0]
    tried = ["1.6.5", "1.7.0", "1.7.1", "1.8.0", "1.8.3", "1.9.0", "1.12.1", "1.13.2", "1.14.0"]
    assert [v for v in tried if v in allowed] == ["1.7.0", "1.7.1"]


def test_faster_whisper_decodes_a_wav(tmp_path):
    import wave

    pytest.importorskip("faster_whisper")
    from faster_whisper.audio import decode_audio

    path = tmp_path / "tiny.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    audio = decode_audio(str(path), sampling_rate=16000)
    assert len(audio) == 1600

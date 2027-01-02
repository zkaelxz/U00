"""Tests for the Watch page's dragged-box read: the box maths, the refusals, and that nothing is stored."""
import io

import pytest

pytest.importorskip("PIL")
from PIL import Image

from lib.errors import InvalidInputError
from services import watch_area_service as svc


def test_box_must_be_inside_and_not_tiny():
    with pytest.raises(InvalidInputError):
        svc._box({"x": 0.1, "y": 0.1, "w": 0.001, "h": 0.5})
    with pytest.raises(InvalidInputError):
        svc._box({"x": 1.2, "y": 0.1, "w": 0.2, "h": 0.2})
    with pytest.raises(InvalidInputError):
        svc._box({"x": "a"})


def test_box_is_clipped_at_the_frame_edge():
    assert svc._box({"x": 0.9, "y": 0.5, "w": 0.5, "h": 0.2}) == (0.9, 0.5, pytest.approx(0.1), 0.2)


def test_regions_come_back_as_fractions_of_the_whole_frame(monkeypatch):
    png = io.BytesIO()
    Image.new("RGB", (100, 100)).save(png, "PNG")
    # Box at (20%,40%) of a 1000x500 frame, read at 2x.
    monkeypatch.setattr(svc, "cropped_read_picture", lambda *_: (png.getvalue(), (200, 200, 2.0, 1000, 500)))
    seen = {}

    def fake_run(payload, images, principal=None):
        seen["payload"] = payload
        return {"pages": [{"regions": [
            {"x": 20, "y": 10, "w": 100, "h": 40, "translated_text": "Hello", "reading_order": 1},
            {"x": 0, "y": 0, "w": 10, "h": 10, "translated_text": "Sign", "left_alone": True}]}]}
    monkeypatch.setattr(svc.extension_bridge_service, "run_images", fake_run)
    out = svc.translate_area(1, 5.0, {"x": 0.2, "y": 0.4, "w": 0.3, "h": 0.3})
    assert seen["payload"]["screen"] is True and seen["payload"]["store"] is False  # nothing is kept
    assert out["regions"] == [{"english": "Hello", "x": pytest.approx(0.21), "y": pytest.approx(0.41),
                               "w": pytest.approx(0.05), "h": pytest.approx(0.04)}]


def test_real_frame_is_cut_and_cropped(monkeypatch, tmp_path):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg is not installed")
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=320x180:d=1:r=5",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    monkeypatch.setattr(svc.media_playback_service, "resolve_media", lambda *_: (str(video), "video/mp4"))
    data, (left, top, scale, fw, fh) = svc.cropped_read_picture(1, 0.2, (0.25, 0.5, 0.5, 0.25))
    assert (fw, fh) == (320, 180) and (left, top) == (80, 90)
    crop = Image.open(io.BytesIO(data))
    assert crop.width == svc.MIN_READ_WIDTH and scale == svc.MIN_READ_WIDTH / 160
    assert crop.getpixel((5, 5))[0] > 200

"""
tests/test_media_playback_service.py -- Review & edit's playback helpers in
services/media_playback_service.py (moved out of tabs/workspace_tab.py): the
burned-subtitle preview's ffmpeg call. No Streamlit or tabs import.
"""
import os

import pytest

import video_export as ve

# ------------------------------------------------------- burned preview clip

class TestBurnPreview:
    def test_render_preview_clip_trims_and_burns_the_ass_file(self, monkeypatch):
        cmds = []
        monkeypatch.setattr(ve.subprocess, "run", lambda cmd, **k: cmds.append(cmd))
        ve.render_preview_clip("/v.mp4", "[Script Info]", "/out.mp4", 10.5, 17.25)
        cmd = cmds[0]
        assert cmd[cmd.index("-ss") + 1] == "10.5"
        assert float(cmd[cmd.index("-t") + 1]) == pytest.approx(6.75)
        vf = cmd[cmd.index("-vf") + 1]
        assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
        assert vf.startswith("subtitles='") and "force_style" not in vf and "crop" not in vf

    def test_ass_tempfile_is_cleaned_up_even_on_failure(self, monkeypatch):
        seen = []

        def failing(cmd, **k):
            seen.append(cmd[cmd.index("-vf") + 1].split("'")[1].replace("\\:", ":"))
            raise RuntimeError("ffmpeg failed")
        monkeypatch.setattr(ve.subprocess, "run", failing)
        with pytest.raises(RuntimeError):
            ve.render_preview_clip("/v.mp4", "x", "/out.mp4", 0, 1)
        assert seen and not os.path.exists(seen[0])

# ------------------------------------------------------- per-line audio clip

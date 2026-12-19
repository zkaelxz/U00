"""
audio_extract.py -- ffmpeg helpers that pull a whole audio track out of a video
or cut a short slice out of an audio file.
"""

import contextlib
import os
import subprocess

import storage
import video_export
from lib.no_window import NO_WINDOW


# Pulling the audio out of a multi-hour video; only stops a hung ffmpeg.
EXTRACT_AUDIO_TIMEOUT_SECONDS = 4 * 3600


class FfmpegError(subprocess.CalledProcessError):
    """ffmpeg failed. str() is fixed text because the default one carries the
    whole command, with absolute media and temp paths, and job errors store str(exc)."""

    def __str__(self):
        return f"ffmpeg failed (exit code {self.returncode})"


class FfmpegTimeout(subprocess.TimeoutExpired):
    """ffmpeg ran past its limit; str() leaves out the command for the same reason."""

    def __str__(self):
        return f"ffmpeg timed out after {self.timeout:g} seconds"


def _run_ffmpeg(cmd, timeout):
    try:
        return subprocess.run(cmd, check=True, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.CalledProcessError as exc:
        raise FfmpegError(exc.returncode, ["ffmpeg"]) from None
    except subprocess.TimeoutExpired as exc:
        raise FfmpegTimeout(["ffmpeg"], exc.timeout) from None


def extract_audio_from_video(video_path: str, out_path: str):
    """Pulls the audio track out of a video file via ffmpeg, so the
    same timing/alignment pipeline can run on it as on audio-only files."""
    _run_ffmpeg(video_export.extract_audio_cmd(video_path, out_path), EXTRACT_AUDIO_TIMEOUT_SECONDS)
    return out_path


# libsndfile reads these; anything else (m4a/AAC, mp3 on older builds, opus) it can't decode.
SNDFILE_EXTENSIONS = (".wav", ".flac")


@contextlib.contextmanager
def sndfile_readable(audio_path: str):
    """Yields a path soundfile can read: audio_path itself for wav/flac, else a
    temporary 16 kHz mono wav decoded with ffmpeg and removed on exit. Uploaded
    audio keeps its own container (an .m4a is stored as source.m4a)."""
    if audio_path.lower().endswith(SNDFILE_EXTENSIONS):
        yield audio_path
        return
    tmp = storage.new_partial_file("sndfile_wav", suffix=".wav")
    try:
        extract_audio_from_video(audio_path, tmp)
        yield tmp
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)


# A line-sized slice takes well under a second; this only stops a hung ffmpeg.
SLICE_TIMEOUT_SECONDS = 120.0


def extract_audio_slice(audio_path: str, start: float, end: float, out_path: str,
                        timeout: float = SLICE_TIMEOUT_SECONDS):
    """Cuts a [start, end) slice of audio via ffmpeg. Shared by
    forced_align.py (per-chunk forced alignment) and asr_backend.py
    (per-segment Qwen3-ASR re-transcription), both of which need to hand
    a short audio clip to a model that only accepts a few minutes at a
    time, rather than the whole file. `timeout` (seconds, default
    SLICE_TIMEOUT_SECONDS; None disables it) raises
    subprocess.TimeoutExpired if ffmpeg runs longer."""
    start = max(start, 0.0)
    # -ss before -i seeks in the input; after it ffmpeg decodes everything up to
    # `start` for every slice, which grows quadratically over a long file.
    cmd = ["ffmpeg", "-y", "-ss", str(start), *video_export.local_input(), "-i", audio_path,
           "-t", str(max(end - start, 0.0)),
           "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", out_path]
    _run_ffmpeg(cmd, timeout)
    return out_path


# One channel or the channel check of a Lab clip; Lab clips are minutes long, this only stops a hung ffmpeg.
CHANNEL_TIMEOUT_SECONDS = 600.0


def extract_channel(audio_path: str, channel: int, out_path: str,
                    timeout: float = CHANNEL_TIMEOUT_SECONDS):
    """One channel (0 left, 1 right) of a stereo file as the 16 kHz mono wav the transcribers read,
    for hearing each ear on its own where the usual mix could bury a quiet side."""
    cmd = ["ffmpeg", "-y", *video_export.local_input(), "-i", audio_path, "-vn",
           "-af", f"pan=mono|c0=c{int(channel)}", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", out_path]
    _run_ffmpeg(cmd, timeout)
    return out_path


def read_two_channels_pcm(audio_path: str, rate: int, max_seconds: float,
                          timeout: float = CHANNEL_TIMEOUT_SECONDS) -> bytes:
    """The first two channels of the file's first max_seconds as interleaved 16-bit little-endian
    samples at `rate`, high-passed so low rumble doesn't count as speech energy."""
    cmd = ["ffmpeg", *video_export.local_input(), "-i", audio_path, "-vn", "-t", str(max_seconds),
           "-af", "pan=stereo|c0=c0|c1=c1,highpass=f=150", "-ar", str(int(rate)),
           "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    return _run_ffmpeg(cmd, timeout).stdout

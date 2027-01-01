"""Dev-only: makes one test title whose picture stays on a YouTube video, in a test copy's own data folder.

A YouTube download may be refused without a login, so this gives the Watch page a title without one. The lines are
timestamps ("0:40 to 0:50") so the highlighted line can be checked against the video's own clock by eye.
Refuses to run unless BAIHE_DATA_DIR is set, so it can never write the live library.

    set BAIHE_DATA_DIR=D:\\baihe-test
    python tools\\seed_youtube_watch_title.py "https://www.youtube.com/watch?v=..." --minutes 30
"""
import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

STEP = 10  # seconds per line


def _clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def _silent_audio(path: str, seconds: int) -> bool:
    """A silent file, so the title also has sound to fall back to; False when there is no ffmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", str(seconds), path]
    return subprocess.run(cmd, check=False, timeout=120).returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("link", help="a link to one public YouTube video")
    parser.add_argument("--minutes", type=int, default=30, help="how far the lines run (default 30)")
    args = parser.parse_args()
    if not os.environ.get("BAIHE_DATA_DIR"):
        print("Set BAIHE_DATA_DIR to the test copy's own folder first: this would otherwise write the live library.")
        return 2
    import db
    from core import Line
    from services import url_media_service
    video_id = url_media_service.youtube_video_id(args.link)
    if video_id is None:
        print("That is not a link to one YouTube video.")
        return 2
    db.init_db()
    seconds = max(1, args.minutes) * 60
    drama = db.create_drama(content_mode="audio_drama", source_language="ja", title_en="YouTube watch test", title_zh="YouTube watch test")
    folder = db.drama_dir(drama["id"] if isinstance(drama, dict) else drama)
    drama_id = drama["id"] if isinstance(drama, dict) else drama
    os.makedirs(folder, exist_ok=True)
    fields = {"external_video_id": video_id}
    if _silent_audio(os.path.join(folder, "source.flac"), seconds):
        fields["audio_filename"] = "source.flac"
    db.update_drama(drama_id, **fields)
    lines = [Line(idx=i, start=float(i * STEP), end=float(i * STEP + STEP), zh=f"テスト {i}",
                  en=f"Line {i + 1}: {_clock(i * STEP)} to {_clock(i * STEP + STEP)}") for i in range(seconds // STEP)]
    db.save_lines(drama_id, lines)
    print(f"Made title #{drama_id}. Open #/watch/{drama_id} in the test copy.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

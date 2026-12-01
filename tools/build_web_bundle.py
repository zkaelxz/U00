"""tools/build_web_bundle.py -- zips the built web app (frontend/dist) into a content pack file.

    cd frontend && npm run build        # writes dist/api-schema.sha
    python tools/build_web_bundle.py --version 4 --out BaiheStudio-Content-4.zip [--min-app 0.3.0]

Then sign and publish the pack as in docs/runbook.md, "Content packs". A bundle only works on a server whose
shipped screens carry the same api-schema.sha, so build it from the commit the installed app was built from
(or a later one that did not change the API).
"""
import argparse
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import web_bundle_service as wb  # noqa: E402
from tools.build_content_pack import build_pack  # noqa: E402


def zip_dist(dist: Path, out: Path) -> Path:
    if not (dist / wb.STAMP_NAME).is_file():
        raise SystemExit(f"{dist / wb.STAMP_NAME} is missing: build the frontend with npm run build first.")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(dist.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(dist).as_posix())
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build a content pack carrying the web app.")
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--dist", default=str(ROOT / "frontend" / "dist"))
    parser.add_argument("--min-app")
    parser.add_argument("--max-app")
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory() as tmp:
        bundle = zip_dist(Path(args.dist), Path(tmp) / "web-bundle.zip")
        if bundle.stat().st_size > wb.MAX_BUNDLE_BYTES:
            raise SystemExit("The bundle is over the size limit.")
        print(build_pack(Path(args.out), args.version, {wb.KIND: bundle}, args.min_app, args.max_app))
    return 0


if __name__ == "__main__":
    sys.exit(main())

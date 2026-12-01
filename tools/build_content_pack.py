"""tools/build_content_pack.py -- builds BaiheStudio-Content-<n>.zip (docs/runbook.md, "Content packs").

    python tools/build_content_pack.py --out BaiheStudio-Content-3.zip --version 3 \
        --file model_registry=services/model_registry.json [--min-app 0.2.5]

Sign the zip afterwards with `python tools/release_signing.py sign BaiheStudio-Content-3.zip`, then
publish the zip, its .sha256 and its .sig on the `content-pack` pre-release.
"""
import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import content_pack_service as cps  # noqa: E402


def build_pack(out: Path, pack_version: int, files: dict, min_app: str | None = None,
               max_app: str | None = None) -> Path:
    """`files` maps a kind to the path of its file."""
    entries, blobs = [], {}
    for kind, path in files.items():
        data = Path(path).read_bytes()
        name = Path(path).name
        entries.append({"kind": kind, "name": name, "sha256": hashlib.sha256(data).hexdigest(),
                        "size": len(data)})
        blobs[name] = data
    manifest = {"schema": cps.SCHEMA, "pack_version": pack_version, "min_app_version": min_app,
                "max_app_version": max_app, "files": entries}
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(cps.MANIFEST_NAME, json.dumps(manifest, indent=1))
        for name, data in blobs.items():
            zf.writestr("files/" + name, data)
    return Path(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build the content pack zip.")
    parser.add_argument("--out", required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--file", action="append", default=[], metavar="KIND=PATH")
    parser.add_argument("--min-app")
    parser.add_argument("--max-app")
    args = parser.parse_args(argv)
    files = dict(item.split("=", 1) for item in args.file)
    print(build_pack(Path(args.out), args.version, files, args.min_app, args.max_app))
    return 0


if __name__ == "__main__":
    sys.exit(main())

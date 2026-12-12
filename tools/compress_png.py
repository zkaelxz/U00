"""Shrinks the user guide's PNGs in docs/images/ to a 128-colour palette so each stays small in the repo."""

import sys
from pathlib import Path

from PIL import Image

LIMIT = 150_000


def main(folder: str = "docs/images") -> int:
    for path in sorted(Path(folder).glob("*.png")):
        Image.open(path).convert("RGB").quantize(128).save(path, optimize=True)
        size = path.stat().st_size
        print(f"{path.name}: {size // 1000} KB")
        if size > LIMIT:
            print("  over the limit", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

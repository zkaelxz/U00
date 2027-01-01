"""FuseAlign word-level forced aligner, vendored from Zyphra/fusealign-multilingual at commit 3f11097b (Apache-2.0, see LICENSE).

Only change: load_aligner takes a checkpoint path and never downloads (fuse_retime fetches the pinned weights)."""

from . import aligner, longform, model, text_encoder, vad  # noqa: F401  (submodules stay importable as fusealign.x)
from .aligner import SAMPLE_RATE, FuseAlignAligner, WordAlignment, load_aligner
from .longform import fill_unplaced, guide_words
from .model import FuseAlign, FuseAlignArgs
from .text_encoder import DiaTextEncoder

__all__ = [
    "SAMPLE_RATE",
    "DiaTextEncoder",
    "FuseAlign",
    "FuseAlignAligner",
    "FuseAlignArgs",
    "WordAlignment",
    "fill_unplaced",
    "guide_words",
    "load_aligner",
]

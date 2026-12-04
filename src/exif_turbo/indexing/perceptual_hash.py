from __future__ import annotations

import math
import stat
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from ..i18n import _
from ..utils.preview_render import render_preview
from .exact_duplicates import FileIdentity
from .image_utils import is_video_file

_SIZE = 32
_LOW_FREQUENCY = 8
PERCEPTUAL_HASH_VERSION = "oriented-dct63-v1"
_DCT = np.array(
    [
        [
            math.cos(math.pi * (2 * column + 1) * row / (2 * _SIZE))
            for column in range(_SIZE)
        ]
        for row in range(_LOW_FREQUENCY)
    ],
    dtype=np.float64,
)


@dataclass(frozen=True)
class PerceptualHash:
    value: int
    identity: FileIdentity

    def distance(self, other: PerceptualHash) -> int:
        return (self.value ^ other.value).bit_count()


def perceptual_hash(path: Path) -> PerceptualHash:
    """Hash the oriented visual structure of a still image."""
    if is_video_file(path):
        raise ValueError(_("Perceptual hashing is not supported for video: {path}").format(path=path))
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(_("Not a regular file: {path}").format(path=path))
    identity = FileIdentity.from_stat(before)
    with render_preview(str(path), 256) as preview:
        gray = preview.convert("L")
        try:
            reduced = gray.resize((_SIZE, _SIZE), Image.Resampling.LANCZOS)
            try:
                pixels = np.asarray(reduced, dtype=np.float64)
                coefficients = _DCT @ pixels @ _DCT.T
            finally:
                reduced.close()
        finally:
            gray.close()
    if FileIdentity.from_stat(path.stat()) != identity:
        raise ValueError(_("File changed while computing perceptual hash: {path}").format(path=path))
    coefficients = coefficients.flatten()[1:]
    median = float(np.median(coefficients))
    result = 0
    for coefficient in coefficients:
        result = (result << 1) | int(coefficient > median)
    return PerceptualHash(result, identity)

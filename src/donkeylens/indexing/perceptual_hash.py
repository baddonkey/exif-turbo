from __future__ import annotations

import math
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import Image

from ..i18n import _
from ..utils.preview_render import render_preview
from .exact_duplicates import FileIdentity
from .image_utils import is_video_file

_SIZE = 32
_LOW_FREQUENCY = 8
PREVIEW_HASH_EDGE = 256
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


def perceptual_hash(
    path: Path,
    *,
    preview: Callable[[os.stat_result], Image.Image | None] | None = None,
    allow_original: bool = True,
    minimum_edge: int = PREVIEW_HASH_EDGE,
) -> PerceptualHash:
    """Hash the oriented visual structure of a still image.

    *preview* may return a cached, already oriented rendering that matches the
    file's current stat; it is used when its longest edge is at least
    *minimum_edge*, otherwise the original is decoded. With
    ``allow_original=False`` a missing or too-small cached rendering raises
    instead of reading the original file.
    """
    if is_video_file(path):
        raise ValueError(_("Perceptual hashing is not supported for video: {path}").format(path=path))
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(_("Not a regular file: {path}").format(path=path))
    identity = FileIdentity.from_stat(before)
    cached = preview(before) if preview is not None else None
    if cached is not None and max(cached.size) < minimum_edge:
        cached.close()
        cached = None
    if cached is not None:
        with cached:
            cached.thumbnail((PREVIEW_HASH_EDGE, PREVIEW_HASH_EDGE), Image.Resampling.LANCZOS)
            result = perceptual_hash_image(cached)
    elif not allow_original:
        raise ValueError(
            _("No cached preview or thumbnail: {path}").format(path=path)
        )
    else:
        try:
            rendered = render_preview(str(path), PREVIEW_HASH_EDGE)
        except (OSError, ValueError):
            raise
        except Exception as exc:  # noqa: BLE001 — decoders (e.g. pyvips.Error) use their own exception types
            raise ValueError(_("Cannot decode image: {error}").format(error=exc)) from exc
        with rendered:
            result = perceptual_hash_image(rendered)
    if FileIdentity.from_stat(path.stat()) != identity:
        raise ValueError(_("File changed while computing perceptual hash: {path}").format(path=path))
    return PerceptualHash(result, identity)


def perceptual_hash_image(image: Image.Image) -> int:
    """Return the 63-bit DCT hash of an already oriented image."""
    gray = image.convert("L")
    try:
        reduced = gray.resize((_SIZE, _SIZE), Image.Resampling.LANCZOS)
        try:
            pixels = np.asarray(reduced, dtype=np.float64)
            coefficients = _DCT @ pixels @ _DCT.T
        finally:
            reduced.close()
    finally:
        gray.close()
    coefficients = coefficients.flatten()[1:]
    median = float(np.median(coefficients))
    result = 0
    for coefficient in coefficients:
        result = (result << 1) | int(coefficient > median)
    return result

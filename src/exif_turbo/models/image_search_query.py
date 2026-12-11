from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


@dataclass(frozen=True, slots=True)
class ImageSearchFile:
    path: Path
    image_id: int | None = None


@dataclass(frozen=True, slots=True)
class ImageSearchPixels:
    size: tuple[int, int]
    rgba: bytes = field(repr=False)


ImageSearchQuery = ImageSearchFile | ImageSearchPixels


@dataclass(frozen=True, slots=True)
class EncodedImageSearch:
    profile_id: str
    vector: np.ndarray = field(repr=False)
    thumbnail: str = field(repr=False)
    crop_vectors: tuple[np.ndarray, ...] = field(default=(), repr=False)

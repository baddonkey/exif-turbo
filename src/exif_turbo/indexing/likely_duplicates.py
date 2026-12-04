from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from ..i18n import _
from .exact_duplicates import ScanIssue
from .image_utils import is_video_file
from .perceptual_hash import PerceptualHash, perceptual_hash


@dataclass(frozen=True)
class LikelyDuplicate:
    first: Path
    second: Path
    first_hash: PerceptualHash
    second_hash: PerceptualHash
    distance: int


@dataclass(frozen=True)
class LikelyDuplicateScan:
    pairs: tuple[LikelyDuplicate, ...]
    issues: tuple[ScanIssue, ...]
    canceled: bool


@dataclass
class _Node:
    hash_value: int
    members: list[tuple[Path, PerceptualHash]]
    children: dict[int, _Node] = field(default_factory=dict)


class _HashTree:
    def __init__(self) -> None:
        self._root: _Node | None = None

    def add(self, path: Path, value: PerceptualHash) -> None:
        if self._root is None:
            self._root = _Node(value.value, [(path, value)])
            return
        node = self._root
        while True:
            distance = (node.hash_value ^ value.value).bit_count()
            if distance == 0:
                node.members.append((path, value))
                return
            child = node.children.get(distance)
            if child is None:
                node.children[distance] = _Node(value.value, [(path, value)])
                return
            node = child

    def nearby(self, value: PerceptualHash, limit: int) -> Iterable[tuple[Path, PerceptualHash, int]]:
        pending = [self._root] if self._root is not None else []
        while pending:
            node = pending.pop()
            distance = (node.hash_value ^ value.value).bit_count()
            if distance <= limit:
                for path, match in node.members:
                    yield path, match, distance
            pending.extend(
                child
                for edge, child in node.children.items()
                if distance - limit <= edge <= distance + limit
            )


def find_likely_duplicates(
    paths: Iterable[Path],
    *,
    maximum_distance: int,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_pair: Callable[[LikelyDuplicate], None] | None = None,
    hash_function: Callable[[Path], PerceptualHash] | None = None,
) -> LikelyDuplicateScan:
    """Find directly matching still-image pairs without transitive grouping."""
    if not 0 <= maximum_distance <= 63:
        raise ValueError(_("Maximum perceptual-hash distance must be between 0 and 63"))
    canceled = cancel_check or (lambda: False)
    calculate_hash = hash_function or perceptual_hash
    candidates: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        if canceled():
            return LikelyDuplicateScan((), (), True)
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and not is_video_file(path):
            seen.add(key)
            candidates.append(path)

    tree = _HashTree()
    pairs: list[LikelyDuplicate] = []
    issues: list[ScanIssue] = []
    if on_progress is not None:
        on_progress(0, len(candidates))
    for index, path in enumerate(candidates):
        if canceled():
            return LikelyDuplicateScan(tuple(pairs), tuple(issues), True)
        try:
            image_hash = calculate_hash(path)
        except (OSError, ValueError, RuntimeError) as exc:
            if canceled():
                return LikelyDuplicateScan(tuple(pairs), tuple(issues), True)
            issues.append(ScanIssue(path, str(exc)))
        else:
            for matched_path, matched_hash, distance in tree.nearby(image_hash, maximum_distance):
                if canceled():
                    return LikelyDuplicateScan(tuple(pairs), tuple(issues), True)
                pair = LikelyDuplicate(matched_path, path, matched_hash, image_hash, distance)
                pairs.append(pair)
                if on_pair is not None:
                    on_pair(pair)
            tree.add(path, image_hash)
        if on_progress is not None:
            on_progress(index + 1, len(candidates))
    return LikelyDuplicateScan(tuple(pairs), tuple(issues), False)

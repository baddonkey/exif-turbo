from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from exif_turbo.indexing.exact_duplicates import FileIdentity
from exif_turbo.indexing.likely_duplicates import find_likely_duplicates
from exif_turbo.indexing.perceptual_hash import PerceptualHash


def test_find_likely_duplicates_resized_export_is_discovered(tmp_path: Path) -> None:
    # Arrange
    original = tmp_path / "original.png"
    export = tmp_path / "export.jpg"
    with Image.new("RGB", (320, 240), "#8ca6c8") as image:
        draw = ImageDraw.Draw(image)
        draw.polygon([(0, 180), (100, 30), (200, 180)], fill="#354661")
        draw.rectangle((0, 180, 320, 240), fill="#194b40")
        draw.ellipse((230, 15, 275, 60), fill="#f3d683")
        image.save(original)
        image.resize((160, 120), Image.Resampling.LANCZOS).save(export, quality=75)

    # Act
    result = find_likely_duplicates([original, export], maximum_distance=8)

    # Assert
    assert not result.issues
    assert [(pair.first, pair.second) for pair in result.pairs] == [(original, export)]


def test_find_likely_duplicates_similarity_is_not_transitive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    first, second, third = (tmp_path / name for name in ("a.jpg", "b.jpg", "c.jpg"))
    identity = FileIdentity(0, 0, 1, 0, 0)
    hashes = {
        first: PerceptualHash(0, identity),
        second: PerceptualHash(1, identity),
        third: PerceptualHash(3, identity),
    }
    monkeypatch.setattr(
        "exif_turbo.indexing.likely_duplicates.perceptual_hash",
        lambda path: hashes[path],
    )

    # Act
    result = find_likely_duplicates([first, second, third], maximum_distance=1)

    # Assert
    assert {(pair.first, pair.second) for pair in result.pairs} == {
        (first, second), (second, third),
    }


def test_find_likely_duplicates_missing_file_is_reported(tmp_path: Path) -> None:
    # Arrange
    missing = tmp_path / "missing.jpg"

    # Act
    result = find_likely_duplicates([missing], maximum_distance=8)

    # Assert
    assert [issue.path for issue in result.issues] == [missing]
    assert not result.pairs

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from exif_turbo.indexing.perceptual_hash import perceptual_hash, perceptual_hash_image


def _scene() -> Image.Image:
    image = Image.new("RGB", (320, 240), "#8ca6c8")
    draw = ImageDraw.Draw(image)
    draw.polygon([(0, 180), (100, 30), (200, 180)], fill="#354661")
    draw.polygon([(110, 180), (240, 50), (320, 180)], fill="#626f70")
    draw.rectangle((0, 180, 320, 240), fill="#194b40")
    draw.ellipse((230, 15, 275, 60), fill="#f3d683")
    return image


def test_perceptual_hash_resized_recompressed_image_is_close(tmp_path: Path) -> None:
    # Arrange
    original = tmp_path / "original.png"
    resized = tmp_path / "export.jpg"
    with _scene() as image:
        image.save(original)
        image.resize((160, 120), Image.Resampling.LANCZOS).save(resized, quality=75)

    # Act
    original_hash = perceptual_hash(original)
    resized_hash = perceptual_hash(resized)

    # Assert
    assert original_hash.distance(resized_hash) <= 8


def test_perceptual_hash_exif_orientation_matches_rotated_image(tmp_path: Path) -> None:
    # Arrange
    oriented = tmp_path / "oriented.jpg"
    reference = tmp_path / "reference.png"
    with _scene() as image:
        exif = image.getexif()
        exif[274] = 6
        image.save(oriented, quality=95, exif=exif)
        image.transpose(Image.Transpose.ROTATE_270).save(reference)

    # Act
    oriented_hash = perceptual_hash(oriented)
    reference_hash = perceptual_hash(reference)

    # Assert
    assert oriented_hash.distance(reference_hash) <= 8


def test_perceptual_hash_video_is_rejected(tmp_path: Path) -> None:
    # Arrange
    video = tmp_path / "movie.mp4"
    video.write_bytes(b"video")

    # Act / Assert
    with pytest.raises(ValueError, match="not supported for video"):
        perceptual_hash(video)


def test_perceptual_hash_preview_at_hash_resolution_replaces_original(tmp_path: Path) -> None:
    # Arrange
    original = tmp_path / "original.png"
    with _scene() as image:
        image.save(original)
    preview = _scene().transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((512, 384))
    with preview.copy() as expected_source:
        expected_source.thumbnail((256, 256), Image.Resampling.LANCZOS)
        expected = perceptual_hash_image(expected_source)

    # Act
    result = perceptual_hash(original, preview=lambda _info: preview)

    # Assert
    assert result.value == expected
    assert result.value != perceptual_hash(original).value


def test_perceptual_hash_preview_below_hash_resolution_uses_original(tmp_path: Path) -> None:
    # Arrange
    original = tmp_path / "original.png"
    with _scene() as image:
        image.save(original)
    small = _scene().transpose(Image.Transpose.FLIP_TOP_BOTTOM).resize((128, 96))

    # Act
    result = perceptual_hash(original, preview=lambda _info: small)

    # Assert
    assert result.value == perceptual_hash(original).value

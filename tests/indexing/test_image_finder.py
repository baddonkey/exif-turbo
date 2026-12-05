from __future__ import annotations

from pathlib import Path

from exif_turbo.config import RECYCLE_BIN_MARKER
from exif_turbo.indexing.image_finder import ImageFinder


def test_iter_images_recycle_bin_under_indexed_root_is_excluded(tmp_path: Path) -> None:
    # Arrange
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    bin_dir = tmp_path / "data" / "recycle-bin"
    item_dir = bin_dir / "item"
    item_dir.mkdir(parents=True)
    (bin_dir / RECYCLE_BIN_MARKER).touch()
    (item_dir / "removed.jpg").write_bytes(b"image")
    finder = ImageFinder(skip_dotfiles=False)

    # Act
    found = [entry[0] for entry in finder.iter_images([tmp_path, item_dir])]

    # Assert
    assert found == [image]

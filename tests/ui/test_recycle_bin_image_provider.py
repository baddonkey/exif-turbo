from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QSize

from exif_turbo.ui.providers.recycle_bin_image_provider import RecycleBinImageProvider
from exif_turbo.utils.media_cipher import MediaCipher


def _encrypted_png(tmp_path: Path, cipher: MediaCipher) -> Path:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 20), "red").save(buffer, format="PNG")
    plain = tmp_path / "plain.png"
    plain.write_bytes(buffer.getvalue())
    stored = tmp_path / "image.png"
    with plain.open("rb") as src, stored.open("wb") as dst:
        cipher.encrypt_stream(src, dst)
    plain.unlink()
    return stored


def test_recycle_bin_provider_encrypted_entry_decodes_in_memory(tmp_path: Path) -> None:
    # Arrange
    cipher = MediaCipher(MediaCipher.new_key())
    stored = _encrypted_png(tmp_path, cipher)
    provider = RecycleBinImageProvider(lambda entry_id: (stored, cipher) if entry_id == "e1" else None)
    size = QSize()

    # Act
    image = provider.requestImage("e1", size, QSize(20, 20))

    # Assert
    assert not image.isNull()
    assert (image.width(), image.height()) == (20, 10)
    assert (size.width(), size.height()) == (20, 10)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["image.png"]


def test_recycle_bin_provider_wrong_key_returns_empty_image(tmp_path: Path) -> None:
    # Arrange
    stored = _encrypted_png(tmp_path, MediaCipher(MediaCipher.new_key()))
    provider = RecycleBinImageProvider(
        lambda entry_id: (stored, MediaCipher(MediaCipher.new_key()))
    )

    # Act
    image = provider.requestImage("e1", QSize(), QSize(20, 20))

    # Assert
    assert image.isNull()

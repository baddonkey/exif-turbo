from __future__ import annotations

from pathlib import Path

import pytest

from exif_turbo.utils.media_cache_cleanup import remove_media_caches
from exif_turbo.utils.preview_cache import preview_cache_name_from_stamp, preview_dir
from exif_turbo.utils.thumb_cache import thumb_cache_name_from_stamp


def test_cache_cleanup_permission_failure_reports_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    image = str(tmp_path / "photo.jpg")
    cached = tmp_path / thumb_cache_name_from_stamp(image, 0.0, 5)
    cached.write_bytes(b"cache")
    original_unlink = Path.unlink

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if path == cached:
            raise PermissionError("locked")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)

    # Act
    failures = remove_media_caches(tmp_path, [(image, 0.0, 5)], encrypted=False)

    # Assert
    assert len(failures) == 1
    assert str(cached) in failures[0] and "locked" in failures[0]
    assert cached.exists()


@pytest.mark.parametrize("encrypted", [False, True])
def test_cache_cleanup_removes_current_cache_and_sentinels(
    tmp_path: Path, encrypted: bool,
) -> None:
    # Arrange
    image = str(tmp_path / "photo.jpg")
    thumb = thumb_cache_name_from_stamp(image, 4.5, 5)
    preview = preview_cache_name_from_stamp(image, 4.5, 5)
    preview_name = preview + (".enc" if encrypted else "")
    preview_dir(tmp_path).mkdir()
    files = (
        tmp_path / (thumb[:-4] + (".enc" if encrypted else ".png")),
        tmp_path / (thumb[:-4] + ".skip"),
        preview_dir(tmp_path) / preview_name,
        preview_dir(tmp_path) / (preview_name + ".skip"),
    )
    for path in files:
        path.write_bytes(b"cache")

    # Act
    failures = remove_media_caches(tmp_path, [(image, 4.5, 5)], encrypted=encrypted)

    # Assert
    assert not failures
    assert all(not path.exists() for path in files)

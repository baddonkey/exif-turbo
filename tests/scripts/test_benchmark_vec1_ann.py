from __future__ import annotations

from pathlib import Path

import pytest

from scripts.benchmark_vec1_ann import (
    _cleanup_owned_media,
    _create_owned_media,
    _stat_identity,
    candidate_retention,
)


def test_candidate_retention_uses_full_exact_oracle_denominator() -> None:
    # Arrange
    oracle = {
        "anchor-a": {"match-1", "match-2", "match-3"},
        "anchor-b": {"match-4"},
    }
    candidates = {
        "anchor-a": {"match-1": 0.90, "match-2": 0.89, "not-an-oracle-match": 0.99},
        "anchor-b": {},
    }

    # Act
    result = candidate_retention(oracle, candidates, threshold=0.90)

    # Assert
    assert result["retained_oracle_matches"] == 1
    assert result["oracle_matches"] == 4
    assert result["rate"] == pytest.approx(0.25)
    assert result["target_99_percent_met"] is False


def test_owned_media_creation_does_not_overwrite_existing_file(tmp_path: Path) -> None:
    # Arrange
    media_dir = tmp_path / "42-duplicate-ann-benchmark-media"
    media_dir.mkdir()
    existing = media_dir / "image-00000000.jpg"
    existing.write_bytes(b"keep")
    created_files: list[tuple[Path, tuple[int, int]]] = []

    # Act / Assert
    with pytest.raises(FileExistsError):
        _create_owned_media(media_dir, [str(existing)], created_files)

    assert existing.read_bytes() == b"keep"
    assert created_files == []


def test_owned_media_cleanup_removes_only_owned_files(tmp_path: Path) -> None:
    # Arrange
    media_dir = tmp_path / "43-duplicate-ann-benchmark-media"
    media_dir.mkdir()
    directory_identity = _stat_identity(media_dir.lstat())
    owned_path = media_dir / "image-00000000.jpg"
    unowned_path = media_dir / "user-file.txt"
    created_files: list[tuple[Path, tuple[int, int]]] = []
    _create_owned_media(media_dir, [str(owned_path)], created_files)
    unowned_path.write_text("preserve", encoding="utf-8")

    # Act
    _cleanup_owned_media(media_dir, directory_identity, created_files)

    # Assert
    assert not owned_path.exists()
    assert unowned_path.read_text(encoding="utf-8") == "preserve"
    assert media_dir.is_dir()

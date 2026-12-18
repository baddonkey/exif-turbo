from __future__ import annotations

"""End-to-end integration tests for IndexerService.

These tests create real image files on disk, run the full indexing pipeline
(ImageFinder → ExifMetadataExtractor → IndexedImage → ImageIndexRepository),
and verify the results are queryable via search.  No mocking.
"""

import hashlib
import json
import os
from pathlib import Path
from typing import List
from unittest.mock import MagicMock

import pytest
from PIL import Image

from donkeylens.data.image_index_repository import ImageIndexRepository
from donkeylens.indexing.indexer_service import IndexerService
from donkeylens.indexing.metadata_extractor import MetadataExtractor
from donkeylens.models.image_sidecar import ImageSidecar, SidecarSource
from donkeylens.models.image_tag import ImageTag, TagProvenance
from donkeylens.tagging.custom_tag_migration import CustomTagMigrationService
from donkeylens.tagging.sidecar_repository import FilesystemSidecarRepository


# ── helpers ───────────────────────────────────────────────────────────────────


def _make_jpeg(path: Path) -> Path:
    Image.new("RGB", (16, 16), color=(200, 100, 50)).save(str(path), format="JPEG")
    return path


def _make_png(path: Path) -> Path:
    Image.new("RGB", (16, 16), color=(50, 100, 200)).save(str(path), format="PNG")
    return path


class _FakeExtractor(MetadataExtractor):
    """Returns predictable metadata keyed by filename stem."""

    def __init__(self, metadata_by_stem: dict[str, dict[str, str]] | None = None) -> None:
        self._meta = metadata_by_stem or {}

    def extract(self, path: Path) -> dict[str, str]:
        return self._meta.get(path.stem, {"FakeKey": path.stem})


def _write_sidecar(
    image_path: Path,
    label: str,
    *,
    source_filename: str | None = None,
) -> None:
    repository = FilesystemSidecarRepository()
    sidecar = ImageSidecar(
        source=SidecarSource(filename=source_filename or image_path.name),
        updated_at="2026-08-09T12:30:00Z",
        free_tags=(label,),
    )
    loaded = repository.read(image_path)
    expected_revision = None if loaded is None else loaded.revision
    if source_filename is None:
        repository.write(image_path, sidecar, expected_revision=expected_revision)
        return
    repository.sidecar_path(image_path).write_text(
        json.dumps(sidecar.to_dict()),
        encoding="utf-8",
    )


@pytest.fixture
def repo(tmp_path: Path) -> ImageIndexRepository:
    db = ImageIndexRepository(tmp_path / "index.db", key="")
    yield db
    db.close()


@pytest.fixture
def image_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "images"
    folder.mkdir()
    return folder


# ── basic indexing ─────────────────────────────────────────────────────────────


def test_build_index_indexes_single_jpeg(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    _make_jpeg(image_folder / "photo.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor({"photo": {"Make": "Canon"}}))

    # Act
    count, _ = service.build_index([image_folder])

    # Assert
    assert count == 1
    rows = repo.search_images("", limit=10, offset=0)
    assert len(rows) == 1
    assert rows[0][2] == "photo.jpg"


def test_build_index_indexes_multiple_formats(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    _make_jpeg(image_folder / "a.jpg")
    _make_png(image_folder / "b.png")
    service = IndexerService(repo, extractor=_FakeExtractor())

    # Act
    count, _ = service.build_index([image_folder])

    # Assert
    assert count == 2
    assert repo.count_images("") == 2


def test_build_index_empty_folder_returns_zero(
    repo: ImageIndexRepository, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    service = IndexerService(repo, extractor=_FakeExtractor())

    count, _ = service.build_index([empty])

    assert count == 0
    assert repo.count_images("") == 0


# ── incremental indexing (skip unchanged) ─────────────────────────────────────


def test_build_index_skips_unchanged_file_on_second_run(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    img = _make_jpeg(image_folder / "photo.jpg")
    extract_calls: list[Path] = []

    class _TrackingExtractor(MetadataExtractor):
        def extract(self, path: Path) -> dict[str, str]:
            extract_calls.append(path)
            return {}

    service = IndexerService(repo, extractor=_TrackingExtractor())

    # Act — first run indexes the file
    service.build_index([image_folder])
    first_call_count = len(extract_calls)

    # Act — second run, file unchanged
    service.build_index([image_folder])

    # Assert — extractor was not called again
    assert first_call_count == 1
    assert len(extract_calls) == 1


def test_build_index_stores_content_hash_for_new_and_changed_files(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    changing = _make_jpeg(image_folder / "changing.jpg")
    stable = _make_jpeg(image_folder / "stable.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())

    # Act — first run hashes both new files
    service.build_index([image_folder])
    initial = repo.get_content_hashes([str(changing), str(stable)])
    # Mark the stable file's stored digest so a rewrite would be detectable,
    # then change only the other file and rescan.
    stable_stat = stable.stat()
    sentinel = "f" * 64
    repo.set_content_hashes([
        (str(stable), sentinel, stable_stat.st_size, stable_stat.st_mtime_ns),
    ])
    Image.new("RGB", (16, 16), color=(1, 2, 3)).save(str(changing), format="JPEG")
    # The rescan detects changes via mtime/size with 1 s tolerance; make the
    # rewrite unambiguous instead of racing the clock.
    bumped = changing.stat().st_mtime + 10
    os.utime(changing, (bumped, bumped))
    service.build_index([image_folder])
    after_rescan = repo.get_content_hashes([str(changing), str(stable)])

    # Assert
    changing_stat = changing.stat()
    assert initial[str(changing)][0] != after_rescan[str(changing)][0]
    assert after_rescan[str(changing)] == (
        hashlib.sha256(changing.read_bytes()).hexdigest(),
        changing_stat.st_size, changing_stat.st_mtime_ns,
    )
    assert initial[str(stable)][0] == hashlib.sha256(stable.read_bytes()).hexdigest()
    assert after_rescan[str(stable)][0] == sentinel, "unchanged file must not be re-hashed"


def test_build_index_rescan_backfills_missing_hash_without_reextracting(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange — index once, then simulate a database from before hashes existed.
    img = _make_jpeg(image_folder / "photo.jpg")
    extract_calls: list[Path] = []

    class _TrackingExtractor(MetadataExtractor):
        def extract(self, path: Path) -> dict[str, str]:
            extract_calls.append(path)
            return {}

    service = IndexerService(repo, extractor=_TrackingExtractor())
    service.build_index([image_folder])
    repo.conn.execute(
        "UPDATE images SET content_sha256 = NULL, content_sha256_size = NULL, "
        "content_sha256_mtime_ns = NULL"
    )
    repo.commit()

    # Act
    service.build_index([image_folder])

    # Assert — the hash is back without a second metadata extraction.
    st = img.stat()
    assert repo.get_content_hashes([str(img)])[str(img)] == (
        hashlib.sha256(img.read_bytes()).hexdigest(), st.st_size, st.st_mtime_ns,
    )
    assert len(extract_calls) == 1


def test_build_index_existing_sidecar_populates_fresh_index_without_rewriting(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    sidecar_path = image_folder / "photo.jpg.sidecar.json"
    original_sidecar = b"""{
  "schema_version": 1,
  "source": {"filename": "photo.jpg"},
  "updated_at": "2026-08-09T12:30:00Z",
  "tags": [],
  "free_tags": ["Alpine hike"],
  "description": "Sunrise over the ridge",
  "excluded_embedded_tags": ["Private"],
  "exclude_embedded_description": true
}
"""
    sidecar_path.write_bytes(original_sidecar)
    service = IndexerService(
        repo,
        extractor=_FakeExtractor({"photo": {"IPTC:Keywords": "['Private', 'Outdoor']"}}),
    )

    # Act
    count, error_count = service.build_index([image_folder])

    # Assert
    assert (count, error_count) == (1, 0)
    assert repo.get_matching_paths('custom-tags:="Alpine hike"') == [str(image_path)]
    assert repo.get_matching_paths('"Sunrise over the ridge"') == [str(image_path)]
    assert repo.get_matching_paths('embedded-tags:="Outdoor"') == [str(image_path)]
    assert repo.get_matching_paths('tags:="Private"') == []
    assert sidecar_path.read_bytes() == original_sidecar


def test_build_index_created_sidecar_becomes_searchable_on_unchanged_rescan(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "archive.photo.jpg")
    extract_calls: list[Path] = []

    class _TrackingExtractor(MetadataExtractor):
        def extract(self, path: Path) -> dict[str, str]:
            extract_calls.append(path)
            return {"Make": "Canon"}

    service = IndexerService(repo, extractor=_TrackingExtractor())
    service.build_index([image_folder])
    original_stat = image_path.stat()
    original_bytes = image_path.read_bytes()
    _write_sidecar(image_path, "Mountain landscapes")

    # Act
    count, error_count = service.build_index([image_folder])

    # Assert
    assert (count, error_count) == (1, 0)
    assert len(repo.search_images("Mountain landscapes", limit=10, offset=0)) == 1
    assert extract_calls == [image_path]
    assert image_path.read_bytes() == original_bytes
    assert image_path.stat().st_mtime_ns == original_stat.st_mtime_ns
    assert (image_folder / "archive.photo.jpg.sidecar.json").exists()


def test_build_index_changed_sidecar_replaces_searchable_free_tags(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    _write_sidecar(image_path, "Old mountain term")
    service.build_index([image_folder])
    _write_sidecar(image_path, "New coastal term")

    # Act
    _, error_count = service.build_index([image_folder])

    # Assert
    assert error_count == 0
    assert repo.search_images("Old mountain term", limit=10, offset=0) == []
    assert len(repo.search_images("New coastal term", limit=10, offset=0)) == 1


def test_build_index_migrates_legacy_sidecar_before_unchanged_scan(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    stat = image_path.stat()
    repo.upsert_image(str(image_path), image_path.name, stat.st_mtime, stat.st_size, {}, "")
    FilesystemSidecarRepository().write(
        image_path,
        ImageSidecar(
            source=SidecarSource(filename=image_path.name),
            updated_at="2026-08-09T12:30:00Z",
            tags=(
                ImageTag(
                    concept_id="loc-tgm:tgm000001",
                    label="Legacy controlled tag",
                    category="subject",
                    provenance=TagProvenance(
                        method="manual",
                        accepted_at="2026-08-09T12:30:00Z",
                        vocabulary_checksum="sha256:legacy",
                    ),
                ),
            ),
            free_tags=("Family",),
        ),
        expected_revision=None,
    )
    service = IndexerService(repo, extractor=_FakeExtractor())

    # Act
    service.build_index([image_folder])

    # Assert
    loaded = FilesystemSidecarRepository().read(image_path)
    assert loaded is not None
    assert loaded.sidecar.tags == ()
    assert loaded.sidecar.free_tags == ("Family",)
    assert repo.search_images("Legacy controlled tag", limit=10, offset=0) == []
    assert len(repo.search_images("Family", limit=10, offset=0)) == 1
    assert repo.migration_completed(CustomTagMigrationService.MIGRATION_NAME)


def test_build_index_deleted_sidecar_clears_free_tag_search_and_preserves_exif_search(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    service = IndexerService(
        repo,
        extractor=_FakeExtractor({"photo": {"Make": "Hasselblad"}}),
    )
    _write_sidecar(image_path, "Vanishing tag")
    service.build_index([image_folder])
    FilesystemSidecarRepository.sidecar_path(image_path).unlink()

    # Act
    _, error_count = service.build_index([image_folder])

    # Assert
    assert error_count == 0
    assert repo.search_images("Vanishing tag", limit=10, offset=0) == []
    assert len(repo.search_images("Hasselblad", limit=10, offset=0)) == 1
    assert repo.get_sidecar_sync_state(str(image_path)) is None


def test_build_index_sparse_sidecars_only_report_discovered_sidecars(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_paths = [
        _make_jpeg(image_folder / f"photo-{index}.jpg") for index in range(5)
    ]
    _write_sidecar(image_paths[2], "Only sidecar")
    progress_calls: list[tuple[int, int, Path]] = []

    # Act
    IndexerService(repo, extractor=_FakeExtractor()).build_index(
        [image_folder],
        on_progress=lambda current, total, path: progress_calls.append(
            (current, total, path)
        ),
    )

    # Assert
    sync_calls = [call for call in progress_calls if call[1] < 0]
    assert sync_calls == [(1, -1, image_paths[2])]
    assert len(repo.search_images("Only sidecar", limit=10, offset=0)) == 1


def test_build_index_deleted_sidecar_reports_stale_sidecar_cleanup(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    _write_sidecar(image_path, "Deleted sidecar tag")
    service.build_index([image_folder])
    FilesystemSidecarRepository.sidecar_path(image_path).unlink()
    progress_calls: list[tuple[int, int, Path]] = []

    # Act
    service.build_index(
        [image_folder],
        on_progress=lambda current, total, path: progress_calls.append(
            (current, total, path)
        ),
    )

    # Assert
    sync_calls = [call for call in progress_calls if call[1] < 0]
    assert sync_calls == [(1, -1, image_path)]
    assert repo.get_sidecar_sync_state(str(image_path)) is None
    assert repo.search_images("Deleted sidecar tag", limit=10, offset=0) == []


def test_build_index_malformed_sidecar_preserves_free_tags_and_records_error(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    _write_sidecar(image_path, "Preserved valid tag")
    service.build_index([image_folder])
    sidecar_path = FilesystemSidecarRepository.sidecar_path(image_path)
    sidecar_path.write_text("{malformed sidecar content", encoding="utf-8")

    # Act
    _, error_count = service.build_index([image_folder])
    _, unchanged_error_count = service.build_index([image_folder])

    # Assert
    state = repo.get_sidecar_sync_state(str(image_path))
    assert error_count == 1
    assert unchanged_error_count == 1
    assert len(repo.search_images("Preserved valid tag", limit=10, offset=0)) == 1
    assert state is not None
    assert state.sync_status == "error"
    assert state.error is not None and "invalid sidecar JSON" in state.error
    assert state.size == sidecar_path.stat().st_size
    assert state.checksum


def test_build_index_mismatched_sidecar_source_records_error_without_tags(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    service.build_index([image_folder])
    _write_sidecar(
        image_path,
        "Wrong source tag",
        source_filename="different.jpg",
    )

    # Act
    _, error_count = service.build_index([image_folder])

    # Assert
    state = repo.get_sidecar_sync_state(str(image_path))
    assert error_count == 1
    assert repo.search_images("Wrong source tag", limit=10, offset=0) == []
    assert state is not None
    assert state.error == "source.filename must match the original image filename"


def test_build_index_without_sidecar_does_not_create_one(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")

    # Act
    IndexerService(repo, extractor=_FakeExtractor()).build_index([image_folder])

    # Assert
    assert not FilesystemSidecarRepository.sidecar_path(image_path).exists()


def test_build_index_cancellation_skips_sidecar_sync_and_stale_cleanup(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    image_path = _make_jpeg(image_folder / "photo.jpg")
    stale_image_path = _make_jpeg(image_folder / "stale.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    _write_sidecar(image_path, "Previously synchronized")
    service.build_index([image_folder])
    _write_sidecar(image_path, "Must wait until next scan")
    stale_image_path.unlink()

    # Act
    count, error_count = service.build_index(
        [image_folder],
        cancel_check=lambda: True,
    )

    # Assert
    assert (count, error_count) == (0, 0)
    assert len(repo.search_images("Previously synchronized", limit=10, offset=0)) == 1
    assert repo.search_images("Must wait until next scan", limit=10, offset=0) == []
    assert repo.count_images("") == 2


def test_build_index_reindexes_changed_file(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    img = _make_jpeg(image_folder / "photo.jpg")
    call_count = [0]

    class _CountingExtractor(MetadataExtractor):
        def extract(self, path: Path) -> dict[str, str]:
            call_count[0] += 1
            return {"Run": str(call_count[0])}

    service = IndexerService(repo, extractor=_CountingExtractor())
    service.build_index([image_folder])

    # Modify the file — write a larger image so size changes even within the same mtime tick
    Image.new("RGB", (32, 32), color=(50, 200, 100)).save(str(img), format="JPEG")

    # Act
    service.build_index([image_folder])

    # Assert — extractor ran twice (once per run)
    assert call_count[0] == 2


# ── force re-index ─────────────────────────────────────────────────────────────


def test_build_index_force_reindexes_all_files(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    _make_jpeg(image_folder / "photo.jpg")
    call_count = [0]

    class _CountingExtractor(MetadataExtractor):
        def extract(self, path: Path) -> dict[str, str]:
            call_count[0] += 1
            return {}

    service = IndexerService(repo, extractor=_CountingExtractor())
    service.build_index([image_folder])
    assert call_count[0] == 1

    # Act — force re-index
    service.build_index([image_folder], force=True)

    # Assert — extractor ran again despite file being unchanged
    assert call_count[0] == 2


# ── delete missing ─────────────────────────────────────────────────────────────


def test_build_index_removes_deleted_files(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange — index two files
    img_a = _make_jpeg(image_folder / "a.jpg")
    img_b = _make_jpeg(image_folder / "b.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    service.build_index([image_folder])
    assert repo.count_images("") == 2

    # Remove one file from disk
    img_b.unlink()

    # Act — re-index
    service.build_index([image_folder])

    # Assert — only the remaining file is in the index
    assert repo.count_images("") == 1
    rows = repo.search_images("", limit=10, offset=0)
    assert rows[0][2] == "a.jpg"


def test_build_index_rescanning_one_folder_preserves_other_indexed_folders(
    repo: ImageIndexRepository, image_folder: Path, tmp_path: Path
) -> None:
    # Arrange — index one image in each of two separate folders
    folder_b = tmp_path / "folder_b"
    folder_b.mkdir()
    _make_jpeg(image_folder / "a.jpg")
    _make_jpeg(folder_b / "b.jpg")
    service = IndexerService(repo, extractor=_FakeExtractor())
    service.build_index([image_folder, folder_b])
    assert repo.count_images("") == 2

    # Act — rescan only image_folder (folder_b is not included)
    service.build_index([image_folder])

    # Assert — b.jpg from folder_b must still be in the index
    assert repo.count_images("") == 2
    filenames = {r[2] for r in repo.search_images("", limit=10, offset=0)}
    assert "b.jpg" in filenames


# ── FTS5 search after indexing ────────────────────────────────────────────────


def test_build_index_results_are_fts_searchable(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    _make_jpeg(image_folder / "canon_shot.jpg")
    _make_jpeg(image_folder / "nikon_shot.jpg")
    service = IndexerService(
        repo,
        extractor=_FakeExtractor(
            {
                "canon_shot": {"Make": "Canon", "Model": "EOS R5"},
                "nikon_shot": {"Make": "Nikon", "Model": "Z7"},
            }
        ),
    )
    service.build_index([image_folder])

    # Act
    canon_rows = repo.search_images("Canon", limit=10, offset=0)
    nikon_rows = repo.search_images("Nikon", limit=10, offset=0)
    all_rows = repo.search_images("", limit=10, offset=0)

    # Assert
    assert len(canon_rows) == 1
    assert "canon_shot" in canon_rows[0][2]
    assert len(nikon_rows) == 1
    assert "nikon_shot" in nikon_rows[0][2]
    assert len(all_rows) == 2


# ── parallel workers ──────────────────────────────────────────────────────────


def test_build_index_with_parallel_workers_produces_same_result(
    repo: ImageIndexRepository, image_folder: Path, tmp_path: Path
) -> None:
    # Arrange
    for i in range(6):
        _make_jpeg(image_folder / f"img{i}.jpg")

    service = IndexerService(
        repo, extractor=_FakeExtractor({f"img{i}": {"Index": str(i)} for i in range(6)})
    )

    # Act
    count, _ = service.build_index([image_folder], workers=3)

    # Assert
    assert count == 6
    assert repo.count_images("") == 6


# ── cancellation ──────────────────────────────────────────────────────────────


def test_build_index_cancel_stops_processing(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange — create enough files to make cancellation meaningful
    for i in range(10):
        _make_jpeg(image_folder / f"img{i}.jpg")

    canceled_after = [0]

    def cancel_after_one() -> bool:
        canceled_after[0] += 1
        return canceled_after[0] > 1

    service = IndexerService(repo, extractor=_FakeExtractor())

    # Act
    count, _ = service.build_index([image_folder], cancel_check=cancel_after_one)

    # Assert — fewer than all 10 files were indexed
    assert count < 10


# ── progress callback ─────────────────────────────────────────────────────────


def test_build_index_calls_progress_callback(
    repo: ImageIndexRepository, image_folder: Path
) -> None:
    # Arrange
    for i in range(3):
        _make_jpeg(image_folder / f"img{i}.jpg")
    progress_calls: list[tuple[int, int, Path]] = []
    service = IndexerService(repo, extractor=_FakeExtractor())

    # Act
    service.build_index([image_folder], on_progress=lambda c, t, p: progress_calls.append((c, t, p)))

    # Assert: pipeline emits (indexed, 0, path) per file while scanning, then
    # the scan-complete sentinel (0, total, Path("")) once scanner finishes,
    # Sidecar synchronization does not emit progress when no sidecars are
    # discovered or cached from a previous scan.
    index_calls = progress_calls
    assert index_calls[-1] == (0, 3, Path(""))   # scan-complete sentinel
    assert [c for c, _, _ in index_calls[:-1]] == [1, 2, 3]
    assert all(t == 0 for _, t, _ in index_calls[:-1])


# ── _resolve_captured_at ─────────────────────────────────────────────────────

from donkeylens.indexing.indexer_service import _resolve_captured_at  # noqa: E402


def test_resolve_captured_at_uses_datetime_original(tmp_path: Path) -> None:
    # Arrange
    img = _make_jpeg(tmp_path / "shot.jpg")
    metadata = {"ExifIFD:DateTimeOriginal": "2023:06:15 10:30:00"}

    # Act
    result = _resolve_captured_at(metadata, img, mtime=9999.0)

    # Assert — parsed as UTC epoch: 2023-06-15 10:30:00 UTC
    from calendar import timegm
    from time import strptime
    expected = float(timegm(strptime("2023:06:15 10:30:00", "%Y:%m:%d %H:%M:%S")))
    assert result == expected


def test_resolve_captured_at_prefers_datetimeoriginal_over_createdate(tmp_path: Path) -> None:
    # Arrange — both present; DateTimeOriginal should win
    img = _make_jpeg(tmp_path / "shot.jpg")
    metadata = {
        "ExifIFD:DateTimeOriginal": "2022:01:01 00:00:00",
        "ExifIFD:CreateDate": "2020:01:01 00:00:00",
    }

    # Act
    result = _resolve_captured_at(metadata, img, mtime=9999.0)

    # Assert
    from calendar import timegm
    from time import strptime
    expected = float(timegm(strptime("2022:01:01 00:00:00", "%Y:%m:%d %H:%M:%S")))
    assert result == expected


def test_resolve_captured_at_strips_subsecond_suffix(tmp_path: Path) -> None:
    # Arrange — exiftool sometimes returns fractional seconds
    img = _make_jpeg(tmp_path / "shot.jpg")
    metadata = {"ExifIFD:DateTimeOriginal": "2023:06:15 10:30:00.456"}

    # Act
    result = _resolve_captured_at(metadata, img, mtime=9999.0)

    # Assert — fractional part stripped, same epoch as whole-second version
    from calendar import timegm
    from time import strptime
    expected = float(timegm(strptime("2023:06:15 10:30:00", "%Y:%m:%d %H:%M:%S")))
    assert result == expected


def test_resolve_captured_at_falls_back_to_mtime_when_no_exif(tmp_path: Path) -> None:
    # Arrange — no EXIF date keys in metadata; use a real file on disk
    img = _make_jpeg(tmp_path / "shot.jpg")
    mtime = 1234567.89

    # Act
    result = _resolve_captured_at({}, img, mtime=mtime)

    # Assert — result is either fs creation time or mtime; both are non-None
    # and non-negative.  We only guarantee non-None here.
    assert result is not None
    assert result > 0


def test_resolve_captured_at_skips_invalid_exif_and_falls_back(tmp_path: Path) -> None:
    # Arrange — malformed date string should be skipped
    img = _make_jpeg(tmp_path / "shot.jpg")
    metadata = {
        "ExifIFD:DateTimeOriginal": "not-a-date",
        "ExifIFD:CreateDate": "2021:03:04 12:00:00",
    }

    # Act
    result = _resolve_captured_at(metadata, img, mtime=9999.0)

    # Assert — falls through to CreateDate
    from calendar import timegm
    from time import strptime
    expected = float(timegm(strptime("2021:03:04 12:00:00", "%Y:%m:%d %H:%M:%S")))
    assert result == expected


def test_resolve_captured_at_uses_oldest_metadata_stamp_when_no_primary_keys(tmp_path: Path) -> None:
    # Arrange — no primary key present; two secondary-list date fields
    img = _make_jpeg(tmp_path / "scan.jpg")
    metadata = {
        "IFD0:ModifyDate": "1991:03:27 21:31:21",
        "XMP-xmp:CreateDate": "2005:06:01 00:00:00",
    }

    # Act
    result = _resolve_captured_at(metadata, img, mtime=9999.0)

    # Assert — oldest secondary-list stamp wins
    from calendar import timegm
    from time import strptime
    expected = float(timegm(strptime("1991:03:27 21:31:21", "%Y:%m:%d %H:%M:%S")))
    assert result == expected


def test_resolve_captured_at_ignores_icc_profile_datetime(tmp_path: Path) -> None:
    # Arrange — only an ICC profile date present (e.g. sRGB 1998 creation stamp)
    img = _make_jpeg(tmp_path / "shot.jpg")
    metadata = {"ICC_Profile:ProfileDateTime": "1998:02:09 06:49:00"}

    # Act
    result = _resolve_captured_at(metadata, img, mtime=9999.0)

    # Assert — ICC_Profile date must be ignored; result is filesystem/mtime fallback
    from calendar import timegm
    from time import strptime
    icc_ts = float(timegm(strptime("1998:02:09 06:49:00", "%Y:%m:%d %H:%M:%S")))
    assert result != icc_ts


def test_resolve_captured_at_oldest_fallback_rejects_pre_1900_dates(tmp_path: Path) -> None:
    # Arrange — only a pre-1900 stamp; should be treated as a sentinel and ignored
    img = _make_jpeg(tmp_path / "scan.jpg")
    metadata = {"IFD0:ModifyDate": "1899:12:31 00:00:00"}

    # Act
    result = _resolve_captured_at(metadata, img, mtime=5555.0)

    # Assert — pre-1900 date rejected; falls through to filesystem/mtime
    from calendar import timegm
    from time import strptime
    rejected = float(timegm(strptime("1899:12:31 00:00:00", "%Y:%m:%d %H:%M:%S")))
    assert result != rejected
    assert result is not None

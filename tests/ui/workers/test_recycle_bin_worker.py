from __future__ import annotations

import hashlib
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import Callable

import pytest

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo.indexing.exact_duplicates import FileIdentity
from exif_turbo.indexing.recycle_bin_storage import RecycleBinStorage
from exif_turbo.tagging.sidecar_repository import FilesystemSidecarRepository
from exif_turbo.ui.workers import recycle_bin_worker
from exif_turbo.ui.workers.recycle_bin_worker import RecycleBinBatchResult, RecycleBinWorker


class _Extractor:
    def extract(self, path: Path) -> dict[str, str]:
        return {"EXIF:Make": "Camera"}


def test_move_marked_selected_set_only_moves_its_marked_members(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    selected = tmp_path / "selected.jpg"
    other = tmp_path / "other.jpg"
    for path in (selected, other):
        path.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    for path in (selected, other):
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    set_id = images.create_image_set("Selected")
    images.add_images_to_set(set_id, [str(selected)])
    worker = RecycleBinWorker(db_path, "", "move_marked", marked_set_id=set_id)
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert len(results) == 1
    assert results[0].paths == (str(selected),)
    assert not results[0].failures
    assert not selected.exists()
    assert other.read_bytes() == b"image"
    assert images.get_marked_paths() == [str(other)]
    images.close()


def test_move_marked_missing_file_reports_failure_and_preserves_index(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    missing = tmp_path / "missing.jpg"
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(missing), missing.name, 0, 5, {}, "")
    images.mark_image(str(missing), True)
    worker = RecycleBinWorker(db_path, "", "move_marked")
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert len(results) == 1
    assert results[0].entry_ids == ()
    assert results[0].failures[0].item == str(missing)
    assert images.get_marked_paths() == [str(missing)]
    images.close()


def test_move_marked_cache_failure_reports_warning_without_losing_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    images.mark_image(str(image), True)
    monkeypatch.setattr(recycle_bin_worker, "remove_media_caches", lambda *args, **kwargs: ("locked",))
    worker = RecycleBinWorker(db_path, "", "move_marked", cache_dir=tmp_path / "cache")
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].paths == (str(image),)
    assert results[0].warnings == ("locked",)
    assert not results[0].failures
    assert RecycleBinRepository(images).get_entry(results[0].entry_ids[0]).state == "binned"
    images.close()


def test_move_marked_sidecar_disappears_during_fingerprint_keeps_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    sidecar.write_bytes(b"tags")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    images.mark_image(str(image), True)
    fingerprint = recycle_bin_worker.fingerprint_file

    def disappear(
        path: Path, *, cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[FileIdentity, str]:
        if path == sidecar:
            sidecar.unlink()
            raise FileNotFoundError(str(path))
        return fingerprint(path, cancel_check=cancel_check)

    monkeypatch.setattr(recycle_bin_worker, "fingerprint_file", disappear)
    worker = RecycleBinWorker(db_path, "", "move_marked")
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].entry_ids == ()
    assert results[0].failures[0].item == str(image)
    assert image.read_bytes() == b"image"
    assert images.get_marked_paths() == [str(image)]
    images.close()


def test_restore_batch_reindexes_and_restores_membership(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    folder = tmp_path / "photos"
    folder.mkdir()
    image = folder / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(folder))
    images.upsert_image(str(image), image.name, 0, 5, {}, "", folder_id=folder_record.id)
    images.mark_image(str(image), True)
    set_id = images.create_image_set("Family")
    images.add_images_to_set(set_id, [str(image)])
    move = RecycleBinWorker(db_path, "", "move_marked")
    moved: list[RecycleBinBatchResult] = []
    move.result_ready.connect(moved.append)
    move.run()
    restore = RecycleBinWorker(
        db_path, "", "restore", destinations={moved[0].entry_ids[0]: image},
        extractor=_Extractor(),
    )
    restored: list[RecycleBinBatchResult] = []
    restore.result_ready.connect(restored.append)

    # Act
    restore.run()

    # Assert
    assert not restored[0].failures
    assert image.read_bytes() == b"image"
    assert images.image_set_contains_path(set_id, str(image))
    assert RecycleBinRepository(images).list_entries() == []
    folders.close()
    images.close()


def test_expire_offline_original_folder_keeps_bin_entry(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    folder = tmp_path / "photos"
    folder.mkdir()
    image = folder / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=timedelta(days=7),
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    with images.conn:
        images.conn.execute(
            "UPDATE recycle_bin_entries SET expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00.000000+00:00", entry.id),
        )
    folder.rename(tmp_path / "offline")
    worker = RecycleBinWorker(db_path, "", "expire")
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].entry_ids == ()
    assert results[0].failures[0].item == entry.id
    assert repository.get_entry(entry.id).state == "binned"
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    images.close()


def test_retry_interrupted_marked_move_finishes_from_prepared_state(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
    )
    RecycleBinStorage(repository, db_path).prepare(entry.id)
    worker = RecycleBinWorker(db_path, "", "retry", entry_ids=[entry.id])
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].entry_ids == (entry.id,)
    assert not results[0].failures
    assert repository.get_entry(entry.id).state == "binned"
    assert not image.exists()
    images.close()


def test_retry_missing_entry_reports_failure_and_continues_batch(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
    )
    RecycleBinStorage(repository, db_path).prepare(entry.id)
    worker = RecycleBinWorker(
        db_path, "", "retry", entry_ids=["missing", entry.id], cache_dir=tmp_path / "cache",
    )
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].entry_ids == (entry.id,)
    assert [failure.item for failure in results[0].failures] == ["missing"]
    assert repository.get_entry(entry.id).state == "binned"
    images.close()


def test_retry_duplicate_move_requires_fresh_review(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="duplicates", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
    )
    RecycleBinStorage(repository, db_path).prepare(entry.id)
    worker = RecycleBinWorker(db_path, "", "retry", entry_ids=[entry.id])
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert not results[0].entry_ids
    assert "duplicate review" in results[0].failures[0].message
    assert image.read_bytes() == b"image"
    assert repository.get_entry(entry.id).state == "prepared"
    images.close()


def test_reconcile_prepared_move_does_not_remove_original(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
    )
    RecycleBinStorage(repository, db_path).prepare(entry.id)
    worker = RecycleBinWorker(db_path, "", "reconcile")
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].entry_ids == ()
    assert results[0].failures[0].item == entry.id
    assert repository.get_entry(entry.id).state == "prepared"
    assert image.read_bytes() == b"image"
    images.close()


def test_reconcile_interrupted_restore_finishes_reindexing(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    folder = tmp_path / "photos"
    folder.mkdir()
    image = folder / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(folder))
    images.upsert_image(str(image), image.name, 0, 5, {}, "", folder_id=folder_record.id)
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    storage.restore_files(entry.id, image)
    worker = RecycleBinWorker(db_path, "", "reconcile", extractor=_Extractor())
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert results[0].entry_ids == (entry.id,)
    assert not results[0].failures
    assert image.read_bytes() == b"image"
    assert str(image) in images.get_filtered_paths(restrict_to_enabled_folders=True)
    assert repository.list_entries() == []
    folders.close()
    images.close()


def test_reconcile_legacy_plaintext_entry_is_encrypted(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    binned = storage.move_prepared(entry.id)
    storage.image_path(binned).write_bytes(b"image")
    worker = RecycleBinWorker(db_path, "", "reconcile")
    results: list[RecycleBinBatchResult] = []
    worker.result_ready.connect(results.append)

    # Act
    worker.run()

    # Assert
    assert not results[0].failures
    assert not storage.needs_encryption(binned)
    assert storage.read_stored(storage.image_path(binned)) == b"image"
    images.close()

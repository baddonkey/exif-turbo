from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo.indexing.indexer_service import IndexerService
from exif_turbo.indexing.recycle_bin_reindexer import RecycleBinReindexer
from exif_turbo.indexing.recycle_bin_storage import RecycleBinStorage
from exif_turbo.tagging.sidecar_repository import FilesystemSidecarRepository
from exif_turbo.tagging.sidecar_synchronizer import SidecarSynchronizer


class _Extractor:
    def extract(self, path: Path) -> dict[str, str]:
        return {"EXIF:Make": "Camera"}


def test_complete_restore_reindexes_tags_and_set_membership(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    folder = tmp_path / "photos"
    folder.mkdir()
    image = folder / "photo.jpg"
    image.write_bytes(b"image")
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    sidecar.write_text(json.dumps({
        "schema_version": 1,
        "source": {"filename": image.name},
        "updated_at": "2026-01-01T00:00:00Z",
        "tags": [],
        "free_tags": ["family"],
    }), encoding="utf-8")
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(folder))
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "", folder_id=folder_record.id)
    set_id = images.create_image_set("Family")
    images.add_images_to_set(set_id, [str(image)])
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=sidecar.stat().st_size,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    storage.restore_files(entry.id, image)

    # Act
    storage.complete_restore(entry.id, RecycleBinReindexer(images, folders, _Extractor()))

    # Assert
    assert images.get_free_tags(str(image)) == ("family",)
    assert images.image_set_contains_path(set_id, str(image))
    assert str(image) in images.get_filtered_paths(restrict_to_enabled_folders=True)
    with pytest.raises(KeyError):
        repository.get_entry(entry.id)
    images.close()
    folders.close()


def test_complete_restore_legacy_sidecar_keeps_original_bytes(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    folder = tmp_path / "photos"
    folder.mkdir()
    image = folder / "photo.jpg"
    image.write_bytes(b"image")
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    original_sidecar = json.dumps({
        "schema_version": 2,
        "source": {"filename": image.name},
        "updated_at": "2026-01-01T00:00:00Z",
        "tags": [{
            "concept_id": "wikidata:Q42", "label": "Example", "vocabulary": "wikidata",
            "category": "subject", "provenance": {
                "method": "manual", "accepted_at": "2026-01-01T00:00:00Z",
                "vocabulary_checksum": "sha256:example",
            },
        }],
        "free_tags": ["family"],
    }).encode()
    sidecar.write_bytes(original_sidecar)
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(folder))
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "", folder_id=folder_record.id)
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=len(original_sidecar),
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    storage.restore_files(entry.id, image)

    # Act
    storage.complete_restore(entry.id, RecycleBinReindexer(images, folders, _Extractor()))
    sync = SidecarSynchronizer(images).synchronize([str(image)])

    # Assert
    assert sync.error_count == 0
    assert sidecar.read_bytes() == original_sidecar
    assert images.get_free_tags(str(image)) == ("family",)
    assert repository.list_entries() == []
    images.close()
    folders.close()


def test_complete_restore_outside_enabled_folders_defers_set_membership(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    folder = tmp_path / "photos"
    folder.mkdir()
    image = folder / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(folder))
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "", folder_id=folder_record.id)
    set_id = images.create_image_set("Family")
    images.add_images_to_set(set_id, [str(image)])
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    destination = tmp_path / "restored.jpg"
    storage.restore_files(entry.id, destination)

    # Act
    indexed = storage.complete_restore(entry.id, RecycleBinReindexer(images, folders, _Extractor()))

    # Assert
    assert not indexed
    assert destination.read_bytes() == b"image"
    assert repository.pending_restores() == {str(destination): hashlib.sha256(b"image").hexdigest()}
    assert str(destination) not in images.get_filtered_paths(restrict_to_enabled_folders=True)
    outside_folder = folders.add(str(tmp_path))
    IndexerService(images, extractor=_Extractor()).build_index(
        [tmp_path], folder_id=outside_folder.id,
    )
    assert images.image_set_contains_path(set_id, str(destination))
    assert repository.pending_restores() == {}
    images.close()
    folders.close()


def test_index_restored_changed_file_does_not_restore_set_membership(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    original_folder = tmp_path / "original"
    original_folder.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    image = original_folder / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(original_folder))
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "", folder_id=folder_record.id)
    set_id = images.create_image_set("Family")
    images.add_images_to_set(set_id, [str(image)])
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    destination = outside / "photo.jpg"
    storage.restore_files(entry.id, destination)
    storage.complete_restore(entry.id, RecycleBinReindexer(images, folders, _Extractor()))
    destination.write_bytes(b"other")
    outside_folder = folders.add(str(outside))

    # Act
    _, errors = IndexerService(images, extractor=_Extractor()).build_index(
        [outside], folder_id=outside_folder.id,
    )

    # Assert
    assert errors == 1
    assert not images.image_set_contains_path(set_id, str(destination))
    assert str(destination) in repository.pending_restores()
    images.close()
    folders.close()


def test_index_restored_file_does_not_attach_recreated_set(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    original_folder = tmp_path / "original"
    original_folder.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    image = original_folder / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder_record = folders.add(str(original_folder))
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "", folder_id=folder_record.id)
    old_set = images.create_image_set("Family")
    images.add_images_to_set(old_set, [str(image)])
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    destination = outside / "photo.jpg"
    storage.restore_files(entry.id, destination)
    storage.complete_restore(entry.id, RecycleBinReindexer(images, folders, _Extractor()))
    images.delete_image_set(old_set)
    replacement = images.create_image_set("Replacement")
    outside_folder = folders.add(str(outside))

    # Act
    IndexerService(images, extractor=_Extractor()).build_index(
        [outside], folder_id=outside_folder.id,
    )

    # Assert
    assert replacement == old_set
    assert not images.image_set_contains_path(replacement, str(destination))
    assert repository.pending_restores() == {}
    images.close()
    folders.close()

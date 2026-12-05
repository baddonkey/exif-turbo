from __future__ import annotations

import hashlib
import errno
import gettext
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Literal

import pytest
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

from exif_turbo.config import RECYCLE_BIN_MARKER, recycle_bin_dir
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo import i18n
from exif_turbo.i18n.translator import Translator
from exif_turbo.indexing.image_finder import ImageFinder
from exif_turbo.indexing.indexer_service import IndexerService
from exif_turbo.indexing import recycle_bin_storage
from exif_turbo.indexing.recycle_bin_storage import RecycleBinStorage
from exif_turbo.tagging.sidecar_repository import FilesystemSidecarRepository
from exif_turbo.utils.media_mutation_lock import MediaMutationLock
from exif_turbo.utils.media_path_lock import MediaPathLock


def test_recycle_bin_dir_databases_with_same_stem_are_distinct(tmp_path: Path) -> None:
    # Arrange
    first = tmp_path / "photos.db"
    second = tmp_path / "photos.sqlite"

    # Act / Assert
    assert recycle_bin_dir(first) != recycle_bin_dir(second)


def test_held_bytes_measures_files_including_partial_copies(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, _ = _prepared_entry(tmp_path, sidecar=True)
    entry = repository.get_entry(entry_id)
    partial = storage.image_path(entry).parent / ".copy-partial"
    partial.write_bytes(b"im")

    # Act
    held = storage.held_bytes()

    # Assert
    assert held == 10
    images.close()


def test_held_bytes_missing_bin_storage_reports_error(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, _ = _prepared_entry(tmp_path)
    storage.move_prepared(entry_id)
    entry = repository.get_entry(entry_id)
    storage.image_path(entry).unlink()

    # Act / Assert
    with pytest.raises(FileNotFoundError, match="storage is incomplete"):
        storage.held_bytes()
    images.close()


@pytest.mark.parametrize("language", ["de", "fr", "it", "rm"])
def test_restore_unavailable_folder_reports_translated_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str,
) -> None:
    # Arrange
    images, repository, storage, entry_id, _image = _prepared_entry(tmp_path)
    entry = storage.move_prepared(entry_id)
    po = (
        Path(__file__).resolve().parents[2] / "src" / "exif_turbo" / "i18n"
        / "locales" / language / "LC_MESSAGES" / "exif_turbo.po"
    )
    with po.open(encoding="utf-8") as file:
        catalog = read_po(file)
    compiled = BytesIO()
    write_mo(compiled, catalog)
    compiled.seek(0)
    translations = gettext.GNUTranslations(compiled)
    translator = Translator(settings=None)
    monkeypatch.setattr(translator, "_gt", translations)
    monkeypatch.setattr(i18n, "_translator", translator)
    destination = tmp_path / "offline" / "photo.jpg"
    message = "Restore folder is unavailable: {path}"

    # Act / Assert
    with pytest.raises(ValueError) as failure:
        storage.restore_files(entry_id, destination)
    assert str(failure.value) == translations.gettext(message).format(path=destination.parent)
    assert translations.gettext(message) != message
    assert repository.get_entry(entry_id).state == "binned"
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    images.close()


def _prepared_entry(
    tmp_path: Path, *, source: Literal["marked", "duplicates"] = "marked",
    sidecar: bool = False,
) -> tuple[ImageIndexRepository, RecycleBinRepository, RecycleBinStorage, str, Path]:
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    if sidecar:
        FilesystemSidecarRepository.sidecar_path(image).write_bytes(b"tag")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source=source, image_size=5,
        sidecar_size=3 if sidecar else None, removed_at=datetime.now(timezone.utc),
        retention=timedelta(days=30),
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
        expected_sidecar_sha256=hashlib.sha256(b"tag").hexdigest() if sidecar else None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    return images, repository, storage, entry.id, image


def test_prepare_image_and_sidecar_keeps_originals_and_excludes_copies(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image bytes")
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    sidecar.write_bytes(b"sidecar bytes")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, image.stat().st_size, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=image.stat().st_size,
        sidecar_size=sidecar.stat().st_size, removed_at=datetime.now(timezone.utc),
        retention=timedelta(days=30),
    )
    storage = RecycleBinStorage(repository, db_path)

    # Act
    prepared = storage.prepare(entry.id)
    found = [record[0] for record in ImageFinder(skip_dotfiles=False).iter_images([tmp_path])]

    # Assert
    assert prepared.state == "prepared"
    assert prepared.image_sha256 == hashlib.sha256(b"image bytes").hexdigest()
    assert prepared.sidecar_sha256 == hashlib.sha256(b"sidecar bytes").hexdigest()
    assert image.read_bytes() == storage.read_stored(storage.image_path(prepared)) == b"image bytes"
    assert sidecar.read_bytes() == storage.read_stored(storage.sidecar_path(prepared)) == b"sidecar bytes"
    assert found == [image]
    images.close()


def test_indexing_while_bin_operation_locked_is_rejected(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    indexer = IndexerService(images)

    # Act / Assert
    with MediaMutationLock(db_path):
        with pytest.raises(RuntimeError, match="indexing or Recycle Bin"):
            indexer.build_index([tmp_path])
    images.close()


def test_move_prepared_concurrent_path_writer_is_rejected_until_released(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    acquired = threading.Event()
    release = threading.Event()

    def writer() -> None:
        with MediaPathLock(image):
            acquired.set()
            release.wait(timeout=10)

    thread = threading.Thread(target=writer)
    thread.start()
    assert acquired.wait(timeout=10)
    try:
        # Act
        with pytest.raises(BlockingIOError, match="another operation"):
            storage.move_prepared(entry_id)

        # Assert
        assert image.read_bytes() == b"image"
        assert repository.get_entry(entry_id).state == "prepared"
    finally:
        release.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert storage.move_prepared(entry_id).state == "binned"
    images.close()


def test_prepare_missing_sidecar_records_failure_and_can_retry(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=3, removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)

    # Act
    with pytest.raises(FileNotFoundError):
        storage.prepare(entry.id)
    failed = repository.get_entry(entry.id)
    sidecar.write_bytes(b"tag")
    retried = storage.prepare(entry.id)

    # Assert
    assert failed.state == "staging"
    assert failed.error
    assert image.read_bytes() == b"image"
    assert retried.state == "prepared"
    assert retried.error is None
    assert storage.read_stored(storage.sidecar_path(retried)) == b"tag"
    images.close()


def test_prepare_interrupted_before_copy_leaves_scanner_marker(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "missing.jpg"
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)

    # Act
    with pytest.raises(FileNotFoundError):
        storage.prepare(entry.id)

    # Assert
    assert (recycle_bin_dir(db_path) / RECYCLE_BIN_MARKER).is_file()
    assert repository.get_entry(entry.id).state == "staging"
    images.close()


def test_prepare_canceled_during_copy_can_retry_and_restore(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    content = b"x" * (2 * 1024 * 1024)
    image.write_bytes(content)
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, len(content), {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=len(content), sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(content).hexdigest(),
    )
    storage = RecycleBinStorage(repository, db_path)
    checks = 0

    def cancel_during_copy() -> bool:
        nonlocal checks
        checks += 1
        return checks == 2

    # Act
    with pytest.raises(InterruptedError):
        storage.prepare(entry.id, cancel_check=cancel_during_copy)
    assert image.read_bytes() == content
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    storage.restore_files(entry.id, image)
    storage.complete_restore(
        entry.id,
        lambda path: images.upsert_image(str(path), path.name, 0, len(content), {}, ""),
    )

    # Assert
    assert image.read_bytes() == content
    assert repository.list_entries() == []
    images.close()


def test_restore_unrecognized_partial_copy_is_preserved(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    entry = storage.move_prepared(entry_id)
    partial = storage.image_path(entry).parent / ".copy-unrecognized"
    partial.write_bytes(b"unique")
    storage.restore_files(entry_id, image)

    # Act
    with pytest.raises(ValueError, match="manual review"):
        storage.complete_restore(
            entry_id,
            lambda path: images.upsert_image(str(path), path.name, 0, 5, {}, ""),
        )

    # Assert
    assert partial.read_bytes() == b"unique"
    assert repository.get_entry(entry_id).state == "restored_cleanup"
    assert image.read_bytes() == b"image"
    images.close()


def test_prepare_changed_image_reports_error_without_changing_original(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"changed")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)

    # Act
    with pytest.raises(ValueError, match="File size changed"):
        storage.prepare(entry.id)

    # Assert
    failed = repository.get_entry(entry.id)
    assert failed.state == "staging"
    assert failed.error
    assert image.read_bytes() == b"changed"
    images.close()


def test_prepare_reviewed_same_size_change_preserves_original(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="duplicates", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"image").hexdigest(),
    )
    image.write_bytes(b"other")
    storage = RecycleBinStorage(repository, db_path)

    # Act
    with pytest.raises(ValueError, match="content changed"):
        storage.prepare(entry.id)

    # Assert
    assert image.read_bytes() == b"other"
    assert repository.get_entry(entry.id).state == "staging"
    assert repository.get_entry(entry.id).error
    images.close()


def test_prepare_duplicate_without_reviewed_hash_preserves_original(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="duplicates", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )

    # Act
    with pytest.raises(ValueError, match="reviewed file fingerprint"):
        RecycleBinStorage(repository, db_path).prepare(entry.id)

    # Assert
    assert image.read_bytes() == b"image"
    assert repository.get_entry(entry.id).state == "staging"
    images.close()


def test_prepare_same_size_rewrite_with_restored_mtime_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    original = image.stat()
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage._ensure_bin_root()
    monkeypatch.setattr(storage, "_sync_directory", lambda path: None)
    real_fsync = os.fsync
    rewritten = False

    def rewrite_after_copy(fd: int) -> None:
        nonlocal rewritten
        real_fsync(fd)
        if not rewritten:
            rewritten = True
            image.write_bytes(b"other")
            os.utime(image, ns=(original.st_atime_ns, original.st_mtime_ns))

    monkeypatch.setattr(os, "fsync", rewrite_after_copy)

    # Act
    with pytest.raises(ValueError, match="File changed"):
        storage.prepare(entry.id)

    # Assert
    assert image.read_bytes() == b"other"
    assert repository.get_entry(entry.id).state == "staging"
    images.close()


def test_move_prepared_success_keeps_verified_copies_and_removes_catalog(
    tmp_path: Path,
) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    sidecar = FilesystemSidecarRepository.sidecar_path(image)

    # Act
    entry = storage.move_prepared(entry_id)

    # Assert
    assert entry.state == "binned"
    assert not image.exists()
    assert not sidecar.exists()
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    assert storage.read_stored(storage.sidecar_path(entry)) == b"tag"
    assert images.count_images("") == 0
    images.close()


def test_move_prepared_offline_folder_keeps_journal_and_catalog(tmp_path: Path) -> None:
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
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    folder.rename(tmp_path / "offline")

    # Act
    with pytest.raises(FileNotFoundError, match="folder is unavailable"):
        storage.move_prepared(entry.id)

    # Assert
    assert repository.get_entry(entry.id).state == "prepared"
    assert images.count_images("") == 1
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    images.close()


@pytest.mark.parametrize("link_error", [errno.EOPNOTSUPP, errno.EPERM])
def test_restore_without_hardlinks_recovers_after_partial_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, link_error: int,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    sidecar.write_bytes(b"tag")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5, sidecar_size=3,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    real_rename = recycle_bin_storage._rename_no_replace
    fail_sidecar = True

    def unsupported_link(*args: object, **kwargs: object) -> None:
        raise OSError(link_error, "Hardlinks unsupported")

    def interrupted_rename(source: Path, destination: Path) -> None:
        nonlocal fail_sidecar
        if Path(destination) == sidecar and fail_sidecar:
            fail_sidecar = False
            raise PermissionError("Temporary failure")
        real_rename(source, destination)

    monkeypatch.setattr(os, "link", unsupported_link)
    monkeypatch.setattr(recycle_bin_storage, "_rename_no_replace", interrupted_rename)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    with pytest.raises(PermissionError):
        storage.restore_files(entry.id, image)

    # Act
    storage.restore_files(entry.id, image)
    storage.complete_restore(
        entry.id,
        lambda path: images.upsert_image(str(path), path.name, 0, 5, {}, ""),
    )

    # Assert
    assert image.read_bytes() == b"image"
    assert sidecar.read_bytes() == b"tag"
    assert repository.list_entries() == []
    images.close()


def test_restore_without_hardlinks_does_not_overwrite_new_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    entry = storage.move_prepared(entry_id)
    real_rename = recycle_bin_storage._rename_no_replace

    def unsupported_link(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EOPNOTSUPP, "Hardlinks unsupported")

    def occupied_rename(source: Path, destination: Path) -> None:
        if Path(destination) == image:
            image.write_bytes(b"other")
        real_rename(source, destination)

    monkeypatch.setattr(os, "link", unsupported_link)
    monkeypatch.setattr(recycle_bin_storage, "_rename_no_replace", occupied_rename)

    # Act
    with pytest.raises(FileExistsError):
        storage.restore_files(entry_id, image)

    # Assert
    assert image.read_bytes() == b"other"
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    assert repository.get_entry(entry_id).state == "restoring"
    images.close()


def test_prepare_without_publication_support_preserves_original_and_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    )
    storage = RecycleBinStorage(repository, db_path)

    def unsupported(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EOPNOTSUPP, "Operation unsupported")

    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(recycle_bin_storage, "_rename_no_replace", unsupported)

    # Act / Assert
    with pytest.raises(OSError, match="unsupported"):
        storage.prepare(entry.id)
    assert image.read_bytes() == b"image"
    assert repository.get_entry(entry.id).state == "staging"
    assert repository.get_entry(entry.id).error
    images.close()


def test_move_prepared_duplicate_without_keeper_preserves_original(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(
        tmp_path, source="duplicates",
    )

    # Act
    with pytest.raises(ValueError, match="keeper"):
        storage.move_prepared(entry_id, keeper_check=lambda: False)

    # Assert
    assert image.read_bytes() == b"image"
    assert repository.get_entry(entry_id).state == "prepared"
    assert repository.get_entry(entry_id).error
    images.close()


def test_move_prepared_changed_original_is_not_removed(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    original = image.stat()
    image.write_bytes(b"other")
    os.utime(image, ns=(original.st_atime_ns, original.st_mtime_ns))

    # Act
    with pytest.raises(ValueError, match="changed"):
        storage.move_prepared(entry_id)

    # Assert
    assert image.read_bytes() == b"other"
    assert storage.read_stored(storage.image_path(repository.get_entry(entry_id))) == b"image"
    assert repository.get_entry(entry_id).state == "prepared"
    images.close()


def test_move_prepared_corrupt_stored_copy_keeps_original(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    stored = storage.image_path(repository.get_entry(entry_id))
    stored.write_bytes(b"other")

    # Act
    with pytest.raises(ValueError, match="failed verification"):
        storage.move_prepared(entry_id)

    # Assert
    assert image.read_bytes() == b"image"
    assert repository.get_entry(entry_id).state == "prepared"
    images.close()


def test_move_prepared_sidecar_appearing_before_removal_keeps_original(
    tmp_path: Path,
) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(
        tmp_path, source="duplicates",
    )
    sidecar = FilesystemSidecarRepository.sidecar_path(image)

    def keeper_check() -> bool:
        sidecar.write_bytes(b"new tag")
        return True

    # Act
    with pytest.raises(ValueError, match="appeared"):
        storage.move_prepared(entry_id, keeper_check=keeper_check)

    # Assert
    assert image.read_bytes() == b"image"
    assert sidecar.read_bytes() == b"new tag"
    assert repository.get_entry(entry_id).state == "prepared"
    images.close()


def test_move_prepared_partial_failure_can_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    real_unlink = Path.unlink

    def deny_image(path: Path, missing_ok: bool = False) -> None:
        if path == image:
            raise PermissionError("Image is in use")
        real_unlink(path, missing_ok=missing_ok)

    # Act
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_image)
        with pytest.raises(PermissionError):
            storage.move_prepared(entry_id)
    failed = repository.get_entry(entry_id)
    retried = storage.move_prepared(entry_id)

    # Assert
    assert failed.state == "prepared"
    assert failed.error
    assert not sidecar.exists()
    assert not image.exists()
    assert retried.state == "binned"
    assert storage.read_stored(storage.sidecar_path(retried)) == b"tag"
    assert storage.read_stored(storage.image_path(retried)) == b"image"
    images.close()


def test_move_prepared_after_restart_retains_recovery_journal(tmp_path: Path) -> None:
    # Arrange
    images, _, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    sidecar.unlink()
    images.close()
    reopened = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = RecycleBinRepository(reopened)
    storage = RecycleBinStorage(repository, tmp_path / "index.db")

    # Act
    entry = storage.move_prepared(entry_id)

    # Assert
    assert entry.state == "binned"
    assert not image.exists()
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    assert storage.read_stored(storage.sidecar_path(entry)) == b"tag"
    reopened.close()


def test_restore_files_existing_destination_is_not_overwritten(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    storage.move_prepared(entry_id)
    image.write_bytes(b"new")

    # Act
    with pytest.raises(FileExistsError):
        storage.restore_files(entry_id, image)

    # Assert
    assert image.read_bytes() == b"new"
    assert repository.get_entry(entry_id).state == "binned"
    assert storage.read_stored(storage.image_path(repository.get_entry(entry_id))) == b"image"
    images.close()


def test_restore_files_renamed_image_updates_sidecar_source(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    sidecar_path = FilesystemSidecarRepository.sidecar_path(image)
    sidecar_path.write_text(json.dumps({
        "schema_version": 1,
        "source": {"filename": image.name},
        "updated_at": "2026-01-01T00:00:00Z",
        "tags": [],
        "free_tags": ["family"],
    }), encoding="utf-8")
    original_mtime = image.stat().st_mtime_ns
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        image, batch_id="batch", source="marked", image_size=5,
        sidecar_size=sidecar_path.stat().st_size,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    destination = tmp_path / "renamed.jpg"

    # Act
    restored = storage.restore_files(entry.id, destination)

    # Assert
    loaded = FilesystemSidecarRepository().read(destination)
    assert restored.state == "restoring"
    assert destination.read_bytes() == b"image"
    assert destination.stat().st_mtime_ns == original_mtime
    assert loaded is not None
    assert loaded.sidecar.source.filename == "renamed.jpg"
    assert loaded.sidecar.free_tags == ("family",)
    assert storage.read_stored(storage.image_path(restored)) == b"image"
    images.close()


def test_restore_files_partial_failure_can_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    storage.move_prepared(entry_id)
    sidecar = FilesystemSidecarRepository.sidecar_path(image)
    real_link = os.link

    def deny_sidecar(source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
                     destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
                     *, src_dir_fd: int | None = None, dst_dir_fd: int | None = None,
                     follow_symlinks: bool = True) -> None:
        if Path(os.fsdecode(destination)) == sidecar:
            raise PermissionError("Sidecar path is unavailable")
        real_link(source, destination, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd,
                  follow_symlinks=follow_symlinks)

    # Act
    with monkeypatch.context() as patch:
        patch.setattr(os, "link", deny_sidecar)
        with pytest.raises(PermissionError):
            storage.restore_files(entry_id, image)
    failed = repository.get_entry(entry_id)
    restored = storage.restore_files(entry_id, image)

    # Assert
    assert failed.state == "restoring"
    assert failed.error
    assert restored.error is None
    assert image.read_bytes() == b"image"
    assert sidecar.read_bytes() == b"tag"
    assert storage.read_stored(storage.image_path(restored)) == b"image"
    images.close()


def test_purge_deletes_stored_files_and_manifest(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    entry = storage.move_prepared(entry_id)
    stored_image = storage.image_path(entry)

    # Act
    storage.purge(entry_id)

    # Assert
    assert not stored_image.exists()
    assert not image.exists()
    with pytest.raises(KeyError):
        repository.get_entry(entry_id)
    images.close()


def test_purge_partial_failure_keeps_journal_for_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    images, repository, storage, entry_id, _ = _prepared_entry(tmp_path, sidecar=True)
    entry = storage.move_prepared(entry_id)
    stored_image = storage.image_path(entry)
    real_unlink = Path.unlink

    def deny_image(path: Path, missing_ok: bool = False) -> None:
        if path == stored_image:
            raise PermissionError("Stored image is in use")
        real_unlink(path, missing_ok=missing_ok)

    # Act
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_image)
        with pytest.raises(PermissionError):
            storage.purge(entry_id)
    failed = repository.get_entry(entry_id)
    storage.purge(entry_id)

    # Assert
    assert failed.state == "purging"
    assert failed.error
    with pytest.raises(KeyError):
        repository.get_entry(entry_id)
    images.close()


def test_complete_restore_reindexes_and_restores_surviving_membership(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    image = tmp_path / "photo.jpg"
    image.write_bytes(b"image")
    images = ImageIndexRepository(db_path, key="")
    images.upsert_image(str(image), image.name, 0.0, 5, {}, "")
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
    storage.restore_files(entry.id, image)

    def reindex(path: Path) -> None:
        images.upsert_image(str(path), path.name, path.stat().st_mtime, 5, {}, "")

    # Act
    storage.complete_restore(entry.id, reindex)

    # Assert
    assert image.read_bytes() == b"image"
    assert images.image_set_contains_path(set_id, str(image))
    assert not storage.image_path(entry).exists()
    with pytest.raises(KeyError):
        repository.get_entry(entry.id)
    images.close()


def test_complete_restore_failed_reindex_keeps_recoverable_copy(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    entry = storage.move_prepared(entry_id)
    storage.restore_files(entry_id, image)

    def fail_reindex(path: Path) -> None:
        raise RuntimeError("Indexer unavailable")

    # Act
    with pytest.raises(RuntimeError, match="Indexer unavailable"):
        storage.complete_restore(entry_id, fail_reindex)

    # Assert
    assert repository.get_entry(entry_id).state == "restoring"
    assert repository.get_entry(entry_id).error
    assert storage.read_stored(storage.image_path(entry)) == image.read_bytes() == b"image"
    images.close()


def test_complete_restore_cleanup_failure_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path)
    entry = storage.move_prepared(entry_id)
    storage.restore_files(entry_id, image)
    stored = storage.image_path(entry)
    real_unlink = Path.unlink
    reindex_count = 0

    def deny_stored(path: Path, missing_ok: bool = False) -> None:
        if path == stored:
            raise PermissionError("Stored image is in use")
        real_unlink(path, missing_ok=missing_ok)

    def reindex(path: Path) -> None:
        nonlocal reindex_count
        reindex_count += 1
        images.upsert_image(str(path), path.name, 0.0, 5, {}, "")

    # Act
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", deny_stored)
        with pytest.raises(PermissionError):
            storage.complete_restore(entry_id, reindex)
    failed = repository.get_entry(entry_id)
    storage.complete_restore(entry_id, reindex)

    # Assert
    assert failed.state == "restored_cleanup"
    assert failed.error
    assert reindex_count == 1
    assert image.read_bytes() == b"image"
    with pytest.raises(KeyError):
        repository.get_entry(entry_id)
    images.close()


def test_move_prepared_stores_encrypted_copies_and_restores_plaintext(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    entry = storage.move_prepared(entry_id)
    destination = tmp_path / "restored" / "photo.jpg"
    destination.parent.mkdir()

    # Act
    stored_image = storage.image_path(entry).read_bytes()
    stored_sidecar = storage.sidecar_path(entry).read_bytes()
    storage.restore_files(entry_id, destination)

    # Assert
    assert b"image" not in stored_image and b"tag" not in stored_sidecar
    assert destination.read_bytes() == b"image"
    assert FilesystemSidecarRepository.sidecar_path(destination).read_bytes() == b"tag"
    images.close()


def test_encrypt_legacy_plaintext_entry_encrypts_in_place_and_stays_restorable(
    tmp_path: Path,
) -> None:
    # Arrange
    images, repository, storage, entry_id, image = _prepared_entry(tmp_path, sidecar=True)
    entry = storage.move_prepared(entry_id)
    storage.image_path(entry).write_bytes(b"image")
    storage.sidecar_path(entry).write_bytes(b"tag")
    assert storage.needs_encryption(entry)

    # Act
    changed = storage.encrypt_legacy(entry_id)

    # Assert
    assert changed and not storage.needs_encryption(entry)
    assert b"image" not in storage.image_path(entry).read_bytes()
    assert storage.read_stored(storage.image_path(entry)) == b"image"
    assert storage.read_stored(storage.sidecar_path(entry)) == b"tag"
    assert storage.held_bytes() == 8
    destination = tmp_path / "restored" / "photo.jpg"
    destination.parent.mkdir()
    storage.restore_files(entry_id, destination)
    assert destination.read_bytes() == b"image"
    images.close()


def test_restore_tampered_encrypted_copy_fails_verification(tmp_path: Path) -> None:
    # Arrange
    images, repository, storage, entry_id, _image = _prepared_entry(tmp_path)
    entry = storage.move_prepared(entry_id)
    stored = storage.image_path(entry)
    data = bytearray(stored.read_bytes())
    data[-1] ^= 1
    stored.write_bytes(bytes(data))

    # Act / Assert
    with pytest.raises(ValueError, match="failed verification"):
        storage.restore_files(entry_id, tmp_path / "restored.jpg")
    assert not (tmp_path / "restored.jpg").exists()
    images.close()

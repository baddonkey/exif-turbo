from __future__ import annotations

from pathlib import Path

from pytestqt.qtbot import QtBot

from exif_turbo.data.duplicate_review_repository import SavedReviewGroup
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.indexing.duplicate_scan import DuplicateScanResult
from exif_turbo.ui.workers.duplicate_worker import DuplicateScanWorker


def test_scan_worker_emits_incremental_groups_and_finished_result(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=folder.id)
    worker = DuplicateScanWorker(db_path, "", likely=False)
    groups: list[SavedReviewGroup] = []
    results: list[DuplicateScanResult] = []
    errors: list[str] = []
    worker.group_ready.connect(groups.append)
    worker.result_ready.connect(results.append)
    worker.failed.connect(errors.append)

    # Act
    worker.run()

    # Assert
    assert not errors
    assert len(groups) == len(results) == 1
    assert groups[0].review.key == results[0].groups[0].review.key
    images.close()
    folders.close()


def test_scan_worker_background_thread_uses_its_own_connections(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name in ("first.jpg", "second.jpg"):
        path = tmp_path / name
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=folder.id)
    worker = DuplicateScanWorker(db_path, "", likely=False)
    results: list[DuplicateScanResult] = []
    worker.result_ready.connect(results.append)

    # Act
    with qtbot.waitSignal(worker.finished, timeout=10000):
        worker.start()

    # Assert
    assert len(results) == 1
    assert len(results[0].groups) == 1
    images.close()
    folders.close()

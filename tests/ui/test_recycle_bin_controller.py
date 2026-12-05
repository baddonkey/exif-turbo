from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtCore import QUrl
from pytestqt.qtbot import QtBot

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo.tagging.custom_tag_migration import CustomTagMigrationService
from exif_turbo.indexing.recycle_bin_storage import RecycleBinStorage
from exif_turbo.ui.models.exif_list_model import ExifListModel
from exif_turbo.ui.models.folder_list_model import FolderListModel
from exif_turbo.ui.models.search_list_model import SearchListModel
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.view_models.app_controller import AppController
from exif_turbo.ui.view_models.recycle_bin_controller import RecycleBinController
from exif_turbo.ui.workers.recycle_bin_worker import RecycleBinBatchResult
from exif_turbo.utils.preview_cache import preview_cache_name_from_stamp, preview_dir
from exif_turbo.utils.thumb_cache import thumb_cache_name_from_stamp


class _Extractor:
    def extract(self, path: Path) -> dict[str, str]:
        return {"EXIF:Make": "Camera"}


def test_scheduled_maintenance_expires_old_entries_after_reconciliation(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"image")
    images.upsert_image(str(path), path.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        path, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc) - timedelta(days=31), retention=timedelta(days=30),
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    storage.move_prepared(entry.id)
    with images.conn:
        images.conn.execute(
            "UPDATE recycle_bin_entries SET expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00.000000+00:00", entry.id),
        )
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    results: list[RecycleBinBatchResult] = []
    controller.operationCompleted.connect(results.append)

    # Act
    controller.schedule_maintenance()
    qtbot.waitUntil(lambda: len(results) == 2, timeout=10000)

    # Assert
    assert [result.operation for result in results] == ["reconcile", "expire"]
    assert results[-1].entry_ids == (entry.id,)
    assert repository.list_entries() == []
    controller.detach()
    images.close()


def test_scheduled_maintenance_keeps_reconciliation_errors_visible(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"image")
    images.upsert_image(str(path), path.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        path, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    RecycleBinStorage(repository, db_path).prepare(entry.id)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")

    # Act
    with qtbot.waitSignal(controller.operationFailed, timeout=10000) as error:
        controller.schedule_maintenance()

    # Assert
    assert "Interrupted removal requires review and retry" in error.args[0]
    assert "Interrupted removal requires review and retry" in controller.report
    assert path.exists()
    controller.detach()
    images.close()


def test_scheduled_maintenance_waits_for_other_activity(tmp_path: Path, qtbot: QtBot) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    busy = [True]
    controller = RecycleBinController(db_path, is_other_busy=lambda: busy[0])
    controller.attach(images, "")
    results: list[RecycleBinBatchResult] = []
    controller.operationCompleted.connect(results.append)

    # Act
    controller.schedule_maintenance()
    assert not controller.busy
    busy[0] = False
    qtbot.waitUntil(lambda: len(results) == 2, timeout=10000)

    # Assert
    assert [result.operation for result in results] == ["reconcile", "expire"]
    controller.detach()
    images.close()


def test_app_reopens_recycle_bin_with_new_password_after_rekey(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    old_password = "existing-secret-1"
    new_password = "updated-secret-2"
    images = ImageIndexRepository(db_path, key=old_password)
    images.mark_migration_completed(CustomTagMigrationService.MIGRATION_NAME)
    images.close()
    controller = AppController(
        db_path, SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(), FolderListModel(),
    )
    controller._do_unlock(old_password)
    qtbot.waitUntil(
        lambda: not controller.isBusy
        and not controller._recycle_bin.busy
        and not controller.isBuildingThumbs
        and not controller.isIndexing
        and not any(
            worker is not None and worker.isRunning()
            for worker in (
                controller._ai_search_worker, controller._search_worker,
                controller._year_counts_worker, controller._load_more_worker,
                controller._folder_tree_worker, *controller._finishing_search_workers,
            )
        ),
        timeout=10000,
    )

    # Act
    with qtbot.waitSignal(controller.passwordChangeFinished, timeout=30000) as changed:
        controller.changePassword(old_password, new_password)
    qtbot.waitUntil(
        lambda: not controller._recycle_bin.busy and not controller.isBuildingThumbs
        and not controller.isIndexing and not controller.isBusy,
        timeout=10000,
    )
    with qtbot.waitSignal(controller._recycle_bin.operationCompleted, timeout=10000) as checked:
        controller._recycle_bin.start("reconcile")

    # Assert
    assert changed.args[0] is True, changed.args[1]
    assert isinstance(checked.args[0], RecycleBinBatchResult)
    controller.close()


@pytest.mark.parametrize("retention_days", [0, 90])
def test_app_moves_only_marked_members_of_selected_set_and_selects_batch(
    tmp_path: Path, qtbot: QtBot, retention_days: int,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    images.mark_migration_completed(CustomTagMigrationService.MIGRATION_NAME)
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    set_id = images.create_image_set("Selected")
    images.add_images_to_set(set_id, [str(paths[0])])
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    preview_dir(cache_dir).mkdir()
    cached: list[tuple[Path, Path, Path]] = []
    for path in paths:
        thumb = thumb_cache_name_from_stamp(str(path), 0.0, 5)
        preview = preview_cache_name_from_stamp(str(path), 0.0, 5)
        files = (
            cache_dir / thumb, cache_dir / (thumb[:-4] + ".skip"),
            preview_dir(cache_dir) / preview,
        )
        for item in files:
            item.write_bytes(b"cache")
        cached.append(files)
    images.close()
    settings = SettingsModel(tmp_path / "settings.json")
    settings.setRecycleBinRetentionDays(retention_days)
    controller = AppController(
        db_path, SearchListModel(cache_dir=tmp_path / "thumbs"),
        ExifListModel(), FolderListModel(), cache_dir=cache_dir, allow_plaintext_db=True,
        settings=settings,
    )
    controller._do_unlock("")
    qtbot.waitUntil(
        lambda: not controller._recycle_bin.busy and not controller.isBuildingThumbs
        and not controller.isIndexing and not controller.isBusy,
        timeout=10000,
    )
    controller.setActionImageSet(set_id)

    # Act
    with qtbot.waitSignal(controller._recycle_bin.operationCompleted, timeout=10000):
        controller.deleteMarkedImages()
    selected = controller.selectRecycleBatch()

    # Assert
    assert selected and controller.hasRecycleBatch
    assert not paths[0].exists() and paths[1].exists()
    assert len(controller._recycle_bin.model.selected_ids()) == 1
    assert controller._recycle_bin.model.totalCount == 1
    reopened = ImageIndexRepository(db_path, key="")
    entry = RecycleBinRepository(reopened).list_entries()[0]
    reopened.close()
    if retention_days:
        assert entry.expires_at is not None
        assert (
            datetime.fromisoformat(entry.expires_at) - datetime.fromisoformat(entry.removed_at)
        ) == timedelta(days=retention_days)
    else:
        assert entry.expires_at is None
    assert all(not item.exists() for item in cached[0])
    assert all(item.exists() for item in cached[1])
    controller.close()


def test_bin_controller_moves_and_restores_selected_set_members(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "", folder_id=folder.id)
        images.mark_image(str(path), True)
    set_id = images.create_image_set("Selected")
    images.add_images_to_set(set_id, [str(paths[0])])
    controller = RecycleBinController(db_path)
    controller.attach(images, "")

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as moved_signal:
        controller.start("move_marked", marked_set_id=set_id)
    moved = moved_signal.args[0]
    assert isinstance(moved, RecycleBinBatchResult)
    assert moved.paths == (str(paths[0]),)
    assert paths[1].exists()
    assert controller.model.rowCount() == 1
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as restored_signal:
        controller.undo_batch(moved.batch_id, list(moved.entry_ids), extractor=_Extractor())
    restored = restored_signal.args[0]

    # Assert
    assert isinstance(restored, RecycleBinBatchResult)
    assert not restored.failures
    assert paths[0].read_bytes() == b"image"
    assert images.image_set_contains_path(set_id, str(paths[0]))
    assert controller.model.rowCount() == 0
    controller.detach()
    images.close()
    folders.close()


def test_bin_controller_undo_rejects_entries_from_another_batch(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"image")
    images.upsert_image(str(path), path.name, 0, 5, {}, "")
    images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as moved_signal:
        controller.start("move_marked")
    result = moved_signal.args[0]
    assert isinstance(result, RecycleBinBatchResult)

    # Act / Assert
    with pytest.raises(ValueError, match="completed batch"):
        controller.undo_batch("different-batch", list(result.entry_ids))
    assert not path.exists()
    assert controller.model.rowCount() == 1
    controller.detach()
    images.close()


def test_bin_controller_restore_conflict_then_new_name_preserves_both_files(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"original")
    images.upsert_image(str(path), path.name, 0, 8, {}, "", folder_id=folder.id)
    images.mark_image(str(path), True)
    monkeypatch.setattr(
        "exif_turbo.ui.workers.recycle_bin_worker.ExifMetadataExtractor", _Extractor
    )
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as moved_signal:
        controller.start("move_marked")
    moved = moved_signal.args[0]
    assert isinstance(moved, RecycleBinBatchResult)
    controller.model.set_selected_ids(list(moved.entry_ids))
    path.write_bytes(b"replacement")

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as conflict_signal:
        controller.restoreSelected()
    conflict = conflict_signal.args[0]
    destination = tmp_path / "restored.jpg"
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as restored_signal:
        controller.restoreToUrl(moved.entry_ids[0], QUrl.fromLocalFile(str(destination)).toString())
    restored = restored_signal.args[0]

    # Assert
    assert isinstance(conflict, RecycleBinBatchResult) and conflict.failures
    assert isinstance(restored, RecycleBinBatchResult) and not restored.failures
    assert path.read_bytes() == b"replacement"
    assert destination.read_bytes() == b"original"
    assert controller.model.rowCount() == 0
    controller.detach()
    images.close()
    folders.close()


def test_bin_controller_detach_stops_worker_and_clears_locked_view(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    path = tmp_path / "photo.jpg"
    path.write_bytes(b"image")
    images.upsert_image(str(path), path.name, 0, 5, {}, "")
    images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    controller.start("move_marked")

    # Act
    controller.detach()
    QCoreApplication.processEvents()

    # Assert
    assert not controller.busy
    assert controller.model.rowCount() == 0
    images.close()


def test_bin_controller_detach_clears_filter_before_reopening(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    path = tmp_path / "photo.jpg"
    images.upsert_image(str(path), path.name, 0, 5, {}, "")
    repository = RecycleBinRepository(images)
    repository.create_entry(
        path, batch_id="batch", source="marked", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
    )
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    controller.model.setFilter("does-not-match", "duplicates")

    # Act
    controller.detach()
    controller.attach(images, "")

    # Assert
    assert controller.model.rowCount() == 1
    controller.detach()
    images.close()


def test_bin_controller_detach_during_busy_notification_stops_worker(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    controller.busyChanged.connect(lambda: controller.detach() if controller.busy else None)

    # Act
    controller.start("move_marked")
    QCoreApplication.processEvents()

    # Assert
    assert not controller.busy
    assert controller.model.rowCount() == 0
    images.close()


def test_empty_confirmed_uses_whole_bin_and_rejects_stale_confirmation(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.start("move_marked")
    all_ids = list(controller.model.all_ids())
    controller.model.setFilter("first", "")

    # Act / Assert
    with pytest.raises(ValueError, match="confirm emptying again"):
        controller.empty_confirmed(all_ids[:1])
    assert controller.model.rowCount() == 1
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as purge_signal:
        controller.empty_confirmed(all_ids)
    result = purge_signal.args[0]
    assert isinstance(result, RecycleBinBatchResult)
    assert not result.failures
    assert set(result.entry_ids) == set(all_ids)
    assert controller.model.all_ids() == ()
    assert controller.report == "Completed: 2 item(s)."
    controller.detach()
    images.close()


def test_delete_selected_confirmed_purges_selected_binned_entries_and_skips_interrupted(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    for name in ("delete.jpg", "keep.jpg", "stuck.jpg"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.upsert_image(str(path), name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.start("move_marked")
    repository = RecycleBinRepository(images)
    ids = {Path(entry.original_path).name: entry.id for entry in repository.list_entries()}
    repository.transition(ids["stuck.jpg"], "binned", "restoring", destination=tmp_path / "back.jpg")
    controller.refresh()
    controller.model.set_selected_ids([ids["delete.jpg"], ids["stuck.jpg"]])
    controller.model.setFilter("stuck", "")

    # Act
    summary = controller.selected_purge_summary()
    with pytest.raises(ValueError, match="confirm deletion again"):
        controller.delete_selected_confirmed([ids["keep.jpg"]])
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as purge_signal:
        controller.delete_selected_confirmed(summary["entryIds"])  # type: ignore[arg-type]

    # Assert
    assert summary == {"entryIds": [ids["delete.jpg"]], "bytes": "5", "skipped": 1, "hidden": 1}
    result = purge_signal.args[0]
    assert isinstance(result, RecycleBinBatchResult)
    assert result.entry_ids == (ids["delete.jpg"],) and not result.failures
    assert set(controller.model.all_ids()) == {ids["keep.jpg"], ids["stuck.jpg"]}
    assert controller.model.selected_ids() == (ids["stuck.jpg"],)
    controller.detach()
    images.close()


def test_bin_controller_select_batch_clears_filter_and_previous_selection(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    paths = [tmp_path / "first.jpg", tmp_path / "second.jpg"]
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
        images.mark_image(str(path), True)
    controller = RecycleBinController(db_path)
    controller.attach(images, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as moved_signal:
        controller.start("move_marked")
    result = moved_signal.args[0]
    assert isinstance(result, RecycleBinBatchResult)
    controller.model.set_selected_ids([result.entry_ids[0]])
    controller.model.setFilter("unmatched", "")

    # Act
    controller.select_batch(result.batch_id, list(result.entry_ids))

    # Assert
    assert controller.model.rowCount() == 2
    assert set(controller.model.selected_ids()) == set(result.entry_ids)
    controller.detach()
    images.close()

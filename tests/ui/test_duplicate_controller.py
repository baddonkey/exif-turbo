from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from PySide6.QtCore import QObject
from pytestqt.qtbot import QtBot

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo.indexing.duplicate_apply import DuplicateApplyResult
from exif_turbo.indexing.recycle_bin_storage import RecycleBinStorage
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.view_models import duplicate_controller
from exif_turbo.ui.view_models.duplicate_controller import DuplicateController
from exif_turbo.utils.thumb_cache import thumb_cache_name_from_stamp


def test_duplicate_controller_scans_scope_and_applies_confirmed_review(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    paths: list[Path] = []
    roots: list[Path] = []
    for name in ("Originals", "Exports", "Archive"):
        root = tmp_path / name
        root.mkdir()
        folder = folders.add(str(root))
        path = root / "photo.jpg"
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=folder.id)
        roots.append(root)
        paths.append(path)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    cache_dir = tmp_path / "thumbs"
    cache_dir.mkdir()
    cached_target = cache_dir / thumb_cache_name_from_stamp(str(paths[1]), 0.0, 9)
    cached_target.write_bytes(b"cache")
    controller = DuplicateController(
        db_path, settings, is_other_busy=lambda: False, cache_dir=cache_dir,
    )
    controller.attach(images, folders, "")

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(roots[0]), str(roots[1])])
    assert controller.model.rowCount() == 1
    key = controller.model.data(controller.model.index(0), controller.model.GroupKeyRole)
    assert isinstance(key, str)
    controller.selectGroup(key)
    details = json.loads(controller.selectedGroupJson)
    assert {member["path"] for member in details["members"]} == {
        str(paths[0]), str(paths[1])
    }
    controller.setChoice(str(paths[0]), "keep")
    controller.setChoice(str(paths[1]), "bin")
    preview = controller.applyPreview()
    progress: list[tuple[str, int, int]] = []
    controller.progressChanged.connect(
        lambda: progress.append((controller.progressStage, controller.progress, controller.progressTotal))
    )
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as applied:
        controller.applyReviewed(preview)

    # Assert
    result = applied.args[0]
    assert isinstance(result, DuplicateApplyResult)
    assert not result.failures
    assert result.moved[0][1] == str(paths[1])
    assert ("Applying review", 0, 1) in progress
    assert ("Applying review", 1, 1) in progress
    assert paths[0].exists() and not paths[1].exists() and paths[2].exists()
    assert not cached_target.exists()
    assert len(RecycleBinRepository(images).list_entries()) == 1
    assert controller.model.data(controller.model.index(0), controller.model.StaleRole)
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_finishing_group_selects_next_group(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name, content in (("a1.jpg", b"first"), ("a2.jpg", b"first"),
                          ("b1.jpg", b"second"), ("b2.jpg", b"second")):
        path = tmp_path / name
        path.write_bytes(content)
        images.upsert_image(str(path), name, 0, len(content), {}, "", folder_id=folder.id)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([])
    keys = [
        controller.model.data(controller.model.index(row), controller.model.GroupKeyRole)
        for row in range(controller.model.rowCount())
    ]
    assert len(keys) == 2
    controller.selectGroup(keys[0])
    members = [member["path"] for member in json.loads(controller.selectedGroupJson)["members"]]

    # Act
    controller.setChoice(members[0], "keep")
    after_partial = json.loads(controller.selectedGroupJson)["key"]
    controller.setChoice(members[1], "bin")
    after_decided = json.loads(controller.selectedGroupJson)["key"]
    controller.skip()
    after_last_skip = json.loads(controller.selectedGroupJson)["key"]

    # Assert
    assert after_partial == keys[0]
    assert after_decided == keys[1]
    assert after_last_skip == keys[1]
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_invalid_scope_reports_error(tmp_path: Path, qtbot: QtBot) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")

    # Act
    with qtbot.waitSignal(controller.operationFailed, timeout=3000) as error:
        controller.startScan([str(tmp_path / "unknown")])

    # Assert
    assert "unknown folder" in error.args[0]
    assert not controller.busy
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_ai_disabled_scans_exact_and_reports_skipped_visual(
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
        images.upsert_image(str(path), name, 0, 9, {}, "", folder_id=folder.id)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options.update({"likely": False, "visual": True})
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])

    # Assert
    assert controller.model.rowCount() == 1
    assert "Visual matching was skipped" in controller.report
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_retries_interrupted_reviewed_removal(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    keeper, target = tmp_path / "keeper.jpg", tmp_path / "target.jpg"
    for path in (keeper, target):
        path.write_bytes(b"identical")
        images.upsert_image(str(path), path.name, 0, 9, {}, "", folder_id=folder.id)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])
    key = controller.model.data(controller.model.index(0), controller.model.GroupKeyRole)
    assert isinstance(key, str)
    controller.selectGroup(key)
    controller.setChoice(str(keeper), "keep")
    controller.setChoice(str(target), "bin")
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        target, batch_id="batch", source="duplicates", image_size=9, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=hashlib.sha256(b"identical").hexdigest(),
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    target.unlink()
    controller.detach()
    controller.attach(images, folders, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.loadLatest()
    assert controller.model.data(controller.model.index(0), controller.model.StaleRole)
    controller.selectGroup(key)
    assert json.loads(controller.retryableEntriesJson) == [{"id": entry.id, "path": str(target)}]

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as completed:
        controller.retryRemoval(entry.id)

    # Assert
    assert completed.args[0].moved == ((entry.id, str(target)),)
    assert keeper.exists() and not target.exists()
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_scan_progress_reports_steps_and_found_groups(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    for name, content in (("a1.jpg", b"first"), ("a2.jpg", b"first"),
                          ("b1.jpg", b"second"), ("b2.jpg", b"second")):
        path = tmp_path / name
        path.write_bytes(content)
        images.upsert_image(str(path), name, 0, len(content), {}, "", folder_id=folder.id)
    controller = DuplicateController(
        db_path, SettingsModel(tmp_path / "settings.json"), is_other_busy=lambda: False,
    )
    controller.attach(images, folders, "")
    seen: list[tuple[str, int, int, int]] = []
    controller.progressChanged.connect(lambda: seen.append((
        controller.progressStage, controller.progressStep, controller.progressSteps,
        controller.groupsFound,
    )))

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([])

    # Assert
    steps = {stage: (step, total) for stage, step, total, _found in seen}
    assert steps["prepare"] == (0, 2)
    assert steps["sizes"] == steps["exact"] == (1, 2)
    assert steps["likely"] == (2, 2)
    assert seen[-1][3] == 2
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_progress_estimates_remaining_time_after_warmup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    clock = [100.0]
    monkeypatch.setattr(duplicate_controller, "_monotonic", lambda: clock[0])
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)
    worker = QObject()
    controller._worker = worker  # type: ignore[assignment]
    monkeypatch.setattr(controller, "sender", lambda: worker)
    controller._on_progress("likely", 0, 100)
    clock[0] = 101.0
    controller._on_progress("likely", 10, 100)
    early = controller.remainingSeconds

    # Act
    clock[0] = 104.0
    controller._on_progress("likely", 40, 100)

    # Assert
    assert early == -1
    assert controller.remainingSeconds == 6
    controller._worker = None

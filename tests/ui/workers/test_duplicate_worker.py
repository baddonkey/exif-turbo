from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest
from pytestqt.qtbot import QtBot

from exif_turbo.data.duplicate_review_repository import SavedReviewGroup
from exif_turbo.data.ai_vec1_repository import AiVec1Repository
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.indexed_folder_repository import IndexedFolderRepository
from exif_turbo.indexing.duplicate_scan import DuplicateScanResult
from exif_turbo.models.ai_model_profile import DEFAULT_AI_MODEL_PROFILE
from exif_turbo.data.duplicate_review_repository import DuplicateReviewRepository
from exif_turbo.ui.workers import duplicate_worker
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.view_models.duplicate_controller import DuplicateController
from exif_turbo.ui.workers.duplicate_worker import DuplicateScanWorker, ProgressThrottle
from tests.conftest import seed_content_hashes


def test_scan_worker_visual_owns_prepared_backend_and_persists_neighbor_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot,
) -> None:
    # Arrange
    extension = os.environ.get("EXIF_TURBO_VEC1_EXTENSION")
    if not extension:
        pytest.skip("EXIF_TURBO_VEC1_EXTENSION is not configured")
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    folder = folders.add(str(tmp_path))
    paths = [tmp_path / f"{name}.jpg" for name in "ab"]
    for path in paths:
        path.write_bytes(path.stem.encode())
        images.upsert_image(str(path), path.name, 0, 1, {}, "", folder_id=folder.id)
        seed_content_hashes(images, [path])
    backend = AiVec1Repository(db_path, "", Path(extension))
    backend.load()
    vector = np.zeros(DEFAULT_AI_MODEL_PROFILE.dimension, dtype=np.float32)
    vector[0] = 1
    backend.add_images(np.stack([vector, vector]), [str(path) for path in paths])
    backend.close()
    monkeypatch.setattr(duplicate_worker, "bundled_vec1_extension", lambda: Path(extension))
    settings = SettingsModel(tmp_path / "settings.json")
    settings.setAiEnabled(True)
    options = json.loads(settings.duplicateSettingsJson)
    options.update(exact=False, likely=False, visual=True, nearestNeighbors=7)
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    results: list[DuplicateScanResult] = []
    errors: list[str] = []
    controller.operationCompleted.connect(results.append)
    controller.operationFailed.connect(errors.append)

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([])
        options["nearestNeighbors"] = 1
        settings.setDuplicateSettings(json.dumps(options))

    # Assert
    assert not errors and len(results) == 1
    assert len(results[0].groups) == 1
    metadata = DuplicateReviewRepository(images).scan_metadata(results[0].scan_id)
    assert metadata is not None and metadata["nearest_neighbors"] == 7
    assert json.loads(results[0].scope_key)["nearest_neighbors"] == 7
    controller.detach()
    images.close()
    folders.close()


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
        seed_content_hashes(images, [path])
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
        seed_content_hashes(images, [path])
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


def test_progress_throttle_drops_rapid_updates_but_keeps_stage_changes_and_completion() -> None:
    # Arrange
    clock = [0.0]
    emitted: list[tuple[str, int, int]] = []
    throttle = ProgressThrottle(lambda *args: emitted.append(args), interval=0.1, clock=lambda: clock[0])

    # Act
    throttle("sizes", 0, 3)
    throttle("sizes", 1, 3)
    clock[0] = 0.2
    throttle("sizes", 2, 3)
    throttle("sizes", 3, 3)
    throttle("exact", 0, 2)

    # Assert
    assert emitted == [("sizes", 0, 3), ("sizes", 2, 3), ("sizes", 3, 3), ("exact", 0, 2)]

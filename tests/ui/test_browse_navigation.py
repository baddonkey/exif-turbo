"""E2E tests for the "Browse →" / "← Search" cross-tab navigation feature.

Covers:
  * selectResultById — finds an image by integer id, selects it, returns proxy row
  * selectResultById with an unknown id — returns -1
  * Full flow: search results → enterBrowseTab + browseFolder →
    selectResultById locates and selects the correct image in Browse
  * Returning to Search after Browse navigation preserves the previously
    selected search result row

Run with:
    pytest tests/ui/test_browse_navigation.py -v
"""

from __future__ import annotations

import gc
import json
import math
import threading
from pathlib import Path
from typing import Generator
from unittest.mock import patch

import pytest
from PIL import Image
from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QMetaObject,
    QObject,
    QPointF,
    Qt,
    QUrl,
)
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem, QQuickWindow
from PySide6.QtTest import QTest
from pytestqt.qtbot import QtBot
from shiboken6 import isValid

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.ui.models.checked_filter_proxy_model import CheckedFilterProxyModel
from exif_turbo.ui.models.exif_list_model import ExifListModel
from exif_turbo.ui.models.folder_list_model import FolderListModel
from exif_turbo.ui.models.search_list_model import SearchListModel
from exif_turbo.ui.models.settings_model import SettingsModel
from exif_turbo.ui.providers.preview_image_provider import PreviewImageProvider
from exif_turbo.ui.providers.raw_image_provider import RawImageProvider
from exif_turbo.ui.view_models.app_controller import AppController
from exif_turbo.tagging.custom_tag_migration import CustomTagMigrationService
from tests.ui.conftest import _retire_controllers

# Unlock opens SQLCipher and loads the first page; slow Windows CI runners
# have exceeded 3 s here.
_UNLOCK_TIMEOUT_MS = 15000
_PAUSE_MS = 300
_QML_PATH = (
    Path(__file__).resolve().parents[2]
    / "src" / "exif_turbo" / "ui" / "qml" / "Main.qml"
)

# (subdir, filename, PIL format, camera make)
_IMAGES: list[tuple[str, str, str, str]] = [
    ("folder_a", "alpha.jpg", "JPEG", "Canon"),
    ("folder_a", "beta.jpg",  "JPEG", "Canon"),
    ("folder_a", "gamma.png", "PNG",  "Canon"),
    ("folder_b", "delta.jpg", "JPEG", "Nikon"),
    ("folder_b", "epsil.png", "PNG",  "Nikon"),
]


def _single_worker_settings(path: Path) -> SettingsModel:
    settings = SettingsModel(path)
    settings.setWorkerCount(1)
    return settings


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def controller_with_images(
    qtbot: QtBot,
    tmp_path: Path,
) -> Generator[tuple[AppController, SearchListModel, Path, Path], None, None]:
    """AppController backed by a SQLite DB with two folders of indexed images.

    Yields (controller, search_model, folder_a, folder_b).
    """
    folder_a = tmp_path / "folder_a"
    folder_b = tmp_path / "folder_b"
    folder_a.mkdir()
    folder_b.mkdir()

    repo = ImageIndexRepository(tmp_path / "test.db", key="")
    for subdir, fname, pil_fmt, make in _IMAGES:
        img_path = tmp_path / subdir / fname
        Image.new("RGB", (32, 32), color=(100, 150, 200)).save(
            str(img_path), format=pil_fmt
        )
        stat = img_path.stat()
        metadata = {"FileName": fname, "Make": make}
        repo.upsert_image(
            str(img_path), fname, stat.st_mtime, stat.st_size,
            metadata, f"{fname} {make}",
        )
    repo.commit()
    repo.mark_migration_completed(CustomTagMigrationService.MIGRATION_NAME)
    repo.close()

    search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings = _single_worker_settings(tmp_path / "settings.json")
    controller = AppController(
        tmp_path / "test.db", search_model, exif_model, folder_model, settings
    )

    with qtbot.waitSignal(controller.totalResultsChanged, timeout=_UNLOCK_TIMEOUT_MS):
        controller.unlock("")
    qtbot.wait(_PAUSE_MS)

    yield controller, search_model, folder_a, folder_b

    if isValid(controller):
        controller.close()
    qtbot.wait(100)


# ── selectResultById ──────────────────────────────────────────────────────────


class TestSelectResultById:
    def test_controller_retirement_before_worker_gc_destroys_on_gui_thread(
        self,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images
        owner_thread_id = threading.get_ident()
        destroyed_thread_ids: list[int] = []
        controller.destroyed.connect(
            lambda: destroyed_thread_ids.append(threading.get_ident()),
            Qt.ConnectionType.DirectConnection,
        )

        # Act
        _retire_controllers([controller])
        collector = threading.Thread(target=gc.collect)
        collector.start()
        collector.join(timeout=5)

        # Assert
        assert not collector.is_alive()
        assert not isValid(controller)
        assert destroyed_thread_ids == [owner_thread_id]

    def test_selectResultById_known_id_returns_proxy_row(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — all 5 images are loaded; pick any id from the model.
        controller, search_model, _, _ = controller_with_images
        target_source_row = 2
        target_id = search_model.get_image_id(target_source_row)
        assert target_id is not None

        # Act
        proxy_row = controller.selectResultById(target_id)

        # Assert — a valid (≥ 0) proxy row is returned
        assert proxy_row >= 0

    def test_selectResultById_unknown_id_returns_minus_one(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images

        # Act
        result = controller.selectResultById(-999)

        # Assert
        assert result == -1

    def test_selectResultById_selects_matching_image(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — pick the last image in the model (non-trivial row index).
        controller, search_model, _, _ = controller_with_images
        last_row = search_model.rowCount() - 1
        target_id = search_model.get_image_id(last_row)
        target_path = search_model.get_path(last_row)
        assert target_id is not None

        # Act
        controller.selectResultById(target_id)
        qtbot.wait(_PAUSE_MS)

        # Assert — the controller's selected source row matches the target.
        assert search_model.get_path(controller.currentResultRow) == target_path

    def test_selectResultById_proxy_row_matches_currentProxyResultRow(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, search_model, _, _ = controller_with_images
        target_id = search_model.get_image_id(1)
        assert target_id is not None

        # Act
        returned_proxy_row = controller.selectResultById(target_id)
        qtbot.wait(_PAUSE_MS)

        # Assert — returned value matches the property exposed to QML.
        assert returned_proxy_row == controller.currentProxyResultRow


# ── Full Browse navigation flow ───────────────────────────────────────────────


class TestBrowseNavigation:
    def test_ai_search_folder_filter_change_reruns_last_ai_search(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, folder_b = controller_with_images
        controller.setAiSearchMode(True)

        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_initial_results(worker: object) -> None:
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_initial_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
        qtbot.wait(_PAUSE_MS)
        assert controller._last_ai_query == "boat"  # type: ignore[attr-defined]

        # Act
        seen_queries: list[str] = []
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_filtered_results(worker: object) -> None:
                seen_queries.append(worker._query_text)  # type: ignore[attr-defined]
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_filtered_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.setSearchFolderFilter(str(folder_b))
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert seen_queries == ["boat"]

    def test_ai_search_uses_current_search_folder_filter(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, folder_b = controller_with_images
        controller.setAiSearchMode(True)
        controller.setSearchFolderFilter(str(folder_b))
        seen_path_filters: list[list[str] | None] = []

        # Act
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                seen_path_filters.append(worker._path_filter)  # type: ignore[attr-defined]
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert seen_path_filters == [[str(folder_b)]]

    def test_ai_search_uses_current_ext_and_date_filters(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images
        controller.setAiSearchMode(True)
        controller.setExtFilter("jpg")
        controller.setDateFilter(1704067200, 1735603199)
        seen_ext_filters: list[str] = []
        seen_date_from: list[int | None] = []
        seen_date_to: list[int | None] = []

        # Act
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                seen_ext_filters.append(worker._ext_filter)  # type: ignore[attr-defined]
                seen_date_from.append(worker._date_from)  # type: ignore[attr-defined]
                seen_date_to.append(worker._date_to)  # type: ignore[attr-defined]
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert seen_ext_filters == ["jpg"]
        assert seen_date_from == [1704067200]
        assert seen_date_to == [1735603199]

    def test_setExtFilter_in_ai_mode_reruns_last_ai_query(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images
        controller.setAiSearchMode(True)

        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_initial_results(worker: object) -> None:
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_initial_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
        qtbot.wait(_PAUSE_MS)

        # Act
        seen_queries: list[str] = []
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_filtered_results(worker: object) -> None:
                seen_queries.append(worker._query_text)  # type: ignore[attr-defined]
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_filtered_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.setExtFilter("png")
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert seen_queries == ["boat"]

    def test_setDateFilter_in_ai_mode_reruns_last_ai_query(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images
        controller.setAiSearchMode(True)

        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_initial_results(worker: object) -> None:
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_initial_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
        qtbot.wait(_PAUSE_MS)

        # Act
        seen_queries: list[str] = []
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_filtered_results(worker: object) -> None:
                seen_queries.append(worker._query_text)  # type: ignore[attr-defined]
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_filtered_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.setDateFilter(1704067200, 1735603199)
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert seen_queries == ["boat"]

    def test_setExtFilter_after_empty_ai_search_reruns_ai_query(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images
        controller.setAiSearchMode(True)

        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_initial_results(worker: object) -> None:
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_initial_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("", "normal")
        qtbot.wait(_PAUSE_MS)

        # Act
        seen_queries: list[str] = []
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_filtered_results(worker: object) -> None:
                seen_queries.append(worker._query_text)  # type: ignore[attr-defined]
                worker.results_ready.emit([], 0, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_filtered_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.setExtFilter("png")
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert seen_queries == [""]

    def test_ai_search_updates_format_and_year_facets_from_ai_subset(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, folder_a, _ = controller_with_images
        assert controller._repo is not None  # type: ignore[attr-defined]
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1640995200, "alpha.jpg"),  # 2022
        )
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1704067200, "gamma.png"),  # 2024
        )
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1672531200, "delta.jpg"),  # 2023 (excluded from emitted AI subset)
        )
        controller._repo.commit()  # type: ignore[attr-defined]
        controller.setAiSearchMode(True)

        fake_rows = [
            (1, str(folder_a / "alpha.jpg"), "alpha.jpg", "{}", 123, 1.0),
            (2, str(folder_a / "gamma.png"), "gamma.png", "{}", 123, 1.0),
        ]

        # Act
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                worker.results_ready.emit(fake_rows, 2, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
            qtbot.wait(_PAUSE_MS)

        # Assert
        formats = json.loads(controller.availableFormats)
        years = json.loads(controller.yearCounts)
        by_format = {item["ext"]: item["count"] for item in formats}
        by_year = {item["year"]: item["count"] for item in years}
        assert by_format == {"jpg": 1, "png": 1}
        assert by_year == {2022: 1, 2024: 1}

    def test_empty_ai_query_keeps_format_and_year_facets_broad_after_ext_filter(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, folder_a, _ = controller_with_images
        assert controller._repo is not None  # type: ignore[attr-defined]
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1640995200, "alpha.jpg"),  # 2022
        )
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1672531200, "delta.jpg"),  # 2023
        )
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1704067200, "gamma.png"),  # 2024
        )
        controller._repo.commit()  # type: ignore[attr-defined]
        controller.setAiSearchMode(True)

        fake_rows = [
            (1, str(folder_a / "alpha.jpg"), "alpha.jpg", "{}", 123, 1.0),
        ]

        # Act
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                worker.results_ready.emit(fake_rows, 1, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("", "normal")
            qtbot.wait(_PAUSE_MS)

            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.setExtFilter("jpg")
            qtbot.wait(_PAUSE_MS)

        # Assert
        formats = json.loads(controller.availableFormats)
        years = json.loads(controller.yearCounts)
        by_format = {item["ext"]: item["count"] for item in formats}
        by_year = {item["year"]: item["count"] for item in years}
        assert "png" in by_format
        assert by_year == {2022: 1, 2023: 1, 2024: 1}

    def test_empty_ai_query_timeline_selection_scopes_format_facets(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, folder_a, folder_b = controller_with_images
        assert controller._repo is not None  # type: ignore[attr-defined]
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1640995200, "alpha.jpg"),  # 2022, jpg
        )
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1704067200, "gamma.png"),  # 2024, png
        )
        controller._repo.conn.execute(  # type: ignore[attr-defined]
            "UPDATE images SET captured_at = ? WHERE filename = ?",
            (1704067200, "delta.jpg"),  # 2024, jpg
        )
        controller._repo.commit()  # type: ignore[attr-defined]
        controller.setAiSearchMode(True)

        fake_rows = [
            (1, str(folder_a / "alpha.jpg"), "alpha.jpg", "{}", 123, 1.0),
            (2, str(folder_a / "gamma.png"), "gamma.png", "{}", 123, 1.0),
            (3, str(folder_b / "delta.jpg"), "delta.jpg", "{}", 123, 1.0),
        ]

        # Act
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                worker.results_ready.emit(fake_rows, 3, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("", "normal")
            qtbot.wait(_PAUSE_MS)

            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.setDateFilter(1704067200, 1735689599)  # 2024 only
            qtbot.wait(_PAUSE_MS)

        # Assert
        formats = json.loads(controller.availableFormats)
        by_format = {item["ext"]: item["count"] for item in formats}
        assert by_format == {"jpg": 1, "png": 1}

    def test_ai_search_completion_clears_busy_state_and_worker(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, _ = controller_with_images
        controller.setAiSearchMode(True)

        fake_rows = [
            (1, "C:/images/alpha.jpg", "alpha.jpg", "{}", 123, 1.0),
        ]

        # Act
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                worker.results_ready.emit(fake_rows, 1, [], worker._serial)  # type: ignore[attr-defined]
            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("boat", "normal")
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isSearching is False
        assert controller._ai_search_worker is None  # type: ignore[attr-defined]

    def test_enter_browse_tab_from_ai_mode_suspends_ai_until_return(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, search_model, _, folder_b = controller_with_images
        controller.setAiSearchMode(True)
        controller._ai_result_cache = list(search_model._rows)  # type: ignore[attr-defined]
        controller.selectResult(1)
        qtbot.wait(_PAUSE_MS)

        # Act
        controller.enterBrowseTab("boats")
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isAiSearchMode is False

        # Act
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isAiSearchMode is False

        # Act
        controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isAiSearchMode is True

    def test_browseFolder_does_not_enable_blocking_search_state(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, _, _, folder_b = controller_with_images
        controller.enterBrowseTab("")

        # Act
        controller.browseFolder(str(folder_b))

        # Assert
        assert controller.isSearching is False

    def test_browseFolder_with_target_id_enables_busy_search_state(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, search_model, folder_a, _ = controller_with_images
        target_id = search_model.get_image_id(0)
        assert target_id is not None
        controller.enterBrowseTab("")

        # Act
        controller.browseFolder(str(folder_a), target_id)

        # Assert
        assert controller.isSearching is True

    def test_selectResultById_after_browseFolder_selects_image_in_browse(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — simulate the "Browse →" button: save the id of a
        # folder_b image from Search results, enter Browse, load that folder.
        controller, search_model, _, folder_b = controller_with_images
        target_path = str(folder_b / "delta.jpg")
        # Find the id in the current Search results (all images are loaded).
        target_id: int | None = None
        for i in range(search_model.rowCount()):
            if search_model.get_path(i) == target_path:
                target_id = search_model.get_image_id(i)
                break
        assert target_id is not None

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)

        # Act — QML would call this once browseImageList.countChanged fires.
        proxy_row = controller.selectResultById(target_id)
        qtbot.wait(_PAUSE_MS)

        # Assert — the image is found and selected.
        assert proxy_row >= 0
        assert search_model_path(controller) == target_path

    def test_browse_jump_selection_from_loaded_results_is_not_overwritten(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — mimic QML's loadedResultsChanged handler selecting the
        # target image during a Browse jump.
        controller, search_model, _, folder_b = controller_with_images
        target_path = str(folder_b / "epsil.png")
        target_id: int | None = None
        for i in range(search_model.rowCount()):
            if search_model.get_path(i) == target_path:
                target_id = search_model.get_image_id(i)
                break
        assert target_id is not None

        def _apply_pending_jump() -> None:
            controller.selectResultById(target_id)

        controller.loadedResultsChanged.connect(_apply_pending_jump)

        # Act
        controller.enterBrowseTab("")
        controller._pending_browse_jump_id = target_id  # type: ignore[attr-defined]
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b), target_id)
        qtbot.wait(_PAUSE_MS)

        controller.loadedResultsChanged.disconnect(_apply_pending_jump)

        # Assert — the pending jump selection should survive the search finish.
        assert search_model_path(controller) == target_path

    def test_selectResultById_image_not_in_current_browse_folder_returns_minus_one(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — browse folder_b, but look for a folder_a image id.
        controller, search_model, folder_a, folder_b = controller_with_images
        alpha_path = str(folder_a / "alpha.jpg")
        alpha_id: int | None = None
        for i in range(search_model.rowCount()):
            if search_model.get_path(i) == alpha_path:
                alpha_id = search_model.get_image_id(i)
                break
        assert alpha_id is not None

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)

        # Act
        result = controller.selectResultById(alpha_id)

        # Assert — image is not in the Browse results, so -1 is returned.
        assert result == -1

    def test_leave_browse_tab_after_navigation_restores_search_selection(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — select a non-zero row on the Search tab so the test can
        # distinguish "correctly restored" from "coincidentally row 0".
        controller, search_model, _, folder_b = controller_with_images
        controller.selectResult(2)
        qtbot.wait(_PAUSE_MS)
        search_row_before = controller.currentResultRow
        search_path_before = search_model.get_path(search_row_before)
        assert search_path_before is not None, "expected a valid path at row 2"

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)
        # Select a different image while in Browse — delta.jpg is typically row 0.
        delta_path = str(folder_b / "delta.jpg")
        delta_id: int | None = None
        for i in range(search_model.rowCount()):
            if search_model.get_path(i) == delta_path:
                delta_id = search_model.get_image_id(i)
                break
        assert delta_id is not None
        controller.selectResultById(delta_id)
        qtbot.wait(_PAUSE_MS)

        # Act — return to Search tab.
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        # Assert — the search results are restored and the originally selected
        # non-zero row is still reflected in currentResultRow.
        assert controller.totalResults == len(_IMAGES)
        assert controller.currentResultRow == search_row_before
        assert search_model.get_path(controller.currentResultRow) == search_path_before

    def test_leave_browse_tab_restores_correct_image_after_index_insert(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange — select a non-zero row and record its image id.
        controller, search_model, folder_a, folder_b = controller_with_images
        controller.selectResult(2)
        qtbot.wait(_PAUSE_MS)
        selected_id = search_model.get_image_id(controller.currentResultRow)
        selected_path = search_model.get_path(controller.currentResultRow)
        assert selected_id is not None

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)

        # Simulate the indexer inserting a new image that sorts before the
        # selected one, which would shift the saved row number by 1.
        new_img = folder_a / "aardvark.jpg"
        Image.new("RGB", (32, 32)).save(str(new_img), format="JPEG")
        stat = new_img.stat()
        repo = controller._repo  # type: ignore[attr-defined]
        repo.upsert_image(str(new_img), "aardvark.jpg", stat.st_mtime, stat.st_size, {}, "")
        repo.commit()

        # Act — return to Search tab; the row number is now stale.
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        # Assert — the correct image (by id) is selected, not the shifted row.
        assert search_model.get_path(controller.currentResultRow) == selected_path

    def test_leave_browse_tab_currentProxyResultRow_correct_when_loadedResultsChanged_fires(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        """currentProxyResultRow must already reflect the restored image at the
        moment loadedResultsChanged is emitted, not after a deferred call.

        Regression: selectResultById was previously called *after* the emit,
        so QML's onLoadedResultsChanged captured a stale proxy row into
        Qt.callLater and scrolled to the wrong image.  The fix moves
        selection to before the emit.
        """
        # Arrange — select row 2 (non-zero) so the test can distinguish
        # "correctly restored" from "coincidentally row 0".
        controller, search_model, _, folder_b = controller_with_images
        controller.selectResult(2)
        qtbot.wait(_PAUSE_MS)
        expected_proxy_row = controller.currentProxyResultRow
        expected_path = search_model.get_path(controller.currentResultRow)
        assert expected_path is not None
        assert expected_proxy_row > 0, "need a non-zero proxy row for this test to be meaningful"

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)

        # Connect a listener BEFORE triggering the restore so we can capture
        # currentProxyResultRow synchronously inside the signal handler.
        captured_proxy_row: list[int] = []

        def _on_loaded() -> None:
            captured_proxy_row.append(controller.currentProxyResultRow)

        controller.loadedResultsChanged.connect(_on_loaded)

        # Act — return to Search tab.
        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=3000):
            controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        controller.loadedResultsChanged.disconnect(_on_loaded)

        # Assert — the proxy row was already correct when the signal fired
        # (not deferred), and the correct image is selected afterwards.
        assert len(captured_proxy_row) > 0, "loadedResultsChanged was never emitted"
        assert captured_proxy_row[-1] == expected_proxy_row
        assert search_model.get_path(controller.currentResultRow) == expected_path

    def test_leave_browse_tab_with_restore_emits_searchRestoreReady(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, search_model, _, folder_b = controller_with_images
        controller.selectResult(2)
        qtbot.wait(_PAUSE_MS)
        expected_path = search_model.get_path(controller.currentResultRow)
        assert expected_path is not None

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)

        # Act
        with qtbot.waitSignal(controller.searchRestoreReady, timeout=3000):
            controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert search_model.get_path(controller.currentResultRow) == expected_path

    def test_leave_browse_tab_when_origin_missing_keeps_nonzero_row(
        self,
        qtbot: QtBot,
        controller_with_images: tuple[AppController, SearchListModel, Path, Path],
    ) -> None:
        # Arrange
        controller, search_model, _, folder_b = controller_with_images
        controller.selectResult(2)
        qtbot.wait(_PAUSE_MS)
        removed_path = search_model.get_path(controller.currentResultRow)
        assert removed_path is not None

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=3000):
            controller.browseFolder(str(folder_b))
        qtbot.wait(_PAUSE_MS)
        controller.selectResult(1)
        qtbot.wait(_PAUSE_MS)
        assert controller.currentResultRow == 1

        repo = controller._repo
        assert repo is not None
        repo.conn.execute("DELETE FROM images_fts WHERE path = ?", (removed_path,))
        repo.conn.execute("DELETE FROM images WHERE path = ?", (removed_path,))
        repo.commit()

        # Act
        with qtbot.waitSignal(controller.searchRestoreReady, timeout=3000):
            controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.totalResults == len(_IMAGES) - 1
        assert controller.currentResultRow == 1

    def test_leave_browse_tab_ai_mode_with_deep_origin_restores_selected_image(
        self,
        qtbot: QtBot,
        tmp_path: Path,
    ) -> None:
        # Arrange
        folder = tmp_path / "ai_restore_folder"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "ai_restore.db", key="")
        for i in range(130):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (12, 12)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()
        fake_rows = repo.search_images("", 200, 0, sort_by="filename")
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        controller = AppController(
            tmp_path / "ai_restore.db",
            search_model,
            ExifListModel(),
            FolderListModel(),
            _single_worker_settings(tmp_path / "ai-restore-settings.json"),
        )

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        controller.setAiSearchMode(True)
        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                worker.results_ready.emit(fake_rows, len(fake_rows), [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("needle", "normal")
        qtbot.wait(_PAUSE_MS)

        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            controller.loadMore()
        qtbot.wait(_PAUSE_MS)

        controller.selectResult(75)
        qtbot.wait(_PAUSE_MS)
        target_path = search_model.get_path(controller.currentResultRow)
        assert target_path is not None

        controller.enterBrowseTab("needle")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.browseFolder(str(folder))
        qtbot.wait(_PAUSE_MS)

        # Act
        with qtbot.waitSignal(controller.searchRestoreReady, timeout=5000):
            controller.leaveBrowseTab()
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isAiSearchMode is True
        assert search_model.rowCount() >= 76
        assert search_model.get_path(controller.currentResultRow) == target_path

        controller.close()
        qtbot.wait(100)

    def test_browseFolder_with_target_id_loads_target_page_immediately(
        self,
        qtbot: QtBot,
        tmp_path: Path,
    ) -> None:
        """browseFolder(folder, target_id) should load the slice containing the
        target image directly instead of paging from row 0.
        """
        from exif_turbo.ui.models.exif_list_model import ExifListModel
        from exif_turbo.ui.models.folder_list_model import FolderListModel
        from exif_turbo.ui.models.settings_model import SettingsModel

        folder = tmp_path / "large_folder"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "large.db", key="")
        # Index 55 images so the last one is on page 2 (page size = 50).
        for i in range(55):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()

        # The last image by filename sort order will be on page 2.
        target_fname = "img_0054.jpg"
        target_path = str(folder / target_fname)
        repo_r = ImageIndexRepository(tmp_path / "large.db", key="")
        rows = repo_r.search_images("", 200, 0, sort_by="filename")
        target_id = next(r[0] for r in rows if r[2] == target_fname)
        repo_r.close()
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        settings = _single_worker_settings(tmp_path / "settings.json")
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large.db", search_model,
            ExifListModel(), FolderListModel(),
            settings,
        )
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        controller.selectResult(10)
        qtbot.wait(_PAUSE_MS)
        assert controller.currentResultRow == 10

        controller.enterBrowseTab("")
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.browseFolder(str(folder), target_id)
        qtbot.wait(_PAUSE_MS)

        # Act
        proxy_row = controller.selectResultById(target_id)

        # Assert — the initial Browse slice already contains the target.  The
        # folder is loaded from the very start through the target slice (no
        # centred window), so the first row is img_0000 and the target is
        # immediately selectable.
        assert proxy_row >= 0
        assert search_model.get_path(controller.currentResultRow) == target_path
        assert search_model.get_path(0) == str(folder / "img_0000.jpg")

        controller.close()
        qtbot.wait(100)

    def test_browseFolder_with_target_id_loads_from_start_no_prepend_needed(
        self,
        qtbot: QtBot,
        tmp_path: Path,
    ) -> None:
        # Arrange
        folder = tmp_path / "large_folder_prev"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "large_prev.db", key="")
        for i in range(55):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()

        target_fname = "img_0054.jpg"
        target_path = str(folder / target_fname)
        rows = repo.search_images("", 200, 0, sort_by="filename")
        target_id = next(r[0] for r in rows if r[2] == target_fname)
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        settings = _single_worker_settings(tmp_path / "settings.json")
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large_prev.db", search_model,
            ExifListModel(), FolderListModel(),
            settings,
        )
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        controller.enterBrowseTab("")

        # Act — jump to the last image in the folder.
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.browseFolder(str(folder), target_id)
        qtbot.wait(_PAUSE_MS)

        # Assert — the folder is loaded from the very start through the target, so
        # the first image is already present (no hidden earlier rows) and the
        # target is reachable.  Because every earlier row is already loaded, no
        # front-prepend is ever required on scroll-up — this is what prevents the
        # macOS dark-area/scrollbar-desync jump a centred window would have caused.
        assert search_model.get_path(0) == str(folder / "img_0000.jpg")
        assert controller.selectResultById(target_id) >= 0
        assert search_model.get_path(controller.currentResultRow) == target_path
        assert search_model.rowCount() == 55

        controller.close()
        qtbot.wait(100)


# ── Helpers ───────────────────────────────────────────────────────────────────


def search_model_path(controller: AppController) -> str | None:
    """Return the file path of the currently selected result."""
    from exif_turbo.ui.models.search_list_model import SearchListModel
    model: SearchListModel = controller._search_model  # type: ignore[attr-defined]
    return model.get_path(controller.currentResultRow)


def activate_search_result_browse_action(results_list: QQuickItem) -> None:
    """Activate the Browse pill handler without relying on desktop input delivery."""

    def find_browse_area(item: QQuickItem) -> QQuickItem | None:
        if item.objectName() == "browseNavArea":
            return item
        for child in item.childItems():
            found = find_browse_area(child)
            if found is not None:
                return found
        return None

    browse_area = find_browse_area(results_list)
    assert browse_area is not None
    assert QMetaObject.invokeMethod(
        browse_area, "navigateToBrowse", Qt.ConnectionType.DirectConnection
    )


def wait_for_browse_jump(
    qtbot: QtBot, root: QObject, browse_list: QQuickItem,
) -> None:
    def assert_scroll_completed() -> None:
        state = {
            "pendingTarget": root.property("_pendingBrowseTargetId"),
            "pendingScroll": root.property("_pendingBrowseScrollRow"),
            "totalResults": root.property("_totalResults"),
            "prefetchInFlight": root.property("_browsePrefetchInFlight"),
            **{
                name: browse_list.property(name)
                for name in (
                    "count", "currentIndex", "contentY", "originY",
                    "contentHeight", "height", "visible",
                )
            },
        }
        if state["pendingScroll"] != -1 or float(state["contentY"]) <= 0.0:
            raise AssertionError(json.dumps(state, sort_keys=True))

    qtbot.waitUntil(assert_scroll_completed, timeout=5000)


@pytest.fixture
def browse_navigation_window(
    qtbot: QtBot,
    controller_with_images: tuple[AppController, SearchListModel, Path, Path],
) -> Generator[tuple[AppController, SearchListModel, QQmlApplicationEngine, object], None, None]:
    """Full QML window wired to the existing browse-navigation controller."""
    controller, search_model, _, _ = controller_with_images
    exif_model = ExifListModel()
    folder_model = FolderListModel()
    settings = _single_worker_settings(
        search_model.cache_dir.parent / "qml-settings.json"
    )
    filter_proxy = CheckedFilterProxyModel()
    filter_proxy.setSourceModel(search_model)
    controller.set_filter_proxy(filter_proxy)

    engine = QQmlApplicationEngine()
    engine.addImageProvider("preview", PreviewImageProvider())
    engine.addImageProvider("raw", RawImageProvider())
    ctx = engine.rootContext()
    ctx.setContextProperty("controller", controller)
    ctx.setContextProperty("searchModel", search_model)
    ctx.setContextProperty("filteredSearchModel", filter_proxy)
    ctx.setContextProperty("exifModel", exif_model)
    ctx.setContextProperty("folderListModel", folder_model)
    ctx.setContextProperty("settingsModel", settings)
    ctx.setContextProperty("thirdPartyLicensesHtml", "")
    ctx.setContextProperty("userManualUrl", "")
    engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

    qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
    root = engine.rootObjects()[0]

    yield controller, search_model, engine, root

    controller.close()
    root.close()
    with qtbot.waitSignal(engine.destroyed, timeout=5_000):
        engine.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class TestBrowseNavigationQml:
    @pytest.mark.parametrize("tab_index", [0, 1])
    @pytest.mark.parametrize("panel", [None, "taggingDrawer", "copyTaggingDrawer"])
    def test_arrow_navigation_updates_selection_preview_metadata_and_tagging(
        self,
        qtbot: QtBot,
        browse_navigation_window: tuple[AppController, SearchListModel, QQmlApplicationEngine, object],
        tab_index: int,
        panel: str | None,
    ) -> None:
        # Arrange
        controller, model, engine, root = browse_navigation_window
        assert isinstance(root, QQuickWindow)
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        assert tab_bar is not None
        if tab_index == 1:
            with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
                tab_bar.setProperty("currentIndex", 1)
                controller.browseFolder(str(Path(model.get_path(0)).parent))
        controller.setTaggingEnabled(True)
        paths = [model.get_path(row) for row in (0, 1)]
        assert all(paths)
        for row in (0, 1):
            controller.selectResult(row)
            controller.updateSelectedDescriptionDraft(f"Caption {row}")
            assert controller.saveSelectedDescription("replace")
        controller.selectResult(0)
        drawer = root.findChild(QObject, panel or "taggingDrawer")
        image_list = root.findChild(QQuickItem, "browseImageList" if tab_index else "resultsList")
        assert drawer is not None and image_list is not None
        root.show()
        qtbot.waitExposed(root)
        if panel:
            QMetaObject.invokeMethod(drawer, "openTaggingPanel", Qt.ConnectionType.DirectConnection)
            qtbot.waitUntil(lambda: bool(drawer.property("opened")), timeout=3000)
        root.requestActivate()
        image_list.forceActiveFocus()
        qtbot.waitUntil(lambda: image_list.hasActiveFocus(), timeout=3000)
        qtbot.waitUntil(lambda: bool(controller.selectedImageSource), timeout=3000)

        # Act / Assert
        for key, row in ((Qt.Key.Key_Down, 1), (Qt.Key.Key_Up, 0)):
            previous_preview = controller.selectedImageSource
            QTest.keyClick(root, key)
            assert int(image_list.property("currentIndex")) == row
            assert controller.currentResultRow == row
            assert controller._pending_preview_path == paths[row]
            assert json.loads(controller._details_plain_text) == json.loads(model.get_metadata_json(row))
            assert controller.selectedImageDescription == f"Caption {row}"
            editor = drawer.findChild(QQuickItem, "descriptionDraftEditor")
            assert editor is not None and editor.property("text") == f"Caption {row}"
            assert drawer.property("opened") == bool(panel)
            qtbot.waitUntil(
                lambda: bool(controller.selectedImageSource)
                    and controller.selectedImageSource != previous_preview,
                timeout=3000,
            )

        if panel:
            editor = drawer.findChild(QQuickItem, "descriptionDraftEditor")
            assert editor is not None
            editor.forceActiveFocus()
            QTest.keyClick(root, Qt.Key.Key_Down)
            assert controller.currentResultRow == 0
            assert int(image_list.property("currentIndex")) == 0
            assert controller.selectedImageDescription == "Caption 0"

    @pytest.mark.parametrize("cancelable", [True, False])
    def test_busy_overlay_changing_paths_preserves_panel_geometry(
        self,
        qtbot: QtBot,
        browse_navigation_window: tuple[AppController, SearchListModel, QQmlApplicationEngine, object],
        cancelable: bool,
    ) -> None:
        controller, _, _, root = browse_navigation_window
        assert isinstance(root, QQuickWindow)
        pane = root.findChild(QQuickItem, "bulkProgressPane")
        detail = root.findChild(QQuickItem, "bulkProgressDetail")
        assert pane is not None
        assert detail is not None
        controller._is_busy = True
        controller.isBusyChanged.emit()
        controller._on_maint_cancelable(cancelable)
        assert pane.isVisible()
        assert not detail.isVisible()
        paths = [
            "a.jpg",
            "/run/media/stefan/bigtank/bigtank-part-01/"
            "wmc-tank-01-part-01/unlabeled2017(1)/unlabeled2017/000000000691.jpg",
            "/images/" + "long_filename_" * 40 + ".jpg",
            "b.jpg",
        ]
        geometries: list[tuple[float, float, float, float]] = []

        for done, path in enumerate(paths, start=1):
            controller._on_maint_progress(done, 162624, path)
            qtbot.waitUntil(lambda: detail.property("text") == path)
            for item in pane.findChildren(QQuickItem):
                item.ensurePolished()
            pane.ensurePolished()
            assert detail.property("text") == path
            assert detail.isVisible()
            assert detail.height() == pytest.approx(54.0)
            assert detail.property("paintedHeight") <= detail.height()
            if len(path) > 256:
                assert detail.property("truncated") is True
            geometries.append((pane.width(), pane.height(), pane.x(), pane.y()))

        for geometry in geometries[1:]:
            assert geometry == pytest.approx(geometries[0], abs=0.1)

    def test_search_to_browse_scrolls_selected_folder_into_view(
        self,
        qtbot: QtBot,
        browse_navigation_window: tuple[AppController, SearchListModel, QQmlApplicationEngine, object],
    ) -> None:
        # Arrange — load a long folder tree, leave it scrolled at the top, and
        # select a folder that is initially below the visible viewport.
        controller, _, _, root = browse_navigation_window
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        tree = root.findChild(QQuickItem, "browseTreeList")
        assert tab_bar is not None
        assert tree is not None

        folder_tree = [
            {"path": f"/folder_{index}", "name": f"folder_{index}", "depth": 0, "count": 1}
            for index in range(80)
        ]
        controller._folder_tree = json.dumps(folder_tree)  # type: ignore[attr-defined]
        controller._folder_tree_dirty = False  # type: ignore[attr-defined]
        controller.folderTreeChanged.emit()
        tab_bar.setProperty("currentIndex", 1)
        qtbot.wait(100)
        tree.setProperty("contentY", 0.0)
        target_path = "/folder_75"

        # Act — this is the same folder-selection signal emitted by
        # controller.browseFolder() during Search -> Browse navigation.
        controller._folder_filter = target_path  # type: ignore[attr-defined]
        controller.folderFilterChanged.emit()
        qtbot.wait(100)

        # Assert — the selected folder is brought into the visible tree.
        assert float(tree.property("contentY")) > 0.0

    def test_entering_browse_tab_does_not_start_blocking_folder_reload(
        self,
        qtbot: QtBot,
        browse_navigation_window: tuple[AppController, SearchListModel, QQmlApplicationEngine, object],
    ) -> None:
        # Arrange
        controller, _, _, root = browse_navigation_window
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        assert tab_bar is not None
        assert controller.isSearching is False

        # Act
        tab_bar.setProperty("currentIndex", 1)
        qtbot.wait(100)

        # Assert
        assert controller.isSearching is False

    def test_browse_jump_loading_state_hides_browse_content_until_jump_completes(
        self,
        qtbot: QtBot,
        browse_navigation_window: tuple[AppController, SearchListModel, QQmlApplicationEngine, object],
    ) -> None:
        # Arrange
        _, _, _, root = browse_navigation_window
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        busy_overlay = root.findChild(QQuickItem, "searchBusyOverlay")
        browse_content = root.findChild(QQuickItem, "browseContentSplit")
        assert tab_bar is not None
        assert busy_overlay is not None
        assert browse_content is not None

        tab_bar.setProperty("currentIndex", 1)
        qtbot.wait(50)

        # Act
        root.setProperty("_pendingBrowseTargetId", 123)
        qtbot.wait(10)

        # Assert
        assert bool(root.property("_browseJumpLoading")) is True
        assert bool(busy_overlay.property("visible")) is True
        assert float(browse_content.property("opacity")) == 0.0

        # Act
        root.setProperty("_pendingBrowseTargetId", -1)
        root.setProperty("_pendingBrowseScrollRow", 7)
        qtbot.wait(10)

        # Assert
        assert bool(root.property("_browseJumpLoading")) is True
        assert float(browse_content.property("opacity")) == 0.0

        # Act
        root.setProperty("_pendingBrowseScrollRow", -1)
        qtbot.wait(10)

        # Assert
        assert bool(root.property("_browseJumpLoading")) is False
        assert bool(busy_overlay.property("visible")) is False
        assert float(browse_content.property("opacity")) == 1.0

    def test_browse_jump_pending_target_retries_until_image_available(
        self,
        qtbot: QtBot,
        browse_navigation_window: tuple[AppController, SearchListModel, QQmlApplicationEngine, object],
    ) -> None:
        # Arrange
        controller, search_model, _, root = browse_navigation_window
        target_id = search_model.get_image_id(0)
        target_path = search_model.get_path(0)
        assert target_id is not None
        assert target_path is not None

        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        assert tab_bar is not None
        tab_bar.setProperty("currentIndex", 1)
        qtbot.wait(50)

        saved_rows = list(search_model._rows)  # type: ignore[attr-defined]
        search_model.set_rows([])
        root.setProperty("_pendingBrowseTargetId", target_id)

        # Act
        controller.loadedResultsChanged.emit()
        qtbot.wait(50)

        # Assert
        assert root.property("_pendingBrowseTargetId") == target_id

        # Arrange
        search_model.set_rows(saved_rows)

        # Act
        controller.loadedResultsChanged.emit()
        qtbot.wait(100)

        # Assert
        assert root.property("_pendingBrowseTargetId") == -1
        assert search_model.get_path(controller.currentResultRow) == target_path

    @pytest.mark.parametrize("qml_engine", [False, True], indirect=True)
    def test_browse_jump_scrolls_large_folder_to_target_row(
        self,
        qtbot: QtBot,
        tmp_path: Path,
        qml_engine: QQmlApplicationEngine,
    ) -> None:
        # Arrange
        folder = tmp_path / "large_folder"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "large_qml.db", key="")
        for i in range(55):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()
        rows = repo.search_images("", 200, 0, sort_by="filename")
        target_fname = "img_0054.jpg"
        target_row = next(r for r in rows if r[2] == target_fname)
        target_id = target_row[0]
        target_path = target_row[1]
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        exif_model = ExifListModel()
        folder_model = FolderListModel()
        settings = _single_worker_settings(tmp_path / "qml-settings.json")
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large_qml.db",
            search_model,
            exif_model,
            folder_model,
            settings,
        )
        filter_proxy = CheckedFilterProxyModel()
        filter_proxy.setSourceModel(search_model)
        controller.set_filter_proxy(filter_proxy)

        engine = qml_engine
        engine.addImageProvider("preview", PreviewImageProvider())
        engine.addImageProvider("raw", RawImageProvider())
        ctx = engine.rootContext()
        ctx.setContextProperty("controller", controller)
        ctx.setContextProperty("searchModel", search_model)
        ctx.setContextProperty("filteredSearchModel", filter_proxy)
        ctx.setContextProperty("exifModel", exif_model)
        ctx.setContextProperty("folderListModel", folder_model)
        ctx.setContextProperty("settingsModel", settings)
        ctx.setContextProperty("thirdPartyLicensesHtml", "")
        ctx.setContextProperty("userManualUrl", "")
        engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

        qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
        root = engine.rootObjects()[0]
        qml_window: QQuickWindow = root  # type: ignore[assignment]
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        browse_list = root.findChild(QQuickItem, "browseImageList")
        assert tab_bar is not None
        assert browse_list is not None

        qml_window.setVisible(True)
        try:
            qtbot.waitExposed(qml_window, timeout=3000)
        except Exception:
            qtbot.wait(100)

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        root.setProperty("_pendingBrowseTargetId", target_id)

        # Act
        tab_bar.setProperty("currentIndex", 1)
        controller.browseFolder(str(folder), target_id)
        qtbot.waitUntil(lambda: root.property("_pendingBrowseTargetId") == -1, timeout=5000)
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert search_model.get_path(controller.currentResultRow) == target_path
        assert browse_list.property("currentIndex") == controller.currentProxyResultRow
        assert controller.currentProxyResultRow > 0

    @pytest.mark.parametrize("qml_engine", [False, True], indirect=True)
    def test_browse_button_click_large_folder_opens_target_slice(
        self,
        qtbot: QtBot,
        tmp_path: Path,
        qml_engine: QQmlApplicationEngine,
    ) -> None:
        # Arrange
        folder = tmp_path / "large_folder_search"
        folder.mkdir()

        target_fname = "img_0054.jpg"
        target_path = str(folder / target_fname)
        repo = ImageIndexRepository(tmp_path / "large_qml_search.db", key="")
        # 130 images so that loading from the start through the target
        # (offset 54 + one screen) still leaves a forward slice unloaded.
        for i in range(130):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            text = fname
            if fname == target_fname:
                text = f"{fname} needle"
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, text)
        repo.commit()
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        exif_model = ExifListModel()
        folder_model = FolderListModel()
        settings = _single_worker_settings(tmp_path / "qml-search-settings.json")
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large_qml_search.db",
            search_model,
            exif_model,
            folder_model,
            settings,
        )
        filter_proxy = CheckedFilterProxyModel()
        filter_proxy.setSourceModel(search_model)
        controller.set_filter_proxy(filter_proxy)

        engine = qml_engine
        engine.addImageProvider("preview", PreviewImageProvider())
        engine.addImageProvider("raw", RawImageProvider())
        ctx = engine.rootContext()
        ctx.setContextProperty("controller", controller)
        ctx.setContextProperty("searchModel", search_model)
        ctx.setContextProperty("filteredSearchModel", filter_proxy)
        ctx.setContextProperty("exifModel", exif_model)
        ctx.setContextProperty("folderListModel", folder_model)
        ctx.setContextProperty("settingsModel", settings)
        ctx.setContextProperty("thirdPartyLicensesHtml", "")
        ctx.setContextProperty("userManualUrl", "")
        engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

        qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
        root = engine.rootObjects()[0]
        qml_window: QQuickWindow = root  # type: ignore[assignment]
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        results_list = root.findChild(QQuickItem, "resultsList")
        browse_list = root.findChild(QQuickItem, "browseImageList")
        assert tab_bar is not None
        assert results_list is not None
        assert browse_list is not None

        qml_window.setVisible(True)
        try:
            qtbot.waitExposed(qml_window, timeout=3000)
        except Exception:
            qtbot.wait(100)

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        # Act
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.search("needle")
        qtbot.wait(_PAUSE_MS)
        assert search_model.rowCount() == 1

        activate_search_result_browse_action(results_list)
        qtbot.waitUntil(lambda: tab_bar.property("currentIndex") == 1, timeout=5000)
        qtbot.waitUntil(lambda: root.property("_pendingBrowseTargetId") == -1, timeout=5000)
        wait_for_browse_jump(qtbot, root, browse_list)

        # Assert
        assert controller.totalResults == 130
        assert search_model.get_path(controller.currentResultRow) == target_path
        assert browse_list.property("currentIndex") == controller.currentProxyResultRow
        assert float(browse_list.property("contentY")) > 0.0
        assert search_model.rowCount() < controller.totalResults

    @pytest.mark.parametrize("qml_engine", [False, True], indirect=True)
    def test_ai_browse_button_click_large_folder_opens_target_slice(
        self,
        qtbot: QtBot,
        tmp_path: Path,
        qml_engine: QQmlApplicationEngine,
    ) -> None:
        # Arrange
        folder = tmp_path / "large_folder_ai"
        folder.mkdir()

        target_fname = "img_0054.jpg"
        repo = ImageIndexRepository(tmp_path / "large_qml_ai.db", key="")
        # 130 images so the Browse jump (load-from-start through the target)
        # still leaves a forward slice unloaded.
        for i in range(130):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, fname)
        repo.commit()
        rows = repo.search_images("", 200, 0, sort_by="filename")
        target_row = next(row for row in rows if row[2] == target_fname)
        target_path = target_row[1]
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        exif_model = ExifListModel()
        folder_model = FolderListModel()
        settings = _single_worker_settings(tmp_path / "qml-ai-settings.json")
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large_qml_ai.db",
            search_model,
            exif_model,
            folder_model,
            settings,
        )
        filter_proxy = CheckedFilterProxyModel()
        filter_proxy.setSourceModel(search_model)
        controller.set_filter_proxy(filter_proxy)

        engine = qml_engine
        engine.addImageProvider("preview", PreviewImageProvider())
        engine.addImageProvider("raw", RawImageProvider())
        ctx = engine.rootContext()
        ctx.setContextProperty("controller", controller)
        ctx.setContextProperty("searchModel", search_model)
        ctx.setContextProperty("filteredSearchModel", filter_proxy)
        ctx.setContextProperty("exifModel", exif_model)
        ctx.setContextProperty("folderListModel", folder_model)
        ctx.setContextProperty("settingsModel", settings)
        ctx.setContextProperty("thirdPartyLicensesHtml", "")
        ctx.setContextProperty("userManualUrl", "")
        engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

        qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
        root = engine.rootObjects()[0]
        qml_window: QQuickWindow = root  # type: ignore[assignment]
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        results_list = root.findChild(QQuickItem, "resultsList")
        browse_list = root.findChild(QQuickItem, "browseImageList")
        assert tab_bar is not None
        assert results_list is not None
        assert browse_list is not None

        qml_window.setVisible(True)
        try:
            qtbot.waitExposed(qml_window, timeout=3000)
        except Exception:
            qtbot.wait(100)

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        root.setProperty("_aiSearchMode", True)
        controller.setAiSearchMode(True)

        with patch("exif_turbo.ui.view_models.app_controller.AiSearchWorker.run", autospec=True) as mocked_run:
            def _emit_results(worker: object) -> None:
                worker.results_ready.emit([target_row], 1, [], worker._serial)  # type: ignore[attr-defined]

            mocked_run.side_effect = _emit_results

            # Act
            with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
                controller.aiSearch("needle", "normal")
            qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isAiSearchMode is True
        assert search_model.rowCount() == 1
        assert search_model.get_path(controller.currentResultRow) == target_path

        # Act
        activate_search_result_browse_action(results_list)
        qtbot.waitUntil(lambda: tab_bar.property("currentIndex") == 1, timeout=5000)
        qtbot.waitUntil(lambda: root.property("_pendingBrowseTargetId") == -1, timeout=5000)
        wait_for_browse_jump(qtbot, root, browse_list)

        # Assert
        assert controller.isAiSearchMode is False
        assert controller.totalResults == 130
        assert search_model.get_path(controller.currentResultRow) == target_path
        assert browse_list.property("currentIndex") == controller.currentProxyResultRow
        assert float(browse_list.property("contentY")) > 0.0
        assert search_model.rowCount() < controller.totalResults

        # Act
        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            tab_bar.setProperty("currentIndex", 0)
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert controller.isAiSearchMode is True
        assert search_model.rowCount() == 1
        assert search_model.get_path(controller.currentResultRow) == target_path

    def test_browse_jump_into_middle_loads_from_start_so_scroll_up_needs_no_prepend(
        self,
        qtbot: QtBot,
        tmp_path: Path,
    ) -> None:
        # Arrange — 91-image folder, jump to img_0073 (offset 73).  browseFolder
        # loads the folder from the START through the target (offset 0,
        # page_size = target + one screen), so every earlier image is already in
        # the model and _loaded_offset stays 0.  This is the fix for the macOS
        # "scroll up one notch -> dark area + scrollbar desync" bug: a centred
        # window would hide the earlier rows and force a front-prepend on
        # scroll-up, whose large compensating contentY jump macOS renders dark.
        # We verify the guarantee at the controller level (order-independent and
        # robust) rather than via a real exposed window, whose headless layout is
        # too flaky to assert exact contentY against.
        folder = tmp_path / "mid_jump_folder"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "mid_jump.db", key="")
        for i in range(91):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()
        rows = repo.search_images("", 200, 0, sort_by="filename")
        target_id = next(r for r in rows if r[2] == "img_0073.jpg")[0]
        first_path = next(r for r in rows if r[2] == "img_0000.jpg")[1]
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        settings = _single_worker_settings(tmp_path / "mid-jump-settings.json")
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "mid_jump.db",
            search_model,
            ExifListModel(),
            FolderListModel(),
            settings,
        )
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        controller.enterBrowseTab("")

        # Act — jump into the middle of the folder.
        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.browseFolder(str(folder), target_id)
        qtbot.wait(_PAUSE_MS)

        # Assert — the whole folder is loaded from the very start, so the first
        # image is already at row 0 with nothing hidden ahead of the target and
        # the target is immediately reachable.
        assert search_model.get_path(0) == first_path
        assert controller.selectResultById(target_id) >= 0
        assert search_model.rowCount() == controller.totalResults

        # The whole folder is already loaded from row 0, so scrolling back up to
        # the top never needs to fetch earlier rows: no front-prepend, no
        # row-count change — exactly what prevents the macOS dark-area /
        # scrollbar-desync jump a centred window would have caused on scroll-up.
        assert search_model.rowCount() == controller.totalResults
        assert search_model.get_path(0) == first_path

        controller.close()
        qtbot.wait(100)

    def test_browse_downward_scroll_prefetches_next_page_before_bottom_reached(
        self,
        qtbot: QtBot,
        tmp_path: Path,
        qml_engine: QQmlApplicationEngine,
    ) -> None:
        # Arrange
        folder = tmp_path / "large_folder_downprefetch"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "large_qml_downprefetch.db", key="")
        for i in range(180):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        exif_model = ExifListModel()
        folder_model = FolderListModel()
        settings = _single_worker_settings(
            tmp_path / "qml-downprefetch-settings.json"
        )
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large_qml_downprefetch.db",
            search_model,
            exif_model,
            folder_model,
            settings,
        )
        filter_proxy = CheckedFilterProxyModel()
        filter_proxy.setSourceModel(search_model)
        controller.set_filter_proxy(filter_proxy)

        engine = qml_engine
        engine.addImageProvider("preview", PreviewImageProvider())
        engine.addImageProvider("raw", RawImageProvider())
        ctx = engine.rootContext()
        ctx.setContextProperty("controller", controller)
        ctx.setContextProperty("searchModel", search_model)
        ctx.setContextProperty("filteredSearchModel", filter_proxy)
        ctx.setContextProperty("exifModel", exif_model)
        ctx.setContextProperty("folderListModel", folder_model)
        ctx.setContextProperty("settingsModel", settings)
        ctx.setContextProperty("thirdPartyLicensesHtml", "")
        ctx.setContextProperty("userManualUrl", "")
        engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

        qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
        root = engine.rootObjects()[0]
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        browse_list = root.findChild(QQuickItem, "browseImageList")
        assert tab_bar is not None
        assert browse_list is not None

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            tab_bar.setProperty("currentIndex", 1)
            controller.browseFolder(str(folder))
        qtbot.wait(_PAUSE_MS)

        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            controller.loadMore()
        qtbot.wait(_PAUSE_MS)

        initial_count = search_model.rowCount()
        assert initial_count == 100
        assert float(browse_list.property("contentY")) == 0.0

        row_height = int(root.property("_browseRowHeight"))
        visible_rows = max(
            1,
            math.ceil(float(browse_list.property("height")) / row_height),
        )
        before_prefetch_row = max(0, 49 - visible_rows)
        prefetch_row = max(0, 50 - visible_rows)

        # Act
        browse_list.setProperty("contentY", float(before_prefetch_row * row_height))
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert search_model.rowCount() == initial_count

        # Act
        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            browse_list.setProperty("contentY", float(prefetch_row * row_height))
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert search_model.rowCount() == initial_count + 50
        assert float(browse_list.property("contentY")) > 0.0

    def test_browse_down_arrow_prefetches_next_page_before_loaded_end(
        self,
        qtbot: QtBot,
        tmp_path: Path,
        qml_engine: QQmlApplicationEngine,
    ) -> None:
        # Arrange
        folder = tmp_path / "large_folder_downkeyprefetch"
        folder.mkdir()

        repo = ImageIndexRepository(tmp_path / "large_qml_downkeyprefetch.db", key="")
        for i in range(180):
            fname = f"img_{i:04d}.jpg"
            img_path = folder / fname
            Image.new("RGB", (8, 8)).save(str(img_path), format="JPEG")
            stat = img_path.stat()
            repo.upsert_image(str(img_path), fname, stat.st_mtime, stat.st_size, {}, "")
        repo.commit()
        repo.close()

        search_model = SearchListModel(cache_dir=tmp_path / "thumbs")
        exif_model = ExifListModel()
        folder_model = FolderListModel()
        settings = _single_worker_settings(
            tmp_path / "qml-downkeyprefetch-settings.json"
        )
        settings.setSortBy("filename_asc")
        controller = AppController(
            tmp_path / "large_qml_downkeyprefetch.db",
            search_model,
            exif_model,
            folder_model,
            settings,
        )
        filter_proxy = CheckedFilterProxyModel()
        filter_proxy.setSourceModel(search_model)
        controller.set_filter_proxy(filter_proxy)

        engine = qml_engine
        engine.addImageProvider("preview", PreviewImageProvider())
        engine.addImageProvider("raw", RawImageProvider())
        ctx = engine.rootContext()
        ctx.setContextProperty("controller", controller)
        ctx.setContextProperty("searchModel", search_model)
        ctx.setContextProperty("filteredSearchModel", filter_proxy)
        ctx.setContextProperty("exifModel", exif_model)
        ctx.setContextProperty("folderListModel", folder_model)
        ctx.setContextProperty("settingsModel", settings)
        ctx.setContextProperty("thirdPartyLicensesHtml", "")
        ctx.setContextProperty("userManualUrl", "")
        engine.load(QUrl.fromLocalFile(str(_QML_PATH)))

        qtbot.waitUntil(lambda: bool(engine.rootObjects()), timeout=5000)
        root = engine.rootObjects()[0]
        qml_window: QQuickWindow = root  # type: ignore[assignment]
        tab_bar = root.findChild(QQuickItem, "mainTabBar")
        browse_list = root.findChild(QQuickItem, "browseImageList")
        assert tab_bar is not None
        assert browse_list is not None

        qml_window.setVisible(True)
        try:
            qtbot.waitExposed(qml_window, timeout=3000)
        except Exception:
            qtbot.wait(100)

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            controller.unlock("")
        qtbot.wait(_PAUSE_MS)

        with qtbot.waitSignal(controller.totalResultsChanged, timeout=5000):
            tab_bar.setProperty("currentIndex", 1)
            controller.browseFolder(str(folder))
        qtbot.wait(_PAUSE_MS)

        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            controller.loadMore()
        qtbot.wait(_PAUSE_MS)

        initial_count = search_model.rowCount()
        assert initial_count == 100

        row_height = int(root.property("_browseRowHeight"))
        visible_rows = max(
            1,
            math.ceil(float(browse_list.property("height")) / row_height),
        )
        controller.selectResult(48)
        browse_list.setProperty("contentY", float(max(0, 49 - visible_rows) * row_height))
        qml_window.requestActivate()
        browse_list.setProperty("focus", True)
        browse_list.forceActiveFocus()
        # Keyboard delivery only works once the list actually holds active focus;
        # in the headless platform that can take a beat to settle.
        try:
            qtbot.waitUntil(
                lambda: bool(browse_list.property("activeFocus")), timeout=2000
            )
        except Exception:
            qtbot.wait(_PAUSE_MS)
        qtbot.wait(_PAUSE_MS)

        # Act
        with qtbot.waitSignal(controller.loadedResultsChanged, timeout=5000):
            QTest.keyClick(qml_window, Qt.Key.Key_Down)
        qtbot.wait(_PAUSE_MS)

        # Assert
        assert search_model.rowCount() == initial_count + 50
        assert controller.currentResultRow == 49

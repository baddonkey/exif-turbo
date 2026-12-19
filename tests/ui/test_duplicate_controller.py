from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, QUrl
from pytestqt.qtbot import QtBot

from donkeylens.data.duplicate_review_repository import (
    DuplicateReviewRepository, ReviewFile, SavedReviewGroup,
)
from donkeylens.data.image_index_repository import ImageIndexRepository
from donkeylens.data.indexed_folder_repository import IndexedFolderRepository
from donkeylens.data.recycle_bin_repository import RecycleBinRepository
from donkeylens.indexing.duplicate_apply import DuplicateApplyFailure, DuplicateApplyResult
from donkeylens.indexing.duplicate_scan import DuplicateScanResult
from donkeylens.indexing.exact_duplicates import ScanIssue
from donkeylens.indexing.recycle_bin_storage import RecycleBinStorage
from donkeylens.models.duplicate_evidence import RepresentativeAudit, VisualPairEvidence
from donkeylens.ui.models.settings_model import SettingsModel
from donkeylens.ui.view_models import duplicate_controller
from donkeylens.ui.view_models.duplicate_controller import DuplicateController
from donkeylens.ui.workers.duplicate_worker import DuplicateApplyWorker, DuplicateScanWorker
from donkeylens.utils.thumb_cache import thumb_cache_name_from_stamp
from tests.conftest import seed_content_hashes


def test_duplicate_controller_apply_removes_successes_preserves_partial_failure_and_retries_without_scan(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    groups: list[SavedReviewGroup] = []
    for number, count in enumerate((2, 3, 2)):
        members = []
        for index in range(count):
            path = tmp_path / f"{number}-{index}.jpg"
            content = str(number).encode()
            path.write_bytes(content)
            images.upsert_image(str(path), path.name, 0, len(content), {}, "")
            seed_content_hashes(images, [path])
            members.append(ReviewFile(str(path), hashlib.sha256(content).hexdigest(), None))
        review = reviews.get_or_create("exact", members, members[0].path)
        groups.append(SavedReviewGroup(review, tuple(members)))
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    for group in groups[:2]:
        controller.selectGroup(group.review.key)
        for member in group.members[1:]:
            controller.setChoice(member.path, "bin")
    pending_key = groups[2].review.key
    controller.selectGroup(pending_key)
    resets: list[bool] = []
    removed: list[int] = []
    controller.model.modelReset.connect(lambda: resets.append(True))
    controller.model.rowsRemoved.connect(lambda _parent, first, _last: removed.append(first))
    failed_path = Path(groups[1].members[2].path)
    original_unlink = Path.unlink
    blocked = True

    def unlink(path: Path, missing_ok: bool = False) -> None:
        if blocked and path == failed_path:
            raise PermissionError("Test file is locked")
        original_unlink(path, missing_ok=missing_ok)

    def unexpected_scan(_worker: DuplicateScanWorker) -> None:
        pytest.fail("Applying a review must not start another scan")

    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(DuplicateScanWorker, "start", unexpected_scan)

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as applied:
        controller.applyReviewed(controller.applyPreview())

    # Assert
    result = applied.args[0]
    assert isinstance(result, DuplicateApplyResult)
    assert len(result.moved) == 2 and len(result.failures) == 1
    assert not resets and removed == [0]
    assert controller.model.rowCount() == controller.model.totalCount == 2
    assert json.loads(controller.selectedGroupJson)["key"] == pending_key
    assert controller.model.get_group(groups[1].review.key).stale
    assert controller.model.get_group(pending_key) == groups[2]
    assert controller.model.rowOf(groups[0].review.key) == -1
    assert not Path(groups[1].members[1].path).exists() and failed_path.exists()

    # Act
    controller.selectGroup(groups[1].review.key)
    retry = json.loads(controller.retryableEntriesJson)
    assert len(retry) == 1 and retry[0]["path"] == str(failed_path)
    blocked = False
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as retried:
        controller.retryRemoval(retry[0]["id"])

    # Assert
    assert not retried.args[0].failures and not failed_path.exists()
    assert not resets and removed == [0, 0]
    assert controller.model.rowCount() == controller.model.totalCount == 1
    assert controller.model.all_groups() == (groups[2],)
    assert json.loads(controller.selectedGroupJson)["key"] == pending_key
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_kept_reference_resolves_chain_with_individual_choices(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    members = []
    for name in "abc":
        path = tmp_path / f"{name}.jpg"
        content = name.encode()
        path.write_bytes(content)
        images.upsert_image(str(path), path.name, 0, len(content), {}, "")
        seed_content_hashes(images, [path])
        members.append(ReviewFile(str(path), hashlib.sha256(content).hexdigest(), None))
    ab = reviews.get_or_create("visual", members[:2], members[0].path)
    bc = reviews.get_or_create("likely", members[1:], members[1].path)
    reviews.set_choice(ab.key, members[0].path, "keep")
    reviews.set_choice(ab.key, members[1].path, "bin")
    reviews.set_choice(bc.key, members[1].path, "keep")
    reviews.set_choice(bc.key, members[2].path, "bin")
    scan_id = reviews.start_scan("family-test")
    for group in (ab, bc):
        reviews.add_scan_group(scan_id, group.key)
    reviews.save_visual_pair(
        scan_id, ab.key, VisualPairEvidence(1, 2, 0.02, "crop", "full", "test-profile", 7),
    )
    reviews.save_scan_metadata(scan_id, {
        "algorithm": "vec1-ann-v1", "nearest_neighbors": 5, "minimum_similarity": 0.90,
        "nprobe": 0.08, "saturated_images": 2,
    })
    reviews.save_cluster(
        scan_id, ab.key, members[0].path, [ab.key, bc.key],
        [member.path for member in members],
    )
    reviews.save_representative_audit(
        scan_id, ab.key, RepresentativeAudit(members[2].path, 0.3, "fail"),
    )
    reviews.finish_scan(scan_id, "canceled")
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.loadLatest()
    assert "Approximate AI scan" not in controller.report
    assert "candidate budget" not in controller.report

    # Act
    controller.selectFamily(ab.key)
    initial = json.loads(controller.selectedFamilyJson)
    initial_pair = json.loads(controller.selectedGroupJson)
    assert json.loads(controller.applyPreview()) == []
    controller.setChoice(members[1].path, "bin")
    next_comparison = json.loads(controller.selectedGroupJson)
    controller.setChoice(members[2].path, "bin")
    selected_after_review = json.loads(controller.selectedGroupJson)["key"]
    preview_json = controller.applyPreview()
    preview = json.loads(preview_json)
    controller.selectComparedFile(members[2].path)
    last_comparison = json.loads(controller.selectedGroupJson)
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.loadLatest()
    restored = json.loads(controller.selectedFamilyJson)
    controller.model.setFilter("", True)
    hidden_preview = json.loads(controller.applyPreview())
    hidden_rows = controller.model.rowCount()
    controller.model.setFilter("", False)
    controller.selectFamily(ab.key)
    controller.setChoice(members[2].path, "keep")
    kept_extra_preview = json.loads(controller.applyPreview())
    controller.pinReference(members[2].path)
    controller.setChoice(members[0].path, "bin")
    changed_preview = json.loads(controller.applyPreview())
    errors: list[str] = []
    controller.operationFailed.connect(errors.append)
    controller.applyReviewed(preview_json)
    assert errors and not controller.busy
    assert all(Path(member.path).exists() for member in members)
    controller.pinReference(members[0].path)
    controller.setChoice(members[2].path, "bin")
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000) as applied:
        controller.applyReviewed(controller.applyPreview())

    # Assert
    assert controller.model.familyCount == controller.model.rowCount() == 0
    assert initial["fileCount"] == 3 and initial["pendingCount"] == 2
    assert initial_pair["evidence"]["profile"] == "test-profile"
    assert initial_pair["scanMetadata"]["nearest_neighbors"] == 5
    assert next_comparison["reference"] == members[0].path
    assert next_comparison["compared"] == members[2].path
    assert next_comparison["evidence"] is None
    assert selected_after_review == ab.key
    assert {item["path"] for item in preview} == {member.path for member in members[1:]}
    assert len({item["group"] for item in preview}) == 1
    assert all(item["keepers"] == [members[0].path] for item in preview)
    assert last_comparison["reference"] == members[0].path
    assert [item["choice"] for item in last_comparison["members"]] == ["keep", "bin"]
    assert reviews.get(ab.key).choices == {members[0].path: "keep", members[1].path: "bin"}
    assert reviews.get(bc.key).choices == {members[1].path: "keep", members[2].path: "bin"}
    assert restored["key"] == initial["key"]
    assert restored["reference"] == members[0].path and restored["queuedCount"] == 2
    assert restored["pendingCount"] == 0
    assert hidden_rows == 0 and hidden_preview == preview
    assert {item["path"] for item in changed_preview} == {member.path for member in members[:2]}
    assert len(kept_extra_preview) == 1 and kept_extra_preview[0]["path"] == members[1].path
    assert kept_extra_preview[0]["keepers"] == [members[0].path, members[2].path]
    assert controller.model.all_groups() == ()
    assert json.loads(controller.selectedGroupJson) == {}
    assert not applied.args[0].failures
    assert Path(members[0].path).exists()
    assert all(not Path(member.path).exists() for member in members[1:])
    assert len(RecycleBinRepository(images).list_entries()) == 2
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_large_group_pages_files_and_saves_individual_choices(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    folders = IndexedFolderRepository(tmp_path / "index.db", key="")
    reviews = DuplicateReviewRepository(images)
    members = []
    for number in range(105):
        image_path = tmp_path / f"{number:03}.jpg"
        image_path.write_bytes(str(number).encode())
        path = str(image_path)
        images.upsert_image(path, Path(path).name, 0, 1, {}, "")
        members.append(ReviewFile(path, hashlib.sha256(image_path.read_bytes()).hexdigest(), None))
    groups = []
    for member in members[1:]:
        pair = [members[0], member]
        review = reviews.get_or_create("visual", pair, members[0].path)
        groups.append(SavedReviewGroup(review, tuple(pair)))
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)

    # Act
    controller.selectFamily(groups[0].review.key)
    first = json.loads(controller.selectedFamilyJson)
    controller.keepAll()
    controller.selectComparedFile(members[-1].path)
    controller.setChoice(members[-1].path, "bin")
    unpaged_preview = json.loads(controller.applyPreview())
    assert len(json.loads(controller.selectedFamilyJson)["files"]) == 100
    controller.loadMoreFamilyFiles()
    expanded = json.loads(controller.selectedFamilyJson)
    controller.selectGroup(groups[-1].review.key)
    last = json.loads(controller.selectedGroupJson)

    # Assert
    assert first["fileCount"] == 105
    assert len(first["files"]) == 100 and first["filesMore"]
    assert len(expanded["files"]) == 105 and not expanded["filesMore"]
    assert last["key"] == groups[-1].review.key
    assert controller.model.rowOf(last["key"]) == 0
    assert [item["path"] for item in unpaged_preview] == [members[-1].path]
    assert last["reference"] == members[0].path and last["compared"] == members[-1].path
    controller.resetReview()
    assert json.loads(controller.applyPreview()) == []
    assert json.loads(controller.selectedFamilyJson)["pendingCount"] == 104
    controller.detach()
    folders.close()
    images.close()


@pytest.mark.parametrize(
    ("action", "status"),
    [("keepAll", "kept_all"), ("skip", "skipped"), ("resetReview", "pending")],
)
def test_duplicate_controller_family_withdrawn_plan_stays_withdrawn_after_reopen(
    tmp_path: Path, action: str, status: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    members = []
    for name in "abc":
        path = tmp_path / f"{name}.jpg"
        path.write_bytes(name.encode())
        images.upsert_image(str(path), path.name, 0, 1, {}, "")
        seed_content_hashes(images, [path])
        members.append(ReviewFile(str(path), hashlib.sha256(name.encode()).hexdigest(), None))
    groups = [
        SavedReviewGroup(reviews.get_or_create("visual", pair, pair[0].path), tuple(pair))
        for pair in (members[:2], members[1:])
    ]
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    controller.selectFamily(groups[0].review.key)
    controller.setChoice(members[1].path, "bin")
    controller.setChoice(members[2].path, "bin")
    assert len(json.loads(controller.applyPreview())) == 2

    # Act
    getattr(controller, action)()
    assert json.loads(controller.applyPreview()) == []
    controller.detach()
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    controller.selectFamily(groups[0].review.key)

    # Assert
    assert json.loads(controller.applyPreview()) == []
    family = json.loads(controller.selectedFamilyJson)
    assert json.loads(controller.selectedGroupJson)["status"] == status and family["queuedCount"] == 0
    assert all(member["choice"] != "bin" for member in json.loads(controller.selectedGroupJson)["members"])
    assert all(Path(member.path).exists() for member in members)
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_switching_groups_keeps_each_reference(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    members = []
    for name in "abcd":
        path = tmp_path / f"{name}.jpg"
        path.write_bytes(name.encode())
        images.upsert_image(str(path), path.name, 0, 1, {}, "")
        seed_content_hashes(images, [path])
        members.append(ReviewFile(str(path), hashlib.sha256(name.encode()).hexdigest(), None))
    groups = [
        SavedReviewGroup(reviews.get_or_create("visual", pair, pair[0].path), tuple(pair))
        for pair in (members[:2], members[2:])
    ]
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    errors: list[str] = []
    controller.operationFailed.connect(errors.append)
    controller.selectFamily(groups[0].review.key)
    controller.setChoice(members[1].path, "bin")

    # Act / Assert
    controller.selectFamily(groups[1].review.key)
    assert json.loads(controller.selectedGroupJson)["reference"] == members[2].path
    controller.setChoice(members[2].path, "bin")
    assert errors and "reference" in errors[-1].lower()
    controller.setChoice(members[3].path, "bin")
    assert {item["path"] for item in json.loads(controller.applyPreview())} == {
        members[1].path, members[3].path,
    }
    controller.detach()
    folders.close()
    images.close()


@pytest.mark.parametrize("action", ["keepAll", "skip"])
def test_duplicate_controller_regrouping_does_not_restore_superseded_pair_removals(
    tmp_path: Path, qtbot: QtBot, action: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    members = []
    for name in "abc":
        path = tmp_path / f"{name}.jpg"
        path.write_bytes(name.encode())
        images.upsert_image(str(path), path.name, 0, 1, {}, "")
        seed_content_hashes(images, [path])
        members.append(ReviewFile(str(path), hashlib.sha256(name.encode()).hexdigest(), None))
    groups = []
    for pair in (members[:2], members[1:]):
        review = reviews.get_or_create("visual", pair, pair[0].path)
        reviews.set_choice(review.key, pair[0].path, "keep")
        review = reviews.set_choice(review.key, pair[1].path, "bin")
        groups.append(SavedReviewGroup(review, tuple(pair)))
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    controller.model.set_groups(groups)
    controller.selectFamily(groups[0].review.key)
    getattr(controller, action)()
    scan_id = reviews.start_scan("smaller-family")
    reviews.add_scan_group(scan_id, groups[0].review.key)
    reviews.finish_scan(scan_id, "completed")

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.loadLatest()
    controller.selectFamily(groups[0].review.key)

    # Assert
    assert json.loads(controller.applyPreview()) == []
    family = json.loads(controller.selectedFamilyJson)
    assert family["fileCount"] == 2 and family["pendingCount"] == 1
    details = json.loads(controller.selectedGroupJson)
    assert details["status"] == "pending"
    assert [member["choice"] for member in details["members"]] == ["keep", "undecided"]
    controller.pinReference(members[1].path)
    controller.setChoice(members[0].path, "bin")
    preview = json.loads(controller.applyPreview())
    assert len(preview) == 1 and preview[0]["path"] == members[0].path
    assert preview[0]["keepers"] == [members[1].path]
    assert all(Path(member.path).exists() for member in members)
    controller.detach()
    folders.close()
    images.close()


@pytest.mark.parametrize("retention_days", [0, 7])
def test_duplicate_controller_scans_scope_and_applies_confirmed_review(
    tmp_path: Path, qtbot: QtBot, retention_days: int,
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
        seed_content_hashes(images, [path])
        roots.append(root)
        paths.append(path)
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options["likely"] = False
    settings.setDuplicateSettings(json.dumps(options))
    settings.setRecycleBinRetentionDays(retention_days)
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
    controller.pinReference(str(paths[0]))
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
    entries = RecycleBinRepository(images).list_entries()
    assert len(entries) == 1
    if retention_days:
        assert entries[0].expires_at is not None
        assert (
            datetime.fromisoformat(entries[0].expires_at) - datetime.fromisoformat(entries[0].removed_at)
        ) == timedelta(days=retention_days)
    else:
        assert entries[0].expires_at is None
    assert controller.model.rowCount() == controller.model.totalCount == 0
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
        seed_content_hashes(images, [path])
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


def test_duplicate_controller_invalid_scope_saves_and_opens_error_report(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    opened: list[QUrl] = []

    def open_url(url: QUrl) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(duplicate_controller.QDesktopServices, "openUrl", open_url)

    # Act
    with qtbot.waitSignal(controller.operationFailed, timeout=3000) as error:
        controller.startScan([str(tmp_path / "unknown")])
    report_url = QUrl(controller.errorReportUrl)
    report_path = Path(report_url.toLocalFile())
    controller.openErrorReport()

    # Assert
    assert "unknown folder" in error.args[0]
    assert error.args[0] in report_path.read_text(encoding="utf-8")
    assert report_path.suffix == ".txt" and report_url.isLocalFile()
    assert opened == [report_url]
    assert not controller.report and not controller.errorReportError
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
        seed_content_hashes(images, [path])
    settings = SettingsModel(tmp_path / "settings.json")
    options = json.loads(settings.duplicateSettingsJson)
    options.update({"likely": False, "visual": True})
    settings.setAiEnabled(False)
    settings.setDuplicateSettings(json.dumps(options))
    controller = DuplicateController(db_path, settings, is_other_busy=lambda: False)
    controller.attach(images, folders, "")

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([str(tmp_path)])

    # Assert
    assert controller.model.rowCount() == 1
    report = Path(QUrl(controller.errorReportUrl).toLocalFile()).read_text(encoding="utf-8")
    assert "Visual matching was skipped" in report
    assert "Visual matching was skipped" not in controller.report
    controller.detach()
    folders.close()
    images.close()


@pytest.mark.parametrize("fatal", [False, True])
def test_duplicate_controller_worker_issues_saved_and_next_scan_clears_link(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch, fatal: bool,
) -> None:
    # Arrange
    bad_path = str(tmp_path / "\u00e4.jpg")
    problem = "Unable to read image"
    clean_result = DuplicateScanResult("", "", (), (), (), 0, 0, False)

    class ReportWorker(DuplicateScanWorker):
        def run(self) -> None:
            if fatal:
                self.failed.emit(problem)
            else:
                self.result_ready.emit(DuplicateScanResult(
                    "", "", (), (ScanIssue(bad_path, problem),), ("offline-folder",), 0, 0, False,
                ))

    monkeypatch.setattr(duplicate_controller, "DuplicateScanWorker", ReportWorker)
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")

    # Act
    signal = controller.operationFailed if fatal else controller.operationCompleted
    with qtbot.waitSignal(signal, timeout=10000):
        controller.startScan([])
    report_path = Path(QUrl(controller.errorReportUrl).toLocalFile())
    contents = report_path.read_text(encoding="utf-8")

    def clean_run(self: ReportWorker) -> None:
        self.result_ready.emit(clean_result)

    monkeypatch.setattr(ReportWorker, "run", clean_run)
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller.startScan([])

    # Assert
    assert problem in contents
    if not fatal:
        assert bad_path in contents and "offline-folder" in contents
    assert problem not in controller.report
    assert controller.errorReportUrl == controller.errorReportError == ""
    assert report_path.read_text(encoding="utf-8") == contents
    controller.detach()
    folders.close()
    images.close()


def test_duplicate_controller_report_write_failure_surfaces_error_and_logs_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Arrange
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)

    def fail_write(self: Path, *args: object, **kwargs: object) -> int:
        raise OSError("Disk is full")

    monkeypatch.setattr(Path, "write_text", fail_write)

    # Act
    controller.startScan([])

    # Assert
    assert not controller.errorReportUrl
    assert "Disk is full" in controller.errorReportError
    assert "Duplicate review is locked" in caplog.text


def test_duplicate_controller_removal_failures_and_cleanup_warnings_saved_in_report(
    tmp_path: Path, qtbot: QtBot,
) -> None:
    # Arrange
    target = str(tmp_path / "target.jpg")

    class ReportWorker(DuplicateApplyWorker):
        def run(self) -> None:
            self.result_ready.emit(DuplicateApplyResult(
                "batch", (), (DuplicateApplyFailure("group", target, "Permission denied"),),
                False, ("Cache is unavailable",),
            ))

    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    folders = IndexedFolderRepository(db_path, key="")
    controller = DuplicateController(db_path, None, is_other_busy=lambda: False)
    controller.attach(images, folders, "")
    worker = ReportWorker(db_path, "", [], retention=None)

    # Act
    with qtbot.waitSignal(controller.operationCompleted, timeout=10000):
        controller._start_worker(worker)
    contents = Path(QUrl(controller.errorReportUrl).toLocalFile()).read_text(encoding="utf-8")

    # Assert
    assert target in contents and "Permission denied" in contents
    assert "Cache cleanup failed: Cache is unavailable" in contents
    assert controller.report == "No files moved to the Recycle Bin.\ntarget.jpg: Permission denied"
    controller.detach()
    folders.close()
    images.close()


@pytest.mark.parametrize("missing", [False, True])
def test_duplicate_controller_report_open_failure_is_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: bool,
) -> None:
    # Arrange
    controller = DuplicateController(tmp_path / "index.db", None, is_other_busy=lambda: False)
    controller.startScan([])
    if missing:
        Path(QUrl(controller.errorReportUrl).toLocalFile()).unlink()
    opened: list[QUrl] = []

    def fail_open(url: QUrl) -> bool:
        opened.append(url)
        return False

    monkeypatch.setattr(duplicate_controller.QDesktopServices, "openUrl", fail_open)

    # Act
    controller.openErrorReport()

    # Assert
    assert "Unable to open error report" in controller.errorReportError
    assert bool(opened) is not missing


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
        seed_content_hashes(images, [path])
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
        seed_content_hashes(images, [path])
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

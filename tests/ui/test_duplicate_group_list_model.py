from __future__ import annotations

from pathlib import Path

import pytest

from exif_turbo.data.duplicate_review_repository import (
    DuplicateReviewRepository,
    ReviewFile,
    SavedReviewGroup,
)
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.ui.models.duplicate_group_list_model import DuplicateGroupListModel


def test_duplicate_model_filters_stale_groups_as_pending(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = (
        ReviewFile(str(tmp_path / "one.jpg"), "a" * 64, None),
        ReviewFile(str(tmp_path / "two.jpg"), "b" * 64, None),
    )
    exact = repository.get_or_create("exact", list(members), members[0].path)
    repository.keep_all(exact.key)
    visual = repository.get_or_create("visual", list(members), members[0].path)
    model = DuplicateGroupListModel()
    model.add_group(SavedReviewGroup(repository.get(exact.key), members, stale=True))
    model.add_group(SavedReviewGroup(visual, members))

    # Act
    model.setFilter("exact", True)

    # Assert
    assert model.rowCount() == 1
    assert model.data(model.index(0), model.GroupKeyRole) == exact.key
    assert model.data(model.index(0), model.StatusRole) == "pending"
    assert model.data(model.index(0), model.StaleRole) is True
    images.close()


def test_duplicate_model_reference_change_updates_card_details(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = (
        ReviewFile(str(tmp_path / "one.jpg"), "a" * 64, None),
        ReviewFile(str(tmp_path / "two.jpg"), "b" * 64, None),
    )
    group = repository.get_or_create("exact", list(members), members[0].path)
    model = DuplicateGroupListModel()
    model.set_reference_data([
        (1, members[0].path, "one.jpg", '{"File:ImageWidth": 640, "File:ImageHeight": 480}', 100, 0.0),
        (2, members[1].path, "two.jpg", '{"ExifIFD:DateTimeOriginal": "2026:12:04 01:02:03"}', 200, 0.0),
    ])
    model.add_group(SavedReviewGroup(group, members))

    # Act
    review = repository.pin_reference(group.key, members[1].path)
    model.update_group(SavedReviewGroup(review, members))

    # Assert
    index = model.index(0)
    assert model.data(index, model.FilenameRole) == "two.jpg"
    assert model.data(index, model.DateRole) == "2026:12:04 01:02:03"
    assert model.data(index, model.DimensionsRole) == ""
    assert model.data(index, model.FileSizeRole) == 200
    images.close()


def _groups(tmp_path: Path, count: int) -> tuple[ImageIndexRepository, list[SavedReviewGroup]]:
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    groups: list[SavedReviewGroup] = []
    for number in range(count):
        members = (
            ReviewFile(str(tmp_path / f"{number}a.jpg"), f"{number:064x}", None),
            ReviewFile(str(tmp_path / f"{number}b.jpg"), f"{number:064x}", None),
        )
        review = repository.get_or_create("exact", list(members), members[0].path)
        groups.append(SavedReviewGroup(review, members))
    return images, groups


def test_duplicate_model_pages_rows_and_loads_references_per_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr(DuplicateGroupListModel, "PAGE_SIZE", 2)
    images, groups = _groups(tmp_path, 5)
    loaded: list[list[str]] = []
    model = DuplicateGroupListModel()
    model.set_reference_loader(lambda page: loaded.append([group.review.key for group in page]))
    model.set_groups(groups)
    first_page = model.rowCount()

    # Act
    model.fetchMore()
    second_page = model.rowCount()
    row = model.ensure_loaded(groups[4].review.key)

    # Assert
    keys = [group.review.key for group in groups]
    assert (first_page, second_page, row, model.rowCount()) == (2, 4, 4, 5)
    assert loaded == [keys[:2], keys[2:4], keys[4:]]
    assert not model.canFetchMore()
    assert (model.visibleCount, model.totalCount) == (5, 5)
    images.close()


def test_duplicate_model_published_groups_beyond_first_page_wait_for_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr(DuplicateGroupListModel, "PAGE_SIZE", 2)
    images, groups = _groups(tmp_path, 3)
    loaded: list[str] = []
    model = DuplicateGroupListModel()
    model.set_reference_loader(lambda page: loaded.extend(group.review.key for group in page))

    # Act
    for group in groups:
        model.add_group(group)

    # Assert
    assert model.rowCount() == 2
    assert model.canFetchMore()
    assert model.visibleCount == 3
    assert loaded == [group.review.key for group in groups[:2]]
    images.close()


def test_duplicate_model_decision_updates_rows_in_place_without_reset(tmp_path: Path) -> None:
    # Arrange
    images, groups = _groups(tmp_path, 3)
    repository = DuplicateReviewRepository(images)
    model = DuplicateGroupListModel()
    model.set_groups(groups)
    model.setFilter("", True)
    resets: list[bool] = []
    removed: list[int] = []
    model.modelReset.connect(lambda: resets.append(True))
    model.rowsRemoved.connect(lambda _parent, first, _last: removed.append(first))
    middle = groups[1].review.key

    # Act
    model.update_group(SavedReviewGroup(repository.keep_all(middle), groups[1].members))
    hidden_rows = model.rowCount()
    model.update_group(SavedReviewGroup(repository.reset([middle])[0], groups[1].members))

    # Assert
    assert not resets
    assert removed == [1]
    assert hidden_rows == 2
    assert model.rowOf(middle) == 1
    images.close()

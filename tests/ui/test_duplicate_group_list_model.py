from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from exif_turbo.data.duplicate_review_repository import (
    DuplicateReviewRepository,
    MatchType,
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


def test_duplicate_model_removing_loaded_and_unloaded_groups_preserves_paging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setattr(DuplicateGroupListModel, "PAGE_SIZE", 2)
    images, groups = _groups(tmp_path, 5)
    model = DuplicateGroupListModel()
    model.set_groups(groups)
    resets: list[bool] = []
    removed: list[int] = []
    model.modelReset.connect(lambda: resets.append(True))
    model.rowsRemoved.connect(lambda _parent, first, _last: removed.append(first))

    # Act
    model.remove_group(groups[1].review.key)
    model.remove_group(groups[4].review.key)
    model.fetchMore()

    # Assert
    assert not resets and removed == [1]
    assert model.rowCount() == model.visibleCount == model.exactCount == model.totalCount == 3
    assert model.matchedFileCount == 6
    assert [model.groupKeyAt(row) for row in range(3)] == [
        groups[index].review.key for index in (0, 2, 3)
    ]
    assert model.all_groups() == model.action_groups() == (groups[0], groups[2], groups[3])
    model.setFilter("", True)
    assert model.rowOf(groups[1].review.key) == model.rowOf(groups[4].review.key) == -1
    images.close()


def test_duplicate_model_removing_filtered_family_keeps_other_groups_and_decisions(
    tmp_path: Path,
) -> None:
    # Arrange
    images, exact_groups = _groups(tmp_path, 1)
    repository = DuplicateReviewRepository(images)
    files = [ReviewFile(str(tmp_path / f"{name}.jpg"), name * 64, None) for name in "abcde"]
    groups = [
        SavedReviewGroup(repository.get_or_create("visual", pair, pair[0].path), tuple(pair))
        for pair in (files[:2], files[1:3], files[3:])
    ]
    model = DuplicateGroupListModel()
    model.set_groups([*exact_groups, *groups])
    for members in (groups[:2], groups[2:]):
        family = repository.get_or_create_family_review(members)
        family = replace(family, review=repository.keep_all(family.review.key))
        model.set_family_review(members[0].review.key, family)
    remaining_plan = model.family_review(groups[2].review.key)
    model.setFilter("exact", False)
    resets: list[bool] = []
    model.modelReset.connect(lambda: resets.append(True))

    # Act
    model.remove_group(groups[1].review.key)

    # Assert
    assert not resets
    assert model.rowCount() == model.exactCount == model.familyCount == model.matchCount == 1
    assert model.totalCount == 2 and model.matchedFileCount == 4
    assert model.family_review(groups[2].review.key) == remaining_plan
    assert model.all_groups() == (exact_groups[0], groups[2])
    model.setFilter("", False)
    assert model.visibleCount == 2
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


def test_duplicate_model_mixed_family_filters_keep_original_reviews(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    files = [ReviewFile(str(tmp_path / f"{name}.jpg"), name * 64, None) for name in "abcd"]
    groups = []
    specifications: list[tuple[MatchType, list[ReviewFile]]] = [
        ("visual", files[:2]), ("likely", files[1:3]), ("exact", files[2:]),
    ]
    for match_type, members in specifications:
        review = repository.get_or_create(match_type, members, members[0].path)
        groups.append(SavedReviewGroup(review, tuple(members)))
    model = DuplicateGroupListModel()
    model.set_groups(groups)
    visual_key, likely_key, exact_key = [group.review.key for group in groups]
    resets: list[bool] = []
    model.modelReset.connect(lambda: resets.append(True))

    # Act
    model.update_group(SavedReviewGroup(repository.keep_all(visual_key), groups[0].members))
    assert not resets
    model.setFilter("likely", True)
    resets.clear()
    model.update_group(SavedReviewGroup(
        repository.keep_all(likely_key), groups[1].members, stale=True,
    ))

    # Assert
    assert model.totalCount == 2
    assert model.visibleCount == 1
    assert (model.familyCount, model.exactCount, model.matchCount, model.matchedFileCount) == (1, 1, 2, 4)
    assert model.data(model.index(0), model.FileCountRole) == 3
    assert model.data(model.index(0), model.MatchCountRole) == 2
    assert model.data(model.index(0), model.PendingCountRole) == 2
    assert model.data(model.index(0), model.StaleCountRole) == 1
    assert model.data(model.index(0), model.StaleRole) is True
    assert not resets
    assert model.data(model.index(0), model.GroupKeyRole) == visual_key
    assert model.rowOf(likely_key) == 0
    assert model.family_key(exact_key) == exact_key
    assert [group.review.key for group in model.family_matches(visual_key)] == [likely_key]
    assert model.get_group(visual_key).review.status == "kept_all"
    assert len(model.all_groups()) == 3
    images.close()


def test_duplicate_model_family_plan_filters_and_staleness_follow_all_members(tmp_path: Path) -> None:
    # Arrange
    images, exact_groups = _groups(tmp_path, 1)
    repository = DuplicateReviewRepository(images)
    files = [ReviewFile(str(tmp_path / f"{name}.jpg"), name * 64, None) for name in "abc"]
    groups = [
        SavedReviewGroup(
            repository.get_or_create("visual", pair, pair[0].path), tuple(pair),
        )
        for pair in (files[:2], files[1:])
    ]
    model = DuplicateGroupListModel()
    model.set_groups([*exact_groups, *groups])
    family = repository.get_or_create_family_review(groups)
    family = replace(family, review=repository.set_family_keeper(family.review.key, files[0].path))

    # Act / Assert
    model.set_family_review(groups[0].review.key, family)
    row = model.rowOf(groups[0].review.key)
    assert model.data(model.index(row), model.PendingCountRole) == 0
    assert model.data(model.index(row), model.StatusRole) == "reviewed"
    assert [group.review.key for group in model.action_groups()] == [
        exact_groups[0].review.key, family.review.key,
    ]
    model.setFilter("", True)
    pinned = replace(
        groups[1], review=repository.pin_reference(groups[1].review.key, files[2].path),
    )
    model.update_group(pinned)
    assert model.rowCount() == 1
    assert model.rowOf(groups[0].review.key) == -1
    model.update_group(replace(pinned, stale=True))
    row = model.rowOf(groups[0].review.key)
    assert model.rowCount() == 2
    assert model.data(model.index(row), model.StatusRole) == "pending"
    assert model.data(model.index(row), model.PendingCountRole) == 2
    assert model.data(model.index(row), model.StaleCountRole) == 1
    assert model.action_groups()[1].stale
    assert len(model.all_groups()) == 3
    assert all(set(group.review.choices.values()) == {"undecided"} for group in model.all_groups())
    images.close()


def test_duplicate_model_streamed_bridge_keeps_original_selection_and_edges(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    files = [ReviewFile(str(tmp_path / f"{name}.jpg"), name * 64, None) for name in "abcd"]
    groups = []
    for first, second in ((0, 1), (2, 3), (1, 2)):
        members = [files[first], files[second]]
        review = repository.get_or_create("visual", members, members[0].path)
        groups.append(SavedReviewGroup(review, tuple(members)))
    model = DuplicateGroupListModel()
    model.add_group(groups[0])
    model.add_group(groups[1])
    selected = groups[1].review.key
    assert model.familyCount == 2

    # Act
    model.add_group(groups[2])

    # Assert
    assert model.rowCount() == model.familyCount == 1
    assert model.rowOf(selected) == model.ensure_loaded(selected) == 0
    assert model.get_group(selected) == groups[1]
    assert model.all_groups() == tuple(groups)
    assert [group.review.key for group in model.family_groups(selected)] == [
        group.review.key for group in groups
    ]
    images.close()

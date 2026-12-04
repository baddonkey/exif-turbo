from __future__ import annotations

from pathlib import Path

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

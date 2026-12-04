from __future__ import annotations

from pathlib import Path

import pytest

from exif_turbo.data.duplicate_review_repository import DuplicateReviewRepository, ReviewFile
from exif_turbo.data.image_index_repository import ImageIndexRepository


def _members(tmp_path: Path) -> list[ReviewFile]:
    return [
        ReviewFile(str(tmp_path / "original.jpg"), "a" * 64, None),
        ReviewFile(str(tmp_path / "export.jpg"), "b" * 64, "c" * 64),
    ]


def test_review_decisions_persist_for_unchanged_files(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("likely", members, members[0].path)
    repository.set_choice(group.key, members[0].path, "keep")
    repository.set_choice(group.key, members[1].path, "bin")
    images.close()

    # Act
    reopened = ImageIndexRepository(db_path, key="")
    try:
        restored = DuplicateReviewRepository(reopened).get_or_create(
            "likely", list(reversed(members)), members[1].path,
        )

        # Assert
        assert restored.key == group.key
        assert restored.reference == members[0].path
        assert restored.status == "reviewed"
        assert restored.choices == {members[0].path: "keep", members[1].path: "bin"}
    finally:
        reopened.close()


def test_review_reset_clears_decisions_and_restores_suggested_reference(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    reviewed = repository.get_or_create("likely", members, members[0].path)
    repository.pin_reference(reviewed.key, members[1].path)
    repository.set_choice(reviewed.key, members[0].path, "bin")
    repository.set_choice(reviewed.key, members[1].path, "keep")
    other = [ReviewFile(str(tmp_path / "third.jpg"), "e" * 64, None), members[0]]
    skipped = repository.get_or_create("exact", other, other[0].path)
    repository.skip(skipped.key)

    # Act
    reset = repository.reset([reviewed.key, skipped.key])

    # Assert
    assert [group.status for group in reset] == ["pending", "pending"]
    assert reset[0].reference == members[0].path
    assert set(reset[0].choices.values()) == set(reset[1].choices.values()) == {"undecided"}
    images.close()


def test_review_unpinned_pending_group_follows_new_suggestion(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    unpinned = repository.get_or_create("likely", members, members[0].path)
    other = [ReviewFile(str(tmp_path / "third.jpg"), "e" * 64, None), members[0]]
    pinned = repository.get_or_create("exact", other, other[0].path)
    repository.pin_reference(pinned.key, other[1].path)

    # Act
    followed = repository.get_or_create("likely", members, members[1].path)
    kept = repository.get_or_create("exact", other, other[0].path)

    # Assert
    assert unpinned.key == followed.key
    assert followed.reference == members[1].path
    assert kept.reference == other[1].path
    images.close()


def test_review_changed_sidecar_returns_to_pending(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    original = repository.get_or_create("likely", members, members[0].path)
    repository.keep_all(original.key)
    changed = [members[0], ReviewFile(members[1].path, "b" * 64, "d" * 64)]

    # Act
    new_group = repository.get_or_create("likely", changed, changed[0].path)

    # Assert
    assert new_group.key != original.key
    assert new_group.status == "pending"
    assert set(new_group.choices.values()) == {"undecided"}
    images.close()


def test_review_all_files_moved_requires_a_keeper(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("exact", members, members[0].path)
    repository.set_choice(group.key, members[0].path, "bin")

    # Act
    with pytest.raises(ValueError, match="At least one"):
        repository.set_choice(group.key, members[1].path, "bin")

    # Assert
    assert repository.get(group.key).choices[members[1].path] == "undecided"
    images.close()


def test_review_visual_matches_start_without_removal_choices(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)

    # Act
    group = repository.get_or_create("visual", members, members[0].path)

    # Assert
    assert set(group.choices.values()) == {"undecided"}
    images.close()


def test_scan_completed_groups_survive_restart_with_fingerprints_and_choices(
    tmp_path: Path,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("likely", members, members[0].path)
    repository.keep_all(group.key)
    scan_id = repository.start_scan("folder-scope")
    repository.add_scan_group(scan_id, group.key)
    repository.finish_scan(scan_id, "completed")
    images.close()

    # Act
    reopened = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(reopened)
    saved = repository.scan_groups(scan_id)

    # Assert
    assert repository.latest_scan("folder-scope") == (scan_id, "completed")
    assert len(saved) == 1
    assert set(saved[0].members) == set(members)
    assert saved[0].review.status == "kept_all"
    reopened.close()


def test_scan_finished_group_cannot_be_added_later(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("exact", members, members[0].path)
    scan_id = repository.start_scan("scope")
    repository.finish_scan(scan_id, "canceled")

    # Act / Assert
    with pytest.raises(ValueError, match="not running"):
        repository.add_scan_group(scan_id, group.key)
    assert repository.scan_groups(scan_id) == []
    images.close()


def test_latest_saved_scan_restores_most_recent_scope_after_restart(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(images)
    first = repository.start_scan("default-scope")
    repository.finish_scan(first, "completed")
    last = repository.start_scan("one-scan-override")
    repository.finish_scan(last, "canceled")
    images.close()

    # Act
    reopened = ImageIndexRepository(db_path, key="")
    scan = DuplicateReviewRepository(reopened).latest_saved_scan()

    # Assert
    assert scan is not None
    assert (scan.scan_id, scan.scope_key, scan.state) == (
        last, "one-scan-override", "canceled"
    )
    reopened.close()

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pytest

from donkeylens.data.duplicate_review_repository import (
    DuplicateReviewRepository, ReviewFile, SavedReviewGroup,
)
from donkeylens.data.image_index_repository import ImageIndexRepository
from donkeylens.data.recycle_bin_repository import RecycleBinRepository
from donkeylens.indexing.duplicate_apply import DuplicateApplyGroup, DuplicateApplyService
from donkeylens.indexing.recycle_bin_storage import RecycleBinStorage
from donkeylens.tagging.sidecar_repository import FilesystemSidecarRepository


def _review_file(path: Path) -> ReviewFile:
    sidecar = FilesystemSidecarRepository.sidecar_path(path)
    return ReviewFile(
        str(path), hashlib.sha256(path.read_bytes()).hexdigest(),
        hashlib.sha256(sidecar.read_bytes()).hexdigest() if sidecar.exists() else None,
    )


def _review(
    reviews: DuplicateReviewRepository, keeper: Path, target: Path,
) -> DuplicateApplyGroup:
    members = [_review_file(keeper), _review_file(target)]
    group = reviews.get_or_create("exact", members, str(keeper))
    reviews.set_choice(group.key, str(keeper), "keep")
    reviews.set_choice(group.key, str(target), "bin")
    return DuplicateApplyGroup(group.key, tuple(members))


def test_apply_reviewed_duplicate_moves_target_and_keeps_reference(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply([group], retention=None)

    # Assert
    assert not result.failures
    assert [path for _, path in result.moved] == [str(target)]
    assert keeper.read_bytes() == b"image"
    assert not target.exists()
    assert repository.get_entry(result.moved[0][0]).state == "binned"
    images.close()


def test_apply_changed_sidecar_skips_entire_group(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    sidecar = FilesystemSidecarRepository.sidecar_path(target)
    sidecar.write_bytes(b"tags")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    sidecar.write_bytes(b"new!")
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply([group], retention=None)

    # Assert
    assert not result.moved
    assert "Sidecar changed" in result.failures[0].message
    assert keeper.exists() and target.exists()
    assert repository.list_entries() == []
    images.close()


def test_apply_changed_review_choices_rejects_confirmed_summary(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    original = _review(reviews, keeper, target)
    confirmed = DuplicateApplyGroup(
        original.key, original.members, tuple(sorted(reviews.get(original.key).choices.items()))
    )
    reviews.set_choice(original.key, str(target), "keep")
    reviews.set_choice(original.key, str(keeper), "bin")
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply([confirmed], retention=None)

    # Assert
    assert not result.moved
    assert "changed since confirmation" in result.failures[0].message
    assert keeper.exists() and target.exists()
    assert not repository.list_entries()
    images.close()


def test_apply_overlapping_groups_rejects_keeper_target_conflict(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    first, second, third = (tmp_path / f"{name}.jpg" for name in ("first", "second", "third"))
    images = ImageIndexRepository(db_path, key="")
    for path in (first, second, third):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    groups = [_review(reviews, first, second), _review(reviews, third, first)]
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply(groups, retention=None)

    # Assert
    assert not result.moved
    assert {(failure.group_key, failure.path) for failure in result.failures} == {
        (group.key, str(first)) for group in groups
    }
    assert all("kept in one group and marked for the Recycle Bin in another" in failure.message
               for failure in result.failures)
    assert all(path.exists() for path in (first, second, third))
    assert repository.list_entries() == []
    images.close()


def test_apply_overlapping_groups_reports_file_marked_twice(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    first, second, third = (tmp_path / f"{name}.jpg" for name in ("first", "second", "third"))
    images = ImageIndexRepository(db_path, key="")
    for path in (first, second, third):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    groups = [_review(reviews, first, second), _review(reviews, third, second)]
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    # Act
    result = service.apply(groups, retention=None)

    # Assert
    assert not result.moved
    assert {(failure.group_key, failure.path) for failure in result.failures} == {
        (group.key, str(second)) for group in groups
    }
    assert all("marked for the Recycle Bin in more than one group" in failure.message
               for failure in result.failures)
    assert repository.list_entries() == []
    images.close()


def test_retry_partial_duplicate_move_rechecks_keeper_and_finishes(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    sidecar = FilesystemSidecarRepository.sidecar_path(target)
    sidecar.write_bytes(b"tags")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    target_review = next(member for member in group.members if member.path == str(target))
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        target, batch_id="batch", source="duplicates", image_size=5, sidecar_size=4,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=target_review.content_sha256,
        expected_sidecar_sha256=target_review.sidecar_sha256,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    sidecar.unlink()
    service = DuplicateApplyService(reviews, repository, storage)

    # Act
    result = service.retry(group, entry.id)

    # Assert
    assert result.moved == ((entry.id, str(target)),)
    assert not result.failures
    assert keeper.read_bytes() == b"image"
    assert not target.exists()
    assert storage.read_stored(storage.sidecar_path(entry)) == b"tags"
    images.close()


def test_retry_partial_duplicate_move_missing_keeper_preserves_target(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    keeper = tmp_path / "keeper.jpg"
    target = tmp_path / "copy.jpg"
    images = ImageIndexRepository(db_path, key="")
    for path in (keeper, target):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    group = _review(reviews, keeper, target)
    target_review = next(member for member in group.members if member.path == str(target))
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        target, batch_id="batch", source="duplicates", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=target_review.content_sha256,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)
    keeper.unlink()

    # Act
    result = DuplicateApplyService(reviews, repository, storage).retry(group, entry.id)

    # Assert
    assert not result.moved
    assert result.failures[0].entry_id == entry.id
    assert target.read_bytes() == b"image"
    assert repository.get_entry(entry.id).state == "prepared"
    images.close()


def _family_review(
    reviews: DuplicateReviewRepository, paths: tuple[Path, Path, Path],
) -> DuplicateApplyGroup:
    members = tuple(_review_file(path) for path in paths)
    left = reviews.get_or_create("likely", list(members[:2]), str(paths[0]))
    right = reviews.get_or_create("visual", list(members[1:]), str(paths[1]))
    family = reviews.get_or_create_family_review([
        SavedReviewGroup(left, members[:2]), SavedReviewGroup(right, members[1:]),
    ])
    reviews.set_family_keeper(family.review.key, str(paths[0]))
    return DuplicateApplyGroup(family.review.key, family.members)


@pytest.mark.parametrize("db_key", ["", "secret-password"])
def test_apply_family_moves_both_targets_once_and_keeps_encrypted_copies(
    tmp_path: Path, db_key: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    paths = tuple(tmp_path / f"{name}.jpg" for name in ("a", "b", "c"))
    images = ImageIndexRepository(db_path, key=db_key)
    for path in paths:
        path.write_bytes(path.name.encode())
        images.upsert_image(str(path), path.name, 0, len(path.name), {}, "")
    sidecar = FilesystemSidecarRepository.sidecar_path(paths[1])
    sidecar.write_bytes(b"family tags")
    reviews = DuplicateReviewRepository(images)
    request = _family_review(reviews, paths)
    repository = RecycleBinRepository(images)
    storage = RecycleBinStorage(repository, db_path)
    service = DuplicateApplyService(reviews, repository, storage)

    # Act
    assert all(path.exists() for path in paths)
    assert not repository.list_entries()
    result = service.apply([request], retention=None)

    # Assert
    assert not result.failures
    assert {path for _, path in result.moved} == {str(paths[1]), str(paths[2])}
    assert len(result.moved) == len(repository.list_entries()) == 2
    assert paths[0].read_bytes() == b"a.jpg"
    assert not paths[1].exists() and not paths[2].exists() and not sidecar.exists()
    for entry_id, path in result.moved:
        entry = repository.get_entry(entry_id)
        assert entry.state == "binned"
        assert storage.read_stored(storage.image_path(entry)) == Path(path).name.encode()
        assert storage.image_path(entry).read_bytes() != Path(path).name.encode()
        if path == str(paths[1]):
            assert storage.read_stored(storage.sidecar_path(entry)) == b"family tags"
    images.close()


@pytest.mark.parametrize("changed", ["keeper", "keeper-sidecar", "sidecar", "snapshot"])
def test_apply_family_changed_fingerprints_preserve_every_original(
    tmp_path: Path, changed: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    paths = tuple(tmp_path / f"{name}.jpg" for name in ("a", "b", "c"))
    images = ImageIndexRepository(db_path, key="")
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    sidecar = FilesystemSidecarRepository.sidecar_path(paths[2])
    sidecar.write_bytes(b"tags")
    keeper_sidecar = FilesystemSidecarRepository.sidecar_path(paths[0])
    keeper_sidecar.write_bytes(b"keeper tags")
    reviews = DuplicateReviewRepository(images)
    request = _family_review(reviews, paths)
    if changed == "keeper":
        paths[0].write_bytes(b"changed")
    elif changed == "keeper-sidecar":
        keeper_sidecar.write_bytes(b"changed")
    elif changed == "sidecar":
        sidecar.write_bytes(b"changed")
    else:
        members = list(request.members)
        members[0] = ReviewFile(members[0].path, "f" * 64, members[0].sidecar_sha256)
        request = DuplicateApplyGroup(request.key, tuple(members))
    repository = RecycleBinRepository(images)

    # Act
    result = DuplicateApplyService(
        reviews, repository, RecycleBinStorage(repository, db_path)
    ).apply([request], retention=None)

    # Assert
    assert result.failures and not result.moved
    assert all(path.exists() for path in paths)
    assert sidecar.exists() and not repository.list_entries()
    images.close()


def test_retry_family_prepared_target_rechecks_keeper_and_other_member(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    paths = tuple(tmp_path / f"{name}.jpg" for name in ("a", "b", "c"))
    images = ImageIndexRepository(db_path, key="")
    for path in paths:
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    request = _family_review(reviews, paths)
    target = next(member for member in request.members if member.path == str(paths[1]))
    repository = RecycleBinRepository(images)
    entry = repository.create_entry(
        paths[1], batch_id="batch", source="duplicates", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=target.content_sha256,
    )
    storage = RecycleBinStorage(repository, db_path)
    storage.prepare(entry.id)

    # Act
    result = DuplicateApplyService(reviews, repository, storage).retry(request, entry.id)

    # Assert
    assert not result.failures and result.moved == ((entry.id, str(paths[1])),)
    assert paths[0].exists() and paths[2].exists() and not paths[1].exists()
    images.close()


@pytest.mark.parametrize("action", ["keeper", "keep_all", "skip"])
def test_apply_and_retry_superseded_edges_rejected_until_new_family_plan(
    tmp_path: Path, action: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    first, second, third = (tmp_path / f"{name}.jpg" for name in ("a", "b", "c"))
    images = ImageIndexRepository(db_path, key="")
    for path in (first, second, third):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    members = tuple(_review_file(path) for path in (first, second, third))
    left = reviews.get_or_create("likely", list(members[:2]), str(first))
    right = reviews.get_or_create("visual", list(members[1:]), str(second))
    for group, keeper, target in ((left, first, second), (right, second, third)):
        reviews.set_choice(group.key, str(keeper), "keep")
        reviews.set_choice(group.key, str(target), "bin")
    edges = [SavedReviewGroup(left, members[:2]), SavedReviewGroup(right, members[1:])]
    family = reviews.get_or_create_family_review(edges)
    if action == "keeper":
        reviews.set_family_keeper(family.review.key, str(first))
    elif action == "keep_all":
        reviews.keep_all(family.review.key)
    else:
        reviews.skip(family.review.key)
    images.close()
    images = ImageIndexRepository(db_path, key="")
    reviews = DuplicateReviewRepository(images)
    repository = RecycleBinRepository(images)
    storage = RecycleBinStorage(repository, db_path)
    service = DuplicateApplyService(reviews, repository, storage)
    archived = DuplicateApplyGroup(left.key, members[:2])
    entry = repository.create_entry(
        second, batch_id="batch", source="duplicates", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=members[1].content_sha256,
    )
    storage.prepare(entry.id)

    # Act
    rejected = service.apply([archived], retention=None)
    retry = service.retry(archived, entry.id)

    # Assert
    assert not rejected.moved and "superseded" in rejected.failures[0].message
    assert not retry.moved and "superseded" in retry.failures[0].message
    assert all(path.exists() for path in (first, second, third))
    assert repository.get_entry(entry.id).state == "prepared"
    assert len(repository.list_entries()) == 1

    # A changed family snapshot requires a new explicit plan.
    new_family = reviews.get_or_create_family_review([edges[0]])
    assert new_family.review.status == "pending"
    reviews.set_family_keeper(new_family.review.key, str(first))
    applied = service.apply(
        [DuplicateApplyGroup(new_family.review.key, new_family.members)], retention=None,
    )
    assert not applied.failures and [path for _, path in applied.moved] == [str(second)]
    assert first.exists() and third.exists() and not second.exists()
    images.close()


def test_apply_match_superseded_after_validation_preserves_originals(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    first, second = (tmp_path / f"{name}.jpg" for name in ("a", "b"))
    images = ImageIndexRepository(db_path, key="")
    for path in (first, second):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    members = tuple(_review_file(path) for path in (first, second))
    edge = reviews.get_or_create("likely", list(members), str(first))
    reviews.set_choice(edge.key, str(first), "keep")
    reviews.set_choice(edge.key, str(second), "bin")
    family = reviews.get_or_create_family_review([SavedReviewGroup(edge, members)])
    repository = RecycleBinRepository(images)
    service = DuplicateApplyService(reviews, repository, RecycleBinStorage(repository, db_path))

    def supersede_before_move(index: int, total: int) -> None:
        if index == 0:
            reviews.keep_all(family.review.key)

    # Act
    result = service.apply(
        [DuplicateApplyGroup(edge.key, members)], retention=None,
        on_progress=supersede_before_move,
    )

    # Assert
    assert result.failures and not result.moved
    assert first.exists() and second.exists() and not repository.list_entries()
    images.close()


def test_apply_superseded_family_requires_explicit_reactivation(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    first, second, third = (tmp_path / f"{name}.jpg" for name in ("a", "b", "c"))
    images = ImageIndexRepository(db_path, key="")
    for path in (first, second, third):
        path.write_bytes(b"image")
        images.upsert_image(str(path), path.name, 0, 5, {}, "")
    reviews = DuplicateReviewRepository(images)
    members = tuple(_review_file(path) for path in (first, second, third))
    left = reviews.get_or_create("likely", list(members[:2]), str(first))
    right = reviews.get_or_create("visual", list(members[1:]), str(second))
    edges = [SavedReviewGroup(left, members[:2]), SavedReviewGroup(right, members[1:])]
    full = reviews.get_or_create_family_review(edges)
    reviews.set_family_keeper(full.review.key, str(first))
    subset = reviews.get_or_create_family_review(edges[:1])
    reviews.keep_all(subset.review.key)
    repository = RecycleBinRepository(images)
    storage = RecycleBinStorage(repository, db_path)
    service = DuplicateApplyService(reviews, repository, storage)
    request = DuplicateApplyGroup(full.review.key, full.members)
    entry = repository.create_entry(
        second, batch_id="batch", source="duplicates", image_size=5, sidecar_size=None,
        removed_at=datetime.now(timezone.utc), retention=None,
        expected_image_sha256=members[1].content_sha256,
    )
    storage.prepare(entry.id)

    # Act / Assert
    assert reviews.find_family_review(edges) is None
    rejected = service.apply([request], retention=None)
    retry = service.retry(request, entry.id)
    assert not rejected.moved and "superseded" in rejected.failures[0].message
    assert not retry.moved and "superseded" in retry.failures[0].message
    assert all(path.exists() for path in (first, second, third))
    archived = reviews.get_or_create_family_review(edges)
    reviews.set_family_keeper(archived.review.key, str(first))
    applied = service.apply([request], retention=None)
    assert not applied.failures and {path for _, path in applied.moved} == {
        str(second), str(third),
    }
    assert first.exists() and not second.exists() and not third.exists()
    images.close()

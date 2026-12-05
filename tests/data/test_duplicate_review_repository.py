from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from exif_turbo.data.duplicate_review_repository import (
    DuplicateReviewRepository, ReviewFile, SavedReviewGroup, review_group_key,
)
from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.models.duplicate_evidence import RepresentativeAudit, VisualPairEvidence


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
    assert saved[0].evidence is None
    assert repository.scan_metadata(scan_id) is None
    reopened.close()


def test_visual_evidence_repeated_pair_retains_best_score_and_survives_restart(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("visual", members, members[0].path)
    scan_id = repository.start_scan("scope")
    repository.add_scan_group(scan_id, group.key)
    repository.save_scan_metadata(scan_id, {"nearest_neighbors": 5, "nprobe": 0.08})
    for distance in (0.04, 0.02, 0.03):
        repository.save_visual_pair(
            scan_id, group.key, VisualPairEvidence(1, 2, distance, "crop", "full", "test", 7),
        )
    repository.finish_scan(scan_id, "completed")
    images.close()

    # Act
    reopened = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(reopened)
    restored = repository.scan_groups(scan_id)[0]

    # Assert
    assert restored.evidence == VisualPairEvidence(1, 2, 0.02, "crop", "full", "test", 7)
    assert repository.scan_metadata(scan_id) == {"nearest_neighbors": 5, "nprobe": 0.08}
    reopened.close()


def test_visual_evidence_invalid_ids_or_scores_raise_explicit_error(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("visual", members, members[0].path)
    scan_id = repository.start_scan("scope")

    # Act / Assert
    for first, second, distance in ((2, 1, 0.1), (1, 1, 0.1), (1, 2, float("nan"))):
        with pytest.raises(ValueError, match="Invalid AI pair"):
            repository.save_visual_pair(
                scan_id, group.key, VisualPairEvidence(first, second, distance, "full", "full", "test", 1),
            )
    images.close()


def test_cluster_audits_preserve_membership_and_unknown_unfinished_members(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("visual", members, members[0].path)
    scan_id = repository.start_scan("scope")
    repository.add_scan_group(scan_id, group.key)
    paths = [member.path for member in members]
    repository.save_cluster(scan_id, group.key, paths[0], [group.key], paths)

    # Act
    repository.save_representative_audit(
        scan_id, group.key, RepresentativeAudit(paths[0], 0.0, "pass"),
    )
    repository.finish_scan(scan_id, "canceled")

    # Assert
    assert repository.scan_groups(scan_id)[0].cluster_id == group.key
    summary = repository.cluster_summary(scan_id, group.key)
    assert (summary.failed, summary.unknown, summary.total) == (0, 1, 2)
    assert {audit.path: audit.status for audit in repository.representative_audits(
        scan_id, group.key, paths,
    )} == {paths[0]: "pass", paths[1]: "unknown"}
    images.close()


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


def _family_edges(
    repository: DuplicateReviewRepository, tmp_path: Path,
) -> tuple[SavedReviewGroup, SavedReviewGroup]:
    first, second = _members(tmp_path)
    third = ReviewFile(str(tmp_path / "third.jpg"), "d" * 64, None)
    left = repository.get_or_create("likely", [first, second], first.path)
    right = repository.get_or_create("visual", [second, third], third.path)
    return SavedReviewGroup(left, (first, second)), SavedReviewGroup(right, (second, third))


def test_review_legacy_schema_migrates_without_changing_match_keys(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    images.conn.execute(
        "CREATE TABLE duplicate_review_groups (group_key TEXT PRIMARY KEY, "
        "match_type TEXT NOT NULL, reference_path TEXT NOT NULL, status TEXT NOT NULL)"
    )
    members = _members(tmp_path)
    canonical = [[m.path, m.content_sha256, m.sidecar_sha256] for m in sorted(
        members, key=lambda member: member.path
    )]
    legacy_key = hashlib.sha256(json.dumps(
        ["likely", canonical], ensure_ascii=False, separators=(",", ":")
    ).encode()).hexdigest()
    images.conn.execute(
        "CREATE TABLE duplicate_review_members (group_key TEXT NOT NULL, path TEXT NOT NULL, "
        "choice TEXT NOT NULL, content_sha256 TEXT, sidecar_sha256 TEXT, "
        "PRIMARY KEY (group_key, path))"
    )
    images.conn.execute(
        "INSERT INTO duplicate_review_groups VALUES (?, 'likely', ?, 'reviewed')",
        (legacy_key, members[0].path),
    )
    images.conn.executemany(
        "INSERT INTO duplicate_review_members VALUES (?, ?, ?, ?, ?)",
        [(legacy_key, member.path, "keep" if i == 0 else "bin",
          member.content_sha256, member.sidecar_sha256) for i, member in enumerate(members)],
    )
    images.conn.commit()

    # Act
    repository = DuplicateReviewRepository(images)
    group = repository.get_or_create("likely", members, members[0].path)
    images.close()
    reopened = ImageIndexRepository(db_path, key="")
    restored = DuplicateReviewRepository(reopened).get_or_create(
        "likely", list(reversed(members)), members[0].path,
    )

    # Assert
    assert group.key == legacy_key == restored.key
    assert restored.scope == "match" and restored.status == "reviewed"
    assert restored.choices == {members[0].path: "keep", members[1].path: "bin"}
    reopened.close()


def test_family_review_explicit_keeper_persists_without_changing_edges(tmp_path: Path) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    repository.keep_all(left.review.key)
    before_left, before_right = repository.get(left.review.key), repository.get(right.review.key)

    # Act
    assert repository.find_family_review([left, right]) is None
    family = repository.get_or_create_family_review([right, left])
    assert family.review.scope == "family"
    assert set(family.review.choices.values()) == {"undecided"}
    keeper = left.members[0].path
    repository.set_family_keeper(family.review.key, keeper)
    images.close()
    reopened = ImageIndexRepository(db_path, key="")
    restored_repo = DuplicateReviewRepository(reopened)
    restored = restored_repo.find_family_review([left, right])

    # Assert
    assert restored is not None
    assert restored.review.key == family.review.key
    assert restored.review.reference == keeper and restored.review.status == "reviewed"
    assert restored.review.choices == {
        member.path: "keep" if member.path == keeper else "bin" for member in family.members
    }
    assert restored_repo.get(left.review.key) == replace(before_left, superseded_by=family.review.key)
    assert restored_repo.get(right.review.key) == replace(before_right, superseded_by=family.review.key)
    assert family.review.key != left.review.key != right.review.key
    reopened.close()


def test_family_review_invalid_inputs_and_outsider_leave_choices_unchanged(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    family = repository.get_or_create_family_review([left, right])
    changed = replace(right.members[0], content_sha256="f" * 64)
    conflicting = replace(right, members=(changed, right.members[1]))
    exact = replace(left, review=replace(left.review, match_type="exact"))

    # Act / Assert
    with pytest.raises(KeyError):
        repository.set_family_keeper(family.review.key, "outsider")
    assert repository.get(left.review.key).superseded_by is None
    assert repository.get(right.review.key).superseded_by is None
    with pytest.raises(ValueError, match="family"):
        repository.set_family_keeper(left.review.key, left.members[0].path)
    with pytest.raises(ValueError, match="fingerprints"):
        repository.find_family_review([left, conflicting])
    with pytest.raises(ValueError, match="non-exact"):
        repository.get_or_create_family_review([exact])
    with pytest.raises(ValueError, match="at least two"):
        repository.find_family_review([replace(left, members=(left.members[0],))])
    assert repository.get(family.review.key) == family.review
    images.close()


def test_family_review_changed_snapshot_and_stale_edges_are_not_silently_accepted(
    tmp_path: Path,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    family = repository.get_or_create_family_review([left, right])
    repository.set_family_keeper(family.review.key, left.members[0].path)
    changed = replace(right.members[1], sidecar_sha256="a" * 64)
    changed_right = replace(right, members=(right.members[0], changed))

    # Act / Assert
    assert repository.find_family_review([left, changed_right]) is None
    stale = repository.find_family_review([left, replace(right, stale=True)])
    assert stale is not None and stale.stale
    replacement = repository.get_or_create_family_review([left, changed_right])
    assert replacement.review.key != family.review.key
    assert set(replacement.review.choices.values()) == {"undecided"}
    assert review_group_key("visual", family.members, scope="family") == review_group_key(
        "likely", tuple(reversed(family.members)), scope="family"
    )
    images.close()


def test_family_review_keep_skip_and_reset_remain_available(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    family = repository.get_or_create_family_review([left, right])
    repository.set_family_keeper(family.review.key, left.members[0].path)

    # Act / Assert
    kept = repository.keep_all(family.review.key)
    assert kept.status == "kept_all" and set(kept.choices.values()) == {"keep"}
    assert repository.skip(family.review.key).status == "skipped"
    reset = repository.reset([family.review.key])[0]
    assert reset.status == "pending" and set(reset.choices.values()) == {"undecided"}
    images.close()


@pytest.mark.parametrize("action", ["keeper", "keep_all", "skip", "reset"])
def test_family_action_supersedes_original_reviews_without_changing_decisions(
    tmp_path: Path, action: str,
) -> None:
    # Arrange
    db_path = tmp_path / "index.db"
    images = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    for edge in (left, right):
        repository.set_choice(edge.review.key, edge.members[0].path, "keep")
        repository.set_choice(edge.review.key, edge.members[1].path, "bin")
    originals = [repository.get(edge.review.key) for edge in (left, right)]
    scan_id = repository.start_scan("scope")
    repository.add_scan_group(scan_id, right.review.key)
    evidence = VisualPairEvidence(1, 2, 0.02, "crop", "full", "test", 7)
    repository.save_visual_pair(scan_id, right.review.key, evidence)
    family = repository.get_or_create_family_review([left, right])
    assert all(repository.get(edge.review.key).superseded_by is None for edge in (left, right))
    images.close()

    # Act
    reopened = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(reopened)
    if action == "keeper":
        repository.set_family_keeper(family.review.key, left.members[0].path)
    elif action == "keep_all":
        repository.keep_all(family.review.key)
    elif action == "skip":
        repository.skip(family.review.key)
    else:
        repository.reset([family.review.key])
    reopened.close()

    # Assert
    reopened = ImageIndexRepository(db_path, key="")
    repository = DuplicateReviewRepository(reopened)
    for original in originals:
        assert repository.get(original.key) == replace(original, superseded_by=family.review.key)
    assert repository.get(family.review.key).superseded_by is None
    assert repository.scan_groups(scan_id)[0].evidence == evidence
    repository.reset([left.review.key])
    reset = repository.get(left.review.key)
    assert reset.superseded_by == family.review.key
    assert reset.status == "pending" and set(reset.choices.values()) == {"undecided"}
    reopened.close()


@pytest.mark.parametrize("action", ["keeper", "keep_all", "skip", "reset", "set_choice"])
def test_family_action_invalidates_overlapping_family_until_explicit_reactivation(
    tmp_path: Path, action: str,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    full = repository.get_or_create_family_review([left, right])
    old_plan = repository.set_family_keeper(full.review.key, left.members[0].path)
    subset = repository.get_or_create_family_review([left])
    assert repository.find_family_review([left, right]) is not None

    # Act
    if action == "keeper":
        repository.set_family_keeper(subset.review.key, left.members[0].path)
    elif action == "keep_all":
        repository.keep_all(subset.review.key)
    elif action == "skip":
        repository.skip(subset.review.key)
    elif action == "reset":
        repository.reset([subset.review.key])
    else:
        repository.set_choice(subset.review.key, left.members[0].path, "keep")

    # Assert
    assert repository.find_family_review([left, right]) is None
    assert repository.get(full.review.key) == replace(old_plan, superseded_by=subset.review.key)
    archived = repository.get_or_create_family_review([left, right])
    assert archived.review.superseded_by == subset.review.key
    repository.set_family_keeper(archived.review.key, left.members[0].path)
    assert repository.find_family_review([left, right]) is not None
    assert repository.get(subset.review.key).superseded_by == full.review.key
    images.close()


@pytest.mark.parametrize("scope", ["exact", "family"])
def test_reference_choices_independent_actions_preserve_prior_choices(
    tmp_path: Path, scope: str,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    if scope == "exact":
        members = _members(tmp_path) + [ReviewFile(str(tmp_path / "third.jpg"), "d" * 64, None)]
        group = repository.get_or_create("exact", members, members[0].path)
    else:
        left, right = _family_edges(repository, tmp_path)
        members = [left.members[0], left.members[1], right.members[1]]
        group = repository.get_or_create_family_review([left, right]).review
    a, b, c = (member.path for member in members)

    # Act / Assert
    first = repository.set_reference_choice(group.key, b, "bin")
    assert first.status == "pending" and first.choices == {a: "keep", b: "bin", c: "undecided"}
    second = repository.set_reference_choice(group.key, c, "bin")
    assert second.status == "reviewed" and second.choices == {a: "keep", b: "bin", c: "bin"}
    third = repository.set_reference_choice(group.key, c, "keep")
    assert third.status == "reviewed" and third.choices == {a: "keep", b: "bin", c: "keep"}
    images.close()


@pytest.mark.parametrize("scope", ["exact", "family"])
def test_reference_choice_invalid_action_rolls_back_without_superseding(
    tmp_path: Path, scope: str,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    if scope == "exact":
        members = _members(tmp_path)
        group = repository.get_or_create("exact", members, members[0].path)
        source_keys: list[str] = []
    else:
        left, right = _family_edges(repository, tmp_path)
        group = repository.get_or_create_family_review([left, right]).review
        source_keys = [left.review.key, right.review.key]

    # Act / Assert
    with pytest.raises(ValueError, match="[Rr]eference"):
        repository.set_reference_choice(group.key, group.reference, "bin")
    with pytest.raises(ValueError, match="[Rr]eference"):
        repository.set_reference_choice(group.key, group.reference, "undecided")
    with pytest.raises(KeyError):
        repository.set_reference_choice(group.key, "outsider", "bin")
    with pytest.raises(KeyError):
        repository.set_kept_reference(group.key, "outsider")
    assert repository.get(group.key) == group
    assert all(repository.get(key).superseded_by is None for key in source_keys)
    images.close()


@pytest.mark.parametrize("scope", ["exact", "family"])
def test_kept_reference_change_preserves_choices_and_allows_previous_reference_bin(
    tmp_path: Path, scope: str,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    if scope == "exact":
        members = _members(tmp_path) + [ReviewFile(str(tmp_path / "third.jpg"), "d" * 64, None)]
        group = repository.get_or_create("exact", members, members[0].path)
    else:
        left, right = _family_edges(repository, tmp_path)
        members = [left.members[0], left.members[1], right.members[1]]
        group = repository.get_or_create_family_review([left, right]).review
    a, b, c = (member.path for member in members)
    repository.set_reference_choice(group.key, b, "bin")
    repository.set_reference_choice(group.key, c, "bin")

    # Act / Assert
    changed = repository.set_kept_reference(group.key, c)
    assert changed.reference == c and changed.choices == {a: "keep", b: "bin", c: "keep"}
    binned = repository.set_reference_choice(group.key, a, "bin")
    assert binned.choices == {a: "bin", b: "bin", c: "keep"}
    assert binned.status == "reviewed"
    images.close()


@pytest.mark.parametrize("action", ["choice", "reference"])
def test_skipped_reference_plan_new_action_clears_old_bins(tmp_path: Path, action: str) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path) + [ReviewFile(str(tmp_path / "third.jpg"), "d" * 64, None)]
    a, b, c = (member.path for member in members)
    group = repository.get_or_create("exact", members, a)
    repository.set_reference_choice(group.key, b, "bin")
    repository.set_reference_choice(group.key, c, "bin")
    repository.skip(group.key)

    # Act
    if action == "choice":
        result = repository.set_reference_choice(group.key, b, "keep")
        expected = {a: "keep", b: "keep", c: "undecided"}
    else:
        result = repository.set_kept_reference(group.key, c)
        expected = {a: "undecided", b: "undecided", c: "keep"}

    # Assert
    assert result.status == "pending" and result.choices == expected
    images.close()


@pytest.mark.parametrize("action", ["choice", "reference"])
def test_superseded_family_reference_action_clears_old_bins_and_supersedes_sources(
    tmp_path: Path, action: str,
) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)
    a, b, c = left.members[0].path, left.members[1].path, right.members[1].path
    full = repository.get_or_create_family_review([left, right]).review
    repository.set_reference_choice(full.key, b, "bin")
    repository.set_reference_choice(full.key, c, "bin")
    subset = repository.get_or_create_family_review([left]).review
    repository.set_reference_choice(subset.key, b, "keep")
    assert repository.get(full.key).superseded_by == subset.key

    # Act
    if action == "choice":
        result = repository.set_reference_choice(full.key, b, "keep")
        expected = {a: "keep", b: "keep", c: "undecided"}
    else:
        result = repository.set_kept_reference(full.key, c)
        expected = {a: "undecided", b: "undecided", c: "keep"}

    # Assert
    assert result.status == "pending" and result.choices == expected
    assert result.superseded_by is None
    assert repository.get(subset.key).superseded_by == full.key
    assert all(repository.get(edge.review.key).superseded_by == full.key for edge in (left, right))
    images.close()


def test_family_review_reference_uses_anchor_and_preserves_user_selection(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    left, right = _family_edges(repository, tmp_path)

    # Act / Assert
    family = repository.get_or_create_family_review([right, left])
    assert family.review.reference == right.review.reference
    assert set(family.review.choices.values()) == {"undecided"}
    selected = repository.set_kept_reference(family.review.key, left.members[0].path)
    restored = repository.get_or_create_family_review([right, left])
    assert restored.review.reference == selected.reference
    images.close()


def test_kept_reference_unchanged_keep_all_preserves_kept_all_status(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = DuplicateReviewRepository(images)
    members = _members(tmp_path)
    group = repository.get_or_create("exact", members, members[0].path)
    repository.keep_all(group.key)

    # Act / Assert
    assert repository.set_kept_reference(group.key, members[1].path).status == "kept_all"
    assert repository.set_reference_choice(group.key, members[0].path, "keep").status == "kept_all"
    images.close()

from __future__ import annotations

import os
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

import sqlcipher3

from ..data.duplicate_review_repository import (
    DuplicateReviewRepository,
    ReviewFile,
    ReviewChoice,
    ReviewGroup,
    review_group_key,
)
from ..data.recycle_bin_repository import RecycleBinRepository
from ..i18n import _
from ..tagging.sidecar_repository import FilesystemSidecarRepository
from .exact_duplicates import FileIdentity, fingerprint_file
from .recycle_bin_storage import RecycleBinStorage

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DuplicateApplyGroup:
    key: str
    members: tuple[ReviewFile, ...]
    expected_choices: tuple[tuple[str, ReviewChoice], ...] | None = None


@dataclass(frozen=True)
class DuplicateApplyFailure:
    group_key: str
    path: str
    message: str
    entry_id: str | None = None


@dataclass(frozen=True)
class DuplicateApplyResult:
    batch_id: str
    moved: tuple[tuple[str, str], ...]
    failures: tuple[DuplicateApplyFailure, ...]
    canceled: bool
    warnings: tuple[str, ...] = ()


def _identity_and_hash(
    member: ReviewFile, cancel_check: Callable[[], bool],
) -> tuple[FileIdentity, FileIdentity | None]:
    path = Path(member.path)
    identity, digest = fingerprint_file(path, cancel_check=cancel_check)
    if digest != member.content_sha256:
        raise ValueError(_("Image changed since review: {path}").format(path=path))
    sidecar = FilesystemSidecarRepository.sidecar_path(path)
    if member.sidecar_sha256 is None:
        try:
            sidecar.lstat()
        except FileNotFoundError:
            return identity, None
        raise ValueError(_("Sidecar appeared since review: {path}").format(path=sidecar))
    sidecar_identity, sidecar_digest = fingerprint_file(sidecar, cancel_check=cancel_check)
    if sidecar_digest != member.sidecar_sha256:
        raise ValueError(_("Sidecar changed since review: {path}").format(path=sidecar))
    return identity, sidecar_identity


class DuplicateApplyService:
    """Apply reviewed choices without allowing overlapping groups to lose keepers."""

    def __init__(
        self,
        reviews: DuplicateReviewRepository,
        repository: RecycleBinRepository,
        storage: RecycleBinStorage,
    ) -> None:
        self._reviews = reviews
        self._repository = repository
        self._storage = storage

    def retry(
        self, requested: DuplicateApplyGroup, entry_id: str,
        *, cancel_check: Callable[[], bool] | None = None,
    ) -> DuplicateApplyResult:
        canceled = cancel_check or (lambda: False)
        entry = self._repository.get_entry(entry_id)
        failures: list[DuplicateApplyFailure] = []
        moved: list[tuple[str, str]] = []
        try:
            review = self._reviews.get(requested.key)
            if review.superseded_by is not None:
                raise ValueError(_("This review was superseded by a family review"))
            if review_group_key(
                review.match_type, requested.members, scope=review.scope,
            ) != requested.key:
                raise ValueError(_("The reviewed group fingerprints do not match"))
            if requested.expected_choices is not None and (
                dict(requested.expected_choices) != review.choices
                or len(requested.expected_choices) != len(review.choices)
            ):
                raise ValueError(_("Review choices changed since confirmation"))
            if review.status != "reviewed" or "undecided" in review.choices.values():
                raise ValueError(_("Complete the group review before retrying"))
            members = {member.path: member for member in requested.members}
            target = members.get(entry.original_path)
            if (
                entry.source != "duplicates" or entry.state not in ("staging", "prepared")
                or target is None or review.choices.get(entry.original_path) != "bin"
                or entry.expected_image_sha256 != target.content_sha256
                or entry.expected_sidecar_sha256 != target.sidecar_sha256
            ):
                raise ValueError(_("Entry does not match the reviewed duplicate removal"))
            keepers = [members[path] for path, choice in review.choices.items() if choice == "keep"]
            if not keepers:
                raise ValueError(_("At least one file must be kept"))
            completed = {
                item.original_path for item in self._repository.list_entries()
                if item.batch_id == entry.batch_id and item.state == "binned"
            }
            for member in requested.members:
                if member.path != entry.original_path and member.path not in completed:
                    _identity_and_hash(member, canceled)
            if self._reviews.get(requested.key) != review:
                raise ValueError(_("Review choices changed before retrying"))
            if canceled():
                return DuplicateApplyResult(entry.batch_id, (), (), True)
            if entry.state == "staging":
                self._storage.prepare(entry.id, cancel_check=canceled)

            def keeper_check() -> bool:
                if canceled() or self._reviews.get(requested.key) != review:
                    return False
                for keeper in keepers:
                    try:
                        _identity_and_hash(keeper, canceled)
                    except (OSError, ValueError):
                        continue
                    return True
                return False

            if not canceled():
                self._storage.move_prepared(entry.id, keeper_check=keeper_check)
                moved.append((entry.id, entry.original_path))
            else:
                self._repository.record_error(entry.id, _("Canceled before moving the original"))
        except Exception as exc:  # noqa: BLE001 — expose retry failures
            if not (isinstance(exc, InterruptedError) and canceled()):
                _log.exception("Could not retry reviewed duplicate %s", entry.original_path)
                failures.append(DuplicateApplyFailure(
                    requested.key, entry.original_path, f"{type(exc).__name__}: {exc}", entry.id,
                ))
        return DuplicateApplyResult(entry.batch_id, tuple(moved), tuple(failures), canceled())

    def apply(
        self,
        groups: list[DuplicateApplyGroup],
        *,
        retention: timedelta | None,
        cancel_check: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> DuplicateApplyResult:
        canceled = cancel_check or (lambda: False)
        batch_id = uuid4().hex
        moved: list[tuple[str, str]] = []
        failures: list[DuplicateApplyFailure] = []
        valid: list[tuple[DuplicateApplyGroup, ReviewGroup]] = []
        seen_keys: set[str] = set()
        for requested in groups:
            try:
                if requested.key in seen_keys:
                    raise ValueError(_("Duplicate group was requested more than once"))
                seen_keys.add(requested.key)
                review = self._reviews.get(requested.key)
                if review.superseded_by is not None:
                    raise ValueError(_("This review was superseded by a family review"))
                if review_group_key(
                    review.match_type, requested.members, scope=review.scope,
                ) != requested.key:
                    raise ValueError(_("The reviewed group fingerprints do not match"))
                if requested.expected_choices is not None and (
                    dict(requested.expected_choices) != review.choices
                    or len(requested.expected_choices) != len(review.choices)
                ):
                    raise ValueError(_("Review choices changed since confirmation"))
                if review.status != "reviewed" or "undecided" in review.choices.values():
                    raise ValueError(_("Complete the group review before moving files"))
                if "keep" not in review.choices.values():
                    raise ValueError(_("At least one file must be kept"))
                valid.append((requested, review))
            except (KeyError, ValueError) as exc:
                failures.append(DuplicateApplyFailure(requested.key, "", str(exc)))

        target_groups: dict[str, dict[str, str]] = {}
        keeper_groups: dict[str, dict[str, str]] = {}
        for requested, review in valid:
            for path, choice in review.choices.items():
                canonical = os.path.normcase(os.path.abspath(path))
                destination = target_groups if choice == "bin" else keeper_groups
                destination.setdefault(canonical, {})[requested.key] = path
        conflicts: dict[str, list[DuplicateApplyFailure]] = {}
        for canonical, targets in target_groups.items():
            keeper_paths = keeper_groups.get(canonical, {})
            if keeper_paths:
                message = _(
                    "This file is kept in one group and marked for the Recycle Bin in another. "
                    "Change the choices or skip one of the overlapping groups, then apply again."
                )
            elif len(targets) > 1:
                message = _(
                    "This file is marked for the Recycle Bin in more than one group. "
                    "Leave it marked in only one group and skip the other groups that mark it, "
                    "then apply again."
                )
            else:
                continue
            for key, path in (targets | keeper_paths).items():
                conflicts.setdefault(key, []).append(DuplicateApplyFailure(key, path, message))

        for index, (requested, review) in enumerate(valid):
            if on_progress is not None:
                on_progress(index, len(valid))
            if canceled():
                break
            if requested.key in conflicts:
                failures.extend(conflicts[requested.key])
                continue
            members = {member.path: member for member in requested.members}
            try:
                snapshots = {
                    member.path: _identity_and_hash(member, canceled)
                    for member in requested.members
                }
                if self._reviews.get(requested.key) != review:
                    raise ValueError(_("Review choices changed before applying"))
            except Exception as exc:  # noqa: BLE001 — preserve and report partial results
                if canceled():
                    break
                _log.exception("Could not validate duplicate group %s", requested.key)
                failures.append(DuplicateApplyFailure(
                    requested.key, "", f"{type(exc).__name__}: {exc}",
                ))
                if not isinstance(exc, (OSError, ValueError)):
                    return DuplicateApplyResult(batch_id, tuple(moved), tuple(failures), canceled())
                continue
            keepers = [members[path] for path, choice in review.choices.items() if choice == "keep"]

            def keeper_check() -> bool:
                if canceled() or self._reviews.get(requested.key) != review:
                    return False
                for keeper in keepers:
                    try:
                        _identity_and_hash(keeper, canceled)
                    except (OSError, ValueError):
                        continue
                    return True
                return False

            for path, choice in review.choices.items():
                if choice != "bin":
                    continue
                if canceled():
                    break
                entry_id: str | None = None
                try:
                    member = members[path]
                    image_identity, sidecar_identity = snapshots[path]
                    entry = self._repository.create_entry(
                        Path(path), batch_id=batch_id, source="duplicates",
                        image_size=image_identity.size,
                        sidecar_size=sidecar_identity.size if sidecar_identity else None,
                        removed_at=datetime.now(timezone.utc), retention=retention,
                        expected_image_sha256=member.content_sha256,
                        expected_sidecar_sha256=member.sidecar_sha256,
                    )
                    entry_id = entry.id
                    self._storage.prepare(entry.id, cancel_check=canceled)
                    if canceled():
                        self._repository.record_error(entry.id, _("Canceled before moving the original"))
                        break
                    self._storage.move_prepared(entry.id, keeper_check=keeper_check)
                    moved.append((entry.id, path))
                except Exception as exc:  # noqa: BLE001 — preserve and report partial results
                    if isinstance(exc, InterruptedError) and canceled():
                        break
                    _log.exception("Could not move reviewed duplicate %s", path)
                    failures.append(DuplicateApplyFailure(
                        requested.key, path, f"{type(exc).__name__}: {exc}", entry_id,
                    ))
                    if isinstance(exc, sqlcipher3.DatabaseError) or not isinstance(
                        exc, (OSError, ValueError, RuntimeError)
                    ):
                        return DuplicateApplyResult(
                            batch_id, tuple(moved), tuple(failures), canceled(),
                        )
                    break
        if on_progress is not None and not canceled():
            on_progress(len(valid), len(valid))
        return DuplicateApplyResult(batch_id, tuple(moved), tuple(failures), canceled())

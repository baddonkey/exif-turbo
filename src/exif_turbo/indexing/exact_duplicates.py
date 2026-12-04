from __future__ import annotations

import hashlib
import os
import stat
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from ..i18n import _


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int | None

    @classmethod
    def from_stat(cls, value: os.stat_result) -> FileIdentity:
        return cls(
            value.st_dev,
            value.st_ino,
            value.st_size,
            value.st_mtime_ns,
            None if os.name == "nt" else value.st_ctime_ns,
        )


@dataclass(frozen=True)
class ExactMatch:
    path: Path
    identity: FileIdentity


@dataclass(frozen=True)
class ExactDuplicateGroup:
    sha256: str
    members: tuple[ExactMatch, ...]


@dataclass(frozen=True)
class ScanIssue:
    path: Path
    message: str


@dataclass(frozen=True)
class ExactDuplicateScan:
    groups: tuple[ExactDuplicateGroup, ...]
    issues: tuple[ScanIssue, ...]
    canceled: bool


class _FileChangedError(Exception):
    pass


class _ScanCanceled(Exception):
    pass


def _hash_file(
    path: Path,
    expected: FileIdentity,
    cancel_check: Callable[[], bool],
) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if FileIdentity.from_stat(os.fstat(stream.fileno())) != expected:
            raise _FileChangedError(_("File changed before hashing"))
        while True:
            if cancel_check():
                raise _ScanCanceled
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        if FileIdentity.from_stat(os.fstat(stream.fileno())) != expected:
            raise _FileChangedError(_("File changed while hashing"))
    if FileIdentity.from_stat(path.stat()) != expected:
        raise _FileChangedError(_("File changed while hashing"))
    return digest.hexdigest()


def fingerprint_file(
    path: Path, *, cancel_check: Callable[[], bool] | None = None,
) -> tuple[FileIdentity, str]:
    """Hash a regular file and reject changes observed during the read."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(_("Not a regular file: {path}").format(path=path))
    identity = FileIdentity.from_stat(info)
    try:
        checksum = _hash_file(path, identity, cancel_check or (lambda: False))
    except _FileChangedError as exc:
        raise ValueError(_("File changed while hashing: {path}").format(path=path)) from exc
    except _ScanCanceled as exc:
        raise InterruptedError(_("File hashing canceled")) from exc
    if FileIdentity.from_stat(path.lstat()) != identity:
        raise ValueError(_("File changed while hashing: {path}").format(path=path))
    return identity, checksum


def find_exact_duplicates(
    paths: Iterable[Path],
    *,
    cancel_check: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_group: Callable[[ExactDuplicateGroup], None] | None = None,
    on_size_progress: Callable[[int, int], None] | None = None,
    cached_hash: Callable[[ExactMatch], str | None] | None = None,
    on_hash: Callable[[ExactMatch, str], None] | None = None,
) -> ExactDuplicateScan:
    """Find byte-identical files without modifying them.

    Only complete size buckets produce groups. File identities are snapshots,
    not authorization to modify a file; callers must revalidate its full
    content before use. Windows ctime is not a reliable change timestamp.

    ``cached_hash`` may return a previously computed digest for a candidate;
    the caller is responsible for validating that the cached digest still
    matches the candidate's identity. ``on_hash`` reports every digest this
    scan computed itself, so callers can persist them for later reuse.
    """
    canceled = cancel_check or (lambda: False)
    buckets: dict[int, list[ExactMatch]] = defaultdict(list)
    groups: list[ExactDuplicateGroup] = []
    issues: list[ScanIssue] = []
    seen: set[str] = set()
    path_list = list(paths)

    for index, path in enumerate(path_list):
        if on_size_progress is not None:
            on_size_progress(index, len(path_list))
        if canceled():
            return ExactDuplicateScan(tuple(groups), tuple(issues), True)
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        try:
            info = path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(_("Not a regular file"))
            identity = FileIdentity.from_stat(info)
        except (OSError, ValueError) as exc:
            issues.append(ScanIssue(path, str(exc)))
            continue
        buckets[identity.size].append(ExactMatch(path, identity))
    if on_size_progress is not None:
        on_size_progress(len(path_list), len(path_list))

    candidates = [bucket for bucket in buckets.values() if len(bucket) > 1]
    total = sum(len(bucket) for bucket in candidates)
    done = 0
    if on_progress is not None:
        on_progress(done, total)
    for bucket in candidates:
        by_hash: dict[str, list[ExactMatch]] = defaultdict(list)
        for member in bucket:
            digest = cached_hash(member) if cached_hash is not None else None
            if digest is None:
                try:
                    digest = _hash_file(member.path, member.identity, canceled)
                except _ScanCanceled:
                    return ExactDuplicateScan(tuple(groups), tuple(issues), True)
                except (OSError, _FileChangedError) as exc:
                    issues.append(ScanIssue(member.path, str(exc)))
                else:
                    if on_hash is not None:
                        on_hash(member, digest)
            if digest is not None:
                by_hash[digest].append(member)
            done += 1
            if on_progress is not None:
                on_progress(done, total)
        for digest, members in by_hash.items():
            if len(members) > 1:
                group = ExactDuplicateGroup(digest, tuple(members))
                groups.append(group)
                if on_group is not None:
                    on_group(group)
    return ExactDuplicateScan(tuple(groups), tuple(issues), False)

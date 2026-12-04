from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from exif_turbo.indexing.exact_duplicates import ExactMatch, find_exact_duplicates


def test_find_exact_duplicates_renamed_copies_groups_by_content(tmp_path: Path) -> None:
    # Arrange
    original = tmp_path / "original.jpg"
    copy = tmp_path / "exports" / "renamed.jpg"
    different = tmp_path / "different.jpg"
    copy.parent.mkdir()
    original.write_bytes(b"same contents")
    copy.write_bytes(b"same contents")
    different.write_bytes(b"other content")

    # Act
    result = find_exact_duplicates([original, copy, different, original])

    # Assert
    assert not result.canceled
    assert not result.issues
    assert len(result.groups) == 1
    assert [member.path for member in result.groups[0].members] == [original, copy]


def test_find_exact_duplicates_unreadable_path_reports_issue(tmp_path: Path) -> None:
    # Arrange
    missing = tmp_path / "missing.jpg"
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    first.write_bytes(b"image")
    second.write_bytes(b"image")

    # Act
    result = find_exact_duplicates([missing, first, second])

    # Assert
    assert [issue.path for issue in result.issues] == [missing]
    assert len(result.groups) == 1


def test_find_exact_duplicates_changed_file_is_excluded(tmp_path: Path) -> None:
    # Arrange
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    first.write_bytes(b"image")
    second.write_bytes(b"image")

    def change_file(done: int, total: int) -> None:
        if done == 0:
            second.write_bytes(b"other")
            os.utime(second, ns=(1, 1))

    # Act
    result = find_exact_duplicates([first, second], on_progress=change_file)

    # Assert
    assert not result.groups
    assert [issue.path for issue in result.issues] == [second]


def test_find_exact_duplicates_file_changed_during_hash_is_excluded(
    tmp_path: Path,
) -> None:
    # Arrange
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    content = b"a" * (1024 * 1024 + 1)
    first.write_bytes(content)
    second.write_bytes(content)
    checks = 0

    def change_during_scan() -> bool:
        nonlocal checks
        checks += 1
        if checks == 4:
            with first.open("r+b") as stream:
                stream.write(b"b")
            os.utime(first, ns=(1, 1))
        return False

    # Act
    result = find_exact_duplicates([first, second], cancel_check=change_during_scan)

    # Assert
    assert not result.groups
    assert [issue.path for issue in result.issues] == [first]


@pytest.mark.skipif(os.name != "nt", reason="Windows path and handle ctime may differ")
def test_find_exact_duplicates_windows_stale_path_ctime_still_finds_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    first.write_bytes(b"image")
    second.write_bytes(b"image")
    real_fstat = os.fstat

    def handle_stat(fd: int) -> SimpleNamespace:
        info = real_fstat(fd)
        return SimpleNamespace(
            st_dev=info.st_dev, st_ino=info.st_ino, st_size=info.st_size,
            st_mtime_ns=info.st_mtime_ns, st_ctime_ns=info.st_ctime_ns + 1,
        )

    monkeypatch.setattr(os, "fstat", handle_stat)

    # Act
    result = find_exact_duplicates([first, second])

    # Assert
    assert not result.issues
    assert len(result.groups) == 1


def test_find_exact_duplicates_canceled_bucket_is_not_published(tmp_path: Path) -> None:
    # Arrange
    first = tmp_path / "first.jpg"
    second = tmp_path / "second.jpg"
    first.write_bytes(b"image")
    second.write_bytes(b"image")
    done_count = 0

    def progress(done: int, total: int) -> None:
        nonlocal done_count
        done_count = done

    # Act
    result = find_exact_duplicates(
        [first, second],
        cancel_check=lambda: done_count == 1,
        on_progress=progress,
    )

    # Assert
    assert result.canceled
    assert not result.groups


def test_find_exact_duplicates_reports_size_check_progress_before_hashing(tmp_path: Path) -> None:
    # Arrange
    paths = []
    for name, content in (("a.jpg", b"same"), ("b.jpg", b"same"), ("c.jpg", b"other!")):
        path = tmp_path / name
        path.write_bytes(content)
        paths.append(path)
    events: list[tuple[str, int, int]] = []

    # Act
    find_exact_duplicates(
        paths,
        on_size_progress=lambda done, total: events.append(("sizes", done, total)),
        on_progress=lambda done, total: events.append(("exact", done, total)),
    )

    # Assert
    assert events[:4] == [("sizes", 0, 3), ("sizes", 1, 3), ("sizes", 2, 3), ("sizes", 3, 3)]
    assert events[4:] == [("exact", 0, 2), ("exact", 1, 2), ("exact", 2, 2)]


def test_find_exact_duplicates_trusts_cached_hashes_and_reports_computed_ones(
    tmp_path: Path,
) -> None:
    # Arrange
    cached_file = tmp_path / "cached.jpg"
    fresh_file = tmp_path / "fresh.jpg"
    cached_file.write_bytes(b"same-bytes")
    fresh_file.write_bytes(b"same-bytes")
    expected_digest = hashlib.sha256(b"same-bytes").hexdigest()
    cache_queries: list[str] = []
    computed: dict[str, str] = {}

    def cached_hash(match: ExactMatch) -> str | None:
        cache_queries.append(str(match.path))
        return expected_digest if match.path == cached_file else None

    # Act
    result = find_exact_duplicates(
        [cached_file, fresh_file],
        cached_hash=cached_hash,
        on_hash=lambda match, digest: computed.__setitem__(str(match.path), digest),
    )

    # Assert
    assert len(result.groups) == 1
    assert result.groups[0].sha256 == expected_digest
    assert set(cache_queries) == {str(cached_file), str(fresh_file)}
    assert computed == {str(fresh_file): expected_digest}

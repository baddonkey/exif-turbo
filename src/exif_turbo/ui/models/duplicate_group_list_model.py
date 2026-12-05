from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Callable, Sequence

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Qt, Signal, Slot

from ...data.duplicate_review_repository import ReviewStatus, SavedReviewGroup
from ...models.duplicate_family import DuplicateFamilyIndex
from .search_list_model import _extract_display


class DuplicateGroupListModel(QAbstractListModel):
    """Exact groups and connected non-exact families, paged as the user scrolls.

    Original review groups stay intact in memory. Only representative-card
    details are loaded lazily, one page at a time, through the reference loader.
    """

    PAGE_SIZE = 100
    countChanged = Signal()
    filtersChanged = Signal()

    GroupKeyRole = Qt.ItemDataRole.UserRole + 1
    MatchTypeRole = Qt.ItemDataRole.UserRole + 2
    StatusRole = Qt.ItemDataRole.UserRole + 3
    FileCountRole = Qt.ItemDataRole.UserRole + 4
    ReferenceRole = Qt.ItemDataRole.UserRole + 5
    StaleRole = Qt.ItemDataRole.UserRole + 6
    FilenameRole = Qt.ItemDataRole.UserRole + 7
    DateRole = Qt.ItemDataRole.UserRole + 8
    DimensionsRole = Qt.ItemDataRole.UserRole + 9
    FileSizeRole = Qt.ItemDataRole.UserRole + 10
    FamilyRole = Qt.ItemDataRole.UserRole + 11
    MatchCountRole = Qt.ItemDataRole.UserRole + 12
    PendingCountRole = Qt.ItemDataRole.UserRole + 13
    StaleCountRole = Qt.ItemDataRole.UserRole + 14

    def __init__(self) -> None:
        super().__init__()
        self._groups: list[SavedReviewGroup] = []
        self._positions: dict[str, int] = {}
        self._families = DuplicateFamilyIndex()
        self._family_reviews: dict[str, SavedReviewGroup] = {}
        self._matched_paths: set[str] = set()
        self._exact_count = 0
        self._visible: list[SavedReviewGroup] = []
        self._keys: set[str] = set()
        self._match_type = ""
        self._pending_only = False
        self._reference_data: dict[str, tuple[str, str, str, int]] = {}
        self._loaded = 0
        self._reference_loader: Callable[[Sequence[SavedReviewGroup]], None] | None = None

    def roleNames(self) -> dict[int, bytes]:
        return {
            self.GroupKeyRole: b"groupKey",
            self.MatchTypeRole: b"matchType",
            self.StatusRole: b"reviewStatus",
            self.FileCountRole: b"fileCount",
            self.ReferenceRole: b"referencePath",
            self.StaleRole: b"stale",
            self.FilenameRole: b"referenceFilename",
            self.DateRole: b"referenceDate",
            self.DimensionsRole: b"referenceDimensions",
            self.FileSizeRole: b"referenceSize",
            self.FamilyRole: b"isFamily",
            self.MatchCountRole: b"matchCount",
            self.PendingCountRole: b"pendingCount",
            self.StaleCountRole: b"staleCount",
        }

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self._loaded

    def canFetchMore(self, parent: QModelIndex = QModelIndex()) -> bool:
        return not parent.isValid() and self._loaded < len(self._visible)

    def fetchMore(self, parent: QModelIndex = QModelIndex()) -> None:
        if self.canFetchMore(parent):
            self._load_rows(min(len(self._visible), self._loaded + self.PAGE_SIZE))

    @Slot()
    def loadMore(self) -> None:
        """Page in the next rows; QML ListView does not call fetchMore while scrolling."""
        self.fetchMore()

    @Property(int, notify=countChanged)
    def visibleCount(self) -> int:
        return len(self._visible)

    @Property(int, notify=countChanged)
    def totalCount(self) -> int:
        return self._exact_count + len(self._families)

    @Property(int, notify=countChanged)
    def familyCount(self) -> int:
        return len(self._families)

    @Property(int, notify=countChanged)
    def exactCount(self) -> int:
        return self._exact_count

    @Property(int, notify=countChanged)
    def matchCount(self) -> int:
        return len(self._groups) - self._exact_count

    @Property(int, notify=countChanged)
    def matchedFileCount(self) -> int:
        return len(self._matched_paths)

    def set_reference_loader(self, loader: Callable[[Sequence[SavedReviewGroup]], None] | None) -> None:
        """Install the callback that loads card details for groups about to be shown."""
        self._reference_loader = loader

    def _load_references(self, groups: Sequence[SavedReviewGroup]) -> None:
        if self._reference_loader is not None and groups:
            self._reference_loader(groups)

    def _load_rows(self, end: int) -> None:
        if end <= self._loaded:
            return
        self._load_references(self._visible[self._loaded:end])
        self.beginInsertRows(QModelIndex(), self._loaded, end - 1)
        self._loaded = end
        self.endInsertRows()

    def _reset_visible(self, loaded: int) -> None:
        self._visible = self._filtered_groups()
        self._loaded = min(len(self._visible), loaded)
        self._load_references(self._visible[:self._loaded])

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < self._loaded:
            return None
        group = self._visible[index.row()]
        family = (
            self._families.family(group.review.key)
            if group.review.match_type != "exact" else None
        )
        family_review = self.family_review(group.review.key)
        status = self.review_status(group)
        reference = (family_review or group).review.reference
        filename, date, dimensions, size = self._reference_data.get(
            reference, (Path(reference).name, "", "", 0)
        )
        return {
            self.GroupKeyRole: group.review.key,
            self.MatchTypeRole: group.review.match_type,
            self.StatusRole: status,
            self.FileCountRole: len(family.paths) if family else len(group.members),
            self.ReferenceRole: reference,
            self.StaleRole: bool(family.stale_count) if family else group.stale,
            self.FilenameRole: filename,
            self.DateRole: date,
            self.DimensionsRole: dimensions,
            self.FileSizeRole: size,
            self.FamilyRole: family is not None,
            self.MatchCountRole: len(family.group_keys) if family else 1,
            self.PendingCountRole: family.pending_count if family else int(self._pending(group)),
            self.StaleCountRole: family.stale_count if family else int(group.stale),
        }.get(role)

    def clear_reference_data(self) -> None:
        self._reference_data.clear()

    def missing_reference_data(self, paths: Sequence[str]) -> list[str]:
        return list(dict.fromkeys(path for path in paths if path not in self._reference_data))

    def set_reference_data(self, rows: Sequence[tuple[int, str, str, str, int, float]]) -> None:
        for _image_id, path, filename, metadata, size, _mtime in rows:
            display = _extract_display(metadata)
            self._reference_data[path] = (filename, display["date"], display["dims"], size)

    def set_groups(self, groups: Sequence[SavedReviewGroup]) -> None:
        if len({group.review.key for group in groups}) != len(groups):
            raise ValueError("Duplicate review groups must have unique keys")
        self.beginResetModel()
        self._groups = list(groups)
        self._keys = {group.review.key for group in groups}
        self._positions = {group.review.key: index for index, group in enumerate(groups)}
        self._families = DuplicateFamilyIndex()
        self._family_reviews = {}
        self._matched_paths = set()
        self._exact_count = 0
        for group in groups:
            self._index_group(group)
        self._reset_visible(max(self.PAGE_SIZE, self._loaded))
        self.endResetModel()
        self.countChanged.emit()

    def add_group(self, group: SavedReviewGroup) -> None:
        if group.review.key in self._keys:
            raise ValueError("Duplicate review group was already published")
        self._positions[group.review.key] = len(self._groups)
        self._groups.append(group)
        self._keys.add(group.review.key)
        absorbed = self._index_group(group)
        if absorbed:
            self.beginResetModel()
            self._reset_visible(max(self.PAGE_SIZE, self._loaded))
            self.endResetModel()
        elif (
            group.review.match_type != "exact"
            and self._families.family(group.review.key).key != group.review.key
        ):
            anchor = self._families.family(group.review.key).key
            row = self.rowOf(anchor)
            if row >= 0:
                self.dataChanged.emit(self.index(row), self.index(row))
            elif self._matches(group) and not any(
                item.review.key == anchor for item in self._visible
            ):
                self.beginResetModel()
                self._reset_visible(max(self.PAGE_SIZE, self._loaded))
                self.endResetModel()
        elif self._matches(group):
            # Rows beyond the first page wait for fetchMore; scans publish
            # thousands of groups and each shown row costs an index lookup.
            fully_loaded = self._loaded == len(self._visible)
            self._visible.append(group)
            if fully_loaded and self._loaded < self.PAGE_SIZE:
                self._load_rows(self._loaded + 1)
        self.countChanged.emit()

    def update_group(self, group: SavedReviewGroup) -> None:
        """Replace one group in place, keeping the loaded rows and scroll position."""
        key = group.review.key
        position = self._positions.get(key)
        if position is None:
            raise KeyError(f"Duplicate review group not found: {key}")
        self._groups[position] = group
        if group.review.match_type != "exact":
            family_review = self.family_review(key)
            if family_review is not None:
                groups = self.family_groups(key)
                self._family_reviews[self.family_key(key)] = replace(
                    family_review, stale=any(item.stale for item in groups),
                )
                for item in groups:
                    self._families.update(
                        item.review.key, pending=self._pending(item), stale=item.stale,
                    )
            else:
                self._families.update(key, pending=self._pending(group), stale=group.stale)
            key = self.family_key(key)
            group = self.get_group(key)
            position = self._positions[key]
            visible = any(self._matches(item) for item in self.family_groups(key))
        else:
            visible = self._matches(group)
        row = next((index for index, existing in enumerate(self._visible) if existing.review.key == key), -1)
        if row >= 0 and visible:
            self._visible[row] = group
            if row < self._loaded:
                self._load_references([group])
                self.dataChanged.emit(self.index(row), self.index(row))
        elif row >= 0:
            if row < self._loaded:
                self.beginRemoveRows(QModelIndex(), row, row)
                del self._visible[row]
                self._loaded -= 1
                self.endRemoveRows()
            else:
                del self._visible[row]
        elif visible:
            row = sum(
                self._positions[existing.review.key] < position
                for existing in self._filtered_groups()
            )
            if row < self._loaded or self._loaded == len(self._visible):
                self._load_references([group])
                self.beginInsertRows(QModelIndex(), row, row)
                self._visible.insert(row, group)
                self._loaded += 1
                self.endInsertRows()
            else:
                self._visible.insert(row, group)
        self.countChanged.emit()

    def ensure_loaded(self, group_key: str) -> int:
        """Page in rows up to ``group_key`` and return its row, or -1 when filtered out."""
        group_key = self.family_key(group_key)
        for row, group in enumerate(self._visible):
            if group.review.key == group_key:
                self._load_rows(row + 1)
                return row
        return -1

    def remove_group(self, group_key: str) -> None:
        """Remove one exact group or an entire non-exact family without a reset."""
        groups = self.family_groups(group_key)
        key = self.family_key(group_key)
        keys = {group.review.key for group in groups}
        row = next(
            (index for index, group in enumerate(self._visible) if group.review.key == key), -1,
        )
        loaded = 0 <= row < self._loaded
        if loaded:
            self.beginRemoveRows(QModelIndex(), row, row)
        if row >= 0:
            del self._visible[row]
            if loaded:
                self._loaded -= 1
        self._groups = [group for group in self._groups if group.review.key not in keys]
        self._keys.difference_update(keys)
        self._positions = {group.review.key: index for index, group in enumerate(self._groups)}
        if groups[0].review.match_type == "exact":
            self._exact_count -= 1
        else:
            self._families.remove(key)
        self._family_reviews.pop(key, None)
        self._matched_paths = {member.path for group in self._groups for member in group.members}
        if loaded:
            self.endRemoveRows()
        self.countChanged.emit()

    def get_group(self, group_key: str) -> SavedReviewGroup:
        return self._groups[self._positions[group_key]]

    def all_groups(self) -> tuple[SavedReviewGroup, ...]:
        return tuple(self._groups)

    def family_review(self, group_key: str) -> SavedReviewGroup | None:
        return self._family_reviews.get(self.family_key(group_key))

    def set_family_review(self, group_key: str, review: SavedReviewGroup) -> None:
        self.set_family_reviews([(group_key, review)])

    def set_family_reviews(self, reviews: Sequence[tuple[str, SavedReviewGroup]]) -> None:
        families: list[tuple[str, SavedReviewGroup, list[SavedReviewGroup]]] = []
        for group_key, review in reviews:
            groups = self.family_groups(group_key)
            if groups[0].review.match_type == "exact" or review.review.scope != "family":
                raise ValueError("Family decisions require a separate non-exact family review")
            if review.review.superseded_by is not None:
                raise ValueError("A superseded family plan must be reviewed again")
            members = {member for group in groups for member in group.members}
            if members != set(review.members):
                raise ValueError("Family review fingerprints do not match its files")
            review = replace(review, stale=review.stale or any(group.stale for group in groups))
            families.append((self.family_key(group_key), review, groups))
        if not families:
            return
        self.beginResetModel()
        for key, review, groups in families:
            self._family_reviews[key] = review
            for group in groups:
                self._families.update(
                    group.review.key, pending=self._pending(group), stale=group.stale,
                )
        self._reset_visible(max(self.PAGE_SIZE, self._loaded))
        self.endResetModel()
        self.countChanged.emit()

    def action_groups(self) -> tuple[SavedReviewGroup, ...]:
        """Use one explicit family plan in place of its original pair decisions."""
        result: list[SavedReviewGroup] = []
        seen: set[str] = set()
        for group in self._groups:
            family_review = self.family_review(group.review.key)
            if group.review.match_type != "exact" and family_review is None:
                continue
            review = family_review or group
            if review.review.superseded_by is not None:
                continue
            if review.review.key not in seen:
                seen.add(review.review.key)
                result.append(review)
        return tuple(result)

    def review_status(self, group: SavedReviewGroup) -> ReviewStatus:
        family_review = self.family_review(group.review.key)
        if group.review.match_type != "exact" and family_review is None:
            return "pending"
        review = family_review or group
        return (
            "pending" if review.stale or review.review.superseded_by is not None
            else review.review.status
        )

    def next_visible_key(self, group_key: str) -> str:
        """Advance within a family before moving to the next visible review item."""
        group = self.get_group(group_key)
        if group.review.match_type != "exact":
            for candidate in self.family_groups(group_key):
                if (
                    candidate.review.key != group_key and self._matches(candidate)
                    and self.review_status(candidate) == "pending"
                ):
                    return candidate.review.key
            family_key = self.family_key(group_key)
            passed = False
            for row in self._filtered_groups():
                if row.review.key == family_key:
                    passed = True
                    continue
                if passed or self._positions[row.review.key] > self._positions[family_key]:
                    return self.visible_group_key(row.review.key)
            return ""
        keys = [group.review.key for group in self._groups]
        start = keys.index(group_key) + 1
        for group in self._groups[start:]:
            if self._matches(group):
                return group.review.key
        return ""

    @Slot(int, result=str)
    def groupKeyAt(self, row: int) -> str:
        return self._visible[row].review.key if 0 <= row < self._loaded else ""

    @Slot(str, result=int)
    def rowOf(self, group_key: str) -> int:
        if group_key not in self._keys:
            return -1
        group_key = self.family_key(group_key)
        for row, group in enumerate(self._visible[:self._loaded]):
            if group.review.key == group_key:
                return row
        return -1

    @Slot(str, bool)
    def setFilter(self, match_type: str, pending_only: bool) -> None:
        if match_type not in ("", "exact", "likely", "visual"):
            raise ValueError("Invalid duplicate match filter")
        self.beginResetModel()
        self._match_type = match_type
        self._pending_only = pending_only
        self._reset_visible(self.PAGE_SIZE)
        self.endResetModel()
        self.countChanged.emit()
        self.filtersChanged.emit()

    def _filtered_groups(self) -> list[SavedReviewGroup]:
        result: list[SavedReviewGroup] = []
        seen: set[str] = set()
        for group in self._groups:
            if self._matches(group):
                key = self.family_key(group.review.key)
                if key not in seen:
                    result.append(self.get_group(key))
                    seen.add(key)
        return sorted(result, key=lambda group: self._positions[group.review.key])

    def _pending(self, group: SavedReviewGroup) -> bool:
        return self.review_status(group) in ("pending", "skipped")

    def _index_group(self, group: SavedReviewGroup) -> tuple[str, ...]:
        self._matched_paths.update(member.path for member in group.members)
        if group.review.match_type == "exact":
            self._exact_count += 1
            return ()
        _family, absorbed = self._families.add(
            group.review.key, (member.path for member in group.members),
            pending=group.review.match_type != "exact" or group.stale
            or group.review.superseded_by is not None
            or group.review.status in ("pending", "skipped"),
            stale=group.stale,
        )
        return absorbed

    def family_key(self, group_key: str) -> str:
        if self.get_group(group_key).review.match_type == "exact":
            return group_key
        return self._families.family(group_key).key

    def family_groups(self, group_key: str) -> list[SavedReviewGroup]:
        if self.get_group(group_key).review.match_type == "exact":
            return [self.get_group(group_key)]
        return [
            self.get_group(key) for key in sorted(
                self._families.family(group_key).group_keys,
                key=self._positions.__getitem__,
            )
        ]

    def visible_group_key(self, group_key: str) -> str:
        return next(
            (group.review.key for group in self.family_groups(group_key) if self._matches(group)),
            "",
        )

    def family_matches(self, group_key: str, path: str = "") -> list[SavedReviewGroup]:
        has_family_review = self.family_review(group_key) is not None
        return [
            group for group in self.family_groups(group_key)
            if (not self._match_type or group.review.match_type == self._match_type)
            and (has_family_review or self._matches(group)) and (
                not path or any(member.path == path for member in group.members)
            )
        ]

    def _matches(self, group: SavedReviewGroup) -> bool:
        return (
            (not self._match_type or group.review.match_type == self._match_type)
            and (
                not self._pending_only or self._pending(group)
            )
        )

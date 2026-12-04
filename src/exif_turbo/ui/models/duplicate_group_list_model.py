from __future__ import annotations

from pathlib import Path
from typing import Callable, Sequence

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Qt, Signal, Slot

from ...data.duplicate_review_repository import SavedReviewGroup
from .search_list_model import _extract_display


class DuplicateGroupListModel(QAbstractListModel):
    """Review groups paged into the view as the user scrolls.

    All groups stay in memory; only reference-card details (an index lookup per
    group) are loaded lazily, one page at a time, through the reference loader.
    """

    PAGE_SIZE = 100
    countChanged = Signal()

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

    def __init__(self) -> None:
        super().__init__()
        self._groups: list[SavedReviewGroup] = []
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
        return len(self._groups)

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
        filename, date, dimensions, size = self._reference_data.get(
            group.review.reference, (Path(group.review.reference).name, "", "", 0)
        )
        return {
            self.GroupKeyRole: group.review.key,
            self.MatchTypeRole: group.review.match_type,
            self.StatusRole: "pending" if group.stale else group.review.status,
            self.FileCountRole: len(group.members),
            self.ReferenceRole: group.review.reference,
            self.StaleRole: group.stale,
            self.FilenameRole: filename,
            self.DateRole: date,
            self.DimensionsRole: dimensions,
            self.FileSizeRole: size,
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
        self._reset_visible(max(self.PAGE_SIZE, self._loaded))
        self.endResetModel()
        self.countChanged.emit()

    def add_group(self, group: SavedReviewGroup) -> None:
        if group.review.key in self._keys:
            raise ValueError("Duplicate review group was already published")
        self._groups.append(group)
        self._keys.add(group.review.key)
        if self._matches(group):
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
        position = next(
            (index for index, existing in enumerate(self._groups) if existing.review.key == key), None,
        )
        if position is None:
            raise KeyError(f"Duplicate review group not found: {key}")
        self._groups[position] = group
        row = next((index for index, existing in enumerate(self._visible) if existing.review.key == key), -1)
        visible = self._matches(group)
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
            row = sum(1 for existing in self._groups[:position] if self._matches(existing))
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
        for row, group in enumerate(self._visible):
            if group.review.key == group_key:
                self._load_rows(row + 1)
                return row
        return -1

    def get_group(self, group_key: str) -> SavedReviewGroup:
        for group in self._groups:
            if group.review.key == group_key:
                return group
        raise KeyError(f"Duplicate review group not found: {group_key}")

    def all_groups(self) -> tuple[SavedReviewGroup, ...]:
        return tuple(self._groups)

    def next_visible_key(self, group_key: str) -> str:
        """Key of the first visible group listed after ``group_key``, even if that group is now filtered out."""
        keys = [group.review.key for group in self._groups]
        start = keys.index(group_key) + 1
        for group in self._groups[start:]:
            if self._matches(group):
                return group.review.key
        return ""

    @Slot(str, result=int)
    def rowOf(self, group_key: str) -> int:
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

    def _filtered_groups(self) -> list[SavedReviewGroup]:
        return [group for group in self._groups if self._matches(group)]

    def _matches(self, group: SavedReviewGroup) -> bool:
        return (
            (not self._match_type or group.review.match_type == self._match_type)
            and (
                not self._pending_only or group.stale
                or group.review.status in ("pending", "skipped")
            )
        )

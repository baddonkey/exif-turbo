from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PySide6.QtCore import QAbstractListModel, QModelIndex, Qt, Slot

from ...data.duplicate_review_repository import SavedReviewGroup
from .search_list_model import _extract_display


class DuplicateGroupListModel(QAbstractListModel):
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
        return 0 if parent.isValid() else len(self._visible)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._visible):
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
        self._visible = self._filtered_groups()
        self.endResetModel()

    def add_group(self, group: SavedReviewGroup) -> None:
        if group.review.key in self._keys:
            raise ValueError("Duplicate review group was already published")
        visible = self._matches(group)
        if visible:
            row = len(self._visible)
            self.beginInsertRows(QModelIndex(), row, row)
        self._groups.append(group)
        self._keys.add(group.review.key)
        if visible:
            self._visible.append(group)
            self.endInsertRows()

    def update_group(self, group: SavedReviewGroup) -> None:
        groups = list(self._groups)
        for index, existing in enumerate(groups):
            if existing.review.key == group.review.key:
                groups[index] = group
                self.set_groups(groups)
                return
        raise KeyError(f"Duplicate review group not found: {group.review.key}")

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
        for row, group in enumerate(self._visible):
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
        self._visible = self._filtered_groups()
        self.endResetModel()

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

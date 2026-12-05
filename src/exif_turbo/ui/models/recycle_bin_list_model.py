from __future__ import annotations

from pathlib import Path
from typing import Sequence

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, Qt, Signal, Slot

from ...data.recycle_bin_repository import RecycleBinEntry


class RecycleBinListModel(QAbstractListModel):
    EntryIdRole = Qt.ItemDataRole.UserRole + 1
    FilenameRole = Qt.ItemDataRole.UserRole + 2
    OriginalPathRole = Qt.ItemDataRole.UserRole + 3
    SourceRole = Qt.ItemDataRole.UserRole + 4
    RemovedAtRole = Qt.ItemDataRole.UserRole + 5
    ExpiresAtRole = Qt.ItemDataRole.UserRole + 6
    StateRole = Qt.ItemDataRole.UserRole + 7
    ErrorRole = Qt.ItemDataRole.UserRole + 8
    SelectedRole = Qt.ItemDataRole.UserRole + 9
    ImageBytesRole = Qt.ItemDataRole.UserRole + 10
    SidecarBytesRole = Qt.ItemDataRole.UserRole + 11

    selectionChanged = Signal()
    entriesChanged = Signal()
    visibleCountChanged = Signal()

    PAGE_SIZE = 100

    def __init__(self) -> None:
        super().__init__()
        self._entries: list[RecycleBinEntry] = []
        self._visible: list[RecycleBinEntry] = []
        self._loaded = 0
        self._selected: set[str] = set()
        self._query = ""
        self._source = ""

    def roleNames(self) -> dict[int, bytes]:
        return {
            self.EntryIdRole: b"entryId",
            self.FilenameRole: b"filename",
            self.OriginalPathRole: b"originalPath",
            self.SourceRole: b"source",
            self.RemovedAtRole: b"removedAt",
            self.ExpiresAtRole: b"expiresAt",
            self.StateRole: b"entryState",
            self.ErrorRole: b"errorMessage",
            self.SelectedRole: b"selected",
            self.ImageBytesRole: b"imageBytes",
            self.SidecarBytesRole: b"sidecarBytes",
        }

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else self._loaded

    def canFetchMore(self, parent: QModelIndex = QModelIndex()) -> bool:
        return not parent.isValid() and self._loaded < len(self._visible)

    def fetchMore(self, parent: QModelIndex = QModelIndex()) -> None:
        if not self.canFetchMore(parent):
            return
        end = min(len(self._visible), self._loaded + self.PAGE_SIZE)
        self.beginInsertRows(QModelIndex(), self._loaded, end - 1)
        self._loaded = end
        self.endInsertRows()

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < self._loaded:
            return None
        entry = self._visible[index.row()]
        values: dict[int, object] = {
            self.EntryIdRole: entry.id,
            self.FilenameRole: Path(entry.original_path).name,
            self.OriginalPathRole: entry.original_path,
            self.SourceRole: entry.source,
            self.RemovedAtRole: entry.removed_at,
            self.ExpiresAtRole: entry.expires_at or "",
            self.StateRole: entry.state,
            self.ErrorRole: entry.error or "",
            self.SelectedRole: entry.id in self._selected,
            self.ImageBytesRole: entry.image_size,
            self.SidecarBytesRole: entry.sidecar_size or 0,
        }
        return values.get(role)

    def set_entries(self, entries: Sequence[RecycleBinEntry]) -> None:
        ids = {entry.id for entry in entries}
        if len(ids) != len(entries):
            raise ValueError("Recycle Bin entries must have unique IDs")
        previous = self._selected.copy()
        self.beginResetModel()
        self._entries = list(entries)
        self._selected.intersection_update(ids)
        self._visible = self._filtered_entries()
        self._loaded = min(len(self._visible), max(self.PAGE_SIZE, self._loaded))
        self.endResetModel()
        self.entriesChanged.emit()
        self.visibleCountChanged.emit()
        if previous != self._selected:
            self.selectionChanged.emit()

    @Slot(str, str)
    def setFilter(self, query: str, source: str) -> None:
        if source not in ("", "duplicates", "marked"):
            raise ValueError("Invalid Recycle Bin source filter")
        self.beginResetModel()
        self._query = query.strip().casefold()
        self._source = source
        self._visible = self._filtered_entries()
        self._loaded = min(len(self._visible), self.PAGE_SIZE)
        self.endResetModel()
        self.visibleCountChanged.emit()

    @Property(int, notify=visibleCountChanged)
    def visibleCount(self) -> int:
        return len(self._visible)

    @Slot(int, result=str)
    def entryIdAt(self, row: int) -> str:
        return self._visible[row].id if 0 <= row < self._loaded else ""

    @Slot(int, result=str)
    def originalPathAt(self, row: int) -> str:
        return self._visible[row].original_path if 0 <= row < self._loaded else ""

    @Slot(str, result=int)
    def rowOfEntry(self, entry_id: str) -> int:
        for row, entry in enumerate(self._visible[: self._loaded]):
            if entry.id == entry_id:
                return row
        return -1

    @Slot()
    def clearSelection(self) -> None:
        self.set_selected_ids([])

    def _filtered_entries(self) -> list[RecycleBinEntry]:
        return [
            entry for entry in self._entries
            if (not self._source or entry.source == self._source)
            and self._query in entry.original_path.casefold()
        ]

    def set_selected_ids(self, entry_ids: Sequence[str]) -> None:
        selected = set(entry_ids)
        unknown = selected - {entry.id for entry in self._entries}
        if unknown:
            raise ValueError("Selection contains unknown Recycle Bin entries")
        if selected == self._selected:
            return
        self._selected = selected
        if self._loaded:
            self.dataChanged.emit(
                self.index(0), self.index(self._loaded - 1), [self.SelectedRole]
            )
        self.selectionChanged.emit()

    @Slot(str, bool)
    def setEntrySelected(self, entry_id: str, selected: bool) -> None:
        if entry_id not in {entry.id for entry in self._entries}:
            raise ValueError(f"Unknown Recycle Bin entry: {entry_id}")
        ids = self._selected.copy()
        if selected:
            ids.add(entry_id)
        else:
            ids.discard(entry_id)
        self.set_selected_ids(list(ids))

    @Property(int, notify=selectionChanged)
    def selectedCount(self) -> int:
        return len(self._selected)

    @Property(int, notify=entriesChanged)
    def totalCount(self) -> int:
        return len(self._entries)

    @Slot(result="QVariantList")
    def selectedEntryIds(self) -> list[str]:
        return list(self.selected_ids())

    @Slot(result="QVariantList")
    def allEntryIds(self) -> list[str]:
        return list(self.all_ids())

    def selected_ids(self) -> tuple[str, ...]:
        return tuple(entry.id for entry in self._entries if entry.id in self._selected)

    def selected_hidden_count(self) -> int:
        """Selected entries excluded by the current search/source filter."""
        visible = {entry.id for entry in self._visible}
        return len(self._selected - visible)

    def all_ids(self) -> tuple[str, ...]:
        return tuple(entry.id for entry in self._entries)

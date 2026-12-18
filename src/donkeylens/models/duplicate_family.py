from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable


@dataclass
class DuplicateFamily:
    key: str
    group_keys: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)
    pending_count: int = 0
    stale_count: int = 0


class DuplicateFamilyIndex:
    """Connected non-exact matches, without inferring any additional matches."""

    def __init__(self) -> None:
        self._by_path: dict[str, DuplicateFamily] = {}
        self._by_group: dict[str, DuplicateFamily] = {}
        self._order: dict[str, int] = {}
        self._states: dict[str, tuple[bool, bool]] = {}
        self._count = 0

    def __len__(self) -> int:
        return self._count

    def family(self, key: str) -> DuplicateFamily:
        return self._by_group[key]

    def remove(self, key: str) -> None:
        family = self.family(key)
        for path in family.paths:
            del self._by_path[path]
        for group_key in family.group_keys:
            del self._by_group[group_key]
            del self._states[group_key]
        self._count -= 1

    def add(
        self, key: str, paths: Iterable[str], *, pending: bool, stale: bool,
    ) -> tuple[DuplicateFamily, tuple[str, ...]]:
        if key in self._by_group:
            raise ValueError(f"Duplicate match was already added: {key}")
        members = set(paths)
        if len(members) < 2:
            raise ValueError("A duplicate match requires at least two distinct paths")
        self._order[key] = len(self._order)
        connected = {
            self._by_path[path].key: self._by_path[path]
            for path in members if path in self._by_path
        }
        if connected:
            # Move only smaller components' indexes when families are joined.
            family = max(connected.values(), key=lambda item: len(item.paths) + len(item.group_keys))
            anchor = min(connected, key=self._order.__getitem__)
            for other in connected.values():
                if other is family:
                    continue
                for path in other.paths:
                    self._by_path[path] = family
                for group_key in other.group_keys:
                    self._by_group[group_key] = family
                family.paths.update(other.paths)
                family.group_keys.update(other.group_keys)
                family.pending_count += other.pending_count
                family.stale_count += other.stale_count
            family.key = anchor
            self._count -= len(connected) - 1
        else:
            family = DuplicateFamily(key)
            self._count += 1
        family.group_keys.add(key)
        family.paths.update(members)
        family.pending_count += int(pending)
        family.stale_count += int(stale)
        self._by_group[key] = family
        self._states[key] = (pending, stale)
        for path in members:
            self._by_path[path] = family
        return family, tuple(key for key in connected if key != family.key)

    def update(self, key: str, *, pending: bool, stale: bool) -> None:
        family = self.family(key)
        previous_pending, previous_stale = self._states[key]
        family.pending_count += int(pending) - int(previous_pending)
        family.stale_count += int(stale) - int(previous_stale)
        self._states[key] = (pending, stale)

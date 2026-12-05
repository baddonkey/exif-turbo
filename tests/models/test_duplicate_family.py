from __future__ import annotations

from itertools import combinations

from exif_turbo.models.duplicate_family import DuplicateFamilyIndex


def test_family_index_chain_retains_only_original_matches() -> None:
    # Arrange
    index = DuplicateFamilyIndex()
    index.add("ab", ["a", "b"], pending=True, stale=False)

    # Act
    family, absorbed = index.add("bc", ["b", "c"], pending=True, stale=True)

    # Assert
    assert len(index) == 1
    assert family.paths == {"a", "b", "c"}
    assert family.group_keys == {"ab", "bc"}
    assert (family.pending_count, family.stale_count) == (2, 1)
    assert absorbed == ()
    assert index.family("ab") is index.family("bc")


def test_family_index_late_bridge_merges_disjoint_components() -> None:
    # Arrange
    index = DuplicateFamilyIndex()
    index.add("ab", ["a", "b"], pending=True, stale=False)
    index.add("cd", ["c", "d"], pending=False, stale=False)
    index.add("de", ["d", "e"], pending=True, stale=True)

    # Act
    family, absorbed = index.add("bc", ["b", "c"], pending=True, stale=False)
    index.update("de", pending=False, stale=False)

    # Assert
    assert len(index) == 1
    assert family.key == "ab"
    assert absorbed == ("cd",)
    assert family.paths == {"a", "b", "c", "d", "e"}
    assert family.group_keys == {"ab", "cd", "de", "bc"}
    assert (family.pending_count, family.stale_count) == (2, 0)
    assert all(index.family(key) is family for key in family.group_keys)


def test_family_index_dense_graph_preserves_all_45_matches_on_reload() -> None:
    # Arrange
    pairs = list(combinations([str(number) for number in range(10)], 2))
    snapshots = []

    # Act
    for _reload in range(2):
        index = DuplicateFamilyIndex()
        for first, second in pairs:
            index.add(f"{first}-{second}", [first, second], pending=True, stale=False)
        family = index.family("0-1")
        snapshots.append((len(index), family.key, family.paths, family.group_keys))

    # Assert
    assert snapshots[0] == snapshots[1]
    assert snapshots[0][0] == 1
    assert len(snapshots[0][2]) == 10
    assert len(snapshots[0][3]) == 45

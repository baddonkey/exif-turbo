from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from exif_turbo.data.image_index_repository import ImageIndexRepository
from exif_turbo.data.recycle_bin_repository import RecycleBinRepository
from exif_turbo.ui.models.recycle_bin_list_model import RecycleBinListModel


def test_bin_filter_keeps_selection_and_all_entry_ids(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = RecycleBinRepository(images)
    for path in (tmp_path / "Originals" / "photo.jpg", tmp_path / "Exports" / "photo.jpg"):
        images.upsert_image(str(path), path.name, 0, 10, {}, "")
    original = repository.create_entry(
        tmp_path / "Originals" / "photo.jpg", batch_id="batch", source="duplicates",
        image_size=10, sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    export = repository.create_entry(
        tmp_path / "Exports" / "photo.jpg", batch_id="batch", source="marked",
        image_size=5, sidecar_size=None, removed_at=datetime.now(timezone.utc), retention=None,
    )
    model = RecycleBinListModel()
    model.set_entries([original, export])
    model.set_selected_ids([original.id, export.id])

    # Act
    model.setFilter("exports", "marked")

    # Assert
    assert model.rowCount() == 1
    assert model.data(model.index(0), model.EntryIdRole) == export.id
    assert model.data(model.index(0), model.SelectedRole) is True
    assert set(model.selected_ids()) == {original.id, export.id}
    assert set(model.all_ids()) == {original.id, export.id}
    images.close()


def test_bin_batch_selection_replaces_previous_selection(tmp_path: Path) -> None:
    # Arrange
    images = ImageIndexRepository(tmp_path / "index.db", key="")
    repository = RecycleBinRepository(images)
    for number in range(3):
        path = tmp_path / f"{number}.jpg"
        images.upsert_image(str(path), path.name, 0, 1, {}, "")
    entries = [
        repository.create_entry(
            tmp_path / f"{number}.jpg", batch_id="batch", source="marked",
            image_size=1, sidecar_size=None,
            removed_at=datetime.now(timezone.utc), retention=None,
        )
        for number in range(3)
    ]
    model = RecycleBinListModel()
    model.set_entries(entries)
    model.set_selected_ids([entries[0].id, entries[1].id])

    # Act
    model.set_selected_ids([entries[2].id])

    # Assert
    assert model.selected_ids() == (entries[2].id,)
    assert model.selectedCount == 1
    assert not model.data(model.index(0), model.SelectedRole)
    assert model.data(model.index(2), model.SelectedRole)
    images.close()

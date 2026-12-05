from __future__ import annotations

import json
from pathlib import Path

import pytest

from exif_turbo.ui.models.settings_model import SettingsModel


def test_duplicate_settings_save_and_reload_per_database(tmp_path: Path) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    model = SettingsModel(settings_path)
    values = json.loads(model.duplicateSettingsJson)
    values.update({
        "scopePaths": [str(tmp_path / "Originals")],
        "scopeMode": "sets",
        "scopeSets": [3, 1],
        "visual": True,
        "visualPrecision": "broad",
        "likelyPrecision": "strict",
        "preferredFolder": str(tmp_path / "Originals"),
        "nearestNeighbors": 23,
    })

    # Act
    model.setDuplicateSettings(json.dumps(values))
    reloaded = SettingsModel(settings_path)

    # Assert
    assert not model.duplicateSettingsError
    assert json.loads(reloaded.duplicateSettingsJson) == values
    assert reloaded.duplicate_settings.nearest_neighbors == 23
    assert reloaded.duplicate_settings.likely_precision == "strict"


@pytest.mark.parametrize(
    ("precision", "threshold"),
    [("maximum_strict", 0.9999), ("extreme_strict", 0.999), ("ultra_strict", 0.99)],
)
def test_duplicate_settings_stricter_visual_precision_persists_threshold(
    tmp_path: Path, precision: str, threshold: float,
) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    model = SettingsModel(settings_path)
    values = json.loads(model.duplicateSettingsJson)
    values["visualPrecision"] = precision

    # Act
    model.setDuplicateSettings(json.dumps(values))
    restored = SettingsModel(settings_path)

    # Assert
    assert not model.duplicateSettingsError
    assert restored.duplicate_settings.visual_precision == precision
    assert restored.duplicate_settings.minimum_similarity == pytest.approx(threshold)


def test_duplicate_settings_visual_precision_levels_map_to_similarity(tmp_path: Path) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    model = SettingsModel(settings_path)
    values = json.loads(model.duplicateSettingsJson)

    # Act
    model.setDuplicateSettings(json.dumps({**values, "visualPrecision": "identical"}))
    strict = SettingsModel(settings_path).duplicate_settings
    model.setDuplicateSettings(json.dumps({**values, "visualPrecision": "loose"}))
    loose = SettingsModel(settings_path).duplicate_settings
    model.setDuplicateSettings(json.dumps({**values, "visualPrecision": "super"}))

    # Assert
    assert strict.minimum_similarity == 0.97
    assert loose.minimum_similarity == 0.70
    assert model.duplicate_settings.visual_precision == "loose"
    assert "Visual precision" in model.duplicateSettingsError


def test_recycle_bin_invalid_retention_preserves_existing_value(tmp_path: Path) -> None:
    # Arrange
    model = SettingsModel(tmp_path / "settings.json")

    # Act
    model.setRecycleBinRetentionDays(-1)

    # Assert
    assert model.recycle_bin_retention_days == 30
    assert "Retention" in model.recycleBinRetentionError


def test_duplicate_settings_partial_update_does_not_reset_other_values(tmp_path: Path) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    model = SettingsModel(settings_path)
    values = json.loads(model.duplicateSettingsJson)
    values["nearestNeighbors"] = 90
    model.setDuplicateSettings(json.dumps(values))

    # Act
    model.setDuplicateSettings(json.dumps({"visual": True}))

    # Assert
    assert json.loads(model.duplicateSettingsJson) == values
    assert json.loads(SettingsModel(settings_path).duplicateSettingsJson) == values
    assert "missing fields" in model.duplicateSettingsError


def test_duplicate_settings_ui_update_requires_nearest_neighbor_field(tmp_path: Path) -> None:
    # Arrange
    model = SettingsModel(tmp_path / "settings.json")
    values = json.loads(model.duplicateSettingsJson)
    values.pop("nearestNeighbors")

    # Act
    model.setDuplicateSettings(json.dumps(values))

    # Assert
    assert model.duplicate_settings.nearest_neighbors == 5
    assert "nearestNeighbors" in model.duplicateSettingsError


@pytest.mark.parametrize("legacy_days", [0, 7])
def test_duplicate_settings_loading_older_partial_object_retains_defaults(
    tmp_path: Path, legacy_days: int,
) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"duplicateSettings": {"retentionDays": legacy_days}}), encoding="utf-8"
    )

    # Act
    model = SettingsModel(settings_path)

    # Assert
    assert model.recycle_bin_retention_days == legacy_days
    assert model.duplicate_settings.nearest_neighbors == 5
    assert model.duplicate_settings.exact
    assert model.duplicate_settings.likely
    assert not model.duplicateSettingsError


def test_duplicate_settings_disabling_all_methods_preserves_previous_values(tmp_path: Path) -> None:
    # Arrange
    model = SettingsModel(tmp_path / "settings.json")
    values = json.loads(model.duplicateSettingsJson)
    values.update({"exact": False, "likely": False, "visual": False})

    # Act
    model.setDuplicateSettings(json.dumps(values))

    # Assert
    assert model.duplicate_settings.exact
    assert model.duplicate_settings.likely
    assert "at least one" in model.duplicateSettingsError


def test_duplicate_settings_failed_save_preserves_previous_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    model = SettingsModel(tmp_path / "settings.json")
    values = json.loads(model.duplicateSettingsJson)
    values["nearestNeighbors"] = 7
    monkeypatch.setattr(model, "_save", lambda: False)
    model._last_save_error = "Disk full"

    # Act
    model.setDuplicateSettings(json.dumps(values))

    # Assert
    assert model.duplicate_settings.nearest_neighbors == 5
    assert "Disk full" in model.duplicateSettingsError


@pytest.mark.parametrize("days", [0, 7, 30, 90])
def test_recycle_bin_retention_persists_per_database_independently_of_duplicate_options(
    tmp_path: Path, days: int,
) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    model = SettingsModel(settings_path)

    # Act
    model.setRecycleBinRetentionDays(days)
    options = json.loads(model.duplicateSettingsJson)
    options["visual"] = True
    model.setDuplicateSettings(json.dumps(options))
    restored = SettingsModel(settings_path)
    data = json.loads(settings_path.read_text(encoding="utf-8"))

    # Assert
    assert not restored.recycleBinRetentionError
    assert restored.recycle_bin_retention_days == days
    assert data["recycleBinRetentionDays"] == days
    assert "retentionDays" not in data["duplicateSettings"]
    assert SettingsModel(tmp_path / "other.json").recycle_bin_retention_days == 30


def test_recycle_bin_retention_new_setting_takes_precedence_over_legacy_value(tmp_path: Path) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps({
        "recycleBinRetentionDays": 0, "duplicateSettings": {"retentionDays": 7},
    }), encoding="utf-8")

    # Act
    model = SettingsModel(settings_path)

    # Assert
    assert model.recycle_bin_retention_days == 0
    assert not model.recycleBinRetentionError


def test_recycle_bin_retention_failed_save_rolls_back_and_reports_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    model = SettingsModel(tmp_path / "settings.json")
    monkeypatch.setattr(model, "_save", lambda: False)
    model._last_save_error = "Disk full"

    # Act
    model.setRecycleBinRetentionDays(0)

    # Assert
    assert model.recycle_bin_retention_days == 30
    assert "Disk full" in model.recycleBinRetentionError

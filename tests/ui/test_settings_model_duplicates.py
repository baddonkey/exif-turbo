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
        "retentionDays": 90,
        "nearestNeighbors": 23,
    })

    # Act
    model.setDuplicateSettings(json.dumps(values))
    reloaded = SettingsModel(settings_path)

    # Assert
    assert not model.duplicateSettingsError
    assert json.loads(reloaded.duplicateSettingsJson) == values
    assert reloaded.duplicate_settings.retention_days == 90
    assert reloaded.duplicate_settings.nearest_neighbors == 23
    assert reloaded.duplicate_settings.likely_precision == "strict"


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


def test_duplicate_settings_invalid_retention_preserves_existing_value(tmp_path: Path) -> None:
    # Arrange
    model = SettingsModel(tmp_path / "settings.json")
    values = json.loads(model.duplicateSettingsJson)
    values["retentionDays"] = -1

    # Act
    model.setDuplicateSettings(json.dumps(values))

    # Assert
    assert model.duplicate_settings.retention_days == 30
    assert "Retention" in model.duplicateSettingsError


def test_duplicate_settings_partial_update_does_not_reset_other_values(tmp_path: Path) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    model = SettingsModel(settings_path)
    values = json.loads(model.duplicateSettingsJson)
    values["retentionDays"] = 90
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


def test_duplicate_settings_loading_older_partial_object_retains_defaults(tmp_path: Path) -> None:
    # Arrange
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"duplicateSettings": {"retentionDays": 7}}), encoding="utf-8"
    )

    # Act
    model = SettingsModel(settings_path)

    # Assert
    assert model.duplicate_settings.retention_days == 7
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
    values["retentionDays"] = 7
    monkeypatch.setattr(model, "_save", lambda: False)
    model._last_save_error = "Disk full"

    # Act
    model.setDuplicateSettings(json.dumps(values))

    # Assert
    assert model.duplicate_settings.retention_days == 30
    assert "Disk full" in model.duplicateSettingsError

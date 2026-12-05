from __future__ import annotations

import pytest

from exif_turbo.models.duplicate_settings import (
    VISUAL_PRECISION_SIMILARITY,
    DuplicateSettings,
)


def test_duplicate_settings_legacy_data_uses_five_nearest_neighbors() -> None:
    # Arrange
    legacy_data = {"visual": True, "visualPrecision": "close"}

    # Act
    settings = DuplicateSettings.from_dict(legacy_data)

    # Assert
    assert settings.nearest_neighbors == 5
    assert settings.to_dict()["nearestNeighbors"] == 5
    assert settings.likely_precision == "balanced"
    assert settings.maximum_distance == 8


def test_duplicate_settings_round_trip_preserves_nearest_neighbors() -> None:
    # Arrange
    settings = DuplicateSettings(nearest_neighbors=17)

    # Act
    restored = DuplicateSettings.from_dict(settings.to_dict())

    # Assert
    assert restored == settings
    assert restored.to_dict()["nearestNeighbors"] == 17


@pytest.mark.parametrize("precision", ["super_strict", "strict", "balanced", "broad"])
def test_duplicate_settings_likely_precision_round_trip_preserves_selection(precision: str) -> None:
    # Arrange / Act
    settings = DuplicateSettings.from_dict({"likelyPrecision": precision})
    restored = DuplicateSettings.from_dict(settings.to_dict())

    # Assert
    assert restored == settings
    assert restored.likely_precision == precision


@pytest.mark.parametrize("invalid", ["unknown", None, True, [], {}])
def test_duplicate_settings_invalid_likely_precision_is_rejected(invalid: object) -> None:
    # Arrange / Act / Assert
    with pytest.raises(ValueError, match="Likely precision"):
        DuplicateSettings.from_dict({"likelyPrecision": invalid})


@pytest.mark.parametrize("value", [1, 1000])
def test_duplicate_settings_accepts_nearest_neighbor_range_boundaries(value: int) -> None:
    # Arrange
    data = {"nearestNeighbors": value}

    # Act
    settings = DuplicateSettings.from_dict(data)

    # Assert
    assert settings.nearest_neighbors == value


@pytest.mark.parametrize("invalid_value", [True, False, 5.5, "5", None])
def test_duplicate_settings_non_integer_nearest_neighbors_are_rejected(
    invalid_value: object,
) -> None:
    # Arrange
    data = {"nearestNeighbors": invalid_value}

    # Act / Assert
    with pytest.raises(ValueError, match="Nearest-neighbor candidates"):
        DuplicateSettings.from_dict(data)


@pytest.mark.parametrize("invalid_value", [0, -1, 1001])
def test_duplicate_settings_out_of_range_nearest_neighbors_are_rejected(
    invalid_value: int,
) -> None:
    # Arrange
    data = {"nearestNeighbors": invalid_value}

    # Act / Assert
    with pytest.raises(ValueError, match="Nearest-neighbor candidates"):
        DuplicateSettings.from_dict(data)


def test_duplicate_settings_visual_precision_thresholds_are_strictly_descending() -> None:
    # Arrange / Act
    thresholds = list(VISUAL_PRECISION_SIMILARITY.values())

    # Assert
    assert thresholds == [
        0.9999, 0.999, 0.99, 0.98, 0.97, 0.96, 0.94, 0.92, 0.90, 0.85, 0.80, 0.70,
    ]
    assert VISUAL_PRECISION_SIMILARITY["identical"] == 0.97
    assert VISUAL_PRECISION_SIMILARITY["strict"] == 0.94
    assert VISUAL_PRECISION_SIMILARITY["close"] == 0.90
    assert VISUAL_PRECISION_SIMILARITY["broad"] == 0.80
    assert VISUAL_PRECISION_SIMILARITY["loose"] == 0.70

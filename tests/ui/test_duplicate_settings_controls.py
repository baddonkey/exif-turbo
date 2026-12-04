from __future__ import annotations

from pathlib import Path


_QML_DIR = Path(__file__).resolve().parents[2] / "src" / "exif_turbo" / "ui" / "qml"
_NEIGHBOR_HELP = (
    "Distinct candidate images per query image considered before applying "
    "the similarity threshold."
)


def test_duplicate_settings_qml_presents_and_persists_neighbor_controls() -> None:
    # Arrange
    duplicates_page = (_QML_DIR / "DuplicatesPage.qml").read_text(encoding="utf-8")
    main_qml = (_QML_DIR / "Main.qml").read_text(encoding="utf-8")

    # Act / Assert
    assert 'objectName: "duplicateNearestNeighbors"' in duplicates_page
    assert "options.nearestNeighbors = neighborSpinBox.value" in duplicates_page
    assert "visualCheck.checked && !root.duplicateController.busy" in duplicates_page
    assert _NEIGHBOR_HELP in duplicates_page
    assert 'objectName: "settingsDuplicateNearestNeighbors"' in main_qml
    assert 'root._setDuplicateSetting("nearestNeighbors", value)' in main_qml
    assert "root.duplicateSettings.visual" in main_qml
    assert "&& !root._duplicatesBusy" in main_qml
    assert _NEIGHBOR_HELP in main_qml


def test_duplicate_settings_qml_fallbacks_default_neighbor_count_to_five() -> None:
    # Arrange
    duplicates_page = (_QML_DIR / "DuplicatesPage.qml").read_text(encoding="utf-8")
    main_qml = (_QML_DIR / "Main.qml").read_text(encoding="utf-8")

    # Act / Assert
    assert "retentionDays: 30, nearestNeighbors: 5" in duplicates_page
    assert "retentionDays: 30, nearestNeighbors: 5" in main_qml


def test_duplicate_settings_qml_shows_numeric_visual_thresholds() -> None:
    # Arrange
    duplicates_page = (_QML_DIR / "DuplicatesPage.qml").read_text(encoding="utf-8")
    main_qml = (_QML_DIR / "Main.qml").read_text(encoding="utf-8")
    scores = ("0.99", "0.98", "0.97", "0.96", "0.94", "0.92", "0.90", "0.85", "0.80", "0.70")

    # Act / Assert
    assert all(f"({score})" in duplicates_page for score in scores)
    assert all(f"({score})" in main_qml for score in scores)


def test_duplicate_settings_progress_labels_cover_visual_training_and_audit() -> None:
    # Arrange
    main_qml = (_QML_DIR / "Main.qml").read_text(encoding="utf-8")

    # Act / Assert
    assert 'case "visual_training": return qsTr("Training the visual index…")' in main_qml
    assert 'case "visual_audit": return qsTr("Checking family representative…")' in main_qml

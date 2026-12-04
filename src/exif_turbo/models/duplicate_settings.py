from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal

LikelyPrecision = Literal["strict", "balanced", "broad"]
LIKELY_PRECISION_DISTANCE: dict[str, int] = {
    "strict": 4,
    "balanced": 8,
    "broad": 12,
}

VisualPrecision = Literal[
    "ultra_strict",
    "extra_strict",
    "identical",
    "very_strict",
    "strict",
    "moderately_strict",
    "close",
    "moderately_broad",
    "broad",
    "loose",
]

# Minimum cosine similarity of the stored AI image vectors, strictest first.
VISUAL_PRECISION_SIMILARITY: dict[str, float] = {
    "ultra_strict": 0.99,
    "extra_strict": 0.98,
    "identical": 0.97,
    "very_strict": 0.96,
    "strict": 0.94,
    "moderately_strict": 0.92,
    "close": 0.90,
    "moderately_broad": 0.85,
    "broad": 0.80,
    "loose": 0.70,
}


@dataclass(frozen=True)
class DuplicateSettings:
    scope_paths: tuple[str, ...] = ()
    exact: bool = True
    likely: bool = True
    visual: bool = False
    visual_precision: VisualPrecision = "close"
    preferred_folder: str = ""
    retention_days: Literal[0, 7, 30, 90] = 30
    scope_set_ids: tuple[int, ...] = ()
    scope_mode: Literal["folders", "sets"] = "folders"
    nearest_neighbors: int = 5
    likely_precision: LikelyPrecision = "balanced"

    @property
    def maximum_distance(self) -> int:
        return LIKELY_PRECISION_DISTANCE[self.likely_precision]

    @property
    def minimum_similarity(self) -> float:
        return VISUAL_PRECISION_SIMILARITY[self.visual_precision]

    def to_dict(self) -> dict[str, object]:
        return {
            "scopeMode": self.scope_mode,
            "scopePaths": list(self.scope_paths),
            "scopeSets": list(self.scope_set_ids),
            "exact": self.exact,
            "likely": self.likely,
            "likelyPrecision": self.likely_precision,
            "visual": self.visual,
            "visualPrecision": self.visual_precision,
            "preferredFolder": self.preferred_folder,
            "retentionDays": self.retention_days,
            "nearestNeighbors": self.nearest_neighbors,
        }

    @classmethod
    def from_dict(
        cls, value: Any, *, require_complete: bool = False,
    ) -> DuplicateSettings:
        if not isinstance(value, dict):
            raise ValueError("Duplicate settings must be an object")
        if require_complete:
            missing = set(cls().to_dict()) - value.keys()
            if missing:
                raise ValueError(
                    "Duplicate settings are missing fields: " + ", ".join(sorted(missing))
                )
        paths = value.get("scopePaths", [])
        if not isinstance(paths, list) or not all(
            isinstance(path, str) and os.path.isabs(path) for path in paths
        ):
            raise ValueError("Duplicate scope must contain absolute folder paths")
        canonical = [os.path.normcase(os.path.normpath(path)) for path in paths]
        if len(set(canonical)) != len(canonical):
            raise ValueError("Duplicate scope contains the same folder more than once")
        set_ids = value.get("scopeSets", [])
        if not isinstance(set_ids, list) or not all(
            type(set_id) is int and set_id > 0 for set_id in set_ids
        ) or len(set(set_ids)) != len(set_ids):
            raise ValueError("Duplicate scope sets must be distinct positive set ids")
        scope_mode = value.get("scopeMode", "folders")
        if scope_mode not in ("folders", "sets"):
            raise ValueError("Duplicate scope mode must be folders or sets")
        exact = value.get("exact", True)
        likely = value.get("likely", True)
        visual = value.get("visual", False)
        if not all(isinstance(item, bool) for item in (exact, likely, visual)):
            raise ValueError("Duplicate detection options must be booleans")
        if not (exact or likely or visual):
            raise ValueError("Select at least one duplicate detection method")
        likely_precision = value.get("likelyPrecision", "balanced")
        if likely_precision not in ("strict", "balanced", "broad"):
            raise ValueError(
                "Likely precision must be one of: " + ", ".join(LIKELY_PRECISION_DISTANCE)
            )
        precision = value.get("visualPrecision", "close")
        if precision not in VISUAL_PRECISION_SIMILARITY:
            raise ValueError(
                "Visual precision must be one of: " + ", ".join(VISUAL_PRECISION_SIMILARITY)
            )
        preferred = value.get("preferredFolder", "")
        if not isinstance(preferred, str) or (preferred and not os.path.isabs(preferred)):
            raise ValueError("Preferred folder must be an absolute path")
        retention = value.get("retentionDays", 30)
        if type(retention) is not int or retention not in (0, 7, 30, 90):
            raise ValueError("Retention must be 7, 30, 90 days or manual")
        nearest_neighbors = value.get("nearestNeighbors", 5)
        if type(nearest_neighbors) is not int or not 1 <= nearest_neighbors <= 1000:
            raise ValueError("Nearest-neighbor candidates must be an integer from 1 to 1000")
        return cls(
            scope_paths=tuple(paths),
            exact=exact,
            likely=likely,
            visual=visual,
            visual_precision=precision,
            preferred_folder=preferred,
            retention_days=retention,
            scope_set_ids=tuple(set_ids),
            scope_mode=scope_mode,
            nearest_neighbors=nearest_neighbors,
            likely_precision=likely_precision,
        )

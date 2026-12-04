from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class DuplicateSettings:
    scope_paths: tuple[str, ...] = ()
    exact: bool = True
    likely: bool = True
    visual: bool = False
    visual_precision: Literal["close", "broad"] = "close"
    preferred_folder: str = ""
    retention_days: Literal[0, 7, 30, 90] = 30

    def to_dict(self) -> dict[str, object]:
        return {
            "scopePaths": list(self.scope_paths),
            "exact": self.exact,
            "likely": self.likely,
            "visual": self.visual,
            "visualPrecision": self.visual_precision,
            "preferredFolder": self.preferred_folder,
            "retentionDays": self.retention_days,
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
        exact = value.get("exact", True)
        likely = value.get("likely", True)
        visual = value.get("visual", False)
        if not all(isinstance(item, bool) for item in (exact, likely, visual)):
            raise ValueError("Duplicate detection options must be booleans")
        if not (exact or likely or visual):
            raise ValueError("Select at least one duplicate detection method")
        precision = value.get("visualPrecision", "close")
        if precision not in ("close", "broad"):
            raise ValueError("Visual precision must be close or broad")
        preferred = value.get("preferredFolder", "")
        if not isinstance(preferred, str) or (preferred and not os.path.isabs(preferred)):
            raise ValueError("Preferred folder must be an absolute path")
        retention = value.get("retentionDays", 30)
        if type(retention) is not int or retention not in (0, 7, 30, 90):
            raise ValueError("Retention must be 7, 30, 90 days or manual")
        return cls(tuple(paths), exact, likely, visual, precision, preferred, retention)

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image

from ..config import RECYCLE_BIN_MARKER
from ..data.ai_vector_backend import AiVectorBackend
from ..data.duplicate_review_repository import (
    DuplicateReviewRepository,
    MatchType,
    ReviewFile,
    SavedReviewGroup,
)
from ..data.image_index_repository import ImageIndexRepository
from ..data.indexed_folder_repository import IndexedFolderRepository
from ..i18n import _
from ..models.indexed_folder import IndexedFolder
from ..tagging.sidecar_repository import FilesystemSidecarRepository
from ..utils.preview_cache import CachedPreviewReader
from .exact_duplicates import (
    ExactDuplicateGroup, FileIdentity, ScanIssue, fingerprint_file, find_exact_duplicates,
)
from .likely_duplicates import LikelyDuplicate, find_likely_duplicates
from .perceptual_hash import (
    PERCEPTUAL_HASH_VERSION, PREVIEW_HASH_EDGE, PerceptualHash, perceptual_hash,
)
from .visual_duplicates import VisualDuplicate, find_visual_duplicates

# Markers added by file managers when duplicating a file, e.g. "photo - Copy",
# "photo (2)", "Kopie von photo".
_COPY_MARKER = re.compile(r"\b(copy|kopie|copie|copia)\b|\(\d+\)", re.IGNORECASE)


def _pixel_count(path: str) -> int:
    try:
        with Image.open(path) as image:
            width, height = image.size
    except (OSError, ValueError, Image.DecompressionBombError):
        return 0
    return width * height


def has_copy_marker(path: str) -> bool:
    return _COPY_MARKER.search(Path(path).stem) is not None


def suggest_reference(paths: list[str], preferred_folder: str = "") -> str:
    """Pick the file to keep: preferred folder, then highest resolution, then a name without copy markers."""
    preferred = os.path.normcase(os.path.abspath(preferred_folder)) if preferred_folder else ""

    def in_preferred(path: str) -> bool:
        if not preferred:
            return False
        try:
            return os.path.commonpath((preferred, os.path.normcase(path))) == preferred
        except ValueError:
            return False

    ranked = sorted(
        enumerate(paths),
        key=lambda item: (
            not in_preferred(item[1]), -_pixel_count(item[1]), has_copy_marker(item[1]), item[0],
        ),
    )
    return ranked[0][1]


@dataclass(frozen=True)
class DuplicateScanResult:
    scan_id: str
    scope_key: str
    groups: tuple[SavedReviewGroup, ...]
    issues: tuple[ScanIssue, ...]
    offline_folders: tuple[str, ...]
    ai_covered: int
    ai_total: int
    canceled: bool


@dataclass(frozen=True)
class DuplicateScanReload:
    groups: tuple[SavedReviewGroup, ...]
    issues: tuple[ScanIssue, ...]
    canceled: bool


class DuplicateScanService:
    def __init__(
        self,
        images: ImageIndexRepository,
        folders: IndexedFolderRepository,
        reviews: DuplicateReviewRepository,
        *,
        preview_reader: CachedPreviewReader | None = None,
    ) -> None:
        self._images = images
        self._folders = folders
        self._reviews = reviews
        self._preview_reader = preview_reader

    def reload(
        self, scan_id: str, *, cancel_check: Callable[[], bool] | None = None,
    ) -> DuplicateScanReload:
        """Validate saved fingerprints before presenting previous decisions."""
        canceled = cancel_check or (lambda: False)
        saved = self._reviews.scan_groups(scan_id)
        validated: list[SavedReviewGroup] = []
        issues: list[ScanIssue] = []
        observations: dict[str, tuple[str, str | None] | None] = {}
        changed_paths: set[str] = set()
        for index, group in enumerate(saved):
            if canceled():
                validated.extend(
                    SavedReviewGroup(item.review, item.members, stale=True)
                    for item in saved[index:]
                )
                break
            stale = False
            indexed = {
                row[1] for row in self._images.get_images_by_paths(
                    [member.path for member in group.members]
                )
            }
            for member in group.members:
                if member.path not in indexed:
                    stale = True
                    if member.path not in changed_paths:
                        issues.append(ScanIssue(Path(member.path), _("Image is no longer indexed")))
                        changed_paths.add(member.path)
                if member.path not in observations:
                    path = Path(member.path)
                    sidecar = FilesystemSidecarRepository.sidecar_path(path)
                    try:
                        _identity, checksum = fingerprint_file(path, cancel_check=canceled)
                        try:
                            sidecar.lstat()
                        except FileNotFoundError:
                            sidecar_checksum = None
                        else:
                            _sidecar_identity, sidecar_checksum = fingerprint_file(sidecar, cancel_check=canceled)
                        observations[member.path] = (checksum, sidecar_checksum)
                    except (OSError, ValueError) as exc:
                        observations[member.path] = None
                        if not canceled():
                            issues.append(ScanIssue(path, f"{type(exc).__name__}: {exc}"))
                if observations[member.path] != (member.content_sha256, member.sidecar_sha256):
                    stale = True
                    if observations[member.path] is not None and member.path not in changed_paths:
                        issues.append(ScanIssue(Path(member.path), _("File or sidecar changed since review")))
                        changed_paths.add(member.path)
            validated.append(SavedReviewGroup(group.review, group.members, stale=stale))
        return DuplicateScanReload(tuple(validated), tuple(issues), canceled())

    def scan(
        self,
        *,
        folder_ids: list[int] | None = None,
        set_ids: list[int] | None = None,
        exact: bool = True,
        likely: bool = True,
        maximum_distance: int = 8,
        visual_backend: AiVectorBackend | None = None,
        minimum_similarity: float = 0.9,
        preferred_folder: str = "",
        cancel_check: Callable[[], bool] | None = None,
        on_progress: Callable[[str, int, int], None] | None = None,
        on_group: Callable[[SavedReviewGroup], None] | None = None,
    ) -> DuplicateScanResult:
        if not exact and not likely and visual_backend is None:
            raise ValueError(_("Select at least one duplicate detection method"))
        if likely and not 0 <= maximum_distance <= 63:
            raise ValueError(_("Maximum perceptual-hash distance must be between 0 and 63"))
        if visual_backend is not None and (
            not math.isfinite(minimum_similarity) or not -1 <= minimum_similarity <= 1
        ):
            raise ValueError(_("Minimum visual similarity must be finite and between -1 and 1"))
        canceled = cancel_check or (lambda: False)
        enabled = self._folders.get_enabled_folders()
        selected_ids = set(folder_ids) if folder_ids else {folder.id for folder in enabled}
        selected = [folder for folder in enabled if folder.id in selected_ids]
        if selected_ids != {folder.id for folder in selected}:
            raise ValueError(_("Duplicate scan scope contains a disabled or unknown folder"))
        selected_sets = set(set_ids or ())
        if selected_sets:
            known_sets = {int(row[0]) for row in self._images.conn.execute(
                "SELECT id FROM image_sets"
            ).fetchall()}
            if not selected_sets <= known_sets:
                raise ValueError(_("Duplicate scan scope contains an unknown image set"))
        scope_key = json.dumps({
            "folders": sorted(selected_ids), "exact": exact, "likely": likely,
            **({"sets": sorted(selected_sets)} if selected_sets else {}),
            "maximum_distance": maximum_distance if likely else None,
            "visual": visual_backend is not None,
            "minimum_similarity": minimum_similarity if visual_backend is not None else None,
        }, sort_keys=True, separators=(",", ":"))
        offline = tuple(folder.path for folder in selected if not Path(folder.path).is_dir())
        paths, stamps = self._scoped_paths(selected_ids, selected, selected_sets)
        scan_id = self._reviews.start_scan(scope_key)
        issues: list[ScanIssue] = []
        seen_pairs: set[frozenset[str]] = set()
        exact_members: dict[str, str] = {}
        ai_covered = 0
        ai_total = 0

        def progress(stage: str) -> Callable[[int, int], None]:
            return lambda done, total: on_progress(stage, done, total) if on_progress else None

        def publish(
            match_type: MatchType, group_paths: list[Path],
            expected: str | None = None,
            identities: dict[Path, FileIdentity] | None = None,
        ) -> bool:
            if canceled():
                return False
            members: list[ReviewFile] = []
            try:
                for path in group_paths:
                    identity, checksum = fingerprint_file(path, cancel_check=canceled)
                    if expected is not None and checksum != expected:
                        raise ValueError(_("Image changed since matching: {path}").format(path=path))
                    if identities is not None and identity != identities[path]:
                        raise ValueError(_("Image changed since matching: {path}").format(path=path))
                    sidecar = FilesystemSidecarRepository.sidecar_path(path)
                    try:
                        sidecar.lstat()
                    except FileNotFoundError:
                        sidecar_checksum = None
                    else:
                        _sidecar_identity, sidecar_checksum = fingerprint_file(sidecar, cancel_check=canceled)
                    members.append(ReviewFile(str(path), checksum, sidecar_checksum))
            except (OSError, ValueError) as exc:
                if not canceled():
                    issues.append(ScanIssue(path, f"{type(exc).__name__}: {exc}"))
                return False
            reference = suggest_reference(
                [member.path for member in members],
                preferred_folder if match_type == "exact" else "",
            )
            group = self._reviews.get_or_create(match_type, members, reference)
            self._reviews.add_scan_group(scan_id, group.key)
            if on_group is not None:
                on_group(SavedReviewGroup(group, tuple(members)))
            return True

        def exact_group(group: ExactDuplicateGroup) -> None:
            group_paths = [member.path for member in group.members]
            if publish("exact", group_paths, group.sha256):
                exact_members.update({str(path): group.sha256 for path in group_paths})

        def already_exact(first: str, second: str) -> bool:
            return first in exact_members and exact_members.get(first) == exact_members.get(second)

        def likely_pair(pair: LikelyDuplicate) -> None:
            key = frozenset((str(pair.first), str(pair.second)))
            if key not in seen_pairs and not already_exact(str(pair.first), str(pair.second)):
                published = publish("likely", [pair.first, pair.second], identities={
                    pair.first: pair.first_hash.identity, pair.second: pair.second_hash.identity,
                })
                if published:
                    seen_pairs.add(key)

        def visual_pair(pair: VisualDuplicate) -> None:
            key = frozenset((pair.first, pair.second))
            if key not in seen_pairs and not already_exact(pair.first, pair.second):
                if publish("visual", [Path(pair.first), Path(pair.second)]):
                    seen_pairs.add(key)

        def cached_preview(path: Path) -> Callable[[os.stat_result], Image.Image | None] | None:
            reader = self._preview_reader
            stamp = stamps.get(path)
            if reader is None or stamp is None:
                return None
            raw_path, mtime, size = stamp

            def load(info: os.stat_result) -> Image.Image | None:
                # The preview is named after the indexed stamp; it only
                # represents the file while that stamp still matches.
                if info.st_mtime != mtime or info.st_size != size:
                    return None
                return reader.load(raw_path, mtime, size, draft_edge=PREVIEW_HASH_EDGE)

            return load

        def cached_perceptual_hash(path: Path) -> PerceptualHash:
            identity, checksum = fingerprint_file(path, cancel_check=canceled)
            cached = self._reviews.get_perceptual_hash(str(path), checksum, PERCEPTUAL_HASH_VERSION)
            if cached is not None:
                return PerceptualHash(cached, identity)
            result = perceptual_hash(path, preview=cached_preview(path))
            # Identity covers device, inode, size and mtime, so an unchanged
            # identity means the checksum read above still applies.
            if result.identity != identity or FileIdentity.from_stat(path.lstat()) != identity:
                raise ValueError(_("Image changed while computing perceptual hash: {path}").format(path=path))
            self._reviews.save_perceptual_hash(
                str(path), checksum, result.value, PERCEPTUAL_HASH_VERSION,
            )
            return result

        try:
            if exact and not canceled():
                result = find_exact_duplicates(
                    paths, cancel_check=canceled, on_progress=progress("exact"), on_group=exact_group,
                    on_size_progress=progress("sizes"),
                )
                issues.extend(result.issues)
            if likely and not canceled():
                likely_result = find_likely_duplicates(
                    paths, maximum_distance=maximum_distance, cancel_check=canceled,
                    on_progress=progress("likely"), on_pair=likely_pair,
                    hash_function=cached_perceptual_hash,
                )
                issues.extend(likely_result.issues)
            if visual_backend is not None and not canceled():
                progress("visual_prepare")(0, 0)
                visual_result = find_visual_duplicates(
                    visual_backend, (str(path) for path in paths),
                    minimum_similarity=minimum_similarity, cancel_check=canceled,
                    on_progress=progress("visual"), on_pair=visual_pair,
                )
                issues.extend(visual_result.issues)
                ai_covered, ai_total = visual_result.covered, visual_result.total
            self._reviews.finish_scan(scan_id, "canceled" if canceled() else "completed")
        except Exception:
            self._reviews.finish_scan(scan_id, "failed")
            raise
        return DuplicateScanResult(
            scan_id, scope_key, tuple(self._reviews.scan_groups(scan_id)), tuple(issues),
            offline, ai_covered, ai_total, canceled(),
        )

    def _scoped_paths(
        self, selected_ids: set[int], folders: list[IndexedFolder],
        selected_sets: set[int] | None = None,
    ) -> tuple[list[Path], dict[Path, tuple[str, float, int]]]:
        if not selected_ids:
            return [], {}
        placeholders = ",".join("?" for _ in selected_ids)
        set_clause = ""
        set_params: tuple[int, ...] = ()
        if selected_sets:
            set_placeholders = ",".join("?" for _ in selected_sets)
            set_clause = (
                " AND EXISTS (SELECT 1 FROM image_set_members ism "
                f"WHERE ism.image_id = images.id AND ism.set_id IN ({set_placeholders}))"
            )
            set_params = tuple(sorted(selected_sets))
        rows = self._images.conn.execute(
            "SELECT images.path, images.mtime, images.size FROM images WHERE (EXISTS ("
            "SELECT 1 FROM image_folders WHERE image_folders.image_id = images.id "
            f"AND image_folders.folder_id IN ({placeholders})) "
            "OR NOT EXISTS (SELECT 1 FROM image_folders WHERE image_folders.image_id = images.id))"
            + set_clause,
            tuple(selected_ids) + set_params,
        ).fetchall()
        paths: list[Path] = []
        stamps: dict[Path, tuple[str, float, int]] = {}
        bin_cache: dict[Path, bool] = {}
        for raw_path, mtime, size in rows:
            path = Path(raw_path)
            parent = path.parent
            in_scope = False
            for folder in folders:
                root = Path(folder.path)
                try:
                    relative = path.relative_to(root)
                except ValueError:
                    continue
                if folder.recursive or len(relative.parts) == 1:
                    in_scope = True
                    break
            if not in_scope:
                continue
            if parent not in bin_cache:
                resolved_parent = parent.resolve()
                bin_cache[parent] = any(
                    (ancestor / RECYCLE_BIN_MARKER).is_file()
                    for ancestor in (resolved_parent, *resolved_parent.parents)
                )
            if not bin_cache[parent]:
                paths.append(path)
                stamps[path] = (raw_path, float(mtime), int(size))
        return sorted(paths, key=lambda path: os.path.normcase(str(path))), stamps

from __future__ import annotations

import json
import math
import os
import re
import stat as stat_module
from dataclasses import asdict, dataclass, replace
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
from ..models.duplicate_candidates import DuplicateSearchInfo
from ..models.duplicate_evidence import VisualPairEvidence
from ..tagging.sidecar_repository import FilesystemSidecarRepository
from ..utils.preview_cache import CachedPreviewReader
from .exact_duplicates import (
    ExactDuplicateGroup, ExactMatch, FileIdentity, ScanIssue, fingerprint_file,
)
from .duplicate_cluster_audit import DuplicateClusterAudit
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
    scan_id: str = ""


class _StoredFingerprints:
    """Resolve content digests from the identity-bound cache without reading files.

    A stored digest is used only while the file's live stat still matches the
    ``(size, mtime_ns)`` it was read under. Duplicate scans never read original
    files; only indexing writes digests, and the destructive apply step
    re-reads files unconditionally.
    """

    def __init__(self, images: ImageIndexRepository, paths: list[str]) -> None:
        self._stored = images.get_content_hashes(paths)

    def lookup(self, path: str, identity: FileIdentity) -> str | None:
        entry = self._stored.get(path)
        if entry is not None and (entry[1], entry[2]) == (identity.size, identity.mtime_ns):
            return entry[0]
        return None

    def require(self, path: Path) -> tuple[FileIdentity, str]:
        info = path.lstat()
        if not stat_module.S_ISREG(info.st_mode):
            raise ValueError(_("Not a regular file: {path}").format(path=path))
        identity = FileIdentity.from_stat(info)
        digest = self.lookup(str(path), identity)
        if digest is None:
            raise ValueError(
                _("No current fingerprint: {path}. Index the folder again.").format(path=path)
            )
        return identity, digest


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
        if self._reviews.get_scan(scan_id).state == "failed":
            return DuplicateScanReload(
                tuple(replace(group, stale=True) for group in saved),
                (ScanIssue(Path("."), _("Previous duplicate scan failed; scan again before deciding")),),
                canceled(), scan_id,
            )
        validated: list[SavedReviewGroup] = []
        issues: list[ScanIssue] = []
        observations: dict[str, tuple[str, str | None] | None] = {}
        changed_paths: set[str] = set()
        stored = _StoredFingerprints(
            self._images,
            [member.path for group in saved for member in group.members],
        )
        for index, group in enumerate(saved):
            if canceled():
                validated.extend(
                    replace(item, stale=True)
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
                        _identity, checksum = stored.require(path)
                        try:
                            sidecar.lstat()
                        except FileNotFoundError:
                            sidecar_checksum = None
                        else:
                            _sidecar_identity, sidecar_checksum = fingerprint_file(sidecar, cancel_check=canceled)
                        observations[member.path] = (checksum, sidecar_checksum)
                    except (OSError, ValueError) as exc:
                        observations[member.path] = None
                        if not canceled() and member.path not in changed_paths:
                            issues.append(ScanIssue(path, f"{type(exc).__name__}: {exc}"))
                            changed_paths.add(member.path)
                if observations[member.path] != (member.content_sha256, member.sidecar_sha256):
                    stale = True
                    if observations[member.path] is not None and member.path not in changed_paths:
                        issues.append(ScanIssue(Path(member.path), _("File or sidecar changed since review")))
                        changed_paths.add(member.path)
            validated.append(replace(group, stale=stale))
        return DuplicateScanReload(tuple(validated), tuple(issues), canceled(), scan_id)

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
        nearest_neighbors: int = 5,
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
        if type(nearest_neighbors) is not int or not 1 <= nearest_neighbors <= 1000:
            raise ValueError(_("Nearest-neighbor candidates must be an integer between 1 and 1000"))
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
            "nearest_neighbors": nearest_neighbors if visual_backend is not None else None,
            "visual_algorithm": "bounded-ann-v1" if visual_backend is not None else None,
        }, sort_keys=True, separators=(",", ":"))
        offline = tuple(folder.path for folder in selected if not Path(folder.path).is_dir())
        paths, stamps = self._scoped_paths(selected_ids, selected, selected_sets)
        scan_id = self._reviews.start_scan(scope_key)
        issues: list[ScanIssue] = []
        seen_pairs: dict[frozenset[str], str] = {}
        exact_members: dict[str, str] = {}
        exact_groups: dict[str, str] = {}
        ai_covered = 0
        ai_total = 0
        visual_canceled = False
        search_info: DuplicateSearchInfo | None = None
        metadata: dict[str, object] = {
            "minimum_similarity": minimum_similarity if visual_backend is not None else None,
            "nearest_neighbors": nearest_neighbors if visual_backend is not None else None,
            "nprobe": 0.08 if visual_backend is not None else None,
        }

        def progress(stage: str) -> Callable[[int, int], None]:
            return lambda done, total: on_progress(stage, done, total) if on_progress else None

        # Scans never read original files: only files whose stored fingerprint
        # still matches their live stat participate; the rest are counted and
        # reported once. Indexing (re)creates missing fingerprints.
        stored = _StoredFingerprints(self._images, [str(path) for path in paths])
        eligible: dict[Path, tuple[FileIdentity, str]] = {}
        unhashed = 0
        size_progress = progress("sizes")
        for index, path in enumerate(paths):
            if canceled():
                break
            size_progress(index, len(paths))
            try:
                info = path.lstat()
                if not stat_module.S_ISREG(info.st_mode):
                    raise ValueError(_("Not a regular file"))
            except (OSError, ValueError) as exc:
                issues.append(ScanIssue(path, str(exc)))
                continue
            identity = FileIdentity.from_stat(info)
            digest = stored.lookup(str(path), identity)
            if digest is None:
                unhashed += 1
            else:
                eligible[path] = (identity, digest)
        size_progress(len(paths), len(paths))
        if unhashed:
            issues.append(ScanIssue(Path("."), _(
                "{count} file(s) skipped: no current fingerprint. "
                "Index these folders again to include them."
            ).format(count=unhashed)))
        metadata["unhashed_files"] = unhashed

        def publish(
            match_type: MatchType, group_paths: list[Path],
            expected: str | None = None,
            identities: dict[Path, FileIdentity] | None = None,
        ) -> str | None:
            if canceled():
                return None
            members: list[ReviewFile] = []
            try:
                for path in group_paths:
                    identity, checksum = stored.require(path)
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
                return None
            reference = suggest_reference(
                [member.path for member in members],
                preferred_folder if match_type == "exact" else "",
            )
            group = self._reviews.get_or_create(match_type, members, reference)
            self._reviews.add_scan_group(scan_id, group.key)
            if on_group is not None:
                on_group(SavedReviewGroup(group, tuple(members)))
            return group.key

        def exact_group(group: ExactDuplicateGroup) -> None:
            group_paths = [member.path for member in group.members]
            group_key = publish("exact", group_paths, group.sha256)
            if group_key is not None:
                exact_members.update({str(path): group.sha256 for path in group_paths})
                exact_groups[group.sha256] = group_key

        def already_exact(first: str, second: str) -> bool:
            return first in exact_members and exact_members.get(first) == exact_members.get(second)

        def likely_pair(pair: LikelyDuplicate) -> None:
            key = frozenset((str(pair.first), str(pair.second)))
            if key not in seen_pairs and not already_exact(str(pair.first), str(pair.second)):
                published = publish("likely", [pair.first, pair.second], identities={
                    pair.first: pair.first_hash.identity, pair.second: pair.second_hash.identity,
                })
                if published:
                    seen_pairs[key] = published

        def prepared(info: DuplicateSearchInfo) -> None:
            nonlocal search_info
            search_info = info
            metadata.update(asdict(info))
            self._reviews.save_scan_metadata(scan_id, metadata)

        def visual_pair(pair: VisualDuplicate) -> None:
            key = frozenset((pair.first, pair.second))
            group_key = (
                exact_groups[exact_members[pair.first]]
                if already_exact(pair.first, pair.second) else seen_pairs.get(key)
            )
            if group_key is None:
                group_key = publish("visual", [Path(pair.first), Path(pair.second)])
                if group_key is None:
                    return
                seen_pairs[key] = group_key
            if search_info is None:
                raise RuntimeError(_("AI duplicate search was not prepared"))
            first, second = pair.first_image_id, pair.second_image_id
            first_view, second_view = pair.first_view, pair.second_view
            if first > second:
                first, second = second, first
                first_view, second_view = second_view, first_view
            self._reviews.save_visual_pair(
                scan_id, group_key, VisualPairEvidence(
                    first, second, 1.0 - pair.similarity, first_view, second_view,
                    search_info.profile, search_info.revision,
                ),
            )

        def cached_derivative(path: Path) -> Callable[[os.stat_result], Image.Image | None] | None:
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
                image = reader.load(raw_path, mtime, size, draft_edge=PREVIEW_HASH_EDGE)
                if image is not None:
                    return image
                return reader.load_thumb(raw_path, mtime, size)

            return load

        def cached_perceptual_hash(path: Path) -> PerceptualHash:
            identity, checksum = eligible[path]
            cached = self._reviews.get_perceptual_hash(str(path), checksum, PERCEPTUAL_HASH_VERSION)
            if cached is not None:
                return PerceptualHash(cached, identity)
            # Hash from the cached preview or thumbnail only — never the original.
            result = perceptual_hash(
                path, preview=cached_derivative(path),
                allow_original=False, minimum_edge=1,
            )
            # Identity covers device, inode, size and mtime, so an unchanged
            # identity means the stored checksum still applies.
            if result.identity != identity or FileIdentity.from_stat(path.lstat()) != identity:
                raise ValueError(_("Image changed while computing perceptual hash: {path}").format(path=path))
            self._reviews.save_perceptual_hash(
                str(path), checksum, result.value, PERCEPTUAL_HASH_VERSION,
            )
            return result

        try:
            self._reviews.save_scan_metadata(scan_id, metadata)
            if exact and not canceled():
                by_digest: dict[str, list[Path]] = {}
                for path, (_identity, digest) in eligible.items():
                    by_digest.setdefault(digest, []).append(path)
                exact_progress = progress("exact")
                exact_progress(0, len(by_digest))
                for index, (digest, group_paths) in enumerate(by_digest.items()):
                    if canceled():
                        break
                    if len(group_paths) > 1:
                        exact_group(ExactDuplicateGroup(digest, tuple(
                            ExactMatch(path, eligible[path][0]) for path in group_paths
                        )))
                    exact_progress(index + 1, len(by_digest))
            if likely and not canceled():
                likely_result = find_likely_duplicates(
                    sorted(eligible, key=str), maximum_distance=maximum_distance,
                    cancel_check=canceled,
                    on_progress=progress("likely"), on_pair=likely_pair,
                    hash_function=cached_perceptual_hash,
                )
                issues.extend(likely_result.issues)
            if visual_backend is not None and not canceled():
                progress("visual_prepare")(0, 0)
                visual_result = find_visual_duplicates(
                    visual_backend, (str(path) for path in eligible),
                    minimum_similarity=minimum_similarity, cancel_check=canceled,
                    nearest_neighbors=nearest_neighbors,
                    on_progress=progress("visual"), on_pair=visual_pair,
                    on_prepared=prepared,
                    on_stage=lambda stage: progress(
                        "visual" if stage == "comparing" else "visual_training"
                    )(0, 0),
                )
                issues.extend(visual_result.issues)
                ai_covered, ai_total = visual_result.covered, visual_result.total
                visual_canceled = visual_result.canceled
                metadata.update({
                    "candidate_images": visual_result.candidate_images,
                    "candidate_vectors": visual_result.candidate_vectors,
                    "saturated_images": visual_result.saturated_images,
                    "vector_limit": visual_result.vector_limit,
                    "ai_covered": ai_covered, "ai_total": ai_total,
                })
                self._reviews.save_scan_metadata(scan_id, metadata)
            saved_groups = self._reviews.scan_groups(scan_id)
            DuplicateClusterAudit(self._reviews).run(
                scan_id, saved_groups,
                backend=visual_backend if search_info is not None else None,
                minimum_similarity=minimum_similarity,
                cancel_check=lambda: canceled() or visual_canceled,
                on_progress=progress("visual_audit") if search_info is not None else None,
            )
            if visual_backend is not None and search_info is not None:
                visual_backend.validate_duplicate_search()
            self._reviews.finish_scan(
                scan_id, "canceled" if canceled() or visual_canceled else "completed",
            )
        except Exception:
            self._reviews.finish_scan(scan_id, "failed")
            raise
        return DuplicateScanResult(
            scan_id, scope_key, tuple(self._reviews.scan_groups(scan_id)), tuple(issues),
            offline, ai_covered, ai_total, canceled() or visual_canceled,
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

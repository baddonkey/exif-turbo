from __future__ import annotations

import base64
import logging
import stat
from io import BytesIO
from pathlib import Path
from typing import ClassVar, TypedDict

import numpy as np
from PIL import Image
from PySide6.QtCore import QThread, Signal

from ...config import thumb_cache_dir
from ...data.ai_search_session import AiSearchSession
from ...data.ai_vector_backend import (
    AiVectorBackend,
    AiVectorIndexChangedError,
    AiVectorIndexError,
    AiVectorIndexMissingError,
)
from ...data.image_index_repository import ImageIndexRepository
from ...i18n import _
from ...indexing.ai_indexer_service import RENDERED_SOURCE_EDGE, AiIndexerService
from ...indexing.image_utils import needs_rendered_decode
from ...models.image_search_query import (
    EncodedImageSearch,
    ImageSearchFile,
    ImageSearchQuery,
)
from ...utils.preview_cache import CachedPreviewReader
from ...utils.preview_render import render_preview

_log = logging.getLogger(__name__)

_CROP_VIEWS = ("top_left", "top_right", "bottom_left", "bottom_right")


class ImageSearchInputError(ValueError):
    """The submitted reference does not contain a readable still image."""


class ImageSearchOriginalUnavailableError(ImageSearchInputError):
    """The reference's original file is missing, e.g. its drive is not connected."""


class ImageSearchModelError(RuntimeError):
    """The local image encoder is unavailable."""


class _SearchOrder(TypedDict, total=False):
    stable_image_order: bool


class AiSearchWorker(QThread):
    """Run a CLIP vector search off the GUI thread.

    Encodes *query_text* with the CLIP text encoder, queries the active AI index,
    then hydrates the resulting paths into full image rows from the SQLite DB
    and emits them through the same ``results_ready`` signal shape as
    :class:`~exif_turbo.ui.workers.search_worker.SearchWorker` so the
    controller can reuse ``_on_search_finished`` verbatim.

    Signals
    -------
    results_ready(rows, total, format_counts, serial)
        *rows* is a list of ``(id, path, filename, metadata_json, size, mtime)``
        tuples ordered by cosine similarity (highest first).
        *total* equals ``len(rows)``.
        *format_counts* is always ``[]`` (no file-type facets in AI mode).
        *serial* matches the constructor argument.
    failed(str)
        Emitted if the search raises an exception.
    """

    results_ready: Signal = Signal(list, int, list, int)
    failed: Signal = Signal(str)

    _PRECISION_THRESHOLD: ClassVar[dict[str, float]] = {
        "fine":   0.22,
        "normal": 0.20,
        "broad":  0.18,
    }
    _IMAGE_THRESHOLD: ClassVar[dict[str, float]] = {"fine": 0.88, "normal": 0.82, "broad": 0.75}
    _MAX_RESULTS = 2000

    def __init__(
        self,
        db_path: Path,
        key: str,
        query_text: str | ImageSearchQuery,
        serial: int,
        *,
        precision: str = "normal",
        path_filter: list[str] | None = None,
        ext_filter: str = "",
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
        session: AiSearchSession | None = None,
        encoded_image: EncodedImageSearch | None = None,
        marked_only: bool = False,
        partial_matches: bool = False,
    ) -> None:
        super().__init__()
        self._db_path = db_path
        self._key = key
        self.image_query = query_text if not isinstance(query_text, str) else None
        self._query_text = query_text if isinstance(query_text, str) else ""
        self.encoded_image = encoded_image
        self.image_error_action = ""
        # Reference thumbnail shown while the search runs (set by the controller).
        self.pending_thumbnail = ""
        self._serial = serial
        thresholds = self._IMAGE_THRESHOLD if self.image_query is not None else self._PRECISION_THRESHOLD
        self._threshold = thresholds.get(precision, thresholds["normal"])
        self._marked_only = marked_only
        self._partial_matches = partial_matches
        self._path_filter = path_filter
        self._ext_filter = ext_filter
        self._date_from = date_from
        self._date_to = date_to
        self._image_set_id = image_set_id
        self._session = session or AiSearchSession(db_path)
        self._owns_session = session is None
        # Semantic result paths BEFORE the date filter is applied.  The
        # controller reads this to build the year-histogram so selecting a
        # single year does not collapse the other selectable years.
        self.facet_paths: list[str] = []
        # macOS limits secondary thread stacks to 512 kB by default, which is
        # too small for the lazy torch + open_clip imports.  64 MB gives ample
        # headroom without measurable overhead.
        self.setStackSize(64 * 1024 * 1024)

    def run(self) -> None:
        image_repo: ImageIndexRepository | None = None
        try:
            if self.isInterruptionRequested():
                return
            image_repo = ImageIndexRepository(
                self._db_path, key=self._key, read_only=self.image_query is not None,
            )
            if self.image_query is not None:
                image_repo.conn.execute("BEGIN")
                source_row = self._source_row(image_repo)
                # Indexed references resolve from the stored vector or cached
                # previews inside the lease; only others are decoded up front.
                image = (
                    self._decode_reference(self.image_query)
                    if self.encoded_image is None and source_row is None
                    else None
                )
                with self._session.repository(self._key, read_only=True) as vector_repo:
                    if self.isInterruptionRequested():
                        return
                    rows = self._search(vector_repo, image_repo, image, source_row)
            else:
                with self._session.repository(self._key) as vector_repo:
                    rows = self._search(vector_repo, image_repo)
            if not self.isInterruptionRequested():
                self.results_ready.emit(rows, len(rows), [], self._serial)
        except Exception as exc:  # noqa: BLE001
            if not self.isInterruptionRequested():
                if self.image_query is None:
                    self.failed.emit(str(exc))
                else:
                    self.failed.emit(self._image_error(exc))
        finally:
            if image_repo is not None:
                image_repo.close()
            if self._owns_session:
                self._session.close()
            self._key = ""

    def _source_row(self, image_repo: ImageIndexRepository) -> tuple[str, int, float] | None:
        query = self.image_query
        if not isinstance(query, ImageSearchFile):
            return None
        return image_repo.get_image_search_source(query.path, image_id=query.image_id)

    def _image_error(self, error: Exception) -> str:
        if isinstance(error, ImageSearchInputError):
            cause = error.__cause__ or error
            _log.warning("Image search reference unusable (%s): %s", type(cause).__name__, cause)
        if isinstance(error, ImageSearchOriginalUnavailableError):
            return _("The original file isn't available. Connect its drive and try again.")
        if isinstance(error, ImageSearchInputError):
            return _("Choose one readable image file.")
        if isinstance(error, AiVectorIndexMissingError):
            self.image_error_action = "folders"
            return _("Run AI-Scan in Indexed Folders to search by image.")
        if isinstance(error, AiVectorIndexChangedError):
            return _("The AI index changed during the search. Try the search again.")
        if isinstance(error, AiVectorIndexError):
            self.image_error_action = "folders"
            return _("The AI index is incompatible with the active model. Run AI Full Scan for the affected folders.")
        if isinstance(error, (ImageSearchModelError, ImportError, FileNotFoundError)):
            self.image_error_action = "settings"
            return _("The AI model is unavailable. Check AI search setup in Settings, then run AI-Scan.")
        _log.error("Image search failed (%s)", type(error).__name__)
        return _("Search by image failed. Try the search again.")

    @staticmethod
    def _decode_reference(
        query: ImageSearchQuery,
    ) -> tuple[Image.Image, tuple[int, float] | None]:
        try:
            if isinstance(query, ImageSearchFile):
                before = query.path.stat()
                if not stat.S_ISREG(before.st_mode):
                    raise ImageSearchInputError("not a regular file")
                if needs_rendered_decode(query.path):
                    # Pillow cannot read RAW/video; render like the preview cache does.
                    image = render_preview(str(query.path), RENDERED_SOURCE_EDGE).convert("RGB")
                else:
                    with Image.open(query.path) as original:
                        # MPO is a still JPEG with extra embedded frames (e.g. iPhone
                        # depth/gain maps); its first frame is the photo itself.
                        if getattr(original, "is_animated", False) and original.format != "MPO":
                            raise ImageSearchInputError("animated image")
                        image = AiIndexerService.oriented_rgb(original)
                after = query.path.stat()
                if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
                    raise ImageSearchInputError("file changed while reading")
                return image, (after.st_size, after.st_mtime)
            return Image.frombytes("RGBA", query.size, query.rgba).convert("RGB"), None
        except ImageSearchInputError:
            raise
        except FileNotFoundError as exc:
            raise ImageSearchOriginalUnavailableError from exc
        except (OSError, ValueError, RuntimeError, Image.DecompressionBombError) as exc:
            raise ImageSearchInputError from exc

    @staticmethod
    def _index_still_valid(query: ImageSearchQuery, source_row: tuple[str, int, float]) -> bool:
        """Return whether indexed data may stand in for the original, without reading it.

        True when the original still matches its stored stamp, or when it is
        unreachable (e.g. an unmounted drive) so the index is the best copy.
        """
        if not isinstance(query, ImageSearchFile):
            return False
        try:
            current = query.path.stat()
        except OSError:
            return True
        return stat.S_ISREG(current.st_mode) and (current.st_size, current.st_mtime) == source_row[1:]

    def _cached_reference(
        self, source_row: tuple[str, int, float], *, thumbnail_suffices: bool,
    ) -> Image.Image | None:
        """Load the cached thumbnail or preview AI-Scan would use, if present."""
        path, size, mtime = source_row
        reader = CachedPreviewReader(thumb_cache_dir(self._db_path), self._key)
        image = reader.load_thumb(path, mtime, size) if thumbnail_suffices else None
        return image if image is not None else reader.load(path, mtime, size)

    def _encode_reference(
        self,
        query: ImageSearchQuery,
        decoded: tuple[Image.Image, tuple[int, float] | None] | None,
        source_row: tuple[str, int, float] | None,
        vector_repo: AiVectorBackend,
    ) -> EncodedImageSearch | None:
        cached = self.encoded_image
        if (
            cached is not None
            and cached.profile_id == vector_repo.profile.identifier
            and (cached.crop_vectors or not self._partial_matches)
        ):
            return cached
        image: Image.Image | None = None
        stored: dict[str, np.ndarray] = {}
        if decoded is None and source_row is not None and self._index_still_valid(query, source_row):
            stored = vector_repo.get_view_vectors(source_row[0])
            image = self._cached_reference(source_row, thumbnail_suffices="full" in stored)
        if image is None:
            image, stamp = decoded if decoded is not None else self._decode_reference(query)
            if not stored and source_row is not None and stamp == source_row[1:]:
                stored = vector_repo.get_view_vectors(source_row[0])
        if self.isInterruptionRequested():
            return None
        vector = stored.get("full")
        crop_vectors: tuple[np.ndarray, ...] = ()
        if self._partial_matches:
            crop_vectors = tuple(stored[view] for view in _CROP_VIEWS if view in stored)
        try:
            encoder = AiIndexerService(vector_repo, profile=vector_repo.profile)
            if vector is None:
                vector = encoder.encode_image(image)
            if self._partial_matches and len(crop_vectors) != len(_CROP_VIEWS):
                crops = AiIndexerService.build_image_views(image)[1:]
                crop_vectors = tuple(encoder.encode_image(crop) for _view, crop in crops)
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise ImageSearchModelError from exc
        for candidate in (vector, *crop_vectors):
            if not np.isfinite(candidate).all() or not np.any(candidate):
                raise ImageSearchModelError("The model returned an invalid image embedding")
        if self.isInterruptionRequested():
            return None
        buf = BytesIO()
        image.thumbnail((64, 64))
        image.convert("RGB").save(buf, format="PNG")
        thumbnail = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        return EncodedImageSearch(vector_repo.profile.identifier, vector, thumbnail, crop_vectors)

    def _search_partial(
        self,
        vector_repo: AiVectorBackend,
        hits: list[tuple[str, float]],
        allowed_paths: set[str],
    ) -> list[tuple[str, float]]:
        """Add photos that match one of the reference's crops, keeping each photo's best score."""
        assert self.encoded_image is not None
        best = dict(hits)
        order = {path: index for index, (path, _score) in enumerate(hits)}
        for crop in self.encoded_image.crop_vectors:
            # Crops are compared with full views only; crop-vs-crop mostly matches backgrounds.
            for path, score in vector_repo.search_filtered(
                crop, allowed_paths, top_k=None, threshold=self._threshold, view_key="full",
            ):
                if score > best.get(path, -1.0):
                    best[path] = score
                order.setdefault(path, len(order))
        return sorted(best.items(), key=lambda hit: (-hit[1], order[hit[0]]))

    def _search(
        self,
        vector_repo: AiVectorBackend,
        image_repo: ImageIndexRepository,
        decoded: tuple[Image.Image, tuple[int, float] | None] | None = None,
        source_row: tuple[str, int, float] | None = None,
    ) -> list[tuple[int, str, str, str, int, float]]:
        image_query = self.image_query
        if image_query is not None and not vector_repo.get_vector_count():
            raise AiVectorIndexMissingError
        if image_query is not None:
            self.encoded_image = self._encode_reference(image_query, decoded, source_row, vector_repo)
            if self.encoded_image is None:
                return []
        # Facet scope excludes dates so selecting a year keeps the timeline.
        facet_allowed_paths = image_repo.get_filtered_paths(
            path_filter=self._path_filter,
            ext_filter=self._ext_filter,
            restrict_to_enabled_folders=True,
            image_set_id=self._image_set_id,
            marked_only=self._marked_only,
        )
        if not facet_allowed_paths:
            self.facet_paths = []
            return []

        display_allowed_paths = facet_allowed_paths
        if self._date_from is not None or self._date_to is not None:
            display_allowed_paths = image_repo.get_filtered_paths(
                path_filter=self._path_filter,
                ext_filter=self._ext_filter,
                restrict_to_enabled_folders=True,
                date_from=self._date_from,
                date_to=self._date_to,
                image_set_id=self._image_set_id,
                marked_only=self._marked_only,
            )

        query_text = self._query_text.strip()
        if image_query is not None or query_text:
            if image_query is not None:
                if source_row is not None:
                    facet_allowed_paths.discard(source_row[0])
                assert self.encoded_image is not None
                query_vec = self.encoded_image.vector
            else:
                if not vector_repo.get_vector_count():
                    raise RuntimeError(_(
                        "AI index is empty. Run AI Full Scan for every indexed folder."
                    ))
                query_vec = AiIndexerService(vector_repo).encode_text(query_text)
            order: _SearchOrder = {"stable_image_order": True} if image_query is not None else {}
            hits = vector_repo.search_filtered(
                query_vec,
                facet_allowed_paths,
                top_k=None,
                threshold=self._threshold,
                **order,
            )
            if image_query is not None and self._partial_matches:
                hits = self._search_partial(vector_repo, hits, facet_allowed_paths)
            ranked_facet_paths = [path for path, _ in hits]
            ranked_paths = [
                path for path in ranked_facet_paths if path in display_allowed_paths
            ][:self._MAX_RESULTS]
        else:
            ranked_facet_paths = sorted(facet_allowed_paths)
            ranked_paths = [path for path in ranked_facet_paths if path in display_allowed_paths]

        self.facet_paths = list(ranked_facet_paths)

        rows = image_repo.get_images_by_paths(
            ranked_paths,
            path_filter=self._path_filter,
            ext_filter=self._ext_filter,
            restrict_to_enabled_folders=True,
            date_from=self._date_from,
            date_to=self._date_to,
            image_set_id=self._image_set_id,
        )
        return rows

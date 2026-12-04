from __future__ import annotations

from pathlib import Path

from ..data.image_index_repository import ImageIndexRepository
from ..data.indexed_folder_repository import IndexedFolderRepository
from ..i18n import _
from ..tagging.sidecar_synchronizer import SidecarSynchronizer
from .exact_duplicates import FileIdentity
from .indexer_service import _resolve_captured_at, metadata_to_text
from .metadata_extractor import MetadataExtractor


class RecycleBinReindexer:
    """Reindex a restored image before its recovery copy is removed."""

    def __init__(
        self,
        images: ImageIndexRepository,
        folders: IndexedFolderRepository,
        extractor: MetadataExtractor,
    ) -> None:
        self._images = images
        self._folders = folders
        self._extractor = extractor

    def __call__(self, path: Path) -> bool:
        resolved = path.resolve()
        folder_ids: list[int] = []
        for folder in self._folders.get_enabled_folders():
            root = Path(folder.path).resolve()
            if resolved.is_relative_to(root) and (
                folder.recursive or resolved.parent == root
            ):
                folder_ids.append(folder.id)
        if not folder_ids:
            return False
        before = path.stat()
        metadata = self._extractor.extract(path)
        if not metadata:
            raise ValueError(_("Could not extract metadata for restored file: {path}").format(path=path))
        if FileIdentity.from_stat(path.stat()) != FileIdentity.from_stat(before):
            raise ValueError(_("Restored file changed while indexing: {path}").format(path=path))
        text = metadata_to_text(metadata)
        captured_at = _resolve_captured_at(metadata, path, before.st_mtime)
        for folder_id in folder_ids:
            self._images.upsert_image(
                str(path), path.name, before.st_mtime, before.st_size, metadata, text,
                folder_id=folder_id, captured_at=captured_at,
            )
        result = SidecarSynchronizer(self._images).synchronize(
            [str(path)], force=True, preserve_legacy_tags=True
        )
        if result.error_count:
            raise ValueError(_("Could not synchronize the restored sidecar: {path}").format(path=path))
        return True

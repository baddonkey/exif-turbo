from __future__ import annotations

import logging
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickImageProvider

from ...utils.media_cipher import MediaCipher
from ...utils.preview_render import render_preview_bytes
from .preview_image_provider import _effective_target, _pil_to_qimage

_log = logging.getLogger(__name__)

StoredPreview = tuple[Path, MediaCipher]


class RecycleBinImageProvider(QQuickImageProvider):
    """Decrypt Recycle Bin copies in memory for previews.

    QML usage::

        Image { source: "image://recyclebin/" + entryId }

    Decrypted media never touches the disk.  *resolver* maps an entry ID to
    its stored path and cipher, or ``None`` while the bin is locked.
    """

    def __init__(self, resolver: Callable[[str], StoredPreview | None]) -> None:
        super().__init__(
            QQuickImageProvider.ImageType.Image,
            QQuickImageProvider.Flag.ForceAsynchronousImageLoading,
        )
        self._resolver = resolver

    def requestImage(  # type: ignore[override]
        self, id: str, size: QSize, requestedSize: QSize
    ) -> QImage:
        entry_id = urllib.parse.unquote(id.split("?", 1)[0])
        image = QImage()
        try:
            stored = self._resolver(entry_id)
            if stored is not None:
                path, cipher = stored
                data = cipher.read_bytes(path)
                image = _pil_to_qimage(
                    render_preview_bytes(data, path.suffix, _effective_target(requestedSize))
                )
        except Exception as exc:  # noqa: BLE001 — show an empty preview instead of crashing QML
            _log.warning("Recycle Bin preview failed for %s: %s", entry_id, exc)
            image = QImage()
        size.setWidth(image.width())
        size.setHeight(image.height())
        return image

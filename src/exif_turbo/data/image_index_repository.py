from __future__ import annotations

import json
import math
import os
import re
import unicodedata
from collections import Counter
from os.path import commonpath
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Sequence, Tuple

import sqlcipher3

from ..metadata_values import (
    extract_embedded_description,
    extract_embedded_keyword_labels,
    metadata_text_without_embedded_keywords,
)
from ..models.image_sidecar import ImageSidecar
from ..models.hybrid_search_state import HybridSearchState
from ..search_query import ParsedSearchQuery, StructuredSearchFilter, parse_search_query
from ._connection import open_encrypted_connection, rekey_connection
from .password_policy import validate_new_database_password
from .sidecar_sync_state import SidecarSyncState

# Width/height key-pairs tried in priority order (exiftool -g1 format).
_DIM_KEY_PAIRS: tuple[tuple[str, str], ...] = (
    ("File:ImageWidth", "File:ImageHeight"),
    ("ExifIFD:ExifImageWidth", "ExifIFD:ExifImageHeight"),
    ("IFD0:ImageWidth", "IFD0:ImageHeight"),
    ("PNG:ImageWidth", "PNG:ImageHeight"),
)
_STRUCTURED_SEARCH_MIGRATION = "structured-search-index-v1"
_TEXT_NOT_FTS_MIGRATION = "text-not-fts-v1"


class EmptyImageSetReplaceError(ValueError):
    """Raised when replacing a set with an empty filter result needs consent."""


class ImageSetFilterReapplyCanceled(Exception):
    def __init__(self, processed: int, added: int = 0, removed: int = 0) -> None:
        super().__init__("Image-set filter reapply was canceled.")
        self.processed = processed
        self.added = added
        self.removed = removed


def _try_parse_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _pixel_count_from_meta(meta_json: str) -> int:
    """Parse width * height from stored exiftool JSON metadata.

    Returns 0 when no recognised dimension keys are found.
    """
    try:
        meta = json.loads(meta_json)
        for w_key, h_key in _DIM_KEY_PAIRS:
            w = meta.get(w_key)
            h = meta.get(h_key)
            if w and h:
                return int(float(w)) * int(float(h))
    except Exception:  # noqa: BLE001
        pass
    return 0


def _normalize_search_value(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip()).casefold()


class ImageIndexRepository:
    def __init__(
        self, db_path: Path, key: str | None = None, *, read_only: bool = False
    ) -> None:
        self.db_path = db_path
        self.conn = open_encrypted_connection(
            db_path,
            key,
            cache_size_kb=32_000,
            extra_pragmas=("PRAGMA mmap_size=268435456;",),
            read_only=read_only,
        )
        self.conn.create_function("try_number", 1, _try_parse_number)
        if not read_only:
            self.init_db()

    def change_password(self, new_password: str) -> None:
        """Re-encrypt the SQLCipher database under *new_password*.

        The repository must already be unlocked (i.e. opened with the
        correct current key in :py:meth:`__init__`).  Raises
        :class:`sqlcipher3.DatabaseError` if SQLCipher refuses the rekey.

        SQLCipher silently no-ops ``PRAGMA rekey`` while the database is in
        WAL journal mode, so we checkpoint, switch to DELETE, rekey, and
        switch back to WAL.  We also verify the new key is in effect by
        running a query under it before returning.
        """
        validate_new_database_password(new_password)
        # Drain & remove the WAL so rekey can rewrite every page.
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.execute("PRAGMA journal_mode=DELETE")
        rekey_connection(self.conn, new_password)
        self.conn.commit()
        # Restore WAL for normal operation on the now-rekeyed database.
        self.conn.execute("PRAGMA journal_mode=WAL")
        # Sanity check: a query must succeed under the new key.  If the rekey
        # silently failed this will raise sqlcipher3.DatabaseError.
        self.conn.execute("SELECT count(*) FROM sqlite_master").fetchone()

    def init_db(self) -> None:
        had_description_cache = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'image_descriptions'"
        ).fetchone() is not None
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS images (
                id INTEGER PRIMARY KEY,
                path TEXT UNIQUE NOT NULL,
                filename TEXT NOT NULL,
                ext TEXT NOT NULL DEFAULT '',
                mtime REAL NOT NULL,
                size INTEGER NOT NULL,
                metadata_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS image_sets (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                normalized_name TEXT NOT NULL UNIQUE,
                apply_filter_json TEXT,
                apply_filter_version INTEGER,
                saved_search_json TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS image_set_members (
                set_id INTEGER NOT NULL REFERENCES image_sets(id) ON DELETE CASCADE,
                image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                PRIMARY KEY (set_id, image_id)
            );

            CREATE INDEX IF NOT EXISTS idx_image_set_members_image
                ON image_set_members(image_id);

            CREATE VIRTUAL TABLE IF NOT EXISTS images_fts
            USING fts5(path, filename, metadata_text, tags_text);

            CREATE VIRTUAL TABLE IF NOT EXISTS images_non_tag_fts
            USING fts5(path, filename, metadata_text, custom_description);

            CREATE TRIGGER IF NOT EXISTS images_non_tag_fts_image_delete
            AFTER DELETE ON images BEGIN
                DELETE FROM images_non_tag_fts WHERE rowid = old.id;
            END;

            CREATE TABLE IF NOT EXISTS image_sidecar_state (
                image_id INTEGER PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE,
                sidecar_path TEXT NOT NULL,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                checksum TEXT NOT NULL,
                schema_version INTEGER NOT NULL,
                sync_status TEXT NOT NULL,
                exclude_all_embedded_tags INTEGER NOT NULL DEFAULT 0,
                error TEXT
            );

            CREATE TABLE IF NOT EXISTS image_free_tags (
                image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                normalized_label TEXT NOT NULL,
                position INTEGER NOT NULL,
                display_label TEXT NOT NULL,
                PRIMARY KEY (image_id, normalized_label)
            );

            CREATE TABLE IF NOT EXISTS image_embedded_tags (
                image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                normalized_label TEXT NOT NULL,
                display_label TEXT NOT NULL,
                PRIMARY KEY (image_id, normalized_label)
            );

            CREATE TABLE IF NOT EXISTS image_tag_exclusions (
                image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                normalized_label TEXT NOT NULL,
                PRIMARY KEY (image_id, normalized_label)
            );

            CREATE TABLE IF NOT EXISTS image_descriptions (
                image_id INTEGER PRIMARY KEY REFERENCES images(id) ON DELETE CASCADE,
                description TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS image_description_texts (
                id INTEGER PRIMARY KEY,
                image_id INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                source TEXT NOT NULL CHECK (source IN ('embedded', 'custom')),
                normalized_description TEXT NOT NULL,
                UNIQUE (image_id, source)
            );

            CREATE TABLE IF NOT EXISTS free_tag_catalog (
                normalized_label TEXT PRIMARY KEY,
                display_label TEXT NOT NULL,
                last_used_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS completed_migrations (
                name TEXT PRIMARY KEY,
                completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_images_filename  ON images(filename COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_images_path_nocase ON images(path COLLATE NOCASE);
            CREATE INDEX IF NOT EXISTS idx_images_mtime      ON images(mtime DESC);
            CREATE INDEX IF NOT EXISTS idx_images_size       ON images(size DESC);
            CREATE INDEX IF NOT EXISTS idx_image_free_tags_label
                ON image_free_tags(normalized_label, image_id);
            CREATE INDEX IF NOT EXISTS idx_image_embedded_tags_label
                ON image_embedded_tags(normalized_label, image_id);
            CREATE INDEX IF NOT EXISTS idx_image_tag_exclusions_label
                ON image_tag_exclusions(normalized_label, image_id);

            CREATE TABLE IF NOT EXISTS image_folders (
                image_id  INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
                folder_id INTEGER NOT NULL,
                PRIMARY KEY (image_id, folder_id)
            );

            CREATE INDEX IF NOT EXISTS idx_image_folders_folder ON image_folders(folder_id);
            """
        )
        self._init_description_search_index()
        set_columns = {
            row[1] for row in self.conn.execute("PRAGMA table_info(image_sets)").fetchall()
        }
        if "saved_search_json" not in set_columns:
            self.conn.execute("ALTER TABLE image_sets ADD COLUMN saved_search_json TEXT")
            self.conn.commit()
        sidecar_state_columns = {
            row[1]
            for row in self.conn.execute(
                "PRAGMA table_info(image_sidecar_state)"
            ).fetchall()
        }
        if "exclude_all_embedded_tags" not in sidecar_state_columns:
            self.conn.execute(
                "ALTER TABLE image_sidecar_state ADD COLUMN "
                "exclude_all_embedded_tags INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.commit()
        if not had_description_cache:
            # Older readers preserved descriptions as unknown fields but did not cache them.
            self.conn.execute("UPDATE image_sidecar_state SET mtime_ns = -1")
        self._migrate_fts_tags_text()
        self.conn.commit()
        # Add marked column for existing databases (one-time migration).
        existing_cols = {
            row[1]
            for row in self.conn.execute("PRAGMA table_info(images)").fetchall()
        }
        if "marked" not in existing_cols:
            self.conn.execute(
                "ALTER TABLE images ADD COLUMN marked INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.commit()
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_images_marked ON images(marked)"
        )
        if "captured_at" not in existing_cols:
            self.conn.execute(
                "ALTER TABLE images ADD COLUMN captured_at INTEGER"
            )
            self.conn.commit()
        if "ext" not in existing_cols:
            self.conn.execute(
                "ALTER TABLE images ADD COLUMN ext TEXT NOT NULL DEFAULT ''"
            )
            self.conn.commit()
        if "content_sha256" not in existing_cols:
            # Whole-file digest cached when the preview builder or a duplicate
            # scan reads the original, bound to the stat identity of that read.
            for statement in (
                "ALTER TABLE images ADD COLUMN content_sha256 TEXT",
                "ALTER TABLE images ADD COLUMN content_sha256_size INTEGER",
                "ALTER TABLE images ADD COLUMN content_sha256_mtime_ns INTEGER",
            ):
                self.conn.execute(statement)
            self.conn.commit()
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_images_ext ON images(ext)"
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_images_captured_at ON images(captured_at)"
        )
        self._backfill_ext_column()
        self.conn.commit()
        # Backfill image_folders for images indexed before this join table was
        # introduced (one-time migration, idempotent via INSERT OR IGNORE).
        cur = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='indexed_folders'"
        )
        if cur.fetchone():
            has_assoc = self.conn.execute(
                "SELECT 1 FROM image_folders LIMIT 1"
            ).fetchone()
            if has_assoc is None:
                self.conn.execute(
                    "INSERT OR IGNORE INTO image_folders (image_id, folder_id) "
                    "SELECT i.id, f.id FROM images i, indexed_folders f "
                    "WHERE instr(lower(i.path), lower(f.path || ?)) = 1",
                    (os.sep,),
                )
                self.conn.commit()
        self._migrate_structured_search_indexes()
        self._migrate_non_tag_text_fts()

    def upsert_image(
        self,
        path: str,
        filename: str,
        mtime: float,
        size: int,
        metadata: dict,
        metadata_text: str,
        *,
        folder_id: int | None = None,
        captured_at: float | None = None,
    ) -> None:
        self.upsert_images_batch([(path, filename, mtime, size, metadata, metadata_text, folder_id, captured_at)])

    def upsert_images_batch(
        self,
        items: Sequence[tuple[str, str, float, int, dict, str, int | None, float | None]],
    ) -> None:
        """Write multiple images in a single transaction for bulk-insert efficiency."""
        if not items:
            return
        with self.conn:
            for path, filename, mtime, size, metadata, metadata_text, folder_id, captured_at in items:
                metadata_json = json.dumps(metadata, ensure_ascii=False)
                ext = self._canonical_ext_from_filename(filename)
                self.conn.execute(
                    """
                    INSERT INTO images (path, filename, ext, mtime, size, metadata_json, captured_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        filename=excluded.filename,
                        ext=excluded.ext,
                        mtime=excluded.mtime,
                        size=excluded.size,
                        metadata_json=excluded.metadata_json,
                        captured_at=excluded.captured_at
                    """,
                    (path, filename, ext, mtime, size, metadata_json, captured_at),
                )
                image_id_row = self.conn.execute(
                    "SELECT id FROM images WHERE path = ?", (path,)
                ).fetchone()
                if image_id_row is not None:
                    self._replace_embedded_search_data(int(image_id_row[0]), metadata)
                    self._refresh_non_tag_fts_row(
                        path,
                        metadata_text=metadata_text_without_embedded_keywords(metadata),
                    )
                self._refresh_fts_row(path, metadata_text=metadata_text)
                if folder_id is not None:
                    self.conn.execute(
                        "INSERT OR IGNORE INTO image_folders (image_id, folder_id) "
                        "VALUES ((SELECT id FROM images WHERE path = ?), ?)",
                        (path, folder_id),
                    )

    def replace_custom_tags_and_sidecar_state(
        self,
        image_path: str,
        sidecar: ImageSidecar,
        *,
        sidecar_path: str,
        sidecar_mtime_ns: int,
        sidecar_size: int,
        sidecar_checksum: str,
        sync_status: str,
        sync_error: str | None = None,
    ) -> None:
        """Atomically replace custom tags, description, sync state, and FTS text."""
        image_row = self.conn.execute(
            "SELECT id FROM images WHERE path = ?", (image_path,)
        ).fetchone()
        if image_row is None:
            raise ValueError(f"image is not indexed: {image_path}")
        image_id = int(image_row[0])

        with self.conn:
            self.conn.execute(
                "INSERT INTO image_descriptions (image_id, description) VALUES (?, ?) "
                "ON CONFLICT(image_id) DO UPDATE SET description=excluded.description",
                (image_id, sidecar.description),
            )
            self._replace_description_search_text(
                image_id, "custom", sidecar.description
            )
            self.conn.execute(
                "DELETE FROM image_free_tags WHERE image_id = ?", (image_id,)
            )
            for position, label in enumerate(sidecar.free_tags):
                normalized_label = _normalize_search_value(label)
                self.conn.execute(
                    "INSERT INTO image_free_tags "
                    "(image_id, normalized_label, position, display_label) "
                    "VALUES (?, ?, ?, ?)",
                    (image_id, normalized_label, position, label),
                )
                self.conn.execute(
                    """
                    INSERT INTO free_tag_catalog (
                        normalized_label, display_label, last_used_at
                    ) VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(normalized_label) DO UPDATE SET
                        last_used_at=CURRENT_TIMESTAMP
                    """,
                    (normalized_label, label),
                )
            self.conn.execute(
                "DELETE FROM image_tag_exclusions WHERE image_id = ?", (image_id,)
            )
            for label in sidecar.excluded_embedded_tags:
                self.conn.execute(
                    "INSERT OR IGNORE INTO image_tag_exclusions "
                    "(image_id, normalized_label) VALUES (?, ?)",
                    (image_id, _normalize_search_value(label)),
                )
            self.conn.execute(
                """
                INSERT INTO image_sidecar_state (
                    image_id, sidecar_path, mtime_ns, size, checksum,
                    schema_version, sync_status, exclude_all_embedded_tags, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(image_id) DO UPDATE SET
                    sidecar_path=excluded.sidecar_path,
                    mtime_ns=excluded.mtime_ns,
                    size=excluded.size,
                    checksum=excluded.checksum,
                    schema_version=excluded.schema_version,
                    sync_status=excluded.sync_status,
                    exclude_all_embedded_tags=excluded.exclude_all_embedded_tags,
                    error=excluded.error
                """,
                (
                    image_id,
                    sidecar_path,
                    sidecar_mtime_ns,
                    sidecar_size,
                    sidecar_checksum,
                    sidecar.schema_version,
                    sync_status,
                    int(sidecar.exclude_all_embedded_tags),
                    sync_error,
                ),
            )
            self._refresh_fts_row(
                image_path,
                tags_text=self._build_tags_text(image_id),
            )
            self._refresh_non_tag_fts_row(image_path)

    def get_description(self, image_path: str) -> str:
        row = self.conn.execute(
            "SELECT description FROM image_descriptions "
            "WHERE image_id = (SELECT id FROM images WHERE path = ?)",
            (image_path,),
        ).fetchone()
        return "" if row is None else str(row[0])

    def get_free_tags(self, image_path: str) -> tuple[str, ...]:
        rows = self.conn.execute(
            """
            SELECT display_label
            FROM image_free_tags
            WHERE image_id = (SELECT id FROM images WHERE path = ?)
            ORDER BY position
            """,
            (image_path,),
        ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def get_indexed_image_path(self, image_id: int) -> str | None:
        row = self.conn.execute(
            "SELECT path FROM images WHERE id = ?", (image_id,)
        ).fetchone()
        return None if row is None else str(row[0])

    def get_indexed_image_preview_info(
        self,
        image_id: int,
    ) -> tuple[str, float, int] | None:
        row = self.conn.execute(
            "SELECT path, mtime, size FROM images WHERE id = ?", (image_id,)
        ).fetchone()
        if row is None:
            return None
        return str(row[0]), float(row[1]), int(row[2])

    def search_free_tags(self, query: str, *, limit: int = 20) -> tuple[str, ...]:
        normalized_query = _normalize_search_value(query)
        rows = self.conn.execute(
            """
            SELECT display_label
            FROM free_tag_catalog
            WHERE instr(normalized_label, ?) > 0
            ORDER BY
                CASE
                    WHEN normalized_label = ? THEN 0
                    WHEN substr(normalized_label, 1, length(?)) = ? THEN 1
                    ELSE 2
                END,
                last_used_at DESC,
                display_label COLLATE NOCASE
            LIMIT ?
            """,
            (
                normalized_query,
                normalized_query,
                normalized_query,
                normalized_query,
                max(1, min(limit, 100)),
            ),
        ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def resolve_free_tag(self, label: str) -> str | None:
        row = self.conn.execute(
            "SELECT display_label FROM free_tag_catalog WHERE normalized_label = ?",
            (_normalize_search_value(label),),
        ).fetchone()
        return None if row is None else str(row[0])

    def get_sidecar_sync_state(self, image_path: str) -> SidecarSyncState | None:
        row = self.conn.execute(
            """
            SELECT state.sidecar_path, state.mtime_ns, state.size,
                   state.checksum, state.schema_version, state.sync_status,
                   state.error
            FROM image_sidecar_state AS state
            JOIN images ON images.id = state.image_id
            WHERE images.path = ?
            """,
            (image_path,),
        ).fetchone()
        if row is None:
            return None
        return SidecarSyncState(
            sidecar_path=str(row[0]),
            mtime_ns=int(row[1]),
            size=int(row[2]),
            checksum=str(row[3]),
            schema_version=int(row[4]),
            sync_status=str(row[5]),
            error=None if row[6] is None else str(row[6]),
        )

    def get_sidecar_sync_image_paths(self) -> tuple[str, ...]:
        rows = self.conn.execute(
            """
            SELECT images.path
            FROM image_sidecar_state AS state
            JOIN images ON images.id = state.image_id
            """
        ).fetchall()
        return tuple(str(row[0]) for row in rows)

    def record_sidecar_sync_error(
        self,
        image_path: str,
        *,
        sidecar_path: str,
        sidecar_mtime_ns: int,
        sidecar_size: int,
        sidecar_checksum: str,
        sync_error: str,
    ) -> None:
        """Record an observed invalid sidecar without changing accepted tags."""
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO image_sidecar_state (
                    image_id, sidecar_path, mtime_ns, size, checksum,
                    schema_version, sync_status, error
                )
                SELECT id, ?, ?, ?, ?, 0, 'error', ?
                FROM images WHERE path = ?
                ON CONFLICT(image_id) DO UPDATE SET
                    sidecar_path=excluded.sidecar_path,
                    mtime_ns=excluded.mtime_ns,
                    size=excluded.size,
                    checksum=excluded.checksum,
                    sync_status=excluded.sync_status,
                    error=excluded.error
                """,
                (
                    sidecar_path,
                    sidecar_mtime_ns,
                    sidecar_size,
                    sidecar_checksum,
                    sync_error,
                    image_path,
                ),
            )

    def clear_custom_tags_and_sidecar_state(self, image_path: str) -> None:
        """Clear derived sidecar data without touching the filesystem sidecar."""
        image_row = self.conn.execute(
            "SELECT id FROM images WHERE path = ?", (image_path,)
        ).fetchone()
        if image_row is None:
            return
        image_id = int(image_row[0])
        with self.conn:
            self.conn.execute(
                "DELETE FROM image_descriptions WHERE image_id = ?", (image_id,)
            )
            self.conn.execute(
                "DELETE FROM image_description_texts "
                "WHERE image_id = ? AND source = 'custom'",
                (image_id,),
            )
            self.conn.execute(
                "DELETE FROM image_free_tags "
                "WHERE image_id = ?",
                (image_id,),
            )
            self.conn.execute(
                "DELETE FROM image_tag_exclusions WHERE image_id = ?", (image_id,)
            )
            self.conn.execute(
                "DELETE FROM image_sidecar_state "
                "WHERE image_id = ?",
                (image_id,),
            )
            self._refresh_fts_row(
                image_path,
                tags_text=self._build_tags_text(image_id),
            )
            self._refresh_non_tag_fts_row(image_path)

    def migration_completed(self, name: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM completed_migrations WHERE name = ?", (name,)
        ).fetchone() is not None

    def mark_migration_completed(self, name: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO completed_migrations (name) VALUES (?)",
                (name,),
            )

    def remove_controlled_tagging_data(self) -> None:
        """Remove vocabulary tags and proposals while retaining free tags."""
        images = self.conn.execute("SELECT id, path FROM images").fetchall()
        with self.conn:
            for table in (
                "accepted_image_tag_aliases",
                "accepted_image_tags",
                "tgm_concept_search_labels",
                "image_tag_proposals",
            ):
                self.conn.execute(f"DROP TABLE IF EXISTS {table}")
            for image_id, image_path in images:
                self._refresh_fts_row(
                    str(image_path),
                    tags_text=self._build_tags_text(int(image_id)),
                )

    def delete_missing(
        self,
        existing_paths: Iterable[str],
        folder_roots: List[str] | None = None,
        folder_id: int | None = None,
    ) -> None:
        # Load the keep-set into a temporary table so the DELETE can be a
        # single set-difference operation instead of O(N) individual statements.
        with self.conn:
            self.conn.execute(
                "CREATE TEMPORARY TABLE IF NOT EXISTS _keep_paths (path TEXT PRIMARY KEY)"
            )
            self.conn.execute("DELETE FROM _keep_paths")
            self.conn.executemany(
                "INSERT OR IGNORE INTO _keep_paths (path) VALUES (?)",
                ((p,) for p in existing_paths),
            )
            if folder_id is not None:
                # n:m model: remove this folder's associations for images that
                # were not found during the scan, then delete images that have
                # no remaining folder associations (orphans) scoped to this
                # folder's path so images from other scopes are not touched.
                self.conn.execute(
                    "DELETE FROM image_folders "
                    "WHERE folder_id = ? "
                    "AND image_id IN ("
                    "  SELECT id FROM images "
                    "  WHERE path NOT IN (SELECT path FROM _keep_paths)"
                    ")",
                    (folder_id,),
                )
                if folder_roots:
                    prefixes = [
                        r if r.endswith(os.sep) else r + os.sep
                        for r in folder_roots
                    ]
                    self.conn.execute(
                        "CREATE TEMPORARY TABLE IF NOT EXISTS _scan_roots"
                        " (prefix TEXT PRIMARY KEY)"
                    )
                    self.conn.execute("DELETE FROM _scan_roots")
                    self.conn.executemany(
                        "INSERT OR IGNORE INTO _scan_roots (prefix) VALUES (?)",
                        ((p,) for p in prefixes),
                    )
                    self.conn.execute(
                        "DELETE FROM images_fts WHERE path IN ("
                        "  SELECT i.path FROM images i"
                        "  WHERE i.path NOT IN (SELECT path FROM _keep_paths)"
                        "  AND i.id NOT IN (SELECT image_id FROM image_folders)"
                        "  AND EXISTS"
                        "    (SELECT 1 FROM _scan_roots WHERE instr(lower(i.path), lower(prefix)) = 1)"
                        ")"
                    )
                    self.conn.execute(
                        "DELETE FROM images"
                        " WHERE path NOT IN (SELECT path FROM _keep_paths)"
                        " AND id NOT IN (SELECT image_id FROM image_folders)"
                        " AND EXISTS"
                        "   (SELECT 1 FROM _scan_roots WHERE instr(lower(images.path), lower(prefix)) = 1)"
                    )
                    self.conn.execute("DROP TABLE IF EXISTS _scan_roots")
            elif folder_roots:
                # Legacy / CLI path: scope deletions to rows under the scanned
                # folder roots.  Rows from other folders are left untouched.
                prefixes = [
                    r if r.endswith(os.sep) else r + os.sep
                    for r in folder_roots
                ]
                self.conn.execute(
                    "CREATE TEMPORARY TABLE IF NOT EXISTS _scan_roots"
                    " (prefix TEXT PRIMARY KEY)"
                )
                self.conn.execute("DELETE FROM _scan_roots")
                self.conn.executemany(
                    "INSERT OR IGNORE INTO _scan_roots (prefix) VALUES (?)",
                    ((p,) for p in prefixes),
                )
                self.conn.execute(
                    "DELETE FROM images_fts WHERE path IN ("
                    "  SELECT i.path FROM images i"
                    "  WHERE i.path NOT IN (SELECT path FROM _keep_paths)"
                    "  AND EXISTS"
                        "    (SELECT 1 FROM _scan_roots WHERE instr(lower(i.path), lower(prefix)) = 1)"
                    ")"
                )
                self.conn.execute(
                    "DELETE FROM images"
                    " WHERE path NOT IN (SELECT path FROM _keep_paths)"
                    " AND EXISTS"
                        "   (SELECT 1 FROM _scan_roots WHERE instr(lower(images.path), lower(prefix)) = 1)"
                )
                self.conn.execute("DROP TABLE IF EXISTS _scan_roots")
            else:
                self.conn.execute(
                    "DELETE FROM images_fts WHERE path IN "
                    "(SELECT path FROM images WHERE path NOT IN (SELECT path FROM _keep_paths))"
                )
                self.conn.execute(
                    "DELETE FROM images WHERE path NOT IN (SELECT path FROM _keep_paths)"
                )
            self.conn.execute("DROP TABLE IF EXISTS _keep_paths")

    @staticmethod
    def _normalize_image_set_name(name: str) -> tuple[str, str]:
        if not isinstance(name, str):
            raise ValueError("Set name must be text.")
        display_name = name.strip()
        if not display_name or any(ord(character) < 32 for character in display_name):
            raise ValueError("Set name must not be empty or contain control characters.")
        return display_name, display_name.casefold()

    @staticmethod
    def _serialize_image_set_filter(
        apply_filter: Mapping[str, Any] | None,
    ) -> str | None:
        if apply_filter is None:
            return None
        return json.dumps(apply_filter, ensure_ascii=False, sort_keys=True)

    def create_image_set(
        self,
        name: str,
        apply_filter: Mapping[str, Any] | None = None,
    ) -> int:
        display_name, normalized_name = self._normalize_image_set_name(name)
        filter_json = self._serialize_image_set_filter(apply_filter)
        try:
            with self.conn:
                cursor = self.conn.execute(
                    "INSERT INTO image_sets "
                    "(name, normalized_name, apply_filter_json, apply_filter_version) "
                    "VALUES (?, ?, ?, ?)",
                    (display_name, normalized_name, filter_json, 1 if filter_json else None),
                )
                set_id = cursor.lastrowid
                if set_id is None:
                    raise RuntimeError("Image set insert did not return a row ID")
                return set_id
        except Exception as exc:  # noqa: BLE001 — translate only the name constraint
            if "image_sets.normalized_name" not in str(exc):
                raise
            raise ValueError(f"A set named '{display_name}' already exists.") from exc

    def rename_image_set(self, set_id: int, name: str) -> None:
        display_name, normalized_name = self._normalize_image_set_name(name)
        try:
            with self.conn:
                cursor = self.conn.execute(
                    "UPDATE image_sets SET name = ?, normalized_name = ?, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (display_name, normalized_name, set_id),
                )
                if cursor.rowcount == 0:
                    raise KeyError(f"Image set {set_id} does not exist.")
        except Exception as exc:  # noqa: BLE001 — translate only the name constraint
            if "image_sets.normalized_name" not in str(exc):
                raise
            raise ValueError(f"A set named '{display_name}' already exists.") from exc

    def delete_image_set(self, set_id: int) -> bool:
        with self.conn:
            cursor = self.conn.execute("DELETE FROM image_sets WHERE id = ?", (set_id,))
            return cursor.rowcount > 0

    def set_image_set_filter(
        self,
        set_id: int,
        apply_filter: Mapping[str, Any] | None,
    ) -> None:
        if apply_filter is not None:
            self._compile_image_set_filter_node(apply_filter)
        filter_json = self._serialize_image_set_filter(apply_filter)
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE image_sets SET apply_filter_json = ?, "
                "apply_filter_version = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (filter_json, 1 if filter_json else None, set_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Image set {set_id} does not exist.")

    def list_image_sets(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT s.id, s.name, s.apply_filter_json, s.apply_filter_version, s.saved_search_json, "
            "COUNT(m.image_id) "
            "FROM image_sets s LEFT JOIN image_set_members m ON m.set_id = s.id "
            "GROUP BY s.id ORDER BY s.normalized_name, s.id"
        ).fetchall()
        return [
            {
                "id": int(set_id),
                "name": str(name),
                "apply_filter": json.loads(filter_json) if filter_json is not None else None,
                "apply_filter_version": filter_version,
                "saved_search": json.loads(saved_search) if saved_search is not None else None,
                "member_count": int(member_count),
            }
            for set_id, name, filter_json, filter_version, saved_search, member_count in rows
        ]

    def set_image_set_search_state(self, set_id: int, state: HybridSearchState) -> None:
        validated = HybridSearchState.from_dict(state.to_dict())
        with self.conn:
            cursor = self.conn.execute(
                "UPDATE image_sets SET saved_search_json = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                (json.dumps(validated.to_dict(), ensure_ascii=False, sort_keys=True), set_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(f"Image set {set_id} does not exist.")

    def get_image_set_search_state(self, set_id: int) -> HybridSearchState:
        row = self.conn.execute(
            "SELECT saved_search_json FROM image_sets WHERE id = ?", (set_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Image set {set_id} does not exist.")
        if row[0] is None:
            raise ValueError("This image set has no saved search.")
        try:
            data = json.loads(row[0])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("The saved search is invalid JSON.") from exc
        if not isinstance(data, dict):
            raise ValueError("The saved search must be an object.")
        return HybridSearchState.from_dict(data)

    def image_set_contains_path(self, set_id: int, path: str) -> bool:
        return bool(self.conn.execute(
            "SELECT EXISTS(SELECT 1 FROM image_set_members AS members "
            "JOIN images ON images.id = members.image_id "
            "WHERE members.set_id = ? AND images.path = ?)",
            (set_id, path),
        ).fetchone()[0])

    def add_images_to_set(self, set_id: int, image_paths: Iterable[str]) -> int:
        if self.conn.execute(
            "SELECT 1 FROM image_sets WHERE id = ?", (set_id,)
        ).fetchone() is None:
            raise KeyError(f"Image set {set_id} does not exist.")
        added = 0
        with self.conn:
            for image_path in image_paths:
                cursor = self.conn.execute(
                    "INSERT OR IGNORE INTO image_set_members (set_id, image_id) "
                    "SELECT ?, id FROM images WHERE path = ?",
                    (set_id, image_path),
                )
                added += max(cursor.rowcount, 0)
        return added

    def remove_images_from_set(self, set_id: int, image_paths: Iterable[str]) -> int:
        if self.conn.execute(
            "SELECT 1 FROM image_sets WHERE id = ?", (set_id,)
        ).fetchone() is None:
            raise KeyError(f"Image set {set_id} does not exist.")
        removed = 0
        with self.conn:
            for image_path in image_paths:
                cursor = self.conn.execute(
                    "DELETE FROM image_set_members WHERE set_id = ? AND image_id = "
                    "(SELECT id FROM images WHERE path = ?)",
                    (set_id, image_path),
                )
                removed += max(cursor.rowcount, 0)
        return removed

    def get_image_set_members(
        self,
        set_id: int,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset must not be negative.")
        if self.conn.execute(
            "SELECT 1 FROM image_sets WHERE id = ?", (set_id,)
        ).fetchone() is None:
            raise KeyError(f"Image set {set_id} does not exist.")
        rows = self.conn.execute(
            "SELECT i.id, i.path, i.filename, i.ext, i.mtime, i.size, "
            "i.metadata_json, i.captured_at, i.marked "
            "FROM image_set_members m JOIN images i ON i.id = m.image_id "
            "WHERE m.set_id = ? ORDER BY i.path COLLATE NOCASE, i.id "
            "LIMIT ? OFFSET ?",
            (set_id, limit, offset),
        ).fetchall()
        return [
            {
                "id": int(image_id),
                "path": str(path),
                "filename": str(filename),
                "ext": str(ext),
                "mtime": float(mtime),
                "size": int(size),
                "metadata": json.loads(metadata_json or "{}"),
                "captured_at": captured_at,
                "marked": bool(marked),
            }
            for image_id, path, filename, ext, mtime, size, metadata_json, captured_at, marked in rows
        ]

    def _compile_image_set_filter_node(
        self,
        node: Mapping[str, Any],
    ) -> tuple[str, tuple[Any, ...]]:
        if not isinstance(node, Mapping):
            raise ValueError("Each filter node must be an object.")
        group_operator = node.get("op")
        if isinstance(group_operator, str) and group_operator in {"and", "or"}:
            conditions = node.get("conditions")
            if not isinstance(conditions, list) or not conditions:
                raise ValueError("Filter groups must contain at least one condition.")
            compiled = [self._compile_image_set_filter_node(item) for item in conditions]
            joiner = " AND " if group_operator == "and" else " OR "
            return (
                "(" + joiner.join(sql for sql, _ in compiled) + ")",
                tuple(value for _, values in compiled for value in values),
            )

        field = node.get("field")
        operator = node.get("operator")
        value = node.get("value")
        if field == "text" and operator == "matches":
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Text conditions require a non-empty query.")
            query = self._sanitize_fts_query(value)
            return (
                "images.id IN (SELECT rowid FROM images_fts WHERE images_fts MATCH ?)",
                (query,),
            )
        if field == "folder" and operator == "within_any":
            if not isinstance(value, list) or not value or not all(
                isinstance(path, str) and path.strip() for path in value
            ):
                raise ValueError("Folder conditions require one or more folder paths.")
            normalized_paths = (os.path.normpath(path) for path in value)
            prefixes = tuple(
                path if path.endswith(os.sep) else path + os.sep
                for path in normalized_paths
            )
            clauses = ["instr(lower(images.path), lower(?)) = 1" for _ in prefixes]
            return "(" + " OR ".join(clauses) + ")", prefixes
        if field == "file_type" and operator in {"equals", "one_of"}:
            if operator == "equals":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("File-type conditions require valid extensions.")
                extensions = [value]
            else:
                if not isinstance(value, list) or not value or not all(
                    isinstance(extension, str) and extension.strip()
                    for extension in value
                ):
                    raise ValueError(
                        "File-type conditions require one or more extensions."
                    )
                extensions = [extension for extension in value if isinstance(extension, str)]
            canonical = tuple(self._canonical_ext(extension) for extension in extensions)
            if any(not extension for extension in canonical):
                raise ValueError("File-type conditions require valid extensions.")
            placeholders = ", ".join("?" for _ in canonical)
            if len(canonical) == 1:
                return "images.ext = ?", canonical
            return f"images.ext IN ({placeholders})", canonical
        if field == "capture_date" and operator == "between":
            if not isinstance(value, Mapping):
                raise ValueError("Capture-date conditions require from/to bounds.")
            date_from = value.get("from")
            date_to = value.get("to")
            if date_from is None and date_to is None:
                raise ValueError("Capture-date conditions require at least one bound.")
            if any(
                bound is not None and (isinstance(bound, bool) or not isinstance(bound, int))
                for bound in (date_from, date_to)
            ):
                raise ValueError("Capture-date bounds must be integer timestamps or null.")
            clauses = ["images.captured_at IS NOT NULL"]
            values: list[int] = []
            if date_from is not None:
                clauses.append("images.captured_at >= ?")
                values.append(date_from)
            if date_to is not None:
                clauses.append("images.captured_at <= ?")
                values.append(date_to)
            return "(" + " AND ".join(clauses) + ")", tuple(values)
        if field == "marked" and operator == "equals":
            if not isinstance(value, bool):
                raise ValueError("Marked conditions require a boolean value.")
            return "images.marked = ?", (1 if value else 0,)
        if field == "metadata":
            key = node.get("key")
            if not isinstance(key, str) or not key:
                raise ValueError("Metadata conditions require a field key.")
            json_path = '$."' + key.replace("\\", "\\\\").replace('"', '\\"') + '"'
            metadata_value = "json_extract(images.metadata_json, ?)"
            if operator in {"exists", "missing"}:
                json_type = "json_type(images.metadata_json, ?)"
                return (
                    f"{json_type} IS {'NOT ' if operator == 'exists' else ''}NULL",
                    (json_path,),
                )
            if operator in {"equals", "not_equals", "contains", "not_contains"}:
                if not isinstance(value, (str, int, float)) or isinstance(value, bool):
                    raise ValueError("Metadata text comparisons require a scalar value.")
                text_value = str(value)
                expression = f"lower(CAST({metadata_value} AS TEXT))"
                if operator in {"equals", "not_equals"}:
                    comparison = "=" if operator == "equals" else "!="
                    return (
                        f"({metadata_value} IS NOT NULL AND {expression} {comparison} lower(?))",
                        (json_path, json_path, text_value),
                    )
                comparison = "> 0" if operator == "contains" else "= 0"
                return (
                    f"({metadata_value} IS NOT NULL AND "
                    f"instr({expression}, lower(?)) {comparison})",
                    (json_path, json_path, json_path, text_value),
                )
            numeric_operators = {
                "greater_than": ">",
                "greater_than_or_equal": ">=",
                "less_than": "<",
                "less_than_or_equal": "<=",
            }
            if operator in numeric_operators:
                number = _try_parse_number(value)
                if number is None:
                    raise ValueError("Numeric comparisons require a finite number.")
                return (
                    f"try_number({metadata_value}) {numeric_operators[operator]} ?",
                    (json_path, number),
                )
        raise ValueError(f"Unsupported image-set filter condition: {field}/{operator}.")

    def _get_image_set_filter_clause(self, set_id: int) -> tuple[str, tuple[Any, ...]]:
        row = self.conn.execute(
            "SELECT apply_filter_json, apply_filter_version FROM image_sets WHERE id = ?",
            (set_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Image set {set_id} does not exist.")
        filter_json, filter_version = row
        if filter_json is None:
            raise ValueError("This image set has no saved filter.")
        if filter_version != 1:
            raise ValueError(f"Unsupported image-set filter version: {filter_version}.")
        try:
            filter_data = json.loads(filter_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("The saved image-set filter is invalid JSON.") from exc
        return self._compile_image_set_filter_node(filter_data)

    def count_image_set_filter_matches(self, set_id: int) -> int:
        clause, values = self._get_image_set_filter_clause(set_id)
        row = self.conn.execute(
            f"SELECT COUNT(*) FROM images WHERE {clause}", values
        ).fetchone()
        return int(row[0])

    def reapply_image_set_filter(
        self,
        set_id: int,
        *,
        mode: str,
        confirm_empty_replace: bool = False,
    ) -> dict[str, int]:
        if mode not in {"add", "replace"}:
            raise ValueError("mode must be 'add' or 'replace'.")
        clause, values = self._get_image_set_filter_clause(set_id)
        with self.conn:
            matched = int(
                self.conn.execute(
                    f"SELECT COUNT(*) FROM images WHERE {clause}", values
                ).fetchone()[0]
            )
            previous = int(
                self.conn.execute(
                    "SELECT COUNT(*) FROM image_set_members WHERE set_id = ?",
                    (set_id,),
                ).fetchone()[0]
            )
            if mode == "replace" and matched == 0 and not confirm_empty_replace:
                raise EmptyImageSetReplaceError(
                    "Replacing members with an empty result requires confirmation."
                )
            if mode == "add":
                cursor = self.conn.execute(
                    "INSERT OR IGNORE INTO image_set_members (set_id, image_id) "
                    f"SELECT ?, id FROM images WHERE {clause}",
                    (set_id, *values),
                )
                added = max(cursor.rowcount, 0)
                removed = 0
            else:
                removed = int(
                    self.conn.execute(
                        "SELECT COUNT(*) FROM image_set_members "
                        "WHERE set_id = ? AND image_id NOT IN "
                        f"(SELECT id FROM images WHERE {clause})",
                        (set_id, *values),
                    ).fetchone()[0]
                )
                self.conn.execute(
                    "DELETE FROM image_set_members WHERE set_id = ?", (set_id,)
                )
                self.conn.execute(
                    "INSERT INTO image_set_members (set_id, image_id) "
                    f"SELECT ?, id FROM images WHERE {clause}",
                    (set_id, *values),
                )
                added = max(matched - (previous - removed), 0)
        return {"matched": matched, "added": added, "removed": removed}

    def reapply_image_set_filter_with_progress(
        self,
        set_id: int,
        *,
        mode: str,
        confirm_empty_replace: bool = False,
        cancel_check: Callable[[], bool] | None = None,
        on_progress: Callable[[int, int], None] | None = None,
        batch_size: int = 500,
    ) -> dict[str, int]:
        if mode not in {"add", "replace"}:
            raise ValueError("mode must be 'add' or 'replace'.")
        if batch_size < 1:
            raise ValueError("batch_size must be positive.")
        clause, values = self._get_image_set_filter_clause(set_id)
        processed = 0
        self.conn.execute("BEGIN")
        try:
            matched = int(
                self.conn.execute(
                    f"SELECT COUNT(*) FROM images WHERE {clause}", values
                ).fetchone()[0]
            )
            if mode == "replace" and matched == 0 and not confirm_empty_replace:
                raise EmptyImageSetReplaceError(
                    "Replacing members with an empty result requires confirmation."
                )
            removed = 0
            added = 0
            if on_progress is not None:
                on_progress(0, matched)
            if cancel_check is not None and cancel_check():
                raise ImageSetFilterReapplyCanceled(processed, added, removed)
            if mode == "replace":
                removed = int(
                    self.conn.execute(
                        "SELECT COUNT(*) FROM image_set_members "
                        "WHERE set_id = ? AND image_id NOT IN "
                        f"(SELECT id FROM images WHERE {clause})",
                        (set_id, *values),
                    ).fetchone()[0]
                )
                self.conn.execute(
                    "DELETE FROM image_set_members WHERE set_id = ? AND image_id NOT IN "
                    f"(SELECT id FROM images WHERE {clause})",
                    (set_id, *values),
                )

            cursor = self.conn.execute(
                f"SELECT id FROM images WHERE {clause} ORDER BY id",
                values,
            )
            while True:
                if cancel_check is not None and cancel_check():
                    raise ImageSetFilterReapplyCanceled(processed, added, removed)
                rows = cursor.fetchmany(batch_size)
                if not rows:
                    break
                previous_changes = self.conn.total_changes
                self.conn.executemany(
                    "INSERT OR IGNORE INTO image_set_members (set_id, image_id) "
                    "VALUES (?, ?)",
                    ((set_id, int(row[0])) for row in rows),
                )
                added += self.conn.total_changes - previous_changes
                processed += len(rows)
                if on_progress is not None:
                    on_progress(processed, matched)
            if cancel_check is not None and cancel_check():
                raise ImageSetFilterReapplyCanceled(processed, added, removed)
            self.conn.commit()
            return {
                "matched": matched,
                "added": added,
                "removed": removed,
            }
        except ImageSetFilterReapplyCanceled:
            self.conn.commit()
            raise
        except BaseException:
            if self.conn.in_transaction:
                self.conn.rollback()
            raise

    # ── Marks ────────────────────────────────────────────────────────────────

    def mark_image(self, path: str, marked: bool) -> None:
        """Set or clear the mark on a single image path."""
        with self.conn:
            self.conn.execute(
                "UPDATE images SET marked = ? WHERE path = ?",
                (1 if marked else 0, path),
            )

    def mark_images(self, paths: Iterable[str], marked: bool) -> None:
        """Set or clear the mark on a collection of image paths."""
        val = 1 if marked else 0
        with self.conn:
            self.conn.executemany(
                "UPDATE images SET marked = ? WHERE path = ?",
                ((val, p) for p in paths),
            )

    def bulk_mark_images(
        self,
        value: bool,
        query: str = "",
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> list[str]:
        """Set or clear the mark on all matching images in a single SQL UPDATE.

        Uses ``RETURNING path`` so the caller receives the affected paths
        directly from the UPDATE statement — no additional SELECT needed.
        The paths are read from SQLite's dirty page cache (inside the same
        transaction), so there is effectively zero extra I/O.
        """
        val = 1 if value else 0
        ext_clause, ext_args = self._build_ext_clause(ext_filter)
        path_clause, path_args = self._build_path_clause(path_filter)
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        fts_query, structured_clause, structured_args = self._compile_search_query(query)

        if fts_query:
            sql = (
                f"UPDATE images SET marked = {val} "
                "WHERE id IN ("
                "  SELECT images.id FROM images_fts "
                "  JOIN images ON images_fts.rowid = images.id "
                f" WHERE images_fts MATCH ? {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
                ")"
            )
            args: tuple = (
                (fts_query,)
                + ext_args
                + path_args
                + date_args
                + set_args
                + structured_args
            )
        else:
            sql = (
                f"UPDATE images SET marked = {val} "
                f"WHERE 1=1 {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
            )
            args = ext_args + path_args + date_args + set_args + structured_args

        sql_returning = sql + " RETURNING path"
        with self.conn:
            if fts_query:
                cursor = self._execute_fts_query(sql_returning, args, fts_query)
            else:
                cursor = self.conn.execute(sql_returning, args)
            return [row[0] for row in cursor.fetchall()]

    def bulk_invert_images(
        self,
        query: str = "",
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> tuple[list[str], list[str]]:
        """Flip the mark on all matching images in a single SQL UPDATE.

        Returns ``(added, removed)`` where *added* is paths newly set to
        ``marked = 1`` and *removed* is paths newly set to ``marked = 0``.
        Uses ``RETURNING path, marked`` so the caller receives the updated
        state without a separate SELECT.
        """
        ext_clause, ext_args = self._build_ext_clause(ext_filter)
        path_clause, path_args = self._build_path_clause(path_filter)
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        fts_query, structured_clause, structured_args = self._compile_search_query(query)

        if fts_query:
            sql = (
                "UPDATE images SET marked = 1 - marked "
                "WHERE id IN ("
                "  SELECT images.id FROM images_fts "
                "  JOIN images ON images_fts.rowid = images.id "
                f" WHERE images_fts MATCH ? {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
                ")"
            )
            args: tuple = (
                (fts_query,)
                + ext_args
                + path_args
                + date_args
                + set_args
                + structured_args
            )
        else:
            sql = (
                "UPDATE images SET marked = 1 - marked "
                f"WHERE 1=1 {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
            )
            args = ext_args + path_args + date_args + set_args + structured_args

        sql_returning = sql + " RETURNING path, marked"
        with self.conn:
            if fts_query:
                cursor = self._execute_fts_query(sql_returning, args, fts_query)
            else:
                cursor = self.conn.execute(sql_returning, args)
            rows = cursor.fetchall()
        added = [path for path, m in rows if m == 1]
        removed = [path for path, m in rows if m == 0]
        return added, removed

    def get_marked_paths(
        self,
        *,
        restrict_to_enabled_folders: bool = False,
        image_set_id: int | None = None,
    ) -> List[str]:
        """Return currently marked image paths.

        When *restrict_to_enabled_folders* is true, only marks belonging to
        enabled indexed folders are returned.
        """
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        cur = self.conn.execute(
            f"SELECT path FROM images WHERE marked = 1 {enabled_clause} {set_clause}",
            set_args,
        )
        return [row[0] for row in cur.fetchall()]

    def get_marked_metadata(
        self,
        sort_by: str = "path_asc",
        *,
        restrict_to_enabled_folders: bool = False,
        image_set_id: int | None = None,
        include_unmarked: bool = False,
    ) -> List[dict]:
        """Return export records for marked images in the requested order.

        When *restrict_to_enabled_folders* is true, only marks belonging to
        enabled indexed folders are exported.
        *image_set_id* restricts records to that set. *include_unmarked* also
        includes its unmarked members for whole-set export.
        """
        order = self._resolve_sort(sort_by, "images.path COLLATE NOCASE ASC")
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        cur = self.conn.execute(
            f"SELECT path, filename, metadata_json FROM images "
            f"WHERE {'1=1' if include_unmarked else 'marked = 1'} "
            f"{enabled_clause} {set_clause} ORDER BY {order}",
            set_args,
        )
        result: List[dict] = []
        for path, filename, metadata_json in cur.fetchall():
            try:
                meta = json.loads(metadata_json or "{}")
            except Exception:
                meta = {}
            result.append({"path": path, "filename": filename, "metadata": meta})
        return result

    def clear_all_marks(self) -> None:
        """Remove all marks from every image in the database."""
        with self.conn:
            self.conn.execute("UPDATE images SET marked = 0")

    def clear_all_rows(self) -> None:
        """Delete every image/association row and purge the FTS index.

        Does **not** reclaim disk space — call :meth:`vacuum` afterwards to
        shrink the file.  Splitting the two phases lets callers report
        progress for the (potentially slow, non-cancelable) VACUUM step
        separately from the row deletions.
        """
        # DROP + recreate the FTS5 virtual table to fully purge its shadow tables
        # (images_fts_data, images_fts_idx, etc.).  A plain DELETE leaves
        # tombstone entries that keep the file large even after VACUUM.
        self.conn.execute("DELETE FROM image_folders")
        self.conn.execute("DELETE FROM free_tag_catalog")
        self.conn.execute("DELETE FROM images")
        self.conn.execute("DROP TABLE IF EXISTS images_fts")
        self.conn.execute(
            "CREATE VIRTUAL TABLE images_fts"
            " USING fts5(path, filename, metadata_text, tags_text)"
        )
        self.conn.commit()

    def vacuum(self) -> None:
        """Reclaim disk space and shrink the database file.

        Must run outside any transaction.  In WAL mode VACUUM writes the
        compacted pages into the WAL file, so a full checkpoint is forced
        afterwards to shrink the main database file immediately.
        """
        self.conn.execute("VACUUM")
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def clear_all(self) -> None:
        self.clear_all_rows()
        self.vacuum()

    _SORT_MAP: Dict[str, str] = {
        "filename_asc":       "images.filename COLLATE NOCASE ASC",
        "filename_desc":      "images.filename COLLATE NOCASE DESC",
        "path_asc":           "images.path COLLATE NOCASE ASC",
        "path_desc":          "images.path COLLATE NOCASE DESC",
        "size_desc":          "images.size DESC",
        "size_asc":           "images.size ASC",
        "captured_desc":      "images.captured_at DESC NULLS LAST",
        "captured_asc":       "images.captured_at ASC NULLS LAST",
    }

    _DEFAULT_SORT_SQL = "images.filename COLLATE NOCASE ASC"

    @classmethod
    def _resolve_sort(cls, sort_by: str, default: str | None = None) -> str:
        """Return a known-safe ``ORDER BY`` SQL fragment for *sort_by*.

        Only values present in :pyattr:`_SORT_MAP` are accepted.  Anything
        else falls back to *default* (or ``_DEFAULT_SORT_SQL``), which makes
        SQL injection through the ``sort_by`` parameter impossible by
        construction.
        """
        return cls._SORT_MAP.get(sort_by, default or cls._DEFAULT_SORT_SQL)

    # SQL fragment used when restrict_to_enabled_folders=True.
    #
    # Primary path: use explicit image_folders associations.
    # Fallback path: if a specific image has no association row (legacy data),
    # evaluate enabled folders by path prefix so disabled folders are still
    # respected without requiring a full re-index/migration first.
    _ENABLED_CLAUSE = (
        "AND ("
        "  NOT EXISTS (SELECT 1 FROM indexed_folders LIMIT 1)"
        "  OR EXISTS ("
        "    SELECT 1 FROM image_folders imf"
        "    JOIN indexed_folders f ON f.id = imf.folder_id"
        "    WHERE imf.image_id = images.id AND f.enabled = 1"
        "  )"
        "  OR ("
        "    NOT EXISTS (SELECT 1 FROM image_folders imf2 WHERE imf2.image_id = images.id)"
        "    AND EXISTS ("
        "      SELECT 1 FROM indexed_folders f2"
        "      WHERE f2.enabled = 1"
        "      AND instr(lower(images.path), lower(f2.path || '" + os.sep + "')) = 1"
        "    )"
        "  )"
        ")"
    )

    @classmethod
    def _canonical_ext(cls, ext_value: str) -> str:
        ext = ext_value.lower().lstrip(".").strip()
        if not ext:
            return ""
        return cls._EXT_ALIASES.get(ext, ext)

    @classmethod
    def _canonical_ext_from_filename(cls, filename: str) -> str:
        parts = filename.rsplit(".", 1)
        if len(parts) != 2:
            return ""
        return cls._canonical_ext(parts[1])

    def _backfill_ext_column(self) -> None:
        """Fill missing ext values for existing rows after schema migration."""
        has_missing = self.conn.execute(
            "SELECT 1 FROM images WHERE ext IS NULL OR ext = '' LIMIT 1"
        ).fetchone()
        if has_missing is None:
            return
        updates: list[tuple[str, int]] = []
        cur = self.conn.execute(
            "SELECT id, filename FROM images WHERE ext IS NULL OR ext = ''"
        )
        for image_id, filename in cur.fetchall():
            updates.append((self._canonical_ext_from_filename(filename), image_id))
        if not updates:
            return
        with self.conn:
            self.conn.executemany(
                "UPDATE images SET ext = ? WHERE id = ?",
                updates,
            )

    @staticmethod
    def _sanitize_fts_query(query: str) -> str:
        """Sanitize a user query for FTS5 MATCH.

        FTS5's query parser raises a syntax error for characters that are
        neither alphanumeric nor a recognised FTS5 operator character (e.g.
        a bare '.' or '-' triggers "fts5: syntax error near '.'").

        Strategy: replace every character that is not part of valid FTS5 query
        syntax with a space.  Valid characters are:
          - word characters (\\w — letters, digits, underscore)
          - whitespace (token separators)
          - '"'  — phrase literal delimiter
          - '*'  — prefix wildcard (e.g. ``Fuji*``)
          - '^'  — relevance boost
          - '(' ')' — grouping

        ':' is intentionally excluded so that ExifTool group-prefixed keys such
        as ``GPS:GPSLatitude`` or ``ExifIFD:FocalLength`` can be typed verbatim
        without quoting.  The colon is converted to a token separator, turning
        ``GPS:GPSLatitude`` into the implicit-AND query ``GPS GPSLatitude``.

        This preserves FTS5 operators (AND, OR, NOT), phrase literals, prefix
        queries, and boost expressions while silently converting characters like
        '.', '-', and ':' into token separators.  A query such as
        ``img004.png`` becomes the implicit-AND query ``img004 png``, which
        correctly matches images whose FTS5 document contains both tokens.
        """
        sanitized = re.sub(r'[^\w\s"*^()]', ' ', query)
        return ' '.join(sanitized.split())

    def _build_structured_search_clause(
        self,
        filters: tuple[StructuredSearchFilter, ...],
        operators: tuple[str, ...] = (),
    ) -> tuple[str, tuple[object, ...]]:
        predicates: list[str] = []
        args: list[object] = []
        for search_filter in filters:
            if search_filter.kind == "description":
                normalized = _normalize_search_value(search_filter.values[0])
                if len(normalized) >= 3 and self._description_trigram_available:
                    phrase = '"' + normalized.replace('"', '""') + '"'
                    predicates.append(
                        "images.id IN ("
                        "SELECT d.image_id FROM image_description_fts "
                        "JOIN image_description_texts d "
                        "ON d.id = image_description_fts.rowid "
                        "WHERE image_description_fts MATCH ? "
                        "AND instr(d.normalized_description, ?) > 0)"
                    )
                    args.extend((phrase, normalized))
                else:
                    predicates.append(
                        "EXISTS (SELECT 1 FROM image_description_texts d "
                        "WHERE d.image_id = images.id "
                        "AND instr(d.normalized_description, ?) > 0)"
                    )
                    args.append(normalized)
                continue

            if search_filter.kind in {"text", "text-not"}:
                phrase = '"' + search_filter.values[0].replace('"', '""') + '"'
                membership = "IN" if search_filter.kind == "text" else "NOT IN"
                predicates.append(
                    f"images.id {membership} ("
                    "SELECT rowid FROM images_non_tag_fts "
                    "WHERE images_non_tag_fts MATCH ?)"
                )
                args.append(phrase)
                continue

            normalized_values = tuple(
                _normalize_search_value(value) for value in search_filter.values
            )
            placeholders = ", ".join("?" for _ in normalized_values)
            tag_sources: list[str] = []
            if search_filter.kind in {"tags", "custom-tags"}:
                tag_sources.append(
                    "SELECT image_id, normalized_label FROM image_free_tags "
                    f"WHERE normalized_label IN ({placeholders})"
                )
                args.extend(normalized_values)
            if search_filter.kind in {"tags", "embedded-tags"}:
                tag_sources.append(
                    "SELECT embedded.image_id, embedded.normalized_label "
                    "FROM image_embedded_tags embedded "
                    f"WHERE embedded.normalized_label IN ({placeholders}) "
                    "AND NOT EXISTS (SELECT 1 FROM image_tag_exclusions excluded "
                    "WHERE excluded.image_id = embedded.image_id "
                    "AND excluded.normalized_label = embedded.normalized_label) "
                    "AND NOT EXISTS (SELECT 1 FROM image_sidecar_state sidecar "
                    "WHERE sidecar.image_id = embedded.image_id "
                    "AND sidecar.exclude_all_embedded_tags = 1)"
                )
                args.extend(normalized_values)
            predicates.append(
                "images.id IN (SELECT matched.image_id FROM ("
                + " UNION ALL ".join(tag_sources)
                + ") matched GROUP BY matched.image_id "
                "HAVING COUNT(DISTINCT matched.normalized_label) = ?)"
            )
            args.append(len(normalized_values))

        if not predicates:
            return "", tuple(args)

        filter_operators = tuple(
            operator if operator in {"AND", "OR"} else "AND"
            for operator in operators
        )
        if len(filter_operators) < len(predicates) - 1:
            filter_operators += ("AND",) * (len(predicates) - 1 - len(filter_operators))

        groups: list[str] = []
        current_group: list[str] = []
        for index, predicate in enumerate(predicates):
            current_group.append(predicate)
            if index == len(predicates) - 1 or filter_operators[index] == "OR":
                groups.append(" AND ".join(current_group))
                current_group = []
        return "AND (" + " OR ".join(f"({group})" for group in groups) + ")", tuple(args)

    def _compile_search_query(
        self, query: str
    ) -> tuple[str, str, tuple[object, ...]]:
        parsed_query: ParsedSearchQuery = parse_search_query(query)
        structured_clause, structured_args = self._build_structured_search_clause(
            parsed_query.filters, parsed_query.filter_operators
        )
        return (
            self._sanitize_fts_query(parsed_query.text),
            structured_clause,
            structured_args,
        )

    @staticmethod
    def _drop_prefix_wildcards(fts_query: str) -> str:
        """Return a wildcard-free fallback query for strict SQLCipher builds."""
        return ' '.join(re.sub(r'\*+', ' ', fts_query).split())

    def _execute_fts_query(self, sql: str, args: tuple, fts_query: str):
        """Execute an FTS MATCH query with a compatibility fallback.

        Some SQLCipher/SQLite builds reject otherwise valid FTS prefix
        wildcard expressions (for example ``malongo*``) with
        ``OperationalError: unknown special query``. Retry once without
        wildcard operators so searches still complete instead of failing.
        """
        try:
            return self.conn.execute(sql, args)
        except sqlcipher3.OperationalError as exc:
            msg = str(exc).lower()
            if "unknown special query" not in msg or "*" not in fts_query:
                raise
            fallback_query = self._drop_prefix_wildcards(fts_query)
            if not fallback_query:
                raise
            fallback_args = (fallback_query,) + args[1:]
            return self.conn.execute(sql, fallback_args)

    def search_images(
        self,
        query: str,
        limit: int,
        offset: int,
        sort_by: str = "",
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> List[Tuple[int, str, str, str, int, float]]:
        order = self._resolve_sort(sort_by)
        ext_clause, ext_args = self._build_ext_clause(ext_filter)

        path_clause, path_args = self._build_path_clause(path_filter)

        date_clause, date_args = self._build_date_clause(date_from, date_to)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        parsed_query = parse_search_query(query)
        fts_query = self._sanitize_fts_query(parsed_query.text)
        structured_clause, structured_args = self._build_structured_search_clause(
            parsed_query.filters, parsed_query.filter_operators
        )

        if fts_query:
            # When user picks an explicit sort keep it; otherwise use relevance.
            order_expr = f"ORDER BY {order}" if sort_by else "ORDER BY bm25(images_fts)"
            sql = (
                "SELECT images.id, images.path, images.filename, images.metadata_json, images.size, images.mtime "
                "FROM images_fts "
                "JOIN images ON images_fts.rowid = images.id "
                f"WHERE images_fts MATCH ? {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause} "
                f"{order_expr} "
                "LIMIT ? OFFSET ?"
            )
            args = (
                (fts_query,)
                + ext_args
                + path_args
                + date_args
                + set_args
                + structured_args
                + (limit, offset)
            )
            cur = self._execute_fts_query(sql, args, fts_query)
        else:
            sql = (
                "SELECT id, path, filename, metadata_json, size, mtime "
                "FROM images "
                f"WHERE 1=1 {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause} "
                f"ORDER BY {order} "
                "LIMIT ? OFFSET ?"
            )
            args = (
                ext_args
                + path_args
                + date_args
                + set_args
                + structured_args
                + (limit, offset)
            )
            cur = self.conn.execute(sql, args)
        return cur.fetchall()

    def count_images(
        self,
        query: str,
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> int:
        ext_clause, ext_args = self._build_ext_clause(ext_filter)

        path_clause, path_args = self._build_path_clause(path_filter)

        date_clause, date_args = self._build_date_clause(date_from, date_to)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        parsed_query = parse_search_query(query)
        fts_query = self._sanitize_fts_query(parsed_query.text)
        structured_clause, structured_args = self._build_structured_search_clause(
            parsed_query.filters, parsed_query.filter_operators
        )

        if fts_query:
            sql = (
                "SELECT COUNT(*) FROM images_fts "
                "JOIN images ON images_fts.rowid = images.id "
                f"WHERE images_fts MATCH ? {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
            )
            args = (
                (fts_query,)
                + ext_args
                + path_args
                + date_args
                + set_args
                + structured_args
            )
            cur = self._execute_fts_query(sql, args, fts_query)
        else:
            sql = (
                f"SELECT COUNT(*) FROM images "
                f"WHERE 1=1 {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
            )
            args = ext_args + path_args + date_args + set_args + structured_args
            cur = self.conn.execute(sql, args)
        return int(cur.fetchone()[0])

    def find_image_offset(
        self,
        image_id: int,
        query: str = "",
        sort_by: str = "",
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> int | None:
        """Return the zero-based offset of *image_id* in the filtered result set."""
        if image_id <= 0:
            return None

        order = self._resolve_sort(sort_by)
        ext_clause, ext_args = self._build_ext_clause(ext_filter)
        path_clause, path_args = self._build_path_clause(path_filter)
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        fts_query, structured_clause, structured_args = self._compile_search_query(query)

        if fts_query:
            order_expr = (
                f"{order}, images.id ASC"
                if sort_by
                else "bm25(images_fts), images.id ASC"
            )
            sql = (
                "SELECT row_offset FROM ("
                "  SELECT images.id AS image_id, "
                f"         ROW_NUMBER() OVER (ORDER BY {order_expr}) - 1 AS row_offset "
                "  FROM images_fts "
                "  JOIN images ON images_fts.rowid = images.id "
                f"  WHERE images_fts MATCH ? {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
                ") ranked "
                "WHERE image_id = ?"
            )
            args = (
                (fts_query,)
                + ext_args
                + path_args
                + date_args
                + set_args
                + structured_args
                + (image_id,)
            )
            row = self._execute_fts_query(sql, args, fts_query).fetchone()
        else:
            sql = (
                "SELECT row_offset FROM ("
                "  SELECT images.id AS image_id, "
                f"         ROW_NUMBER() OVER (ORDER BY {order}, images.id ASC) - 1 AS row_offset "
                "  FROM images "
                f"  WHERE 1=1 {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
                ") ranked "
                "WHERE image_id = ?"
            )
            args = ext_args + path_args + date_args + set_args + structured_args + (image_id,)
            row = self.conn.execute(sql, args).fetchone()
        if row is None:
            return None
        return int(row[0])

    def get_matching_paths(
        self,
        query: str,
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> List[str]:
        """Return all paths matching the current filter — no LIMIT."""
        ext_clause, ext_args = self._build_ext_clause(ext_filter)

        path_clause, path_args = self._build_path_clause(path_filter)

        date_clause, date_args = self._build_date_clause(date_from, date_to)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        fts_query, structured_clause, structured_args = self._compile_search_query(query)

        if fts_query:
            sql = (
                "SELECT images.path FROM images_fts "
                "JOIN images ON images_fts.rowid = images.id "
                f"WHERE images_fts MATCH ? {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
            )
            args = (fts_query,) + ext_args + path_args + date_args + set_args + structured_args
            cur = self._execute_fts_query(sql, args, fts_query)
        else:
            sql = (
                "SELECT path FROM images "
                f"WHERE 1=1 {ext_clause} {path_clause} {date_clause} {marks_clause} {enabled_clause} {set_clause} {structured_clause}"
            )
            args = ext_args + path_args + date_args + set_args + structured_args
            cur = self.conn.execute(sql, args)
        return [row[0] for row in cur.fetchall()]

    def iter_hybrid_candidates(
        self,
        query: str,
        *,
        scope_only: bool = False,
        sort_by: str = "",
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        marked_only: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> Iterator[tuple[int, str]]:
        """Yield lightweight, deterministically ordered Hybrid candidate references."""
        fts_query, structured_clause, structured_args = self._compile_search_query(query)
        ext_clause, ext_args = self._build_ext_clause(ext_filter)
        path_clause, path_args = self._build_path_clause(path_filter)
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = (
            self._ENABLED_CLAUSE
            if restrict_to_enabled_folders and self._has_indexed_folders_table()
            else ""
        )
        where = (
            f"{ext_clause} {path_clause} {date_clause} {marks_clause} "
            f"{enabled_clause} {set_clause} {structured_clause}"
        )
        args = ext_args + path_args + date_args + set_args + structured_args
        if fts_query and not scope_only:
            order = self._resolve_sort(sort_by) if sort_by else "bm25(images_fts)"
            sql = (
                "SELECT images.id, images.path FROM images_fts "
                "JOIN images ON images_fts.rowid = images.id "
                f"WHERE images_fts MATCH ? {where} ORDER BY {order}, images.id ASC"
            )
            cursor = self._execute_fts_query(sql, (fts_query,) + args, fts_query)
        else:
            order = self._resolve_sort(sort_by) if sort_by else "images.id ASC"
            sql = (
                f"SELECT images.id, images.path FROM images WHERE 1=1 {where} "
                f"ORDER BY {order}, images.id ASC"
            )
            cursor = self.conn.execute(sql, args)
        for image_id, path in cursor:
            yield int(image_id), str(path)

    def get_images_by_ids(
        self, image_ids: List[int]
    ) -> List[Tuple[int, str, str, str, int, float]]:
        """Hydrate a bounded page of image IDs in the requested order."""
        if not image_ids:
            return []
        placeholders = ",".join("?" * len(image_ids))
        rows = self.conn.execute(
            "SELECT id, path, filename, metadata_json, size, mtime FROM images "
            f"WHERE id IN ({placeholders})",
            tuple(image_ids),
        )
        by_id = {row[0]: row for row in rows}
        return [by_id[image_id] for image_id in image_ids if image_id in by_id]

    def _build_ext_clause(self, ext_filter: str) -> tuple[str, tuple]:
        """Build a SQL clause and args tuple for extension filtering."""
        if not ext_filter:
            return "", ()
        canonical = self._canonical_ext(ext_filter)
        if not canonical:
            return "", ()
        return "AND images.ext = ?", (canonical,)

    @staticmethod
    def _build_path_clause(path_filter: List[str] | None) -> tuple[str, tuple]:
        """Build a SQL clause and args tuple for path prefix filtering."""
        if not path_filter:
            return "", ()
        prefixes = tuple(os.path.normpath(path) + os.sep for path in path_filter)
        if len(prefixes) == 1:
            return "AND instr(lower(images.path), lower(?)) = 1", prefixes
        parts = " OR ".join(
            "instr(lower(images.path), lower(?)) = 1" for _ in prefixes
        )
        return (
            f"AND ({parts})",
            prefixes,
        )

    @staticmethod
    def _build_date_clause(
        date_from: int | None,
        date_to: int | None,
    ) -> tuple[str, tuple]:
        """Build a SQL clause and args tuple for captured_at range filtering.

        Images with NULL captured_at are excluded when either bound is set
        (they have no known capture date, so they can't satisfy a date range).
        """
        parts: list[str] = []
        args: list[int] = []
        if date_from is not None:
            parts.append("AND images.captured_at IS NOT NULL AND images.captured_at >= ?")
            args.append(date_from)
        if date_to is not None:
            parts.append("AND images.captured_at IS NOT NULL AND images.captured_at <= ?")
            args.append(date_to)
        return " ".join(parts), tuple(args)

    @staticmethod
    def _build_image_set_clause(
        image_set_id: int | None,
    ) -> tuple[str, tuple[int, ...]]:
        if image_set_id is None:
            return "", ()
        if isinstance(image_set_id, bool) or image_set_id < -1 or image_set_id == 0:
            raise ValueError("image_set_id must be -1 or a positive integer.")
        if image_set_id == -1:
            return (
                "AND EXISTS (SELECT 1 FROM image_set_members ism "
                "WHERE ism.image_id = images.id)",
                (),
            )
        return (
            "AND EXISTS (SELECT 1 FROM image_set_members ism "
            "WHERE ism.set_id = ? AND ism.image_id = images.id)",
            (image_set_id,),
        )

    def get_year_counts(
        self,
        query: str = "",
        ext_filter: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        image_set_id: int | None = None,
    ) -> List[Tuple[int, int]]:
        """Return [(year, count)] for all images that have a captured_at value.

        Results are scoped to the current query / folder / ext context so the
        timeline histogram reflects only the visible search results.
        """
        ext_clause, ext_args = self._build_ext_clause(ext_filter)

        path_clause, path_args = self._build_path_clause(path_filter)

        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        fts_query, structured_clause, structured_args = self._compile_search_query(query)

        if fts_query:
            sql = (
                "SELECT CAST(strftime('%Y', datetime(images.captured_at, 'unixepoch')) AS INTEGER) AS yr, "
                "COUNT(*) AS cnt "
                "FROM images_fts "
                "JOIN images ON images_fts.rowid = images.id "
                f"WHERE images_fts MATCH ? AND images.captured_at IS NOT NULL {ext_clause} {path_clause} {enabled_clause} {set_clause} {structured_clause} "
                "GROUP BY yr ORDER BY yr"
            )
            args = (fts_query,) + ext_args + path_args + set_args + structured_args
            cur = self._execute_fts_query(sql, args, fts_query)
        else:
            sql = (
                "SELECT CAST(strftime('%Y', datetime(captured_at, 'unixepoch')) AS INTEGER) AS yr, "
                "COUNT(*) AS cnt "
                "FROM images "
                f"WHERE captured_at IS NOT NULL {ext_clause} {path_clause} {enabled_clause} {set_clause} {structured_clause} "
                "GROUP BY yr ORDER BY yr"
            )
            args = ext_args + path_args + set_args + structured_args
            cur = self.conn.execute(sql, args)
        return [(int(row[0]), int(row[1])) for row in cur.fetchall()]

    # Extensions that should be merged into a single facet key.
    _EXT_ALIASES: Dict[str, str] = {"jpeg": "jpg"}

    def get_format_counts(
        self,
        query: str = "",
        path_filter: List[str] | None = None,
        restrict_to_enabled_folders: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> List[Tuple[str, int]]:
        """Return [(extension, count)] sorted by count descending.

        Aliased extensions (e.g. jpeg → jpg) are merged into one bucket.
        When *query*, *path_filter*, or *date_from*/*date_to* are given,
        counts are scoped to the current search context (but never filtered
        by ext — that would be meaningless for a facet).
        """
        path_clause, path_args = self._build_path_clause(path_filter)

        enabled_clause = self._ENABLED_CLAUSE if restrict_to_enabled_folders else ""
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        fts_query, structured_clause, structured_args = self._compile_search_query(query)

        if fts_query:
            sql = (
                "SELECT images.ext, COUNT(*) AS cnt FROM images_fts"
                " JOIN images ON images_fts.rowid = images.id"
                f" WHERE images_fts MATCH ? AND images.ext <> ''"
                f" {path_clause} {enabled_clause} {date_clause} {set_clause} {structured_clause}"
                " GROUP BY images.ext"
                " ORDER BY cnt DESC, images.ext ASC"
            )
            args = (fts_query,) + path_args + date_args + set_args + structured_args
            cur = self._execute_fts_query(sql, args, fts_query)
        else:
            sql = (
                "SELECT ext, COUNT(*) AS cnt FROM images"
                f" WHERE ext <> '' {path_clause} {enabled_clause} {date_clause} {set_clause} {structured_clause}"
                " GROUP BY ext"
                " ORDER BY cnt DESC, ext ASC"
            )
            args = path_args + date_args + set_args + structured_args
            cur = self.conn.execute(sql, args)
        return [(str(row[0]), int(row[1])) for row in cur.fetchall()]

    def get_format_counts_by_paths(self, paths: List[str]) -> List[Tuple[str, int]]:
        """Return extension counts for the provided subset of image *paths*."""
        counts: Counter[str] = Counter()
        for batch in self._path_batches(paths):
            placeholders = ",".join("?" * len(batch))
            cur = self.conn.execute(
                f"SELECT ext, COUNT(*) FROM images WHERE path IN ({placeholders}) AND ext <> '' "
                "GROUP BY ext",
                batch,
            )
            for ext, count in cur:
                counts[str(ext)] += int(count)
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    def get_year_counts_by_paths(self, paths: List[str]) -> List[Tuple[int, int]]:
        """Return ``[(year, count)]`` for *paths* using non-null ``captured_at``."""
        counts: Counter[int] = Counter()
        for batch in self._path_batches(paths):
            placeholders = ",".join("?" * len(batch))
            cur = self.conn.execute(
                "SELECT CAST(strftime('%Y', datetime(captured_at, 'unixepoch')) AS INTEGER) AS yr, "
                "COUNT(*) FROM images "
                f"WHERE path IN ({placeholders}) AND captured_at IS NOT NULL GROUP BY yr",
                batch,
            )
            for year, count in cur:
                counts[int(year)] += int(count)
        return sorted(counts.items())

    @staticmethod
    def _path_batches(paths: List[str]) -> Iterator[tuple[str, ...]]:
        unique_paths = tuple(dict.fromkeys(paths))
        for start in range(0, len(unique_paths), 500):
            yield unique_paths[start:start + 500]

    def get_folder_tree(self) -> List[Dict[str, Any]]:
        """Return folder nodes for the tree browser, sorted by path.

        Each node: {"path": str, "name": str, "depth": int, "count": int}
        where count is the number of images directly inside that folder.
        Depth is relative to the deepest common ancestor of all indexed folders.
        """
        # Aggregate in SQL: derive parent dir from path/filename to avoid fetching
        # all image rows into Python (can be 20 K+).
        cur = self.conn.execute(
            "SELECT substr(path, 1, length(path) - length(filename) - 1) AS folder,"
            " COUNT(*) AS cnt"
            " FROM images"
            " GROUP BY folder"
        )
        folder_counts: Dict[str, int] = {row[0]: row[1] for row in cur.fetchall()}
        unique_parents: set[str] = set(folder_counts.keys())

        if not unique_parents:
            return []

        # Find deepest common ancestor of all parent folders
        try:
            common: str = commonpath(list(unique_parents))
        except ValueError:
            common = ""  # different drives on Windows

        # Build full folder set: each parent + its ancestors down to common
        all_folders: set[str] = set()
        for fp in unique_parents:
            p = Path(fp)
            while True:
                s = str(p)
                all_folders.add(s)
                if (common and s == common) or p.parent == p:
                    break
                p = p.parent
        if common:
            all_folders.add(common)

        # Depth relative to common (or minimum depth when drives differ)
        if common:
            base_depth = len(Path(common).parts)
        else:
            base_depth = min(len(Path(f).parts) for f in all_folders)

        nodes: List[Dict[str, Any]] = []
        # Sort by path components so children follow their parent directly;
        # a plain string sort puts "Images-NSFW" before "Images\Block1K".
        for folder in sorted(
            all_folders,
            key=lambda f: ([part.casefold() for part in Path(f).parts], f),
        ):
            p = Path(folder)
            depth = len(p.parts) - base_depth
            name = p.name or str(p)  # drive roots have empty .name on Windows
            count = folder_counts.get(folder, 0)
            nodes.append({"path": folder, "name": name, "depth": depth, "count": count})

        return nodes

    def delete_by_path_prefix(self, folder_path: str) -> None:
        """Remove all images whose path starts with folder_path."""
        prefix = os.path.normpath(folder_path) + os.sep
        with self.conn:
            self.conn.execute(
                "DELETE FROM images_fts WHERE path IN "
            "(SELECT path FROM images WHERE instr(lower(path), lower(?)) = 1)",
                (prefix,),
            )
            self.conn.execute(
                "DELETE FROM images WHERE instr(lower(path), lower(?)) = 1", (prefix,)
            )

    def delete_orphans_under_prefix(self, folder_path: str) -> None:
        """Delete images under folder_path that have no remaining folder associations.

        Used when removing an indexed folder: images that are also covered by a
        child (or other) indexed folder still have rows in image_folders and must
        not be deleted.
        """
        prefix = os.path.normpath(folder_path) + os.sep
        with self.conn:
            self.conn.execute(
                "DELETE FROM images_fts WHERE path IN ("
                "  SELECT path FROM images"
                "  WHERE instr(lower(path), lower(?)) = 1"
                "  AND id NOT IN (SELECT image_id FROM image_folders)"
                ")",
                (prefix,),
            )
            self.conn.execute(
                "DELETE FROM images"
                " WHERE instr(lower(path), lower(?)) = 1"
                " AND id NOT IN (SELECT image_id FROM image_folders)",
                (prefix,),
            )

    def all_images(self) -> List[Tuple[str, str, float, int, str]]:
        cur = self.conn.execute(
            "SELECT path, filename, mtime, size, metadata_json FROM images"
        )
        return cur.fetchall()

    def get_all_stamps(self) -> dict[str, tuple[float, int]]:
        """Return {path: (mtime, size)} for every indexed image.

        Fetches in 2 000-row batches so the GIL is released between chunks,
        keeping the GUI event loop responsive on large collections.
        """
        result: dict[str, tuple[float, int]] = {}
        cur = self.conn.execute("SELECT path, mtime, size FROM images")
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            for row in rows:
                result[row[0]] = (row[1], row[2])
        return result

    def get_enabled_stamps(self) -> dict[str, tuple[float, int]]:
        """Return {path: (mtime, size)} restricted to images in enabled folders.

        Falls back to get_all_stamps() when image_folders is empty (e.g. a
        CLI-only database with no folder tracking).
        """
        cur = self.conn.execute("SELECT COUNT(*) FROM image_folders")
        if cur.fetchone()[0] == 0:
            return self.get_all_stamps()
        result: dict[str, tuple[float, int]] = {}
        cur = self.conn.execute(
            "SELECT i.path, i.mtime, i.size FROM images i "
            "WHERE EXISTS ("
            "  SELECT 1 FROM image_folders imf "
            "  JOIN indexed_folders f ON f.id = imf.folder_id "
            "  WHERE imf.image_id = i.id AND f.enabled = 1"
            ")"
        )
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            for row in rows:
                result[row[0]] = (row[1], row[2])
        return result

    def get_folder_stamps(self, folder_id: int) -> dict[str, tuple[float, int]]:
        """Return {path: (mtime, size)} for every image associated with *folder_id*.

        Used by the preview-cache builder to render previews for a single
        managed folder rather than the full DB.
        """
        result: dict[str, tuple[float, int]] = {}
        cur = self.conn.execute(
            "SELECT i.path, i.mtime, i.size FROM images i "
            "JOIN image_folders imf ON imf.image_id = i.id "
            "WHERE imf.folder_id = ?",
            (folder_id,),
        )
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            for row in rows:
                result[row[0]] = (row[1], row[2])
        return result

    def _has_indexed_folders_table(self) -> bool:
        cur = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='indexed_folders'"
        )
        return cur.fetchone() is not None

    def set_content_hashes(self, items: list[tuple[str, str, int, int]]) -> None:
        """Store whole-file SHA-256 digests as ``(path, sha256, size, mtime_ns)``.

        ``size``/``mtime_ns`` must come from the stat identity verified during
        the hashing read; readers compare them against a live stat before
        trusting the digest. Unknown paths are ignored.
        """
        if not items:
            return
        self.conn.executemany(
            "UPDATE images SET content_sha256 = ?, content_sha256_size = ?, "
            "content_sha256_mtime_ns = ? WHERE path = ?",
            [(sha256, size, mtime_ns, path) for path, sha256, size, mtime_ns in items],
        )
        self.conn.commit()

    def get_content_hashes(self, paths: list[str]) -> dict[str, tuple[str, int, int]]:
        """Return ``{path: (sha256, size, mtime_ns)}`` for stored content digests.

        A digest only describes the file as it existed at ``(size, mtime_ns)``;
        callers must validate that identity against the current file.
        """
        result: dict[str, tuple[str, int, int]] = {}
        for start in range(0, len(paths), 500):
            chunk = paths[start:start + 500]
            rows = self.conn.execute(
                "SELECT path, content_sha256, content_sha256_size, content_sha256_mtime_ns "
                "FROM images WHERE content_sha256 IS NOT NULL "
                f"AND path IN ({','.join('?' * len(chunk))})",
                chunk,
            ).fetchall()
            for row in rows:
                result[str(row[0])] = (str(row[1]), int(row[2]), int(row[3]))
        return result

    def get_paths_without_content_hash(self) -> set[str]:
        """Return the paths of indexed images that have no stored content digest."""
        return {
            str(row[0]) for row in self.conn.execute(
                "SELECT path FROM images WHERE content_sha256 IS NULL"
            )
        }

    def get_image_search_source(
        self, path: Path, *, image_id: int | None
    ) -> tuple[str, int, float] | None:
        if image_id is not None:
            row = self.conn.execute(
                "SELECT path, size, mtime FROM images WHERE id = ? AND path = ?",
                (image_id, str(path)),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT path, size, mtime FROM images WHERE path = ?", (str(path),),
            ).fetchone()
            if row is None:
                row = self.conn.execute(
                    "SELECT path, size, mtime FROM images WHERE path = ?", (str(path.resolve()),),
                ).fetchone()
        return (str(row[0]), int(row[1]), float(row[2])) if row is not None else None

    def get_images_by_paths(
        self,
        paths: List[str],
        *,
        path_filter: List[str] | None = None,
        ext_filter: str = "",
        restrict_to_enabled_folders: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
    ) -> List[Tuple[int, str, str, str, int, float]]:
        """Fetch full image rows for a list of *paths*, preserving order.

        Returns ``(id, path, filename, metadata_json, size, mtime)`` tuples in
        the same order as *paths* (similarity score order), skipping paths not in
        the DB.  Used by :class:`~exif_turbo.ui.workers.ai_search_worker.AiSearchWorker`
        to hydrate AI hits into the same row format consumed by
        ``_on_search_finished``.
        """
        if not paths:
            return []
        placeholders = ",".join("?" * len(paths))
        path_clause, path_args = self._build_path_clause(path_filter)
        ext_clause, ext_args = self._build_ext_clause(ext_filter)
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        enabled_clause = (
            f" {self._ENABLED_CLAUSE}"
            if restrict_to_enabled_folders and self._has_indexed_folders_table()
            else ""
        )
        cur = self.conn.execute(
            f"SELECT id, path, filename, metadata_json, size, mtime "
            f"FROM images WHERE path IN ({placeholders}) {path_clause} {ext_clause} {date_clause}{enabled_clause} {set_clause}",
            tuple(paths) + path_args + ext_args + date_args + set_args,
        )
        by_path: dict[str, Tuple[int, str, str, str, int, float]] = {}
        for row in cur.fetchall():
            by_path[row[1]] = row
        return [by_path[p] for p in paths if p in by_path]

    def get_filtered_paths(
        self,
        *,
        path_filter: List[str] | None = None,
        ext_filter: str = "",
        restrict_to_enabled_folders: bool = False,
        date_from: int | None = None,
        date_to: int | None = None,
        image_set_id: int | None = None,
        marked_only: bool = False,
    ) -> set[str]:
        """Return image paths matching the current search-related filters."""
        path_clause, path_args = self._build_path_clause(path_filter)
        ext_clause, ext_args = self._build_ext_clause(ext_filter)
        date_clause, date_args = self._build_date_clause(date_from, date_to)
        set_clause, set_args = self._build_image_set_clause(image_set_id)
        marks_clause = "AND images.marked = 1" if marked_only else ""
        enabled_clause = (
            f" {self._ENABLED_CLAUSE}"
            if restrict_to_enabled_folders and self._has_indexed_folders_table()
            else ""
        )
        cur = self.conn.execute(
            f"SELECT path FROM images WHERE 1=1 {path_clause} {ext_clause} {date_clause}{enabled_clause} {set_clause} {marks_clause}",
            path_args + ext_args + date_args + set_args,
        )
        result: set[str] = set()
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            result.update(row[0] for row in rows)
        return result

    def _get_pixel_counts_query(
        self, sql: str, params: tuple = ()
    ) -> dict[str, int]:
        result: dict[str, int] = {}
        cur = self.conn.execute(sql, params)
        while True:
            rows = cur.fetchmany(2000)
            if not rows:
                break
            for path, meta_json in rows:
                px = _pixel_count_from_meta(meta_json)
                if px:
                    result[path] = px
        return result

    def get_image_pixel_counts_for_paths(
        self, paths: Iterable[str]
    ) -> dict[str, int]:
        """Return {path: pixel_count} for the given *paths* only.

        Lets callers that need dimensions for a small subset (e.g. images
        still missing a thumbnail) avoid parsing metadata for the whole
        library.
        """
        result: dict[str, int] = {}
        unique_paths = list(dict.fromkeys(paths))
        chunk_size = 500
        for start in range(0, len(unique_paths), chunk_size):
            chunk = unique_paths[start:start + chunk_size]
            placeholders = ",".join("?" * len(chunk))
            result.update(
                self._get_pixel_counts_query(
                    "SELECT path, metadata_json FROM images "
                    f"WHERE path IN ({placeholders})",
                    tuple(chunk),
                )
            )
        return result

    def get_folder_image_pixel_counts(self, folder_id: int) -> dict[str, int]:
        """Return {path: pixel_count} for images in *folder_id*."""
        return self._get_pixel_counts_query(
            "SELECT i.path, i.metadata_json FROM images i "
            "JOIN image_folders imf ON imf.image_id = i.id "
            "WHERE imf.folder_id = ?",
            (folder_id,),
        )

    def delete_folder_associations(self, folder_id: int) -> None:
        """Remove all image_folders rows for the given folder_id."""
        with self.conn:
            self.conn.execute(
                "DELETE FROM image_folders WHERE folder_id = ?",
                (folder_id,),
            )

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def _init_description_search_index(self) -> None:
        try:
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS image_description_fts "
                "USING fts5(normalized_description, "
                "content='image_description_texts', content_rowid='id', "
                "tokenize='trigram')"
            )
        except Exception as exc:
            message = str(exc).lower()
            if (
                type(exc).__name__ != "OperationalError"
                or ("tokenizer" not in message and "fts5" not in message)
            ):
                raise
            self._description_trigram_available = False
            return

        self.conn.executescript(
            """
            CREATE TRIGGER IF NOT EXISTS image_description_texts_ai
            AFTER INSERT ON image_description_texts BEGIN
                INSERT INTO image_description_fts (rowid, normalized_description)
                VALUES (new.id, new.normalized_description);
            END;

            CREATE TRIGGER IF NOT EXISTS image_description_texts_ad
            AFTER DELETE ON image_description_texts BEGIN
                INSERT INTO image_description_fts (
                    image_description_fts, rowid, normalized_description
                ) VALUES ('delete', old.id, old.normalized_description);
            END;

            CREATE TRIGGER IF NOT EXISTS image_description_texts_au
            AFTER UPDATE ON image_description_texts BEGIN
                INSERT INTO image_description_fts (
                    image_description_fts, rowid, normalized_description
                ) VALUES ('delete', old.id, old.normalized_description);
                INSERT INTO image_description_fts (rowid, normalized_description)
                VALUES (new.id, new.normalized_description);
            END;
            """
        )
        self._description_trigram_available = True

    def _replace_embedded_search_data(
        self, image_id: int, metadata: Mapping[str, object]
    ) -> None:
        self.conn.execute(
            "DELETE FROM image_embedded_tags WHERE image_id = ?", (image_id,)
        )
        for label in extract_embedded_keyword_labels(metadata):
            normalized_label = _normalize_search_value(label)
            if normalized_label:
                self.conn.execute(
                    "INSERT OR IGNORE INTO image_embedded_tags "
                    "(image_id, normalized_label, display_label) VALUES (?, ?, ?)",
                    (image_id, normalized_label, label.strip()),
                )
        self._replace_description_search_text(
            image_id, "embedded", extract_embedded_description(metadata)
        )

    def _replace_description_search_text(
        self, image_id: int, source: str, description: str
    ) -> None:
        self.conn.execute(
            "DELETE FROM image_description_texts WHERE image_id = ? AND source = ?",
            (image_id, source),
        )
        normalized_description = _normalize_search_value(description)
        if normalized_description:
            self.conn.execute(
                "INSERT INTO image_description_texts "
                "(image_id, source, normalized_description) VALUES (?, ?, ?)",
                (image_id, source, normalized_description),
            )

    def _migrate_structured_search_indexes(self) -> None:
        if self.migration_completed(_STRUCTURED_SEARCH_MIGRATION):
            return

        from ..tagging.sidecar_repository import FilesystemSidecarRepository

        sidecar_repository = FilesystemSidecarRepository()
        cursor = self.conn.execute(
            "SELECT i.id, i.path, i.metadata_json, d.description, s.image_id "
            "FROM images i "
            "LEFT JOIN image_descriptions d ON d.image_id = i.id "
            "LEFT JOIN image_sidecar_state s ON s.image_id = i.id "
            "ORDER BY i.id"
        )
        while True:
            rows = cursor.fetchmany(250)
            if not rows:
                break

            backfill_rows: list[
                tuple[int, dict[str, object], str, ImageSidecar | None, bool]
            ] = []
            for image_id_value, path, metadata_json, custom_description, has_sidecar in rows:
                try:
                    metadata_value = json.loads(metadata_json or "{}")
                    metadata = metadata_value if isinstance(metadata_value, dict) else {}
                except (TypeError, ValueError):
                    metadata = {}
                sidecar: ImageSidecar | None = None
                sidecar_read = False
                if has_sidecar is not None:
                    sidecar_read = True
                    try:
                        loaded_sidecar = sidecar_repository.read(Path(path))
                        sidecar = (
                            loaded_sidecar.sidecar
                            if loaded_sidecar is not None
                            else None
                        )
                    except (OSError, RuntimeError, ValueError):
                        sidecar = None
                        sidecar_read = False
                backfill_rows.append(
                    (
                        int(image_id_value),
                        metadata,
                        str(custom_description or ""),
                        sidecar,
                        sidecar_read,
                    )
                )

            with self.conn:
                for image_id, metadata, custom_description, sidecar, sidecar_read in backfill_rows:
                    self._replace_embedded_search_data(image_id, metadata)
                    self._replace_description_search_text(
                        image_id, "custom", custom_description
                    )
                    if sidecar_read:
                        self.conn.execute(
                            "DELETE FROM image_tag_exclusions WHERE image_id = ?",
                            (image_id,),
                        )
                        if sidecar is not None:
                            for label in sidecar.excluded_embedded_tags:
                                self.conn.execute(
                                    "INSERT OR IGNORE INTO image_tag_exclusions "
                                    "(image_id, normalized_label) VALUES (?, ?)",
                                    (image_id, _normalize_search_value(label)),
                                )
                            exclude_all = int(sidecar.exclude_all_embedded_tags)
                        else:
                            exclude_all = 0
                        self.conn.execute(
                            "UPDATE image_sidecar_state "
                            "SET exclude_all_embedded_tags = ? WHERE image_id = ?",
                            (exclude_all, image_id),
                        )

        self.mark_migration_completed(_STRUCTURED_SEARCH_MIGRATION)

    def _migrate_non_tag_text_fts(self) -> None:
        if self.migration_completed(_TEXT_NOT_FTS_MIGRATION):
            return

        cursor = self.conn.execute(
            "SELECT i.id, i.path, i.filename, i.metadata_json, "
            "COALESCE(d.description, '') "
            "FROM images i LEFT JOIN image_descriptions d ON d.image_id = i.id "
            "ORDER BY i.id"
        )
        while True:
            rows = cursor.fetchmany(500)
            if not rows:
                break

            with self.conn:
                for image_id, path, filename, metadata_json, custom_description in rows:
                    try:
                        metadata_value = json.loads(metadata_json or "{}")
                        metadata = (
                            metadata_value if isinstance(metadata_value, dict) else {}
                        )
                    except (TypeError, ValueError):
                        metadata = {}
                    self._write_non_tag_fts_row(
                        int(image_id),
                        str(path),
                        str(filename),
                        metadata_text_without_embedded_keywords(metadata),
                        str(custom_description or ""),
                    )

        self.mark_migration_completed(_TEXT_NOT_FTS_MIGRATION)

    def _refresh_non_tag_fts_row(
        self, image_path: str, *, metadata_text: str | None = None
    ) -> None:
        image_row = self.conn.execute(
            "SELECT i.id, i.path, i.filename, i.metadata_json, "
            "COALESCE(d.description, '') "
            "FROM images i LEFT JOIN image_descriptions d ON d.image_id = i.id "
            "WHERE i.path = ?",
            (image_path,),
        ).fetchone()
        if image_row is None:
            return

        image_id, path, filename, metadata_json, custom_description = image_row
        if metadata_text is None:
            current = self.conn.execute(
                "SELECT metadata_text FROM images_non_tag_fts WHERE rowid = ?",
                (image_id,),
            ).fetchone()
            if current is None:
                try:
                    metadata_value = json.loads(metadata_json or "{}")
                    metadata = (
                        metadata_value if isinstance(metadata_value, dict) else {}
                    )
                except (TypeError, ValueError):
                    metadata = {}
                metadata_text = metadata_text_without_embedded_keywords(metadata)
            else:
                metadata_text = str(current[0])

        self._write_non_tag_fts_row(
            int(image_id),
            str(path),
            str(filename),
            metadata_text,
            str(custom_description or ""),
        )

    def _write_non_tag_fts_row(
        self,
        image_id: int,
        path: str,
        filename: str,
        metadata_text: str,
        custom_description: str,
    ) -> None:
        self.conn.execute(
            "DELETE FROM images_non_tag_fts WHERE rowid = ?", (image_id,)
        )
        self.conn.execute(
            "INSERT INTO images_non_tag_fts "
            "(rowid, path, filename, metadata_text, custom_description) "
            "VALUES (?, ?, ?, ?, ?)",
            (image_id, path, filename, metadata_text, custom_description),
        )

    def _migrate_fts_tags_text(self) -> None:
        # FTS5 exposes internal hidden columns via table_xinfo, so table_info is
        # intentionally used here to inspect only the declared searchable fields.
        columns = {
            str(row[1])
            for row in self.conn.execute("PRAGMA table_info(images_fts)").fetchall()
        }
        if "tags_text" in columns:
            return
        with self.conn:
            self.conn.execute(
                "CREATE VIRTUAL TABLE images_fts_new "
                "USING fts5(path, filename, metadata_text, tags_text)"
            )
            self.conn.execute(
                """
                INSERT INTO images_fts_new (
                    rowid, path, filename, metadata_text, tags_text
                )
                SELECT images.id, images.path, images.filename,
                       COALESCE(images_fts.metadata_text, ''),
                       COALESCE((
                           SELECT group_concat(search_term, ' ')
                           FROM (
                               SELECT display_label AS search_term
                               FROM image_free_tags
                               WHERE image_id = images.id
                               UNION ALL
                               SELECT description AS search_term
                               FROM image_descriptions
                               WHERE image_id = images.id
                           )
                       ), '')
                FROM images
                LEFT JOIN images_fts ON images_fts.rowid = images.id
                """
            )
            self.conn.execute("DROP TABLE images_fts")
            self.conn.execute("ALTER TABLE images_fts_new RENAME TO images_fts")

    def _refresh_fts_row(
        self,
        image_path: str,
        *,
        metadata_text: str | None = None,
        tags_text: str | None = None,
    ) -> None:
        image_row = self.conn.execute(
            "SELECT id, path, filename FROM images WHERE path = ?", (image_path,)
        ).fetchone()
        if image_row is None:
            return
        current_fts = self.conn.execute(
            "SELECT metadata_text, tags_text FROM images_fts WHERE rowid = ?",
            (image_row[0],),
        ).fetchone()
        current_metadata = current_fts[0] if current_fts is not None else ""
        current_tags = current_fts[1] if current_fts is not None else ""
        self.conn.execute(
            """
            INSERT OR REPLACE INTO images_fts (
                rowid, path, filename, metadata_text, tags_text
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                image_row[0],
                image_row[1],
                image_row[2],
                current_metadata if metadata_text is None else metadata_text,
                current_tags if tags_text is None else tags_text,
            ),
        )

    def _build_tags_text(self, image_id: int) -> str:
        """Build the shared sidecar FTS text from custom tags and description."""
        rows = self.conn.execute(
            """
            SELECT display_label FROM image_free_tags WHERE image_id = ?
            UNION ALL
            SELECT description FROM image_descriptions WHERE image_id = ?
            """,
            (image_id, image_id),
        ).fetchall()
        return " ".join(str(row[0]) for row in rows)

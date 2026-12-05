from __future__ import annotations

from dataclasses import dataclass
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ..i18n import _
from .image_index_repository import ImageIndexRepository

RemovalSource = Literal["duplicates", "marked"]
BinState = Literal[
    "staging", "prepared", "binned", "restoring", "restored_cleanup", "purging"
]

_TRANSITIONS: dict[BinState, frozenset[BinState]] = {
    "staging": frozenset({"prepared"}),
    "prepared": frozenset(),
    "binned": frozenset({"restoring", "purging"}),
    "restoring": frozenset(),
    "restored_cleanup": frozenset(),
    "purging": frozenset(),
}


@dataclass(frozen=True)
class RecycleBinEntry:
    id: str
    batch_id: str
    original_path: str
    source: RemovalSource
    removed_at: str
    expires_at: str | None
    state: BinState
    image_size: int
    sidecar_size: int | None
    image_sha256: str | None
    sidecar_sha256: str | None
    restored_sidecar_sha256: str | None
    destination_path: str | None
    error: str | None
    expected_image_sha256: str | None
    expected_sidecar_sha256: str | None
    restored_indexed: bool | None
    image_restore_rename: bool
    sidecar_restore_rename: bool


class RecycleBinRepository:
    """Persist recovery metadata in the same encrypted database as the index."""

    def __init__(self, images: ImageIndexRepository) -> None:
        self._images = images
        self._conn = images.conn
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS recycle_bin_entries (
                id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                original_path TEXT NOT NULL,
                source TEXT NOT NULL CHECK (source IN ('duplicates', 'marked')),
                removed_at TEXT NOT NULL,
                expires_at TEXT,
                retention_us INTEGER CHECK (retention_us > 0),
                state TEXT NOT NULL CHECK (
                    state IN (
                        'staging', 'prepared', 'binned', 'restoring',
                        'restored_cleanup', 'purging'
                    )
                ),
                image_size INTEGER NOT NULL CHECK (image_size >= 0),
                sidecar_size INTEGER CHECK (sidecar_size >= 0),
                image_sha256 TEXT,
                sidecar_sha256 TEXT,
                restored_sidecar_sha256 TEXT,
                destination_path TEXT,
                error TEXT,
                expected_image_sha256 TEXT,
                expected_sidecar_sha256 TEXT,
                restored_indexed INTEGER CHECK (restored_indexed IN (0, 1)),
                image_restore_rename INTEGER NOT NULL DEFAULT 0,
                sidecar_restore_rename INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_recycle_bin_batch
                ON recycle_bin_entries(batch_id);
            CREATE INDEX IF NOT EXISTS idx_recycle_bin_expiry
                ON recycle_bin_entries(expires_at);
            CREATE TABLE IF NOT EXISTS recycle_set_identities (
                set_id INTEGER PRIMARY KEY REFERENCES image_sets(id) ON DELETE CASCADE,
                token TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS recycle_bin_memberships (
                entry_id TEXT NOT NULL REFERENCES recycle_bin_entries(id) ON DELETE CASCADE,
                set_token TEXT NOT NULL,
                PRIMARY KEY (entry_id, set_token)
            );
            CREATE TABLE IF NOT EXISTS recycle_pending_restores (
                path TEXT PRIMARY KEY,
                image_sha256 TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recycle_pending_memberships (
                path TEXT NOT NULL REFERENCES recycle_pending_restores(path) ON DELETE CASCADE,
                set_token TEXT NOT NULL,
                PRIMARY KEY (path, set_token)
            );
            CREATE TABLE IF NOT EXISTS recycle_bin_keys (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                media_key BLOB NOT NULL CHECK (length(media_key) = 32)
            );
            """
        )
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(recycle_bin_entries)")
        }
        if "retention_us" not in columns:
            with self._conn:
                self._conn.execute("ALTER TABLE recycle_bin_entries ADD COLUMN retention_us INTEGER")
                rows = self._conn.execute(
                    "SELECT id, removed_at, expires_at FROM recycle_bin_entries "
                    "WHERE expires_at IS NOT NULL"
                ).fetchall()
                for entry_id, removed_at, expires_at in rows:
                    retention = datetime.fromisoformat(expires_at) - datetime.fromisoformat(removed_at)
                    self._conn.execute(
                        "UPDATE recycle_bin_entries SET retention_us = ? WHERE id = ?",
                        (retention // timedelta(microseconds=1), entry_id),
                    )
        if "restored_sidecar_sha256" not in columns:
            with self._conn:
                self._conn.execute(
                    "ALTER TABLE recycle_bin_entries ADD COLUMN restored_sidecar_sha256 TEXT"
                )
        for column in ("expected_image_sha256", "expected_sidecar_sha256"):
            if column not in columns:
                with self._conn:
                    self._conn.execute(
                        f"ALTER TABLE recycle_bin_entries ADD COLUMN {column} TEXT"
                    )
        if "restored_indexed" not in columns:
            with self._conn:
                self._conn.execute(
                    "ALTER TABLE recycle_bin_entries ADD COLUMN restored_indexed INTEGER"
                )
                self._conn.execute(
                    "UPDATE recycle_bin_entries SET restored_indexed = 1 "
                    "WHERE state = 'restored_cleanup'"
                )
        for column in ("image_restore_rename", "sidecar_restore_rename"):
            if column not in columns:
                with self._conn:
                    self._conn.execute(
                        f"ALTER TABLE recycle_bin_entries ADD COLUMN {column} "
                        "INTEGER NOT NULL DEFAULT 0"
                    )

    def create_entry(
        self,
        path: Path,
        *,
        batch_id: str,
        source: RemovalSource,
        image_size: int,
        sidecar_size: int | None,
        removed_at: datetime,
        retention: timedelta | None,
        expected_image_sha256: str | None = None,
        expected_sidecar_sha256: str | None = None,
    ) -> RecycleBinEntry:
        if not path.is_absolute():
            raise ValueError(_("Original path must be absolute"))
        if not batch_id:
            raise ValueError(_("Batch ID must not be empty"))
        if source not in ("duplicates", "marked"):
            raise ValueError(_("Invalid removal source"))
        if image_size < 0 or (sidecar_size is not None and sidecar_size < 0):
            raise ValueError(_("File sizes must not be negative"))
        if expected_image_sha256 is not None and not self._valid_sha256(expected_image_sha256):
            raise ValueError(_("Invalid expected image SHA-256"))
        if expected_sidecar_sha256 is not None and (
            sidecar_size is None or not self._valid_sha256(expected_sidecar_sha256)
        ):
            raise ValueError(_("Invalid expected sidecar SHA-256"))
        if expected_image_sha256 is not None and (
            (sidecar_size is None) != (expected_sidecar_sha256 is None)
        ):
            raise ValueError(_("Expected sidecar digest must match the recorded sidecar"))
        if removed_at.tzinfo is None or removed_at.utcoffset() is None:
            raise ValueError(_("Removal time must include a timezone"))
        if retention is not None and retention <= timedelta(0):
            raise ValueError(_("Retention must be positive"))
        removed_at = removed_at.astimezone(timezone.utc)
        expires_at = removed_at + retention if retention is not None else None
        entry_id = uuid4().hex

        with self._conn:
            image = self._conn.execute(
                "SELECT id FROM images WHERE path = ?", (str(path),)
            ).fetchone()
            if image is None:
                raise ValueError(_("Image is not indexed: {path}").format(path=path))
            self._conn.execute(
                "INSERT INTO recycle_bin_entries "
                "(id, batch_id, original_path, source, removed_at, expires_at, retention_us, "
                "state, image_size, sidecar_size, expected_image_sha256, expected_sidecar_sha256) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'staging', ?, ?, ?, ?)",
                (
                    entry_id, batch_id, str(path), source,
                    removed_at.isoformat(timespec="microseconds"),
                    expires_at.isoformat(timespec="microseconds")
                    if expires_at is not None else None,
                    retention // timedelta(microseconds=1) if retention is not None else None,
                    image_size, sidecar_size, expected_image_sha256, expected_sidecar_sha256,
                ),
            )
            self._snapshot_memberships(entry_id, int(image[0]))
        return self.get_entry(entry_id)

    def _snapshot_memberships(self, entry_id: str, image_id: int) -> None:
        set_ids = [
            int(row[0])
            for row in self._conn.execute(
                "SELECT set_id FROM image_set_members WHERE image_id = ?", (image_id,)
            )
        ]
        self._conn.execute(
            "DELETE FROM recycle_bin_memberships WHERE entry_id = ?", (entry_id,)
        )
        for set_id in set_ids:
            self._conn.execute(
                "INSERT OR IGNORE INTO recycle_set_identities(set_id, token) VALUES (?, ?)",
                (set_id, uuid4().hex),
            )
            self._conn.execute(
                "INSERT INTO recycle_bin_memberships(entry_id, set_token) "
                "SELECT ?, token FROM recycle_set_identities WHERE set_id = ?",
                (entry_id, set_id),
            )

    def media_key(self) -> bytes:
        """Return the key that encrypts stored media; it lives in the encrypted database."""
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO recycle_bin_keys (id, media_key) VALUES (1, ?)",
                (os.urandom(32),),
            )
            row = self._conn.execute(
                "SELECT media_key FROM recycle_bin_keys WHERE id = 1"
            ).fetchone()
        return bytes(row[0])

    @staticmethod
    def _row_to_entry(row: tuple) -> RecycleBinEntry:
        (
            entry_id, batch_id, original_path, source, removed_at, expires_at, state,
            image_size, sidecar_size, image_sha256, sidecar_sha256, restored_sidecar_sha256,
            destination_path, error, expected_image_sha256, expected_sidecar_sha256,
            restored_indexed, image_restore_rename, sidecar_restore_rename,
        ) = row
        return RecycleBinEntry(
            entry_id, batch_id, original_path, source, removed_at, expires_at, state,
            image_size, sidecar_size, image_sha256, sidecar_sha256, restored_sidecar_sha256,
            destination_path, error, expected_image_sha256, expected_sidecar_sha256,
            None if restored_indexed is None else bool(restored_indexed),
            bool(image_restore_rename), bool(sidecar_restore_rename),
        )

    def get_entry(self, entry_id: str) -> RecycleBinEntry:
        row = self._conn.execute(
            "SELECT id, batch_id, original_path, source, removed_at, expires_at, "
            "state, image_size, sidecar_size, image_sha256, sidecar_sha256, restored_sidecar_sha256, "
            "destination_path, error, expected_image_sha256, expected_sidecar_sha256, restored_indexed, "
            "image_restore_rename, sidecar_restore_rename "
            "FROM recycle_bin_entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise KeyError(_("Recycle Bin entry not found: {entry_id}").format(entry_id=entry_id))
        return self._row_to_entry(row)

    def list_entries(self) -> list[RecycleBinEntry]:
        rows = self._conn.execute(
            "SELECT id, batch_id, original_path, source, removed_at, expires_at, "
            "state, image_size, sidecar_size, image_sha256, sidecar_sha256, restored_sidecar_sha256, "
            "destination_path, error, expected_image_sha256, expected_sidecar_sha256, restored_indexed, "
            "image_restore_rename, sidecar_restore_rename "
            "FROM recycle_bin_entries ORDER BY removed_at, id"
        )
        return [self._row_to_entry(row) for row in rows]

    def mark_prepared(
        self,
        entry_id: str,
        image_sha256: str,
        sidecar_sha256: str | None,
    ) -> None:
        entry = self.get_entry(entry_id)
        if not self._valid_sha256(image_sha256):
            raise ValueError(_("Invalid image SHA-256"))
        if (entry.sidecar_size is None) != (sidecar_sha256 is None):
            raise ValueError(_("Sidecar digest must match the recorded sidecar"))
        if sidecar_sha256 is not None and not self._valid_sha256(sidecar_sha256):
            raise ValueError(_("Invalid sidecar SHA-256"))
        if entry.expected_image_sha256 is not None and (
            entry.expected_image_sha256 != image_sha256
            or entry.expected_sidecar_sha256 != sidecar_sha256
        ):
            raise ValueError(_("File content changed since the removal was reviewed"))
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET state = 'prepared', image_sha256 = ?, "
                "sidecar_sha256 = ?, error = NULL WHERE id = ? AND state = 'staging'",
                (image_sha256, sidecar_sha256, entry_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Entry is not in the staging state"))

    @staticmethod
    def _valid_sha256(value: str) -> bool:
        return len(value) == 64 and all(char in "0123456789abcdef" for char in value)

    def transition(
        self,
        entry_id: str,
        expected: BinState,
        target: BinState,
        *,
        destination: Path | None = None,
    ) -> None:
        if target not in _TRANSITIONS[expected] or target == "prepared":
            raise ValueError(_("Invalid Recycle Bin transition: {expected} -> {target}").format(expected=expected, target=target))
        if target == "restoring" and (destination is None or not destination.is_absolute()):
            raise ValueError(_("Restore destination must be an absolute path"))
        if target != "restoring" and destination is not None:
            raise ValueError(_("Destination is only valid when starting a restore"))
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET state = ?, destination_path = ?, "
                "error = NULL WHERE id = ? AND state = ?",
                (target, str(destination) if destination is not None else None, entry_id, expected),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Entry is not in the {expected} state").format(expected=expected))

    def finish_move(self, entry_id: str, *, completed_at: datetime | None = None) -> None:
        """Atomically remove the catalog entry after the filesystem move succeeds."""
        entry = self.get_entry(entry_id)
        completed_at = completed_at or datetime.now(timezone.utc)
        if completed_at.tzinfo is None or completed_at.utcoffset() is None:
            raise ValueError(_("Completion time must include a timezone"))
        completed_at = completed_at.astimezone(timezone.utc)
        with self._conn:
            row = self._conn.execute(
                "SELECT retention_us FROM recycle_bin_entries WHERE id = ?", (entry_id,)
            ).fetchone()
            if row is None:
                raise KeyError(_("Recycle Bin entry not found: {entry_id}").format(entry_id=entry_id))
            expiry = (
                completed_at + timedelta(microseconds=int(row[0]))
                if row[0] is not None else None
            )
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET state = 'binned', removed_at = ?, "
                "expires_at = ?, error = NULL "
                "WHERE id = ? AND state = 'prepared'",
                (
                    completed_at.isoformat(timespec="microseconds"),
                    expiry.isoformat(timespec="microseconds") if expiry is not None else None,
                    entry_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Entry is not in the prepared state"))
            image = self._conn.execute(
                "SELECT id FROM images WHERE path = ?", (entry.original_path,)
            ).fetchone()
            if image is not None:
                self._snapshot_memberships(entry_id, int(image[0]))
            self._conn.execute("DELETE FROM images_fts WHERE path = ?", (entry.original_path,))
            self._conn.execute("DELETE FROM images WHERE path = ?", (entry.original_path,))

    def mark_restored_indexed(
        self, entry_id: str, destination: Path, *, sidecar_sha256: str | None = None,
    ) -> None:
        """Attach surviving sets and journal cleanup after successful reindexing."""
        entry = self.get_entry(entry_id)
        if entry.state != "restoring" or entry.destination_path != str(destination):
            raise ValueError(_("Entry is not being restored to this destination"))
        if (entry.sidecar_size is None) != (sidecar_sha256 is None):
            raise ValueError(_("Restored sidecar checksum does not match the entry"))
        if sidecar_sha256 is not None and not self._valid_sha256(sidecar_sha256):
            raise ValueError(_("Invalid restored sidecar SHA-256"))
        with self._conn:
            row = self._conn.execute(
                "SELECT id FROM images WHERE path = ?", (str(destination),)
            ).fetchone()
            if row is None:
                raise ValueError(_("Restored image is not indexed: {path}").format(path=destination))
            self._conn.execute(
                "INSERT OR IGNORE INTO image_set_members(set_id, image_id) "
                "SELECT identities.set_id, ? FROM recycle_bin_memberships AS memberships "
                "JOIN recycle_set_identities AS identities "
                "ON identities.token = memberships.set_token "
                "WHERE memberships.entry_id = ?",
                (row[0], entry_id),
            )
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET state = 'restored_cleanup', "
                "restored_sidecar_sha256 = ?, restored_indexed = 1, error = NULL "
                "WHERE id = ? AND state = 'restoring' AND destination_path = ?",
                (sidecar_sha256, entry_id, str(destination)),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Restore state changed while indexing"))

    def mark_restore_rename(self, entry_id: str, *, sidecar: bool) -> None:
        column = "sidecar_restore_rename" if sidecar else "image_restore_rename"
        with self._conn:
            cursor = self._conn.execute(
                f"UPDATE recycle_bin_entries SET {column} = 1 "
                "WHERE id = ? AND state = 'restoring'", (entry_id,),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Entry is not in the restoring state"))

    def mark_restored_unindexed(
        self, entry_id: str, destination: Path, *, sidecar_sha256: str | None = None,
    ) -> None:
        """Retain membership fingerprints until a later index scan sees this file."""
        entry = self.get_entry(entry_id)
        if entry.state != "restoring" or entry.destination_path != str(destination):
            raise ValueError(_("Entry is not being restored to this destination"))
        if entry.image_sha256 is None:
            raise ValueError(_("Entry has no image checksum"))
        if (entry.sidecar_size is None) != (sidecar_sha256 is None):
            raise ValueError(_("Restored sidecar checksum does not match the entry"))
        if sidecar_sha256 is not None and not self._valid_sha256(sidecar_sha256):
            raise ValueError(_("Invalid restored sidecar SHA-256"))
        with self._conn:
            self._conn.execute(
                "INSERT INTO recycle_pending_restores(path, image_sha256) VALUES (?, ?)",
                (str(destination), entry.image_sha256),
            )
            self._conn.execute(
                "INSERT INTO recycle_pending_memberships(path, set_token) "
                "SELECT ?, set_token FROM recycle_bin_memberships WHERE entry_id = ?",
                (str(destination), entry_id),
            )
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET state = 'restored_cleanup', "
                "restored_sidecar_sha256 = ?, restored_indexed = 0, error = NULL "
                "WHERE id = ? AND state = 'restoring' AND destination_path = ?",
                (sidecar_sha256, entry_id, str(destination)),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Restore state changed during finalization"))

    def pending_restores(self) -> dict[str, str]:
        return {
            str(path): str(checksum)
            for path, checksum in self._conn.execute(
                "SELECT path, image_sha256 FROM recycle_pending_restores"
            )
        }

    def finish_pending_restore(self, path: str, image_sha256: str) -> None:
        with self._conn:
            pending = self._conn.execute(
                "SELECT image_sha256 FROM recycle_pending_restores WHERE path = ?", (path,)
            ).fetchone()
            if pending is None or pending[0] != image_sha256:
                raise ValueError(_("Restored file no longer matches its saved identity: {path}").format(path=path))
            image = self._conn.execute(
                "SELECT id FROM images WHERE path = ?", (path,)
            ).fetchone()
            if image is None:
                raise ValueError(_("Restored file is not indexed: {path}").format(path=path))
            self._conn.execute(
                "INSERT OR IGNORE INTO image_set_members(set_id, image_id) "
                "SELECT identities.set_id, ? FROM recycle_pending_memberships AS memberships "
                "JOIN recycle_set_identities AS identities "
                "ON identities.token = memberships.set_token WHERE memberships.path = ?",
                (image[0], path),
            )
            self._conn.execute("DELETE FROM recycle_pending_restores WHERE path = ?", (path,))

    def finish_cleanup(self, entry_id: str, expected: BinState) -> None:
        if expected not in ("purging", "restored_cleanup"):
            raise ValueError(_("Entry is not in a cleanup state"))
        with self._conn:
            cursor = self._conn.execute(
                "DELETE FROM recycle_bin_entries WHERE id = ? AND state = ?",
                (entry_id, expected),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Entry is not in the expected cleanup state"))

    def list_expired(self, now: datetime) -> list[RecycleBinEntry]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError(_("Current time must include a timezone"))
        instant = now.astimezone(timezone.utc).isoformat(timespec="microseconds")
        rows = self._conn.execute(
            "SELECT id, batch_id, original_path, source, removed_at, expires_at, "
            "state, image_size, sidecar_size, image_sha256, sidecar_sha256, restored_sidecar_sha256, "
            "destination_path, error, expected_image_sha256, expected_sidecar_sha256, restored_indexed, "
            "image_restore_rename, sidecar_restore_rename "
            "FROM recycle_bin_entries "
            "WHERE state = 'binned' AND expires_at IS NOT NULL AND expires_at <= ? "
            "ORDER BY expires_at, id",
            (instant,),
        )
        return [self._row_to_entry(row) for row in rows]

    def record_error(self, entry_id: str, message: str) -> None:
        if not message:
            raise ValueError(_("Error message must not be empty"))
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET error = ? WHERE id = ?", (message, entry_id)
            )
            if cursor.rowcount != 1:
                raise KeyError(_("Recycle Bin entry not found: {entry_id}").format(entry_id=entry_id))

    def clear_error(self, entry_id: str) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE recycle_bin_entries SET error = NULL WHERE id = ?", (entry_id,)
            )
            if cursor.rowcount != 1:
                raise KeyError(_("Recycle Bin entry not found: {entry_id}").format(entry_id=entry_id))

    def surviving_set_ids(self, entry_id: str) -> tuple[int, ...]:
        self.get_entry(entry_id)
        return tuple(
            int(row[0])
            for row in self._conn.execute(
                "SELECT identities.set_id FROM recycle_bin_memberships AS memberships "
                "JOIN recycle_set_identities AS identities "
                "ON identities.token = memberships.set_token "
                "WHERE memberships.entry_id = ? ORDER BY identities.set_id",
                (entry_id,),
            )
        )

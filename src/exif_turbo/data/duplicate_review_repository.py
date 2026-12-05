from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Literal, Sequence
from uuid import uuid4

from ..i18n import _
from ..models.duplicate_evidence import (
    ClusterSummary, RepresentativeAudit, VisualPairEvidence,
)
from .image_index_repository import ImageIndexRepository

MatchType = Literal["exact", "likely", "visual"]
ReviewChoice = Literal["undecided", "keep", "bin"]
ReviewStatus = Literal["pending", "reviewed", "kept_all", "skipped"]
ReviewScope = Literal["match", "family"]
ScanState = Literal["running", "completed", "canceled", "failed"]


@dataclass(frozen=True)
class ReviewFile:
    path: str
    content_sha256: str
    sidecar_sha256: str | None


@dataclass(frozen=True)
class ReviewGroup:
    key: str
    match_type: MatchType
    reference: str
    status: ReviewStatus
    choices: dict[str, ReviewChoice]
    scope: ReviewScope = "match"
    superseded_by: str | None = None


@dataclass(frozen=True)
class SavedReviewGroup:
    review: ReviewGroup
    members: tuple[ReviewFile, ...]
    stale: bool = False
    evidence: VisualPairEvidence | None = None
    cluster_id: str | None = None


@dataclass(frozen=True)
class SavedScan:
    scan_id: str
    scope_key: str
    state: ScanState


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def review_group_key(
    match_type: MatchType, members: Sequence[ReviewFile], *, scope: ReviewScope = "match",
) -> str:
    if match_type not in ("exact", "likely", "visual"):
        raise ValueError(_("Invalid duplicate match type"))
    if scope not in ("match", "family"):
        raise ValueError(_("Invalid duplicate review scope"))
    if len(members) < 2 or len({member.path for member in members}) != len(members):
        raise ValueError(_("A duplicate group requires at least two distinct paths"))
    for member in members:
        if (
            not member.path
            or not _is_sha256(member.content_sha256)
            or (member.sidecar_sha256 is not None and not _is_sha256(member.sidecar_sha256))
        ):
            raise ValueError(_("Invalid duplicate file fingerprint"))
    canonical = [
        [member.path, member.content_sha256, member.sidecar_sha256]
        for member in sorted(members, key=lambda member: member.path)
    ]
    namespace = match_type if scope == "match" else "family-v1"
    return hashlib.sha256(
        json.dumps([namespace, canonical], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


class DuplicateReviewRepository:
    """Persist decisions only for the exact media and sidecars reviewed."""

    def __init__(self, images: ImageIndexRepository) -> None:
        self._conn = images.conn
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS duplicate_review_groups (
                group_key TEXT PRIMARY KEY,
                match_type TEXT NOT NULL CHECK (match_type IN ('exact', 'likely', 'visual')),
                reference_path TEXT NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN ('pending', 'reviewed', 'kept_all', 'skipped')
                )
            );
            CREATE TABLE IF NOT EXISTS duplicate_review_members (
                group_key TEXT NOT NULL REFERENCES duplicate_review_groups(group_key)
                    ON DELETE CASCADE,
                path TEXT NOT NULL,
                choice TEXT NOT NULL CHECK (choice IN ('undecided', 'keep', 'bin')),
                content_sha256 TEXT,
                sidecar_sha256 TEXT,
                PRIMARY KEY (group_key, path)
            );
            CREATE INDEX IF NOT EXISTS duplicate_review_members_by_path
                ON duplicate_review_members(path, group_key);
            CREATE TABLE IF NOT EXISTS duplicate_family_sources (
                family_key TEXT NOT NULL REFERENCES duplicate_review_groups(group_key)
                    ON DELETE CASCADE,
                group_key TEXT NOT NULL REFERENCES duplicate_review_groups(group_key)
                    ON DELETE CASCADE,
                PRIMARY KEY (family_key, group_key)
            );
            CREATE TABLE IF NOT EXISTS duplicate_scans (
                scan_id TEXT PRIMARY KEY,
                scope_key TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('running', 'completed', 'canceled', 'failed')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS duplicate_scan_groups (
                scan_id TEXT NOT NULL REFERENCES duplicate_scans(scan_id) ON DELETE CASCADE,
                group_key TEXT NOT NULL REFERENCES duplicate_review_groups(group_key) ON DELETE CASCADE,
                position INTEGER NOT NULL,
                PRIMARY KEY (scan_id, group_key)
            );
            CREATE INDEX IF NOT EXISTS duplicate_scan_group_positions
                ON duplicate_scan_groups(scan_id, position);
            CREATE TABLE IF NOT EXISTS duplicate_perceptual_hashes (
                path TEXT PRIMARY KEY REFERENCES images(path) ON DELETE CASCADE,
                content_sha256 TEXT NOT NULL,
                hash_value TEXT NOT NULL,
                algorithm TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS duplicate_scan_metadata (
                scan_id TEXT PRIMARY KEY REFERENCES duplicate_scans(scan_id) ON DELETE CASCADE,
                metadata TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS duplicate_visual_pairs (
                scan_id TEXT NOT NULL REFERENCES duplicate_scans(scan_id) ON DELETE CASCADE,
                first_image_id INTEGER NOT NULL,
                second_image_id INTEGER NOT NULL,
                group_key TEXT NOT NULL REFERENCES duplicate_review_groups(group_key),
                distance REAL NOT NULL CHECK(distance >= 0 AND distance <= 2),
                first_view TEXT NOT NULL,
                second_view TEXT NOT NULL,
                profile TEXT NOT NULL,
                revision INTEGER NOT NULL,
                CHECK(first_image_id > 0 AND first_image_id < second_image_id),
                PRIMARY KEY(scan_id, first_image_id, second_image_id)
            );
            CREATE TABLE IF NOT EXISTS duplicate_clusters (
                scan_id TEXT NOT NULL REFERENCES duplicate_scans(scan_id) ON DELETE CASCADE,
                cluster_id TEXT NOT NULL,
                representative TEXT,
                PRIMARY KEY(scan_id, cluster_id)
            );
            CREATE TABLE IF NOT EXISTS duplicate_cluster_groups (
                scan_id TEXT NOT NULL,
                cluster_id TEXT NOT NULL,
                group_key TEXT NOT NULL REFERENCES duplicate_review_groups(group_key),
                PRIMARY KEY(scan_id, group_key),
                FOREIGN KEY(scan_id, cluster_id) REFERENCES duplicate_clusters(scan_id, cluster_id)
                    ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS duplicate_cluster_members (
                scan_id TEXT NOT NULL,
                cluster_id TEXT NOT NULL,
                path TEXT NOT NULL,
                distance REAL CHECK(distance >= 0 AND distance <= 2),
                status TEXT NOT NULL CHECK(status IN ('pass', 'fail', 'unknown')),
                PRIMARY KEY(scan_id, cluster_id, path),
                FOREIGN KEY(scan_id, cluster_id) REFERENCES duplicate_clusters(scan_id, cluster_id)
                    ON DELETE CASCADE
            );
            """
        )
        columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(duplicate_review_members)")
        }
        for column in ("content_sha256", "sidecar_sha256"):
            if column not in columns:
                with self._conn:
                    self._conn.execute(
                        f"ALTER TABLE duplicate_review_members ADD COLUMN {column} TEXT"
                    )
        group_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(duplicate_review_groups)")
        }
        if "suggested_reference_path" not in group_columns:
            with self._conn:
                self._conn.execute(
                    "ALTER TABLE duplicate_review_groups ADD COLUMN suggested_reference_path TEXT"
                )
        if "scope" not in group_columns:
            with self._conn:
                self._conn.execute(
                    "ALTER TABLE duplicate_review_groups ADD COLUMN scope TEXT NOT NULL "
                    "DEFAULT 'match' CHECK (scope IN ('match', 'family'))"
                )
        if "superseded_by" not in group_columns:
            with self._conn:
                self._conn.execute(
                    "ALTER TABLE duplicate_review_groups ADD COLUMN superseded_by TEXT"
                )
        cache_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(duplicate_perceptual_hashes)")
        }
        if "algorithm" not in cache_columns:
            with self._conn:
                self._conn.execute(
                    "ALTER TABLE duplicate_perceptual_hashes "
                    "ADD COLUMN algorithm TEXT NOT NULL DEFAULT 'legacy'"
                )

    @staticmethod
    def _family_snapshot(
        groups: Sequence[SavedReviewGroup],
    ) -> tuple[MatchType, tuple[ReviewFile, ...], bool]:
        members: dict[str, ReviewFile] = {}
        for group in groups:
            if group.review.scope != "match" or group.review.match_type == "exact":
                raise ValueError(_("A duplicate family requires non-exact match groups"))
            for member in group.members:
                previous = members.get(member.path)
                if previous is not None and previous != member:
                    raise ValueError(_("Conflicting fingerprints for duplicate family member"))
                members[member.path] = member
        snapshot = tuple(sorted(members.values(), key=lambda member: member.path))
        match_type: MatchType = (
            "visual" if any(group.review.match_type == "visual" for group in groups) else "likely"
        )
        review_group_key(match_type, snapshot, scope="family")
        return match_type, snapshot, any(group.stale for group in groups)

    def get_or_create(
        self, match_type: MatchType, members: list[ReviewFile], reference: str,
        *, scope: ReviewScope = "match",
    ) -> ReviewGroup:
        key = review_group_key(match_type, members, scope=scope)
        if reference not in {member.path for member in members}:
            raise ValueError(_("Reference must be a member of the group"))
        with self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO duplicate_review_groups "
                "(group_key, match_type, reference_path, status, scope) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (key, match_type, reference, scope),
            )
            # Follow a better suggestion only while the user has neither pinned a
            # reference nor decided any file in the group.
            self._conn.execute(
                "UPDATE duplicate_review_groups SET "
                "reference_path = CASE WHEN status = 'pending' "
                "AND reference_path = suggested_reference_path "
                "AND NOT EXISTS (SELECT 1 FROM duplicate_review_members m "
                "WHERE m.group_key = duplicate_review_groups.group_key "
                "AND m.choice != 'undecided') "
                "THEN ? ELSE reference_path END, "
                "suggested_reference_path = ? "
                "WHERE group_key = ?",
                (reference, reference, key),
            )
            self._conn.executemany(
                "INSERT INTO duplicate_review_members "
                "(group_key, path, choice, content_sha256, sidecar_sha256) "
                "VALUES (?, ?, 'undecided', ?, ?) "
                "ON CONFLICT(group_key, path) DO UPDATE SET "
                "content_sha256 = excluded.content_sha256, "
                "sidecar_sha256 = excluded.sidecar_sha256",
                ((key, member.path, member.content_sha256, member.sidecar_sha256)
                 for member in members),
            )
        return self.get(key)

    def find_family_review(self, groups: Sequence[SavedReviewGroup]) -> SavedReviewGroup | None:
        match_type, members, stale = self._family_snapshot(groups)
        key = review_group_key(match_type, members, scope="family")
        if self._conn.execute(
            "SELECT 1 FROM duplicate_review_groups WHERE group_key = ? AND scope = 'family' "
            "AND superseded_by IS NULL",
            (key,),
        ).fetchone() is None:
            return None
        return SavedReviewGroup(self.get(key), members, stale=stale)

    def get_or_create_family_review(self, groups: Sequence[SavedReviewGroup]) -> SavedReviewGroup:
        match_type, members, stale = self._family_snapshot(groups)
        review = self.get_or_create(
            match_type, list(members), groups[0].review.reference, scope="family",
        )
        with self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO duplicate_family_sources(family_key, group_key) "
                "VALUES (?, ?)",
                ((review.key, group.review.key) for group in groups),
            )
        return SavedReviewGroup(review, members, stale=stale)

    def _supersede_family_sources(self, group: ReviewGroup) -> None:
        if group.scope == "family":
            self._conn.execute(
                "UPDATE duplicate_review_groups SET superseded_by = NULL WHERE group_key = ?",
                (group.key,),
            )
            self._conn.execute(
                "UPDATE duplicate_review_groups SET superseded_by = ? "
                "WHERE scope = 'match' AND group_key IN "
                "(SELECT group_key FROM duplicate_family_sources WHERE family_key = ?)",
                (group.key, group.key),
            )
            self._conn.execute(
                "UPDATE duplicate_review_groups SET superseded_by = ? "
                "WHERE scope = 'family' AND group_key != ? AND group_key IN ("
                "SELECT other.group_key FROM duplicate_review_members source "
                "JOIN duplicate_review_members other ON other.path = source.path "
                "WHERE source.group_key = ? AND source.content_sha256 IS NOT NULL "
                "AND other.content_sha256 IS NOT NULL)",
                (group.key, group.key, group.key),
            )

    def set_family_keeper(self, review_key: str, path: str) -> ReviewGroup:
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            group = self.get(review_key)
            if group.scope != "family":
                raise ValueError(_("Keeper action requires a duplicate family"))
            if path not in group.choices:
                raise KeyError(_("File is not in this duplicate group: {path}").format(path=path))
            self._conn.execute(
                "UPDATE duplicate_review_members SET choice = "
                "CASE WHEN path = ? THEN 'keep' ELSE 'bin' END WHERE group_key = ?",
                (path, review_key),
            )
            self._conn.execute(
                "UPDATE duplicate_review_groups SET reference_path = ?, status = 'reviewed' "
                "WHERE group_key = ?",
                (path, review_key),
            )
            self._supersede_family_sources(group)
        return self.get(review_key)

    def start_scan(self, scope_key: str) -> str:
        if not scope_key:
            raise ValueError(_("Scan scope must not be empty"))
        scan_id = uuid4().hex
        with self._conn:
            self._conn.execute(
                "INSERT INTO duplicate_scans(scan_id, scope_key, state) VALUES (?, ?, 'running')",
                (scan_id, scope_key),
            )
        return scan_id

    def save_scan_metadata(self, scan_id: str, metadata: dict[str, object]) -> None:
        serialized = json.dumps(metadata, sort_keys=True, allow_nan=False)
        with self._conn:
            self._conn.execute(
                "INSERT INTO duplicate_scan_metadata VALUES(?, ?) "
                "ON CONFLICT(scan_id) DO UPDATE SET metadata=excluded.metadata",
                (scan_id, serialized),
            )

    def scan_metadata(self, scan_id: str) -> dict[str, object] | None:
        row = self._conn.execute(
            "SELECT metadata FROM duplicate_scan_metadata WHERE scan_id=?", (scan_id,),
        ).fetchone()
        return json.loads(row[0]) if row is not None else None

    def save_visual_pair(
        self, scan_id: str, group_key: str, evidence: VisualPairEvidence,
    ) -> None:
        if (
            not 0 < evidence.first_image_id < evidence.second_image_id
            or not math.isfinite(evidence.distance) or not 0 <= evidence.distance <= 2
            or not evidence.first_view or not evidence.second_view or not evidence.profile
            or evidence.revision < 0
        ):
            raise ValueError(_("Invalid AI pair evidence"))
        with self._conn:
            self._conn.execute(
                "INSERT INTO duplicate_visual_pairs VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(scan_id, first_image_id, second_image_id) DO UPDATE SET "
                "distance=excluded.distance, first_view=excluded.first_view, "
                "second_view=excluded.second_view "
                "WHERE excluded.distance < duplicate_visual_pairs.distance",
                (scan_id, evidence.first_image_id, evidence.second_image_id, group_key,
                 evidence.distance, evidence.first_view, evidence.second_view,
                 evidence.profile, evidence.revision),
            )

    def save_cluster(
        self, scan_id: str, cluster_id: str, representative: str | None,
        group_keys: Sequence[str], paths: Sequence[str],
    ) -> None:
        if not paths or (representative is not None and representative not in paths):
            raise ValueError(_("Invalid duplicate cluster"))
        with self._conn:
            self._conn.execute(
                "INSERT INTO duplicate_clusters VALUES(?, ?, ?)",
                (scan_id, cluster_id, representative),
            )
            self._conn.executemany(
                "INSERT INTO duplicate_cluster_groups VALUES(?, ?, ?)",
                ((scan_id, cluster_id, key) for key in group_keys),
            )
            self._conn.executemany(
                "INSERT INTO duplicate_cluster_members VALUES(?, ?, ?, NULL, 'unknown')",
                ((scan_id, cluster_id, path) for path in paths),
            )

    def save_representative_audit(
        self, scan_id: str, cluster_id: str, audit: RepresentativeAudit,
    ) -> None:
        if audit.status not in ("pass", "fail", "unknown") or (
            audit.distance is None and audit.status != "unknown"
        ) or (
            audit.distance is not None and (
                not math.isfinite(audit.distance) or not 0 <= audit.distance <= 2
            )
        ):
            raise ValueError(_("Invalid representative audit"))
        with self._conn:
            updated = self._conn.execute(
                "UPDATE duplicate_cluster_members SET distance=?, status=? "
                "WHERE scan_id=? AND cluster_id=? AND path=?",
                (audit.distance, audit.status, scan_id, cluster_id, audit.path),
            )
            if updated.rowcount != 1:
                raise KeyError(_("Duplicate cluster member not found"))

    def cluster_summary(self, scan_id: str, cluster_id: str) -> ClusterSummary:
        row = self._conn.execute(
            "SELECT c.representative, SUM(m.status='fail'), SUM(m.status='unknown'), COUNT(*) "
            "FROM duplicate_clusters c JOIN duplicate_cluster_members m "
            "ON m.scan_id=c.scan_id AND m.cluster_id=c.cluster_id "
            "WHERE c.scan_id=? AND c.cluster_id=? GROUP BY c.representative",
            (scan_id, cluster_id),
        ).fetchone()
        if row is None:
            raise KeyError(_("Duplicate cluster not found"))
        return ClusterSummary(row[0], int(row[1]), int(row[2]), int(row[3]))

    def representative_audits(
        self, scan_id: str, cluster_id: str, paths: Sequence[str],
    ) -> list[RepresentativeAudit]:
        audits: list[RepresentativeAudit] = []
        for start in range(0, len(paths), 500):
            batch = paths[start:start + 500]
            placeholders = ",".join("?" for _path in batch)
            rows = self._conn.execute(
                "SELECT path, distance, status FROM duplicate_cluster_members "
                f"WHERE scan_id=? AND cluster_id=? AND path IN ({placeholders})",
                (scan_id, cluster_id, *batch),
            ).fetchall()
            audits.extend(RepresentativeAudit(*row) for row in rows)
        return sorted(audits, key=lambda audit: audit.path)

    def add_scan_group(self, scan_id: str, group_key: str) -> None:
        with self._conn:
            scan = self._conn.execute(
                "SELECT state FROM duplicate_scans WHERE scan_id = ?", (scan_id,)
            ).fetchone()
            if scan is None or scan[0] != "running":
                raise ValueError(_("Scan is not running"))
            self.get(group_key)
            self._conn.execute(
                "INSERT OR IGNORE INTO duplicate_scan_groups(scan_id, group_key, position) "
                "VALUES (?, ?, (SELECT COALESCE(MAX(position), -1) + 1 "
                "FROM duplicate_scan_groups WHERE scan_id = ?))",
                (scan_id, group_key, scan_id),
            )

    def finish_scan(self, scan_id: str, state: Literal["completed", "canceled", "failed"]) -> None:
        if state not in ("completed", "canceled", "failed"):
            raise ValueError(_("Invalid completed scan state"))
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE duplicate_scans SET state = ? WHERE scan_id = ? AND state = 'running'",
                (state, scan_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(_("Scan is not running"))

    def invalidate_scan(self, scan_id: str) -> None:
        with self._conn:
            cursor = self._conn.execute(
                "UPDATE duplicate_scans SET state = 'failed' WHERE scan_id = ?", (scan_id,)
            )
            if cursor.rowcount != 1:
                raise KeyError(_("Duplicate scan not found: {scan_id}").format(scan_id=scan_id))

    def scan_groups(self, scan_id: str) -> list[SavedReviewGroup]:
        if self._conn.execute(
            "SELECT 1 FROM duplicate_scans WHERE scan_id = ?", (scan_id,)
        ).fetchone() is None:
            raise KeyError(_("Duplicate scan not found: {scan_id}").format(scan_id=scan_id))
        rows = self._conn.execute(
            "SELECT group_key FROM duplicate_scan_groups WHERE scan_id = ? ORDER BY position",
            (scan_id,),
        ).fetchall()
        groups: list[SavedReviewGroup] = []
        evidence = {
            row[0]: VisualPairEvidence(*row[1:])
            for row in self._conn.execute(
                "SELECT group_key, first_image_id, second_image_id, distance, first_view, "
                "second_view, profile, revision FROM duplicate_visual_pairs "
                "WHERE scan_id=? AND group_key IN "
                "(SELECT group_key FROM duplicate_review_groups WHERE match_type!='exact')",
                (scan_id,),
            )
        }
        clusters = dict(self._conn.execute(
            "SELECT group_key, cluster_id FROM duplicate_cluster_groups WHERE scan_id=?",
            (scan_id,),
        ))
        for (group_key,) in rows:
            member_rows = self._conn.execute(
                "SELECT path, content_sha256, sidecar_sha256 FROM duplicate_review_members "
                "WHERE group_key = ? ORDER BY path",
                (group_key,),
            ).fetchall()
            if any(row[1] is None for row in member_rows):
                raise ValueError(_("Saved review group lacks fingerprints: {group_key}").format(group_key=group_key))
            members = tuple(ReviewFile(*row) for row in member_rows)
            groups.append(SavedReviewGroup(
                self.get(group_key), members, evidence=evidence.get(group_key),
                cluster_id=clusters.get(group_key),
            ))
        return groups

    def latest_scan(self, scope_key: str) -> tuple[str, str] | None:
        row = self._conn.execute(
            "SELECT scan_id, state FROM duplicate_scans WHERE scope_key = ? "
            "ORDER BY rowid DESC LIMIT 1", (scope_key,),
        ).fetchone()
        return (str(row[0]), str(row[1])) if row is not None else None

    def latest_saved_scan(self) -> SavedScan | None:
        row = self._conn.execute(
            "SELECT scan_id, scope_key, state FROM duplicate_scans "
            "ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        return SavedScan(*row) if row is not None else None

    def get_scan(self, scan_id: str) -> SavedScan:
        row = self._conn.execute(
            "SELECT scan_id, scope_key, state FROM duplicate_scans WHERE scan_id=?", (scan_id,),
        ).fetchone()
        if row is None:
            raise KeyError(_("Duplicate scan not found: {scan_id}").format(scan_id=scan_id))
        return SavedScan(*row)

    def get_perceptual_hash(
        self, path: str, content_sha256: str, algorithm: str,
    ) -> int | None:
        row = self._conn.execute(
            "SELECT hash_value FROM duplicate_perceptual_hashes "
            "WHERE path = ? AND content_sha256 = ? AND algorithm = ?",
            (path, content_sha256, algorithm),
        ).fetchone()
        if row is None:
            return None
        value = int(row[0], 16)
        if not 0 <= value < 2**63:
            raise ValueError(_("Invalid cached perceptual hash for {path}").format(path=path))
        return value

    def save_perceptual_hash(
        self, path: str, content_sha256: str, value: int, algorithm: str,
    ) -> None:
        if not _is_sha256(content_sha256) or not 0 <= value < 2**63 or not algorithm:
            raise ValueError(_("Invalid perceptual-hash cache entry"))
        with self._conn:
            self._conn.execute(
                "INSERT INTO duplicate_perceptual_hashes(path, content_sha256, hash_value, algorithm) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(path) DO UPDATE SET "
                "content_sha256 = excluded.content_sha256, hash_value = excluded.hash_value, "
                "algorithm = excluded.algorithm",
                (path, content_sha256, f"{value:016x}", algorithm),
            )

    def get(self, group_key: str) -> ReviewGroup:
        row = self._conn.execute(
            "SELECT group_key, match_type, reference_path, status, scope, superseded_by "
            "FROM duplicate_review_groups WHERE group_key = ?",
            (group_key,),
        ).fetchone()
        if row is None:
            raise KeyError(_("Duplicate review group not found: {group_key}").format(group_key=group_key))
        choices = {
            str(path): choice
            for path, choice in self._conn.execute(
                "SELECT path, choice FROM duplicate_review_members "
                "WHERE group_key = ? ORDER BY path",
                (group_key,),
            )
        }
        key, match_type, reference, status, scope, superseded_by = row
        return ReviewGroup(key, match_type, reference, status, choices, scope, superseded_by)

    def set_choice(self, group_key: str, path: str, choice: ReviewChoice) -> ReviewGroup:
        if choice not in ("undecided", "keep", "bin"):
            raise ValueError(_("Invalid review choice"))
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            group = self.get(group_key)
            if path not in group.choices:
                raise KeyError(_("File is not in this duplicate group: {path}").format(path=path))
            choices = dict(group.choices)
            choices[path] = choice
            if "undecided" not in choices.values() and "keep" not in choices.values():
                raise ValueError(_("At least one file must be kept"))
            status: ReviewStatus = "pending" if "undecided" in choices.values() else "reviewed"
            self._conn.execute(
                "UPDATE duplicate_review_members SET choice = ? WHERE group_key = ? AND path = ?",
                (choice, group_key, path),
            )
            self._conn.execute(
                "UPDATE duplicate_review_groups SET status = ? WHERE group_key = ?",
                (status, group_key),
            )
            self._supersede_family_sources(group)
        return self.get(group_key)

    def set_reference_choice(
        self, group_key: str, path: str, choice: ReviewChoice,
    ) -> ReviewGroup:
        """Set one choice while enforcing the current reference as kept."""
        if choice not in ("undecided", "keep", "bin"):
            raise ValueError(_("Invalid review choice"))
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            group = self.get(group_key)
            if path not in group.choices:
                raise KeyError(_("File is not in this duplicate group: {path}").format(path=path))
            if path == group.reference and choice != "keep":
                raise ValueError(_("Reference must be kept"))
            choices = self._reference_choices(group)
            choices[group.reference] = "keep"
            choices[path] = choice
            self._save_reference_choices(group, group.reference, choices)
        return self.get(group_key)

    def set_kept_reference(self, group_key: str, path: str) -> ReviewGroup:
        """Change the reference without making removal decisions."""
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            group = self.get(group_key)
            if path not in group.choices:
                raise KeyError(_("File is not in this duplicate group: {path}").format(path=path))
            choices = self._reference_choices(group)
            if group.status != "skipped" and group.superseded_by is None:
                choices[group.reference] = "keep"
            choices[path] = "keep"
            self._save_reference_choices(group, path, choices)
        return self.get(group_key)

    @staticmethod
    def _reference_choices(group: ReviewGroup) -> dict[str, ReviewChoice]:
        if group.status == "skipped" or group.superseded_by is not None:
            return dict.fromkeys(group.choices, "undecided")
        return dict(group.choices)

    def _save_reference_choices(
        self, group: ReviewGroup, reference: str, choices: dict[str, ReviewChoice],
    ) -> None:
        status: ReviewStatus
        if "undecided" in choices.values():
            status = "pending"
        elif group.status == "kept_all" and choices == group.choices:
            status = "kept_all"
        else:
            status = "reviewed"
        self._conn.executemany(
            "UPDATE duplicate_review_members SET choice = ? WHERE group_key = ? AND path = ?",
            ((choice, group.key, path) for path, choice in choices.items()),
        )
        self._conn.execute(
            "UPDATE duplicate_review_groups SET reference_path = ?, status = ? WHERE group_key = ?",
            (reference, status, group.key),
        )
        self._supersede_family_sources(group)

    def keep_all(self, group_key: str) -> ReviewGroup:
        with self._conn:
            group = self.get(group_key)
            self._conn.execute(
                "UPDATE duplicate_review_members SET choice = 'keep' WHERE group_key = ?",
                (group_key,),
            )
            self._conn.execute(
                "UPDATE duplicate_review_groups SET status = 'kept_all' WHERE group_key = ?",
                (group_key,),
            )
            self._supersede_family_sources(group)
        return self.get(group_key)

    def skip(self, group_key: str) -> ReviewGroup:
        with self._conn:
            group = self.get(group_key)
            self._conn.execute(
                "UPDATE duplicate_review_groups SET status = 'skipped' WHERE group_key = ?",
                (group_key,),
            )
            self._supersede_family_sources(group)
        return self.get(group_key)

    def reset(self, group_keys: Sequence[str]) -> list[ReviewGroup]:
        """Clear every decision of the given groups and restore the suggested reference."""
        with self._conn:
            for group_key in group_keys:
                group = self.get(group_key)
                self._conn.execute(
                    "UPDATE duplicate_review_members SET choice = 'undecided' WHERE group_key = ?",
                    (group_key,),
                )
                self._supersede_family_sources(group)
                self._conn.execute(
                    "UPDATE duplicate_review_groups SET status = 'pending', "
                    "reference_path = COALESCE(suggested_reference_path, reference_path) "
                    "WHERE group_key = ?",
                    (group_key,),
                )
        return [self.get(group_key) for group_key in group_keys]

    def pin_reference(self, group_key: str, path: str) -> ReviewGroup:
        with self._conn:
            group = self.get(group_key)
            if path not in group.choices:
                raise KeyError(_("File is not in this duplicate group: {path}").format(path=path))
            self._conn.execute(
                "UPDATE duplicate_review_groups SET reference_path = ? WHERE group_key = ?",
                (path, group_key),
            )
        return self.get(group_key)

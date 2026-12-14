"""Durable SQLite storage for accepted Reference Snapshots."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from typing import Callable, Iterator

from ...contracts.dto import (
    ReferenceSnapshotDTO,
    ReferenceSnapshotStateDTO,
    RootIdentityDTO,
    SnapshotAcceptanceResultDTO,
    SnapshotEntryDTO,
    SnapshotIdentityDTO,
    SnapshotMetadataDTO,
)
from ...contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    ValidationError,
)
from ...contracts.ports.psr import SnapshotManifestDigest
from ...contracts.results import SnapshotState
from .psr_validation import validate_snapshot

_SCHEMA_VERSION = 3
_CURRENT_MANIFEST_VERSION = 2
_SCHEMA_VERSION_KEY = "schema_version"

_MIGRATION_1_STATEMENTS = (
    """
    CREATE TABLE psr_snapshot (
        snapshot_id TEXT PRIMARY KEY,
        workspace_id TEXT NOT NULL,
        reference_id TEXT NOT NULL,
        sequence INTEGER NOT NULL CHECK (sequence >= 1),
        accepted_at TEXT NOT NULL,
        capture_id TEXT NOT NULL,
        workspace_revision_id TEXT NOT NULL,
        rules_revision_id TEXT NOT NULL DEFAULT '',
        root_id TEXT NOT NULL,
        root_path TEXT NOT NULL,
        normalization TEXT NOT NULL,
        capture_status TEXT NOT NULL,
        capture_availability TEXT NOT NULL,
        capture_secure INTEGER NOT NULL CHECK (capture_secure IN (0, 1)),
        capture_started_at TEXT NOT NULL DEFAULT '',
        capture_finished_at TEXT NOT NULL DEFAULT '',
        capture_errors TEXT NOT NULL DEFAULT '[]',
        capture_unstable TEXT NOT NULL DEFAULT '[]',
        capture_cancelled INTEGER NOT NULL CHECK (capture_cancelled IN (0, 1)),
        manifest_digest TEXT NOT NULL,
        entry_count INTEGER NOT NULL CHECK (entry_count >= 0),
        previous_snapshot_id TEXT,
        UNIQUE (workspace_id, reference_id, sequence)
    )
    """,
    """
    CREATE INDEX psr_snapshot_workspace_reference
        ON psr_snapshot (workspace_id, reference_id)
    """,
    """
    CREATE INDEX psr_snapshot_previous
        ON psr_snapshot (previous_snapshot_id)
    """,
    """
    CREATE TABLE psr_entry (
        snapshot_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('FILE', 'DIRECTORY', 'SYMLINK')),
        content_hash TEXT NOT NULL DEFAULT '',
        hash_algorithm TEXT NOT NULL DEFAULT '',
        link_target TEXT NOT NULL DEFAULT '',
        mode INTEGER NOT NULL CHECK (mode >= 0 AND mode <= 4095),
        size INTEGER NOT NULL CHECK (size >= 0),
        PRIMARY KEY (snapshot_id, relative_path),
        FOREIGN KEY (snapshot_id) REFERENCES psr_snapshot(snapshot_id)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE psr_active (
        workspace_id TEXT NOT NULL,
        reference_id TEXT NOT NULL,
        active_snapshot_id TEXT NOT NULL,
        previous_snapshot_id TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (workspace_id, reference_id),
        FOREIGN KEY (active_snapshot_id) REFERENCES psr_snapshot(snapshot_id)
            ON DELETE RESTRICT,
        FOREIGN KEY (previous_snapshot_id) REFERENCES psr_snapshot(snapshot_id)
            ON DELETE RESTRICT
    )
    """,
    """
    CREATE INDEX psr_active_active_snapshot
        ON psr_active (active_snapshot_id)
    """,
    """
    CREATE INDEX psr_active_previous_snapshot
        ON psr_active (previous_snapshot_id)
    """,
)

_MIGRATION_2_STATEMENTS = (
    "ALTER TABLE psr_snapshot ADD COLUMN root_device INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE psr_snapshot ADD COLUMN root_inode INTEGER NOT NULL DEFAULT 0",
)

_MIGRATION_3_STATEMENTS = (
    "ALTER TABLE psr_snapshot ADD COLUMN manifest_version INTEGER NOT NULL DEFAULT 1",
)

_REQUIRED_COLUMNS = {
    "psr_meta": frozenset(("key", "value")),
    "psr_snapshot": frozenset((
        "snapshot_id", "workspace_id", "reference_id", "sequence",
        "accepted_at", "capture_id", "workspace_revision_id",
        "rules_revision_id", "root_id", "root_path", "normalization",
        "capture_status", "capture_availability", "capture_secure",
        "capture_started_at", "capture_finished_at", "capture_errors",
        "capture_unstable", "capture_cancelled", "manifest_digest",
        "manifest_version", "entry_count", "previous_snapshot_id",
        "root_device", "root_inode",
    )),
    "psr_entry": frozenset((
        "snapshot_id", "relative_path", "kind", "content_hash",
        "hash_algorithm", "link_target", "mode", "size",
    )),
    "psr_active": frozenset((
        "workspace_id", "reference_id", "active_snapshot_id",
        "previous_snapshot_id", "updated_at",
    )),
}


class SqliteReferenceSnapshotStore:
    """SQLite implementation of ``ReferenceSnapshotRepository``.

    Every public operation opens and closes its own SQLite connection in the
    calling thread. The store never retains a business connection or shares one
    across threads.

    The repository needs the canonical manifest digest function from the
    application/composition boundary. Injecting it keeps Infrastructure free of
    domain imports while still using the exact domain digest implementation.
    """

    def __init__(
        self,
        database_path: str,
        digest_entries: SnapshotManifestDigest,
        *,
        timeout_seconds: float = 30.0,
        digest_versions: Mapping[int, SnapshotManifestDigest] | None = None,
        current_manifest_version: int = _CURRENT_MANIFEST_VERSION,
        connection_factory: Callable[[], sqlite3.Connection] | None = None,
    ) -> None:
        if not callable(digest_entries):
            raise ValueError("digest_entries must be callable")
        if int(current_manifest_version) < 1:
            raise ValueError("current_manifest_version must be positive")
        if not database_path or str(database_path) == ":memory:":
            raise ValueError(
                "PSR SQLite storage requires a file path; :memory: is not supported"
            )
        if connection_factory is not None and not callable(connection_factory):
            raise ValueError("connection_factory must be callable")
        self.database_path = str(database_path)
        parent = os.path.dirname(os.path.abspath(self.database_path))
        os.makedirs(parent, exist_ok=True)
        self._current_manifest_version = int(current_manifest_version)
        self._digest_versions = {
            int(version): digest
            for version, digest in (digest_versions or {}).items()
        }
        self._digest_versions[self._current_manifest_version] = digest_entries
        self._timeout_seconds = float(timeout_seconds)
        self._connection_factory = connection_factory
        self._closed_lock = threading.Lock()
        self._closed = False
        try:
            self._initialize_schema()
        except BaseException:
            with self._closed_lock:
                self._closed = True
            raise

    def __enter__(self) -> "SqliteReferenceSnapshotStore":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        with self._closed_lock:
            self._closed = True

    def _ensure_open(self) -> None:
        with self._closed_lock:
            if self._closed:
                raise RuntimeError("PSR store is closed")

    def _new_connection(self) -> sqlite3.Connection:
        if self._connection_factory is not None:
            connection = self._connection_factory()
        else:
            connection = sqlite3.connect(
                self.database_path,
                timeout=self._timeout_seconds,
                isolation_level=None,
            )
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute(
                f"PRAGMA busy_timeout={int(self._timeout_seconds * 1000)}"
            )
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA journal_mode=WAL")
        except BaseException:
            connection.close()
            raise
        return connection

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Admission and connection ownership form one atomic transition with
        # respect to close(). The lock is released before any SQLite operation.
        with self._closed_lock:
            if self._closed:
                raise RuntimeError("PSR store is closed")
            connection = self._new_connection()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize_schema(self) -> None:
        connection = self._new_connection()
        try:
            self._ensure_schema(connection)
        finally:
            connection.close()

    def get_state(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotStateDTO:
        self._ensure_open()
        with self._connect() as connection:
            with self._read_transaction(connection):
                return self._state(connection, str(workspace_id), str(reference_id))

    def get_active(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotDTO | None:
        return self.get_state(workspace_id, reference_id).active

    def get_previous(
        self, workspace_id: str, reference_id: str
    ) -> ReferenceSnapshotDTO | None:
        return self.get_state(workspace_id, reference_id).previous

    def accept(
        self,
        snapshot: ReferenceSnapshotDTO,
        expected_active_snapshot_id: str | None = None,
    ) -> SnapshotAcceptanceResultDTO:
        self._ensure_open()
        validate_snapshot(snapshot)
        entries = tuple(sorted(
            snapshot.entries, key=lambda entry: entry.relative_path
        ))
        computed_digest = self._compute_digest(
            entries, self._current_manifest_version
        )
        if computed_digest.lower() != snapshot.manifest_digest.lower():
            raise ValidationError(
                "snapshot manifest digest does not match its entries"
            )
        canonical = replace(
            snapshot,
            entries=entries,
            manifest_digest=computed_digest.lower(),
        )
        workspace_id = str(canonical.identity.workspace_id)
        reference_id = str(canonical.identity.reference_id)

        with self._connect() as connection:
            with self._write_transaction(connection):
                state = self._state(connection, workspace_id, reference_id)
                active = state.active
                active_id = (
                    active.identity.snapshot_id if active is not None else None
                )
                if expected_active_snapshot_id != active_id:
                    raise Conflict(
                        "active Reference Snapshot changed: expected "
                        f"{expected_active_snapshot_id!r}, found {active_id!r}"
                    )

                if (
                    active is not None
                    and active.manifest_digest.lower()
                    == canonical.manifest_digest.lower()
                ):
                    return SnapshotAcceptanceResultDTO(
                        snapshot=active,
                        accepted=False,
                        idempotent=True,
                    )

                if active is None:
                    if canonical.previous_snapshot_id:
                        raise ValidationError(
                            "first Accepted Snapshot cannot have a previous snapshot"
                        )
                    if canonical.identity.sequence != 1:
                        raise ValidationError(
                            "first Accepted Snapshot must have sequence 1"
                        )
                else:
                    if canonical.previous_snapshot_id != active_id:
                        raise ValidationError(
                            "new Accepted Snapshot must supersede the active snapshot"
                        )
                    if canonical.identity.sequence != active.identity.sequence + 1:
                        raise ValidationError(
                            "snapshot sequence must follow the active snapshot"
                        )

                self._insert_snapshot(connection, canonical)
                self._write_active(
                    connection,
                    workspace_id,
                    reference_id,
                    canonical.identity.snapshot_id,
                    active_id,
                )
                self._apply_retention(
                    connection,
                    workspace_id,
                    reference_id,
                    canonical.identity.snapshot_id,
                    active_id,
                )
                return SnapshotAcceptanceResultDTO(
                    snapshot=canonical,
                    accepted=True,
                    idempotent=False,
                )

    def _compute_digest(
        self, entries: tuple[SnapshotEntryDTO, ...], version: int
    ) -> str:
        digest_entries = self._digest_versions.get(int(version))
        if digest_entries is None:
            raise ValidationError(
                f"no digest function registered for manifest version {version}"
            )
        try:
            digest = digest_entries(entries)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValidationError(
                f"could not compute snapshot manifest digest: {exc}"
            ) from exc
        if not isinstance(digest, str) or not digest:
            raise ValidationError("manifest digest function returned no digest")
        return digest

    def _state(
        self,
        connection: sqlite3.Connection,
        workspace_id: str,
        reference_id: str,
    ) -> ReferenceSnapshotStateDTO:
        row = connection.execute(
            """
            SELECT active_snapshot_id, previous_snapshot_id
            FROM psr_active WHERE workspace_id = ? AND reference_id = ?
            """,
            (workspace_id, reference_id),
        ).fetchone()
        if row is None:
            orphan = connection.execute(
                """
                SELECT 1 FROM psr_snapshot
                WHERE workspace_id = ? AND reference_id = ? LIMIT 1
                """,
                (workspace_id, reference_id),
            ).fetchone()
            if orphan is not None:
                raise ConfigurationCorrupted(
                    "PSR contains snapshots without an active pointer"
                )
            return ReferenceSnapshotStateDTO(
                workspace_id=workspace_id,
                reference_id=reference_id,
                state=SnapshotState.NO_ACCEPTED_PSR,
            )

        active = self._load_snapshot(
            connection,
            str(row["active_snapshot_id"]),
            workspace_id,
            reference_id,
        )
        previous_id = str(row["previous_snapshot_id"] or "")
        previous = None
        if previous_id:
            previous = self._load_snapshot(
                connection, previous_id, workspace_id, reference_id
            )
        if (active.previous_snapshot_id or "") != previous_id:
            raise ConfigurationCorrupted(
                "active snapshot previous relation is inconsistent"
            )
        return ReferenceSnapshotStateDTO(
            workspace_id=workspace_id,
            reference_id=reference_id,
            state=SnapshotState.ACCEPTED,
            active=active,
            previous=previous,
        )

    def _load_snapshot(
        self,
        connection: sqlite3.Connection,
        snapshot_id: str,
        workspace_id: str,
        reference_id: str,
    ) -> ReferenceSnapshotDTO:
        row = connection.execute(
            """
            SELECT * FROM psr_snapshot
            WHERE snapshot_id = ? AND workspace_id = ? AND reference_id = ?
            """,
            (snapshot_id, workspace_id, reference_id),
        ).fetchone()
        if row is None:
            raise ConfigurationCorrupted(
                f"PSR snapshot not found or outside its logical identity: {snapshot_id}"
            )
        snapshot = self._snapshot_dto(connection, row)
        try:
            version = int(row["manifest_version"])
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                f"PSR snapshot manifest version is invalid: {snapshot_id}"
            ) from exc
        if version not in self._digest_versions:
            raise ConfigurationCorrupted(
                f"PSR snapshot manifest version is unsupported: {snapshot_id}"
            )
        try:
            computed_digest = self._compute_digest(snapshot.entries, version)
        except ValidationError as exc:
            raise ConfigurationCorrupted(
                f"stored PSR snapshot has an unreadable manifest: {snapshot_id}"
            ) from exc
        if computed_digest.lower() != snapshot.manifest_digest.lower():
            raise ConfigurationCorrupted(
                f"PSR snapshot digest mismatch: {snapshot_id}"
            )
        return snapshot

    def _snapshot_dto(
        self, connection: sqlite3.Connection, row: sqlite3.Row
    ) -> ReferenceSnapshotDTO:
        snapshot_id = str(row["snapshot_id"])
        entry_rows = connection.execute(
            """
            SELECT relative_path, kind, content_hash, hash_algorithm,
                   link_target, mode, size
            FROM psr_entry WHERE snapshot_id = ? ORDER BY relative_path
            """,
            (snapshot_id,),
        ).fetchall()
        try:
            entry_count = int(row["entry_count"])
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                f"PSR snapshot entry count is invalid: {snapshot_id}"
            ) from exc
        if entry_count != len(entry_rows):
            raise ConfigurationCorrupted(
                f"PSR snapshot entry count mismatch: {snapshot_id}"
            )

        entries = tuple(
            SnapshotEntryDTO(
                relative_path=str(entry["relative_path"]),
                kind=str(entry["kind"]),
                content_hash=str(entry["content_hash"]),
                hash_algorithm=str(entry["hash_algorithm"]),
                link_target=str(entry["link_target"]),
                mode=int(entry["mode"]),
                size=int(entry["size"]),
            )
            for entry in entry_rows
        )
        try:
            snapshot = ReferenceSnapshotDTO(
                identity=SnapshotIdentityDTO(
                    workspace_id=str(row["workspace_id"]),
                    reference_id=str(row["reference_id"]),
                    snapshot_id=str(row["snapshot_id"]),
                    sequence=int(row["sequence"]),
                ),
                metadata=SnapshotMetadataDTO(
                    accepted_at=str(row["accepted_at"]),
                    capture_id=str(row["capture_id"]),
                    workspace_revision_id=str(row["workspace_revision_id"]),
                    rules_revision_id=str(row["rules_revision_id"]),
                    root_identity=RootIdentityDTO(
                        root_id=str(row["root_id"]),
                        path=str(row["root_path"]),
                        normalization=str(row["normalization"]),
                        device=int(row["root_device"]),
                        inode=int(row["root_inode"]),
                    ),
                    capture_status=str(row["capture_status"]),
                    capture_availability=str(row["capture_availability"]),
                    capture_secure=self._bool_column(row, "capture_secure"),
                    capture_started_at=str(row["capture_started_at"]),
                    capture_finished_at=str(row["capture_finished_at"]),
                    capture_errors=self._json_tuple(row, "capture_errors"),
                    capture_unstable=self._json_tuple(row, "capture_unstable"),
                    capture_cancelled=self._bool_column(row, "capture_cancelled"),
                ),
                entries=entries,
                manifest_digest=str(row["manifest_digest"]),
                previous_snapshot_id=str(row["previous_snapshot_id"] or ""),
            )
            validate_snapshot(snapshot)
        except ValidationError as exc:
            raise ConfigurationCorrupted(
                f"stored PSR snapshot is invalid: {snapshot_id}"
            ) from exc
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                f"stored PSR snapshot is not readable: {snapshot_id}"
            ) from exc
        return snapshot

    def _insert_snapshot(
        self, connection: sqlite3.Connection, snapshot: ReferenceSnapshotDTO
    ) -> None:
        metadata = snapshot.metadata
        connection.execute(
            """
            INSERT INTO psr_snapshot(
                snapshot_id, workspace_id, reference_id, sequence,
                accepted_at, capture_id, workspace_revision_id,
                rules_revision_id, root_id, root_path, normalization,
                capture_status, capture_availability, capture_secure,
                capture_started_at, capture_finished_at, capture_errors,
                capture_unstable, capture_cancelled, manifest_digest,
                manifest_version, entry_count, previous_snapshot_id,
                root_device, root_inode
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.identity.snapshot_id,
                snapshot.identity.workspace_id,
                snapshot.identity.reference_id,
                snapshot.identity.sequence,
                metadata.accepted_at,
                metadata.capture_id,
                metadata.workspace_revision_id,
                metadata.rules_revision_id,
                metadata.root_identity.root_id,
                metadata.root_identity.path,
                metadata.root_identity.normalization,
                str(metadata.capture_status),
                str(metadata.capture_availability),
                1 if metadata.capture_secure else 0,
                metadata.capture_started_at,
                metadata.capture_finished_at,
                json.dumps(list(metadata.capture_errors), ensure_ascii=False),
                json.dumps(list(metadata.capture_unstable), ensure_ascii=False),
                1 if metadata.capture_cancelled else 0,
                snapshot.manifest_digest,
                self._current_manifest_version,
                len(snapshot.entries),
                snapshot.previous_snapshot_id or None,
                metadata.root_identity.device,
                metadata.root_identity.inode,
            ),
        )
        for entry in snapshot.entries:
            connection.execute(
                """
                INSERT INTO psr_entry(
                    snapshot_id, relative_path, kind, content_hash,
                    hash_algorithm, link_target, mode, size
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.identity.snapshot_id,
                    entry.relative_path,
                    entry.kind,
                    entry.content_hash,
                    entry.hash_algorithm,
                    entry.link_target,
                    entry.mode,
                    entry.size,
                ),
            )

    def _write_active(
        self,
        connection: sqlite3.Connection,
        workspace_id: str,
        reference_id: str,
        active_snapshot_id: str,
        previous_snapshot_id: str | None,
    ) -> None:
        connection.execute(
            """
            INSERT INTO psr_active(
                workspace_id, reference_id, active_snapshot_id,
                previous_snapshot_id, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(workspace_id, reference_id) DO UPDATE SET
                active_snapshot_id = excluded.active_snapshot_id,
                previous_snapshot_id = excluded.previous_snapshot_id,
                updated_at = excluded.updated_at
            """,
            (
                workspace_id,
                reference_id,
                active_snapshot_id,
                previous_snapshot_id,
                self._now(),
            ),
        )

    def _apply_retention(
        self,
        connection: sqlite3.Connection,
        workspace_id: str,
        reference_id: str,
        active_snapshot_id: str,
        previous_snapshot_id: str | None,
    ) -> None:
        keep = [active_snapshot_id]
        if previous_snapshot_id is not None:
            keep.append(previous_snapshot_id)
        placeholders = ", ".join("?" for _ in keep)
        connection.execute(
            f"""
            DELETE FROM psr_snapshot
            WHERE workspace_id = ? AND reference_id = ?
              AND snapshot_id NOT IN ({placeholders})
            """,
            (workspace_id, reference_id, *keep),
        )

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            tables = self._table_names(connection)
            if not tables:
                connection.execute(
                    "CREATE TABLE psr_meta ("
                    "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
                version = 0
            else:
                if "psr_meta" not in tables:
                    raise ConfigurationCorrupted(
                        "existing database is not a PSR store: psr_meta is missing"
                    )
                version = self._read_schema_version(connection)

            if version > _SCHEMA_VERSION:
                raise ConfigurationCorrupted(
                    f"unsupported PSR schema version: {version}; "
                    f"this build supports {_SCHEMA_VERSION}"
                )
            if version < 0:
                raise ConfigurationCorrupted(
                    f"invalid PSR schema version: {version}"
                )
            while version < _SCHEMA_VERSION:
                next_version = version + 1
                if next_version == 1:
                    self._migrate_to_1(connection)
                elif next_version == 2:
                    self._migrate_to_2(connection)
                elif next_version == 3:
                    self._migrate_to_3(connection)
                else:
                    raise ConfigurationCorrupted(
                        f"no PSR migration path to schema version {next_version}"
                    )
                version = next_version
            self._verify_schema(connection)
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    def _migrate_to_1(self, connection: sqlite3.Connection) -> None:
        try:
            for statement in _MIGRATION_1_STATEMENTS:
                connection.execute(statement)
            self._set_schema_version(connection, 1)
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                "PSR schema migration to version 1 failed"
            ) from exc

    def _migrate_to_2(self, connection: sqlite3.Connection) -> None:
        try:
            for statement in _MIGRATION_2_STATEMENTS:
                connection.execute(statement)
            self._set_schema_version(connection, 2)
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                "PSR schema migration to version 2 failed"
            ) from exc

    def _migrate_to_3(self, connection: sqlite3.Connection) -> None:
        try:
            for statement in _MIGRATION_3_STATEMENTS:
                connection.execute(statement)
            rows = connection.execute(
                "SELECT * FROM psr_snapshot"
            ).fetchall()
            for row in rows:
                snapshot = self._snapshot_dto(connection, row)
                legacy_digest = self._compute_digest(snapshot.entries, 1)
                if (
                    legacy_digest.lower()
                    != snapshot.manifest_digest.lower()
                ):
                    raise ConfigurationCorrupted(
                        "PSR snapshot digest mismatch before manifest "
                        f"migration: {snapshot.identity.snapshot_id}"
                    )
                current_digest = self._compute_digest(
                    snapshot.entries, self._current_manifest_version
                )
                connection.execute(
                    """
                    UPDATE psr_snapshot
                    SET manifest_digest = ?, manifest_version = ?
                    WHERE snapshot_id = ?
                    """,
                    (
                        current_digest.lower(),
                        self._current_manifest_version,
                        snapshot.identity.snapshot_id,
                    ),
                )
            self._set_schema_version(connection, 3)
        except ValidationError as exc:
            raise ConfigurationCorrupted(
                "PSR manifest migration could not validate a stored snapshot"
            ) from exc
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                "PSR schema migration to version 3 failed"
            ) from exc

    def _set_schema_version(
        self, connection: sqlite3.Connection, version: int
    ) -> None:
        connection.execute(
            """
            INSERT INTO psr_meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (_SCHEMA_VERSION_KEY, str(version)),
        )

    def _read_schema_version(self, connection: sqlite3.Connection) -> int:
        try:
            row = connection.execute(
                "SELECT value FROM psr_meta WHERE key = ?",
                (_SCHEMA_VERSION_KEY,),
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                "PSR schema metadata is not readable"
            ) from exc
        if row is None:
            raise ConfigurationCorrupted("PSR schema version is missing")
        try:
            return int(row["value"])
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted("PSR schema version is invalid") from exc

    def _verify_schema(self, connection: sqlite3.Connection) -> None:
        tables = self._table_names(connection)
        for table, required in _REQUIRED_COLUMNS.items():
            if table not in tables:
                raise ConfigurationCorrupted(
                    f"PSR schema is incomplete: missing table {table}"
                )
            columns = {
                str(row["name"])
                for row in connection.execute(
                    f'PRAGMA table_info("{table}")'
                ).fetchall()
            }
            missing = required - columns
            if missing:
                raise ConfigurationCorrupted(
                    f"PSR schema is incompatible: {table} missing "
                    + ", ".join(sorted(missing))
                )

    def _table_names(self, connection: sqlite3.Connection) -> set[str]:
        return {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }

    @contextmanager
    def _read_transaction(self, connection: sqlite3.Connection) -> Iterator[None]:
        connection.execute("BEGIN")
        try:
            yield
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @contextmanager
    def _write_transaction(self, connection: sqlite3.Connection) -> Iterator[None]:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @staticmethod
    def _bool_column(row: sqlite3.Row, name: str) -> bool:
        value = row[name]
        if value not in (0, 1):
            raise ConfigurationCorrupted(f"invalid boolean column: {name}")
        return bool(value)

    @staticmethod
    def _json_tuple(row: sqlite3.Row, name: str) -> tuple[str, ...]:
        try:
            value = json.loads(str(row[name]))
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(f"invalid JSON column: {name}") from exc
        if not isinstance(value, list) or any(
            not isinstance(item, str) for item in value
        ):
            raise ConfigurationCorrupted(f"invalid list column: {name}")
        return tuple(value)

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

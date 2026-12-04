"""Durable resource authority database (B2.1 schema v1).

This store is independent from the B1 journal. It records resource identity,
aliases, owners, acquisitions, leases, fencing sequences and an append-only
event history. It is the arbiter of resource authority; OS locks provide live
cooperative exclusion.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

from ..contracts.errors import (
    Blocked,
    Conflict,
    ConfigurationCorrupted,
    NotFound,
    Unavailable,
    ValidationError,
)
from .identity import CERTAIN, ResourceIdentity
from .lock import EXCLUSIVE, SHARED

SCHEMA_VERSION = 1
_BUSY_TIMEOUT_MS = 5000

_CREATION_STATES = (
    "RESERVED", "B_STARTED", "B_CREATED", "LINKED", "ABORTED", "AMBIGUOUS",
)
_ACQ_STATES = (
    "RESERVED", "ACTIVE", "RELEASING", "RELEASED", "RECOVERY_REQUIRED",
    "REVOKED",
)
_LEASE_STATES = (
    "RESERVED", "ACTIVE", "RELEASING", "RELEASED", "RECOVERY_REQUIRED",
    "REVOKED",
)
_ALIAS_STATES = ("ACTIVE", "SUPERSEDED", "STALE", "INVALIDATED")

_REQUIRED_TABLES = frozenset({
    "authority_meta", "resource", "resource_alias", "owner_instance",
    "acquisition", "lease", "fencing_sequence", "authority_event",
})


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


@contextmanager
def _init_lock(database_path: str) -> Iterator[None]:
    if database_path == ":memory:":
        yield
        return
    descriptor = os.open(database_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS authority_meta (
        meta_id INTEGER PRIMARY KEY CHECK (meta_id = 1),
        schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
        namespace_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS resource (
        resource_id TEXT PRIMARY KEY,
        identity_key TEXT NOT NULL,
        namespace_id TEXT NOT NULL,
        platform TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('FILE','SUBTREE','WORKSPACE')),
        volume_id TEXT,
        object_id TEXT,
        parent_object_id TEXT,
        normalized_name TEXT,
        canonical_path TEXT,
        identity_confidence TEXT NOT NULL
            CHECK (identity_confidence IN ('CERTAIN','DEGRADED','UNKNOWN')),
        retired_at TEXT,
        retire_reason TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS resource_identity_active
        ON resource(identity_key) WHERE retired_at IS NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS resource_object_active
        ON resource(platform, volume_id, object_id)
        WHERE object_id IS NOT NULL AND retired_at IS NULL
    """,
    """
    CREATE INDEX IF NOT EXISTS resource_absent_slot
        ON resource(platform, volume_id, parent_object_id, normalized_name)
        WHERE object_id IS NULL AND kind IN ('FILE','SUBTREE')
          AND retired_at IS NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS resource_alias (
        alias_id TEXT PRIMARY KEY,
        resource_id TEXT NOT NULL REFERENCES resource(resource_id),
        alias_type TEXT NOT NULL
            CHECK (alias_type IN ('CREATED','RENAMED','MOVED','PATH','TARGET')),
        alias_key TEXT NOT NULL,
        alias_state TEXT NOT NULL
            CHECK (alias_state IN ('ACTIVE','SUPERSEDED','STALE','INVALIDATED')),
        superseded_by_alias_id TEXT,
        valid_from TEXT NOT NULL,
        valid_until TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS resource_alias_target_active
        ON resource_alias(alias_key)
        WHERE alias_state = 'ACTIVE' AND valid_until IS NULL
          AND alias_type = 'TARGET'
    """,
    """
    CREATE INDEX IF NOT EXISTS resource_alias_resource
        ON resource_alias(resource_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS owner_instance (
        owner_id TEXT PRIMARY KEY,
        namespace_id TEXT NOT NULL,
        process_instance_id TEXT NOT NULL,
        host_id TEXT,
        process_id INTEGER,
        process_start_ref TEXT,
        started_at TEXT NOT NULL,
        last_seen_at TEXT,
        UNIQUE(namespace_id, process_instance_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS acquisition (
        acquisition_id TEXT PRIMARY KEY,
        namespace_id TEXT NOT NULL,
        owner_id TEXT NOT NULL REFERENCES owner_instance(owner_id),
        request_key TEXT NOT NULL,
        request_fingerprint TEXT NOT NULL,
        creation_state TEXT NOT NULL
            CHECK (creation_state IN
                ('RESERVED','B_STARTED','B_CREATED','LINKED','ABORTED','AMBIGUOUS')),
        execution_id TEXT,
        state TEXT NOT NULL
            CHECK (state IN
                ('RESERVED','ACTIVE','RELEASING','RELEASED','RECOVERY_REQUIRED','REVOKED')),
        effects_started INTEGER NOT NULL DEFAULT 0
            CHECK (effects_started IN (0,1)),
        effects_started_at TEXT,
        created_at TEXT NOT NULL,
        committed_at TEXT NOT NULL,
        linked_at TEXT,
        released_at TEXT,
        last_heartbeat_at TEXT,
        heartbeat_expires_at TEXT,
        recovery_reason TEXT
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS acquisition_request_key
        ON acquisition(request_key)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS acquisition_execution
        ON acquisition(execution_id) WHERE execution_id IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS lease (
        lease_id TEXT PRIMARY KEY,
        acquisition_id TEXT NOT NULL REFERENCES acquisition(acquisition_id),
        resource_id TEXT NOT NULL REFERENCES resource(resource_id),
        lease_mode TEXT NOT NULL CHECK (lease_mode IN ('SHARED','EXCLUSIVE')),
        lease_state TEXT NOT NULL
            CHECK (lease_state IN
                ('RESERVED','ACTIVE','RELEASING','RELEASED','RECOVERY_REQUIRED','REVOKED')),
        fencing_token INTEGER NOT NULL CHECK (fencing_token >= 1),
        acquired_at TEXT NOT NULL,
        renewed_at TEXT,
        expires_at TEXT,
        released_at TEXT,
        UNIQUE(acquisition_id, resource_id),
        UNIQUE(resource_id, fencing_token)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS lease_resource_state
        ON lease(resource_id, lease_state)
    """,
    """
    CREATE TABLE IF NOT EXISTS fencing_sequence (
        resource_id TEXT PRIMARY KEY REFERENCES resource(resource_id),
        current_value INTEGER NOT NULL CHECK (current_value >= 0),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS authority_event (
        event_id TEXT PRIMARY KEY,
        namespace_id TEXT NOT NULL,
        entity_type TEXT NOT NULL
            CHECK (entity_type IN
                ('RESOURCE','ALIAS','OWNER','ACQUISITION','LEASE')),
        entity_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        event_at TEXT NOT NULL,
        detail_json TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS authority_event_entity
        ON authority_event(entity_type, entity_id, event_at)
    """,
)


class AuthorityStore:
    """SQLite-backed authority store (schema v1)."""

    def __init__(self, database_path: str, *, namespace_id: str = "local") -> None:
        self.database_path = database_path or ":memory:"
        self.namespace_id = namespace_id
        if self.database_path != ":memory:":
            if os.path.lexists(self.database_path) and os.path.islink(
                self.database_path
            ):
                raise ConfigurationCorrupted(
                    "authority database path must not be a symbolic link"
                )
            if os.path.exists(self.database_path) and not os.path.isfile(
                self.database_path
            ):
                raise ConfigurationCorrupted(
                    "authority database path is not a regular file"
                )
            os.makedirs(
                os.path.dirname(os.path.abspath(self.database_path)),
                mode=0o700,
                exist_ok=True,
            )
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        self._closed = False
        self._integrity_state = "unknown"
        try:
            with _init_lock(self.database_path):
                self._connection = sqlite3.connect(
                    self.database_path,
                    timeout=_BUSY_TIMEOUT_MS / 1000.0,
                    check_same_thread=False,
                    isolation_level=None,
                )
                self._connection.row_factory = sqlite3.Row
                with self._lock:
                    self._configure(self._connection)
                    self._verify_integrity(self._connection)
                    self._ensure_schema(self._connection)
                    self._integrity_state = "ok"
        except sqlite3.DatabaseError as exc:
            self._close_connection()
            raise ConfigurationCorrupted(
                f"authority database is corrupt or unreadable: {exc}"
            ) from exc
        except BaseException:
            self._close_connection()
            raise

    @property
    def schema_version(self) -> int:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("authority store is closed")
            row = connection.execute(
                "SELECT schema_version FROM authority_meta WHERE meta_id = 1"
            ).fetchone()
            return int(row["schema_version"]) if row else 0

    @property
    def integrity_state(self) -> str:
        return self._integrity_state

    def verify_integrity(self) -> bool:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("authority store is closed")
            self._verify_integrity(connection)
            self._integrity_state = "ok"
            return True

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._close_connection()

    def _close_connection(self) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass

    @staticmethod
    def _configure(connection: sqlite3.Connection) -> None:
        connection.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA journal_mode=WAL")

    @staticmethod
    def _verify_integrity(connection: sqlite3.Connection) -> None:
        row = connection.execute("PRAGMA quick_check").fetchone()
        result = str(row[0]) if row is not None else ""
        if result.strip().lower() != "ok":
            raise ConfigurationCorrupted(
                "authority database integrity check failed: "
                + (result.strip() or "no result")
            )

    @staticmethod
    def _table_names(connection: sqlite3.Connection) -> set[str]:
        rows = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        return {str(row["name"]) for row in rows}

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self._table_names(connection)
            if "authority_meta" in existing:
                row = connection.execute(
                    "SELECT schema_version FROM authority_meta WHERE meta_id = 1"
                ).fetchone()
                if row is None:
                    raise ConfigurationCorrupted(
                        "authority database metadata is incomplete"
                    )
                version = int(row["schema_version"])
                if version != SCHEMA_VERSION:
                    raise ConfigurationCorrupted(
                        "authority schema version "
                        f"{version} is incompatible with this build "
                        f"(expected {SCHEMA_VERSION}); no automatic migration "
                        "is performed"
                    )
                missing = _REQUIRED_TABLES - existing
                if missing:
                    raise ConfigurationCorrupted(
                        "authority database is incomplete; missing tables: "
                        + ", ".join(sorted(missing))
                    )
            else:
                known = _REQUIRED_TABLES & existing
                if known:
                    raise ConfigurationCorrupted(
                        "database is not a valid Authority database; missing "
                        "authority metadata while containing: "
                        + ", ".join(sorted(known))
                    )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS journal_meta_guard "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            connection.execute("DROP TABLE IF EXISTS journal_meta_guard")
            for statement in _SCHEMA:
                connection.execute(statement)
            row = connection.execute(
                "SELECT schema_version FROM authority_meta WHERE meta_id = 1"
            ).fetchone()
            if row is None:
                now = _now()
                connection.execute(
                    "INSERT INTO authority_meta "
                    "(meta_id, schema_version, namespace_id, created_at, updated_at) "
                    "VALUES (1, ?, ?, ?, ?)",
                    (SCHEMA_VERSION, self.namespace_id, now, now),
                )
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("authority store is closed")
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def _read(self) -> sqlite3.Connection:
        connection = self._connection
        if connection is None:
            raise RuntimeError("authority store is closed")
        return connection

    # -- owners ---------------------------------------------------------
    def register_owner(
        self, process_instance_id: str, *, process_id: int | None = None,
        host_id: str | None = None, process_start_ref: str | None = None,
    ) -> str:
        if not process_instance_id:
            raise ValidationError("process_instance_id is required")
        now = _now()
        with self._write() as connection:
            row = connection.execute(
                "SELECT owner_id FROM owner_instance "
                "WHERE namespace_id = ? AND process_instance_id = ?",
                (self.namespace_id, process_instance_id),
            ).fetchone()
            if row is not None:
                connection.execute(
                    "UPDATE owner_instance SET last_seen_at = ? WHERE owner_id = ?",
                    (now, row["owner_id"]),
                )
                return str(row["owner_id"])
            owner_id = _id("owner")
            connection.execute(
                "INSERT INTO owner_instance (owner_id, namespace_id, "
                "process_instance_id, host_id, process_id, process_start_ref, "
                "started_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (owner_id, self.namespace_id, process_instance_id, host_id,
                 process_id, process_start_ref, now, now),
            )
            return owner_id

    # -- resources ------------------------------------------------------
    def _event(self, connection: sqlite3.Connection, entity_type: str,
               entity_id: str, event_type: str, detail: dict | None = None,
               *, entity_kind: str | None = None) -> None:
        kind = entity_kind or entity_type
        connection.execute(
            "INSERT INTO authority_event (event_id, namespace_id, entity_type, "
            "entity_id, event_type, event_at, detail_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_id("event"), self.namespace_id,
             entity_type if entity_type in
             ("RESOURCE", "ALIAS", "OWNER", "ACQUISITION", "LEASE") else kind,
             entity_id, event_type, _now(),
             json.dumps(detail, sort_keys=True) if detail is not None else None),
        )

    @staticmethod
    def _row_to_resource(row: sqlite3.Row) -> dict:
        return {key: row[key] for key in row.keys()}

    def get_resource(self, resource_id: str) -> dict:
        with self._lock:
            row = self._read().execute(
                "SELECT * FROM resource WHERE resource_id = ?", (resource_id,)
            ).fetchone()
        if row is None:
            raise NotFound(f"resource not found: {resource_id}")
        return self._row_to_resource(row)

    def find_by_anchor(self, anchor_key_value: str) -> dict | None:
        with self._lock:
            connection = self._read()
            alias = connection.execute(
                "SELECT resource_id FROM resource_alias "
                "WHERE alias_type = 'TARGET' AND alias_key = ? "
                "AND alias_state = 'ACTIVE' AND valid_until IS NULL",
                (anchor_key_value,),
            ).fetchone()
            if alias is None:
                return None
            row = connection.execute(
                "SELECT * FROM resource WHERE resource_id = ? AND retired_at IS NULL",
                (alias["resource_id"],),
            ).fetchone()
        return self._row_to_resource(row) if row is not None else None

    def find_by_object(self, object_key_value: str) -> dict | None:
        with self._lock:
            row = self._read().execute(
                "SELECT * FROM resource WHERE identity_key = ? "
                "AND retired_at IS NULL",
                (object_key_value,),
            ).fetchone()
        return self._row_to_resource(row) if row is not None else None

    def _insert_resource(self, connection: sqlite3.Connection,
                         ident: "ResourceIdentity",
                         *, object_id: str | None) -> str:
        now = _now()
        resource_id = _id("resource")
        connection.execute(
            "INSERT INTO resource (resource_id, identity_key, namespace_id, "
            "platform, kind, volume_id, object_id, parent_object_id, "
            "normalized_name, canonical_path, identity_confidence, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (resource_id, ident.identity_key if object_id else ident.anchor_key,
             self.namespace_id, ident.platform, ident.kind, ident.volume_id,
             object_id, ident.parent_object_id, ident.normalized_name,
             ident.canonical_path, ident.identity_confidence, now, now),
        )
        connection.execute(
            "INSERT INTO resource_alias (alias_id, resource_id, alias_type, "
            "alias_key, alias_state, superseded_by_alias_id, valid_from, "
            "valid_until, created_at) VALUES (?, ?, 'TARGET', ?, 'ACTIVE', "
            "NULL, ?, NULL, ?)",
            (_id("alias"), resource_id, ident.anchor_key, now, now),
        )
        connection.execute(
            "INSERT INTO fencing_sequence (resource_id, current_value, updated_at) "
            "VALUES (?, 0, ?)",
            (resource_id, now),
        )
        self._event(connection, "RESOURCE", resource_id, "CREATED", {
            "anchor_key": ident.anchor_key,
            "object_key": ident.object_key,
            "canonical_path": ident.canonical_path,
        })
        return resource_id

    def resolve_resource(self, ident: "ResourceIdentity") -> dict:
        """Anchor-first resolution; creates/binds resources transactionally."""
        if ident.identity_confidence != CERTAIN:
            raise Blocked("resource identity is not certain")
        with self._write() as connection:
            by_anchor = connection.execute(
                "SELECT * FROM resource WHERE resource_id = ("
                "SELECT resource_id FROM resource_alias WHERE alias_type = 'TARGET' "
                "AND alias_key = ? AND alias_state = 'ACTIVE' "
                "AND valid_until IS NULL) AND retired_at IS NULL",
                (ident.anchor_key,),
            ).fetchone()
            if by_anchor is not None:
                resource = self._row_to_resource(by_anchor)
                if resource["object_id"] is None and ident.object_key is not None:
                    return self._bind_object(connection, resource, ident)
                if resource["object_id"] is None and ident.object_key is None:
                    return resource
                if (resource["object_id"] is not None
                        and ident.object_key is not None
                        and resource["identity_key"] == ident.object_key):
                    return resource
                raise Conflict("path alias does not match the current object")
            if ident.object_key is not None:
                existing = connection.execute(
                    "SELECT * FROM resource WHERE identity_key = ? "
                    "AND retired_at IS NULL",
                    (ident.object_key,),
                ).fetchone()
                if existing is not None:
                    resource = self._row_to_resource(existing)
                    now = _now()
                    connection.execute(
                        "INSERT INTO resource_alias (alias_id, resource_id, "
                        "alias_type, alias_key, alias_state, superseded_by_alias_id, "
                        "valid_from, valid_until, created_at) "
                        "VALUES (?, ?, 'TARGET', ?, 'ACTIVE', NULL, ?, NULL, ?)",
                        (_id("alias"), resource["resource_id"], ident.anchor_key,
                         now, now),
                    )
                    return resource
                return self._row_to_resource_by_id(
                    connection, self._insert_resource(
                        connection, ident, object_id=ident.object_id
                    )
                )
            return self._row_to_resource_by_id(
                connection, self._insert_resource(
                    connection, ident, object_id=None
                )
            )

    def _row_to_resource_by_id(self, connection: sqlite3.Connection,
                               resource_id: str) -> dict:
        row = connection.execute(
            "SELECT * FROM resource WHERE resource_id = ?", (resource_id,)
        ).fetchone()
        return self._row_to_resource(row)

    def _bind_object(self, connection: sqlite3.Connection, resource: dict,
                     ident: "ResourceIdentity") -> dict:
        if ident.object_key is None:
            return resource
        clash = connection.execute(
            "SELECT resource_id FROM resource WHERE identity_key = ? "
            "AND retired_at IS NULL AND resource_id <> ?",
            (ident.object_key, resource["resource_id"]),
        ).fetchone()
        if clash is not None:
            raise Conflict("object identity is already claimed by another resource")
        now = _now()
        connection.execute(
            "UPDATE resource SET identity_key = ?, object_id = ?, volume_id = ?, "
            "parent_object_id = ?, normalized_name = ?, canonical_path = ?, "
            "identity_confidence = ?, updated_at = ? WHERE resource_id = ?",
            (ident.object_key, ident.object_id, ident.volume_id,
             ident.parent_object_id, ident.normalized_name, ident.canonical_path,
             ident.identity_confidence, now, resource["resource_id"]),
        )
        self._event(connection, "RESOURCE", resource["resource_id"], "BOUND", {
            "object_key": ident.object_key,
        })
        return self.get_resource_locked(connection, resource["resource_id"])

    def get_resource_locked(self, connection: sqlite3.Connection,
                            resource_id: str) -> dict:
        row = connection.execute(
            "SELECT * FROM resource WHERE resource_id = ?", (resource_id,)
        ).fetchone()
        if row is None:
            raise NotFound(f"resource not found: {resource_id}")
        return self._row_to_resource(row)

    def retire_resource(self, resource_id: str, reason: str) -> None:
        with self._write() as connection:
            resource = self.get_resource_locked(connection, resource_id)
            if resource["retired_at"] is not None:
                return
            now = _now()
            active = connection.execute(
                "SELECT COUNT(1) AS count FROM lease WHERE resource_id = ? "
                "AND lease_state IN ('RESERVED','ACTIVE','RECOVERY_REQUIRED')",
                (resource_id,),
            ).fetchone()
            if active["count"]:
                raise Conflict("resource still has active leases")
            connection.execute(
                "UPDATE resource SET retired_at = ?, retire_reason = ?, "
                "identity_key = ?, object_id = NULL, updated_at = ? "
                "WHERE resource_id = ?",
                (now, reason, f"retired:{resource_id}", now, resource_id),
            )
            connection.execute(
                "UPDATE resource_alias SET alias_state = 'INVALIDATED', "
                "valid_until = ? WHERE resource_id = ? AND alias_state = 'ACTIVE'",
                (now, resource_id),
            )
            self._event(connection, "RESOURCE", resource_id, "RETIRED", {
                "reason": reason,
            })

    def rotate_object(
        self, resource_id: str, ident: "ResourceIdentity",
        acquisition_id: str,
    ) -> dict:
        """Replace the object of a slot, rotating generation and fencing token."""
        if ident.object_key is None:
            raise ValidationError("replacement requires an existing object")
        now = _now()
        with self._write() as connection:
            resource = self.get_resource_locked(connection, resource_id)
            if resource["retired_at"] is not None:
                raise Conflict("resource is retired")
            clash = connection.execute(
                "SELECT resource_id FROM resource WHERE identity_key = ? "
                "AND retired_at IS NULL AND resource_id <> ?",
                (ident.object_key, resource_id),
            ).fetchone()
            if clash is not None:
                raise Conflict("object identity is already claimed")
            sequence = connection.execute(
                "SELECT current_value FROM fencing_sequence WHERE resource_id = ?",
                (resource_id,),
            ).fetchone()
            if sequence is None:
                raise NotFound("fencing sequence missing")
            old_token = connection.execute(
                "SELECT fencing_token FROM lease WHERE acquisition_id = ? "
                "AND resource_id = ?",
                (acquisition_id, resource_id),
            ).fetchone()
            new_token = int(sequence["current_value"]) + 1
            connection.execute(
                "UPDATE fencing_sequence SET current_value = ?, updated_at = ? "
                "WHERE resource_id = ?",
                (new_token, now, resource_id),
            )
            connection.execute(
                "UPDATE resource SET identity_key = ?, object_id = ?, volume_id = ?, "
                "parent_object_id = ?, normalized_name = ?, canonical_path = ?, "
                "identity_confidence = ?, updated_at = ? WHERE resource_id = ?",
                (ident.object_key, ident.object_id, ident.volume_id,
                 ident.parent_object_id, ident.normalized_name,
                 ident.canonical_path, ident.identity_confidence, now,
                 resource_id),
            )
            connection.execute(
                "UPDATE lease SET fencing_token = ?, renewed_at = ? "
                "WHERE acquisition_id = ? AND resource_id = ?",
                (new_token, now, acquisition_id, resource_id),
            )
            self._event(connection, "RESOURCE", resource_id, "REPLACED", {
                "acquisition_id": acquisition_id,
                "old_object_key": resource["identity_key"],
                "old_object_id": resource["object_id"],
                "old_fencing_token": (
                    int(old_token["fencing_token"]) if old_token is not None else None
                ),
                "new_object_key": ident.object_key,
                "new_object_id": ident.object_id,
                "new_fencing_token": new_token,
            })
            return self.get_resource_locked(connection, resource_id)

    # -- acquisitions ---------------------------------------------------
    def get_acquisition(self, acquisition_id: str) -> dict:
        with self._lock:
            row = self._read().execute(
                "SELECT * FROM acquisition WHERE acquisition_id = ?",
                (acquisition_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"acquisition not found: {acquisition_id}")
        return {key: row[key] for key in row.keys()}

    def list_acquisitions(self) -> tuple[dict, ...]:
        with self._lock:
            rows = self._read().execute(
                "SELECT * FROM acquisition ORDER BY created_at, acquisition_id"
            ).fetchall()
        return tuple(self._row_to_resource(row) for row in rows)

    def get_owner(self, owner_id: str) -> dict | None:
        with self._lock:
            row = self._read().execute(
                "SELECT * FROM owner_instance WHERE owner_id = ?",
                (owner_id,),
            ).fetchone()
        return self._row_to_resource(row) if row is not None else None

    def find_by_request_key(self, request_key: str) -> dict | None:
        with self._lock:
            row = self._read().execute(
                "SELECT * FROM acquisition WHERE request_key = ?",
                (request_key,),
            ).fetchone()
        return {key: row[key] for key in row.keys()} if row is not None else None

    @staticmethod
    def _nlink(path: str | None) -> int | None:
        if not path:
            return None
        try:
            return int(os.stat(path).st_nlink)
        except OSError:
            return None

    @staticmethod
    def _under(path: str | None, root: str | None) -> bool:
        if not path or not root:
            return False
        candidate = os.path.normcase(os.path.abspath(path))
        ancestor = os.path.normcase(os.path.abspath(root))
        return candidate == ancestor or candidate.startswith(
            ancestor.rstrip(os.sep) + os.sep
        )

    def _scopes_conflict(self, connection: sqlite3.Connection, ident: dict,
                         mode: str) -> list[dict]:
        """Fail-closed conflict detection including hardlink/subtree ambiguity.

        Path-prefix containment is only conclusive for single-link objects. When
        an object has (or may have) multiple hard links and a SUBTREE lease is
        involved, containment cannot be proven from one canonical path, so the
        acquisition is rejected (fail-closed) rather than tracked heuristically.
        """
        rows = connection.execute(
            "SELECT l.*, r.kind AS r_kind, r.canonical_path AS r_path, "
            "r.volume_id AS r_volume, r.identity_key AS r_identity, "
            "r.object_id AS r_object_id "
            "FROM lease l JOIN resource r ON r.resource_id = l.resource_id "
            "WHERE l.lease_state IN ('RESERVED','ACTIVE','RECOVERY_REQUIRED') "
            "AND r.retired_at IS NULL"
        ).fetchall()
        conflicts: list[dict] = []
        candidate_path = ident.get("canonical_path")
        candidate_kind = ident.get("kind")
        candidate_volume = ident.get("volume_id")
        candidate_object = ident.get("object_id") is not None
        candidate_nlink = self._nlink(candidate_path) if candidate_object else None

        def compatible(existing_mode: str) -> bool:
            return mode == SHARED and existing_mode == SHARED

        for row in rows:
            existing_mode = row["lease_mode"]
            if row["resource_id"] == ident["resource_id"]:
                if not compatible(existing_mode):
                    conflicts.append(dict(row))
                continue
            # Exact physical object equality (hardlinks resolve to one resource).
            if (candidate_object
                    and f"object:{ident['platform']}:{ident['volume_id']}:"
                        f"{ident['object_id']}:{ident['kind']}" == row["r_identity"]):
                if not compatible(existing_mode):
                    conflicts.append(dict(row))
                continue
            existing_kind = row["r_kind"]
            existing_path = row["r_path"] or ""
            same_volume = str(candidate_volume) == str(row["r_volume"])
            if existing_kind == "SUBTREE" and candidate_kind != "SUBTREE":
                if compatible(existing_mode):
                    continue
                if self._under(candidate_path, existing_path):
                    conflicts.append(dict(row))
                    continue
                # Candidate not under the subtree by path. If it is a
                # multi-link object (or its metadata is unavailable) it may be
                # linked inside the subtree: reject.
                if candidate_object and same_volume and (
                    candidate_nlink is None or candidate_nlink > 1
                ):
                    conflicts.append(dict(row))
                continue
            if existing_kind == "SUBTREE" and candidate_kind == "SUBTREE":
                if compatible(existing_mode):
                    continue
                if self._under(candidate_path, existing_path) or self._under(
                    existing_path, candidate_path
                ):
                    conflicts.append(dict(row))
                    continue
                if same_volume:
                    # A hardlink could connect disjoint subtrees on one volume;
                    # exclusivity cannot be proven without link tracking.
                    conflicts.append(dict(row))
                continue
            if candidate_kind == "SUBTREE" and existing_kind != "SUBTREE":
                if compatible(existing_mode):
                    continue
                if self._under(existing_path, candidate_path):
                    conflicts.append(dict(row))
                    continue
                existing_object = row["r_object_id"] is not None
                existing_nlink = (
                    self._nlink(existing_path) if existing_object else None
                )
                if existing_object and same_volume and (
                    existing_nlink is None or existing_nlink > 1
                ):
                    conflicts.append(dict(row))
                continue
        return conflicts

    def create_acquisition(
        self,
        *,
        owner_id: str,
        request_key: str,
        request_fingerprint: str,
        scopes: list[tuple[dict, str]],
    ) -> dict:
        """Atomically create RESERVED acquisition + leases + fencing tokens."""
        if not scopes:
            raise ValidationError("acquisition requires at least one scope")
        now = _now()
        with self._write() as connection:
            existing = connection.execute(
                "SELECT * FROM acquisition WHERE request_key = ?",
                (request_key,),
            ).fetchone()
            if existing is not None:
                if existing["request_fingerprint"] != request_fingerprint:
                    raise Conflict("request_key reused with different content")
                return {key: existing[key] for key in existing.keys()}
            for ident, mode in scopes:
                conflicts = self._scopes_conflict(connection, ident, mode)
                if conflicts:
                    raise Conflict(
                        "resource is already leased incompatibly: "
                        f"{conflicts[0]['resource_id']}"
                    )
            acquisition_id = _id("acquisition")
            connection.execute(
                "INSERT INTO acquisition (acquisition_id, namespace_id, owner_id, "
                "request_key, request_fingerprint, creation_state, execution_id, "
                "state, effects_started, created_at, committed_at) "
                "VALUES (?, ?, ?, ?, ?, 'RESERVED', NULL, 'RESERVED', 0, ?, ?)",
                (acquisition_id, self.namespace_id, owner_id, request_key,
                 request_fingerprint, now, now),
            )
            for ident, mode in scopes:
                sequence = connection.execute(
                    "SELECT current_value FROM fencing_sequence WHERE resource_id = ?",
                    (ident["resource_id"],),
                ).fetchone()
                if sequence is None:
                    raise NotFound(
                        f"fencing sequence missing: {ident['resource_id']}"
                    )
                token = int(sequence["current_value"]) + 1
                connection.execute(
                    "UPDATE fencing_sequence SET current_value = ?, updated_at = ? "
                    "WHERE resource_id = ?",
                    (token, now, ident["resource_id"]),
                )
                connection.execute(
                    "INSERT INTO lease (lease_id, acquisition_id, resource_id, "
                    "lease_mode, lease_state, fencing_token, acquired_at) "
                    "VALUES (?, ?, ?, ?, 'RESERVED', ?, ?)",
                    (_id("lease"), acquisition_id, ident["resource_id"], mode,
                     token, now),
                )
            self._event(connection, "ACQUISITION", acquisition_id, "RESERVED", {
                "request_key": request_key,
                "scopes": [
                    {"resource_id": ident["resource_id"], "mode": mode}
                    for ident, mode in scopes
                ],
            })
            return self.get_acquisition_locked(connection, acquisition_id)

    def get_acquisition_locked(self, connection: sqlite3.Connection,
                               acquisition_id: str) -> dict:
        row = connection.execute(
            "SELECT * FROM acquisition WHERE acquisition_id = ?",
            (acquisition_id,),
        ).fetchone()
        if row is None:
            raise NotFound(f"acquisition not found: {acquisition_id}")
        return {key: row[key] for key in row.keys()}

    def leases_for(self, acquisition_id: str) -> tuple[dict, ...]:
        with self._lock:
            rows = self._read().execute(
                "SELECT * FROM lease WHERE acquisition_id = ? "
                "ORDER BY resource_id",
                (acquisition_id,),
            ).fetchall()
        return tuple({key: row[key] for key in row.keys()} for row in rows)

    def lease_for(self, acquisition_id: str, resource_id: str) -> dict:
        with self._lock:
            row = self._read().execute(
                "SELECT * FROM lease WHERE acquisition_id = ? AND resource_id = ?",
                (acquisition_id, resource_id),
            ).fetchone()
        if row is None:
            raise NotFound("lease not found for resource")
        return {key: row[key] for key in row.keys()}

    def set_creation_state(self, acquisition_id: str, state: str) -> None:
        if state not in _CREATION_STATES:
            raise ValidationError(f"invalid creation state: {state}")
        with self._write() as connection:
            acquisition = self.get_acquisition_locked(connection, acquisition_id)
            current = acquisition["creation_state"]
            allowed = {
                "RESERVED": {"B_STARTED", "ABORTED"},
                "B_STARTED": {"B_CREATED", "AMBIGUOUS"},
                "B_CREATED": {"LINKED"},
                "LINKED": set(),
                "ABORTED": set(),
                "AMBIGUOUS": set(),
            }[current]
            if state not in allowed:
                raise Conflict(
                    f"invalid creation transition {current} -> {state}"
                )
            now = _now()
            connection.execute(
                "UPDATE acquisition SET creation_state = ? WHERE acquisition_id = ?",
                (state, acquisition_id),
            )
            self._event(connection, "ACQUISITION", acquisition_id, state)

    def link_execution(self, acquisition_id: str, execution_id: str) -> None:
        if not execution_id:
            raise ValidationError("execution_id is required")
        with self._write() as connection:
            acquisition = self.get_acquisition_locked(connection, acquisition_id)
            if acquisition["state"] in (
                "RECOVERY_REQUIRED", "RELEASED", "REVOKED",
            ):
                raise Blocked(
                    "acquisition cannot be linked from its current state"
                )
            if acquisition["creation_state"] not in ("B_CREATED", "LINKED"):
                raise Conflict("execution can only be linked after B_CREATED")
            if acquisition["creation_state"] == "LINKED":
                if acquisition["execution_id"] != execution_id:
                    raise Conflict("acquisition already linked to another execution")
                return
            clash = connection.execute(
                "SELECT acquisition_id FROM acquisition WHERE execution_id = ? "
                "AND acquisition_id <> ?",
                (execution_id, acquisition_id),
            ).fetchone()
            if clash is not None:
                raise Conflict("execution_id is already linked to another acquisition")
            now = _now()
            connection.execute(
                "UPDATE acquisition SET execution_id = ?, creation_state = 'LINKED', "
                "state = 'ACTIVE', linked_at = ? WHERE acquisition_id = ?",
                (execution_id, now, acquisition_id),
            )
            connection.execute(
                "UPDATE lease SET lease_state = 'ACTIVE' "
                "WHERE acquisition_id = ? AND lease_state = 'RESERVED'",
                (acquisition_id,),
            )
            self._event(connection, "ACQUISITION", acquisition_id, "LINKED", {
                "execution_id": execution_id,
            })

    def mark_effects_started(self, acquisition_id: str) -> None:
        with self._write() as connection:
            acquisition = self.get_acquisition_locked(connection, acquisition_id)
            if acquisition["state"] != "ACTIVE":
                raise Blocked("effects require an ACTIVE acquisition")
            if acquisition["effects_started"]:
                return
            now = _now()
            connection.execute(
                "UPDATE acquisition SET effects_started = 1, effects_started_at = ? "
                "WHERE acquisition_id = ?",
                (now, acquisition_id),
            )

    def validate(
        self, *, acquisition_id: str, resource_id: str, mode: str,
        fencing_token: int, execution_id: str,
    ) -> dict:
        with self._lock:
            connection = self._read()
            acquisition = connection.execute(
                "SELECT * FROM acquisition WHERE acquisition_id = ?",
                (acquisition_id,),
            ).fetchone()
            if acquisition is None:
                raise Blocked("acquisition is unknown")
            if acquisition["state"] != "ACTIVE":
                raise Blocked("acquisition is not ACTIVE")
            if not acquisition["execution_id"] or acquisition["execution_id"] != execution_id:
                raise Blocked("execution link is not current")
            lease = connection.execute(
                "SELECT * FROM lease WHERE acquisition_id = ? AND resource_id = ?",
                (acquisition_id, resource_id),
            ).fetchone()
            if lease is None or lease["lease_state"] != "ACTIVE":
                raise Blocked("lease is not ACTIVE for the resource")
            if int(lease["fencing_token"]) != int(fencing_token):
                raise Blocked("fencing token does not match the lease")
            if mode == EXCLUSIVE and lease["lease_mode"] != EXCLUSIVE:
                raise Blocked("exclusive access requires an EXCLUSIVE lease")
            if mode == SHARED and lease["lease_mode"] not in (SHARED, EXCLUSIVE):
                raise Blocked("shared access requires a SHARED or EXCLUSIVE lease")
            resource = connection.execute(
                "SELECT kind, canonical_path, volume_id, object_id FROM resource "
                "WHERE resource_id = ?",
                (resource_id,),
            ).fetchone()
            if (
                resource is not None
                and resource["kind"] == "FILE"
                and resource["object_id"] is not None
            ):
                nlink = self._nlink(resource["canonical_path"])
                if nlink is None or nlink > 1:
                    subtree = connection.execute(
                        "SELECT 1 FROM lease l JOIN resource r "
                        "ON r.resource_id = l.resource_id "
                        "WHERE l.lease_state IN "
                        "('RESERVED','ACTIVE','RECOVERY_REQUIRED') "
                        "AND r.kind = 'SUBTREE' AND r.retired_at IS NULL "
                        "AND r.volume_id = ? LIMIT 1",
                        (resource["volume_id"],),
                    ).fetchone()
                    if subtree is not None:
                        raise Blocked(
                            "hardlinked object may be reachable under an "
                            "active subtree lease; authority is inconclusive"
                        )
            return {key: lease[key] for key in lease.keys()}

    def release(self, acquisition_id: str, owner_id: str) -> None:
        with self._write() as connection:
            acquisition = self.get_acquisition_locked(connection, acquisition_id)
            if acquisition["owner_id"] != owner_id:
                raise Conflict("only the owner may release the acquisition")
            if acquisition["state"] in ("RELEASED",):
                return
            now = _now()
            connection.execute(
                "UPDATE lease SET lease_state = 'RELEASED', released_at = ? "
                "WHERE acquisition_id = ? AND lease_state IN "
                "('RESERVED','ACTIVE','RELEASING')",
                (now, acquisition_id),
            )
            connection.execute(
                "UPDATE acquisition SET state = 'RELEASED', released_at = ?, "
                "creation_state = CASE WHEN creation_state = 'ABORTED' "
                "THEN 'ABORTED' ELSE creation_state END "
                "WHERE acquisition_id = ?",
                (now, acquisition_id),
            )
            self._event(connection, "ACQUISITION", acquisition_id, "RELEASED")

    def mark_recovery(self, acquisition_id: str, reason: str) -> None:
        with self._write() as connection:
            acquisition = self.get_acquisition_locked(connection, acquisition_id)
            if acquisition["state"] in ("RELEASED", "REVOKED"):
                return
            connection.execute(
                "UPDATE acquisition SET state = 'RECOVERY_REQUIRED', "
                "recovery_reason = ? WHERE acquisition_id = ?",
                (reason, acquisition_id),
            )
            connection.execute(
                "UPDATE lease SET lease_state = 'RECOVERY_REQUIRED' "
                "WHERE acquisition_id = ? AND lease_state IN ('RESERVED','ACTIVE')",
                (acquisition_id,),
            )
            self._event(connection, "ACQUISITION", acquisition_id,
                        "RECOVERY_REQUIRED", {"reason": reason})

    def events_for(self, entity_id: str) -> tuple[dict, ...]:
        with self._lock:
            rows = self._read().execute(
                "SELECT * FROM authority_event WHERE entity_id = ? "
                "ORDER BY event_at, event_id",
                (entity_id,),
            ).fetchall()
        return tuple({key: row[key] for key in row.keys()} for row in rows)

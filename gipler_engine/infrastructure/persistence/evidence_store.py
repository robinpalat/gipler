"""Durable SQLite operation journal implementing the existing evidence port."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from ...contracts.dto import (
    FileExecutionRecordDTO,
    JournalIntentRecordDTO,
    OperationEvidenceDTO,
    OperationIntentDTO,
    RecoveryCandidateDTO,
)
from ...contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    NotFound,
    ValidationError,
)
from ...contracts.results import ItemResultStatus
from ...contracts.tree_durable import (
    ProcessInstanceDTO,
    TreeDestinationLockDTO,
    TreeDestinationLockState,
    TreeDirectoryCleanupState,
    TreeDirectoryEffectState,
    TreeDirectoryIntentState,
    TreeDirectoryUnitDTO,
    TreeDirectoryUnitState,
    TreeDirectoryVerificationState,
    TreeExecutionDurableState,
    TreeExecutionFinalResultDTO,
    TreeFileIntentState,
    TreeFilePublicationState,
    TreeFileUnitDTO,
    TreeFileUnitState,
    TreeFileVerificationState,
    TreeFinalReleaseState,
    TreeFinalVerificationState,
    TreeJournalConsistencyState,
    TreeExecutionIdentityDTO,
    TreeExecutionManifestDTO,
    TreeExecutionOpenDTO,
    TreeRecoveryState,
    normalize_destination_path,
)

_SCHEMA_VERSION = 7
_LEGACY_SCHEMA_VERSION = 1
_INITIALIZATION_LOCK_GUARD = threading.Lock()
_INITIALIZATION_LOCKS: dict[str, threading.Lock] = {}
JOURNAL_SCHEMA_VERSION = _SCHEMA_VERSION
JOURNAL_LEGACY_SCHEMA_VERSION = _LEGACY_SCHEMA_VERSION
_SCHEMA_VERSION_KEY = "schema_version"
_BUSY_TIMEOUT_MS = 5000
_BASE_TABLES = frozenset(("operation_intents", "operation_evidence"))
_REQUIRED_COLUMNS = {
    "operation_intents": frozenset((
        "intent_id", "operation_id", "plan_id", "reference_id",
        "relative_path", "operation_kind", "revision_id",
        "preconditions", "created_at", "status", "completed_at",
        "tree_execution_id", "tree_unit_id",
    )),
    "operation_evidence": frozenset((
        "id", "intent_id", "phase", "data", "created_at",
    )),
    "journal_meta": frozenset(("key", "value")),
    "process_instance": frozenset((
        "instance_id", "process_id", "started_at", "heartbeat_at",
    )),
    "tree_execution": frozenset((
        "execution_id", "process_instance_id", "workspace_id",
        "reference_id", "workspace_revision_id", "analysis_id", "tree_id",
        "manifest_digest", "authorization_id", "direction",
        "root_relative_path", "source_root_id", "source_root_path",
        "source_device", "source_inode", "destination_root_id",
        "destination_root_path", "destination_device", "destination_inode",
        "rules_revision_id", "master_capture_id", "reference_capture_id",
        "state", "recovery_state", "fencing_token", "created_at",
        "updated_at", "heartbeat_at",
    )),
    "tree_execution_manifest": frozenset((
        "execution_id", "manifest_json", "authorization_json",
        "manifest_digest", "authorization_digest", "created_at",
    )),
    "tree_destination_lock": frozenset((
        "normalized_path", "execution_id", "process_instance_id",
        "fencing_token", "state", "acquired_at", "heartbeat_at",
        "released_at",
    )),
    "tree_directory_unit": frozenset((
        "unit_id", "execution_id", "relative_path", "role", "state",
        "intent_state", "effect_state", "verification_state",
        "cleanup_state", "device", "inode", "mode", "detail",
        "intent_at", "observed_at", "confirmed_at", "cleanup_intent_at",
        "cleanup_completed_at",
    )),
    "tree_file_unit": frozenset((
        "unit_id", "execution_id", "relative_path", "operation_id",
        "operation_kind", "direction", "expected_hash", "state",
        "intent_state", "publication_state", "verification_state",
        "source_device", "source_inode", "individual_intent_id",
        "published_hash", "destination_device", "destination_inode",
        "detail", "intent_at", "individual_linked_at", "published_at",
        "verified_at", "confirmed_at",
    )),
    "tree_execution_final_result": frozenset((
        "execution_id", "manifest_digest", "authorization_id",
        "direction", "state", "verification_state", "consistency_state",
        "release_state", "result_json", "authorized_count",
        "confirmed_count", "not_applied_count", "failed_count",
        "ambiguous_count", "reasons_json", "uncertainties_json",
        "verified_at", "closed_at", "created_at",
    )),
    "file_execution": frozenset((
        "execution_id", "process_instance_id", "plan_id", "workspace_id",
        "reference_id", "analysis_id", "revision_id", "state", "message",
        "result_json", "result_status", "created_at", "updated_at",
        "terminal_at",
    )),
}
_PRE_MIGRATION_COLUMNS = {
    "operation_intents": frozenset((
        "intent_id", "operation_id", "plan_id", "reference_id",
        "relative_path", "operation_kind", "revision_id",
        "preconditions", "created_at", "status", "completed_at",
    )),
    "operation_evidence": frozenset((
        "id", "intent_id", "phase", "data", "created_at",
    )),
}

_BASE_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE operation_intents (
        intent_id TEXT PRIMARY KEY,
        operation_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        reference_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        operation_kind TEXT NOT NULL,
        revision_id TEXT NOT NULL,
        preconditions TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'PENDING',
        completed_at TEXT,
        tree_execution_id TEXT,
        tree_unit_id TEXT
    )
    """,
    """
    CREATE TABLE operation_evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        intent_id TEXT NOT NULL,
        phase TEXT NOT NULL,
        data TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(intent_id) REFERENCES operation_intents(intent_id)
    )
    """,
    """
    CREATE INDEX operation_evidence_intent
        ON operation_evidence(intent_id, id)
    """,
)
_JOURNAL_META_STATEMENT = """
    CREATE TABLE journal_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
"""

_EXECUTION_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS file_execution (
        execution_id TEXT PRIMARY KEY,
        process_instance_id TEXT NOT NULL,
        plan_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL,
        reference_id TEXT NOT NULL,
        analysis_id TEXT NOT NULL DEFAULT '',
        revision_id TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '',
        result_json TEXT NOT NULL DEFAULT '[]',
        result_status TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        terminal_at TEXT,
        FOREIGN KEY(process_instance_id)
            REFERENCES process_instance(instance_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS file_execution_plan
        ON file_execution(plan_id, created_at)
    """,
)

_DIRECTORY_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS tree_directory_unit (
        unit_id TEXT PRIMARY KEY,
        execution_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        role TEXT NOT NULL,
        state TEXT NOT NULL,
        intent_state TEXT NOT NULL,
        effect_state TEXT NOT NULL,
        verification_state TEXT NOT NULL,
        cleanup_state TEXT NOT NULL,
        device INTEGER NOT NULL DEFAULT 0,
        inode INTEGER NOT NULL DEFAULT 0,
        mode INTEGER NOT NULL DEFAULT 0,
        detail TEXT NOT NULL DEFAULT '',
        intent_at TEXT NOT NULL,
        observed_at TEXT,
        confirmed_at TEXT,
        cleanup_intent_at TEXT,
        cleanup_completed_at TEXT,
        UNIQUE (execution_id, relative_path),
        FOREIGN KEY(execution_id)
            REFERENCES tree_execution(execution_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS tree_directory_unit_execution
        ON tree_directory_unit(execution_id, relative_path)
    """,
)

_FINAL_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS tree_execution_final_result (
        execution_id TEXT PRIMARY KEY,
        manifest_digest TEXT NOT NULL,
        authorization_id TEXT NOT NULL,
        direction TEXT NOT NULL,
        state TEXT NOT NULL,
        verification_state TEXT NOT NULL,
        consistency_state TEXT NOT NULL,
        release_state TEXT NOT NULL,
        result_json TEXT NOT NULL,
        authorized_count INTEGER NOT NULL DEFAULT 0,
        confirmed_count INTEGER NOT NULL DEFAULT 0,
        not_applied_count INTEGER NOT NULL DEFAULT 0,
        failed_count INTEGER NOT NULL DEFAULT 0,
        ambiguous_count INTEGER NOT NULL DEFAULT 0,
        reasons_json TEXT NOT NULL DEFAULT '[]',
        uncertainties_json TEXT NOT NULL DEFAULT '[]',
        verified_at TEXT NOT NULL DEFAULT '',
        closed_at TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        FOREIGN KEY(execution_id)
            REFERENCES tree_execution(execution_id)
    )
    """,
)

_FILE_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS tree_file_unit (
        unit_id TEXT PRIMARY KEY,
        execution_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        operation_kind TEXT NOT NULL,
        direction TEXT NOT NULL,
        expected_hash TEXT NOT NULL,
        state TEXT NOT NULL,
        intent_state TEXT NOT NULL,
        publication_state TEXT NOT NULL,
        verification_state TEXT NOT NULL,
        source_device INTEGER NOT NULL DEFAULT 0,
        source_inode INTEGER NOT NULL DEFAULT 0,
        individual_intent_id TEXT UNIQUE,
        published_hash TEXT NOT NULL DEFAULT '',
        destination_device INTEGER NOT NULL DEFAULT 0,
        destination_inode INTEGER NOT NULL DEFAULT 0,
        detail TEXT NOT NULL DEFAULT '',
        intent_at TEXT NOT NULL,
        individual_linked_at TEXT,
        published_at TEXT,
        verified_at TEXT,
        confirmed_at TEXT,
        UNIQUE (execution_id, relative_path),
        FOREIGN KEY(execution_id)
            REFERENCES tree_execution(execution_id),
        FOREIGN KEY(individual_intent_id)
            REFERENCES operation_intents(intent_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS tree_file_unit_execution
        ON tree_file_unit(execution_id, relative_path)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS operation_intents_tree_unit
        ON operation_intents(tree_execution_id, tree_unit_id)
        WHERE tree_execution_id IS NOT NULL AND tree_unit_id IS NOT NULL
    """,
)

_TREE_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS process_instance (
        instance_id TEXT PRIMARY KEY,
        process_id INTEGER NOT NULL DEFAULT 0,
        started_at TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tree_execution (
        execution_id TEXT PRIMARY KEY,
        process_instance_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL,
        reference_id TEXT NOT NULL,
        workspace_revision_id TEXT NOT NULL DEFAULT '',
        analysis_id TEXT NOT NULL DEFAULT '',
        tree_id TEXT NOT NULL,
        manifest_digest TEXT NOT NULL,
        authorization_id TEXT NOT NULL,
        direction TEXT NOT NULL,
        root_relative_path TEXT NOT NULL,
        source_root_id TEXT NOT NULL,
        source_root_path TEXT NOT NULL,
        source_device INTEGER NOT NULL DEFAULT 0,
        source_inode INTEGER NOT NULL DEFAULT 0,
        destination_root_id TEXT NOT NULL,
        destination_root_path TEXT NOT NULL,
        destination_device INTEGER NOT NULL DEFAULT 0,
        destination_inode INTEGER NOT NULL DEFAULT 0,
        rules_revision_id TEXT NOT NULL DEFAULT '',
        master_capture_id TEXT NOT NULL DEFAULT '',
        reference_capture_id TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL,
        recovery_state TEXT NOT NULL DEFAULT 'NONE',
        fencing_token INTEGER NOT NULL CHECK (fencing_token >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL,
        FOREIGN KEY(process_instance_id)
            REFERENCES process_instance(instance_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS tree_execution_state
        ON tree_execution(state, recovery_state)
    """,
    """
    CREATE TABLE IF NOT EXISTS tree_execution_manifest (
        execution_id TEXT PRIMARY KEY,
        manifest_json TEXT NOT NULL,
        authorization_json TEXT NOT NULL,
        manifest_digest TEXT NOT NULL,
        authorization_digest TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY(execution_id)
            REFERENCES tree_execution(execution_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tree_destination_lock (
        normalized_path TEXT PRIMARY KEY,
        execution_id TEXT NOT NULL UNIQUE,
        process_instance_id TEXT NOT NULL,
        fencing_token INTEGER NOT NULL CHECK (fencing_token >= 1),
        state TEXT NOT NULL,
        acquired_at TEXT NOT NULL,
        heartbeat_at TEXT NOT NULL,
        released_at TEXT,
        FOREIGN KEY(execution_id)
            REFERENCES tree_execution(execution_id),
        FOREIGN KEY(process_instance_id)
            REFERENCES process_instance(instance_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS tree_destination_lock_state
        ON tree_destination_lock(state, heartbeat_at)
    """,
)


@contextmanager
def _initialization_lock(database_path: str) -> Iterator[None]:
    """Serialize connection initialization across threads and processes."""
    if database_path == ":memory:":
        yield
        return
    key = os.path.abspath(database_path)
    with _INITIALIZATION_LOCK_GUARD:
        thread_lock = _INITIALIZATION_LOCKS.setdefault(
            key, threading.Lock()
        )
    thread_lock.acquire()
    descriptor = -1
    try:
        descriptor = os.open(
            database_path, os.O_RDWR | os.O_CREAT, 0o600
        )
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        if descriptor >= 0:
            try:
                if fcntl is not None:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)
        thread_lock.release()


class SqliteOperationEvidenceStore:
    """Durable operation journal with versioned, transactional schema setup."""

    def __init__(self, database_path: str) -> None:
        if not database_path:
            raise ValueError(
                "evidence database path is required; pass ':memory:' "
                "explicitly for a non-durable journal"
            )
        self.database_path = database_path
        if self.database_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.database_path))
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._connection: sqlite3.Connection | None = None
        try:
            with _initialization_lock(self.database_path):
                self._connection = sqlite3.connect(
                    self.database_path,
                    timeout=_BUSY_TIMEOUT_MS / 1000.0,
                    check_same_thread=False,
                    isolation_level=None,
                )
                self._connection.row_factory = sqlite3.Row
                with self._lock:
                    self._configure_connection(self._connection)
                    self._ensure_schema(self._connection)
        except sqlite3.DatabaseError as exc:
            self._close_connection()
            raise ConfigurationCorrupted(
                f"journal database is corrupt or unreadable: {exc}"
            ) from exc
        except BaseException:
            self._close_connection()
            raise

    @property
    def schema_version(self) -> int:
        with self._lock:
            if self._connection is None:
                raise RuntimeError("journal store is closed")
            return self._read_schema_version(self._connection)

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
    def _configure_connection(connection: sqlite3.Connection) -> None:
        connection.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA journal_mode=WAL")

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            self._check_integrity(connection)
            tables = self._table_names(connection)
            if not tables:
                self._create_schema(connection)
            else:
                missing = _BASE_TABLES - tables
                if missing:
                    raise ConfigurationCorrupted(
                        "journal schema is incomplete: missing table(s) "
                        + ", ".join(sorted(missing))
                    )
                for table in _BASE_TABLES:
                    self._verify_columns(
                        connection, table, _PRE_MIGRATION_COLUMNS[table]
                    )
                if "journal_meta" not in tables:
                    version = _LEGACY_SCHEMA_VERSION
                else:
                    version = self._read_schema_version(connection)
                if version > _SCHEMA_VERSION:
                    raise ConfigurationCorrupted(
                        "unsupported future journal schema version "
                        f"{version}; this build supports {_SCHEMA_VERSION}"
                    )
                if version < _LEGACY_SCHEMA_VERSION:
                    raise ConfigurationCorrupted(
                        f"invalid journal schema version: {version}"
                    )
                while version < _SCHEMA_VERSION:
                    next_version = version + 1
                    if next_version == 2:
                        self._migrate_1_to_2(connection)
                    elif next_version == 3:
                        self._migrate_2_to_3(connection)
                    elif next_version == 4:
                        self._migrate_3_to_4(connection)
                    elif next_version == 5:
                        self._migrate_4_to_5(connection)
                    elif next_version == 6:
                        self._migrate_5_to_6(connection)
                    elif next_version == 7:
                        self._migrate_6_to_7(connection)
                    else:
                        raise ConfigurationCorrupted(
                            f"no journal migration path to version {next_version}"
                        )
                    version = next_version
            self._verify_schema(connection)
            self._check_foreign_keys(connection)
            connection.execute("COMMIT")
        except BaseException:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def _create_schema(self, connection: sqlite3.Connection) -> None:
        for statement in _BASE_SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(_JOURNAL_META_STATEMENT)
        for statement in _TREE_SCHEMA_STATEMENTS:
            connection.execute(statement)
        for statement in _EXECUTION_SCHEMA_STATEMENTS:
            connection.execute(statement)
        for statement in _DIRECTORY_SCHEMA_STATEMENTS:
            connection.execute(statement)
        for statement in _FILE_SCHEMA_STATEMENTS:
            connection.execute(statement)
        for statement in _FINAL_SCHEMA_STATEMENTS:
            connection.execute(statement)
        self._set_schema_version(connection, _SCHEMA_VERSION)

    def _migrate_1_to_2(self, connection: sqlite3.Connection) -> None:
        if "journal_meta" in self._table_names(connection):
            version = self._read_schema_version(connection)
            if version != _LEGACY_SCHEMA_VERSION:
                raise ConfigurationCorrupted(
                    "journal migration 1->2 requires schema version 1; "
                    f"found {version}"
                )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS journal_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        self._verify_columns(connection, "journal_meta")
        self._set_schema_version(connection, 2)

    def _migrate_2_to_3(self, connection: sqlite3.Connection) -> None:
        if "journal_meta" in self._table_names(connection):
            version = self._read_schema_version(connection)
            if version != 2:
                raise ConfigurationCorrupted(
                    "journal migration 2->3 requires schema version 2; "
                    f"found {version}"
                )
        for statement in _TREE_SCHEMA_STATEMENTS:
            connection.execute(statement)
        self._verify_columns(connection, "process_instance")
        self._verify_columns(connection, "tree_execution")
        self._verify_columns(connection, "tree_execution_manifest")
        self._verify_columns(connection, "tree_destination_lock")
        self._set_schema_version(connection, 3)

    def _migrate_3_to_4(self, connection: sqlite3.Connection) -> None:
        if "journal_meta" in self._table_names(connection):
            version = self._read_schema_version(connection)
            if version != 3:
                raise ConfigurationCorrupted(
                    "journal migration 3->4 requires schema version 3; "
                    f"found {version}"
                )
        for statement in _DIRECTORY_SCHEMA_STATEMENTS:
            connection.execute(statement)
        self._verify_columns(connection, "tree_directory_unit")
        self._set_schema_version(connection, 4)

    def _migrate_4_to_5(self, connection: sqlite3.Connection) -> None:
        if "journal_meta" in self._table_names(connection):
            version = self._read_schema_version(connection)
            if version != 4:
                raise ConfigurationCorrupted(
                    "journal migration 4->5 requires schema version 4; "
                    f"found {version}"
                )
        intent_columns = self._column_names(connection, "operation_intents")
        if "tree_execution_id" not in intent_columns:
            connection.execute(
                "ALTER TABLE operation_intents ADD COLUMN tree_execution_id TEXT"
            )
        if "tree_unit_id" not in intent_columns:
            connection.execute(
                "ALTER TABLE operation_intents ADD COLUMN tree_unit_id TEXT"
            )
        for statement in _FILE_SCHEMA_STATEMENTS:
            connection.execute(statement)
        self._verify_columns(connection, "tree_file_unit")
        self._set_schema_version(connection, 5)

    def _migrate_5_to_6(self, connection: sqlite3.Connection) -> None:
        if "journal_meta" in self._table_names(connection):
            version = self._read_schema_version(connection)
            if version != 5:
                raise ConfigurationCorrupted(
                    "journal migration 5->6 requires schema version 5; "
                    f"found {version}"
                )
        for statement in _FINAL_SCHEMA_STATEMENTS:
            connection.execute(statement)
        self._verify_columns(connection, "tree_execution_final_result")
        self._set_schema_version(connection, 6)

    def _migrate_6_to_7(self, connection: sqlite3.Connection) -> None:
        if "journal_meta" in self._table_names(connection):
            version = self._read_schema_version(connection)
            if version != 6:
                raise ConfigurationCorrupted(
                    "journal migration 6->7 requires schema version 6; "
                    f"found {version}"
                )
        for statement in _EXECUTION_SCHEMA_STATEMENTS:
            connection.execute(statement)
        self._verify_columns(connection, "file_execution")
        self._set_schema_version(connection, 7)

    def _set_schema_version(
        self, connection: sqlite3.Connection, version: int,
    ) -> None:
        connection.execute(
            """
            INSERT INTO journal_meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (_SCHEMA_VERSION_KEY, str(version)),
        )

    def _read_schema_version(self, connection: sqlite3.Connection) -> int:
        try:
            row = connection.execute(
                "SELECT value FROM journal_meta WHERE key = ?",
                (_SCHEMA_VERSION_KEY,),
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                "journal schema metadata is not readable"
            ) from exc
        if row is None:
            raise ConfigurationCorrupted("journal schema version is missing")
        try:
            return int(row["value"])
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted("journal schema version is invalid") from exc

    def _verify_schema(self, connection: sqlite3.Connection) -> None:
        tables = self._table_names(connection)
        for table, required in _REQUIRED_COLUMNS.items():
            if table not in tables:
                raise ConfigurationCorrupted(
                    f"journal schema is incomplete: missing table {table}"
                )
            self._verify_columns(connection, table, required)

    def _verify_columns(
        self,
        connection: sqlite3.Connection,
        table: str,
        required: frozenset[str] | None = None,
    ) -> None:
        required = required or _REQUIRED_COLUMNS[table]
        try:
            columns = {
                str(row["name"])
                for row in connection.execute(
                    f'PRAGMA table_info("{table}")'
                ).fetchall()
            }
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                f"journal schema is unreadable: {table}"
            ) from exc
        missing = required - columns
        if missing:
            raise ConfigurationCorrupted(
                f"journal schema is incompatible: {table} missing "
                + ", ".join(sorted(missing))
            )

    @staticmethod
    def _column_names(
        connection: sqlite3.Connection, table: str,
    ) -> set[str]:
        return {
            str(row["name"])
            for row in connection.execute(
                f'PRAGMA table_info("{table}")'
            ).fetchall()
        }

    @staticmethod
    def _table_names(connection: sqlite3.Connection) -> set[str]:
        return {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }

    @staticmethod
    def _check_integrity(connection: sqlite3.Connection) -> None:
        try:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                f"journal integrity check failed: {exc}"
            ) from exc
        if not rows or str(rows[0][0]).lower() != "ok":
            detail = "; ".join(str(row[0]) for row in rows)
            raise ConfigurationCorrupted(
                f"journal integrity check failed: {detail or 'unknown error'}"
            )

    @staticmethod
    def _check_foreign_keys(connection: sqlite3.Connection) -> None:
        try:
            rows = connection.execute("PRAGMA foreign_key_check").fetchall()
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                f"journal foreign key check failed: {exc}"
            ) from exc
        if rows:
            detail = "; ".join(
                f"{row[0]}:{row[1]} -> {row[2]}" for row in rows
            )
            raise ConfigurationCorrupted(
                f"journal foreign key check failed: {detail}"
            )

    @contextmanager
    def _write_transaction(
        self, connection: sqlite3.Connection,
    ) -> Iterator[None]:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.execute("COMMIT")
        except BaseException:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise

    def begin_intent(self, intent: OperationIntentDTO) -> str:
        intent_id = intent.intent_id or f"intent-{uuid.uuid4().hex}"
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                connection.execute(
                    """
                    INSERT INTO operation_intents(
                        intent_id, operation_id, plan_id, reference_id,
                        relative_path, operation_kind, revision_id,
                        preconditions, created_at, status,
                        tree_execution_id, tree_unit_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                    """,
                    (
                        intent_id,
                        intent.operation_id,
                        intent.plan_id,
                        intent.reference_id,
                        intent.relative_path,
                        intent.operation_kind,
                        intent.revision_id,
                        json.dumps(
                            intent.preconditions, sort_keys=True, default=str
                        ),
                        self._now(),
                        intent.tree_execution_id or None,
                        intent.tree_unit_id or None,
                    ),
                )
        return intent_id

    def record_phase(self, intent_id: str, phase: str, evidence: dict) -> None:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                row = connection.execute(
                    "SELECT 1 FROM operation_intents WHERE intent_id = ?",
                    (intent_id,),
                ).fetchone()
                if row is None:
                    raise NotFound(f"operation intent not found: {intent_id}")
                connection.execute(
                    """
                    INSERT INTO operation_evidence(intent_id, phase, data, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        intent_id,
                        phase,
                        json.dumps(evidence, sort_keys=True, default=str),
                        self._now(),
                    ),
                )

    def complete(
        self, intent_id: str, status: ItemResultStatus, data: dict,
    ) -> None:
        value = status.value if hasattr(status, "value") else str(status)
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                cursor = connection.execute(
                    """
                    UPDATE operation_intents
                    SET status = ?, completed_at = ?
                    WHERE intent_id = ?
                    """,
                    (value, self._now(), intent_id),
                )
                if cursor.rowcount == 0:
                    raise NotFound(f"operation intent not found: {intent_id}")
                connection.execute(
                    """
                    INSERT INTO operation_evidence(intent_id, phase, data, created_at)
                    VALUES (?, 'COMPLETED', ?, ?)
                    """,
                    (
                        intent_id,
                        json.dumps(
                            {"status": value, **data},
                            sort_keys=True,
                            default=str,
                        ),
                        self._now(),
                    ),
                )

    def mark_uncertain(self, intent_id: str, reason: str) -> None:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                cursor = connection.execute(
                    """
                    UPDATE operation_intents
                    SET status = 'UNCONFIRMED', completed_at = ?
                    WHERE intent_id = ?
                    """,
                    (self._now(), intent_id),
                )
                if cursor.rowcount == 0:
                    raise NotFound(f"operation intent not found: {intent_id}")
                connection.execute(
                    """
                    INSERT INTO operation_evidence(intent_id, phase, data, created_at)
                    VALUES (?, 'UNCERTAIN', ?, ?)
                    """,
                    (
                        intent_id,
                        json.dumps({"reason": reason}, sort_keys=True),
                        self._now(),
                    ),
                )

    def get_operation_intent(self, intent_id: str) -> JournalIntentRecordDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM operation_intents WHERE intent_id = ?",
                (intent_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"operation intent not found: {intent_id}")
        try:
            preconditions = json.loads(row["preconditions"] or "{}")
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                "operation intent contains invalid preconditions JSON"
            ) from exc
        return JournalIntentRecordDTO(
            intent_id=str(row["intent_id"]),
            operation_id=str(row["operation_id"]),
            plan_id=str(row["plan_id"]),
            reference_id=str(row["reference_id"]),
            relative_path=str(row["relative_path"]),
            operation_kind=str(row["operation_kind"]),
            revision_id=str(row["revision_id"]),
            preconditions=preconditions,
            created_at=str(row["created_at"] or ""),
            status=str(row["status"] or ""),
            completed_at=str(row["completed_at"] or ""),
            direction=str((preconditions or {}).get("direction", "") or ""),
            source_root_path=str(
                (preconditions or {}).get("source_root", "") or ""
            ),
            destination_root_path=str(
                (preconditions or {}).get("destination_root", "") or ""
            ),
            tree_execution_id=str(row["tree_execution_id"] or ""),
            tree_unit_id=str(row["tree_unit_id"] or ""),
        )

    def load(self, intent_id: str) -> tuple[OperationEvidenceDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT intent_id, phase, data, created_at
                FROM operation_evidence WHERE intent_id = ? ORDER BY id
                """,
                (intent_id,),
            ).fetchall()
        return tuple(
            OperationEvidenceDTO(
                intent_id=row["intent_id"],
                phase=row["phase"],
                data=json.loads(row["data"]),
                created_at=row["created_at"],
            )
            for row in rows
        )

    def list_pending_reconciliation(self) -> tuple[RecoveryCandidateDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT intent_id, operation_id, status
                FROM operation_intents
                WHERE status IN ('PENDING', 'UNCONFIRMED', 'FAILED_PUBLICATION')
                ORDER BY created_at, intent_id
                """
            ).fetchall()
        return tuple(
            RecoveryCandidateDTO(
                intent_id=row["intent_id"],
                operation_id=row["operation_id"],
                reason=row["status"],
            )
            for row in rows
        )

    # -- durable file execution lifecycle ------------------------------
    _FILE_EXECUTION_STATES = frozenset((
        "ACTIVE", "CANCELLING", "COMPLETED", "PARTIAL", "FAILED",
        "CANCELLED", "RECONCILIATION_REQUIRED", "UNKNOWN", "INTERRUPTED",
    ))
    _FILE_EXECUTION_TERMINAL = frozenset((
        "COMPLETED", "PARTIAL", "FAILED", "CANCELLED",
        "RECONCILIATION_REQUIRED", "UNKNOWN", "INTERRUPTED",
    ))

    def create_file_execution(
        self, record: FileExecutionRecordDTO
    ) -> FileExecutionRecordDTO:
        execution_id = record.execution_id
        if not execution_id:
            execution_id = f"operation-{uuid.uuid4().hex}"
        state = str(record.state or "ACTIVE")
        if state not in self._FILE_EXECUTION_STATES:
            raise ValidationError(f"unknown file execution state: {state}")
        now = self._now()
        terminal_at = now if state in self._FILE_EXECUTION_TERMINAL else None
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                connection.execute(
                    """
                    INSERT INTO file_execution(
                        execution_id, process_instance_id, plan_id,
                        workspace_id, reference_id, analysis_id, revision_id,
                        state, message, result_json, result_status,
                        created_at, updated_at, terminal_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        execution_id, record.process_instance_id,
                        record.plan_id, record.workspace_id,
                        record.reference_id, record.analysis_id,
                        record.revision_id, state, record.message or "",
                        json.dumps(
                            list(record.results or ()),
                            sort_keys=True, default=str,
                        ),
                        record.result_status or "",
                        now, now, terminal_at,
                    ),
                )
        return FileExecutionRecordDTO(
            execution_id=execution_id,
            process_instance_id=record.process_instance_id,
            plan_id=record.plan_id,
            workspace_id=record.workspace_id,
            reference_id=record.reference_id,
            analysis_id=record.analysis_id,
            revision_id=record.revision_id,
            state=state,
            message=record.message or "",
            results=tuple(record.results or ()),
            result_status=record.result_status or "",
            created_at=now,
            updated_at=now,
            terminal_at=terminal_at or "",
        )

    def update_file_execution(
        self,
        execution_id: str,
        process_instance_id: str,
        state: str,
        *,
        message: str = "",
        results: tuple[dict, ...] | None = None,
        result_status: str = "",
    ) -> FileExecutionRecordDTO:
        state = str(state or "")
        if state not in self._FILE_EXECUTION_STATES:
            raise ValidationError(f"unknown file execution state: {state}")
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                row = connection.execute(
                    "SELECT * FROM file_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                if row is None:
                    raise NotFound(f"file execution not found: {execution_id}")
                if str(row["process_instance_id"]) != str(process_instance_id):
                    raise Conflict("file execution owner does not match")
                current = str(row["state"])
                if current in self._FILE_EXECUTION_TERMINAL:
                    if current == state:
                        return self._row_to_file_execution(row)
                    raise Conflict(
                        f"file execution already terminal: {execution_id}"
                    )
                if current == "CANCELLING" and state == "ACTIVE":
                    raise Conflict("file execution is already cancelling")
                now = self._now()
                terminal_at = (
                    now if state in self._FILE_EXECUTION_TERMINAL else None
                )
                result_json = row["result_json"]
                if results is not None:
                    result_json = json.dumps(
                        list(results), sort_keys=True, default=str
                    )
                connection.execute(
                    """
                    UPDATE file_execution
                    SET state = ?, message = ?, result_json = ?,
                        result_status = ?, updated_at = ?, terminal_at = ?
                    WHERE execution_id = ?
                    """,
                    (
                        state, message or "", result_json,
                        result_status or str(row["result_status"] or ""),
                        now, terminal_at, execution_id,
                    ),
                )
                updated = connection.execute(
                    "SELECT * FROM file_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
        return self._row_to_file_execution(updated)

    def request_file_execution_cancellation(
        self, execution_id: str, process_instance_id: str
    ) -> FileExecutionRecordDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM file_execution WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"file execution not found: {execution_id}")
        if str(row["process_instance_id"]) != str(process_instance_id):
            raise Conflict("file execution owner does not match")
        if str(row["state"]) in self._FILE_EXECUTION_TERMINAL:
            return self._row_to_file_execution(row)
        if str(row["state"]) == "CANCELLING":
            return self._row_to_file_execution(row)
        return self.update_file_execution(
            execution_id, process_instance_id, "CANCELLING",
            message="cancellation requested",
        )

    def get_file_execution(self, execution_id: str) -> FileExecutionRecordDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM file_execution WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"file execution not found: {execution_id}")
        return self._row_to_file_execution(row)

    def list_file_executions(
        self, *, limit: int = 1000
    ) -> tuple[FileExecutionRecordDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT * FROM file_execution
                ORDER BY created_at, execution_id
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
        return tuple(self._row_to_file_execution(row) for row in rows)

    def list_unresolved_file_executions(
        self,
    ) -> tuple[FileExecutionRecordDTO, ...]:
        """Return executions that still require reconciliation.

        B1.2 only reads this list to guard new starts. It does not perform
        recovery or takeover.
        """
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT * FROM file_execution
                WHERE state IN ('ACTIVE', 'CANCELLING', 'UNKNOWN', 'INTERRUPTED')
                ORDER BY created_at, execution_id
                """
            ).fetchall()
        return tuple(self._row_to_file_execution(row) for row in rows)

    @staticmethod
    def _row_to_file_execution(row: sqlite3.Row) -> FileExecutionRecordDTO:
        try:
            results = json.loads(row["result_json"] or "[]")
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                "file execution result JSON is invalid"
            ) from exc
        if not isinstance(results, list):
            raise ConfigurationCorrupted("file execution results must be a list")
        return FileExecutionRecordDTO(
            execution_id=str(row["execution_id"]),
            process_instance_id=str(row["process_instance_id"]),
            plan_id=str(row["plan_id"]),
            workspace_id=str(row["workspace_id"]),
            reference_id=str(row["reference_id"]),
            analysis_id=str(row["analysis_id"] or ""),
            revision_id=str(row["revision_id"] or ""),
            state=str(row["state"]),
            message=str(row["message"] or ""),
            results=tuple(item for item in results if isinstance(item, dict)),
            result_status=str(row["result_status"] or ""),
            created_at=str(row["created_at"] or ""),
            updated_at=str(row["updated_at"] or ""),
            terminal_at=str(row["terminal_at"] or ""),
        )

    # -- durable tree execution identity -------------------------------
    def register_process_instance(
        self,
        instance_id: str | None = None,
        process_id: int | None = None,
    ) -> ProcessInstanceDTO:
        instance_id = instance_id or f"process-{uuid.uuid4().hex}"
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                existing = connection.execute(
                    "SELECT 1 FROM process_instance WHERE instance_id = ?",
                    (instance_id,),
                ).fetchone()
                if existing is not None:
                    raise Conflict(
                        f"process instance already registered: {instance_id}"
                    )
                connection.execute(
                    """
                    INSERT INTO process_instance(
                        instance_id, process_id, started_at, heartbeat_at
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (instance_id, int(process_id or 0), now, now),
                )
        return ProcessInstanceDTO(
            instance_id=instance_id,
            process_id=int(process_id or 0),
            started_at=now,
            heartbeat_at=now,
        )

    def get_process_instance(self, instance_id: str) -> ProcessInstanceDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM process_instance WHERE instance_id = ?",
                (instance_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"process instance not found: {instance_id}")
        return self._row_to_process_instance(row)

    def heartbeat_process_instance(self, instance_id: str) -> ProcessInstanceDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                cursor = connection.execute(
                    """
                    UPDATE process_instance SET heartbeat_at = ?
                    WHERE instance_id = ?
                    """,
                    (now, instance_id),
                )
                if cursor.rowcount == 0:
                    raise NotFound(f"process instance not found: {instance_id}")
                row = connection.execute(
                    "SELECT * FROM process_instance WHERE instance_id = ?",
                    (instance_id,),
                ).fetchone()
        return self._row_to_process_instance(row)

    def create_tree_execution(
        self,
        *,
        process_instance_id: str,
        workspace_id: str,
        reference_id: str,
        workspace_revision_id: str,
        analysis_id: str,
        tree_id: str,
        manifest_digest: str,
        authorization_id: str,
        direction: str,
        root_relative_path: str,
        source_root_id: str,
        source_root_path: str,
        destination_root_id: str,
        destination_root_path: str,
        rules_revision_id: str,
        master_capture_id: str,
        reference_capture_id: str,
        manifest: dict,
        authorization: dict,
        normalized_destination_path: str,
        source_device: int = 0,
        source_inode: int = 0,
        destination_device: int = 0,
        destination_inode: int = 0,
        execution_id: str | None = None,
    ) -> TreeExecutionOpenDTO:
        execution_id = execution_id or f"tree-execution-{uuid.uuid4().hex}"
        manifest_digest = str(manifest_digest or "").lower()
        authorization_digest = self._validate_manifest_and_authorization(
            manifest=manifest,
            authorization=authorization,
            manifest_digest=manifest_digest,
            tree_id=tree_id,
            authorization_id=authorization_id,
            workspace_id=workspace_id,
            reference_id=reference_id,
            analysis_id=analysis_id,
            direction=direction,
            root_relative_path=root_relative_path,
            source_root_id=source_root_id,
            source_root_path=source_root_path,
            destination_root_id=destination_root_id,
            destination_root_path=destination_root_path,
            rules_revision_id=rules_revision_id,
            master_capture_id=master_capture_id,
            reference_capture_id=reference_capture_id,
        )
        normalized = normalize_destination_path(normalized_destination_path)
        expected_path = normalize_destination_path(os.path.join(
            destination_root_path, *root_relative_path.split("/")
        ))
        if normalized != expected_path:
            raise ValidationError(
                "normalized destination path does not match the authorized root"
            )
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                process = connection.execute(
                    "SELECT 1 FROM process_instance WHERE instance_id = ?",
                    (process_instance_id,),
                ).fetchone()
                if process is None:
                    raise NotFound(
                        f"process instance not found: {process_instance_id}"
                    )
                if connection.execute(
                    "SELECT 1 FROM tree_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone() is not None:
                    raise Conflict(
                        f"tree execution already exists: {execution_id}"
                    )
                lock_rows = connection.execute(
                    """
                    SELECT normalized_path, execution_id, process_instance_id,
                           fencing_token, state, acquired_at, heartbeat_at,
                           released_at
                    FROM tree_destination_lock
                    """
                ).fetchall()
                exact = next(
                    (
                        row for row in lock_rows
                        if row["normalized_path"] == normalized
                    ),
                    None,
                )
                if exact is not None and exact["state"] != "RELEASED":
                    raise Conflict(
                        f"destination is already locked: {normalized}"
                    )
                for row in lock_rows:
                    if row["state"] == "RELEASED":
                        continue
                    if self._paths_overlap(normalized, row["normalized_path"]):
                        raise Conflict(
                            "destination overlaps an existing durable lock: "
                            f"{row['normalized_path']}"
                        )
                fencing_token = (
                    int(exact["fencing_token"]) + 1
                    if exact is not None else 1
                )
                connection.execute(
                    """
                    INSERT INTO tree_execution(
                        execution_id, process_instance_id, workspace_id,
                        reference_id, workspace_revision_id, analysis_id,
                        tree_id, manifest_digest, authorization_id, direction,
                        root_relative_path, source_root_id, source_root_path,
                        source_device, source_inode, destination_root_id,
                        destination_root_path, destination_device,
                        destination_inode, rules_revision_id,
                        master_capture_id, reference_capture_id, state,
                        recovery_state, fencing_token, created_at, updated_at,
                        heartbeat_at
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, 'ACTIVE', 'NONE', ?, ?, ?, ?
                    )
                    """,
                    (
                        execution_id, process_instance_id, workspace_id,
                        reference_id, workspace_revision_id, analysis_id,
                        tree_id, manifest_digest, authorization_id, direction,
                        root_relative_path, source_root_id, source_root_path,
                        int(source_device), int(source_inode),
                        destination_root_id, destination_root_path,
                        int(destination_device), int(destination_inode),
                        rules_revision_id, master_capture_id,
                        reference_capture_id, fencing_token, now, now, now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO tree_execution_manifest(
                        execution_id, manifest_json, authorization_json,
                        manifest_digest, authorization_digest, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        execution_id,
                        self._compact_json(manifest),
                        self._compact_json(authorization),
                        manifest_digest,
                        authorization_digest,
                        now,
                    ),
                )
                if exact is None:
                    connection.execute(
                        """
                        INSERT INTO tree_destination_lock(
                            normalized_path, execution_id, process_instance_id,
                            fencing_token, state, acquired_at, heartbeat_at,
                            released_at
                        ) VALUES (?, ?, ?, ?, 'ACTIVE', ?, ?, NULL)
                        """,
                        (
                            normalized, execution_id, process_instance_id,
                            fencing_token, now, now,
                        ),
                    )
                else:
                    connection.execute(
                        """
                        UPDATE tree_destination_lock
                        SET execution_id = ?, process_instance_id = ?,
                            fencing_token = ?, state = 'ACTIVE',
                            acquired_at = ?, heartbeat_at = ?,
                            released_at = NULL
                        WHERE normalized_path = ?
                        """,
                        (
                            execution_id, process_instance_id, fencing_token,
                            now, now, normalized,
                        ),
                    )
        identity = TreeExecutionIdentityDTO(
            execution_id=execution_id,
            process_instance_id=process_instance_id,
            workspace_id=workspace_id,
            reference_id=reference_id,
            workspace_revision_id=workspace_revision_id,
            analysis_id=analysis_id,
            tree_id=tree_id,
            manifest_digest=manifest_digest,
            authorization_id=authorization_id,
            direction=direction,
            root_relative_path=root_relative_path,
            source_root_id=source_root_id,
            source_root_path=source_root_path,
            source_device=int(source_device),
            source_inode=int(source_inode),
            destination_root_id=destination_root_id,
            destination_root_path=destination_root_path,
            destination_device=int(destination_device),
            destination_inode=int(destination_inode),
            rules_revision_id=rules_revision_id,
            master_capture_id=master_capture_id,
            reference_capture_id=reference_capture_id,
            state=TreeExecutionDurableState.ACTIVE,
            recovery_state=TreeRecoveryState.NONE,
            fencing_token=fencing_token,
            created_at=now,
            updated_at=now,
            heartbeat_at=now,
        )
        manifest_dto = TreeExecutionManifestDTO(
            execution_id=execution_id,
            manifest=manifest,
            authorization=authorization,
            manifest_digest=manifest_digest,
            authorization_digest=authorization_digest,
            created_at=now,
        )
        lock_dto = TreeDestinationLockDTO(
            normalized_path=normalized,
            execution_id=execution_id,
            process_instance_id=process_instance_id,
            fencing_token=fencing_token,
            state=TreeDestinationLockState.ACTIVE,
            acquired_at=now,
            heartbeat_at=now,
            released_at="",
        )
        return TreeExecutionOpenDTO(identity, manifest_dto, lock_dto)

    def get_tree_execution(self, execution_id: str) -> TreeExecutionIdentityDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM tree_execution WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"tree execution not found: {execution_id}")
        return self._row_to_tree_execution(row)

    def get_tree_execution_manifest(
        self, execution_id: str,
    ) -> TreeExecutionManifestDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM tree_execution_manifest WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            execution = connection.execute(
                "SELECT * FROM tree_execution WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise NotFound(
                f"tree execution manifest not found: {execution_id}"
            )
        if execution is None:
            raise ConfigurationCorrupted(
                "tree execution manifest has no matching execution identity"
            )
        try:
            manifest = json.loads(row["manifest_json"])
            authorization = json.loads(row["authorization_json"])
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                "tree execution manifest contains invalid JSON"
            ) from exc
        if not isinstance(manifest, dict) or not isinstance(authorization, dict):
            raise ConfigurationCorrupted(
                "tree execution manifest JSON must contain objects"
            )
        manifest_digest = str(row["manifest_digest"]).lower()
        authorization_digest = str(row["authorization_digest"]).lower()
        if self._json_digest(manifest) != manifest_digest:
            raise ConfigurationCorrupted(
                "tree execution manifest digest does not match its content"
            )
        if self._json_digest(authorization) != authorization_digest:
            raise ConfigurationCorrupted(
                "tree authorization digest does not match its content"
            )
        if manifest_digest != str(execution["manifest_digest"]).lower():
            raise ConfigurationCorrupted(
                "manifest digest does not match the durable execution identity"
            )
        try:
            computed_authorization_digest = (
                self._validate_manifest_and_authorization(
                    manifest=manifest,
                    authorization=authorization,
                    manifest_digest=manifest_digest,
                    tree_id=str(execution["tree_id"]),
                    authorization_id=str(execution["authorization_id"]),
                    workspace_id=str(execution["workspace_id"]),
                    reference_id=str(execution["reference_id"]),
                    analysis_id=str(execution["analysis_id"]),
                    direction=str(execution["direction"]),
                    root_relative_path=str(execution["root_relative_path"]),
                    source_root_id=str(execution["source_root_id"]),
                    source_root_path=str(execution["source_root_path"]),
                    destination_root_id=str(execution["destination_root_id"]),
                    destination_root_path=str(
                        execution["destination_root_path"]
                    ),
                    rules_revision_id=str(execution["rules_revision_id"]),
                    master_capture_id=str(execution["master_capture_id"]),
                    reference_capture_id=str(
                        execution["reference_capture_id"]
                    ),
                )
            )
        except ValidationError as exc:
            raise ConfigurationCorrupted(
                "tree manifest or authorization contradicts the durable identity"
            ) from exc
        if computed_authorization_digest != authorization_digest:
            raise ConfigurationCorrupted(
                "tree authorization digest does not match the durable identity"
            )
        context_checks = {
            "workspace_id": str(execution["workspace_id"]),
            "reference_id": str(execution["reference_id"]),
            "analysis_id": str(execution["analysis_id"]),
            "direction": str(execution["direction"]),
            "root_relative_path": str(execution["root_relative_path"]),
            "source_root_id": str(execution["source_root_id"]),
            "source_root_path": str(execution["source_root_path"]),
            "destination_root_id": str(execution["destination_root_id"]),
            "destination_root_path": str(execution["destination_root_path"]),
            "master_capture_id": str(execution["master_capture_id"]),
            "reference_capture_id": str(
                execution["reference_capture_id"]
            ),
            "rules_revision_id": str(execution["rules_revision_id"]),
        }
        for key, expected in context_checks.items():
            if str(manifest.get(key, "")) != expected:
                raise ConfigurationCorrupted(
                    f"tree manifest contradicts durable {key}"
                )
        return TreeExecutionManifestDTO(
            execution_id=execution_id,
            manifest=manifest,
            authorization=authorization,
            manifest_digest=manifest_digest,
            authorization_digest=authorization_digest,
            created_at=str(row["created_at"] or ""),
        )

    def list_tree_executions(self) -> tuple[TreeExecutionIdentityDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                "SELECT * FROM tree_execution ORDER BY created_at, execution_id"
            ).fetchall()
        return tuple(self._row_to_tree_execution(row) for row in rows)

    def list_tree_destination_locks(
        self,
    ) -> tuple[TreeDestinationLockDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT * FROM tree_destination_lock
                ORDER BY normalized_path
                """
            ).fetchall()
        return tuple(self._row_to_tree_lock(row) for row in rows)

    def get_tree_destination_lock(
        self, normalized_path: str,
    ) -> TreeDestinationLockDTO:
        normalized = normalize_destination_path(normalized_path)
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM tree_destination_lock WHERE normalized_path = ?",
                (normalized,),
            ).fetchone()
        if row is None:
            raise NotFound(f"tree destination lock not found: {normalized}")
        return self._row_to_tree_lock(row)

    def mark_tree_execution_verifying(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
    ) -> TreeExecutionIdentityDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                connection.execute(
                    """
                    UPDATE tree_execution
                    SET state = 'VERIFYING', updated_at = ?, heartbeat_at = ?
                    WHERE execution_id = ?
                    """,
                    (now, now, execution_id),
                )
                row = connection.execute(
                    "SELECT * FROM tree_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
        return self._row_to_tree_execution(row)

    def validate_tree_execution_authority(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
    ) -> TreeExecutionIdentityDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            execution = connection.execute(
                "SELECT * FROM tree_execution WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
            lock = connection.execute(
                "SELECT * FROM tree_destination_lock WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        if execution is None:
            raise NotFound(f"tree execution not found: {execution_id}")
        if lock is None:
            raise Conflict("tree execution has no destination lock")
        if (
            str(execution["state"]) != TreeExecutionDurableState.ACTIVE.value
            or str(execution["recovery_state"]) != TreeRecoveryState.NONE.value
        ):
            raise Conflict("tree execution is not active")
        if (
            str(execution["process_instance_id"]) != process_instance_id
            or str(lock["process_instance_id"]) != process_instance_id
        ):
            raise Conflict("tree execution owner instance does not match")
        if (
            int(execution["fencing_token"]) != int(fencing_token)
            or int(lock["fencing_token"]) != int(fencing_token)
        ):
            raise Conflict("tree execution fencing token is stale")
        if str(lock["state"]) != TreeDestinationLockState.ACTIVE.value:
            raise Conflict("tree destination lock is not active")
        manifest = connection.execute(
            "SELECT 1 FROM tree_execution_manifest WHERE execution_id = ?",
            (execution_id,),
        ).fetchone()
        if manifest is None:
            raise Conflict("tree execution manifest is unavailable")
        return self._row_to_tree_execution(execution)

    def renew_tree_execution(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
    ) -> TreeExecutionIdentityDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                execution = connection.execute(
                    "SELECT * FROM tree_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                lock = connection.execute(
                    "SELECT * FROM tree_destination_lock WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                if execution is None:
                    raise NotFound(f"tree execution not found: {execution_id}")
                if lock is None:
                    raise Conflict("tree execution has no destination lock")
                if (
                    str(execution["state"])
                    != TreeExecutionDurableState.ACTIVE.value
                    or str(execution["recovery_state"])
                    != TreeRecoveryState.NONE.value
                ):
                    raise Conflict("tree execution is not active")
                if (
                    str(execution["process_instance_id"])
                    != process_instance_id
                    or str(lock["process_instance_id"])
                    != process_instance_id
                ):
                    raise Conflict("tree execution owner instance does not match")
                if (
                    int(execution["fencing_token"]) != int(fencing_token)
                    or int(lock["fencing_token"]) != int(fencing_token)
                ):
                    raise Conflict("tree execution fencing token is stale")
                if str(lock["state"]) != TreeDestinationLockState.ACTIVE.value:
                    raise Conflict("tree destination lock is not active")
                connection.execute(
                    """
                    UPDATE tree_execution
                    SET heartbeat_at = ?, updated_at = ?
                    WHERE execution_id = ?
                    """,
                    (now, now, execution_id),
                )
                connection.execute(
                    """
                    UPDATE tree_destination_lock SET heartbeat_at = ?
                    WHERE normalized_path = ?
                    """,
                    (now, lock["normalized_path"]),
                )
                connection.execute(
                    """
                    UPDATE process_instance SET heartbeat_at = ?
                    WHERE instance_id = ?
                    """,
                    (now, process_instance_id),
                )
                row = connection.execute(
                    "SELECT * FROM tree_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
        return self._row_to_tree_execution(row)

    def mark_expired_tree_locks(
        self,
        timeout_seconds: float,
        *,
        now: str | None = None,
    ) -> tuple[TreeDestinationLockDTO, ...]:
        timeout = float(timeout_seconds)
        if timeout < 0:
            raise ValueError("timeout_seconds must be non-negative")
        current = self._parse_time(now or self._now())
        cutoff = current - timedelta(seconds=timeout)
        expired: list[TreeDestinationLockDTO] = []
        update_time = current.isoformat(timespec="seconds")
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                rows = connection.execute(
                    """
                    SELECT * FROM tree_destination_lock
                    WHERE state = 'ACTIVE'
                    ORDER BY normalized_path
                    """
                ).fetchall()
                for row in rows:
                    try:
                        heartbeat = self._parse_time(row["heartbeat_at"])
                    except (TypeError, ValueError):
                        heartbeat = cutoff - timedelta(seconds=1)
                    if heartbeat > cutoff:
                        continue
                    connection.execute(
                        """
                        UPDATE tree_destination_lock
                        SET state = 'RECOVERY_REQUIRED'
                        WHERE normalized_path = ?
                          AND execution_id = ?
                          AND state = 'ACTIVE'
                        """,
                        (row["normalized_path"], row["execution_id"]),
                    )
                    connection.execute(
                        """
                        UPDATE tree_execution
                        SET recovery_state = 'REVIEW_REQUIRED',
                            updated_at = ?
                        WHERE execution_id = ?
                        """,
                        (update_time, row["execution_id"]),
                    )
                    updated = connection.execute(
                        """
                        SELECT * FROM tree_destination_lock
                        WHERE normalized_path = ?
                        """,
                        (row["normalized_path"],),
                    ).fetchone()
                    if updated is not None:
                        expired.append(self._row_to_tree_lock(updated))
        return tuple(expired)

    def release_tree_destination_lock(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
    ) -> TreeDestinationLockDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                lock = connection.execute(
                    "SELECT * FROM tree_destination_lock WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                if lock is None:
                    raise NotFound(
                        f"tree destination lock not found: {execution_id}"
                    )
                if (
                    str(lock["process_instance_id"]) != process_instance_id
                    or int(lock["fencing_token"]) != int(fencing_token)
                ):
                    raise Conflict("tree destination lock owner or fence changed")
                if str(lock["state"]) == TreeDestinationLockState.RELEASED.value:
                    return self._row_to_tree_lock(lock)
                execution = connection.execute(
                    "SELECT * FROM tree_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                if execution is None:
                    raise NotFound(f"tree execution not found: {execution_id}")
                if (
                    str(execution["recovery_state"])
                    != TreeRecoveryState.NONE.value
                ):
                    raise Conflict("tree execution requires recovery")
                if str(lock["state"]) != TreeDestinationLockState.ACTIVE.value:
                    raise Conflict("tree destination lock is not releasable")
                final = connection.execute(
                    "SELECT * FROM tree_execution_final_result "
                    "WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                if final is not None:
                    final_release = str(final["release_state"])
                    if final_release == TreeFinalReleaseState.RELEASED.value:
                        return self._row_to_tree_lock(lock)
                    if final_release != TreeFinalReleaseState.PENDING.value:
                        raise Conflict(
                            "tree final result does not permit lock release"
                        )
                    if (
                        str(final["state"]) != "SUCCEEDED"
                        or str(final["verification_state"]) != "VALID"
                        or str(final["consistency_state"]) != "VALID"
                    ):
                        raise Conflict(
                            "tree final result is not verified successfully"
                        )
                connection.execute(
                    """
                    UPDATE tree_destination_lock
                    SET state = 'RELEASED', released_at = ?, heartbeat_at = ?
                    WHERE normalized_path = ?
                    """,
                    (now, now, lock["normalized_path"]),
                )
                connection.execute(
                    """
                    UPDATE tree_execution
                    SET state = 'CLOSED', updated_at = ?, heartbeat_at = ?
                    WHERE execution_id = ?
                    """,
                    (now, now, execution_id),
                )
                connection.execute(
                    """
                    UPDATE tree_execution_final_result
                    SET release_state = 'RELEASED', closed_at = ?
                    WHERE execution_id = ?
                    """,
                    (now, execution_id),
                )
                updated = connection.execute(
                    "SELECT * FROM tree_destination_lock WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
        return self._row_to_tree_lock(updated)

    @staticmethod
    def _paths_overlap(first: str, second: str) -> bool:
        if first == second:
            return True
        try:
            common = os.path.commonpath((first, second))
        except ValueError:
            return False
        return common == first or common == second

    @staticmethod
    def _compact_json(value: dict) -> str:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )

    @classmethod
    def _json_digest(cls, value: dict) -> str:
        return hashlib.sha256(
            cls._compact_json(value).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _parse_time(value: str) -> datetime:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _validate_manifest_and_authorization(
        cls,
        *,
        manifest: dict,
        authorization: dict,
        manifest_digest: str,
        tree_id: str,
        authorization_id: str,
        workspace_id: str,
        reference_id: str,
        analysis_id: str,
        direction: str,
        root_relative_path: str,
        source_root_id: str,
        source_root_path: str,
        destination_root_id: str,
        destination_root_path: str,
        rules_revision_id: str,
        master_capture_id: str,
        reference_capture_id: str,
    ) -> str:
        if not isinstance(manifest, dict) or not isinstance(authorization, dict):
            raise ValidationError(
                "manifest and authorization must be JSON objects"
            )
        if cls._json_digest(manifest) != manifest_digest:
            raise ValidationError(
                "manifest digest does not match the canonical manifest"
            )
        expected = {
            "tree_id": str(tree_id),
            "manifest_digest": manifest_digest,
            "authorization_id": str(authorization_id),
            "workspace_id": str(workspace_id),
            "reference_id": str(reference_id),
            "analysis_id": str(analysis_id),
            "direction": str(direction),
            "root_relative_path": str(root_relative_path),
            "source_root_id": str(source_root_id),
            "source_root_path": str(source_root_path),
            "destination_root_id": str(destination_root_id),
            "destination_root_path": str(destination_root_path),
            "rules_revision_id": str(rules_revision_id),
            "master_capture_id": str(master_capture_id),
            "reference_capture_id": str(reference_capture_id),
        }
        for key, value in expected.items():
            if str(authorization.get(key, "")) != value:
                raise ValidationError(
                    f"authorization snapshot does not match {key}"
                )
        return cls._json_digest(authorization)

    @staticmethod
    def _row_to_process_instance(row: sqlite3.Row) -> ProcessInstanceDTO:
        return ProcessInstanceDTO(
            instance_id=str(row["instance_id"]),
            process_id=int(row["process_id"]),
            started_at=str(row["started_at"]),
            heartbeat_at=str(row["heartbeat_at"]),
        )

    @staticmethod
    def _row_to_tree_execution(row: sqlite3.Row) -> TreeExecutionIdentityDTO:
        try:
            state = TreeExecutionDurableState(str(row["state"]))
            recovery = TreeRecoveryState(str(row["recovery_state"]))
        except ValueError as exc:
            raise ConfigurationCorrupted(
                "tree execution contains an invalid state"
            ) from exc
        return TreeExecutionIdentityDTO(
            execution_id=str(row["execution_id"]),
            process_instance_id=str(row["process_instance_id"]),
            workspace_id=str(row["workspace_id"]),
            reference_id=str(row["reference_id"]),
            workspace_revision_id=str(row["workspace_revision_id"]),
            analysis_id=str(row["analysis_id"]),
            tree_id=str(row["tree_id"]),
            manifest_digest=str(row["manifest_digest"]),
            authorization_id=str(row["authorization_id"]),
            direction=str(row["direction"]),
            root_relative_path=str(row["root_relative_path"]),
            source_root_id=str(row["source_root_id"]),
            source_root_path=str(row["source_root_path"]),
            source_device=int(row["source_device"]),
            source_inode=int(row["source_inode"]),
            destination_root_id=str(row["destination_root_id"]),
            destination_root_path=str(row["destination_root_path"]),
            destination_device=int(row["destination_device"]),
            destination_inode=int(row["destination_inode"]),
            rules_revision_id=str(row["rules_revision_id"]),
            master_capture_id=str(row["master_capture_id"]),
            reference_capture_id=str(row["reference_capture_id"]),
            state=state,
            recovery_state=recovery,
            fencing_token=int(row["fencing_token"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            heartbeat_at=str(row["heartbeat_at"]),
        )

    @staticmethod
    def _row_to_tree_lock(row: sqlite3.Row) -> TreeDestinationLockDTO:
        try:
            state = TreeDestinationLockState(str(row["state"]))
        except ValueError as exc:
            raise ConfigurationCorrupted(
                "tree destination lock contains an invalid state"
            ) from exc
        return TreeDestinationLockDTO(
            normalized_path=str(row["normalized_path"]),
            execution_id=str(row["execution_id"]),
            process_instance_id=str(row["process_instance_id"]),
            fencing_token=int(row["fencing_token"]),
            state=state,
            acquired_at=str(row["acquired_at"]),
            heartbeat_at=str(row["heartbeat_at"]),
            released_at=str(row["released_at"] or ""),
        )

    # -- durable directory units ---------------------------------------
    def record_tree_directory_intent(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        relative_path: str,
        role: str,
    ) -> TreeDirectoryUnitDTO:
        allowed_roles = {
            "ROOT", "STRUCTURAL_DIRECTORY", "EMPTY_DIRECTORY",
        }
        if role not in allowed_roles:
            raise ValidationError(f"invalid directory role: {role}")
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                existing = connection.execute(
                    """
                    SELECT 1 FROM tree_directory_unit
                    WHERE execution_id = ? AND relative_path = ?
                    """,
                    (execution_id, relative_path),
                ).fetchone()
                if existing is not None:
                    raise Conflict(
                        "directory unit already exists for execution: "
                        f"{relative_path}"
                    )
                try:
                    connection.execute(
                        """
                        INSERT INTO tree_directory_unit(
                            unit_id, execution_id, relative_path, role,
                            state, intent_state, effect_state,
                            verification_state, cleanup_state,
                            device, inode, mode, detail, intent_at
                        ) VALUES (?, ?, ?, ?, 'INTENT_RECORDED', 'RECORDED',
                                  'NOT_OBSERVED', 'PENDING', 'NOT_REQUIRED',
                                  0, 0, 0, '', ?)
                        """,
                        (
                            unit_id, execution_id, relative_path, role, now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise Conflict(
                        f"directory unit id already exists: {unit_id}"
                    ) from exc
                row = connection.execute(
                    "SELECT * FROM tree_directory_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_directory_unit(row)

    def record_tree_directory_observed(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        device: int,
        inode: int,
        mode: int = 0,
        detail: str = "",
    ) -> TreeDirectoryUnitDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._directory_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["state"]) != (
                    TreeDirectoryUnitState.INTENT_RECORDED.value
                ):
                    raise Conflict(
                        "directory effect cannot be observed from its current state"
                    )
                if int(device) <= 0 or int(inode) <= 0:
                    raise ValidationError(
                        "directory observation requires physical identity"
                    )
                connection.execute(
                    """
                    UPDATE tree_directory_unit
                    SET state = 'EFFECT_OBSERVED', effect_state = 'OBSERVED',
                        device = ?, inode = ?, mode = ?, detail = ?,
                        observed_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (
                        int(device), int(inode), int(mode), detail, now,
                        execution_id, unit_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM tree_directory_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_directory_unit(row)

    def confirm_tree_directory(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        detail: str = "",
    ) -> TreeDirectoryUnitDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._directory_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["state"]) != (
                    TreeDirectoryUnitState.EFFECT_OBSERVED.value
                ):
                    raise Conflict(
                        "directory creation cannot be confirmed from its current state"
                    )
                connection.execute(
                    """
                    UPDATE tree_directory_unit
                    SET state = 'CONFIRMED', verification_state = 'VALID',
                        detail = ?, confirmed_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (detail, now, execution_id, unit_id),
                )
                row = connection.execute(
                    "SELECT * FROM tree_directory_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_directory_unit(row)

    def record_tree_directory_failure(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        state: str,
        effect_state: str,
        verification_state: str,
        detail: str,
        *,
        device: int = 0,
        inode: int = 0,
        mode: int = 0,
    ) -> TreeDirectoryUnitDTO:
        try:
            unit_state = TreeDirectoryUnitState(state)
            unit_effect = TreeDirectoryEffectState(effect_state)
            unit_verification = TreeDirectoryVerificationState(
                verification_state
            )
        except ValueError as exc:
            raise ValidationError("invalid directory failure state") from exc
        if unit_state is TreeDirectoryUnitState.CONFIRMED:
            raise ValidationError("failure state cannot be CONFIRMED")
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                self._directory_unit_row_locked(
                    connection, execution_id, unit_id
                )
                observed_at = (
                    now if unit_effect in {
                        TreeDirectoryEffectState.OBSERVED,
                        TreeDirectoryEffectState.AMBIGUOUS,
                    } else None
                )
                connection.execute(
                    """
                    UPDATE tree_directory_unit
                    SET state = ?, effect_state = ?, verification_state = ?,
                        detail = ?, device = ?, inode = ?, mode = ?,
                        observed_at = COALESCE(observed_at, ?)
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (
                        unit_state.value, unit_effect.value,
                        unit_verification.value, detail, int(device),
                        int(inode), int(mode), observed_at, execution_id,
                        unit_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM tree_directory_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_directory_unit(row)

    def record_tree_directory_cleanup_intent(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
    ) -> TreeDirectoryUnitDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._directory_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["state"]) != (
                    TreeDirectoryUnitState.CONFIRMED.value
                ):
                    raise Conflict(
                        "only a confirmed session directory can be cleaned"
                    )
                cleanup = str(unit["cleanup_state"])
                if cleanup == TreeDirectoryCleanupState.CLEANUP_INTENT_RECORDED.value:
                    return self._row_to_tree_directory_unit(unit)
                if cleanup != TreeDirectoryCleanupState.NOT_REQUIRED.value:
                    raise Conflict(
                        "directory cleanup is already resolved"
                    )
                connection.execute(
                    """
                    UPDATE tree_directory_unit
                    SET cleanup_state = 'CLEANUP_INTENT_RECORDED',
                        cleanup_intent_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (now, execution_id, unit_id),
                )
                row = connection.execute(
                    "SELECT * FROM tree_directory_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_directory_unit(row)

    def record_tree_directory_cleanup_result(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        cleanup_state: str,
        detail: str = "",
    ) -> TreeDirectoryUnitDTO:
        try:
            cleanup = TreeDirectoryCleanupState(cleanup_state)
        except ValueError as exc:
            raise ValidationError("invalid directory cleanup state") from exc
        if cleanup not in {
            TreeDirectoryCleanupState.CLEANED_CONFIRMED,
            TreeDirectoryCleanupState.CLEANUP_FAILED,
            TreeDirectoryCleanupState.CLEANUP_AMBIGUOUS,
        }:
            raise ValidationError("invalid terminal cleanup state")
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._directory_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["cleanup_state"]) != (
                    TreeDirectoryCleanupState.CLEANUP_INTENT_RECORDED.value
                ):
                    raise Conflict(
                        "directory cleanup result requires a cleanup intent"
                    )
                connection.execute(
                    """
                    UPDATE tree_directory_unit
                    SET cleanup_state = ?, detail = ?,
                        cleanup_completed_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (cleanup.value, detail, now, execution_id, unit_id),
                )
                row = connection.execute(
                    "SELECT * FROM tree_directory_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_directory_unit(row)

    def get_tree_directory_unit(
        self, execution_id: str, unit_id: str,
    ) -> TreeDirectoryUnitDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                """
                SELECT * FROM tree_directory_unit
                WHERE execution_id = ? AND unit_id = ?
                """,
                (execution_id, unit_id),
            ).fetchone()
        if row is None:
            raise NotFound(f"tree directory unit not found: {unit_id}")
        return self._row_to_tree_directory_unit(row)

    def list_tree_directory_units(
        self, execution_id: str,
    ) -> tuple[TreeDirectoryUnitDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT * FROM tree_directory_unit
                WHERE execution_id = ? ORDER BY relative_path, unit_id
                """,
                (execution_id,),
            ).fetchall()
        return tuple(
            self._row_to_tree_directory_unit(row) for row in rows
        )

    def _assert_tree_authority_locked(
        self,
        connection: sqlite3.Connection,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
    ) -> None:
        execution = connection.execute(
            "SELECT * FROM tree_execution WHERE execution_id = ?",
            (execution_id,),
        ).fetchone()
        lock = connection.execute(
            "SELECT * FROM tree_destination_lock WHERE execution_id = ?",
            (execution_id,),
        ).fetchone()
        if execution is None:
            raise NotFound(f"tree execution not found: {execution_id}")
        if lock is None:
            raise Conflict("tree execution has no destination lock")
        if (
            str(execution["state"]) != TreeExecutionDurableState.ACTIVE.value
            or str(execution["recovery_state"]) != TreeRecoveryState.NONE.value
        ):
            raise Conflict("tree execution is not active")
        if (
            str(execution["process_instance_id"]) != process_instance_id
            or str(lock["process_instance_id"]) != process_instance_id
        ):
            raise Conflict("tree execution owner instance does not match")
        if (
            int(execution["fencing_token"]) != int(fencing_token)
            or int(lock["fencing_token"]) != int(fencing_token)
        ):
            raise Conflict("tree execution fencing token is stale")
        if str(lock["state"]) != TreeDestinationLockState.ACTIVE.value:
            raise Conflict("tree destination lock is not active")
        manifest = connection.execute(
            "SELECT 1 FROM tree_execution_manifest WHERE execution_id = ?",
            (execution_id,),
        ).fetchone()
        if manifest is None:
            raise Conflict("tree execution manifest is unavailable")

    def _assert_tree_finalization_authority_locked(
        self,
        connection: sqlite3.Connection,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
    ) -> None:
        execution = connection.execute(
            "SELECT * FROM tree_execution WHERE execution_id = ?",
            (execution_id,),
        ).fetchone()
        lock = connection.execute(
            "SELECT * FROM tree_destination_lock WHERE execution_id = ?",
            (execution_id,),
        ).fetchone()
        if execution is None:
            raise NotFound(f"tree execution not found: {execution_id}")
        if lock is None:
            raise Conflict("tree execution has no destination lock")
        if str(execution["state"]) not in {
            TreeExecutionDurableState.ACTIVE.value,
            TreeExecutionDurableState.VERIFYING.value,
        } or str(execution["recovery_state"]) != TreeRecoveryState.NONE.value:
            raise Conflict("tree execution is not finalizable")
        if (
            str(execution["process_instance_id"]) != process_instance_id
            or str(lock["process_instance_id"]) != process_instance_id
            or int(execution["fencing_token"]) != int(fencing_token)
            or int(lock["fencing_token"]) != int(fencing_token)
        ):
            raise Conflict("tree execution owner or fencing token changed")
        if str(lock["state"]) != TreeDestinationLockState.ACTIVE.value:
            raise Conflict("tree destination lock is not active")
        if connection.execute(
            "SELECT 1 FROM tree_execution_manifest WHERE execution_id = ?",
            (execution_id,),
        ).fetchone() is None:
            raise Conflict("tree execution manifest is unavailable")

    @staticmethod
    def _directory_unit_row_locked(
        connection: sqlite3.Connection,
        execution_id: str,
        unit_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT * FROM tree_directory_unit
            WHERE execution_id = ? AND unit_id = ?
            """,
            (execution_id, unit_id),
        ).fetchone()
        if row is None:
            raise NotFound(f"tree directory unit not found: {unit_id}")
        return row

    @staticmethod
    def _row_to_tree_directory_unit(row: sqlite3.Row) -> TreeDirectoryUnitDTO:
        try:
            state = TreeDirectoryUnitState(str(row["state"]))
            intent = TreeDirectoryIntentState(str(row["intent_state"]))
            effect = TreeDirectoryEffectState(str(row["effect_state"]))
            verification = TreeDirectoryVerificationState(
                str(row["verification_state"])
            )
            cleanup = TreeDirectoryCleanupState(str(row["cleanup_state"]))
        except ValueError as exc:
            raise ConfigurationCorrupted(
                "tree directory unit contains an invalid state"
            ) from exc
        return TreeDirectoryUnitDTO(
            unit_id=str(row["unit_id"]),
            execution_id=str(row["execution_id"]),
            relative_path=str(row["relative_path"]),
            role=str(row["role"]),
            state=state,
            intent_state=intent,
            effect_state=effect,
            verification_state=verification,
            cleanup_state=cleanup,
            device=int(row["device"]),
            inode=int(row["inode"]),
            mode=int(row["mode"]),
            detail=str(row["detail"]),
            intent_at=str(row["intent_at"]),
            observed_at=str(row["observed_at"] or ""),
            confirmed_at=str(row["confirmed_at"] or ""),
            cleanup_intent_at=str(row["cleanup_intent_at"] or ""),
            cleanup_completed_at=str(
                row["cleanup_completed_at"] or ""
            ),
        )

    # -- durable file units --------------------------------------------
    def record_tree_file_intent(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        operation_id: str,
        relative_path: str,
        operation_kind: str,
        direction: str,
        expected_hash: str,
        *,
        source_device: int = 0,
        source_inode: int = 0,
    ) -> TreeFileUnitDTO:
        expected_hash = str(expected_hash or "").lower()
        if not self._is_sha256(expected_hash):
            raise ValidationError("file unit requires a valid expected hash")
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                if connection.execute(
                    """
                    SELECT 1 FROM tree_file_unit
                    WHERE execution_id = ? AND relative_path = ?
                    """,
                    (execution_id, relative_path),
                ).fetchone() is not None:
                    raise Conflict(
                        "file unit already exists for execution: "
                        f"{relative_path}"
                    )
                try:
                    connection.execute(
                        """
                        INSERT INTO tree_file_unit(
                            unit_id, execution_id, relative_path,
                            operation_id, operation_kind, direction,
                            expected_hash, state, intent_state,
                            publication_state, verification_state,
                            source_device, source_inode, detail, intent_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'INTENT_RECORDED',
                                  'RECORDED', 'NOT_STARTED', 'PENDING',
                                  ?, ?, '', ?)
                        """,
                        (
                            unit_id, execution_id, relative_path,
                            operation_id, operation_kind, direction,
                            expected_hash, int(source_device),
                            int(source_inode), now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise Conflict(
                        f"file unit id already exists: {unit_id}"
                    ) from exc
                row = connection.execute(
                    "SELECT * FROM tree_file_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_file_unit(row)

    def record_tree_file_individual_link(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        individual_intent_id: str,
    ) -> TreeFileUnitDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._file_unit_row_locked(
                    connection, execution_id, unit_id
                )
                current_link = str(unit["individual_intent_id"] or "")
                if current_link:
                    if current_link == individual_intent_id:
                        return self._row_to_tree_file_unit(unit)
                    raise Conflict("file unit is already linked to another intent")
                intent = connection.execute(
                    "SELECT * FROM operation_intents WHERE intent_id = ?",
                    (individual_intent_id,),
                ).fetchone()
                if intent is None:
                    raise NotFound(
                        f"individual intent not found: {individual_intent_id}"
                    )
                if (
                    str(intent["tree_execution_id"] or "") != execution_id
                    or str(intent["tree_unit_id"] or "") != unit_id
                ):
                    raise Conflict(
                        "individual intent tree link does not match the unit"
                    )
                try:
                    intent_preconditions = json.loads(
                        intent["preconditions"] or "{}"
                    )
                except (TypeError, ValueError) as exc:
                    raise Conflict(
                        "individual intent preconditions are invalid"
                    ) from exc
                intent_direction = str(
                    (intent_preconditions or {}).get("direction", "") or ""
                )
                if (
                    str(intent["operation_id"]) != str(unit["operation_id"])
                    or str(intent["relative_path"])
                    != str(unit["relative_path"])
                    or str(intent["operation_kind"])
                    != str(unit["operation_kind"])
                    or (
                        intent_direction
                        and intent_direction != str(unit["direction"])
                    )
                ):
                    raise Conflict(
                        "individual intent does not match the unit operation"
                    )
                try:
                    connection.execute(
                        """
                        UPDATE tree_file_unit
                        SET individual_intent_id = ?,
                            state = 'INDIVIDUAL_INTENT_LINKED',
                            publication_state = 'INDIVIDUAL_LINKED',
                            individual_linked_at = ?
                        WHERE execution_id = ? AND unit_id = ?
                        """,
                        (
                            individual_intent_id, now, execution_id, unit_id,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise Conflict(
                        "individual intent is already linked to another unit"
                    ) from exc
                row = connection.execute(
                    "SELECT * FROM tree_file_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_file_unit(row)

    def record_tree_file_publication(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        published_hash: str,
        *,
        destination_device: int,
        destination_inode: int,
        detail: str = "",
    ) -> TreeFileUnitDTO:
        published_hash = str(published_hash or "").lower()
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._file_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["state"]) != (
                    TreeFileUnitState.INDIVIDUAL_INTENT_LINKED.value
                ):
                    raise Conflict(
                        "file publication cannot be observed from current state"
                    )
                if published_hash != str(unit["expected_hash"]).lower():
                    raise ValidationError(
                        "published hash does not match the expected manifest hash"
                    )
                if int(destination_device) <= 0 or int(destination_inode) <= 0:
                    raise ValidationError(
                        "published file requires physical identity"
                    )
                connection.execute(
                    """
                    UPDATE tree_file_unit
                    SET state = 'PUBLICATION_OBSERVED',
                        publication_state = 'PUBLISHED',
                        published_hash = ?, destination_device = ?,
                        destination_inode = ?, detail = ?, published_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (
                        published_hash, int(destination_device),
                        int(destination_inode), detail, now, execution_id,
                        unit_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM tree_file_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_file_unit(row)

    def confirm_tree_file_unit(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        detail: str = "",
    ) -> TreeFileUnitDTO:
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._file_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["state"]) != (
                    TreeFileUnitState.PUBLICATION_OBSERVED.value
                ):
                    raise Conflict(
                        "file unit cannot be confirmed from current state"
                    )
                intent_id = str(unit["individual_intent_id"] or "")
                if not intent_id:
                    raise Conflict("file unit has no individual intent")
                if not self._individual_publication_confirmed(
                    connection, intent_id
                ):
                    raise Conflict(
                        "individual journal does not confirm publication"
                    )
                connection.execute(
                    """
                    UPDATE tree_file_unit
                    SET state = 'CONFIRMED', verification_state = 'VALID',
                        detail = ?, verified_at = ?, confirmed_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (detail, now, now, execution_id, unit_id),
                )
                row = connection.execute(
                    "SELECT * FROM tree_file_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_file_unit(row)

    def record_tree_file_deletion(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        individual_intent_id: str,
        *,
        destination_device: int,
        destination_inode: int,
        destination_size: int,
        expected_hash: str,
        detail: str = "",
    ) -> TreeFileUnitDTO:
        expected_hash = str(expected_hash or "").lower()
        if not self._is_sha256(expected_hash):
            raise ValidationError("deletion requires a valid expected hash")
        if int(destination_device) <= 0 or int(destination_inode) <= 0:
            raise ValidationError("deletion requires destination identity")
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._file_unit_row_locked(
                    connection, execution_id, unit_id
                )
                if str(unit["operation_kind"]) != "DELETE":
                    raise Conflict("file unit is not a DELETE operation")
                if str(unit["state"]) == TreeFileUnitState.DELETED.value:
                    return self._row_to_tree_file_unit(unit)
                if str(unit["individual_intent_id"] or "") != individual_intent_id:
                    raise Conflict("deletion intent link does not match the unit")
                intent = connection.execute(
                    "SELECT * FROM operation_intents WHERE intent_id = ?",
                    (individual_intent_id,),
                ).fetchone()
                if intent is None or str(intent["status"]) != "SUCCEEDED":
                    raise Conflict("individual deletion intent is not successful")
                phases = {
                    str(row["phase"])
                    for row in connection.execute(
                        "SELECT phase FROM operation_evidence WHERE intent_id = ?",
                        (individual_intent_id,),
                    ).fetchall()
                }
                if "DELETED" not in phases:
                    raise Conflict("individual journal does not confirm deletion")
                connection.execute(
                    """
                    UPDATE tree_file_unit
                    SET state = 'DELETED', publication_state = 'DELETED',
                        verification_state = 'VALID', detail = ?,
                        published_hash = ?,
                        destination_device = ?, destination_inode = ?,
                        published_at = ?, verified_at = ?, confirmed_at = ?
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (
                        detail, expected_hash, int(destination_device),
                        int(destination_inode), now, now, now,
                        execution_id, unit_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM tree_file_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_file_unit(row)

    def record_tree_file_failure(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        unit_id: str,
        state: str,
        publication_state: str,
        verification_state: str,
        detail: str,
        *,
        individual_intent_id: str = "",
        published_hash: str = "",
        destination_device: int = 0,
        destination_inode: int = 0,
    ) -> TreeFileUnitDTO:
        try:
            unit_state = TreeFileUnitState(state)
            publication = TreeFilePublicationState(publication_state)
            verification = TreeFileVerificationState(verification_state)
        except ValueError as exc:
            raise ValidationError("invalid file unit failure state") from exc
        if unit_state is TreeFileUnitState.CONFIRMED:
            raise ValidationError("failure state cannot be CONFIRMED")
        now = self._now()
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                unit = self._file_unit_row_locked(
                    connection, execution_id, unit_id
                )
                existing_link = str(unit["individual_intent_id"] or "")
                if (
                    individual_intent_id
                    and existing_link
                    and individual_intent_id != existing_link
                ):
                    raise Conflict("file unit link cannot be replaced")
                connection.execute(
                    """
                    UPDATE tree_file_unit
                    SET state = ?, publication_state = ?,
                        verification_state = ?, detail = ?,
                        individual_intent_id = COALESCE(
                            individual_intent_id, ?
                        ),
                        published_hash = COALESCE(NULLIF(?, ''), published_hash),
                        destination_device = ?,
                        destination_inode = ?,
                        published_at = COALESCE(published_at, ?)
                    WHERE execution_id = ? AND unit_id = ?
                    """,
                    (
                        unit_state.value, publication.value,
                        verification.value, detail, individual_intent_id or None,
                        published_hash, int(destination_device),
                        int(destination_inode),
                        now if publication in {
                            TreeFilePublicationState.PUBLISHED,
                            TreeFilePublicationState.AMBIGUOUS,
                        } else None,
                        execution_id, unit_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM tree_file_unit WHERE unit_id = ?",
                    (unit_id,),
                ).fetchone()
        return self._row_to_tree_file_unit(row)

    def get_tree_file_unit(
        self, execution_id: str, unit_id: str,
    ) -> TreeFileUnitDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                """
                SELECT * FROM tree_file_unit
                WHERE execution_id = ? AND unit_id = ?
                """,
                (execution_id, unit_id),
            ).fetchone()
        if row is None:
            raise NotFound(f"tree file unit not found: {unit_id}")
        return self._row_to_tree_file_unit(row)

    def list_tree_file_units(
        self, execution_id: str,
    ) -> tuple[TreeFileUnitDTO, ...]:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            rows = connection.execute(
                """
                SELECT * FROM tree_file_unit
                WHERE execution_id = ? ORDER BY relative_path, unit_id
                """,
                (execution_id,),
            ).fetchall()
        return tuple(self._row_to_tree_file_unit(row) for row in rows)

    def validate_tree_file_units(
        self, execution_id: str,
    ) -> tuple[str, ...]:
        """Check DB-level consistency between tree units and individual intents."""
        problems: list[str] = []
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            units = connection.execute(
                """
                SELECT * FROM tree_file_unit
                WHERE execution_id = ? ORDER BY relative_path, unit_id
                """,
                (execution_id,),
            ).fetchall()
            intents = connection.execute(
                """
                SELECT * FROM operation_intents
                WHERE tree_execution_id = ?
                ORDER BY intent_id
                """,
                (execution_id,),
            ).fetchall()
        by_unit = {str(row["unit_id"]): row for row in units}
        by_intent = {str(row["intent_id"]): row for row in intents}
        for row in units:
            unit_id = str(row["unit_id"])
            intent_id = str(row["individual_intent_id"] or "")
            state = str(row["state"])
            if state == TreeFileUnitState.CONFIRMED.value and not intent_id:
                problems.append(f"confirmed unit has no individual intent: {unit_id}")
            if intent_id:
                intent = by_intent.get(intent_id)
                if intent is None:
                    problems.append(f"unit points to missing intent: {unit_id}")
                    continue
                if (
                    str(intent["tree_unit_id"] or "") != unit_id
                    or str(intent["operation_id"]) != str(row["operation_id"])
                    or str(intent["relative_path"])
                    != str(row["relative_path"])
                    or str(intent["operation_kind"])
                    != str(row["operation_kind"])
                ):
                    problems.append(
                        f"unit and individual intent disagree: {unit_id}"
                    )
                if state == TreeFileUnitState.CONFIRMED.value and not (
                    self._individual_publication_confirmed(
                        connection, intent_id
                    )
                ):
                    problems.append(
                        f"confirmed unit lacks confirmed individual publication: "
                        f"{unit_id}"
                    )
                if state == TreeFileUnitState.DELETED.value and not (
                    self._individual_deletion_confirmed(connection, intent_id)
                ):
                    problems.append(
                        f"deleted unit lacks confirmed individual deletion: "
                        f"{unit_id}"
                    )
        for row in intents:
            unit_id = str(row["tree_unit_id"] or "")
            intent_id = str(row["intent_id"])
            if not unit_id:
                problems.append(
                    f"tree-linked intent has no unit: {intent_id}"
                )
                continue
            unit = by_unit.get(unit_id)
            if unit is None:
                problems.append(
                    f"intent points to missing tree unit: {intent_id}"
                )
                continue
            if str(unit["individual_intent_id"] or "") != intent_id:
                problems.append(
                    f"individual intent is not linked back from unit: {intent_id}"
                )
        return tuple(dict.fromkeys(problems))

    @staticmethod
    def _file_unit_row_locked(
        connection: sqlite3.Connection,
        execution_id: str,
        unit_id: str,
    ) -> sqlite3.Row:
        row = connection.execute(
            """
            SELECT * FROM tree_file_unit
            WHERE execution_id = ? AND unit_id = ?
            """,
            (execution_id, unit_id),
        ).fetchone()
        if row is None:
            raise NotFound(f"tree file unit not found: {unit_id}")
        return row

    @staticmethod
    def _individual_publication_confirmed(
        connection: sqlite3.Connection, intent_id: str,
    ) -> bool:
        intent = connection.execute(
            "SELECT status FROM operation_intents WHERE intent_id = ?",
            (intent_id,),
        ).fetchone()
        if intent is None or str(intent["status"]) != "SUCCEEDED":
            return False
        phases = {
            str(row["phase"])
            for row in connection.execute(
                "SELECT phase FROM operation_evidence WHERE intent_id = ?",
                (intent_id,),
            ).fetchall()
        }
        return "PUBLISHED" in phases and "COMPLETED" in phases

    @staticmethod
    def _individual_deletion_confirmed(
        connection: sqlite3.Connection, intent_id: str,
    ) -> bool:
        intent = connection.execute(
            "SELECT status FROM operation_intents WHERE intent_id = ?",
            (intent_id,),
        ).fetchone()
        if intent is None or str(intent["status"]) != "SUCCEEDED":
            return False
        phases = {
            str(row["phase"])
            for row in connection.execute(
                "SELECT phase FROM operation_evidence WHERE intent_id = ?",
                (intent_id,),
            ).fetchall()
        }
        return "DELETED" in phases and "COMPLETED" in phases

    @staticmethod
    def _row_to_tree_file_unit(row: sqlite3.Row) -> TreeFileUnitDTO:
        try:
            state = TreeFileUnitState(str(row["state"]))
            intent = TreeFileIntentState(str(row["intent_state"]))
            publication = TreeFilePublicationState(
                str(row["publication_state"])
            )
            verification = TreeFileVerificationState(
                str(row["verification_state"])
            )
        except ValueError as exc:
            raise ConfigurationCorrupted(
                "tree file unit contains an invalid state"
            ) from exc
        return TreeFileUnitDTO(
            unit_id=str(row["unit_id"]),
            execution_id=str(row["execution_id"]),
            relative_path=str(row["relative_path"]),
            operation_id=str(row["operation_id"]),
            operation_kind=str(row["operation_kind"]),
            direction=str(row["direction"]),
            expected_hash=str(row["expected_hash"]),
            state=state,
            intent_state=intent,
            publication_state=publication,
            verification_state=verification,
            source_device=int(row["source_device"]),
            source_inode=int(row["source_inode"]),
            individual_intent_id=str(row["individual_intent_id"] or ""),
            published_hash=str(row["published_hash"] or ""),
            destination_device=int(row["destination_device"]),
            destination_inode=int(row["destination_inode"]),
            detail=str(row["detail"]),
            intent_at=str(row["intent_at"]),
            individual_linked_at=str(row["individual_linked_at"] or ""),
            published_at=str(row["published_at"] or ""),
            verified_at=str(row["verified_at"] or ""),
            confirmed_at=str(row["confirmed_at"] or ""),
        )

    @staticmethod
    def _is_sha256(value: str) -> bool:
        return (
            isinstance(value, str)
            and len(value) == 64
            and all(character in "0123456789abcdef" for character in value)
        )

    # -- durable final result ------------------------------------------
    def persist_tree_final_result(
        self,
        execution_id: str,
        process_instance_id: str,
        fencing_token: int,
        *,
        state: str,
        verification_state: str,
        consistency_state: str,
        result: dict,
        authorized_count: int,
        confirmed_count: int,
        not_applied_count: int,
        failed_count: int,
        ambiguous_count: int,
        release_state: str = "PENDING",
        reasons: tuple[str, ...] = (),
        uncertainties: tuple[str, ...] = (),
        verified_at: str | None = None,
    ) -> TreeExecutionFinalResultDTO:
        if not isinstance(result, dict):
            raise ValidationError("final result must be a JSON object")
        try:
            verification = TreeFinalVerificationState(verification_state)
            consistency = TreeJournalConsistencyState(consistency_state)
            release = TreeFinalReleaseState(release_state)
        except ValueError as exc:
            raise ValidationError("invalid final result state") from exc
        try:
            durable_state = TreeExecutionDurableState(state)
        except ValueError:
            durable_state = TreeExecutionDurableState.RECONCILIATION_REQUIRED
        if state == "SUCCEEDED":
            if release is TreeFinalReleaseState.PENDING:
                durable_state = TreeExecutionDurableState.VERIFIED_PENDING_RELEASE
            elif release is TreeFinalReleaseState.RELEASED:
                durable_state = TreeExecutionDurableState.CLOSED
        now = self._now()
        verified = verified_at or now
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            with self._write_transaction(connection):
                self._assert_tree_finalization_authority_locked(
                    connection, execution_id, process_instance_id,
                    fencing_token,
                )
                if connection.execute(
                    "SELECT 1 FROM tree_execution_final_result "
                    "WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone() is not None:
                    raise Conflict(
                        "tree execution already has an immutable final result"
                    )
                execution = connection.execute(
                    "SELECT * FROM tree_execution WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                connection.execute(
                    """
                    INSERT INTO tree_execution_final_result(
                        execution_id, manifest_digest, authorization_id,
                        direction, state, verification_state,
                        consistency_state, release_state, result_json,
                        authorized_count, confirmed_count, not_applied_count,
                        failed_count, ambiguous_count, reasons_json,
                        uncertainties_json, verified_at, closed_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              ?, '', ?)
                    """,
                    (
                        execution_id, str(execution["manifest_digest"]),
                        str(execution["authorization_id"]),
                        str(execution["direction"]), state,
                        verification.value, consistency.value,
                        release.value, self._compact_json(result),
                        int(authorized_count), int(confirmed_count),
                        int(not_applied_count), int(failed_count),
                        int(ambiguous_count),
                        self._compact_json(list(reasons)),
                        self._compact_json(list(uncertainties)),
                        verified, now,
                    ),
                )
                recovery = (
                    TreeRecoveryState.REVIEW_REQUIRED.value
                    if durable_state is not TreeExecutionDurableState.CLOSED
                    and state != "SUCCEEDED"
                    else TreeRecoveryState.NONE.value
                )
                connection.execute(
                    """
                    UPDATE tree_execution
                    SET state = ?, recovery_state = ?, updated_at = ?,
                        heartbeat_at = ?
                    WHERE execution_id = ?
                    """,
                    (
                        durable_state.value, recovery, now, now, execution_id,
                    ),
                )
                row = connection.execute(
                    "SELECT * FROM tree_execution_final_result "
                    "WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
        return self._row_to_tree_final_result(row)

    def get_tree_final_result(
        self, execution_id: str,
    ) -> TreeExecutionFinalResultDTO:
        with self._lock:
            connection = self._connection
            if connection is None:
                raise RuntimeError("journal store is closed")
            row = connection.execute(
                "SELECT * FROM tree_execution_final_result "
                "WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise NotFound(f"tree final result not found: {execution_id}")
        return self._row_to_tree_final_result(row)

    @staticmethod
    def _row_to_tree_final_result(row: sqlite3.Row) -> TreeExecutionFinalResultDTO:
        try:
            verification = TreeFinalVerificationState(
                str(row["verification_state"])
            )
            consistency = TreeJournalConsistencyState(
                str(row["consistency_state"])
            )
            release = TreeFinalReleaseState(str(row["release_state"]))
            result = json.loads(row["result_json"])
            reasons = json.loads(row["reasons_json"] or "[]")
            uncertainties = json.loads(row["uncertainties_json"] or "[]")
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                "tree final result contains invalid JSON or state"
            ) from exc
        if not isinstance(result, dict):
            raise ConfigurationCorrupted(
                "tree final result payload must be an object"
            )
        return TreeExecutionFinalResultDTO(
            execution_id=str(row["execution_id"]),
            manifest_digest=str(row["manifest_digest"]),
            authorization_id=str(row["authorization_id"]),
            direction=str(row["direction"]),
            state=str(row["state"]),
            verification_state=verification,
            consistency_state=consistency,
            release_state=release,
            result=result,
            authorized_count=int(row["authorized_count"]),
            confirmed_count=int(row["confirmed_count"]),
            not_applied_count=int(row["not_applied_count"]),
            failed_count=int(row["failed_count"]),
            ambiguous_count=int(row["ambiguous_count"]),
            reasons=tuple(str(item) for item in reasons),
            uncertainties=tuple(str(item) for item in uncertainties),
            verified_at=str(row["verified_at"] or ""),
            closed_at=str(row["closed_at"] or ""),
            created_at=str(row["created_at"] or ""),
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

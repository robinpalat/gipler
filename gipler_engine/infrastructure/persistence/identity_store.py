"""Durable SQLite storage for the Identity store (phase I-1).

Implements the ``IdentityStore`` port against a dedicated SQLite file with
in-code migrations, per-operation connections and file-scoped locking
(topology S4R, concurrency P-03).
"""

from __future__ import annotations

import errno
import os
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows only
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX only
    msvcrt = None

from ...contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    Unavailable,
    ValidationError,
)
from ...contracts.ports.identity import (
    FileIdentityDTO,
    IdentityStoreInfoDTO,
    NamespaceActivationDTO,
)

_SCHEMA_VERSION = 1
_STATE_UNINITIALIZED = "UNINITIALIZED"
_STATE_ACTIVE = "ACTIVE"
_KNOWN_STATES = frozenset({_STATE_UNINITIALIZED, _STATE_ACTIVE})
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_IDENTITY_SUFFIX = ".identity.sqlite3"

_MIGRATION_1_STATEMENTS = (
    """
    CREATE TABLE identity_meta (
        meta_id INTEGER PRIMARY KEY CHECK (meta_id = 1),
        schema_version INTEGER NOT NULL,
        namespace_id TEXT UNIQUE,
        workspace_id TEXT,
        store_instance_id TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL CHECK (state IN ('UNINITIALIZED', 'ACTIVE')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE file_identity (
        identity_id TEXT PRIMARY KEY,
        namespace_id TEXT NOT NULL,
        origin TEXT NOT NULL,
        technical_state TEXT NOT NULL,
        revision INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        FOREIGN KEY (namespace_id) REFERENCES identity_meta(namespace_id)
    )
    """,
    """
    CREATE TABLE identity_event (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT,
        entity TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        action TEXT NOT NULL,
        version INTEGER NOT NULL,
        actor TEXT NOT NULL,
        reason TEXT NOT NULL,
        timestamp TEXT NOT NULL
    )
    """,
)

_REQUIRED_COLUMNS: dict[str, frozenset[str]] = {
    "identity_meta": frozenset({
        "meta_id",
        "schema_version",
        "namespace_id",
        "workspace_id",
        "store_instance_id",
        "state",
        "created_at",
        "updated_at",
    }),
    "file_identity": frozenset({
        "identity_id",
        "namespace_id",
        "origin",
        "technical_state",
        "revision",
        "created_at",
        "updated_at",
    }),
    "identity_event": frozenset({
        "event_id",
        "entity",
        "entity_id",
        "action",
        "version",
        "actor",
        "reason",
        "timestamp",
    }),
}


class _LockBusy(Exception):
    """Raised when the OS lock is held by another holder."""


def _uuid7_text() -> str:
    timestamp_ms = int(time.time() * 1000) & ((1 << 48) - 1)
    payload = bytearray(
        timestamp_ms.to_bytes(6, "big") + secrets.token_bytes(10)
    )
    payload[6] = (payload[6] & 0x0F) | 0x70
    payload[8] = (payload[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(payload)))


def identity_database_path(config_root: str, workspace_id: str) -> str:
    """Co-located Identity store path for a workspace (topology S4R)."""
    if not workspace_id or not _SAFE_ID_RE.fullmatch(workspace_id):
        raise ValidationError(f"invalid workspace id: {workspace_id!r}")
    if not config_root:
        raise ValidationError(
            "config root is required for the identity store path"
        )
    return os.path.join(config_root, f"{workspace_id}{_IDENTITY_SUFFIX}")


def _lock_target(database_path: str) -> str:
    if fcntl is not None:
        return database_path
    return database_path + ".lock"


def _lock_descriptor(descriptor: int) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in {
                errno.EACCES,
                errno.EAGAIN,
                getattr(errno, "EWOULDBLOCK", errno.EAGAIN),
            }:
                raise _LockBusy from exc
            raise Unavailable(
                f"identity store OS lock failed: {exc}"
            ) from exc
        return
    if msvcrt is not None:  # pragma: no cover - Windows only
        try:
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b"\0")
                os.fsync(descriptor)
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise _LockBusy from exc
        return
    raise Unavailable(
        "no supported OS file locking primitive is available"
    )


def _unlock_descriptor(descriptor: int) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError:
            pass
        return
    if msvcrt is not None:  # pragma: no cover - Windows only
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def _file_lock(path: str, timeout_seconds: float) -> Iterator[None]:
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        descriptor = os.open(_lock_target(path), flags, 0o600)
    except OSError as exc:
        raise Unavailable(
            f"identity store lock file cannot be opened safely: {exc}"
        ) from exc
    acquired = False
    try:
        deadline = time.monotonic() + max(float(timeout_seconds), 0.0)
        while True:
            try:
                _lock_descriptor(descriptor)
                acquired = True
                break
            except _LockBusy:
                if time.monotonic() >= deadline:
                    raise Conflict(
                        "identity store is locked by another process"
                    ) from None
                time.sleep(0.05)
        yield
    finally:
        if acquired:
            _unlock_descriptor(descriptor)
        os.close(descriptor)


class SqliteIdentityStore:
    """SQLite implementation of the ``IdentityStore`` port.

    Every public operation opens and closes its own connection in the
    calling thread. Schema initialization and namespace activation are
    serialized with a file-scoped OS lock; writes use ``BEGIN IMMEDIATE``.
    """

    def __init__(
        self,
        database_path: str,
        *,
        timeout_seconds: float = 30.0,
        connection_factory: Callable[[], sqlite3.Connection] | None = None,
    ) -> None:
        if not database_path or str(database_path) == ":memory:":
            raise ValueError(
                "Identity SQLite storage requires a file path; "
                ":memory: is not supported"
            )
        if connection_factory is not None and not callable(connection_factory):
            raise ValueError("connection_factory must be callable")
        self.database_path = str(database_path)
        parent = os.path.dirname(os.path.abspath(self.database_path))
        os.makedirs(parent, exist_ok=True)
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

    def __enter__(self) -> "SqliteIdentityStore":
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        with self._closed_lock:
            self._closed = True

    def activate_namespace(self, workspace_id: str) -> NamespaceActivationDTO:
        """Contract C-02: initialize/activate the workspace namespace."""
        self._ensure_open()
        if not workspace_id:
            raise ValidationError(
                "workspace id is required to activate the namespace"
            )
        last_error: sqlite3.OperationalError | None = None
        for attempt in range(2):
            try:
                return self._activate_once(str(workspace_id))
            except sqlite3.OperationalError as exc:
                last_error = exc
                if attempt == 0:
                    time.sleep(0.1)
        raise Conflict(
            f"identity store contention: {last_error}"
        ) from last_error

    def get_identity(self, identity_id: str) -> FileIdentityDTO | None:
        """Contract C-03: read a file identity by id; ``None`` if absent."""
        self._ensure_open()
        if not identity_id:
            raise ValidationError("identity id is required")
        with self._connect() as connection:
            with self._read_transaction(connection):
                row = connection.execute(
                    "SELECT identity_id, namespace_id, origin, "
                    "technical_state, revision, created_at, updated_at "
                    "FROM file_identity WHERE identity_id = ?",
                    (str(identity_id),),
                ).fetchone()
                if row is None:
                    return None
                try:
                    revision = int(row["revision"])
                except (TypeError, ValueError) as exc:
                    raise ConfigurationCorrupted(
                        "identity store revision column is invalid",
                        code="RECOVERY_REQUIRED",
                    ) from exc
                return FileIdentityDTO(
                    identity_id=str(row["identity_id"]),
                    namespace_id=str(row["namespace_id"]),
                    origin=str(row["origin"]),
                    technical_state=str(row["technical_state"]),
                    revision=revision,
                    created_at=str(row["created_at"]),
                    updated_at=str(row["updated_at"]),
                )

    def store_info(self) -> IdentityStoreInfoDTO:
        """Report the physical store instance (T-03) as available."""
        self._ensure_open()
        with self._connect() as connection:
            with self._read_transaction(connection):
                row = connection.execute(
                    "SELECT store_instance_id FROM identity_meta "
                    "WHERE meta_id = 1"
                ).fetchone()
                if row is None:
                    raise ConfigurationCorrupted(
                        "identity store metadata row is missing",
                        code="RECOVERY_REQUIRED",
                    )
                instance = str(row["store_instance_id"])
                if not instance:
                    raise ConfigurationCorrupted(
                        "identity store instance id is missing",
                        code="RECOVERY_REQUIRED",
                    )
                return IdentityStoreInfoDTO(
                    store_instance_id=instance,
                    available=True,
                )

    def _activate_once(self, workspace_id: str) -> NamespaceActivationDTO:
        with _file_lock(self.database_path, self._timeout_seconds):
            connection = self._new_connection()
            try:
                with self._write_transaction(connection):
                    row = connection.execute(
                        "SELECT schema_version, namespace_id, workspace_id, "
                        "store_instance_id, state "
                        "FROM identity_meta WHERE meta_id = 1"
                    ).fetchone()
                    if row is None:
                        raise ConfigurationCorrupted(
                            "identity store metadata row is missing",
                            code="RECOVERY_REQUIRED",
                        )
                    state = str(row["state"])
                    if state not in _KNOWN_STATES:
                        raise ConfigurationCorrupted(
                            f"unknown identity store state: {state!r}",
                            code="RECOVERY_REQUIRED",
                        )
                    stored_workspace = row["workspace_id"]
                    if stored_workspace is None:
                        namespace_id = _uuid7_text()
                        now = self._now()
                        connection.execute(
                            "UPDATE identity_meta SET namespace_id = ?, "
                            "workspace_id = ?, state = ?, updated_at = ? "
                            "WHERE meta_id = 1",
                            (
                                namespace_id,
                                workspace_id,
                                _STATE_ACTIVE,
                                now,
                            ),
                        )
                        connection.execute(
                            "INSERT INTO identity_event "
                            "(entity, entity_id, action, version, actor, "
                            "reason, timestamp) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                "namespace",
                                namespace_id,
                                "ACTIVATE",
                                1,
                                "composition",
                                "namespace activation",
                                now,
                            ),
                        )
                        return NamespaceActivationDTO(
                            namespace_id=namespace_id,
                            workspace_id=workspace_id,
                            store_instance_id=str(row["store_instance_id"]),
                            state=_STATE_ACTIVE,
                            schema_version=self._schema_version(
                                row["schema_version"]
                            ),
                        )
                    if str(stored_workspace) != workspace_id:
                        raise Conflict(
                            "identity store namespace belongs to a "
                            "different workspace",
                            code="RECOVERY_REQUIRED",
                        )
                    namespace_id = row["namespace_id"]
                    if namespace_id is None or str(namespace_id) == "":
                        raise ConfigurationCorrupted(
                            "identity store namespace is missing",
                            code="RECOVERY_REQUIRED",
                        )
                    if state != _STATE_ACTIVE:
                        raise Conflict(
                            "identity store namespace is not active: "
                            f"{state}",
                            code="RECOVERY_REQUIRED",
                        )
                    return NamespaceActivationDTO(
                        namespace_id=str(namespace_id),
                        workspace_id=str(stored_workspace),
                        store_instance_id=str(row["store_instance_id"]),
                        state=state,
                        schema_version=self._schema_version(
                            row["schema_version"]
                        ),
                    )
            finally:
                connection.close()

    def _ensure_open(self) -> None:
        with self._closed_lock:
            if self._closed:
                raise RuntimeError("Identity store is closed")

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
        with self._closed_lock:
            if self._closed:
                raise RuntimeError("Identity store is closed")
            connection = self._new_connection()
        try:
            yield connection
        finally:
            connection.close()

    def _initialize_schema(self) -> None:
        with _file_lock(self.database_path, self._timeout_seconds):
            try:
                connection = self._new_connection()
                try:
                    self._check_integrity(connection)
                    self._ensure_schema(connection)
                finally:
                    connection.close()
            except ConfigurationCorrupted:
                raise
            except sqlite3.DatabaseError as exc:
                raise ConfigurationCorrupted(
                    f"identity store cannot be initialized: {exc}",
                    code="RECOVERY_REQUIRED",
                ) from exc

    @staticmethod
    def _check_integrity(connection: sqlite3.Connection) -> None:
        try:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
        except sqlite3.DatabaseError as exc:
            raise ConfigurationCorrupted(
                f"identity store integrity check failed: {exc}",
                code="RECOVERY_REQUIRED",
            ) from exc
        if not rows or str(rows[0][0]).lower() != "ok":
            detail = "; ".join(str(row[0]) for row in rows)
            raise ConfigurationCorrupted(
                "identity store integrity check failed: "
                f"{detail or 'unknown error'}",
                code="RECOVERY_REQUIRED",
            )

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            tables = self._table_names(connection)
            if not tables:
                for statement in _MIGRATION_1_STATEMENTS:
                    connection.execute(statement)
                now = self._now()
                connection.execute(
                    "INSERT INTO identity_meta "
                    "(meta_id, schema_version, namespace_id, workspace_id, "
                    "store_instance_id, state, created_at, updated_at) "
                    "VALUES (1, ?, NULL, NULL, ?, ?, ?, ?)",
                    (
                        _SCHEMA_VERSION,
                        _uuid7_text(),
                        _STATE_UNINITIALIZED,
                        now,
                        now,
                    ),
                )
            else:
                if "identity_meta" not in tables:
                    raise ConfigurationCorrupted(
                        "existing database is not an Identity store: "
                        "identity_meta is missing",
                        code="RECOVERY_REQUIRED",
                    )
                row = connection.execute(
                    "SELECT schema_version FROM identity_meta "
                    "WHERE meta_id = 1"
                ).fetchone()
                if row is None:
                    raise ConfigurationCorrupted(
                        "identity store metadata row is missing",
                        code="RECOVERY_REQUIRED",
                    )
                version = self._schema_version(row["schema_version"])
                if version > _SCHEMA_VERSION:
                    raise ConfigurationCorrupted(
                        f"unsupported Identity schema version: {version}; "
                        f"this build supports {_SCHEMA_VERSION}"
                    )
                if version < 1:
                    raise ConfigurationCorrupted(
                        f"invalid Identity schema version: {version}"
                    )
            self._verify_schema(connection)
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @staticmethod
    def _verify_schema(connection: sqlite3.Connection) -> None:
        tables = SqliteIdentityStore._table_names(connection)
        for table, required in _REQUIRED_COLUMNS.items():
            if table not in tables:
                raise ConfigurationCorrupted(
                    "identity store schema is incomplete: "
                    f"missing table {table}",
                    code="RECOVERY_REQUIRED",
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
                    "identity store schema is incompatible: "
                    f"{table} missing " + ", ".join(sorted(missing)),
                    code="RECOVERY_REQUIRED",
                )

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
    def _schema_version(value: object) -> int:
        try:
            version = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ConfigurationCorrupted(
                "identity store schema version is invalid",
                code="RECOVERY_REQUIRED",
            ) from exc
        return version

    @contextmanager
    def _read_transaction(
        self, connection: sqlite3.Connection
    ) -> Iterator[None]:
        connection.execute("BEGIN")
        try:
            yield
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @contextmanager
    def _write_transaction(
        self, connection: sqlite3.Connection
    ) -> Iterator[None]:
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

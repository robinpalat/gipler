"""Read-only diagnostics for the durable Authority installation.

The inspector never creates, migrates or repairs a database. It reports what a
human needs to decide whether coordination is safe: configuration source,
database identity, schema/integrity, pending acquisitions, blocked resources
and owner liveness. It never reads file contents.
"""
from __future__ import annotations

import os
import socket
import sqlite3
from dataclasses import dataclass, field, replace
from urllib.parse import quote

from ..contracts.errors import ConfigurationCorrupted
from .config import AuthorityConfig
from .runtime import (
    AuthorityRuntimeInstance,
    active_runtime_instances,
    process_start_ref,
)
from .store import SCHEMA_VERSION, AuthorityStore

_INTEGRITY_DISABLED = "disabled"
_INTEGRITY_OK = "ok"
_INTEGRITY_MISSING = "missing"
_INTEGRITY_INCOMPATIBLE = "incompatible"
_INTEGRITY_CORRUPTED = "corrupted"
_INTEGRITY_UNREADABLE = "unreadable"

_PENDING_ACQUISITION_STATES = (
    "RESERVED", "ACTIVE", "RELEASING", "RECOVERY_REQUIRED",
)
_PENDING_LEASE_STATES = (
    "RESERVED", "ACTIVE", "RELEASING", "RECOVERY_REQUIRED",
)
_REQUIRED_TABLES = frozenset({
    "authority_meta", "resource", "resource_alias", "owner_instance",
    "acquisition", "lease", "fencing_sequence", "authority_event",
})


@dataclass(frozen=True, slots=True)
class PendingLease:
    resource_id: str
    path: str
    kind: str
    mode: str
    state: str
    fencing_token: int


@dataclass(frozen=True, slots=True)
class OwnerStatus:
    owner_id: str
    process_id: int | None
    host: str
    alive: bool | None


@dataclass(frozen=True, slots=True)
class PendingAcquisition:
    acquisition_id: str
    state: str
    creation_state: str
    execution_id: str
    request_key: str
    created_at: str
    effects_started: bool
    recovery_reason: str
    owner_id: str
    owner_process_id: int | None
    owner_host: str
    owner_alive: bool | None
    leases: tuple[PendingLease, ...] = ()


@dataclass(frozen=True, slots=True)
class AuthorityStatus:
    enabled: bool
    source: str = "disabled"
    config_path: str = ""
    database_path: str = ""
    lock_directory: str = ""
    namespace_id: str = "local"
    schema_version: int = 0
    expected_schema_version: int = SCHEMA_VERSION
    integrity: str = _INTEGRITY_DISABLED
    error: str = ""
    acquisition_counts: dict[str, int] = field(default_factory=dict)
    lease_counts: dict[str, int] = field(default_factory=dict)
    pending: tuple[PendingAcquisition, ...] = ()
    owners: tuple[OwnerStatus, ...] = ()
    runtime_instances: tuple[AuthorityRuntimeInstance, ...] = ()
    runtime_error: str = ""

    @property
    def healthy(self) -> bool:
        return self.enabled and self.integrity == _INTEGRITY_OK

    @property
    def has_pending(self) -> bool:
        return bool(self.pending)

    @property
    def in_use(self) -> bool:
        return self.enabled or any(
            instance.alive is not False
            for instance in self.runtime_instances
        )

    @property
    def has_active_owners(self) -> bool:
        # Unknown liveness is treated as potentially active (fail closed).
        return any(owner.alive is not False for owner in self.owners)

    @property
    def blocking(self) -> bool:
        if self.runtime_error:
            return True
        return self.enabled and self.integrity in {
            _INTEGRITY_INCOMPATIBLE,
            _INTEGRITY_CORRUPTED,
            _INTEGRITY_UNREADABLE,
        }


def _owner_liveness(owner: dict | None) -> tuple[int | None, str, bool | None]:
    if not owner:
        return None, "", None
    process_id = owner.get("process_id")
    host = str(owner.get("host_id") or "")
    try:
        pid = int(process_id) if process_id is not None else None
    except (TypeError, ValueError):
        pid = None
    if pid is None or pid <= 0:
        return pid, host, None
    if host and host != socket.gethostname():
        return pid, host, None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return pid, host, False
    except PermissionError:
        return pid, host, True
    except OSError:
        return pid, host, None
    stored_start = str(owner.get("process_start_ref") or "")
    if stored_start:
        current = process_start_ref(pid)
        if current and current != stored_start:
            return pid, host, False
    return pid, host, True


def _owner_status(owner_id: str, owner: dict) -> OwnerStatus:
    pid, host, alive = _owner_liveness(owner)
    return OwnerStatus(
        owner_id=owner_id,
        process_id=pid,
        host=host,
        alive=alive,
    )


def _connect_read_only(path: str) -> sqlite3.Connection:
    uri = "file:" + quote(path, safe="/") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True, timeout=2.0)
    connection.row_factory = sqlite3.Row
    return connection


def _table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    return {str(row["name"]) for row in rows}


def _pending_from_rows(
    acquisitions, leases, resources, owners,
) -> tuple[PendingAcquisition, ...]:
    pending = []
    for acquisition in acquisitions:
        if str(acquisition["state"]) not in _PENDING_ACQUISITION_STATES:
            continue
        acquisition_id = str(acquisition["acquisition_id"])
        owner = owners.get(str(acquisition["owner_id"]))
        pid, host, alive = _owner_liveness(owner)
        items = []
        for lease in leases:
            if str(lease["acquisition_id"]) != acquisition_id:
                continue
            if str(lease["lease_state"]) not in _PENDING_LEASE_STATES:
                continue
            resource = resources.get(str(lease["resource_id"]), {})
            items.append(PendingLease(
                resource_id=str(lease["resource_id"]),
                path=str(resource.get("canonical_path") or ""),
                kind=str(resource.get("kind") or ""),
                mode=str(lease["lease_mode"]),
                state=str(lease["lease_state"]),
                fencing_token=int(lease["fencing_token"]),
            ))
        pending.append(PendingAcquisition(
            acquisition_id=acquisition_id,
            state=str(acquisition["state"]),
            creation_state=str(acquisition["creation_state"]),
            execution_id=str(acquisition["execution_id"] or ""),
            request_key=str(acquisition["request_key"]),
            created_at=str(acquisition["created_at"]),
            effects_started=bool(acquisition["effects_started"]),
            recovery_reason=str(acquisition["recovery_reason"] or ""),
            owner_id=str(acquisition["owner_id"]),
            owner_process_id=pid,
            owner_host=host,
            owner_alive=alive,
            leases=tuple(items),
        ))
    pending.sort(key=lambda item: (item.created_at, item.acquisition_id))
    return tuple(pending)


def _status_from_connection(
    config: AuthorityConfig, connection: sqlite3.Connection,
) -> AuthorityStatus:
    tables = _table_names(connection)
    if not tables:
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=config.namespace_id,
            integrity=_INTEGRITY_MISSING,
            error="authority database has not been initialized yet",
        )
    meta = connection.execute(
        "SELECT * FROM authority_meta WHERE meta_id = 1"
    ).fetchone()
    if meta is None:
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=config.namespace_id,
            integrity=_INTEGRITY_INCOMPATIBLE,
            error="authority database has no metadata row",
        )
    schema_version = int(meta["schema_version"])
    if schema_version != SCHEMA_VERSION:
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=str(meta["namespace_id"]),
            schema_version=schema_version,
            integrity=_INTEGRITY_INCOMPATIBLE,
            error=(
                f"authority schema version {schema_version} is incompatible "
                f"with this build (expected {SCHEMA_VERSION})"
            ),
        )
    missing = _REQUIRED_TABLES - tables
    if missing:
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=str(meta["namespace_id"]),
            schema_version=schema_version,
            integrity=_INTEGRITY_INCOMPATIBLE,
            error=(
                "authority database is incomplete; missing tables: "
                + ", ".join(sorted(missing))
            ),
        )
    check = connection.execute("PRAGMA quick_check").fetchone()
    result = str(check[0]) if check is not None else ""
    if result.strip().lower() != "ok":
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=str(meta["namespace_id"]),
            schema_version=schema_version,
            integrity=_INTEGRITY_CORRUPTED,
            error="integrity check failed: " + (result.strip() or "no result"),
        )
    acquisitions = connection.execute(
        "SELECT * FROM acquisition ORDER BY created_at, acquisition_id"
    ).fetchall()
    leases = connection.execute("SELECT * FROM lease").fetchall()
    resources = {
        str(row["resource_id"]): dict(row)
        for row in connection.execute("SELECT * FROM resource").fetchall()
    }
    owners = {
        str(row["owner_id"]): dict(row)
        for row in connection.execute("SELECT * FROM owner_instance").fetchall()
    }
    owner_status = tuple(
        _owner_status(owner_id, owner)
        for owner_id, owner in sorted(owners.items())
    )
    acquisition_counts: dict[str, int] = {}
    for row in acquisitions:
        state = str(row["state"])
        acquisition_counts[state] = acquisition_counts.get(state, 0) + 1
    lease_counts: dict[str, int] = {}
    for row in leases:
        state = str(row["lease_state"])
        lease_counts[state] = lease_counts.get(state, 0) + 1
    return AuthorityStatus(
        enabled=True,
        source=config.source,
        config_path=config.config_path,
        database_path=config.database_path,
        lock_directory=config.lock_directory,
        namespace_id=str(meta["namespace_id"]),
        schema_version=schema_version,
        integrity=_INTEGRITY_OK,
        acquisition_counts=acquisition_counts,
        lease_counts=lease_counts,
        pending=_pending_from_rows(acquisitions, leases, resources, owners),
        owners=owner_status,
    )


def _status_from_store(
    config: AuthorityConfig, store: AuthorityStore,
) -> AuthorityStatus:
    if store.integrity_state != "ok":
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=store.namespace_id,
            integrity=_INTEGRITY_CORRUPTED,
            error="authority store is not in a healthy state",
        )
    acquisitions = store.list_acquisitions()
    leases = []
    resources: dict[str, dict] = {}
    owners: dict[str, dict | None] = {}
    for acquisition in acquisitions:
        for lease in store.leases_for(str(acquisition["acquisition_id"])):
            leases.append(lease)
            resource_id = str(lease["resource_id"])
            if resource_id not in resources:
                try:
                    resources[resource_id] = store.get_resource(resource_id)
                except Exception:
                    resources[resource_id] = {}
        owner_id = str(acquisition["owner_id"])
        if owner_id not in owners:
            try:
                owners[owner_id] = store.get_owner(owner_id)
            except Exception:
                owners[owner_id] = None
    acquisition_counts: dict[str, int] = {}
    for acquisition in acquisitions:
        state = str(acquisition["state"])
        acquisition_counts[state] = acquisition_counts.get(state, 0) + 1
    lease_counts: dict[str, int] = {}
    for lease in leases:
        state = str(lease["lease_state"])
        lease_counts[state] = lease_counts.get(state, 0) + 1
    owner_status = tuple(
        _owner_status(owner_id, owner)
        for owner_id, owner in sorted(owners.items())
        if owner
    )
    return AuthorityStatus(
        enabled=True,
        source=config.source,
        config_path=config.config_path,
        database_path=config.database_path,
        lock_directory=config.lock_directory,
        namespace_id=store.namespace_id,
        schema_version=store.schema_version,
        integrity=_INTEGRITY_OK,
        acquisition_counts=acquisition_counts,
        lease_counts=lease_counts,
        pending=_pending_from_rows(
            acquisitions, leases, resources, owners
        ),
        owners=owner_status,
    )


def inspect_authority(
    config: AuthorityConfig, *, store: AuthorityStore | None = None,
) -> AuthorityStatus:
    """Inspect one configuration without mutating it."""
    runtime: tuple[AuthorityRuntimeInstance, ...] = ()
    runtime_error = ""
    if config.config_path:
        try:
            runtime = active_runtime_instances(
                os.path.dirname(config.config_path)
            )
        except ConfigurationCorrupted as exc:
            runtime_error = str(exc)
    status = _inspect_authority(config, store=store)
    return replace(
        status,
        runtime_instances=runtime,
        runtime_error=runtime_error,
    )


def _inspect_authority(
    config: AuthorityConfig, *, store: AuthorityStore | None = None,
) -> AuthorityStatus:
    if not config.enabled:
        return AuthorityStatus(
            enabled=False,
            source=config.source,
            config_path=config.config_path,
        )
    if store is not None:
        return _status_from_store(config, store)
    if not os.path.exists(config.database_path):
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=config.namespace_id,
            integrity=_INTEGRITY_MISSING,
            error="authority database has not been initialized yet",
        )
    try:
        connection = _connect_read_only(config.database_path)
    except (sqlite3.Error, OSError) as exc:
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=config.namespace_id,
            integrity=_INTEGRITY_UNREADABLE,
            error=f"authority database cannot be opened: {exc}",
        )
    try:
        return _status_from_connection(config, connection)
    except sqlite3.DatabaseError as exc:
        return AuthorityStatus(
            enabled=True,
            source=config.source,
            config_path=config.config_path,
            database_path=config.database_path,
            lock_directory=config.lock_directory,
            namespace_id=config.namespace_id,
            integrity=_INTEGRITY_CORRUPTED,
            error=f"authority database is corrupt or unreadable: {exc}",
        )
    finally:
        connection.close()

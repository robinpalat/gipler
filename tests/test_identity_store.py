"""Phase I-1 tests for the Identity SQLite store (C-02/C-03, AC-12)."""
from __future__ import annotations

import multiprocessing as mp
import sqlite3
import uuid
from pathlib import Path

import pytest

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    NotFound,
    Unavailable,
    ValidationError,
)
from gipler_engine.contracts.ports.identity import IdentityStoreInfoDTO
from gipler_engine.identity import IdentitySubsystem
from gipler_engine.infrastructure.persistence.identity_store import (
    SqliteIdentityStore,
    identity_database_path,
)


def _assert_uuid7(value: str) -> None:
    parsed = uuid.UUID(value)
    assert parsed.version == 7
    assert parsed.variant == uuid.RFC_4122
    assert str(parsed) == value


def _query(path: Path, sql: str, parameters: tuple = ()) -> list[tuple]:
    connection = sqlite3.connect(str(path))
    try:
        return list(connection.execute(sql, parameters).fetchall())
    finally:
        connection.close()


def test_store_creates_identity_schema_v1(tmp_path: Path) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    store = SqliteIdentityStore(str(path))
    try:
        tables = {
            str(row[0])
            for row in _query(
                path,
                "SELECT name FROM sqlite_master WHERE type = 'table'",
            )
        }
        assert {"identity_meta", "file_identity", "identity_event"} <= tables
        rows = _query(
            path,
            "SELECT schema_version, state, store_instance_id "
            "FROM identity_meta WHERE meta_id = 1",
        )
        assert len(rows) == 1
        assert rows[0][0] == 1
        assert rows[0][1] == "UNINITIALIZED"
        _assert_uuid7(str(rows[0][2]))
        assert _query(path, "SELECT COUNT(*) FROM file_identity") == [(0,)]
        assert _query(path, "SELECT COUNT(*) FROM identity_event") == [(0,)]
    finally:
        store.close()


def test_schema_initialization_is_idempotent_across_restarts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    first = SqliteIdentityStore(str(path))
    try:
        info_first = first.store_info()
    finally:
        first.close()
    second = SqliteIdentityStore(str(path))
    try:
        info_second = second.store_info()
        assert info_second.available is True
        assert info_second.store_instance_id == info_first.store_instance_id
        _assert_uuid7(info_second.store_instance_id)
    finally:
        second.close()
    assert len(_query(path, "SELECT * FROM identity_meta")) == 1


def test_activation_is_unique_idempotent_and_emits_one_event(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    store = SqliteIdentityStore(str(path))
    try:
        first = store.activate_namespace("ws-1")
        assert first.state == "ACTIVE"
        assert first.schema_version == 1
        assert first.workspace_id == "ws-1"
        _assert_uuid7(first.namespace_id)
        assert first.namespace_id != "ws-1"
        second = store.activate_namespace("ws-1")
        assert second == first
    finally:
        store.close()
    meta = _query(
        path,
        "SELECT workspace_id, namespace_id, state FROM identity_meta",
    )
    assert len(meta) == 1
    assert meta[0][0] == "ws-1"
    assert meta[0][2] == "ACTIVE"
    events = _query(
        path,
        "SELECT entity, entity_id, action, version FROM identity_event",
    )
    assert len(events) == 1
    assert events[0][0] == "namespace"
    assert events[0][1] == meta[0][1]
    assert events[0][2] == "ACTIVATE"
    assert events[0][3] == 1


def test_activation_rejects_divergent_workspace_fail_closed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    store = SqliteIdentityStore(str(path))
    try:
        activated = store.activate_namespace("ws-1")
        with pytest.raises(Conflict) as excinfo:
            store.activate_namespace("ws-2")
        assert excinfo.value.code == "RECOVERY_REQUIRED"
        again = store.activate_namespace("ws-1")
        assert again.namespace_id == activated.namespace_id
    finally:
        store.close()


def test_activation_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    first = SqliteIdentityStore(str(path))
    try:
        activated = first.activate_namespace("ws-1")
        instance = first.store_info().store_instance_id
    finally:
        first.close()
    second = SqliteIdentityStore(str(path))
    try:
        assert second.store_info().store_instance_id == instance
        again = second.activate_namespace("ws-1")
        assert again == activated
    finally:
        second.close()


def test_store_runs_integrity_check_and_required_pragmas(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    connections: list[RecordingConnection] = []

    class RecordingConnection(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.statements: list[str] = []

        def execute(self, sql, parameters=()):
            self.statements.append(str(sql))
            return super().execute(sql, parameters)

    def factory() -> sqlite3.Connection:
        connection = sqlite3.connect(
            str(path),
            isolation_level=None,
            factory=RecordingConnection,
        )
        connections.append(connection)
        return connection

    store = SqliteIdentityStore(str(path), connection_factory=factory)
    try:
        store.store_info()
    finally:
        store.close()

    assert len(connections) >= 2
    for connection in connections:
        statements = " ".join(connection.statements).upper()
        assert "PRAGMA FOREIGN_KEYS=ON" in statements
        assert "PRAGMA BUSY_TIMEOUT=" in statements
        assert "PRAGMA SYNCHRONOUS=FULL" in statements
        assert "PRAGMA JOURNAL_MODE=WAL" in statements
    init_statements = " ".join(connections[0].statements).upper()
    assert "PRAGMA INTEGRITY_CHECK" in init_statements


def test_corrupt_store_fails_closed_with_recovery_required(
    tmp_path: Path,
) -> None:
    path = tmp_path / "corrupt.identity.sqlite3"
    path.write_bytes(b"not-a-sqlite-database-file-contents-0000")
    with pytest.raises(ConfigurationCorrupted) as excinfo:
        SqliteIdentityStore(str(path))
    assert excinfo.value.code == "RECOVERY_REQUIRED"


def test_store_rejects_memory_database_path() -> None:
    with pytest.raises(ValueError):
        SqliteIdentityStore(":memory:")
    with pytest.raises(ValueError):
        SqliteIdentityStore("")


def test_close_is_idempotent_and_rejects_new_operations(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    store = SqliteIdentityStore(str(path))
    store.close()
    store.close()
    with pytest.raises(RuntimeError):
        store.store_info()
    with pytest.raises(RuntimeError):
        store.get_identity("any")
    with pytest.raises(RuntimeError):
        store.activate_namespace("ws-1")


def test_identity_database_path_is_validated(tmp_path: Path) -> None:
    expected = str(tmp_path / "ws-1.identity.sqlite3")
    assert identity_database_path(str(tmp_path), "ws-1") == expected
    with pytest.raises(ValidationError):
        identity_database_path(str(tmp_path), "../escape")
    with pytest.raises(ValidationError):
        identity_database_path("", "ws-1")


def test_identity_store_is_isolated_from_other_stores(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    psr_path = config / "reference_state.sqlite3"
    psr_path.write_bytes(b"psr-bytes")
    workspace_json = config / "ws-1.json"
    workspace_json.write_text('{"schema_version": 1}', encoding="utf-8")
    evidence_path = tmp_path / "evidence.sqlite"
    evidence_path.write_bytes(b"evidence-bytes")
    identity_path = Path(identity_database_path(str(config), "ws-1"))
    assert identity_path not in {psr_path, evidence_path, workspace_json}

    store = SqliteIdentityStore(str(identity_path))
    try:
        store.activate_namespace("ws-1")
        store.get_identity("absent")
    finally:
        store.close()

    assert psr_path.read_bytes() == b"psr-bytes"
    assert evidence_path.read_bytes() == b"evidence-bytes"
    assert workspace_json.read_text(encoding="utf-8") == (
        '{"schema_version": 1}'
    )
    assert identity_path.exists()


def test_workspace_identity_stores_are_isolated(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    path_a = identity_database_path(str(config), "ws-a")
    path_b = identity_database_path(str(config), "ws-b")
    assert path_a != path_b
    store_a = SqliteIdentityStore(path_a)
    store_b = SqliteIdentityStore(path_b)
    try:
        activation_a = store_a.activate_namespace("ws-a")
        activation_b = store_b.activate_namespace("ws-b")
        assert activation_a.namespace_id != activation_b.namespace_id
        assert (
            activation_a.store_instance_id != activation_b.store_instance_id
        )
        with pytest.raises(Conflict) as excinfo:
            store_b.activate_namespace("ws-a")
        assert excinfo.value.code == "RECOVERY_REQUIRED"
    finally:
        store_a.close()
        store_b.close()


def test_c03_lookup_returns_record_and_is_read_only(tmp_path: Path) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    store = SqliteIdentityStore(str(path))
    try:
        activation = store.activate_namespace("ws-1")
        assert store.get_identity("absent-identity") is None
        with pytest.raises(ValidationError):
            store.get_identity("")
        identity_id = str(uuid.uuid4())
        connection = sqlite3.connect(str(path))
        try:
            connection.execute(
                "INSERT INTO file_identity "
                "(identity_id, namespace_id, origin, technical_state, "
                "revision, created_at, updated_at) "
                "VALUES (?, ?, 'scanner', 'observed', 1, ?, ?)",
                (
                    identity_id,
                    activation.namespace_id,
                    "2026-12-12T00:00:00+00:00",
                    "2026-12-12T00:00:00+00:00",
                ),
            )
            connection.commit()
        finally:
            connection.close()
        before = path.read_bytes()
        found = store.get_identity(identity_id)
        assert found is not None
        assert found.identity_id == identity_id
        assert found.namespace_id == activation.namespace_id
        assert found.origin == "scanner"
        assert found.technical_state == "observed"
        assert found.revision == 1
        assert path.read_bytes() == before
    finally:
        store.close()


def test_subsystem_exposes_c02_and_c03_contracts(tmp_path: Path) -> None:
    path = tmp_path / "ws-1.identity.sqlite3"
    store = SqliteIdentityStore(str(path))
    subsystem = IdentitySubsystem(store)
    try:
        assert subsystem.has_store is True
        activation = subsystem.activate_namespace("ws-1")
        assert activation.state == "ACTIVE"
        info = subsystem.store_info
        assert info.available is True
        assert info.store_instance_id == activation.store_instance_id
        with pytest.raises(NotFound):
            subsystem.get_identity("absent-identity")
    finally:
        subsystem.close()
    assert subsystem.active is False
    with pytest.raises(Unavailable):
        subsystem.activate_namespace("ws-1")


def test_subsystem_without_store_is_not_available() -> None:
    subsystem = IdentitySubsystem()
    assert subsystem.has_store is False
    assert subsystem.store_info == IdentityStoreInfoDTO()
    with pytest.raises(Unavailable):
        subsystem.activate_namespace("ws-1")
    with pytest.raises(Unavailable):
        subsystem.get_identity("any")


def test_build_engine_attaches_identity_store_for_workspace(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config"
    evidence = tmp_path / "evidence.sqlite"
    container = build_engine(str(config), str(evidence), "ws-1")
    try:
        assert isinstance(container.identity, IdentitySubsystem)
        assert container.identity.has_store is True
        info = container.identity.store_info
        assert info.available is True
        _assert_uuid7(info.store_instance_id)
        assert (config / "ws-1.identity.sqlite3").exists()
        report = container.shutdown(timeout_seconds=5.0)
        assert report.clean is True
        assert container.identity.active is False
    finally:
        if container.state.name != "SHUTDOWN_COMPLETE":
            container.shutdown(timeout_seconds=5.0)


def _activation_worker(
    config_root: str, workspace_id: str, results
) -> None:
    try:
        store = SqliteIdentityStore(
            identity_database_path(config_root, workspace_id),
            timeout_seconds=10.0,
        )
        try:
            dto = store.activate_namespace(workspace_id)
            results.put(
                ("OK", dto.namespace_id, dto.store_instance_id)
            )
        finally:
            store.close()
    except Exception as exc:  # noqa: BLE001 - reported to parent
        results.put((f"ERROR:{type(exc).__name__}", "", ""))


def test_two_processes_activate_the_same_namespace_concurrently(
    tmp_path: Path,
) -> None:
    config_root = tmp_path / "config"
    config_root.mkdir()
    ctx = mp.get_context("spawn")
    results = ctx.Queue()
    procs = [
        ctx.Process(
            target=_activation_worker,
            args=(str(config_root), "ws-1", results),
        )
        for _ in range(2)
    ]
    for proc in procs:
        proc.start()
    try:
        outcomes = sorted(results.get(timeout=30) for _ in procs)
    finally:
        for proc in procs:
            proc.join(timeout=30)
    assert [proc.exitcode for proc in procs] == [0, 0]
    assert all(outcome[0] == "OK" for outcome in outcomes), outcomes
    assert outcomes[0][1] == outcomes[1][1]
    assert outcomes[0][2] == outcomes[1][2]
    path = Path(identity_database_path(str(config_root), "ws-1"))
    meta = _query(path, "SELECT state FROM identity_meta")
    assert meta == [("ACTIVE",)]
    events = _query(path, "SELECT action FROM identity_event")
    assert events == [("ACTIVATE",)]

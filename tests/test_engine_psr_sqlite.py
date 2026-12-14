"""Durable SQLite tests for the PSR Reference Snapshot repository."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from gipler_engine.contracts.dto import (
    ReferenceSnapshotDTO,
    RootIdentityDTO,
    SnapshotEntryDTO,
    SnapshotIdentityDTO,
    SnapshotMetadataDTO,
)
from gipler_engine.contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    ValidationError,
)
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.results import SnapshotState
from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.inventory.values import ContentFingerprint
from gipler_engine.domain.psr import (
    SnapshotEntry,
    compute_manifest_digest,
    compute_manifest_digest_v1,
)
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.persistence.memory_psr_store import (
    InMemoryReferenceSnapshotStore,
)
from gipler_engine.infrastructure.persistence.psr_store import (
    SqliteReferenceSnapshotStore,
    _MIGRATION_1_STATEMENTS,
    _MIGRATION_2_STATEMENTS,
)

HASH_A = hashlib.sha256(b"a").hexdigest()
HASH_B = hashlib.sha256(b"b").hexdigest()
HASH_C = hashlib.sha256(b"c").hexdigest()


def _digest(entries: tuple[SnapshotEntryDTO, ...]) -> str:
    mapped: list[SnapshotEntry] = []
    for entry in entries:
        kind = EntryKind(str(entry.kind).upper())
        fingerprint = None
        if kind is EntryKind.FILE:
            fingerprint = ContentFingerprint(
                str(entry.hash_algorithm or "sha256").lower(),
                entry.content_hash,
            )
        mapped.append(SnapshotEntry(
            relative_path=RelativePath(entry.relative_path),
            kind=kind,
            content_hash=fingerprint,
            link_target=entry.link_target,
            mode=entry.mode,
            size=entry.size,
        ))
    return compute_manifest_digest(mapped)


def _legacy_digest(entries: tuple[SnapshotEntryDTO, ...]) -> str:
    mapped: list[SnapshotEntry] = []
    for entry in entries:
        kind = EntryKind(str(entry.kind).upper())
        fingerprint = None
        if kind is EntryKind.FILE:
            fingerprint = ContentFingerprint(
                str(entry.hash_algorithm or "sha256").lower(),
                entry.content_hash,
            )
        mapped.append(SnapshotEntry(
            relative_path=RelativePath(entry.relative_path),
            kind=kind,
            content_hash=fingerprint,
            link_target=entry.link_target,
            mode=entry.mode,
            size=entry.size,
        ))
    return compute_manifest_digest_v1(mapped)


def _entry(path: str, *, kind: str = "FILE", content_hash: str | None = None,
           link_target: str = "", mode: int = 0o644,
           size: int = 1) -> SnapshotEntryDTO:
    if content_hash is None:
        content_hash = HASH_A if kind == "FILE" else ""
    return SnapshotEntryDTO(
        relative_path=path,
        kind=kind,
        content_hash=content_hash,
        hash_algorithm="sha256" if kind == "FILE" else "",
        link_target=link_target,
        mode=mode,
        size=size,
    )


def _snapshot(
    snapshot_id: str = "snapshot-1",
    sequence: int = 1,
    *,
    workspace_id: str = "workspace-1",
    reference_id: str = "reference-1",
    previous: str = "",
    entries: tuple[SnapshotEntryDTO, ...] = (),
    digest: str | None = None,
    status: str = "COMPLETE",
    availability: str = "AVAILABLE",
    secure: bool = True,
    errors: tuple[str, ...] = (),
    unstable: tuple[str, ...] = (),
    cancelled: bool = False,
) -> ReferenceSnapshotDTO:
    if digest is None:
        digest = _digest(entries)
    return ReferenceSnapshotDTO(
        identity=SnapshotIdentityDTO(
            workspace_id=workspace_id,
            reference_id=reference_id,
            snapshot_id=snapshot_id,
            sequence=sequence,
        ),
        metadata=SnapshotMetadataDTO(
            accepted_at=f"2026-11-22T10:00:0{sequence}+00:00",
            capture_id=f"capture-{snapshot_id}",
            workspace_revision_id="rev-1",
            root_identity=RootIdentityDTO(
                root_id="reference",
                path="/tmp/reference",
                normalization="nfc",
            ),
            capture_status=status,
            capture_availability=availability,
            capture_secure=secure,
            capture_errors=errors,
            capture_unstable=unstable,
            capture_cancelled=cancelled,
        ),
        entries=entries,
        manifest_digest=digest,
        previous_snapshot_id=previous,
    )


def _store(path: Path, timeout: float = 30.0) -> SqliteReferenceSnapshotStore:
    return SqliteReferenceSnapshotStore(
        str(path), _digest, timeout_seconds=timeout
    )


def _migrating_store(
    path: Path, timeout: float = 30.0
) -> SqliteReferenceSnapshotStore:
    return SqliteReferenceSnapshotStore(
        str(path),
        _digest,
        timeout_seconds=timeout,
        digest_versions={1: _legacy_digest},
    )


def _raw(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    return connection


def _count_snapshots(path: Path, workspace_id: str, reference_id: str) -> int:
    with _raw(path) as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS count FROM psr_snapshot
            WHERE workspace_id = ? AND reference_id = ?
            """,
            (workspace_id, reference_id),
        ).fetchone()
    return int(row["count"])


def _snapshot_ids(path: Path, workspace_id: str, reference_id: str) -> set[str]:
    with _raw(path) as connection:
        rows = connection.execute(
            """
            SELECT snapshot_id FROM psr_snapshot
            WHERE workspace_id = ? AND reference_id = ?
            """,
            (workspace_id, reference_id),
        ).fetchall()
    return {str(row["snapshot_id"]) for row in rows}


def _trigger(path: Path, sql: str) -> None:
    with _raw(path) as connection:
        connection.execute(sql)
        connection.commit()


def _insert_v2_snapshot(connection: sqlite3.Connection,
                        snapshot: ReferenceSnapshotDTO) -> None:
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
            entry_count, previous_snapshot_id, root_device, root_inode
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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


def _create_v2_database(
    path: Path,
    snapshots: tuple[ReferenceSnapshotDTO, ...],
    *,
    active_id: str,
    previous_id: str = "",
) -> None:
    with _raw(path) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute(
            "CREATE TABLE psr_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO psr_meta(key, value) VALUES ('schema_version', '2')"
        )
        for statement in _MIGRATION_1_STATEMENTS:
            connection.execute(statement)
        for statement in _MIGRATION_2_STATEMENTS:
            connection.execute(statement)
        for snapshot in snapshots:
            _insert_v2_snapshot(connection, snapshot)
        connection.execute(
            """
            INSERT INTO psr_active(
                workspace_id, reference_id, active_snapshot_id,
                previous_snapshot_id, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                snapshots[0].identity.workspace_id,
                snapshots[0].identity.reference_id,
                active_id,
                previous_id or None,
                "2026-11-22T10:00:00+00:00",
            ),
        )
        connection.commit()


def _process_accept_worker(
    database_path: str,
    snapshot: ReferenceSnapshotDTO,
    expected_active_snapshot_id: str,
    barrier,
    queue,
) -> None:
    from gipler_engine.application.psr.mapping import snapshot_manifest_digest
    from gipler_engine.contracts.errors import Conflict
    from gipler_engine.infrastructure.persistence.psr_store import (
        SqliteReferenceSnapshotStore,
    )

    store = SqliteReferenceSnapshotStore(database_path, snapshot_manifest_digest)
    try:
        barrier.wait(timeout=10.0)
        try:
            result = store.accept(snapshot, expected_active_snapshot_id)
            queue.put(("ACCEPTED", result.accepted, result.idempotent))
        except Conflict:
            queue.put(("CONFLICT",))
        except Exception as exc:  # report child failures to the parent test
            queue.put(("ERROR", type(exc).__name__, str(exc)))
    finally:
        store.close()


def test_store_opens_and_closes_one_connection_per_operation(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    connections: list[sqlite3.Connection] = []

    def factory() -> sqlite3.Connection:
        connection = sqlite3.connect(str(path), isolation_level=None)
        connections.append(connection)
        return connection

    store = SqliteReferenceSnapshotStore(
        str(path), _digest, connection_factory=factory
    )
    try:
        assert len(connections) == 1  # administrative initialization
        assert not hasattr(store, "_connection")
        store.get_state("workspace-1", "reference-1")
        assert len(connections) == 2
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
        assert len(connections) == 3
        assert len({id(connection) for connection in connections}) == 3
    finally:
        store.close()

    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_operation_connection_closes_after_persistence_exception(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    connections: list[sqlite3.Connection] = []

    def factory() -> sqlite3.Connection:
        connection = sqlite3.connect(str(path), isolation_level=None)
        connections.append(connection)
        return connection

    store = SqliteReferenceSnapshotStore(
        str(path), _digest, connection_factory=factory
    )
    try:
        _trigger(
            path,
            """
            CREATE TRIGGER fail_entry_insert
            BEFORE INSERT ON psr_entry
            BEGIN
                SELECT RAISE(ABORT, 'forced entry insert failure');
            END
            """,
        )
        with pytest.raises(sqlite3.DatabaseError):
            store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
        assert store.get_state("workspace-1", "reference-1").state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        store.close()

    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            connection.execute("SELECT 1")


def test_each_operation_connection_receives_required_pragmas(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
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

    store = SqliteReferenceSnapshotStore(
        str(path), _digest, connection_factory=factory
    )
    try:
        store.get_state("workspace-1", "reference-1")
    finally:
        store.close()

    assert len(connections) >= 2
    for connection in connections:
        statements = " ".join(connection.statements).upper()
        assert "PRAGMA FOREIGN_KEYS=ON" in statements
        assert "PRAGMA BUSY_TIMEOUT=" in statements
        assert "PRAGMA SYNCHRONOUS=FULL" in statements
        assert "PRAGMA JOURNAL_MODE=WAL" in statements


def test_close_is_idempotent_and_rejects_new_operations(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    store.close()
    store.close()

    with pytest.raises(RuntimeError):
        store.get_state("workspace-1", "reference-1")
    with pytest.raises(RuntimeError):
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)


def test_concurrent_admission_and_close_has_only_valid_outcomes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, object]] = []

    def read() -> None:
        barrier.wait(timeout=5.0)
        try:
            outcomes.append(("read", store.get_state(
                "workspace-1", "reference-1"
            )))
        except RuntimeError as exc:
            outcomes.append(("closed", exc))

    def close() -> None:
        barrier.wait(timeout=5.0)
        store.close()
        outcomes.append(("close", None))

    read_thread = threading.Thread(target=read)
    close_thread = threading.Thread(target=close)
    try:
        read_thread.start()
        close_thread.start()
        read_thread.join(timeout=5.0)
        close_thread.join(timeout=5.0)
        assert not read_thread.is_alive()
        assert not close_thread.is_alive()
        assert ("close", None) in outcomes
        assert sum(
            1 for kind, _value in outcomes if kind in {"read", "closed"}
        ) == 1
        # Whichever side won, no new operation can start after close().
        with pytest.raises(RuntimeError):
            store.get_state("workspace-1", "reference-1")
    finally:
        store.close()
        read_thread.join(timeout=5.0)
        close_thread.join(timeout=5.0)


def test_in_flight_operation_finishes_after_store_close(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    entered = threading.Event()
    release = threading.Event()
    block_begin = [False]

    class BlockingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if (
                block_begin[0]
                and str(sql).strip().upper() == "BEGIN"
            ):
                entered.set()
                if not release.wait(timeout=5.0):
                    raise TimeoutError("test did not release read transaction")
            return super().execute(sql, parameters)

    def factory() -> sqlite3.Connection:
        return sqlite3.connect(
            str(path),
            isolation_level=None,
            factory=BlockingConnection,
        )

    store = SqliteReferenceSnapshotStore(
        str(path), _digest, connection_factory=factory
    )
    results: list[object] = []
    failures: list[BaseException] = []

    def read() -> None:
        try:
            results.append(store.get_state("workspace-1", "reference-1"))
        except BaseException as exc:  # pragma: no cover - diagnostic
            failures.append(exc)

    thread = threading.Thread(target=read)
    try:
        block_begin[0] = True
        thread.start()
        assert entered.wait(timeout=2.0)
        # Admission already succeeded: the connection exists and belongs to
        # the operation. close() must not close it.
        store.close()
        release.set()
        thread.join(timeout=5.0)
        assert not thread.is_alive()
        assert failures == []
        assert results
        assert results[0].state is SnapshotState.NO_ACCEPTED_PSR
        with pytest.raises(RuntimeError):
            store.get_state("workspace-1", "reference-1")
    finally:
        release.set()
        store.close()
        thread.join(timeout=5.0)


def test_connection_factory_runs_in_the_operating_thread(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    main_thread = threading.get_ident()
    thread_ids: list[int] = []

    def factory() -> sqlite3.Connection:
        thread_ids.append(threading.get_ident())
        return sqlite3.connect(str(path), isolation_level=None)

    store = SqliteReferenceSnapshotStore(
        str(path), _digest, connection_factory=factory
    )
    try:
        assert thread_ids == [main_thread]
        with ThreadPoolExecutor(max_workers=2) as executor:
            list(executor.map(
                lambda _: store.get_state("workspace-1", "reference-1"),
                range(2),
            ))
        assert len(thread_ids) == 3
        assert all(thread_id != main_thread for thread_id in thread_ids[1:])
    finally:
        store.close()


def test_same_store_supports_concurrent_reads(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    try:
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
        with ThreadPoolExecutor(max_workers=4) as executor:
            states = list(executor.map(
                lambda _: store.get_state("workspace-1", "reference-1"),
                range(8),
            ))
        assert all(state.state is SnapshotState.ACCEPTED for state in states)
        assert len({state.active.identity.snapshot_id for state in states}) == 1
    finally:
        store.close()


def test_store_rejects_memory_database_path() -> None:
    with pytest.raises(ValueError):
        SqliteReferenceSnapshotStore(":memory:", _digest)


def test_build_engine_requires_psr_file_path_without_config(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        build_engine("", str(tmp_path / "evidence.sqlite"))


def test_first_acceptance_survives_close_and_reopen(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    snapshot = _snapshot(entries=(_entry("a.txt"),))
    first = _store(path)
    result = first.accept(snapshot, expected_active_snapshot_id=None)
    first.close()

    assert result.accepted is True
    assert result.idempotent is False

    reopened = _store(path)
    try:
        state = reopened.get_state("workspace-1", "reference-1")
        assert state.state is SnapshotState.ACCEPTED
        assert state.active == snapshot
        assert state.previous is None
        assert reopened.get_active("workspace-1", "reference-1") == snapshot
        assert reopened.get_previous("workspace-1", "reference-1") is None
    finally:
        reopened.close()


def test_workspaces_and_references_are_isolated(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    a = _snapshot("a", 1, reference_id="reference-a",
                  entries=(_entry("a.txt"),))
    b = _snapshot("b", 1, reference_id="reference-b",
                  entries=(_entry("b.txt", content_hash=HASH_B),))
    c = _snapshot("c", 1, workspace_id="workspace-2",
                  entries=(_entry("c.txt", content_hash=HASH_C),))
    store = _store(path)
    try:
        store.accept(a, None)
        store.accept(b, None)
        store.accept(c, None)

        assert store.get_active("workspace-1", "reference-a") == a
        assert store.get_active("workspace-1", "reference-b") == b
        assert store.get_active("workspace-2", "reference-1") == c
        assert store.get_active("workspace-1", "missing") is None
        assert store.get_state("workspace-1", "missing").state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        store.close()


def test_retention_keeps_exactly_active_and_previous(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot("snapshot-2", 2, previous="snapshot-1",
                       entries=(_entry("a.txt", content_hash=HASH_B),))
    third = _snapshot("snapshot-3", 3, previous="snapshot-2",
                      entries=(_entry("a.txt", content_hash=HASH_C),))
    store = _store(path)
    try:
        store.accept(first, None)
        store.accept(second, "snapshot-1")
        after_second = store.get_state("workspace-1", "reference-1")
        assert after_second.active == second
        assert after_second.previous == first
        assert _count_snapshots(path, "workspace-1", "reference-1") == 2

        store.accept(third, "snapshot-2")
        store.close()
        store = _store(path)

        state = store.get_state("workspace-1", "reference-1")
        assert state.active == third
        assert state.previous == second
        assert _count_snapshots(path, "workspace-1", "reference-1") == 2
        assert _snapshot_ids(path, "workspace-1", "reference-1") == {
            "snapshot-2", "snapshot-3",
        }
        with _raw(path) as connection:
            old_entries = connection.execute(
                "SELECT COUNT(*) AS count FROM psr_entry WHERE snapshot_id = ?",
                ("snapshot-1",),
            ).fetchone()
        assert int(old_entries["count"]) == 0
    finally:
        store.close()


def test_idempotent_acceptance_does_not_create_or_rotate(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot("snapshot-2", 2, previous="snapshot-1",
                       entries=(_entry("a.txt", content_hash=HASH_B),))
    candidate = _snapshot("snapshot-3", 3, previous="snapshot-2",
                          entries=(_entry("a.txt", content_hash=HASH_B),))
    store = _store(path)
    try:
        store.accept(first, None)
        store.accept(second, "snapshot-1")

        result = store.accept(candidate, "snapshot-2")

        assert result.accepted is False
        assert result.idempotent is True
        assert result.snapshot == second
        assert store.get_active("workspace-1", "reference-1") == second
        assert store.get_previous("workspace-1", "reference-1") == first
        assert _count_snapshots(path, "workspace-1", "reference-1") == 2
    finally:
        store.close()


def test_accept_rejects_wrong_dto_digest(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    try:
        with pytest.raises(ValidationError):
            store.accept(
                _snapshot(
                    entries=(_entry("a.txt"),),
                    digest="0" * 64,
                ),
                None,
            )
        assert store.get_state("workspace-1", "reference-1").state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        store.close()


def test_stored_entry_tampering_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    snapshot = _snapshot(entries=(_entry("a.txt"),))
    store = _store(path)
    try:
        store.accept(snapshot, None)
        with _raw(path) as connection:
            connection.execute(
                """
                UPDATE psr_entry SET content_hash = ?
                WHERE snapshot_id = ? AND relative_path = ?
                """,
                (HASH_B, "snapshot-1", "a.txt"),
            )
            connection.commit()

        with pytest.raises(ConfigurationCorrupted):
            store.get_active("workspace-1", "reference-1")
        with pytest.raises(ConfigurationCorrupted):
            store.get_state("workspace-1", "reference-1")
    finally:
        store.close()


def test_stored_digest_tampering_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    try:
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
        with _raw(path) as connection:
            connection.execute(
                "UPDATE psr_snapshot SET manifest_digest = ? WHERE snapshot_id = ?",
                ("1" * 64, "snapshot-1"),
            )
            connection.commit()

        with pytest.raises(ConfigurationCorrupted):
            store.get_active("workspace-1", "reference-1")
    finally:
        store.close()


def test_incomplete_or_invalid_stored_data_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    try:
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
        with _raw(path) as connection:
            connection.execute(
                "DELETE FROM psr_entry WHERE snapshot_id = ?",
                ("snapshot-1",),
            )
            connection.commit()
        with pytest.raises(ConfigurationCorrupted):
            store.get_state("workspace-1", "reference-1")

        with _raw(path) as connection:
            connection.execute(
                """
                INSERT INTO psr_entry(
                    snapshot_id, relative_path, kind, content_hash,
                    hash_algorithm, link_target, mode, size
                ) VALUES (?, ?, 'FILE', ?, 'sha256', '', ?, 1)
                """,
                ("snapshot-1", "../escape", HASH_A, 0o644),
            )
            connection.execute(
                "UPDATE psr_snapshot SET entry_count = 1 WHERE snapshot_id = ?",
                ("snapshot-1",),
            )
            connection.commit()
        with pytest.raises(ConfigurationCorrupted):
            store.get_state("workspace-1", "reference-1")
    finally:
        store.close()


def test_schema_version_is_recorded(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    store.close()
    with _raw(path) as connection:
        row = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
    assert row is not None
    assert int(row["value"]) == 3
    assert str(journal_mode).lower() == "wal"


def test_version_zero_metadata_migrates_to_current_schema(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    with _raw(path) as connection:
        connection.execute(
            "CREATE TABLE psr_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO psr_meta(key, value) VALUES ('schema_version', '0')"
        )
        connection.commit()

    store = _store(path)
    try:
        snapshot = _snapshot(entries=(_entry("a.txt"),))
        store.accept(snapshot, None)
        assert store.get_active("workspace-1", "reference-1") == snapshot
    finally:
        store.close()
    with _raw(path) as connection:
        version = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
    assert int(version["value"]) == 3


def test_version_one_schema_migrates_to_v3_without_data_loss(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    with _raw(path) as connection:
        connection.execute(
            "CREATE TABLE psr_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO psr_meta(key, value) VALUES ('schema_version', '1')"
        )
        for statement in _MIGRATION_1_STATEMENTS:
            connection.execute(statement)
        connection.commit()

    store = _store(path)
    try:
        snapshot = _snapshot(entries=(_entry("a.txt"),))
        store.accept(snapshot, None)
        assert store.get_active("workspace-1", "reference-1") == snapshot
    finally:
        store.close()
    with _raw(path) as connection:
        version = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(psr_snapshot)")
        }
    assert int(version["value"]) == 3
    assert {"root_device", "root_inode", "manifest_version"} <= columns


def test_v2_manifests_migrate_with_active_previous_and_modes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first_entries = (_entry("a.txt", mode=0o640),)
    second_entries = (_entry("a.txt", content_hash=HASH_B, mode=0o600),)
    first = _snapshot(
        "snapshot-1", 1, entries=first_entries,
        digest=_legacy_digest(first_entries),
    )
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1", entries=second_entries,
        digest=_legacy_digest(second_entries),
    )
    _create_v2_database(
        path, (first, second),
        active_id="snapshot-2", previous_id="snapshot-1",
    )

    store = _migrating_store(path)
    try:
        state = store.get_state("workspace-1", "reference-1")
        assert state.active is not None
        assert state.previous is not None
        assert state.active.identity.snapshot_id == "snapshot-2"
        assert state.previous.identity.snapshot_id == "snapshot-1"
        assert state.active.identity.sequence == 2
        assert state.active.manifest_digest == _digest(second_entries)
        assert state.previous.manifest_digest == _digest(first_entries)
        assert state.active.entries[0].mode == 0o600
        assert state.previous.entries[0].mode == 0o640
        assert state.active.entries[0].content_hash == HASH_B
        assert state.previous.entries[0].content_hash == HASH_A
        assert state.active.metadata.capture_id == "capture-snapshot-2"
        assert state.previous.metadata.capture_id == "capture-snapshot-1"
        assert state.active.metadata.accepted_at == (
            "2026-11-22T10:00:02+00:00"
        )
        assert state.active.metadata.root_identity == first.metadata.root_identity
        assert state.active.previous_snapshot_id == "snapshot-1"
    finally:
        store.close()

    with _raw(path) as connection:
        version = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
        rows = connection.execute(
            "SELECT snapshot_id, manifest_version FROM psr_snapshot "
            "ORDER BY snapshot_id"
        ).fetchall()
    assert int(version["value"]) == 3
    assert [(row["snapshot_id"], int(row["manifest_version"])) for row in rows] == [
        ("snapshot-1", 2),
        ("snapshot-2", 2),
    ]


def test_migration_preserves_two_snapshots_with_same_new_digest(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first_entries = (_entry("a.txt", mode=0o640),)
    second_entries = (_entry("a.txt", mode=0o600),)
    first = _snapshot(
        "snapshot-1", 1, entries=first_entries,
        digest=_legacy_digest(first_entries),
    )
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1", entries=second_entries,
        digest=_legacy_digest(second_entries),
    )
    _create_v2_database(
        path, (first, second),
        active_id="snapshot-2", previous_id="snapshot-1",
    )

    store = _migrating_store(path)
    try:
        state = store.get_state("workspace-1", "reference-1")
        assert state.active is not None
        assert state.previous is not None
        assert state.active.manifest_digest == state.previous.manifest_digest
        assert state.active.identity.snapshot_id == "snapshot-2"
        assert state.previous.identity.snapshot_id == "snapshot-1"
    finally:
        store.close()
    assert _count_snapshots(path, "workspace-1", "reference-1") == 2


def test_permission_only_acceptance_is_idempotent_after_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first_entries = (_entry("a.txt", mode=0o640),)
    second_entries = (_entry("a.txt", content_hash=HASH_B, mode=0o600),)
    first = _snapshot(
        "snapshot-1", 1, entries=first_entries,
        digest=_legacy_digest(first_entries),
    )
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1", entries=second_entries,
        digest=_legacy_digest(second_entries),
    )
    _create_v2_database(
        path, (first, second),
        active_id="snapshot-2", previous_id="snapshot-1",
    )

    candidate_entries = (_entry("a.txt", content_hash=HASH_B, mode=0o644),)
    candidate = _snapshot(
        "snapshot-3", 3, previous="snapshot-2", entries=candidate_entries,
        digest=_digest(candidate_entries),
    )
    store = _migrating_store(path)
    try:
        result = store.accept(candidate, "snapshot-2")
        assert result.accepted is False
        assert result.idempotent is True
        assert result.snapshot.identity.snapshot_id == "snapshot-2"
        assert result.snapshot.entries[0].mode == 0o600
        state = store.get_state("workspace-1", "reference-1")
        assert state.active is not None
        assert state.active.identity.snapshot_id == "snapshot-2"
        assert state.previous is not None
        assert state.previous.identity.snapshot_id == "snapshot-1"
    finally:
        store.close()
    assert _count_snapshots(path, "workspace-1", "reference-1") == 2


def test_rotation_after_manifest_migration_preserves_exact_retention(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first_entries = (_entry("a.txt", mode=0o640),)
    second_entries = (_entry("a.txt", content_hash=HASH_B, mode=0o600),)
    third_entries = (_entry("a.txt", content_hash=HASH_C, mode=0o600),)
    first = _snapshot(
        "snapshot-1", 1, entries=first_entries,
        digest=_legacy_digest(first_entries),
    )
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1", entries=second_entries,
        digest=_legacy_digest(second_entries),
    )
    _create_v2_database(
        path, (first, second),
        active_id="snapshot-2", previous_id="snapshot-1",
    )
    third = _snapshot(
        "snapshot-3", 3, previous="snapshot-2", entries=third_entries,
        digest=_digest(third_entries),
    )

    store = _migrating_store(path)
    try:
        result = store.accept(third, "snapshot-2")
        assert result.accepted is True
        state = store.get_state("workspace-1", "reference-1")
        assert state.active is not None
        assert state.active.identity.snapshot_id == "snapshot-3"
        assert state.previous is not None
        assert state.previous.identity.snapshot_id == "snapshot-2"
    finally:
        store.close()
    assert _snapshot_ids(path, "workspace-1", "reference-1") == {
        "snapshot-2", "snapshot-3",
    }


def test_interrupted_manifest_migration_rolls_back_and_can_retry(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    entries = (_entry("a.txt", mode=0o640),)
    snapshot = _snapshot(
        "snapshot-1", 1, entries=entries,
        digest=_legacy_digest(entries),
    )
    _create_v2_database(path, (snapshot,), active_id="snapshot-1")
    _trigger(
        path,
        """
        CREATE TRIGGER fail_manifest_migration
        BEFORE UPDATE ON psr_snapshot
        BEGIN
            SELECT RAISE(ABORT, 'forced manifest migration failure');
        END
        """,
    )

    with pytest.raises(ConfigurationCorrupted):
        _migrating_store(path)

    with _raw(path) as connection:
        version = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(psr_snapshot)")
        }
        stored = connection.execute(
            "SELECT manifest_digest FROM psr_snapshot WHERE snapshot_id = 'snapshot-1'"
        ).fetchone()
    assert int(version["value"]) == 2
    assert "manifest_version" not in columns
    assert str(stored["manifest_digest"]) == _legacy_digest(entries)

    _trigger(path, "DROP TRIGGER fail_manifest_migration")
    store = _migrating_store(path)
    try:
        active = store.get_active("workspace-1", "reference-1")
        assert active is not None
        assert active.manifest_digest == _digest(entries)
        assert active.entries[0].mode == 0o640
    finally:
        store.close()


def test_corrupt_v2_snapshot_aborts_manifest_migration_without_partial_change(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    entries = (_entry("a.txt", mode=0o640),)
    snapshot = _snapshot(
        "snapshot-1", 1, entries=entries,
        digest=_legacy_digest(entries),
    )
    _create_v2_database(path, (snapshot,), active_id="snapshot-1")
    with _raw(path) as connection:
        connection.execute(
            "UPDATE psr_snapshot SET manifest_digest = ? WHERE snapshot_id = ?",
            ("0" * 64, "snapshot-1"),
        )
        connection.commit()

    with pytest.raises(ConfigurationCorrupted):
        _migrating_store(path)

    with _raw(path) as connection:
        version = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
        columns = {
            str(row["name"])
            for row in connection.execute("PRAGMA table_info(psr_snapshot)")
        }
        stored = connection.execute(
            "SELECT manifest_digest FROM psr_snapshot WHERE snapshot_id = 'snapshot-1'"
        ).fetchone()
    assert int(version["value"]) == 2
    assert "manifest_version" not in columns
    assert str(stored["manifest_digest"]) == "0" * 64


def test_unknown_manifest_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    try:
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
    finally:
        store.close()
    with _raw(path) as connection:
        connection.execute(
            "UPDATE psr_snapshot SET manifest_version = 99 WHERE snapshot_id = ?",
            ("snapshot-1",),
        )
        connection.commit()

    reopened = _store(path)
    try:
        with pytest.raises(ConfigurationCorrupted):
            reopened.get_state("workspace-1", "reference-1")
    finally:
        reopened.close()


def test_new_snapshots_store_current_manifest_version(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    store = _store(path)
    try:
        store.accept(_snapshot(entries=(_entry("a.txt"),)), None)
    finally:
        store.close()
    with _raw(path) as connection:
        row = connection.execute(
            "SELECT manifest_version FROM psr_snapshot WHERE snapshot_id = ?",
            ("snapshot-1",),
        ).fetchone()
    assert int(row["manifest_version"]) == 2


def test_newer_or_incompatible_schema_fails_without_deleting_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    with _raw(path) as connection:
        connection.execute(
            "CREATE TABLE psr_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO psr_meta(key, value) VALUES ('schema_version', '999')"
        )
        connection.commit()

    with pytest.raises(ConfigurationCorrupted):
        _store(path)
    with _raw(path) as connection:
        row = connection.execute(
            "SELECT value FROM psr_meta WHERE key = 'schema_version'"
        ).fetchone()
    assert str(row["value"]) == "999"


def test_existing_non_psr_database_is_rejected_without_mutation(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    with _raw(path) as connection:
        connection.execute("CREATE TABLE other_data (value TEXT NOT NULL)")
        connection.execute("INSERT INTO other_data(value) VALUES ('keep')")
        connection.commit()

    with pytest.raises(ConfigurationCorrupted):
        _store(path)
    with _raw(path) as connection:
        tables = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        value = connection.execute("SELECT value FROM other_data").fetchone()
    assert tables == {"other_data"}
    assert str(value["value"]) == "keep"


def test_incomplete_schema_is_rejected_without_auto_creation(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    with _raw(path) as connection:
        connection.execute(
            "CREATE TABLE psr_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO psr_meta(key, value) VALUES ('schema_version', '1')"
        )
        connection.commit()

    with pytest.raises(ConfigurationCorrupted):
        _store(path)
    with _raw(path) as connection:
        tables = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert tables == {"psr_meta"}


def test_insert_failure_rolls_back_snapshot_entries_and_pointer(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    snapshot = _snapshot(entries=(_entry("a.txt"),))
    store = _store(path)
    try:
        _trigger(
            path,
            """
            CREATE TRIGGER fail_entry_insert
            BEFORE INSERT ON psr_entry
            BEGIN
                SELECT RAISE(ABORT, 'forced entry insert failure');
            END
            """,
        )
        with pytest.raises(sqlite3.DatabaseError):
            store.accept(snapshot, None)
        assert store.get_state("workspace-1", "reference-1").state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
        assert _count_snapshots(path, "workspace-1", "reference-1") == 0
        with _raw(path) as connection:
            entries = connection.execute(
                "SELECT COUNT(*) AS count FROM psr_entry"
            ).fetchone()
        assert int(entries["count"]) == 0
    finally:
        store.close()


def test_pointer_failure_rolls_back_new_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot("snapshot-2", 2, previous="snapshot-1",
                       entries=(_entry("a.txt", content_hash=HASH_B),))
    store = _store(path)
    try:
        store.accept(first, None)
        _trigger(
            path,
            """
            CREATE TRIGGER fail_active_update
            BEFORE UPDATE ON psr_active
            BEGIN
                SELECT RAISE(ABORT, 'forced active pointer failure');
            END
            """,
        )
        with pytest.raises(sqlite3.DatabaseError):
            store.accept(second, "snapshot-1")
        state = store.get_state("workspace-1", "reference-1")
        assert state.active == first
        assert state.previous is None
        assert _snapshot_ids(path, "workspace-1", "reference-1") == {
            "snapshot-1",
        }
    finally:
        store.close()


def test_retention_failure_rolls_back_third_acceptance(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot("snapshot-2", 2, previous="snapshot-1",
                       entries=(_entry("a.txt", content_hash=HASH_B),))
    third = _snapshot("snapshot-3", 3, previous="snapshot-2",
                      entries=(_entry("a.txt", content_hash=HASH_C),))
    store = _store(path)
    try:
        store.accept(first, None)
        store.accept(second, "snapshot-1")
        _trigger(
            path,
            """
            CREATE TRIGGER fail_retention_delete
            BEFORE DELETE ON psr_snapshot
            WHEN OLD.snapshot_id = 'snapshot-1'
            BEGIN
                SELECT RAISE(ABORT, 'forced retention delete failure');
            END
            """,
        )
        with pytest.raises(sqlite3.DatabaseError):
            store.accept(third, "snapshot-2")
        state = store.get_state("workspace-1", "reference-1")
        assert state.active == second
        assert state.previous == first
        assert _snapshot_ids(path, "workspace-1", "reference-1") == {
            "snapshot-1", "snapshot-2",
        }
    finally:
        store.close()


def test_read_during_write_sees_only_committed_states(tmp_path: Path) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1",
        entries=(_entry("a.txt", content_hash=HASH_B),),
    )
    store = _store(path)
    write_started = threading.Event()
    write_done = threading.Event()
    read_states: list[str] = []
    failures: list[BaseException] = []

    def write() -> None:
        write_started.set()
        try:
            store.accept(second, "snapshot-1")
        except BaseException as exc:  # pragma: no cover - diagnostic
            failures.append(exc)
        finally:
            write_done.set()

    def read() -> None:
        write_started.wait(timeout=2.0)
        try:
            while not write_done.is_set():
                state = store.get_state("workspace-1", "reference-1")
                assert state.active is not None
                read_states.append(state.active.identity.snapshot_id)
            state = store.get_state("workspace-1", "reference-1")
            assert state.active is not None
            read_states.append(state.active.identity.snapshot_id)
        except BaseException as exc:  # pragma: no cover - diagnostic
            failures.append(exc)

    try:
        store.accept(first, None)
        writer = threading.Thread(target=write)
        reader = threading.Thread(target=read)
        writer.start()
        reader.start()
        writer.join(timeout=5.0)
        reader.join(timeout=5.0)
        assert not writer.is_alive()
        assert not reader.is_alive()
        assert failures == []
        assert read_states
        assert set(read_states) <= {"snapshot-1", "snapshot-2"}
        assert store.get_active(
            "workspace-1", "reference-1"
        ).identity.snapshot_id == "snapshot-2"
    finally:
        store.close()


def test_same_store_concurrent_writes_respect_optimistic_conflict(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1",
        entries=(_entry("a.txt", content_hash=HASH_B),),
    )
    third = _snapshot(
        "snapshot-3", 2, previous="snapshot-1",
        entries=(_entry("a.txt", content_hash=HASH_C),),
    )
    store = _store(path)
    barrier = threading.Barrier(2)

    def attempt(snapshot: ReferenceSnapshotDTO):
        barrier.wait(timeout=5.0)
        try:
            return store.accept(snapshot, "snapshot-1")
        except Conflict as exc:
            return exc

    try:
        store.accept(first, None)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, (second, third)))
        assert sum(1 for result in results if isinstance(result, Conflict)) == 1
        state = store.get_state("workspace-1", "reference-1")
        assert state.active is not None
        assert state.active.identity.snapshot_id in {"snapshot-2", "snapshot-3"}
        assert state.previous == first
        assert _count_snapshots(path, "workspace-1", "reference-1") == 2
    finally:
        store.close()


def test_two_connections_compete_for_the_same_expected_active(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot("snapshot-2", 2, previous="snapshot-1",
                       entries=(_entry("a.txt", content_hash=HASH_B),))
    third = _snapshot("snapshot-3", 2, previous="snapshot-1",
                      entries=(_entry("a.txt", content_hash=HASH_C),))
    setup = _store(path)
    try:
        setup.accept(first, None)
    finally:
        setup.close()

    barrier = threading.Barrier(2)

    def attempt(store: SqliteReferenceSnapshotStore, snapshot: ReferenceSnapshotDTO):
        barrier.wait()
        try:
            return store.accept(snapshot, "snapshot-1")
        except Conflict as exc:
            return exc

    left = _store(path)
    right = _store(path)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda item: attempt(*item),
                ((left, second), (right, third)),
            ))
        conflicts = [item for item in results if isinstance(item, Conflict)]
        accepted = [item for item in results if not isinstance(item, Conflict)]
        assert len(conflicts) == 1
        assert len(accepted) == 1

        state = left.get_state("workspace-1", "reference-1")
        assert state.active is not None
        assert state.active.identity.snapshot_id in {"snapshot-2", "snapshot-3"}
        assert state.previous == first
        assert _count_snapshots(path, "workspace-1", "reference-1") == 2
    finally:
        left.close()
        right.close()


def test_in_memory_repository_remains_contract_compatible() -> None:
    snapshot = _snapshot(entries=(_entry("a.txt"),))
    store = InMemoryReferenceSnapshotStore()

    result = store.accept(snapshot, None)

    assert result.accepted is True
    assert store.get_state("workspace-1", "reference-1").active == snapshot



@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(),
    reason="cross-process acceptance test requires fork support",
)
def test_two_processes_compete_for_the_same_active_snapshot(
    tmp_path: Path,
) -> None:
    path = tmp_path / "psr.sqlite3"
    first = _snapshot("snapshot-1", 1, entries=(_entry("a.txt"),))
    second = _snapshot(
        "snapshot-2", 2, previous="snapshot-1",
        entries=(_entry("a.txt", content_hash=HASH_B),),
    )
    setup = _store(path)
    try:
        setup.accept(first, None)
    finally:
        setup.close()

    context = multiprocessing.get_context("fork")
    barrier = context.Barrier(2)
    queue = context.Queue()
    processes = [
        context.Process(
            target=_process_accept_worker,
            args=(str(path), second, "snapshot-1", barrier, queue),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=20.0)
        if process.is_alive():
            process.terminate()
            process.join(timeout=5.0)
            pytest.fail("cross-process PSR acceptance worker timed out")

    results = [queue.get(timeout=5.0) for _ in range(2)]
    assert sorted(result[0] for result in results) == ["ACCEPTED", "CONFLICT"]
    assert all(result[0] != "ERROR" for result in results)

    store = _store(path)
    try:
        state = store.get_state("workspace-1", "reference-1")
        assert state.active == second
        assert state.previous == first
        assert _count_snapshots(path, "workspace-1", "reference-1") == 2
    finally:
        store.close()

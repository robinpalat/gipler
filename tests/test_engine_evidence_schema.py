"""Schema versioning and migration tests for the durable evidence journal."""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.contracts.dto import OperationIntentDTO
from gipler_engine.contracts.errors import ConfigurationCorrupted
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)

_LEGACY_SCHEMA = """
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
    completed_at TEXT
);
CREATE TABLE operation_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    intent_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(intent_id) REFERENCES operation_intents(intent_id)
);
CREATE INDEX operation_evidence_intent
    ON operation_evidence(intent_id, id);
"""


def _intent(intent_id: str = "intent-legacy") -> OperationIntentDTO:
    return OperationIntentDTO(
        intent_id=intent_id,
        operation_id="op-legacy",
        plan_id="plan-legacy",
        reference_id="ref-legacy",
        relative_path="tree/file.txt",
        operation_kind="COPY_NEW",
        revision_id="rev-legacy",
        preconditions={"source_hash": "a" * 64, "destination_absent": True},
    )


def _create_legacy(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(_LEGACY_SCHEMA)
        connection.execute(
            """
            INSERT INTO operation_intents(
                intent_id, operation_id, plan_id, reference_id,
                relative_path, operation_kind, revision_id,
                preconditions, created_at, status, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "intent-legacy", "op-legacy", "plan-legacy", "ref-legacy",
                "tree/file.txt", "COPY_NEW", "rev-legacy",
                '{"source_hash": "' + "a" * 64 + '", "destination_absent": true}',
                "2026-01-01T00:00:00+00:00", "PENDING", None,
            ),
        )
        connection.execute(
            """
            INSERT INTO operation_evidence(intent_id, phase, data, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                "intent-legacy", "PUBLISHING",
                '{"source": "' + "a" * 64 + '"}',
                "2026-01-01T00:00:01+00:00",
            ),
        )
        connection.commit()
    finally:
        connection.close()


def _rows(path: Path) -> tuple:
    connection = sqlite3.connect(path)
    try:
        connection.row_factory = sqlite3.Row
        return (
            tuple(
                tuple(row) for row in connection.execute(
                    """
                    SELECT intent_id, operation_id, plan_id, reference_id,
                           relative_path, operation_kind, revision_id,
                           preconditions, created_at, status, completed_at
                    FROM operation_intents ORDER BY intent_id
                    """
                ).fetchall()
            ),
            tuple(
                tuple(row) for row in connection.execute(
                    "SELECT * FROM operation_evidence ORDER BY id"
                ).fetchall()
            ),
        )
    finally:
        connection.close()


def test_new_database_initializes_current_schema(tmp_path: Path) -> None:
    path = tmp_path / "new.sqlite"
    store = SqliteOperationEvidenceStore(str(path))
    try:
        assert store.schema_version == 7
        connection = sqlite3.connect(path)
        try:
            tables = {
                str(row[0]) for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            meta = dict(connection.execute(
                "SELECT key, value FROM journal_meta"
            ).fetchall())
        finally:
            connection.close()
        assert tables == {
            "operation_intents", "operation_evidence", "journal_meta",
            "process_instance", "tree_execution",
            "tree_execution_manifest", "tree_destination_lock",
            "tree_directory_unit", "tree_file_unit",
            "tree_execution_final_result", "file_execution",
        }
        assert meta["schema_version"] == "7"
    finally:
        store.close()


def test_legacy_database_is_migrated_and_preserves_history(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    _create_legacy(path)
    before = _rows(path)
    store = SqliteOperationEvidenceStore(str(path))
    try:
        assert store.schema_version == 7
        assert _rows(path) == before
        phases = store.load("intent-legacy")
        assert [item.phase for item in phases] == ["PUBLISHING"]
        assert store.list_pending_reconciliation()[0].intent_id == "intent-legacy"
    finally:
        store.close()


def test_migration_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    _create_legacy(path)
    first = SqliteOperationEvidenceStore(str(path))
    try:
        assert first.schema_version == 7
        first_rows = _rows(path)
        meta_first = sqlite3.connect(path).execute(
            "SELECT * FROM journal_meta ORDER BY key"
        ).fetchall()
    finally:
        first.close()
    second = SqliteOperationEvidenceStore(str(path))
    try:
        assert second.schema_version == 7
        assert _rows(path) == first_rows
        meta_second = sqlite3.connect(path).execute(
            "SELECT * FROM journal_meta ORDER BY key"
        ).fetchall()
        assert meta_second == meta_first
    finally:
        second.close()


def test_failed_migration_rolls_back_all_schema_changes(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    _create_legacy(path)
    before = _rows(path)
    original = SqliteOperationEvidenceStore._migrate_1_to_2

    def failing_migration(self, connection):
        original(self, connection)
        raise RuntimeError("simulated migration failure")

    with patch.object(
        SqliteOperationEvidenceStore, "_migrate_1_to_2",
        new=failing_migration,
    ):
        with pytest.raises(RuntimeError, match="simulated migration failure"):
            SqliteOperationEvidenceStore(str(path))

    connection = sqlite3.connect(path)
    try:
        names = {
            str(row[0]) for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "journal_meta" not in names
    finally:
        connection.close()
    assert _rows(path) == before


def test_future_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "future.sqlite"
    _create_legacy(path)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO journal_meta(key, value) VALUES ('schema_version', '999')"
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ConfigurationCorrupted, match="future journal schema"):
        SqliteOperationEvidenceStore(str(path))


def test_incomplete_schema_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "incomplete.sqlite"
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO journal_meta(key, value) VALUES ('schema_version', '2')"
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ConfigurationCorrupted, match="missing table"):
        SqliteOperationEvidenceStore(str(path))


def test_invalid_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "invalid.sqlite"
    _create_legacy(path)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO journal_meta(key, value) VALUES ('schema_version', 'bad')"
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ConfigurationCorrupted, match="schema version is invalid"):
        SqliteOperationEvidenceStore(str(path))


def test_corrupt_database_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.sqlite"
    path.write_bytes(b"this is not a sqlite database")
    with pytest.raises(ConfigurationCorrupted):
        SqliteOperationEvidenceStore(str(path))


def test_foreign_key_violation_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "orphan.sqlite"
    _create_legacy(path)
    store = SqliteOperationEvidenceStore(str(path))
    store.close()
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute(
            """
            INSERT INTO operation_evidence(intent_id, phase, data, created_at)
            VALUES ('missing-intent', 'PHASE', '{}', 'now')
            """
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ConfigurationCorrupted, match="foreign key"):
        SqliteOperationEvidenceStore(str(path))


def test_sqlite_connection_guarantees_are_configured(tmp_path: Path) -> None:
    store = SqliteOperationEvidenceStore(str(tmp_path / "guarantees.sqlite"))
    try:
        connection = store._connection
        assert connection is not None
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert str(connection.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert str(connection.execute("PRAGMA synchronous").fetchone()[0]).lower() == "2"
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        store.close()


def test_version_2_database_migrates_to_7_without_touching_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "version2.sqlite"
    _create_legacy(path)
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            "CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO journal_meta(key, value) VALUES ('schema_version', '2')"
        )
        connection.commit()
    finally:
        connection.close()
    before = _rows(path)
    store = SqliteOperationEvidenceStore(str(path))
    try:
        assert store.schema_version == 7
        assert _rows(path) == before
        tables = {
            str(row[0]) for row in sqlite3.connect(path).execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"process_instance", "tree_execution",
                "tree_execution_manifest", "tree_destination_lock"} <= tables
    finally:
        store.close()


def test_version_3_database_migrates_to_7_without_touching_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "version3.sqlite"
    _create_legacy(path)
    first = SqliteOperationEvidenceStore(str(path))
    first.close()
    connection = sqlite3.connect(path)
    try:
        connection.execute("DROP TABLE tree_directory_unit")
        connection.execute(
            "UPDATE journal_meta SET value = '3' WHERE key = 'schema_version'"
        )
        connection.commit()
    finally:
        connection.close()
    before = _rows(path)
    store = SqliteOperationEvidenceStore(str(path))
    try:
        assert store.schema_version == 7
        assert _rows(path) == before
        connection = sqlite3.connect(path)
        try:
            assert connection.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='tree_directory_unit'"
            ).fetchone() is not None
        finally:
            connection.close()
    finally:
        store.close()


def test_version_5_database_migrates_to_7_without_touching_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "version5.sqlite"
    _create_legacy(path)
    first = SqliteOperationEvidenceStore(str(path))
    first.close()
    connection = sqlite3.connect(path)
    try:
        connection.execute("DROP TABLE tree_execution_final_result")
        connection.execute(
            "UPDATE journal_meta SET value = '5' WHERE key = 'schema_version'"
        )
        connection.commit()
    finally:
        connection.close()
    before = _rows(path)
    store = SqliteOperationEvidenceStore(str(path))
    try:
        assert store.schema_version == 7
        assert _rows(path) == before
        connection = sqlite3.connect(path)
        try:
            assert connection.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='tree_execution_final_result'"
            ).fetchone() is not None
        finally:
            connection.close()
    finally:
        store.close()


def test_concurrent_open_and_migration_are_serialized(tmp_path: Path) -> None:
    path = tmp_path / "legacy.sqlite"
    _create_legacy(path)
    barrier = threading.Barrier(2)

    def open_store():
        barrier.wait(timeout=5)
        store = SqliteOperationEvidenceStore(str(path))
        try:
            return store.schema_version
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        versions = list(pool.map(lambda _: open_store(), range(2)))
    assert versions == [7, 7]
    assert _rows(path)[0][0][0] == "intent-legacy"


def test_busy_timeout_waits_for_concurrent_writer(tmp_path: Path) -> None:
    path = tmp_path / "busy.sqlite"
    first = SqliteOperationEvidenceStore(str(path))
    try:
        connection = first._connection
        assert connection is not None
        connection.execute("BEGIN IMMEDIATE")
        started = threading.Event()

        def open_second():
            started.set()
            store = SqliteOperationEvidenceStore(str(path))
            try:
                return store.schema_version
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(open_second)
            assert started.wait(1.0)
            time.sleep(0.1)
            assert future.done() is False
            connection.execute("COMMIT")
            assert future.result(timeout=5.0) == 7
    finally:
        first.close()

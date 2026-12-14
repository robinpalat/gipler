"""Consistent, side-effect-free snapshots of the SQLite operation journal."""
from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import time

from ...contracts.dto import (
    JournalCollectionDTO,
    JournalIntentRecordDTO,
    JournalSnapshotDTO,
    OperationEvidenceDTO,
)

_COPY_ATTEMPTS = 4
_COPY_RETRY_DELAY = 0.01
_READ_ONLY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


class _SnapshotUnavailable(Exception):
    pass


def _open_source(path: str) -> int:
    flags = _READ_ONLY_FLAGS
    if hasattr(os, "O_NOATIME"):
        flags |= os.O_NOATIME
    try:
        return os.open(path, flags)
    except OSError as exc:
        if hasattr(os, "O_NOATIME") and exc.errno in (errno.EPERM, errno.EACCES):
            raise _SnapshotUnavailable(
                f"cannot read {path} without updating atime: {exc}"
            ) from exc
        raise


def _write_all(fd: int, data: bytes) -> None:
    offset = 0
    while offset < len(data):
        written = os.write(fd, data[offset:])
        if written <= 0:
            raise OSError("short write while copying journal")
        offset += written


def _copy_file(source: str, destination: str) -> None:
    source_fd = _open_source(source)
    try:
        before = os.fstat(source_fd)
        destination_fd = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0),
            0o600,
        )
        try:
            while True:
                chunk = os.read(source_fd, 1024 * 1024)
                if not chunk:
                    break
                _write_all(destination_fd, chunk)
            os.fsync(destination_fd)
        finally:
            os.close(destination_fd)
        after = os.fstat(source_fd)
        if _stat_signature(before) != _stat_signature(after):
            raise _SnapshotUnavailable("journal changed during copy")
    finally:
        os.close(source_fd)


def _stat_signature(st: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return (
        int(st.st_dev),
        int(st.st_ino),
        int(st.st_mode),
        int(st.st_size),
        int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
        int(getattr(st, "st_ctime_ns", int(st.st_ctime * 1_000_000_000))),
    )


def _lstat_signature(path: str) -> tuple[int, ...] | None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _SnapshotUnavailable(f"cannot stat {path}: {exc}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise _SnapshotUnavailable(f"journal path is a symlink: {path}")
    if not stat.S_ISREG(st.st_mode):
        raise _SnapshotUnavailable(f"journal path is not a regular file: {path}")
    return _stat_signature(st)


def _journal_state(database_path: str) -> tuple:
    wal_path = f"{database_path}-wal"
    journal_path = f"{database_path}-journal"
    try:
        database = _lstat_signature(database_path)
        wal = _lstat_signature(wal_path)
        rollback = _lstat_signature(journal_path)
    except _SnapshotUnavailable:
        raise
    if database is None:
        raise _SnapshotUnavailable(f"journal does not exist: {database_path}")
    if rollback is not None:
        raise _SnapshotUnavailable(
            f"rollback journal is present; cannot snapshot safely: {journal_path}"
        )
    return database, wal


def _copy_once(database_path: str, target_dir: str) -> tuple[str, str | None]:
    before = _journal_state(database_path)
    copied_database = os.path.join(target_dir, "journal.sqlite")
    _copy_file(database_path, copied_database)
    wal_path = f"{database_path}-wal"
    copied_wal = None
    if os.path.lexists(wal_path):
        copied_wal = os.path.join(target_dir, "journal.sqlite-wal")
        _copy_file(wal_path, copied_wal)
    after = _journal_state(database_path)
    if before != after:
        raise _SnapshotUnavailable("journal changed during snapshot")
    return copied_database, copied_wal


def _copy_consistent(database_path: str, target_dir: str) -> tuple[str, str | None]:
    last_error = ""
    for attempt in range(_COPY_ATTEMPTS):
        attempt_dir = os.path.join(target_dir, f"attempt-{attempt}")
        os.makedirs(attempt_dir, mode=0o700)
        try:
            return _copy_once(database_path, attempt_dir)
        except _SnapshotUnavailable as exc:
            last_error = str(exc)
            shutil.rmtree(attempt_dir, ignore_errors=True)
            if attempt + 1 < _COPY_ATTEMPTS:
                time.sleep(_COPY_RETRY_DELAY)
        except OSError as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            shutil.rmtree(attempt_dir, ignore_errors=True)
            if attempt + 1 < _COPY_ATTEMPTS:
                time.sleep(_COPY_RETRY_DELAY)
    raise _SnapshotUnavailable(last_error or "could not obtain a consistent snapshot")


def _query_snapshot(database_path: str, intent_id: str) -> JournalSnapshotDTO:
    connection = sqlite3.connect(
        f"file:{database_path}?mode=ro", uri=True, timeout=5.0
    )
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        check = connection.execute("PRAGMA integrity_check").fetchall()
        if not check or str(check[0][0]).lower() != "ok":
            return JournalSnapshotDTO(
                complete=False,
                error="integrity_check failed: "
                + "; ".join(str(row[0]) for row in check),
            )
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            return JournalSnapshotDTO(
                complete=False, error="foreign_key_check failed"
            )
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if not {"operation_intents", "operation_evidence"} <= tables:
            return JournalSnapshotDTO(
                complete=False, error="journal schema is incomplete"
            )
        row = connection.execute(
            """
            SELECT intent_id, operation_id, plan_id, reference_id,
                   relative_path, operation_kind, revision_id, preconditions,
                   created_at, status, completed_at
            FROM operation_intents WHERE intent_id = ?
            """,
            (intent_id,),
        ).fetchone()
        if row is None:
            return JournalSnapshotDTO(complete=True)
        try:
            preconditions = json.loads(row["preconditions"] or "{}")
        except (TypeError, ValueError) as exc:
            return JournalSnapshotDTO(
                complete=False,
                error=f"invalid preconditions JSON: {exc}",
            )
        if not isinstance(preconditions, dict):
            return JournalSnapshotDTO(
                complete=False, error="preconditions must be a JSON object"
            )
        evidence_rows = connection.execute(
            """
            SELECT intent_id, phase, data, created_at
            FROM operation_evidence WHERE intent_id = ? ORDER BY id
            """,
            (intent_id,),
        ).fetchall()
        evidence = []
        for evidence_row in evidence_rows:
            try:
                data = json.loads(evidence_row["data"] or "{}")
            except (TypeError, ValueError) as exc:
                return JournalSnapshotDTO(
                    complete=False,
                    error=f"invalid evidence JSON: {exc}",
                )
            if not isinstance(data, dict):
                return JournalSnapshotDTO(
                    complete=False, error="evidence data must be a JSON object"
                )
            evidence.append(OperationEvidenceDTO(
                intent_id=str(evidence_row["intent_id"]),
                phase=str(evidence_row["phase"]),
                data=data,
                created_at=str(evidence_row["created_at"] or ""),
            ))
        intent = JournalIntentRecordDTO(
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
        )
        return JournalSnapshotDTO(
            intent=intent,
            evidence=tuple(evidence),
            complete=True,
        )
    finally:
        connection.close()


def _query_all_snapshots(database_path: str) -> JournalCollectionDTO:
    connection = sqlite3.connect(
        f"file:{database_path}?mode=ro", uri=True, timeout=5.0
    )
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        check = connection.execute("PRAGMA integrity_check").fetchall()
        if not check or str(check[0][0]).lower() != "ok":
            return JournalCollectionDTO(
                complete=False,
                error="integrity_check failed: "
                + "; ".join(str(row[0]) for row in check),
            )
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            return JournalCollectionDTO(
                complete=False, error="foreign_key_check failed"
            )
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if not {"operation_intents", "operation_evidence"} <= tables:
            return JournalCollectionDTO(
                complete=False, error="journal schema is incomplete"
            )
        intent_rows = connection.execute(
            """
            SELECT intent_id, operation_id, plan_id, reference_id,
                   relative_path, operation_kind, revision_id, preconditions,
                   created_at, status, completed_at
            FROM operation_intents ORDER BY created_at, intent_id
            """
        ).fetchall()
        snapshots = []
        for row in intent_rows:
            intent_id = str(row["intent_id"])
            try:
                preconditions = json.loads(row["preconditions"] or "{}")
            except (TypeError, ValueError) as exc:
                return JournalCollectionDTO(
                    complete=False,
                    error=f"invalid preconditions JSON: {exc}",
                )
            if not isinstance(preconditions, dict):
                return JournalCollectionDTO(
                    complete=False,
                    error="preconditions must be a JSON object",
                )
            evidence_rows = connection.execute(
                """
                SELECT intent_id, phase, data, created_at
                FROM operation_evidence WHERE intent_id = ? ORDER BY id
                """,
                (intent_id,),
            ).fetchall()
            evidence = []
            for evidence_row in evidence_rows:
                try:
                    data = json.loads(evidence_row["data"] or "{}")
                except (TypeError, ValueError) as exc:
                    return JournalCollectionDTO(
                        complete=False,
                        error=f"invalid evidence JSON: {exc}",
                    )
                if not isinstance(data, dict):
                    return JournalCollectionDTO(
                        complete=False, error="evidence data must be a JSON object"
                    )
                evidence.append(OperationEvidenceDTO(
                    intent_id=str(evidence_row["intent_id"]),
                    phase=str(evidence_row["phase"]),
                    data=data,
                    created_at=str(evidence_row["created_at"] or ""),
                ))
            snapshots.append(JournalSnapshotDTO(
                intent=JournalIntentRecordDTO(
                    intent_id=intent_id,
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
                ),
                evidence=tuple(evidence),
                complete=True,
            ))
        return JournalCollectionDTO(
            snapshots=tuple(snapshots), complete=True
        )
    finally:
        connection.close()


class SqliteEvidenceSnapshotReader:
    """Read one intent from a consistent copied database, never the original."""

    def __init__(self, database_path: str) -> None:
        self.database_path = str(database_path or "")

    def load_snapshot(self, intent_id: str) -> JournalSnapshotDTO:
        if not self.database_path or self.database_path == ":memory:":
            return JournalSnapshotDTO(
                complete=False, error="journal path is not a file"
            )
        if not intent_id:
            return JournalSnapshotDTO(
                complete=False, error="intent id is required"
            )
        with tempfile.TemporaryDirectory(
            prefix="gipler-journal-snapshot-"
        ) as target_dir:
            try:
                copied_database, _ = _copy_consistent(
                    self.database_path, target_dir
                )
                return _query_snapshot(copied_database, intent_id)
            except _SnapshotUnavailable as exc:
                return JournalSnapshotDTO(complete=False, error=str(exc))
            except (OSError, sqlite3.Error) as exc:
                return JournalSnapshotDTO(
                    complete=False,
                    error=f"{type(exc).__name__}: {exc}",
                )

    def load_all_snapshots(self) -> JournalCollectionDTO:
        if not self.database_path or self.database_path == ":memory:":
            return JournalCollectionDTO(
                complete=False, error="journal path is not a file"
            )
        with tempfile.TemporaryDirectory(
            prefix="gipler-journal-snapshot-"
        ) as target_dir:
            try:
                copied_database, _ = _copy_consistent(
                    self.database_path, target_dir
                )
                return _query_all_snapshots(copied_database)
            except _SnapshotUnavailable as exc:
                return JournalCollectionDTO(complete=False, error=str(exc))
            except (OSError, sqlite3.Error) as exc:
                return JournalCollectionDTO(
                    complete=False,
                    error=f"{type(exc).__name__}: {exc}",
                )

"""Read-only reconciliation diagnosis tests (Operations Phase 4, increment 2)."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.operations.execution import OperationExecutionService
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    CreateWorkspace,
    PreparePlan,
    ReferenceDraft,
    StartAnalysis,
)
from gipler_engine.contracts.dto import OperationIntentDTO, PublishResultDTO
from gipler_engine.contracts.queries import ReconciliationDiagnosisQuery
from gipler_engine.contracts.results import ReconciliationClassification, TaskState
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _prepare(
    tmp_path: Path,
    master_files: dict[str, str],
    reference_files: dict[str, str],
):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    for relative, content in master_files.items():
        _write(master / relative, content)
    for relative, content in reference_files.items():
        _write(reference / relative, content)
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    service = WorkspaceService(store)
    view = service.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "R",
            str(reference),
            sync_destination=str(reference),
            capabilities=("destination", "sync"),
        ),
    ))
    reference_id = view.references[0].reference_id
    evidence = tmp_path / "evidence.sqlite"
    container = build_engine(str(config), str(evidence), view.workspace_id)
    handle = container.facade.start_analysis(StartAnalysis(
        view.workspace_id, (reference_id,)
    ))
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status = container.facade.get_analysis_status(handle.analysis_id)
        if status.state in {
            TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
            TaskState.CANCELLED,
        }:
            break
        time.sleep(0.01)
    result = container.facade.get_analysis_result(handle.analysis_id)
    plan = container.facade.prepare_operation_plan(PreparePlan(
        reference_id, (), result.revision_id,
        workspace_id=view.workspace_id, analysis_id=handle.analysis_id,
    ))
    for operation in plan.operations:
        container.facade.authorize_operation(AuthorizeOperation(
            plan.plan_id, operation.operation_id,
        ))
    return container, view, master, reference, plan, evidence


def _execute(container, plan, master: Path, reference: Path,
             service: OperationExecutionService | None = None):
    return (service or container.execution).execute(
        plan.plan_id, str(master), str(reference)
    )


def _intent(report) -> str:
    for result in report.results:
        for evidence in result.evidence:
            if isinstance(evidence, dict) and evidence.get("intent_id"):
                return str(evidence["intent_id"])
    raise AssertionError("no intent id in execution report")


def _latest_intent(evidence_path: Path) -> str:
    connection = sqlite3.connect(f"file:{evidence_path}?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT intent_id FROM operation_intents ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    finally:
        connection.close()
    if row is None:
        raise AssertionError("no intent in journal")
    return str(row[0])


def _query(intent_id: str, master: Path, reference: Path):
    return ReconciliationDiagnosisQuery(
        intent_id, str(master), str(reference)
    )


class _UnverifiedPublisher:
    def __init__(self, base) -> None:
        self.base = base

    def publish(self, request):
        result = self.base.publish(request)
        if result.published:
            return PublishResultDTO(
                "FAILED_VERIFICATION", published=True, verified=False,
                durability="uncertain", detail="simulated uncertainty",
            )
        return result


class _StaticPublisher:
    def __init__(self, result: PublishResultDTO) -> None:
        self.result = result

    def publish(self, request):
        return self.result


def _unverified_service(container) -> OperationExecutionService:
    return OperationExecutionService(
        _UnverifiedPublisher(container.safe_publisher),
        container.evidence_store,
        container.revalidation,
        plans=container.planning.store,
        directory_creator=container.execution.directory_creator,
    )


def _hash_noatime(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    if hasattr(os, "O_NOATIME"):
        flags |= os.O_NOATIME
    fd = os.open(path, flags)
    try:
        digest = hashlib.sha256()
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


def _snapshot(root: Path) -> dict:
    result = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        st = os.lstat(path)
        entry = {
            "kind": (
                "symlink" if stat.S_ISLNK(st.st_mode)
                else "dir" if stat.S_ISDIR(st.st_mode)
                else "file" if stat.S_ISREG(st.st_mode)
                else "other"
            ),
            "size": int(st.st_size),
            "mode": int(stat.S_IMODE(st.st_mode)),
            "mtime_ns": int(st.st_mtime_ns),
            "ctime_ns": int(st.st_ctime_ns),
            "ino": int(st.st_ino),
            "nlink": int(st.st_nlink),
        }
        if stat.S_ISREG(st.st_mode):
            entry["sha256"] = _hash_noatime(path)
        result[relative] = entry
    return result


def test_confirmed_at_publish_time_uses_wal_snapshot(tmp_path: Path) -> None:
    container, _, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        intent_id = _intent(report)
        assert Path(f"{evidence}-wal").exists()
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        assert diagnosis.journal_complete is True
        assert diagnosis.physical_complete is True
        assert diagnosis.destination.status == "OBSERVED"
        assert diagnosis.destination.sha256 == diagnosis.expected_source_hash
        assert "COMPLETED" in {item.phase for item in diagnosis.evidence}
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_published_without_journal_confirmation_is_not_success(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(
            container, plan, master, reference,
            service=_unverified_service(container),
        )
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.PUBLISHED_NOT_JOURNAL_CONFIRMED
        )
        assert diagnosis.intent_status == "UNCONFIRMED"
        assert diagnosis.destination.sha256 == diagnosis.expected_source_hash
        assert any("UNCERTAIN" == item.phase for item in diagnosis.evidence)
        assert any("does not prove authorship" in item for item in diagnosis.inferences)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_publishing_without_outcome_is_not_success(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        with patch.object(container.evidence_store, "complete",
                          side_effect=RuntimeError("completion unavailable")), \
             patch.object(container.evidence_store, "mark_uncertain",
                          side_effect=RuntimeError("uncertainty unavailable")):
            report = _execute(
                container, plan, master, reference,
                service=_unverified_service(container),
            )
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.PUBLICATION_OUTCOME_MISSING
        )
        assert diagnosis.intent_status == "PENDING"
        assert diagnosis.destination.sha256 == diagnosis.expected_source_hash
        assert "PUBLISHING" in {item.phase for item in diagnosis.evidence}
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_failed_preparation_with_published_content_is_inconsistent(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        service = OperationExecutionService(
            _StaticPublisher(PublishResultDTO(
                "FAILED_PREPARATION", detail="simulated before publication"
            )),
            container.evidence_store,
            container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        _execute(container, plan, master, reference, service=service)
        (reference / "new.txt").write_text("new", encoding="utf-8")
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_latest_intent(evidence), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.EVIDENCE_INCONSISTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_failed_publication_without_physical_publication_is_not_published(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        service = OperationExecutionService(
            _StaticPublisher(PublishResultDTO(
                "FAILED_PUBLICATION", detail="simulated failure"
            )),
            container.evidence_store,
            container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        _execute(container, plan, master, reference, service=service)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_latest_intent(evidence), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.NOT_PUBLISHED
        assert diagnosis.destination.status == "ABSENT"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_success_with_modified_destination_is_inconsistent(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        (reference / "new.txt").write_text("external", encoding="utf-8")
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.EVIDENCE_INCONSISTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_success_with_missing_destination_is_inconsistent(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        (reference / "new.txt").unlink()
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.EVIDENCE_INCONSISTENT
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_uncertain_replace_with_diverged_destination_is_rollback_unsafe(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    try:
        report = _execute(
            container, plan, master, reference,
            service=_unverified_service(container),
        )
        (reference / "replace.txt").write_text("external", encoding="utf-8")
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.ROLLBACK_UNSAFE
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_symlink_destination_is_unknown_and_not_followed(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    try:
        report = _execute(container, plan, master, reference)
        (reference / "new.txt").unlink()
        (reference / "new.txt").symlink_to(outside)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.UNKNOWN
        assert diagnosis.destination.status == "SYMLINK"
        assert outside.read_text(encoding="utf-8") == "outside"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_symlink_parent_is_unknown(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"dir/new.txt": "new"}, {}
    )
    try:
        (reference / "dir").mkdir(exist_ok=True)
        report = _execute(container, plan, master, reference)
        (reference / "dir").rename(reference / "dir-real")
        (reference / "dir").symlink_to(tmp_path / "outside", target_is_directory=True)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.UNKNOWN
        assert diagnosis.destination.status in {"UNSAFE_PATH", "SYMLINK"}
        assert not (tmp_path / "outside").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unattributed_temporary_does_not_change_classification(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        orphan = reference / ".gipler-publish-orphan.tmp"
        orphan.write_text("old", encoding="utf-8")
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        )
        assert len(diagnosis.temporaries) == 1
        assert diagnosis.temporaries[0].attribution == "UNATTRIBUTED"
        assert any(
            "without durable intent association" in item
            for item in diagnosis.uncertainties
        )
        assert orphan.read_text(encoding="utf-8") == "old"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_roots_return_partial_unknown(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            ReconciliationDiagnosisQuery(_intent(report))
        )
        assert diagnosis.classification is ReconciliationClassification.UNKNOWN
        assert "reference_root" in diagnosis.missing_context
        assert "master_root" in diagnosis.missing_context
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_intent_is_unknown(tmp_path: Path) -> None:
    container, _, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query("intent-does-not-exist", master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.UNKNOWN
        assert diagnosis.journal_complete is True
        assert diagnosis.intent_found is False
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_inconsistent_snapshot_is_unknown(tmp_path: Path, monkeypatch) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        import gipler_engine.infrastructure.persistence.evidence_reader as reader

        def unavailable(*_args, **_kwargs):
            raise reader._SnapshotUnavailable("simulated active writer")

        monkeypatch.setattr(reader, "_copy_consistent", unavailable)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.UNKNOWN
        assert diagnosis.journal_complete is False
        assert "simulated active writer" in diagnosis.journal_error
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_diagnosis_after_restart_uses_only_durable_journal(tmp_path: Path) -> None:
    container, view, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        intent_id = _intent(report)
    finally:
        container.shutdown(timeout_seconds=1.0)
    restarted = build_engine(
        str(tmp_path / "config"), str(evidence), view.workspace_id
    )
    try:
        diagnosis = restarted.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        )
        assert diagnosis.evidence
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_diagnosis_does_not_modify_original_journal_or_files(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        intent_id = _intent(report)
        before = _snapshot(tmp_path)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        after = _snapshot(tmp_path)
        assert diagnosis.classification is (
            ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        )
        assert before == after
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_success_with_unexpected_destination_type_is_inconsistent(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        (reference / "new.txt").unlink()
        (reference / "new.txt").mkdir()
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.EVIDENCE_INCONSISTENT
        )
        assert diagnosis.destination.kind == "DIRECTORY"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_failed_publication_with_diverged_destination_is_diverged(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        service = OperationExecutionService(
            _StaticPublisher(PublishResultDTO(
                "FAILED_PUBLICATION", detail="simulated failure"
            )),
            container.evidence_store,
            container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        _execute(container, plan, master, reference, service=service)
        (reference / "new.txt").write_text("external", encoding="utf-8")
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_latest_intent(evidence), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.DESTINATION_DIVERGED
        )
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_inconsistent_journal_success_without_completion_is_flagged(
    tmp_path: Path,
) -> None:
    container, _, master, reference, _, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = container.evidence_store.begin_intent(OperationIntentDTO(
            intent_id="intent-inconsistent",
            operation_id="op-inconsistent",
            plan_id="plan-inconsistent",
            reference_id="ref-inconsistent",
            relative_path="new.txt",
            operation_kind="COPY_NEW",
            revision_id="rev-inconsistent",
            preconditions={
                "source_hash": hashlib.sha256(b"new").hexdigest(),
                "destination_absent": True,
            },
        ))
        connection = sqlite3.connect(evidence)
        try:
            connection.execute(
                "UPDATE operation_intents SET status='SUCCEEDED', completed_at='now' "
                "WHERE intent_id=?",
                (intent_id,),
            )
            connection.commit()
        finally:
            connection.close()
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.EVIDENCE_INCONSISTENT
        )
        assert "COMPLETED" not in {item.phase for item in diagnosis.evidence}
    finally:
        container.shutdown(timeout_seconds=1.0)

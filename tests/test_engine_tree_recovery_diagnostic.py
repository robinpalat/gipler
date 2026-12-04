"""Read-only recovery diagnostics for durable tree executions."""
from __future__ import annotations

import hashlib
from pathlib import Path

from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.application.operations.tree_recovery import (
    TreeRecoveryDiagnosticService,
)
from gipler_engine.contracts.tree_durable import (
    TreeDestinationLockState,
    TreeExecutionDurableState,
    TreeFinalReleaseState,
)
from gipler_engine.contracts.tree_recovery import (
    TreeRecoveryClassification,
    TreeRecoveryUnitClassification,
)
from gipler_engine.infrastructure.filesystem.inventory_reader import (
    LocalInventoryReader,
)
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)

from .test_engine_tree_file_journal import _session_setup


def _diagnose(journal, execution_id: str):
    return TreeRecoveryDiagnosticService(
        journal,
        InventoryCaptureService(LocalInventoryReader()),
    ).diagnose(execution_id)


def _tree_snapshot(root: Path) -> dict[str, tuple[int, str]]:
    snapshot: dict[str, tuple[int, str]] = {}
    for path in sorted(root.rglob("*")):
        stat = path.lstat()
        if path.is_file() and not path.is_symlink():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[str(path.relative_to(root))] = (stat.st_mtime_ns, digest)
        else:
            snapshot[str(path.relative_to(root))] = (stat.st_mtime_ns, "")
    return snapshot


def test_cleanly_closed_execution_reports_confirmed_units(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        assert session.finalize().state.value == "SUCCEEDED"
        report = _diagnose(journal, execution_id)
        assert report.journal_complete is True
        assert report.physical_complete is True
        assert report.execution_state == TreeExecutionDurableState.CLOSED.value
        assert report.lock.state == TreeDestinationLockState.RELEASED.value
        assert report.final_result is not None
        assert (
            report.final_result.release_state is TreeFinalReleaseState.RELEASED
        )
        assert TreeRecoveryClassification.CLEANLY_CLOSED in report.classifications
        assert all(
            item.classification is TreeRecoveryUnitClassification.CONFIRMED
            for item in (*report.directories, *report.files)
        )
        assert report.summary.confirmed == (
            len(report.directories) + len(report.files)
        )
    finally:
        durable.close()
        session.close()
        journal.close()


def test_diagnostic_does_not_change_tree_or_durable_state(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        before_tree = _tree_snapshot(tmp_path / "ref")
        before_lock = journal.get_tree_destination_lock(
            journal.get_tree_execution(execution_id).destination_root_path
            + "/" + journal.get_tree_execution(execution_id).root_relative_path
        )
        before_units = journal.list_tree_file_units(execution_id)
        report = _diagnose(journal, execution_id)
        assert report.journal_complete is True
        assert _tree_snapshot(tmp_path / "ref") == before_tree
        assert journal.get_tree_destination_lock(
            journal.get_tree_execution(execution_id).destination_root_path
            + "/" + journal.get_tree_execution(execution_id).root_relative_path
        ) == before_lock
        assert journal.list_tree_file_units(execution_id) == before_units
    finally:
        durable.close()
        session.close()
        journal.close()


def test_running_execution_is_not_reported_clean(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        report = _diagnose(journal, execution_id)
        assert TreeRecoveryClassification.CLEANLY_CLOSED not in (
            report.classifications
        )
        assert TreeRecoveryClassification.ACTIVE_OR_UNKNOWN in (
            report.classifications
        )
        assert TreeRecoveryClassification.INTERRUPTED in report.classifications
        assert report.lock.state != TreeDestinationLockState.RELEASED.value
    finally:
        durable.close()
        session.close()
        journal.close()


def test_missing_published_file_is_physical_divergence(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        assert session.finalize().state.value == "SUCCEEDED"
        published = tmp_path / "ref" / "tree" / "file.txt"
        published.unlink()
        report = _diagnose(journal, execution_id)
        assert TreeRecoveryClassification.PHYSICAL_DIVERGENCE in (
            report.classifications
        )
        assert TreeRecoveryClassification.CLEANLY_CLOSED not in (
            report.classifications
        )
        assert any(
            item.classification is TreeRecoveryUnitClassification.MISSING
            for item in report.files
        )
    finally:
        durable.close()
        session.close()
        journal.close()


def test_cross_journal_inconsistency_is_reported(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        unit = journal.list_tree_file_units(execution_id)[0]
        with journal._lock:
            journal._connection.execute(
                "UPDATE operation_intents SET status = 'AMBIGUOUS' "
                "WHERE intent_id = ?",
                (unit.individual_intent_id,),
            )
            journal._connection.commit()
        report = _diagnose(journal, execution_id)
        assert TreeRecoveryClassification.EVIDENCE_INCONSISTENT in (
            report.classifications
        )
        assert TreeRecoveryClassification.CLEANLY_CLOSED not in (
            report.classifications
        )
        assert report.journal_error == ""
        assert report.files[0].individual_status == "AMBIGUOUS"
        assert report.files[0].journal_consistency == "INCONSISTENT"
    finally:
        durable.close()
        session.close()
        journal.close()


def test_changed_published_hash_and_unexpected_object_are_reported(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        assert session.finalize().state.value == "SUCCEEDED"
        published = tmp_path / "ref" / "tree" / "file.txt"
        published.write_text("changed", encoding="utf-8")
        (tmp_path / "ref" / "tree" / "unexpected.txt").write_text(
            "extra", encoding="utf-8"
        )
        report = _diagnose(journal, execution_id)
        assert "tree/unexpected.txt" in report.unexpected_paths
        assert any(
            item.classification is TreeRecoveryUnitClassification.DIVERGED
            for item in report.files
        )
        assert TreeRecoveryClassification.PHYSICAL_DIVERGENCE in (
            report.classifications
        )
    finally:
        durable.close()
        session.close()
        journal.close()


def test_missing_execution_is_reported_without_physical_claims(
    tmp_path: Path,
) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "missing.sqlite"))
    try:
        report = _diagnose(journal, "does-not-exist")
        assert report.journal_complete is False
        assert report.physical_complete is False
        assert report.journal_error
        assert TreeRecoveryClassification.EVIDENCE_INCONSISTENT in (
            report.classifications
        )
        assert TreeRecoveryClassification.ACTIVE_OR_UNKNOWN in (
            report.classifications
        )
    finally:
        journal.close()


def test_partial_inventory_never_claims_absent_units(tmp_path: Path) -> None:
    from dataclasses import replace

    from gipler_engine.domain.analysis.captures import CaptureStatus

    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    real = InventoryCaptureService(LocalInventoryReader())
    try:
        assert session.execute_files().state.value == "SUCCEEDED"

        class PartialCapture:
            def capture(self, request):
                capture = real.capture(request)
                return replace(
                    capture,
                    result=replace(
                        capture.result,
                        status=CaptureStatus.PARTIAL,
                        errors=("simulated partial capture",),
                        secure=True,
                    ),
                )

        report = TreeRecoveryDiagnosticService(
            journal, PartialCapture()
        ).diagnose(execution_id)
        assert report.physical_complete is False
        assert TreeRecoveryClassification.CLEANLY_CLOSED not in (
            report.classifications
        )
        assert all(
            item.classification is not TreeRecoveryUnitClassification.MISSING
            for item in report.files
        )
        assert any("partial" in item for item in report.uncertainties)
    finally:
        durable.close()
        session.close()
        journal.close()


def test_closed_execution_with_tampered_intent_is_not_clean(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        assert session.finalize().state.value == "SUCCEEDED"
        unit = journal.list_tree_file_units(execution_id)[0]
        with journal._lock:
            journal._connection.execute(
                "UPDATE operation_intents SET status = 'AMBIGUOUS' "
                "WHERE intent_id = ?",
                (unit.individual_intent_id,),
            )
            journal._connection.commit()
        report = _diagnose(journal, execution_id)
        assert TreeRecoveryClassification.CLEANLY_CLOSED not in (
            report.classifications
        )
        assert TreeRecoveryClassification.EVIDENCE_INCONSISTENT in (
            report.classifications
        )
        assert report.files[0].journal_consistency == "INCONSISTENT"
    finally:
        durable.close()
        session.close()
        journal.close()


def test_diagnostic_without_physical_reader_makes_no_claims(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        report = TreeRecoveryDiagnosticService(journal).diagnose(execution_id)
        assert report.journal_complete is True
        assert report.physical_complete is False
        assert report.root_observed_state.value == "UNKNOWN"
        assert TreeRecoveryClassification.CLEANLY_CLOSED not in (
            report.classifications
        )
        assert any(
            "physical inspection was not supplied" in item
            for item in report.uncertainties
        )
    finally:
        durable.close()
        session.close()
        journal.close()

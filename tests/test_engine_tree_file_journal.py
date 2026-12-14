"""Durable tree file units linked to individual operation intents."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.application.operations.target_reservations import (
    TargetReservationRegistry,
)
from gipler_engine.application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from gipler_engine.application.operations.tree_durable import (
    DurableTreeExecutionService,
)
from gipler_engine.application.operations.tree_execution_session import (
    TreeExecutionSession,
)
from gipler_engine.application.operations.tree_revalidation import (
    TreeRevalidationService,
)
from gipler_engine.application.operations.tree_structure import (
    TreeStructureCreationService,
)
from gipler_engine.contracts.results import ItemResultStatus
from gipler_engine.contracts.tree_durable import (
    TreeDirectoryUnitState,
    TreeExecutionDurableState,
    TreeFileUnitState,
    TreeFileVerificationState,
)
from gipler_engine.domain.operations.execution import OperationExecutionState
from gipler_engine.domain.operations.tree_session import TreeExecutionSessionStatus
from gipler_engine.infrastructure.filesystem.inventory_reader import (
    LocalInventoryReader,
)
from gipler_engine.infrastructure.persistence.destination_lock import (
    LocalDestinationFileLocker,
)
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)
from gipler_engine.infrastructure.publishing.directory_creator import (
    SafeDirectoryCreator,
)

from .test_engine_tree_file_bridge import _tree_setup


def _session_setup(tmp_path: Path):
    (
        _master, _reference, plan_store, plan, _auth, registry, owner,
        root_path, journal, bridge,
    ) = _tree_setup(tmp_path, relative="tree/file.txt")
    registry.release(str(root_path), owner)
    tree = plan_store.get_tree(plan.tree_id)
    revalidation = TreeRevalidationService(
        plan_store, InventoryCaptureService(LocalInventoryReader())
    )
    durable = DurableTreeExecutionService(
        journal, LocalDestinationFileLocker(str(tmp_path / "locks"))
    )
    structure = TreeStructureCreationService(
        SafeDirectoryCreator(), registry
    )
    session = TreeExecutionSession.create(
        store=plan_store,
        reservations=registry,
        authorization=TreeOperationAuthorizationService(plan_store),
        revalidation=revalidation,
        tree_id=tree.tree_id,
        expected_digest=tree.manifest_digest,
        structure=structure,
        file_bridge=bridge,
        durable_service=durable,
        workspace_revision_id="ws-rev",
    )
    assert session.start() is True
    assert session.create_structure().completed is True
    return (
        session, journal, durable, tree, plan_store, registry, tmp_path,
    )


def test_normal_publication_confirms_unit_and_both_journals(tmp_path: Path) -> None:
    session, journal, durable, tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.expectation.expected_files[0].relative_path.value == (
            "tree/file.txt"
        )
        units = journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        )
        assert len(units) == 1
        unit = units[0]
        assert unit.relative_path == "tree/file.txt"
        assert unit.state is TreeFileUnitState.CONFIRMED
        assert unit.verification_state is TreeFileVerificationState.VALID
        assert unit.individual_intent_id
        assert unit.published_hash == unit.expected_hash
        assert unit.destination_device > 0 and unit.destination_inode > 0
        individual = journal.get_operation_intent(unit.individual_intent_id)
        assert individual.status == "SUCCEEDED"
        assert individual.tree_execution_id == (
            session.durable_execution.identity.execution_id
        )
        assert individual.tree_unit_id == unit.unit_id
        assert journal.validate_tree_file_units(
            session.durable_execution.identity.execution_id
        ) == ()
        assert (tmp_path / "ref" / "tree" / "file.txt").read_text(
            encoding="utf-8"
        ) == "tree-file"
    finally:
        durable.release(session.durable_execution.identity.execution_id)
        session.close()
        journal.close()


def test_durable_file_intent_failure_prevents_publication(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    try:
        with patch.object(
            journal, "record_tree_file_intent",
            side_effect=RuntimeError("simulated file intent failure"),
        ):
            result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert not (tmp_path / "ref" / "tree" / "file.txt").exists()
        assert session.expectation.expected_files == ()
        assert journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        ) == ()
    finally:
        durable.close()
        session.close()
        journal.close()


def test_individual_link_failure_prevents_publication(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    try:
        with patch.object(
            journal, "record_tree_file_individual_link",
            side_effect=RuntimeError("simulated link failure"),
        ):
            result = session.execute_files()
        assert result.state is OperationExecutionState.FAILED
        assert not (tmp_path / "ref" / "tree" / "file.txt").exists()
        units = journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        )
        assert len(units) == 1
        assert units[0].state is TreeFileUnitState.FAILED
        assert units[0].individual_intent_id == ""
        assert session.expectation.expected_files == ()
    finally:
        durable.close()
        session.close()
        journal.close()


def test_tree_confirmation_failure_after_physical_publication(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    try:
        with patch.object(
            journal, "record_tree_file_publication",
            side_effect=RuntimeError("simulated tree persistence failure"),
        ):
            result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert (tmp_path / "ref" / "tree" / "file.txt").is_file()
        assert session.expectation.expected_files == ()
        unit = journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        )[0]
        assert unit.state is TreeFileUnitState.INDIVIDUAL_INTENT_LINKED
        assert unit.individual_intent_id
    finally:
        durable.close()
        session.close()
        journal.close()


def test_parent_directory_must_be_durably_confirmed(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    try:
        with patch.object(
            journal, "list_tree_directory_units",
            side_effect=RuntimeError("simulated missing directory evidence"),
        ):
            result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert not (tmp_path / "ref" / "tree" / "file.txt").exists()
        assert journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        ) == ()
        assert session.expectation.expected_files == ()
    finally:
        durable.close()
        session.close()
        journal.close()


def test_published_file_without_tree_link_is_not_confirmed(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )

    class UnlinkedBridge:
        def execute_for_session(self, session, operation_id, cancellation=None,
                                *, tree_execution_id="", tree_unit_id="",
                                intent_link_recorder=None):
            from tests.test_engine_tree_session_files import _fake_file_result
            return _fake_file_result(
                session,
                state=OperationExecutionState.SUCCEEDED,
                published=True,
            )

    # A successful fake without invoking the link recorder must not count.
    session._file_bridge = UnlinkedBridge()
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        units = journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        )
        assert units[0].state in {
            TreeFileUnitState.RECONCILIATION_REQUIRED,
            TreeFileUnitState.DIVERGED,
        }
    finally:
        durable.close()
        session.close()
        journal.close()


def test_durable_execution_must_be_active_before_file_effect(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    try:
        durable.release(session.durable_execution.identity.execution_id)
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert not (tmp_path / "ref" / "tree" / "file.txt").exists()
        assert session.expectation.expected_files == ()
        assert journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        ) == ()
    finally:
        session.close()
        journal.close()


def test_file_unit_uniqueness_and_historical_intent_compatibility(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution = session.durable_execution.identity
    try:
        journal.record_tree_file_intent(
            execution.execution_id,
            execution.process_instance_id,
            execution.fencing_token,
            "duplicate-unit-1",
            "op-duplicate",
            "tree/duplicate.txt",
            "COPY_NEW",
            "MASTER_TO_REFERENCE",
            "a" * 64,
        )
        with pytest.raises(Exception):
            journal.record_tree_file_intent(
                execution.execution_id,
                execution.process_instance_id,
                execution.fencing_token,
                "duplicate-unit-2",
                "op-duplicate-2",
                "tree/duplicate.txt",
                "COPY_NEW",
                "MASTER_TO_REFERENCE",
                "a" * 64,
            )
        historical = journal.begin_intent(
            __import__(
                "gipler_engine.contracts.dto", fromlist=["OperationIntentDTO"]
            ).OperationIntentDTO(
                intent_id="historical-unlinked",
                operation_id="historical-op",
                plan_id="historical-plan",
                reference_id="historical-ref",
                relative_path="historical.txt",
                operation_kind="COPY_NEW",
                revision_id="historical-rev",
            )
        )
        assert historical == "historical-unlinked"
        loaded = journal.get_operation_intent(historical)
        assert loaded.tree_execution_id == ""
        assert loaded.tree_unit_id == ""
        assert loaded.status == "PENDING"
    finally:
        durable.release(execution.execution_id)
        session.close()
        journal.close()


def test_individual_publication_evidence_failure_does_not_confirm_unit(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    original_record = journal.record_phase

    def failing_record(intent_id, phase, evidence):
        if phase == "PUBLISHED":
            raise RuntimeError("simulated individual PUBLISHED failure")
        return original_record(intent_id, phase, evidence)

    try:
        with patch.object(
            journal, "record_phase", side_effect=failing_record
        ):
            result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert (tmp_path / "ref" / "tree" / "file.txt").is_file()
        assert session.expectation.expected_files == ()
        unit = journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        )[0]
        assert unit.state in {
            TreeFileUnitState.RECONCILIATION_REQUIRED,
            TreeFileUnitState.AMBIGUOUS,
            TreeFileUnitState.DIVERGED,
        }
        assert unit.state is not TreeFileUnitState.CONFIRMED
    finally:
        durable.close()
        session.close()
        journal.close()


def test_physical_verification_failure_is_not_confirmed(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    from tests.test_engine_tree_session_files import HookedPublisher

    session._file_bridge.file_executor.publisher = HookedPublisher(
        mutate_name="file.txt"
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert (tmp_path / "ref" / "tree" / "file.txt").read_text(
            encoding="utf-8"
        ) == "tampered"
        unit = journal.list_tree_file_units(
            session.durable_execution.identity.execution_id
        )[0]
        assert unit.state in {
            TreeFileUnitState.DIVERGED,
            TreeFileUnitState.RECONCILIATION_REQUIRED,
        }
    finally:
        durable.close()
        session.close()
        journal.close()


def test_individual_intent_cannot_link_to_wrong_unit(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution = session.durable_execution.identity
    try:
        journal.record_tree_file_intent(
            execution.execution_id,
            execution.process_instance_id,
            execution.fencing_token,
            "unit-a",
            "op-a",
            "tree/a.txt",
            "COPY_NEW",
            "MASTER_TO_REFERENCE",
            "a" * 64,
        )
        journal.record_tree_file_intent(
            execution.execution_id,
            execution.process_instance_id,
            execution.fencing_token,
            "unit-b",
            "op-b",
            "tree/b.txt",
            "COPY_NEW",
            "MASTER_TO_REFERENCE",
            "b" * 64,
        )
        from gipler_engine.contracts.dto import OperationIntentDTO

        intent_id = journal.begin_intent(OperationIntentDTO(
            intent_id="linked-individual",
            operation_id="op-a",
            plan_id="tree-plan",
            reference_id="ref-1",
            relative_path="tree/a.txt",
            operation_kind="COPY_NEW",
            revision_id="rules-1",
            preconditions={"direction": "MASTER_TO_REFERENCE"},
            tree_execution_id=execution.execution_id,
            tree_unit_id="unit-a",
        ))
        journal.record_tree_file_individual_link(
            execution.execution_id,
            execution.process_instance_id,
            execution.fencing_token,
            "unit-a",
            intent_id,
        )
        with pytest.raises(Exception):
            journal.record_tree_file_individual_link(
                execution.execution_id,
                execution.process_instance_id,
                execution.fencing_token,
                "unit-b",
                intent_id,
            )
    finally:
        durable.release(execution.execution_id)
        session.close()
        journal.close()


def test_cross_journal_inconsistency_is_detected(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution = session.durable_execution.identity
    try:
        assert session.execute_files().state is OperationExecutionState.SUCCEEDED
        unit = journal.list_tree_file_units(execution.execution_id)[0]
        connection = sqlite3.connect(str(tmp_path / "evidence.sqlite"))
        try:
            connection.execute(
                "UPDATE operation_intents SET status = 'FAILED' WHERE intent_id = ?",
                (unit.individual_intent_id,),
            )
            connection.commit()
        finally:
            connection.close()
        problems = journal.validate_tree_file_units(execution.execution_id)
        assert any("confirmed unit lacks" in item for item in problems)
    finally:
        durable.release(execution.execution_id)
        session.close()
        journal.close()


def test_successful_finalize_persists_immutable_result_and_releases_lock(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state is OperationExecutionState.SUCCEEDED
        result = session.finalize()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert session.root_reserved is False
        assert session.final_result is result
        final = journal.get_tree_final_result(execution_id)
        assert final.state == "SUCCEEDED"
        assert final.verification_state.value == "VALID"
        assert final.consistency_state.value == "VALID"
        assert final.release_state.value == "RELEASED"
        assert final.result["state"] == "SUCCEEDED"
        assert final.authorized_count >= 1
        assert final.confirmed_count >= 1
        durable_execution = journal.get_tree_execution(execution_id)
        assert durable_execution.state is TreeExecutionDurableState.CLOSED
        lock = journal.get_tree_destination_lock(
            session._root_path(session.authorization)
        )
        assert lock.state.value == "RELEASED"
        again = session.finalize()
        assert again is result
        assert session.finalize() is result
        session.close()
        assert session.final_result is result
    finally:
        journal.close()


def test_finalize_without_files_does_not_release_durable_lock(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        result = session.finalize()
        assert result.state is not OperationExecutionState.SUCCEEDED
        assert session.status is not TreeExecutionSessionStatus.RUNNING
        final = journal.get_tree_final_result(execution_id)
        assert final.release_state.value == "HELD"
        lock = journal.get_tree_destination_lock(
            session._root_path(session.authorization)
        )
        assert lock.state.value == "ACTIVE"
        assert journal.get_tree_execution(execution_id).recovery_state.value == (
            "REVIEW_REQUIRED"
        )
    finally:
        durable.close()
        session.close()
        journal.close()


def test_finalize_release_failure_keeps_result_pending_and_lock_active(
    tmp_path: Path,
) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state is OperationExecutionState.SUCCEEDED
        with patch.object(
            durable, "release",
            side_effect=RuntimeError("simulated release failure"),
        ):
            result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        final = journal.get_tree_final_result(execution_id)
        assert final.release_state.value == "PENDING"
        lock = journal.get_tree_destination_lock(
            session._root_path(session.authorization)
        )
        assert lock.state.value == "ACTIVE"
        assert journal.get_tree_execution(execution_id).state is (
            TreeExecutionDurableState.VERIFIED_PENDING_RELEASE
        )
    finally:
        durable.close()
        session.close()
        journal.close()


def test_final_physical_divergence_holds_lock(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state is OperationExecutionState.SUCCEEDED
        (tmp_path / "ref" / "tree" / "file.txt").write_text(
            "tampered", encoding="utf-8"
        )
        result = session.finalize()
        assert result.state is not OperationExecutionState.SUCCEEDED
        assert session.status is not TreeExecutionSessionStatus.CLOSED
        final = journal.get_tree_final_result(execution_id)
        assert final.release_state.value == "HELD"
        lock = journal.get_tree_destination_lock(
            session._root_path(session.authorization)
        )
        assert lock.state.value == "ACTIVE"
    finally:
        durable.close()
        session.close()
        journal.close()


def test_final_result_is_readable_after_store_restart(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    assert session.execute_files().state is OperationExecutionState.SUCCEEDED
    assert session.finalize().state is OperationExecutionState.SUCCEEDED
    journal.close()
    reopened = SqliteOperationEvidenceStore(str(tmp_path / "evidence.sqlite"))
    try:
        final = reopened.get_tree_final_result(execution_id)
        assert final.state == "SUCCEEDED"
        assert final.release_state.value == "RELEASED"
        assert final.result["published_files"]
    finally:
        reopened.close()
        session.close()


def test_final_result_persistence_failure_keeps_lock(tmp_path: Path) -> None:
    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state is OperationExecutionState.SUCCEEDED
        with patch.object(
            journal, "persist_tree_final_result",
            side_effect=RuntimeError("simulated final persistence failure"),
        ):
            result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        with pytest.raises(Exception):
            journal.get_tree_final_result(execution_id)
        lock = journal.get_tree_destination_lock(
            session._root_path(session.authorization)
        )
        assert lock.state.value == "ACTIVE"
    finally:
        durable.close()
        session.close()
        journal.close()

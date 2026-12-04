"""Reference -> Master incorporation design implementation tests."""
from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    CreateWorkspace,
    OpenWorkspace,
    PreparePlan,
    ReferenceChanges,
    ReferenceDraft,
    StartAnalysis,
    StartOperation,
    UpdateMembershipRules,
    UpdateReference,
)
from gipler_engine.contracts.dto import PublishResultDTO
from gipler_engine.contracts.errors import Blocked
from gipler_engine.contracts.results import SnapshotState, TaskState
from gipler_engine.domain.operations.execution import OperationExecutionState
from gipler_engine.domain.operations.plan import OperationDirection, OperationKind
from gipler_engine.infrastructure.runtime.cancellation import CooperativeCancellationToken


def _setup(
    tmp_path: Path,
    master_files: dict[str, str] | None = None,
    reference_files: dict[str, str] | None = None,
    *,
    rules: tuple[tuple[str, str], ...] = (),
):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    for relative, content in (master_files or {}).items():
        path = master / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for relative, content in (reference_files or {}).items():
        path = reference / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    container = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        "ws",
        str(tmp_path / "psr.sqlite"),
    )
    view = container.facade.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "Reference", str(reference), reference_id="ref-1"
        ),
        workspace_id="ws",
    ))
    if rules:
        view = container.facade.update_membership_rules(UpdateMembershipRules(
            "ws", "ref-1", view.revision_id, rules
        ))
    handle = container.facade.start_analysis(StartAnalysis("ws", ("ref-1",)))
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status = container.facade.get_analysis_status(handle.analysis_id)
        if status.state in {
            TaskState.COMPLETED,
            TaskState.PARTIAL,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }:
            break
        time.sleep(0.01)
    result = container.facade.get_analysis_result(handle.analysis_id)
    return container, view, master, reference, handle, result


def _plan(container, result, selection=("new.txt",)):
    return container.facade.prepare_operation_plan(PreparePlan(
        "ref-1",
        tuple(selection),
        result.revision_id,
        workspace_id="ws",
        analysis_id=result.analysis_id,
        direction="REFERENCE_TO_MASTER",
    ))


def _authorize(container, plan) -> None:
    for operation in plan.operations:
        container.facade.authorize_operation(AuthorizeOperation(
            plan.plan_id, operation.operation_id
        ))


def _wait_operation(container, handle):
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status = container.facade.get_operation_status(handle.operation_id)
        if status.task_state in {
            TaskState.COMPLETED,
            TaskState.PARTIAL,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }:
            return status
        time.sleep(0.01)
    raise AssertionError("operation did not finish")


def test_incorporates_regular_file_and_records_direction_and_roots(
    tmp_path: Path,
) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"new.txt": "new"}
    )
    try:
        plan = _plan(container, result)
        assert plan.direction == OperationDirection.REFERENCE_TO_MASTER.value
        assert plan.source_root_path == str(reference)
        assert plan.destination_root_path == str(master)
        assert len(plan.operations) == 1
        operation = plan.operations[0]
        assert operation.kind == OperationKind.INCORPORATE_NEW.value
        _authorize(container, plan)
        execution = container.facade.start_operation(StartOperation(plan.plan_id))
        assert _wait_operation(container, execution).task_state is TaskState.COMPLETED
        assert (master / "new.txt").read_text(encoding="utf-8") == "new"
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        result_view = container.facade.get_operation_result(execution.operation_id)
        assert result_view.results[0]["state"] == "SUCCEEDED"
        intent_id = result_view.results[0]["evidence"][0]["intent_id"]
        published = [
            item for item in container.evidence_store.load(intent_id)
            if item.phase == "PUBLISHED"
        ]
        assert published
        assert published[0].data["direction"] == "REFERENCE_TO_MASTER"
        assert published[0].data["source_root"] == str(reference)
        assert published[0].data["destination_root"] == str(master)
        assert container.psr_store.get_state(
            "ws", "ref-1"
        ).state is SnapshotState.NO_ACCEPTED_PSR
        assert container.facade.open_workspace(
            OpenWorkspace("ws")
        ).rules == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_identical_or_different_master_path_is_not_incorporation(
    tmp_path: Path,
) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path,
        {"same.txt": "same", "different.txt": "master"},
        {"same.txt": "same", "different.txt": "reference", "new.txt": "new"},
    )
    try:
        plan = _plan(container, result, ("same.txt", "different.txt"))
        assert plan.operations == ()
        assert not (master / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_e_r_and_i_r_do_not_generate_incorporation(tmp_path: Path) -> None:
    for domain in ("REFERENCE", "MASTER"):
        case = tmp_path / domain
        case.mkdir()
        container, view, master, reference, handle, result = _setup(
            case,
            {},
            {"new.txt": "new"},
            rules=((domain, "new.txt"),),
        )
        try:
            plan = _plan(container, result)
            assert plan.operations == ()
        finally:
            container.shutdown(timeout_seconds=1.0)


def test_missing_parent_is_planned_and_created_for_incorporation(
    tmp_path: Path,
) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"nested/new.txt": "new"}
    )
    try:
        plan = _plan(container, result, ("nested/new.txt",))
        operation = plan.operations[0]
        assert operation.create_parent_directories is True
        assert operation.parent_directories == ("nested",)
        assert not (master / "nested").exists()
        _authorize(container, plan)
        execution = container.facade.start_operation(StartOperation(plan.plan_id))
        assert _wait_operation(container, execution).task_state is TaskState.COMPLETED
        assert (master / "nested/new.txt").read_text(encoding="utf-8") == "new"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_master_or_disabled_reference_blocks(tmp_path: Path) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"new.txt": "new"}
    )
    try:
        current = container.facade.open_workspace(OpenWorkspace("ws"))
        container.facade.update_reference(UpdateReference(
            "ws", "ref-1", current.revision_id, ReferenceChanges(enabled=False)
        ))
        with pytest.raises(Blocked):
            _plan(container, result)
    finally:
        container.shutdown(timeout_seconds=1.0)

    missing_case = tmp_path / "missing-master"
    missing_case.mkdir()
    container, view, master, reference, handle, result = _setup(
        missing_case, {}, {"new.txt": "new"}
    )
    try:
        import shutil
        shutil.rmtree(master)
        with pytest.raises(Blocked):
            _plan(container, result)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_source_change_and_destination_appearance_block_publication(
    tmp_path: Path,
) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"new.txt": "new"}
    )
    try:
        plan = _plan(container, result)
        _authorize(container, plan)
        (reference / "new.txt").write_text("changed", encoding="utf-8")
        execution = container.facade.start_operation(StartOperation(plan.plan_id))
        assert _wait_operation(container, execution).task_state is TaskState.FAILED
        assert not (master / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)

    appeared_case = tmp_path / "appeared"
    appeared_case.mkdir()
    container, view, master, reference, handle, result = _setup(
        appeared_case, {}, {"new.txt": "new"}
    )
    try:
        plan = _plan(container, result)
        _authorize(container, plan)
        (master / "new.txt").write_text("already", encoding="utf-8")
        with pytest.raises(Blocked):
            container.facade.start_operation(StartOperation(plan.plan_id))
        assert (master / "new.txt").read_text(encoding="utf-8") == "already"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_and_publication_failure_do_not_create_master_file(
    tmp_path: Path,
) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"new.txt": "new"}
    )
    try:
        plan = _plan(container, result)
        _authorize(container, plan)
        token = CooperativeCancellationToken()
        token.cancel()
        report = container.execution.execute(
            plan.plan_id, str(reference), str(master), cancellation=token
        )
        assert report.state is OperationExecutionState.CANCELLED
        assert not (master / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)

    failure_case = tmp_path / "failure"
    failure_case.mkdir()
    container, view, master, reference, handle, result = _setup(
        failure_case, {}, {"new.txt": "new"}
    )
    try:
        plan = _plan(container, result)
        _authorize(container, plan)
        with patch.object(
            container.execution.publisher,
            "publish",
            return_value=PublishResultDTO(
                "FAILED_PREPARATION", detail="simulated publication failure"
            ),
        ):
            report = container.execution.execute(
                plan.plan_id, str(reference), str(master)
            )
        assert report.results[0].state is OperationExecutionState.FAILED
        assert not (master / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_reverse_plan_rejects_wrong_roots_during_execution(tmp_path: Path) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"new.txt": "new"}
    )
    other = tmp_path / "other"
    other.mkdir()
    try:
        plan = _plan(container, result)
        _authorize(container, plan)
        with pytest.raises(Blocked):
            container.execution.execute(
                plan.plan_id, str(other), str(master)
            )
        with pytest.raises(Blocked):
            container.execution.execute(
                plan.plan_id, str(reference), str(other)
            )
        assert not (master / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_failed_incorporation_cleans_created_master_parents(
    tmp_path: Path,
) -> None:
    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"nested/new.txt": "new"}
    )
    try:
        plan = _plan(container, result, ("nested/new.txt",))
        _authorize(container, plan)
        with patch.object(
            container.execution.publisher,
            "publish",
            return_value=PublishResultDTO(
                "FAILED_PREPARATION", detail="simulated publication failure"
            ),
        ):
            report = container.execution.execute(
                plan.plan_id, str(reference), str(master)
            )
        assert report.results[0].state is OperationExecutionState.FAILED
        assert not (master / "nested").exists()
        phases = {
            item.get("phase")
            for item in report.results[0].evidence
            if isinstance(item, dict)
        }
        assert "DIRECTORY_CLEANUP" in phases
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_incorporation_reconciliation_keeps_psr_and_membership_unchanged(
    tmp_path: Path,
) -> None:
    from gipler_engine.application.operations.execution import (
        OperationExecutionService,
    )

    class UnverifiedPublisher:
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

    container, view, master, reference, handle, result = _setup(
        tmp_path, {}, {"new.txt": "new"}
    )
    try:
        plan = _plan(container, result)
        _authorize(container, plan)
        service = OperationExecutionService(
            UnverifiedPublisher(container.safe_publisher),
            container.evidence_store,
            container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = service.execute(plan.plan_id, str(reference), str(master))
        assert report.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert report.results[0].published is True
        assert (master / "new.txt").read_text(encoding="utf-8") == "new"
        state = container.psr_store.get_state("ws", "ref-1")
        assert state.state is SnapshotState.NO_ACCEPTED_PSR
        assert container.facade.open_workspace(
            OpenWorkspace("ws")
        ).rules == ()
    finally:
        container.shutdown(timeout_seconds=1.0)

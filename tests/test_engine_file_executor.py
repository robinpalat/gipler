"""Direct tests for the extracted shared file executor."""
from __future__ import annotations

from gipler_engine.application.operations.execution import (
    _claim_target,
    _release_target,
    new_target_owner,
)
from gipler_engine.application.operations.file_executor import (
    FileExecutionContext,
    FileOperationExecutor,
)
from gipler_engine.application.operations.target_reservations import (
    TargetReservationRegistry,
)
from gipler_engine.contracts.dto import PublishResultDTO
from gipler_engine.domain.operations.plan import PlanState

from .test_engine_operations_execution import (
    FakeEvidence,
    FakePublisher,
    _authorize,
    _engine,
)
from .test_engine_operations_reverse import (
    _authorize as _authorize_reverse,
    _plan as _plan_reverse,
    _setup as _setup_reverse,
)


def _context(plan, *, source_root, destination_root, owner=None,
             plan_state=None):
    return FileExecutionContext(
        plan_id=str(plan.plan_id),
        reference_id=str(plan.reference_id),
        direction=plan.direction,
        plan_state=plan_state or plan.state,
        revision_id=plan.rules_revision_id or str(plan.revision_id),
        source_root_path=str(source_root),
        destination_root_path=str(destination_root),
        target_owner=owner,
    )


def test_shared_executor_runs_forward_successfully(tmp_path) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        result = container.execution.file_executor.execute(
            plan.operations[0],
            _context(plan, source_root=master, destination_root=reference),
        )
        assert result.state.value == "SUCCEEDED"
        assert result.published is True
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shared_executor_runs_reverse_successfully(tmp_path) -> None:
    container, view, master, reference, handle, analysis = _setup_reverse(
        tmp_path, {}, {"new.txt": "new"}
    )
    try:
        plan_view = _plan_reverse(container, analysis)
        _authorize_reverse(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        result = container.execution.file_executor.execute(
            plan.operations[0],
            _context(plan, source_root=reference, destination_root=master),
        )
        assert result.state.value == "SUCCEEDED"
        assert result.published is True
        assert (master / "new.txt").read_text(encoding="utf-8") == "new"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shared_executor_rejects_stale_plan_without_effects(tmp_path) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        result = container.execution.file_executor.execute(
            plan.operations[0],
            _context(
                plan, source_root=master, destination_root=reference,
                plan_state=PlanState.STALE,
            ),
        )
        assert result.state.value == "STALE"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shared_executor_rejects_unauthorized_operation_without_effects(
    tmp_path,
) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        plan = container.planning.get_plan(plan_view.plan_id)
        result = container.execution.file_executor.execute(
            plan.operations[0],
            _context(plan, source_root=master, destination_root=reference),
        )
        assert result.state.value == "BLOCKED"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shared_executor_preserves_publication_failure_result(tmp_path) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        executor = FileOperationExecutor(
            FakePublisher(result=PublishResultDTO(
                "FAILED_PREPARATION", detail="simulated failure"
            )),
            FakeEvidence(),
            container.revalidation,
            container.execution.directory_creator,
            container.execution.reservations,
        )
        result = executor.execute(
            plan.operations[0],
            _context(plan, source_root=master, destination_root=reference),
        )
        assert result.state.value == "FAILED"
        assert result.published is False
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shared_executor_accepts_owned_tree_child(tmp_path) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        registry = TargetReservationRegistry()
        owner = registry.new_owner()
        assert registry.reserve_subtree(str(reference), owner)
        executor = FileOperationExecutor(
            container.safe_publisher,
            container.evidence_store,
            container.revalidation,
            container.execution.directory_creator,
            registry,
        )
        try:
            result = executor.execute(
                plan.operations[0],
                _context(
                    plan, source_root=master, destination_root=reference,
                    owner=owner,
                ),
            )
        finally:
            registry.release(str(reference), owner)
        assert result.state.value == "SUCCEEDED"
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        assert registry.active_paths() == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_shared_executor_rejects_unowned_child_of_reserved_tree(tmp_path) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        registry = TargetReservationRegistry()
        owner = registry.new_owner()
        wrong = registry.new_owner()
        assert registry.reserve_subtree(str(reference), owner)
        executor = FileOperationExecutor(
            container.safe_publisher,
            container.evidence_store,
            container.revalidation,
            container.execution.directory_creator,
            registry,
        )
        try:
            result = executor.execute(
                plan.operations[0],
                _context(plan, source_root=master, destination_root=reference),
            )
            assert result.state.value == "BLOCKED"
            assert not (reference / "new.txt").exists()

            result = executor.execute(
                plan.operations[0],
                _context(
                    plan, source_root=master, destination_root=reference,
                    owner=wrong,
                ),
            )
            assert result.state.value == "BLOCKED"
            assert not (reference / "new.txt").exists()
        finally:
            registry.release(str(reference), owner)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_coordinator_forwards_target_owner_to_shared_executor(tmp_path) -> None:
    container, view, _, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    owner = new_target_owner()
    assert _claim_target(str(reference), owner) is True
    try:
        _authorize(container, plan_view)
        report = container.execution.execute(
            plan_view.plan_id, str(master), str(reference),
            target_owner=owner,
        )
        assert report.results[0].state.value == "SUCCEEDED"
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
    finally:
        _release_target(str(reference), owner)
        container.shutdown(timeout_seconds=1.0)

"""Pre-effect gate integration tests for durable authority (B2)."""
from __future__ import annotations

import os
from pathlib import Path

from gipler_engine.application.operations.file_executor import FileExecutionContext
from gipler_engine.authority import (
    AuthorityLockManager,
    AuthorityService,
    AuthorityStore,
    PlanAuthorityGuard,
)

from .test_engine_operations_execution import _authorize, _engine


def _context(plan, master: Path, reference: Path, validator) -> FileExecutionContext:
    return FileExecutionContext(
        plan_id=str(plan.plan_id),
        reference_id=str(plan.reference_id),
        direction=plan.direction,
        plan_state=plan.state,
        revision_id=plan.rules_revision_id or str(plan.revision_id),
        source_root_path=str(master),
        destination_root_path=str(reference),
        authority_validator=validator,
    )


def _authority(tmp_path: Path):
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="gate")
    return store, service


def test_publication_requires_active_authority(tmp_path: Path) -> None:
    container, _view, _ref, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    store, service = _authority(tmp_path)
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        operation = plan.operations[0]
        destination = reference / "new.txt"
        guard = PlanAuthorityGuard(
            service, plan, str(master), str(reference), "exec-gate"
        )
        with guard:
            context = _context(
                plan, master, reference, guard.validator_for(str(destination))
            )
            result = container.execution.file_executor.execute(operation, context)
        assert result.state.value == "SUCCEEDED"
        assert destination.read_text(encoding="utf-8") == "new"
    finally:
        container.shutdown(timeout_seconds=1.0)
        store.close()


def test_publication_blocked_when_authority_lost(tmp_path: Path) -> None:
    container, _view, _ref, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    store, service = _authority(tmp_path)
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        operation = plan.operations[0]
        destination = reference / "new.txt"
        guard = PlanAuthorityGuard(
            service, plan, str(master), str(reference), "exec-gate"
        )
        with guard:
            # Invalidate durable authority; the barrier must refuse the effect.
            service.store.mark_recovery(guard.acquisition.acquisition_id, "test")
            context = _context(
                plan, master, reference, guard.validator_for(str(destination))
            )
            result = container.execution.file_executor.execute(operation, context)
        assert result.state.value == "BLOCKED"
        assert not destination.exists()
    finally:
        container.shutdown(timeout_seconds=1.0)
        store.close()


def test_publication_blocked_without_validator_context(tmp_path: Path) -> None:
    """A guard validator that points at an unleased resource is refused."""
    container, _view, _ref, master, reference, plan_view = _engine(
        tmp_path, {"new.txt": "new"}, {}
    )
    store, service = _authority(tmp_path)
    try:
        _authorize(container, plan_view)
        plan = container.planning.get_plan(plan_view.plan_id)
        operation = plan.operations[0]
        guard = PlanAuthorityGuard(
            service, plan, str(master), str(reference), "exec-gate"
        )
        with guard:
            # Ask for a destination that was never part of the acquisition.
            other = reference / "other.txt"
            context = _context(plan, master, reference, guard.validator_for(str(other)))
            result = container.execution.file_executor.execute(operation, context)
        assert result.state.value == "BLOCKED"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)
        store.close()


def test_delete_finalization_retires_resource(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from gipler_engine.authority import (
        AuthorityLockManager,
        AuthorityService,
        AuthorityStore,
        AcquisitionGuard,
        ScopeRequest,
        resolve_target,
        EXCLUSIVE,
        FILE,
    )
    from gipler_engine.domain.operations.plan import OperationKind

    target = tmp_path / "a.txt"
    target.write_text("x", encoding="utf-8")
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    service = AuthorityService(store, locker, process_instance_id="delete")
    try:
        ident = resolve_target(str(target), FILE)
        acquisition = service.acquire([ScopeRequest(ident, EXCLUSIVE)],
                                      request_key="del")
        service.begin_build(acquisition)
        service.record_created(acquisition, "exec-del")
        service.link(acquisition, "exec-del")
        plan = SimpleNamespace(operations=(
            SimpleNamespace(kind=OperationKind.DELETE, relative_path="a.txt"),
        ))
        guard = AcquisitionGuard(service, acquisition, plan, str(tmp_path))
        target.unlink()
        guard.close()
        resource = store.get_resource(acquisition.resource_ids[0])
        assert resource["retired_at"] is not None
        assert resource["object_id"] is None
    finally:
        store.close()

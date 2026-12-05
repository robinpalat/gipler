"""Contract tests for engine-level operation authorization."""
from __future__ import annotations

import pytest

from gipler_engine.application.operations.authorization import (
    OperationAuthorizationService,
)
from gipler_engine.application.operations.planning import OperationPlanStore
from gipler_engine.contracts.errors import Blocked, NotFound, ValidationError
from gipler_engine.domain.operations.plan import (
    OperationAuthorizationState,
    OperationKind,
    OperationPlan,
    PlannedOperation,
    PlanState,
)
from gipler_engine.domain.operations.preconditions import OperationPrecondition
from gipler_engine.domain.shared.ids import (
    AnalysisId,
    OperationId,
    PlanId,
    ReferenceId,
    RevisionId,
    RootId,
    WorkspaceId,
)
from gipler_engine.domain.shared.paths import RelativePath


def _operation(operation_id, kind=OperationKind.COPY_NEW, blockers=()):
    return PlannedOperation(
        OperationId(operation_id),
        kind,
        RelativePath(f"{operation_id}.txt"),
        RootId("master"),
        RootId("reference"),
        OperationPrecondition(source_hash="hash"),
        blockers=tuple(blockers),
    )


def _service(*operations):
    store = OperationPlanStore()
    plan = OperationPlan(
        PlanId("plan"),
        ReferenceId("reference"),
        RevisionId("revision"),
        workspace_id=WorkspaceId("workspace"),
        analysis_id=AnalysisId("analysis"),
        state=PlanState.DRAFT,
        operations=tuple(operations),
    )
    store.put(plan)
    return store, OperationAuthorizationService(store)


def _state(store, operation_id):
    return store.get("plan").operation(OperationId(operation_id)).authorization_state


def test_blocked_operation_cannot_be_authorized_individually():
    store, service = _service(
        _operation("blocked", blockers=("destination changed",))
    )
    with pytest.raises(Blocked):
        service.authorize("plan", "blocked")
    assert _state(store, "blocked") is OperationAuthorizationState.PENDING


def test_batch_with_blocked_operation_rejects_whole_batch():
    store, service = _service(
        _operation("safe"),
        _operation("update", OperationKind.REPLACE_MODIFIED),
        _operation("blocked", blockers=("conflict",)),
    )
    with pytest.raises(Blocked):
        service.authorize_entries(
            "plan", ("safe", "update", "blocked")
        )
    assert _state(store, "safe") is OperationAuthorizationState.PENDING
    assert _state(store, "update") is OperationAuthorizationState.PENDING
    assert _state(store, "blocked") is OperationAuthorizationState.PENDING


def test_batch_rejects_delete_and_incorporate_before_any_authorization():
    store, service = _service(
        _operation("safe"),
        _operation("delete", OperationKind.DELETE),
        _operation("incorporate", OperationKind.INCORPORATE_NEW),
    )
    with pytest.raises(ValidationError):
        service.authorize_entries("plan", ("safe", "delete"))
    assert _state(store, "safe") is OperationAuthorizationState.PENDING
    with pytest.raises(ValidationError):
        service.authorize_entries("plan", ("incorporate",))
    assert _state(store, "incorporate") is OperationAuthorizationState.PENDING


def test_batch_accepts_safe_and_update_without_blockers():
    store, service = _service(
        _operation("safe"),
        _operation("update", OperationKind.REPLACE_MODIFIED),
    )
    authorizations = service.authorize_entries("plan", ("safe", "update"))
    assert len(authorizations) == 2
    assert _state(store, "safe") is OperationAuthorizationState.AUTHORIZED
    assert _state(store, "update") is OperationAuthorizationState.AUTHORIZED


def test_batch_missing_id_does_not_partially_authorize():
    store, service = _service(_operation("safe"))
    with pytest.raises(NotFound):
        service.authorize_entries("plan", ("safe", "missing"))
    assert _state(store, "safe") is OperationAuthorizationState.PENDING

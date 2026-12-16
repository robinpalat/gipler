"""One row per file: membership actions replace a pending operation's kind."""
from __future__ import annotations

from pathlib import Path

from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    OpenWorkspace,
    PreparePlan,
    SetOperationAction,
    UpdateMembershipRules,
)
from gipler_engine.domain.operations.execution import OperationExecutionState
from gipler_engine.domain.operations.plan import OperationKind

from tests.test_engine_operations_execution import (
    _analyze,
    _workspace_container,
)


def _rules(container, workspace_id: str) -> set[tuple[str, str]]:
    view = container.facade.open_workspace(OpenWorkspace(workspace_id))
    return {(str(rule.domain), str(rule.relative_path)) for rule in view.rules}


def _plan(container, view, reference_id, *, membership_actions=True):
    result = _analyze(container, view, reference_id)
    plan = container.facade.prepare_operation_plan(PreparePlan(
        reference_id, (), result.revision_id,
        workspace_id=view.workspace_id,
        analysis_id=result.analysis_id,
        membership_actions=membership_actions,
    ))
    return plan, result


def _by_kind(plan, kind):
    return [
        operation for operation in plan.operations
        if str(operation.kind) == kind.value
    ]


def _authorize(container, plan, operation_ids) -> None:
    for operation_id in operation_ids:
        container.facade.authorize_operation(
            AuthorizeOperation(plan.plan_id, operation_id)
        )


def _run_ids(container, plan, master, reference, operation_ids):
    return container.execution.execute(
        plan.plan_id, str(master), str(reference),
        operation_ids=tuple(operation_ids),
    )


def test_plan_has_one_row_per_file(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "nuevo"}, {"ref-only.txt": "ref"},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        paths = [operation.relative_path for operation in plan.operations]
        assert len(paths) == len(set(paths))
        # Indeterminar no añade filas: sólo existe la operación del maestro.
        assert not _by_kind(plan, OperationKind.INDETERMINATE)
        assert len(_by_kind(plan, OperationKind.COPY_NEW)) == 1
        # Los nuevos de la referencia tienen una fila pendiente de decisión,
        # no una exclusión ya decidida.
        assert [
            item.relative_path for item in _by_kind(plan, OperationKind.UNDECIDED)
        ] == ["ref-only.txt"]
        assert not _by_kind(plan, OperationKind.EXCLUDE)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_indeterminate_replaces_the_copy_action(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "nuevo"}, {},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        copy = _by_kind(plan, OperationKind.COPY_NEW)[0]
        updated = container.facade.set_operation_action(SetOperationAction(
            plan.plan_id, copy.operation_id, OperationKind.INDETERMINATE.value,
        ))
        assert len(updated.operations) == len(plan.operations)
        operation = next(
            item for item in updated.operations
            if item.operation_id == copy.operation_id
        )
        assert str(operation.kind) == "INDETERMINATE"
        _authorize(container, updated, (copy.operation_id,))
        report = _run_ids(
            container, plan, master, reference, (copy.operation_id,)
        )
        assert not (reference / "new.txt").exists()
        assert ("MASTER", "new.txt") in _rules(container, view.workspace_id)
        result = report.results[0]
        assert result.state is OperationExecutionState.SUCCEEDED
        assert result.detail == "Indeterminación aplicada"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_exclude_action_is_applied(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {}, {"ref-only.txt": "ref"},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        pending = _by_kind(plan, OperationKind.UNDECIDED)[0]
        updated = container.facade.set_operation_action(SetOperationAction(
            plan.plan_id, pending.operation_id, OperationKind.EXCLUDE.value,
        ))
        assert [
            item.operation_id for item in _by_kind(updated, OperationKind.EXCLUDE)
        ] == [pending.operation_id]
        _authorize(container, updated, (pending.operation_id,))
        report = _run_ids(
            container, plan, master, reference, (pending.operation_id,)
        )
        assert ("REFERENCE", "ref-only.txt") in _rules(
            container, view.workspace_id
        )
        assert report.results[0].detail == "Exclusión aplicada"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_undecided_is_neither_authorizable_nor_executable(
    tmp_path: Path,
) -> None:
    import pytest

    from gipler_engine.contracts.errors import ValidationError

    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {}, {"ref-only.txt": "ref"},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        pending = _by_kind(plan, OperationKind.UNDECIDED)[0]
        with pytest.raises(ValidationError):
            container.facade.authorize_operation(AuthorizeOperation(
                plan.plan_id, pending.operation_id,
            ))
        report = _run_ids(
            container, plan, master, reference, (pending.operation_id,)
        )
        assert report.results[0].state is OperationExecutionState.BLOCKED
        assert "no decision" in report.results[0].detail
        assert not _rules(container, view.workspace_id)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_action_change_requires_pending_state(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "nuevo"}, {},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        copy = _by_kind(plan, OperationKind.COPY_NEW)[0]
        _authorize(container, plan, (copy.operation_id,))
        from gipler_engine.contracts.errors import Blocked
        import pytest

        with pytest.raises(Blocked):
            container.facade.set_operation_action(SetOperationAction(
                plan.plan_id, copy.operation_id,
                OperationKind.INDETERMINATE.value,
            ))
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_dispatch_mixes_physical_and_membership(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "nuevo"}, {"ref-only.txt": "ref"},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        copy = _by_kind(plan, OperationKind.COPY_NEW)[0]
        pending = _by_kind(plan, OperationKind.UNDECIDED)[0]
        plan = container.facade.set_operation_action(SetOperationAction(
            plan.plan_id, pending.operation_id, OperationKind.EXCLUDE.value,
        ))
        exclude = _by_kind(plan, OperationKind.EXCLUDE)[0]
        ids = (copy.operation_id, exclude.operation_id)
        _authorize(container, plan, ids)
        report = _run_ids(container, plan, master, reference, ids)
        assert (reference / "new.txt").read_text(encoding="utf-8") == "nuevo"
        rules = _rules(container, view.workspace_id)
        assert ("REFERENCE", "ref-only.txt") in rules
        assert ("MASTER", "new.txt") not in rules
        assert {result.operation_kind for result in report.results} == {
            "COPY_NEW", "EXCLUDE",
        }
        assert report.state is OperationExecutionState.SUCCEEDED
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_incompatible_provenance_is_blocked(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {}, {"ref-only.txt": "ref"},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        pending = _by_kind(plan, OperationKind.UNDECIDED)[0]
        plan = container.facade.set_operation_action(SetOperationAction(
            plan.plan_id, pending.operation_id, OperationKind.EXCLUDE.value,
        ))
        exclude = _by_kind(plan, OperationKind.EXCLUDE)[0]
        _authorize(container, plan, (exclude.operation_id,))
        # El archivo pasa a existir también en el maestro: ya no es sólo-referencia.
        (master / "ref-only.txt").write_text("master", encoding="utf-8")
        report = _run_ids(
            container, plan, master, reference, (exclude.operation_id,)
        )
        assert ("REFERENCE", "ref-only.txt") not in _rules(
            container, view.workspace_id
        )
        assert report.results[0].state is OperationExecutionState.BLOCKED
        assert "not new in the reference" in report.results[0].detail
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_revision_conflict_is_reported(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "nuevo"}, {},
    )
    try:
        plan, _result = _plan(container, view, reference_id)
        copy = _by_kind(plan, OperationKind.COPY_NEW)[0]
        updated = container.facade.set_operation_action(SetOperationAction(
            plan.plan_id, copy.operation_id, OperationKind.INDETERMINATE.value,
        ))
        _authorize(container, updated, (copy.operation_id,))
        workspace = container.facade.open_workspace(
            OpenWorkspace(view.workspace_id)
        )
        # Cambio concurrente posterior a la planificación.
        container.facade.update_membership_rules(UpdateMembershipRules(
            view.workspace_id, reference_id, workspace.revision_id,
            (("REFERENCE", "otra.txt"),),
        ))
        report = _run_ids(
            container, plan, master, reference, (copy.operation_id,)
        )
        assert ("MASTER", "new.txt") not in _rules(
            container, view.workspace_id
        )
        assert report.results[0].state is OperationExecutionState.STALE
        assert "stale" in report.results[0].detail.casefold()
    finally:
        container.shutdown(timeout_seconds=1.0)

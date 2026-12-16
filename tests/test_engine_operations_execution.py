"""Phase-2 Operations tests: safe copy execution and failure handling."""
from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.operations.execution import OperationExecutionService
from gipler_engine.application.operations.revalidation import OperationRevalidationService
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AuthorizeOperation,
    CreateWorkspace,
    OpenWorkspace,
    PreparePlan,
    PrepareTreePlan,
    ReferenceChanges,
    ReferenceDraft,
    StartAnalysis,
    StartOperation,
    UpdateReference,
)
from gipler_engine.contracts.dto import PublishResultDTO
from gipler_engine.contracts.errors import Blocked, StaleRevision, ValidationError
from gipler_engine.contracts.results import SnapshotState, TaskState, Validity
from gipler_engine.domain.operations.plan import OperationAuthorizationState
from gipler_engine.infrastructure.filesystem.hasher import LocalContentHasher
from gipler_engine.infrastructure.publishing import safe_publisher
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository
from gipler_engine.infrastructure.runtime.cancellation import CooperativeCancellationToken


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _workspace_container(
    tmp_path: Path,
    master_files: dict[str, str],
    reference_files: dict[str, str],
    *,
    sync_destination: str | None = None,
    capabilities: tuple[str, ...] = ("destination", "sync"),
):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    for relative, content in master_files.items():
        _write(master / relative, content)
    for relative, content in reference_files.items():
        _write(reference / relative, content)
    sync_destination = (
        str(reference) if sync_destination is None else sync_destination
    )
    config = tmp_path / "config"
    store = FileWorkspaceRepository(str(config))
    service = WorkspaceService(store)
    view = service.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "R",
            str(reference),
            sync_destination=sync_destination,
            capabilities=capabilities,
        ),
    ))
    reference_id = view.references[0].reference_id
    container = build_engine(str(config), str(tmp_path / "evidence.sqlite"), view.workspace_id)
    return container, view, reference_id, master, reference


def _analyze(container, view, reference_id):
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
    return container.facade.get_analysis_result(handle.analysis_id)


def _engine(
    tmp_path: Path,
    master_files: dict[str, str],
    reference_files: dict[str, str],
    *,
    sync_destination: str | None = None,
    capabilities: tuple[str, ...] = ("destination", "sync"),
):
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path,
        master_files,
        reference_files,
        sync_destination=sync_destination,
        capabilities=capabilities,
    )
    result = _analyze(container, view, reference_id)
    plan = container.facade.prepare_operation_plan(PreparePlan(
        reference_id, (), result.revision_id,
        workspace_id=view.workspace_id, analysis_id=result.analysis_id,
    ))
    return container, view, reference_id, master, reference, plan


def test_partial_analysis_cannot_prepare_plans(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {"unreadable.txt": "secret"},
    )
    unreadable = reference / "unreadable.txt"
    try:
        unreadable.chmod(0o000)
        result = _analyze(container, view, reference_id)
        assert result.validity is Validity.PARTIAL
        with pytest.raises(ValidationError):
            container.facade.prepare_operation_plan(PreparePlan(
                reference_id, (), result.revision_id,
                workspace_id=view.workspace_id,
                analysis_id=result.analysis_id,
            ))
        with pytest.raises(ValidationError):
            container.facade.prepare_tree_plan(PrepareTreePlan(
                reference_id, "new.txt", result.revision_id,
                workspace_id=view.workspace_id,
                analysis_id=result.analysis_id,
            ))
        # Un análisis completo vuelve a permitir planificar.
        unreadable.chmod(0o644)
        result = _analyze(container, view, reference_id)
        assert result.validity is Validity.COMPLETE
        plan = container.facade.prepare_operation_plan(PreparePlan(
            reference_id, (), result.revision_id,
            workspace_id=view.workspace_id, analysis_id=result.analysis_id,
        ))
        assert plan.operations
    finally:
        if unreadable.exists():
            unreadable.chmod(0o644)
        container.shutdown(timeout_seconds=1.0)


def _authorize(container, plan, operation_ids=None) -> None:
    ids = operation_ids or tuple(operation.operation_id for operation in plan.operations)
    for operation_id in ids:
        container.facade.authorize_operation(AuthorizeOperation(
            plan.plan_id, operation_id,
        ))


def _run(container, plan, master: Path, reference: Path,
         service: OperationExecutionService | None = None, token=None):
    executor = service or container.execution
    return executor.execute(
        plan.plan_id, str(master), str(reference),
        cancellation=token, operation_ids=None,
    )


class FakeEvidence:
    def __init__(self, complete_fails: bool = False, begin_fails: bool = False,
                 uncertain_fails: bool = False):
        self.complete_fails = complete_fails
        self.begin_fails = begin_fails
        self.uncertain_fails = uncertain_fails
        self.phases = []
        self.uncertain = []
        self.intents = []

    def begin_intent(self, intent):
        if self.begin_fails:
            raise RuntimeError("evidence unavailable")
        self.intents.append(intent)
        return "intent-1"

    def record_phase(self, intent_id, phase, evidence):
        self.phases.append((intent_id, phase, evidence))

    def complete(self, intent_id, status, data):
        if self.complete_fails:
            raise RuntimeError("evidence completion failed")
        self.phases.append((intent_id, "COMPLETED", data))

    def mark_uncertain(self, intent_id, reason):
        if self.uncertain_fails:
            raise RuntimeError("uncertainty journal unavailable")
        self.uncertain.append((intent_id, reason))

    def load(self, intent_id):
        return ()

    def list_pending_reconciliation(self):
        return ()


class FakePublisher:
    def __init__(self, result: PublishResultDTO | None = None,
                 fail_for: str = "", published_but_unverified: bool = False,
                 write_on_publish: bool = False):
        self.result = result
        self.fail_for = fail_for
        self.published_but_unverified = published_but_unverified
        self.write_on_publish = write_on_publish
        self.calls = []

    def publish(self, request):
        self.calls.append(request)
        if self.fail_for and request.destination_path.endswith(self.fail_for):
            return PublishResultDTO("FAILED_PREPARATION", detail="simulated failure")
        if self.published_but_unverified:
            if self.write_on_publish:
                Path(request.destination_path).write_bytes(Path(request.source_path).read_bytes())
            return PublishResultDTO(
                "FAILED_VERIFICATION", published=True, verified=False,
                detail="simulated post-publication verification failure",
            )
        if self.result is not None:
            return self.result
        # A benign fake for failure-path tests: no physical write.
        return PublishResultDTO(
            "SUCCEEDED", published=True, verified=True,
            durability="confirmed",
        )


def test_copy_new_and_replace_modified_are_physically_executed(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path,
        {"new.txt": "new", "modified.txt": "master"},
        {"modified.txt": "old"},
    )
    try:
        replace_operation = next(
            operation for operation in plan.operations
            if operation.relative_path == "modified.txt"
        )
        assert replace_operation.create_parent_directories is False
        assert replace_operation.parent_directories == ()
        _authorize(container, plan)
        report = _run(container, plan, master, reference)
        assert {result.state.value for result in report.results} == {"SUCCEEDED"}
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        assert (reference / "modified.txt").read_text(encoding="utf-8") == "master"
        assert report.state.value == "SUCCEEDED"
        for result in report.results:
            intent_id = result.evidence[0]["intent_id"]
            phases = container.evidence_store.load(intent_id)
            assert any(item.phase == "COMPLETED" for item in phases)
        assert container.evidence_store.list_pending_reconciliation() == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_facade_start_operation_returns_and_confirms_result(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        handle = container.facade.start_operation(StartOperation(plan.plan_id))
        deadline = time.monotonic() + 5.0
        status = container.facade.get_operation_status(handle.operation_id)
        while time.monotonic() < deadline and status.state.value in {
            "READY", "EXECUTING",
        }:
            time.sleep(0.01)
            status = container.facade.get_operation_status(handle.operation_id)
        assert status.state.value == "COMPLETED"
        assert status.code == "SUCCEEDED"
        result = container.facade.get_operation_result(handle.operation_id)
        assert result.results[0]["state"] == "SUCCEEDED"
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_source_absent_after_authorization_is_blocked(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        (master / "new.txt").unlink()
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "BLOCKED"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_destination_parent_symlink_is_blocked(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("outside", encoding="utf-8")
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"dir/file": "source"}, {},
    )
    try:
        (reference / "dir").symlink_to(outside, target_is_directory=True)
        _authorize(container, plan)
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "BLOCKED"
        assert (outside / "file").read_text(encoding="utf-8") == "outside"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unauthorized_operation_does_not_publish(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "BLOCKED"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_stale_plan_does_not_publish(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        container.planning.invalidate(plan.plan_id, "context changed")
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "STALE"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_authorized_source_and_destination_changes_are_rejected(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new", "replace.txt": "master"}, {"replace.txt": "old"},
    )
    try:
        _authorize(container, plan)
        (master / "new.txt").write_text("changed after auth", encoding="utf-8")
        report = _run(container, plan, master, reference)
        by_path = {item.relative_path: item for item in report.results}
        assert by_path["new.txt"].state.value == "STALE"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_destination_changed_during_conditional_publish_is_not_overwritten(
    tmp_path: Path,
) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"},
    )
    try:
        _authorize(container, plan)
        destination = str(reference / "replace.txt")
        real_exchange = safe_publisher._exchange_paths

        def racing_exchange(first, second):
            if second == destination:
                Path(destination).write_text("concurrent", encoding="utf-8")
            return real_exchange(first, second)

        with pytest.MonkeyPatch.context() as monkey:
            monkey.setattr(safe_publisher, "_exchange_paths", racing_exchange)
            report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "RECONCILIATION_REQUIRED"
        assert report.results[0].published is True
        assert Path(destination).read_text(encoding="utf-8") == "concurrent"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_rollback_does_not_overwrite_external_post_exchange_replacement(
    tmp_path: Path,
) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"},
    )
    try:
        _authorize(container, plan)
        destination = str(reference / "replace.txt")
        real_hash = safe_publisher._hash_file
        real_exchange = safe_publisher._exchange_paths
        replaced = {"done": False}
        changed_before_exchange = {"done": False}

        def racing_exchange(first, second):
            if second == destination and not changed_before_exchange["done"]:
                Path(destination).write_text("concurrent old", encoding="utf-8")
                changed_before_exchange["done"] = True
            return real_exchange(first, second)

        def racing_hash(path):
            value = real_hash(path)
            if not replaced["done"] and path.endswith(".tmp"):
                published = Path(destination).read_bytes()
                external = Path(destination + ".external")
                external.write_bytes(published)
                os.chmod(external, 0o600)
                os.replace(external, destination)
                replaced["done"] = True
            return value

        with pytest.MonkeyPatch.context() as monkey:
            monkey.setattr(safe_publisher, "_exchange_paths", racing_exchange)
            monkey.setattr(safe_publisher, "_hash_file", racing_hash)
            report = _run(container, plan, master, reference)
        assert replaced["done"] is True
        assert report.results[0].state.value == "RECONCILIATION_REQUIRED"
        assert report.results[0].published is True
        assert Path(destination).read_text(encoding="utf-8") == "master"
        assert stat.S_IMODE(Path(destination).stat().st_mode) == 0o600
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_is_blocked_when_conditional_exchange_is_unavailable(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"},
    )
    try:
        _authorize(container, plan)
        with pytest.MonkeyPatch.context() as monkey:
            monkey.setattr(
                safe_publisher, "_exchange_paths", lambda _first, _second: False
            )
            report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "BLOCKED"
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "old"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_copy_new_destination_created_after_auth_is_blocked(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        (reference / "new.txt").write_text("interloper", encoding="utf-8")
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "BLOCKED"
        assert (reference / "new.txt").read_text(encoding="utf-8") == "interloper"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_destination_change_and_type_change_are_blocked(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"},
    )
    try:
        _authorize(container, plan)
        (reference / "replace.txt").write_text("changed", encoding="utf-8")
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "STALE"
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "changed"

        (reference / "replace.txt").unlink()
        (reference / "replace.txt").mkdir()
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "BLOCKED"
        assert (reference / "replace.txt").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_parent_is_created_for_copy_new(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"nested/new.txt": "new"}, {},
    )
    try:
        assert plan.operations[0].create_parent_directories is True
        assert plan.operations[0].parent_directories == ("nested",)
        assert not (reference / "nested").exists()
        _authorize(container, plan)
        report = _run(container, plan, master, reference)
        assert report.results[0].state.value == "SUCCEEDED"
        assert (reference / "nested/new.txt").read_text(encoding="utf-8") == "new"
        intent_id = report.results[0].evidence[0]["intent_id"]
        phases = {item.phase: item.data for item in container.evidence_store.load(intent_id)}
        assert phases["DIRECTORY_PREPARED"]["created"][0]["relative_path"] == "nested"
        assert phases["COMPLETED"]["published"] is True
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_failed_preparation_preserves_previous_destination(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"},
    )
    try:
        _authorize(container, plan)
        publisher = FakePublisher(result=PublishResultDTO(
            "FAILED_PREPARATION", detail="simulated temp failure"
        ))
        service = OperationExecutionService(
            publisher, FakeEvidence(), container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=service)
        assert report.results[0].state.value == "FAILED"
        assert report.results[0].published is False
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "old"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_post_publication_failure_requires_reconciliation(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        evidence = FakeEvidence()
        publisher = FakePublisher(published_but_unverified=True, write_on_publish=True)
        service = OperationExecutionService(
            publisher, evidence, container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=service)
        assert report.results[0].state.value == "RECONCILIATION_REQUIRED"
        assert report.results[0].published is True
        assert report.results[0].reconciliation_required is True
        assert report.results[0].reconciliation_recorded is True
        assert evidence.uncertain
        assert (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_evidence_failure_before_and_after_publication(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        failing_begin = OperationExecutionService(
            FakePublisher(), FakeEvidence(begin_fails=True), container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=failing_begin)
        assert report.results[0].state.value == "FAILED"
        assert not (reference / "new.txt").exists()

        failing_complete = OperationExecutionService(
            FakePublisher(), FakeEvidence(complete_fails=True), container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=failing_complete)
        assert report.results[0].state.value == "RECONCILIATION_REQUIRED"
        assert report.results[0].reconciliation_recorded is True

        failing_everything = OperationExecutionService(
            FakePublisher(published_but_unverified=True, write_on_publish=True),
            FakeEvidence(complete_fails=True, uncertain_fails=True),
            container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=failing_everything)
        assert report.results[0].state.value == "RECONCILIATION_REQUIRED"
        assert report.results[0].published is True
        assert report.results[0].journal_confirmed is False
        assert report.results[0].reconciliation_recorded is False
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_facade_reports_unrecorded_reconciliation_honestly(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        with patch.object(container.evidence_store, "complete",
                          side_effect=RuntimeError("journal down")),              patch.object(container.evidence_store, "mark_uncertain",
                          side_effect=RuntimeError("journal still down")):
            handle = container.facade.start_operation(StartOperation(plan.plan_id))
            deadline = time.monotonic() + 5.0
            status = container.facade.get_operation_status(handle.operation_id)
            while time.monotonic() < deadline and status.state.value in {
                "READY", "EXECUTING",
            }:
                time.sleep(0.01)
                status = container.facade.get_operation_status(handle.operation_id)
            assert status.state.value == "PARTIAL"
            assert status.code == "RECONCILIATION_REQUIRED"
            assert status.reconciliation_recorded is False
            assert "not durably recorded" in status.message
            result = container.facade.get_operation_result(handle.operation_id)
            assert result.results[0]["published"] is True
            assert result.results[0]["journal_confirmed"] is False
            assert result.results[0]["reconciliation_recorded"] is False
            assert (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_before_publish_is_safe(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        token = CooperativeCancellationToken()
        token.cancel()
        report = _run(container, plan, master, reference, token=token)
        assert report.results[0].state.value == "CANCELLED"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_one_failure_does_not_stop_independent_operations(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"bad.txt": "bad", "good.txt": "good"}, {},
    )
    try:
        _authorize(container, plan)
        publisher = FakePublisher(fail_for="bad.txt")
        # The real publisher is only replaced for this execution; good.txt is
        # still reported independently even though the fake does not write it.
        service = OperationExecutionService(
            publisher, FakeEvidence(), container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = service.execute(plan.plan_id, str(master), str(reference))
        states = {item.relative_path: item.state.value for item in report.results}
        assert states["bad.txt"] == "FAILED"
        assert states["good.txt"] == "SUCCEEDED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_two_executions_claiming_the_same_destination_are_serialized(tmp_path: Path) -> None:
    from gipler_engine.application.operations.execution import (
        _ACTIVE_LOCK, _ACTIVE_TARGETS,
    )

    destination = str(tmp_path / "claimed.txt")
    with _ACTIVE_LOCK:
        _ACTIVE_TARGETS.add(destination)
    try:
        from gipler_engine.application.operations.execution import _claim_target
        assert _claim_target(destination) is False
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_TARGETS.discard(destination)


def _wait_operation(container, handle):
    deadline = time.monotonic() + 5.0
    status = container.facade.get_operation_status(handle.operation_id)
    while (
        time.monotonic() < deadline
        and status.state.value in {"READY", "EXECUTING"}
    ):
        time.sleep(0.01)
        status = container.facade.get_operation_status(handle.operation_id)
    return status


def test_operations_write_only_to_sync_destination(tmp_path: Path) -> None:
    destination = tmp_path / "sync-destination"
    destination.mkdir()
    container, view, _, master, reference, plan = _engine(
        tmp_path,
        {"new.txt": "new"},
        {},
        sync_destination=str(destination),
    )
    try:
        assert plan.sync_destination == str(destination)
        _authorize(container, plan)
        handle = container.facade.start_operation(StartOperation(plan.plan_id))
        assert _wait_operation(container, handle).state.value == "COMPLETED"
        assert (destination / "new.txt").read_text(encoding="utf-8") == "new"
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_operations_are_blocked_without_sync_destination(tmp_path: Path) -> None:
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {}, sync_destination=""
    )
    try:
        result = _analyze(container, view, reference_id)
        with pytest.raises(Blocked):
            container.facade.prepare_operation_plan(PreparePlan(
                reference_id, (), result.revision_id,
                workspace_id=view.workspace_id, analysis_id=result.analysis_id,
            ))
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_operations_are_blocked_with_invalid_sync_destination(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing-destination"
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {}, sync_destination=str(missing)
    )
    try:
        result = _analyze(container, view, reference_id)
        with pytest.raises(Blocked):
            container.facade.prepare_operation_plan(PreparePlan(
                reference_id, (), result.revision_id,
                workspace_id=view.workspace_id, analysis_id=result.analysis_id,
            ))
        assert not missing.exists()
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_operations_are_blocked_without_sync_capability(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "sync-destination"
    destination.mkdir()
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path,
        {"new.txt": "new"},
        {},
        sync_destination=str(destination),
        capabilities=(),
    )
    try:
        result = _analyze(container, view, reference_id)
        with pytest.raises(Blocked):
            container.facade.prepare_operation_plan(PreparePlan(
                reference_id, (), result.revision_id,
                workspace_id=view.workspace_id, analysis_id=result.analysis_id,
            ))
        assert not (destination / "new.txt").exists()
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_operations_are_blocked_without_destination_capability(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "sync-destination"
    destination.mkdir()
    container, view, reference_id, master, reference = _workspace_container(
        tmp_path,
        {"new.txt": "new"},
        {},
        sync_destination=str(destination),
        capabilities=("sync",),
    )
    try:
        result = _analyze(container, view, reference_id)
        with pytest.raises(Blocked):
            container.facade.prepare_operation_plan(PreparePlan(
                reference_id, (), result.revision_id,
                workspace_id=view.workspace_id, analysis_id=result.analysis_id,
            ))
        assert not (destination / "new.txt").exists()
        assert not (reference / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_changed_sync_destination_cannot_redirect_authorized_plan(
    tmp_path: Path,
) -> None:
    first = tmp_path / "sync-first"
    second = tmp_path / "sync-second"
    first.mkdir()
    second.mkdir()
    container, view, _, master, reference, plan = _engine(
        tmp_path,
        {"new.txt": "new"},
        {},
        sync_destination=str(first),
    )
    try:
        _authorize(container, plan)
        with pytest.raises(Blocked):
            _run(container, plan, master, second)
        assert not (first / "new.txt").exists()
        assert not (second / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_changed_sync_destination_through_facade_blocks_start(
    tmp_path: Path,
) -> None:
    first = tmp_path / "sync-first"
    second = tmp_path / "sync-second"
    first.mkdir()
    second.mkdir()
    container, view, reference_id, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {}, sync_destination=str(first)
    )
    try:
        _authorize(container, plan)
        current = container.facade.open_workspace(
            OpenWorkspace(view.workspace_id)
        )
        container.facade.update_reference(UpdateReference(
            view.workspace_id,
            reference_id,
            current.revision_id,
            ReferenceChanges(
                sync_destination=str(second),
                capabilities=("destination", "sync"),
            ),
        ))
        with pytest.raises(StaleRevision):
            container.facade.start_operation(StartOperation(plan.plan_id))
        assert not (first / "new.txt").exists()
        assert not (second / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_failed_publication_cleans_created_parent_directories(tmp_path: Path) -> None:
    container, view, _, master, reference, plan = _engine(
        tmp_path, {"nested/new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        publisher = FakePublisher(result=PublishResultDTO(
            "FAILED_PREPARATION", detail="simulated publication failure"
        ))
        evidence = FakeEvidence()
        service = OperationExecutionService(
            publisher, evidence, container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=service)
        assert report.results[0].state.value == "FAILED"
        assert not (reference / "nested").exists()
        phases = [
            item.get("phase") for item in report.results[0].evidence
            if isinstance(item, dict)
        ]
        assert "DIRECTORY_CLEANUP" in phases
        assert "DIRECTORY_CLEANUP" in {
            phase for _intent, phase, _data in evidence.phases
        }
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_after_preparation_cleans_created_parents(
    tmp_path: Path,
) -> None:
    from gipler_engine.contracts.dto import PublishResultDTO

    class CancellingPublisher(FakePublisher):
        def publish(self, request):
            request.cancellation.cancel()
            return PublishResultDTO("BLOCKED", detail="cancelled")

    container, view, _, master, reference, plan = _engine(
        tmp_path, {"nested/new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        token = CooperativeCancellationToken()
        service = OperationExecutionService(
            CancellingPublisher(), FakeEvidence(), container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = _run(container, plan, master, reference, service=service, token=token)
        assert report.results[0].state.value == "CANCELLED"
        assert not (reference / "nested").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cleanup_does_not_remove_parent_used_by_another_active_target(
    tmp_path: Path,
) -> None:
    from gipler_engine.application.operations.execution import (
        _ACTIVE_LOCK, _ACTIVE_TARGETS,
    )

    container, view, _, master, reference, plan = _engine(
        tmp_path, {"nested/new.txt": "new"}, {},
    )
    competing = str(reference / "nested" / "other.txt")
    try:
        _authorize(container, plan)
        publisher = FakePublisher(result=PublishResultDTO(
            "FAILED_PREPARATION", detail="simulated publication failure"
        ))
        service = OperationExecutionService(
            publisher, FakeEvidence(), container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        with _ACTIVE_LOCK:
            _ACTIVE_TARGETS.add(competing)
        report = _run(container, plan, master, reference, service=service)
        assert report.results[0].state.value == "FAILED"
        assert (reference / "nested").is_dir()
        assert report.results[0].reconciliation_required is True
    finally:
        with _ACTIVE_LOCK:
            _ACTIVE_TARGETS.discard(competing)
        container.shutdown(timeout_seconds=1.0)


def test_safe_publisher_verifies_parent_identity(tmp_path: Path) -> None:
    from gipler_engine.contracts.dto import PublishRequest
    from gipler_engine.infrastructure.publishing.safe_publisher import (
        LocalSafePublisher,
    )

    source = tmp_path / "source.txt"
    source.write_text("new", encoding="utf-8")
    destination_parent = tmp_path / "destination" / "nested"
    destination_parent.mkdir(parents=True)
    identity = {
        "device": destination_parent.stat().st_dev,
        "inode": destination_parent.stat().st_ino,
    }
    os.rename(destination_parent, tmp_path / "destination" / "old")
    destination_parent.mkdir()
    result = LocalSafePublisher().publish(PublishRequest(
        intent_id="intent-1",
        source_path=str(source),
        destination_path=str(destination_parent / "new.txt"),
        entry_kind="COPY_NEW",
        expected_parent_identity=identity,
        association_recorder=lambda data: None,
    ))
    assert result.status == "BLOCKED"
    assert not (destination_parent / "new.txt").exists()


def test_mixed_published_and_cancelled_operations_report_partial(
    tmp_path: Path,
) -> None:
    class CancelAfterFirstPublisher:
        def __init__(self, token):
            self.token = token
            self.calls = 0

        def publish(self, request):
            self.calls += 1
            if self.calls == 1:
                self.token.cancel()
            return PublishResultDTO(
                "SUCCEEDED", published=True, verified=True,
                durability="confirmed",
            )

    container, view, _, master, reference, plan = _engine(
        tmp_path, {"a.txt": "a", "b.txt": "b"}, {},
    )
    try:
        _authorize(container, plan)
        token = CooperativeCancellationToken()
        service = OperationExecutionService(
            CancelAfterFirstPublisher(token),
            FakeEvidence(),
            container.revalidation,
            plans=container.planning.store,
            directory_creator=container.execution.directory_creator,
        )
        report = service.execute(
            plan.plan_id, str(master), str(reference), cancellation=token
        )
        assert report.state.value == "PARTIAL"
        assert [item.state.value for item in report.results] == [
            "SUCCEEDED", "CANCELLED",
        ]
        assert report.results[0].published is True
        assert report.results[1].published is False
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_while_running_is_not_reported_as_finished(
    tmp_path: Path,
) -> None:
    from gipler_engine.domain.operations.execution import (
        OperationExecutionReport, OperationExecutionState,
    )

    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    started = threading.Event()
    release = threading.Event()

    def blocking_execute(*_args, **_kwargs):
        started.set()
        release.wait(5.0)
        return OperationExecutionReport(
            execution_id="execution-blocked",
            plan_id=plan.plan_id,
            reference_id=plan.reference_id,
            revision_id=plan.revision_id,
            results=(),
            state=OperationExecutionState.CANCELLED,
        )

    try:
        _authorize(container, plan)
        with patch.object(container.execution, "execute", side_effect=blocking_execute):
            handle = container.facade.start_operation(StartOperation(plan.plan_id))
            assert started.wait(2.0)
            cancel = container.facade.cancel_operation(handle.operation_id)
            assert cancel.accepted is True
            status = container.facade.get_operation_status(handle.operation_id)
            assert status.state.value == "EXECUTING"
            assert status.task_state is TaskState.CANCELLING
            release.set()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                status = container.facade.get_operation_status(handle.operation_id)
                if status.task_state is TaskState.CANCELLED:
                    break
                time.sleep(0.01)
            assert status.task_state is TaskState.CANCELLED
    finally:
        release.set()
        container.shutdown(timeout_seconds=1.0)


def test_unexpected_worker_failure_reaches_terminal_status(tmp_path: Path) -> None:
    from gipler_engine.contracts.errors import ValidationError

    container, view, _, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        with patch.object(
            container.execution,
            "execute",
            side_effect=RuntimeError("worker boom"),
        ):
            handle = container.facade.start_operation(StartOperation(plan.plan_id))
            deadline = time.monotonic() + 5.0
            status = container.facade.get_operation_status(handle.operation_id)
            while time.monotonic() < deadline:
                status = container.facade.get_operation_status(handle.operation_id)
                if status.task_state is TaskState.FAILED:
                    break
                time.sleep(0.01)
        assert status.state.value == "FAILED"
        assert status.task_state is TaskState.FAILED
        assert status.code == "OPERATION_FAILED"
        assert "worker boom" in status.message
        with pytest.raises(ValidationError):
            container.facade.get_operation_result(handle.operation_id)
        cancelled = container.facade.cancel_operation(handle.operation_id)
        assert cancelled.accepted is False
        assert cancelled.state is TaskState.FAILED
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_forward_publication_does_not_change_psr_or_membership(
    tmp_path: Path,
) -> None:
    container, view, reference_id, master, reference, plan = _engine(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        _authorize(container, plan)
        report = _run(container, plan, master, reference)
        assert report.state.value == "SUCCEEDED"
        state = container.psr_store.get_state(view.workspace_id, reference_id)
        assert state.state is SnapshotState.NO_ACCEPTED_PSR
        workspace = container.facade.open_workspace(OpenWorkspace(view.workspace_id))
        assert workspace.rules == ()
    finally:
        container.shutdown(timeout_seconds=1.0)

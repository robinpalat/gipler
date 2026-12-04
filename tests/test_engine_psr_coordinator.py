"""Application-level tests for PSR acceptance coordination and leases."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from gipler_engine.application.coordination import WorkspaceOperationLeases
from gipler_engine.application.psr.coordinator import (
    ReferenceSnapshotAcceptanceCoordinator,
)
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    AddReference,
    CreateWorkspace,
    DeleteWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    RemoveReference,
    RestoreReference,
    RetireReference,
    OpenWorkspace,
    UpdateMembershipRules,
    UpdateReference,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import Conflict, NotFound, Unavailable
from gipler_engine.contracts.handles import ReferenceSnapshotAcceptanceHandle
from gipler_engine.contracts.read_models import (
    ReferenceSnapshotAcceptanceView,
    ReferenceSnapshotView,
)
from gipler_engine.contracts.results import AcceptanceState, TaskState
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)
from gipler_engine.infrastructure.runtime.psr_task_executor import PsrTaskExecutor


class ImmediateExecutor:
    def submit(self, task, cancellation=None):
        try:
            task()
        except BaseException:
            pass
        return SimpleNamespace(accepted=True, reason="", task=None)


class RejectingExecutor:
    def submit(self, task, cancellation=None):
        return SimpleNamespace(accepted=False, reason="capacity", task=None)


class FakeAcceptance:
    def __init__(
        self,
        *,
        error=None,
        started=None,
        release=None,
        check_cancellation=True,
    ):
        self.error = error
        self.started = started
        self.release = release
        self.check_cancellation = check_cancellation
        self.calls = []

    def accept(self, command, cancellation=None, on_commit_started=None):
        self.calls.append(command)
        if self.started is not None:
            self.started.set()
        if self.release is not None:
            if not self.release.wait(timeout=5.0):
                raise TimeoutError("test did not release acceptance")
        if cancellation is not None and self.check_cancellation:
            cancellation.raise_if_cancelled()
        if on_commit_started is not None:
            on_commit_started()
        if self.error is not None:
            raise self.error
        return _acceptance_view()


def _acceptance_view() -> ReferenceSnapshotAcceptanceView:
    snapshot = ReferenceSnapshotView(
        snapshot_id="snapshot-1",
        workspace_id="workspace-1",
        reference_id="reference-1",
        sequence=1,
        accepted_at="2026-11-23T10:00:00+00:00",
        capture_id="capture-1",
        workspace_revision_id="revision-1",
        root_path="/tmp/reference",
        root_normalization="nfc",
        manifest_digest="a" * 64,
        entry_count=0,
    )
    return ReferenceSnapshotAcceptanceView(
        snapshot=snapshot, accepted=True, idempotent=False
    )


def _workspace_service(tmp_path: Path):
    leases = WorkspaceOperationLeases()
    service = WorkspaceService(
        FileWorkspaceRepository(str(tmp_path / "config")),
        leases=leases,
    )
    reference = tmp_path / "reference"
    reference.mkdir()
    view = service.create_workspace(CreateWorkspace(
        "Workspace",
        str(tmp_path / "master"),
        ReferenceDraft("Reference", str(reference), reference_id="ref-1"),
        workspace_id="workspace-1",
    ))
    return service, leases, view


def _coordinator(service, leases, executor, acceptance, monotonic=None):
    return ReferenceSnapshotAcceptanceCoordinator(
        service,
        acceptance,
        executor,
        leases,
        monotonic=monotonic,
    )


def test_facade_starts_and_returns_async_status_and_result(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (reference / "a.txt").write_text("alpha", encoding="utf-8")
    container = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        "",
        str(tmp_path / "psr.sqlite"),
    )
    try:
        workspace = container.facade.create_workspace(CreateWorkspace(
            "Workspace",
            str(master),
            ReferenceDraft("Reference", str(reference), reference_id="ref-1"),
        ))
        reference_id = workspace.references[0].reference_id

        handle = container.facade.start_reference_snapshot_acceptance(
            AcceptReferenceSnapshot(workspace.workspace_id, reference_id)
        )
        assert isinstance(handle, ReferenceSnapshotAcceptanceHandle)
        assert container.psr_acceptance_coordinator._session(
            handle
        ).done.wait(timeout=5.0)

        status = container.facade.get_reference_snapshot_acceptance_status(handle)
        assert status.state is AcceptanceState.COMPLETED
        assert status.acceptance_id == handle.acceptance_id
        result = container.facade.get_reference_snapshot_acceptance_result(handle)
        assert result.state is AcceptanceState.COMPLETED
        assert result.acceptance is not None
        assert result.acceptance.accepted is True
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_duplicate_acceptance_same_reference_is_rejected(tmp_path: Path) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(started=started, release=release)
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    try:
        first = coordinator.start(command)
        assert started.wait(timeout=2.0)
        with pytest.raises(Conflict):
            coordinator.start(command)
        release.set()
        assert coordinator._session(first).done.wait(timeout=2.0)
        assert executor.close(timeout=2.0).clean is True
        assert coordinator.status(first).state is AcceptanceState.COMPLETED
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_different_references_share_workspace_lease(tmp_path: Path) -> None:
    service, leases, _view = _workspace_service(tmp_path)
    first = leases.acquire_acceptance("workspace-1", "ref-1")
    try:
        second = leases.acquire_acceptance("workspace-1", "ref-2")
        try:
            pass
        finally:
            second.release()
    finally:
        first.release()


def test_acceptance_and_workspace_mutations_are_mutually_exclusive(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(started=started, release=release)
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    reference_id = view.references[0].reference_id
    revision = view.revision_id
    mutations = (
        lambda: service.update_workspace(UpdateWorkspace(
            view.workspace_id, revision, name="Changed"
        )),
        lambda: service.add_reference(AddReference(
            view.workspace_id,
            revision,
            ReferenceDraft("Second", str(tmp_path / "second")),
        )),
        lambda: service.update_reference(UpdateReference(
            view.workspace_id,
            reference_id,
            revision,
            ReferenceChanges(name="Changed reference"),
        )),
        lambda: service.remove_reference(RemoveReference(
            view.workspace_id, reference_id, revision
        )),
        lambda: service.retire_reference(RetireReference(
            view.workspace_id, reference_id, revision
        )),
        lambda: service.restore_reference(RestoreReference(
            view.workspace_id, reference_id, revision
        )),
        lambda: service.update_membership_rules(UpdateMembershipRules(
            view.workspace_id,
            reference_id,
            revision,
            (("MASTER", "vendor"),),
        )),
        lambda: service.delete_workspace(DeleteWorkspace(
            view.workspace_id, revision
        )),
    )
    try:
        coordinator.start(command)
        assert started.wait(timeout=2.0)
        for mutation in mutations:
            with pytest.raises(Conflict):
                mutation()
        assert service.open_workspace(
            OpenWorkspace(view.workspace_id)
        ).revision_id == revision
        release.set()
        assert executor.close(timeout=2.0).clean is True
        service.update_workspace(UpdateWorkspace(
            view.workspace_id, revision, name="Allowed after acceptance"
        ))
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_atomic_lease_acquisition_and_release_rules() -> None:
    leases = WorkspaceOperationLeases()
    workspace = leases.acquire_workspace_exclusive("workspace-1")
    try:
        with pytest.raises(Conflict):
            leases.acquire_acceptance("workspace-1", "ref-1")
    finally:
        workspace.release()

    acceptance = leases.acquire_acceptance("workspace-1", "ref-1")
    try:
        with pytest.raises(Conflict):
            leases.acquire_workspace_exclusive("workspace-1")
    finally:
        acceptance.release()

    with pytest.raises(RuntimeError):
        acceptance.release()

    workspace = leases.acquire_workspace_exclusive("workspace-1")
    workspace.release()


def test_rejected_executor_releases_lease(tmp_path: Path) -> None:
    service, leases, view = _workspace_service(tmp_path)
    coordinator = _coordinator(
        service,
        leases,
        RejectingExecutor(),
        FakeAcceptance(),
    )
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    with pytest.raises(Unavailable):
        coordinator.start(command)
    workspace_lease = leases.acquire_workspace_exclusive(view.workspace_id)
    workspace_lease.release()


def test_failed_acceptance_releases_lease_and_publishes_error(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    coordinator = _coordinator(
        service,
        leases,
        ImmediateExecutor(),
        FakeAcceptance(error=RuntimeError("capture failed")),
    )
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    handle = coordinator.start(command)
    status = coordinator.status(handle)
    result = coordinator.result(handle)
    assert status.state is AcceptanceState.FAILED
    assert result.state is AcceptanceState.FAILED
    assert result.error_type == "RuntimeError"
    assert result.error_message == "capture failed"
    service.update_workspace(UpdateWorkspace(
        view.workspace_id, view.revision_id, name="After failure"
    ))


def test_unknown_mismatched_and_expired_handles_raise_not_found(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    now = [0.0]
    coordinator = _coordinator(
        service,
        leases,
        ImmediateExecutor(),
        FakeAcceptance(),
        monotonic=lambda: now[0],
    )
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    handle = coordinator.start(command)
    assert coordinator.status(handle).state is AcceptanceState.COMPLETED

    unknown = ReferenceSnapshotAcceptanceHandle(
        "missing", view.workspace_id, view.references[0].reference_id
    )
    with pytest.raises(NotFound):
        coordinator.status(unknown)
    mismatched = ReferenceSnapshotAcceptanceHandle(
        handle.acceptance_id, view.workspace_id, "other-reference"
    )
    with pytest.raises(NotFound):
        coordinator.status(mismatched)
    now[0] = 16 * 60
    with pytest.raises(NotFound):
        coordinator.status(handle)


def test_terminal_session_limit_evicts_oldest_and_active_never_expires(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    now = [0.0]
    coordinator = _coordinator(
        service,
        leases,
        ImmediateExecutor(),
        FakeAcceptance(),
        monotonic=lambda: now[0],
    )
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    handles = []
    for index in range(129):
        now[0] += 0.001
        handles.append(coordinator.start(command))
    with pytest.raises(NotFound):
        coordinator.status(handles[0])
    assert coordinator.status(handles[-1]).state is AcceptanceState.COMPLETED

    started = threading.Event()
    release = threading.Event()
    blocking = _coordinator(
        service,
        leases,
        PsrTaskExecutor(),
        FakeAcceptance(started=started, release=release),
        monotonic=lambda: now[0],
    )
    executor = blocking.executor
    try:
        active = blocking.start(command)
        assert started.wait(timeout=2.0)
        now[0] += 16 * 60
        assert blocking.status(active).state is AcceptanceState.RUNNING
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_cancel_queued_acceptance_never_runs_and_releases_lease(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    second_view = service.add_reference(AddReference(
        view.workspace_id,
        view.revision_id,
        ReferenceDraft(
            "Second",
            str(tmp_path / "second"),
            reference_id="ref-2",
        ),
    ))
    first_started = threading.Event()
    release_first = threading.Event()
    acceptance = FakeAcceptance(
        started=first_started, release=release_first
    )
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    first_command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    second_command = AcceptReferenceSnapshot(
        second_view.workspace_id, "ref-2"
    )
    try:
        first = coordinator.start(first_command)
        assert first_started.wait(timeout=2.0)
        second = coordinator.start(second_command)
        cancel = coordinator.cancel(second)
        assert cancel.accepted is True
        assert cancel.state is TaskState.CANCELLED
        assert coordinator.status(second).state is AcceptanceState.CANCELLED
        assert acceptance.calls == [first_command]
        # The queued task released capacity and the second lease.
        third = coordinator.start(second_command)
        assert coordinator.status(third).state is AcceptanceState.QUEUED
    finally:
        release_first.set()
        executor.close(timeout=2.0)


def test_active_cancellation_reaches_cancelling_then_cancelled(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(started=started, release=release)
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    try:
        handle = coordinator.start(command)
        assert started.wait(timeout=2.0)
        cancel = coordinator.cancel(handle)
        assert cancel.accepted is True
        assert cancel.state is TaskState.CANCELLING
        assert coordinator.status(handle).state is AcceptanceState.CANCELLING
        repeated = coordinator.cancel(handle)
        assert repeated.accepted is False
        assert repeated.state is TaskState.CANCELLING
        release.set()
        assert executor.close(timeout=2.0).clean is True
        assert coordinator.status(handle).state is AcceptanceState.CANCELLED
        service.update_workspace(UpdateWorkspace(
            view.workspace_id, view.revision_id, name="lease released"
        ))
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_cancel_immediately_after_start_has_a_coherent_outcome(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(started=started, release=release)
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    try:
        handle = coordinator.start(command)
        cancel = coordinator.cancel(handle)
        assert cancel.accepted is True
        status = coordinator.status(handle)
        assert status.state in {
            AcceptanceState.CANCELLED,
            AcceptanceState.CANCELLING,
        }
        # If the worker won the start race, release it. If queued cancel won,
        # no task will run and the fake acceptance never gets entered.
        if started.is_set():
            release.set()
        assert executor.close(timeout=2.0).clean is True
        assert coordinator.status(handle).state is AcceptanceState.CANCELLED
        service.update_workspace(UpdateWorkspace(
            view.workspace_id, view.revision_id, name="lease released"
        ))
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_cancel_during_commit_is_deferred_and_completion_wins(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(started=started, release=release)
    execution = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, execution, acceptance)
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )

    def fake_accept(command, cancellation=None, on_commit_started=None):
        started.set()
        assert on_commit_started is not None
        on_commit_started()
        release.wait(timeout=3.0)
        return _acceptance_view()

    acceptance.accept = fake_accept
    try:
        handle = coordinator.start(command)
        assert started.wait(timeout=2.0)
        cancel = coordinator.cancel(handle)
        assert cancel.accepted is False
        assert "commit already started" in cancel.message
        assert coordinator.status(handle).state is AcceptanceState.RUNNING
        release.set()
        assert execution.close(timeout=2.0).clean is True
        assert coordinator.status(handle).state is AcceptanceState.COMPLETED
        assert coordinator.result(handle).acceptance is not None
    finally:
        release.set()
        execution.close(timeout=2.0)


def test_error_after_cancel_request_is_reported_as_failed(tmp_path: Path) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(
        started=started,
        release=release,
        error=RuntimeError("late failure"),
        check_cancellation=False,
    )
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    command = AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    )
    try:
        handle = coordinator.start(command)
        assert started.wait(timeout=2.0)
        assert coordinator.cancel(handle).accepted is True
        release.set()
        assert executor.close(timeout=2.0).clean is True
        status = coordinator.status(handle)
        result = coordinator.result(handle)
        assert status.state is AcceptanceState.FAILED
        assert result.error_message == "late failure"
    finally:
        release.set()
        executor.close(timeout=2.0)


def test_cancel_after_completion_is_rejected_without_state_change(
    tmp_path: Path,
) -> None:
    service, leases, view = _workspace_service(tmp_path)
    coordinator = _coordinator(
        service,
        leases,
        ImmediateExecutor(),
        FakeAcceptance(),
    )
    handle = coordinator.start(AcceptReferenceSnapshot(
        view.workspace_id, view.references[0].reference_id
    ))
    cancel = coordinator.cancel(handle)
    assert cancel.accepted is False
    assert cancel.state is TaskState.COMPLETED
    assert coordinator.status(handle).state is AcceptanceState.COMPLETED


def test_analysis_reads_are_not_blocked_by_acceptance(tmp_path: Path) -> None:
    service, leases, view = _workspace_service(tmp_path)
    started = threading.Event()
    release = threading.Event()
    acceptance = FakeAcceptance(started=started, release=release)
    executor = PsrTaskExecutor()
    coordinator = _coordinator(service, leases, executor, acceptance)
    try:
        command = AcceptReferenceSnapshot(
            view.workspace_id, view.references[0].reference_id
        )
        coordinator.start(command)
        assert started.wait(timeout=2.0)
        opened = service.open_workspace(OpenWorkspace(view.workspace_id))
        assert opened.workspace_id == view.workspace_id
    finally:
        release.set()
        executor.close(timeout=2.0)

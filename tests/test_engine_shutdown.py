"""Deterministic tests for coordinated engine shutdown."""
from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.composition.container import (
    EngineLifecycleState,
    build_engine,
)
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    AddReference,
    CreateWorkspace,
    ExecuteRecoveryAction,
    ReferenceDraft,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import OperationCancelled, Unavailable
from gipler_engine.contracts.queries import ReferenceSnapshotQuery
from gipler_engine.contracts.read_models import (
    ReferenceSnapshotAcceptanceView,
    ReferenceSnapshotView,
)
from gipler_engine.infrastructure.runtime.task_executor import ThreadTaskExecutor


def _acceptance_view() -> ReferenceSnapshotAcceptanceView:
    return ReferenceSnapshotAcceptanceView(
        snapshot=ReferenceSnapshotView(
            snapshot_id="snapshot-1",
            workspace_id="workspace-1",
            reference_id="ref-1",
            sequence=1,
            accepted_at="2026-11-23T10:00:00+00:00",
            capture_id="capture-1",
            workspace_revision_id="revision-1",
            root_path="/tmp/reference",
            root_normalization="nfc",
            manifest_digest="a" * 64,
            entry_count=0,
        ),
        accepted=True,
        idempotent=False,
    )


class _Cancellation:
    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelled("cancelled by test")


class _FakeAcceptance:
    def __init__(
        self,
        started: threading.Event,
        release: threading.Event,
        *,
        commit: bool = False,
    ) -> None:
        self.started = started
        self.release = release
        self.commit = commit

    def accept(self, command, cancellation=None, on_commit_started=None):
        self.started.set()
        if self.commit and on_commit_started is not None:
            on_commit_started()
        self.release.wait(timeout=5.0)
        if not self.commit and cancellation is not None:
            cancellation.raise_if_cancelled()
        return _acceptance_view()


def _container(tmp_path: Path):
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
    workspace = container.facade.create_workspace(CreateWorkspace(
        "Workspace",
        str(master),
        ReferenceDraft("Reference", str(reference), reference_id="ref-1"),
        workspace_id="workspace-1",
    ))
    return container, workspace


def test_shutdown_without_work_is_clean_and_idempotent(tmp_path: Path) -> None:
    container, _workspace = _container(tmp_path)
    assert container.state is EngineLifecycleState.RUNNING
    report = container.shutdown(timeout_seconds=1.0)
    assert report.clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE
    assert container.shutdown(timeout_seconds=0.0).clean is True


def test_facade_shutdown_delegates_to_container(tmp_path: Path) -> None:
    container, _workspace = _container(tmp_path)
    assert container.facade.shutdown(timeout_seconds=1.0).clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE


def test_shutdown_pending_keeps_psr_store_open_until_retry(
    tmp_path: Path,
) -> None:
    container, workspace = _container(tmp_path)
    started = threading.Event()
    release = threading.Event()
    container.psr_acceptance_coordinator.acceptance = _FakeAcceptance(
        started, release
    )
    handle = container.facade.start_reference_snapshot_acceptance(
        AcceptReferenceSnapshot(workspace.workspace_id, "ref-1")
    )
    try:
        assert started.wait(timeout=2.0)
        report = container.shutdown(timeout_seconds=0.01)
        assert report.clean is False
        assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
        assert report.pending_tasks
        # Store is still open while the PSR worker is active.
        assert container.psr_store.get_state(
            workspace.workspace_id, "ref-1"
        ).state.value == "NO_ACCEPTED_PSR"
        with pytest.raises(Unavailable):
            container.facade.start_reference_snapshot_acceptance(
                AcceptReferenceSnapshot(workspace.workspace_id, "ref-1")
            )
        with pytest.raises(Unavailable):
            container.facade.update_workspace(UpdateWorkspace(
                workspace.workspace_id,
                workspace.revision_id,
                name="late",
            ))
    finally:
        release.set()
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE
    assert container.psr_acceptance_coordinator.status(handle).state.value in {
        "CANCELLED",
        "COMPLETED",
    }
    with pytest.raises(RuntimeError):
        container.psr_store.get_state(workspace.workspace_id, "ref-1")


def test_shutdown_cancels_queued_psr_acceptance(tmp_path: Path) -> None:
    container, workspace = _container(tmp_path)
    second = container.facade.add_reference(AddReference(
        workspace.workspace_id,
        workspace.revision_id,
        ReferenceDraft(
            "Second",
            str(tmp_path / "second-reference"),
            reference_id="ref-2",
        ),
    ))
    started = threading.Event()
    release = threading.Event()
    container.psr_acceptance_coordinator.acceptance = _FakeAcceptance(
        started, release
    )
    first_handle = container.facade.start_reference_snapshot_acceptance(
        AcceptReferenceSnapshot(workspace.workspace_id, "ref-1")
    )
    try:
        assert started.wait(timeout=2.0)
        second_handle = container.facade.start_reference_snapshot_acceptance(
            AcceptReferenceSnapshot(second.workspace_id, "ref-2")
        )
        report = container.shutdown(timeout_seconds=0.01)
        assert report.clean is False
        assert container.psr_acceptance_coordinator.status(
            second_handle
        ).state.value == "CANCELLED"
    finally:
        release.set()
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean is True
    assert container.psr_acceptance_coordinator.status(
        first_handle
    ).state.value in {"CANCELLED", "COMPLETED"}


def test_shutdown_during_commit_waits_and_completes(tmp_path: Path) -> None:
    container, workspace = _container(tmp_path)
    started = threading.Event()
    release = threading.Event()
    container.psr_acceptance_coordinator.acceptance = _FakeAcceptance(
        started, release, commit=True
    )
    handle = container.facade.start_reference_snapshot_acceptance(
        AcceptReferenceSnapshot(workspace.workspace_id, "ref-1")
    )
    try:
        assert started.wait(timeout=2.0)
        report = container.shutdown(timeout_seconds=0.01)
        assert report.clean is False
        assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
    finally:
        release.set()
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean is True
    assert container.psr_acceptance_coordinator.status(handle).state.value == (
        "COMPLETED"
    )


def test_general_executor_timeout_is_reported_and_retry_completes(
    tmp_path: Path,
) -> None:
    container, _workspace = _container(tmp_path)
    started = threading.Event()
    release = threading.Event()
    token = _Cancellation()

    def task(cancellation):
        started.set()
        release.wait(timeout=5.0)
        return "done"

    future = container.executor.submit(task, token)
    try:
        assert started.wait(timeout=2.0)
        report = container.shutdown(timeout_seconds=0.01)
        assert report.clean is False
        assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
        assert report.pending_tasks
        with pytest.raises(RuntimeError):
            container.executor.submit(task, _Cancellation())
    finally:
        release.set()
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean is True
    assert future.done()


def test_general_executor_cancels_queued_work(tmp_path: Path) -> None:
    container, _workspace = _container(tmp_path)
    first_started = threading.Event()
    second_started = threading.Event()
    release_tasks = threading.Event()
    queued_ran = threading.Event()

    def active(cancellation):
        started = (
            first_started
            if not first_started.is_set() else second_started
        )
        started.set()
        release_tasks.wait(timeout=5.0)

    def queued(cancellation):
        queued_ran.set()

    container.executor.submit(active, _Cancellation())
    assert first_started.wait(timeout=2.0)
    container.executor.submit(active, _Cancellation())
    assert second_started.wait(timeout=2.0)
    container.executor.submit(queued, _Cancellation())
    try:
        report = container.shutdown(timeout_seconds=0.01)
        assert report.clean is False
    finally:
        release_tasks.set()
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean is True
    assert queued_ran.is_set() is False


def test_two_concurrent_shutdowns_are_serialized(tmp_path: Path) -> None:
    container, _workspace = _container(tmp_path)
    reports = []
    barrier = threading.Barrier(2)

    def shutdown():
        barrier.wait(timeout=2.0)
        reports.append(container.shutdown(timeout_seconds=1.0))

    first = threading.Thread(target=shutdown)
    second = threading.Thread(target=shutdown)
    first.start()
    second.start()
    first.join(timeout=3.0)
    second.join(timeout=3.0)
    assert not first.is_alive()
    assert not second.is_alive()
    assert len(reports) == 2
    assert all(report.clean for report in reports)
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE


def test_shutdown_after_completion_does_not_reopen(tmp_path: Path) -> None:
    container, _workspace = _container(tmp_path)
    assert container.shutdown(timeout_seconds=1.0).clean is True
    assert container.shutdown(timeout_seconds=1.0).clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE


def test_store_close_error_leaves_pending_and_can_be_retried(
    tmp_path: Path,
) -> None:
    container, _workspace = _container(tmp_path)
    original_close = container.psr_store.close

    with patch.object(
        container.psr_store, "close", side_effect=RuntimeError("close failed")
    ):
        report = container.shutdown(timeout_seconds=1.0)
    assert report.clean is False
    assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
    with patch.object(container.psr_store, "close", side_effect=original_close):
        report = container.shutdown(timeout_seconds=1.0)
    assert report.clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE


def test_thread_task_executor_timeout_preserves_active_task() -> None:
    executor = ThreadTaskExecutor(max_workers=1)
    started = threading.Event()
    release = threading.Event()

    def task(cancellation):
        started.set()
        release.wait(timeout=5.0)
        raise RuntimeError("task failed")

    token = _Cancellation()
    future = executor.submit(task, token)
    assert started.wait(timeout=2.0)
    first = executor.shutdown(cancel=True, timeout=0.01)
    assert first.clean is False
    assert first.pending_tasks
    with pytest.raises(RuntimeError):
        executor.submit(task, _Cancellation())
    release.set()
    second = executor.shutdown(cancel=True, timeout=2.0)
    assert second.clean is True
    assert future.done()


def test_shutdown_waits_for_synchronous_workspace_mutation(
    tmp_path: Path,
) -> None:
    container, workspace = _container(tmp_path)
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []
    original_save = container.workspace_store.save

    def slow_save(config, expected_revision=None):
        started.set()
        release.wait(timeout=5.0)
        return original_save(config, expected_revision)

    def mutate() -> None:
        try:
            container.facade.update_workspace(UpdateWorkspace(
                workspace.workspace_id,
                workspace.revision_id,
                name="concurrent",
            ))
        except BaseException as exc:
            errors.append(exc)

    with (
        patch.object(
            container.workspace_store, "save", side_effect=slow_save
        ),
        patch.object(
            container.evidence_store,
            "close",
            wraps=container.evidence_store.close,
        ) as close_evidence,
    ):
        worker = threading.Thread(target=mutate)
        worker.start()
        try:
            assert started.wait(timeout=2.0)
            report = container.shutdown(timeout_seconds=0.01)
            assert report.clean is False
            assert report.pending_tasks
            assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
            assert close_evidence.called is False
            assert container.sync_operations.is_accepting() is False
            with pytest.raises(Unavailable):
                container.facade.workspace_service.update_workspace(UpdateWorkspace(
                    workspace.workspace_id,
                    workspace.revision_id,
                    name="late",
                ))
        finally:
            release.set()
            worker.join(timeout=3.0)
    assert not worker.is_alive()
    assert errors == []
    with patch.object(
        container.evidence_store,
        "close",
        wraps=container.evidence_store.close,
    ) as close_evidence:
        report = container.shutdown(timeout_seconds=2.0)
        assert close_evidence.called is True
    assert report.clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE


def test_shutdown_waits_for_psr_query_and_keeps_store_open(
    tmp_path: Path,
) -> None:
    container, workspace = _container(tmp_path)
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []
    original_get_state = container.psr_store.get_state

    def slow_get_state(workspace_id, reference_id):
        started.set()
        release.wait(timeout=5.0)
        return original_get_state(workspace_id, reference_id)

    def query() -> None:
        try:
            container.facade.get_reference_snapshot_state(
                ReferenceSnapshotQuery(workspace.workspace_id, "ref-1")
            )
        except BaseException as exc:
            errors.append(exc)

    with (
        patch.object(
            container.psr_store, "get_state", side_effect=slow_get_state
        ),
        patch.object(
            container.psr_store,
            "close",
            wraps=container.psr_store.close,
        ) as close_psr,
    ):
        worker = threading.Thread(target=query)
        worker.start()
        try:
            assert started.wait(timeout=2.0)
            report = container.shutdown(timeout_seconds=0.01)
            assert report.clean is False
            assert report.pending_tasks
            assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
            assert close_psr.called is False
        finally:
            release.set()
            worker.join(timeout=3.0)
    assert not worker.is_alive()
    assert errors == []
    with patch.object(
        container.psr_store, "close", wraps=container.psr_store.close
    ) as close_psr:
        report = container.shutdown(timeout_seconds=2.0)
        assert close_psr.called is True
    assert report.clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE


def test_shutdown_waits_for_synchronous_recovery_execution(
    tmp_path: Path,
) -> None:
    container, _workspace = _container(tmp_path)
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    class _RecoveryExecutor:
        def execute(self, command):
            started.set()
            release.wait(timeout=5.0)
            return object()

    original_executor = container.facade.recovery_executor
    container.facade.recovery_executor = _RecoveryExecutor()

    def execute() -> None:
        try:
            container.facade.execute_recovery_action(ExecuteRecoveryAction(
                object(), "action-1", "confirm"
            ))
        except BaseException as exc:
            errors.append(exc)

    with patch.object(
        container.evidence_store,
        "close",
        wraps=container.evidence_store.close,
    ) as close_evidence:
        worker = threading.Thread(target=execute)
        worker.start()
        try:
            assert started.wait(timeout=2.0)
            report = container.shutdown(timeout_seconds=0.01)
            assert report.clean is False
            assert report.pending_tasks
            assert container.state is EngineLifecycleState.SHUTDOWN_PENDING
            assert close_evidence.called is False
        finally:
            release.set()
            worker.join(timeout=3.0)
    container.facade.recovery_executor = original_executor
    assert not worker.is_alive()
    assert errors == []
    report = container.shutdown(timeout_seconds=2.0)
    assert report.clean is True
    assert container.state is EngineLifecycleState.SHUTDOWN_COMPLETE

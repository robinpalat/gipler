"""Application coordinator for asynchronous PSR acceptance."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Protocol

from ...contracts.commands import AcceptReferenceSnapshot, OpenWorkspace
from ...contracts.errors import (
    Conflict,
    NotFound,
    OperationCancelled,
    Unavailable,
    ValidationError,
)
from ...contracts.handles import ReferenceSnapshotAcceptanceHandle
from ...contracts.read_models import (
    ReferenceSnapshotAcceptanceResultView,
    ReferenceSnapshotAcceptanceStatusView,
    ReferenceSnapshotAcceptanceView,
)
from ...contracts.results import AcceptanceState, CancelResult, TaskState
from ..coordination import WorkspaceLease, WorkspaceOperationLeases
from ..workspace.service import WorkspaceService
from .acceptance import ReferenceSnapshotAcceptanceService

_MAX_TERMINAL_SESSIONS = 128
_TERMINAL_TTL_SECONDS = 15 * 60


class _TaskAdmission(Protocol):
    accepted: bool
    reason: str
    task: object | None


class _TaskCancelResult(Protocol):
    accepted: bool
    state: object
    queued: bool


class _PsrExecutor(Protocol):
    def submit(
        self,
        task: Callable[[], object],
        cancellation: object | None = None,
    ) -> _TaskAdmission: ...

    def cancel(self, task: object) -> _TaskCancelResult: ...


class _AcceptanceCancellation:
    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        self._event.set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelled(
                "reference snapshot acceptance was cancelled"
            )


@dataclass
class _AcceptanceSession:
    handle: ReferenceSnapshotAcceptanceHandle
    command: AcceptReferenceSnapshot
    lease: WorkspaceLease
    cancellation: _AcceptanceCancellation
    task: object | None = None
    state: AcceptanceState = AcceptanceState.QUEUED
    message: str = ""
    result: ReferenceSnapshotAcceptanceView | None = None
    error: BaseException | None = None
    finished_at: float | None = None
    terminal_order: int = 0
    commit_started: bool = False
    done: threading.Event = field(default_factory=threading.Event)


class ReferenceSnapshotAcceptanceCoordinator:
    """Owns PSR acceptance admission, leases, sessions and executor submission."""

    def __init__(
        self,
        workspace_service: WorkspaceService,
        acceptance: ReferenceSnapshotAcceptanceService,
        executor: _PsrExecutor,
        leases: WorkspaceOperationLeases,
        *,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        self.workspace_service = workspace_service
        self.acceptance = acceptance
        self.executor = executor
        self.leases = leases
        self._monotonic = monotonic or time.monotonic
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._accepting = True
        self._sessions: dict[str, _AcceptanceSession] = {}
        self._terminal_order = 0

    # -- public API ----------------------------------------------------
    def accept_sync(
        self, command: AcceptReferenceSnapshot
    ) -> ReferenceSnapshotAcceptanceView:
        """Legacy synchronous compatibility path over the same lifecycle."""
        handle = self.start(command)
        session = self._session(handle)
        if not session.done.wait(timeout=60.0):
            raise Unavailable("acceptance did not finish in time")
        with self._lock:
            state = session.state
            result = session.result
            error = session.error
        if state is AcceptanceState.CANCELLED:
            raise OperationCancelled("reference snapshot acceptance was cancelled")
        if state is AcceptanceState.FAILED:
            if error is not None:
                raise error
            raise Unavailable("reference snapshot acceptance failed")
        if result is None:
            raise Unavailable("reference snapshot acceptance has no result")
        return result

    def start(
        self, command: AcceptReferenceSnapshot
    ) -> ReferenceSnapshotAcceptanceHandle:
        with self._lifecycle_lock:
            with self._lock:
                if not self._accepting:
                    raise Unavailable("engine is shutting down")
            return self._start_admitted(command)

    def _start_admitted(
        self, command: AcceptReferenceSnapshot
    ) -> ReferenceSnapshotAcceptanceHandle:
        if not command.workspace_id or not command.reference_id:
            raise ValidationError(
                "workspace and reference ids are required for acceptance"
            )
        lease = self.leases.acquire_acceptance(
            command.workspace_id, command.reference_id
        )
        try:
            self._validate_reference(command)
        except BaseException:
            lease.release()
            raise

        acceptance_id = f"psr-acceptance-{uuid.uuid4().hex}"
        handle = ReferenceSnapshotAcceptanceHandle(
            acceptance_id, command.workspace_id, command.reference_id
        )
        session = _AcceptanceSession(
            handle=handle,
            command=command,
            lease=lease,
            cancellation=_AcceptanceCancellation(),
        )
        with self._lock:
            self._prune_locked(self._monotonic())
            self._sessions[acceptance_id] = session

        try:
            admission = self.executor.submit(
                lambda: self._run(session),
                session.cancellation,
            )
        except BaseException:
            with self._lock:
                self._sessions.pop(acceptance_id, None)
            lease.release()
            raise

        if not admission.accepted:
            with self._lock:
                self._sessions.pop(acceptance_id, None)
            lease.release()
            raise Unavailable(
                "PSR acceptance could not be admitted: "
                f"{admission.reason or 'capacity'}"
            )
        with self._lock:
            session.task = admission.task
        return handle

    def begin_shutdown(self) -> tuple[str, ...]:
        """Stop admissions and request cancellation of pending acceptances."""
        releases: list[WorkspaceLease] = []
        with self._lifecycle_lock:
            with self._lock:
                self._accepting = False
                sessions = tuple(self._sessions.values())
            for session in sessions:
                with self._lock:
                    state = session.state
                    commit_started = session.commit_started
                    task = session.task
                if state in {
                    AcceptanceState.COMPLETED,
                    AcceptanceState.FAILED,
                    AcceptanceState.CANCELLED,
                }:
                    continue
                if state is AcceptanceState.QUEUED:
                    if task is None:
                        session.cancellation.cancel()
                        with self._lock:
                            if session.state not in {
                                AcceptanceState.COMPLETED,
                                AcceptanceState.FAILED,
                                AcceptanceState.CANCELLED,
                            }:
                                self._finish_locked(
                                    session,
                                    AcceptanceState.CANCELLED,
                                    "acceptance cancelled before execution",
                                )
                                releases.append(session.lease)
                        continue
                    outcome = self.executor.cancel(task)
                    with self._lock:
                        current = session.state
                        if outcome.queued:
                            if current not in {
                                AcceptanceState.COMPLETED,
                                AcceptanceState.FAILED,
                                AcceptanceState.CANCELLED,
                            }:
                                self._finish_locked(
                                    session,
                                    AcceptanceState.CANCELLED,
                                    "acceptance cancelled before execution",
                                )
                                releases.append(session.lease)
                        elif outcome.accepted and current not in {
                            AcceptanceState.COMPLETED,
                            AcceptanceState.FAILED,
                            AcceptanceState.CANCELLED,
                        }:
                            session.state = AcceptanceState.CANCELLING
                            session.message = "cancellation requested by shutdown"
                    continue
                session.cancellation.cancel()
                if not commit_started:
                    with self._lock:
                        if session.state not in {
                            AcceptanceState.COMPLETED,
                            AcceptanceState.FAILED,
                            AcceptanceState.CANCELLED,
                        }:
                            session.state = AcceptanceState.CANCELLING
                            session.message = "cancellation requested by shutdown"
            with self._lock:
                pending = self._pending_ids_locked()
        for lease in releases:
            lease.release()
        return pending

    def pending_ids(self) -> tuple[str, ...]:
        with self._lock:
            return self._pending_ids_locked()

    def _pending_ids_locked(self) -> tuple[str, ...]:
        return tuple(
            session.handle.acceptance_id
            for session in self._sessions.values()
            if session.state not in {
                AcceptanceState.COMPLETED,
                AcceptanceState.FAILED,
                AcceptanceState.CANCELLED,
            }
        )

    def status(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> ReferenceSnapshotAcceptanceStatusView:
        session = self._session(handle)
        with self._lock:
            state = session.state
            message = session.message
        return ReferenceSnapshotAcceptanceStatusView(
            acceptance_id=session.handle.acceptance_id,
            workspace_id=session.handle.workspace_id,
            reference_id=session.handle.reference_id,
            state=state,
            message=message,
            progress=None,
        )

    def result(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> ReferenceSnapshotAcceptanceResultView:
        session = self._session(handle)
        with self._lock:
            state = session.state
            acceptance = session.result
            error = session.error
        if state not in {
            AcceptanceState.COMPLETED,
            AcceptanceState.FAILED,
            AcceptanceState.CANCELLED,
        }:
            raise ValidationError(
                f"acceptance result is not ready: {handle.acceptance_id}"
            )
        if state is AcceptanceState.COMPLETED:
            if acceptance is None:
                raise NotImplementedError(
                    "completed acceptance has no result"
                )
            return ReferenceSnapshotAcceptanceResultView(
                acceptance_id=handle.acceptance_id,
                state=state,
                acceptance=acceptance,
            )
        if state is AcceptanceState.FAILED:
            return ReferenceSnapshotAcceptanceResultView(
                acceptance_id=handle.acceptance_id,
                state=state,
                error_type=(
                    type(error).__name__ if error is not None else "Unknown"
                ),
                error_message=str(error) if error is not None else "",
            )
        return ReferenceSnapshotAcceptanceResultView(
            acceptance_id=handle.acceptance_id,
            state=state,
        )

    def cancel(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> CancelResult:
        session = self._session(handle)
        with self._lock:
            state = session.state
            commit_started = session.commit_started
            task = session.task
        if state in {
            AcceptanceState.COMPLETED,
            AcceptanceState.FAILED,
            AcceptanceState.CANCELLED,
        }:
            return CancelResult(
                task_id=handle.acceptance_id,
                accepted=False,
                state=_task_state(state),
                message="acceptance has already finished",
            )
        if state is AcceptanceState.CANCELLING:
            return CancelResult(
                task_id=handle.acceptance_id,
                accepted=False,
                state=TaskState.CANCELLING,
                message="cancellation is already pending",
            )
        if commit_started:
            return CancelResult(
                task_id=handle.acceptance_id,
                accepted=False,
                state=_task_state(state),
                message="commit already started; cancellation is deferred",
            )
        if task is None:
            return CancelResult(
                task_id=handle.acceptance_id,
                accepted=False,
                state=_task_state(state),
                message="acceptance task is not available for cancellation",
            )

        outcome = self.executor.cancel(task)
        with self._lock:
            current = session.state
            if outcome.queued:
                if current not in {
                    AcceptanceState.COMPLETED,
                    AcceptanceState.FAILED,
                    AcceptanceState.CANCELLED,
                }:
                    self._finish_locked(
                        session,
                        AcceptanceState.CANCELLED,
                        "acceptance cancelled before execution",
                    )
                    session.lease.release()
                return CancelResult(
                    task_id=handle.acceptance_id,
                    accepted=True,
                    state=TaskState.CANCELLED,
                    message="acceptance cancelled before execution",
                )
            if current in {
                AcceptanceState.COMPLETED,
                AcceptanceState.FAILED,
                AcceptanceState.CANCELLED,
            }:
                return CancelResult(
                    task_id=handle.acceptance_id,
                    accepted=current is AcceptanceState.CANCELLED,
                    state=_task_state(current),
                    message="acceptance finished during cancellation",
                )
            if outcome.accepted:
                session.cancellation.cancel()
                session.state = AcceptanceState.CANCELLING
                session.message = "cancellation requested"
                return CancelResult(
                    task_id=handle.acceptance_id,
                    accepted=True,
                    state=TaskState.CANCELLING,
                    message="cancellation requested",
                )
            return CancelResult(
                task_id=handle.acceptance_id,
                accepted=False,
                state=_task_state(current),
                message="cancellation was not accepted",
            )

    # -- execution -----------------------------------------------------
    def _run(self, session: _AcceptanceSession) -> None:
        cancelled_before_start = False
        with self._lock:
            if session.state in {
                AcceptanceState.COMPLETED,
                AcceptanceState.FAILED,
                AcceptanceState.CANCELLED,
            }:
                return
            if (
                session.state is AcceptanceState.CANCELLING
                or session.cancellation.cancelled
            ):
                self._finish_locked(
                    session,
                    AcceptanceState.CANCELLED,
                    "acceptance cancelled before execution started",
                )
                cancelled_before_start = True
            elif session.state is not AcceptanceState.QUEUED:
                return
            else:
                session.state = AcceptanceState.RUNNING
                session.message = "capturing and accepting reference snapshot"
        if cancelled_before_start:
            session.lease.release()
            raise OperationCancelled(
                "reference snapshot acceptance was cancelled"
            )
        try:
            result = self.acceptance.accept(
                session.command,
                cancellation=session.cancellation,
                on_commit_started=lambda: self._mark_commit_started(session),
            )
        except OperationCancelled as exc:
            with self._lock:
                if session.commit_started:
                    session.state = AcceptanceState.FAILED
                    session.error = exc
                    session.message = (
                        "cancellation arrived after commit started"
                    )
                else:
                    session.state = AcceptanceState.CANCELLED
                    session.message = "acceptance cancelled"
            raise
        except BaseException as exc:
            with self._lock:
                session.state = AcceptanceState.FAILED
                session.error = exc
                session.message = f"{type(exc).__name__}: {exc}"
            raise
        else:
            with self._lock:
                session.state = AcceptanceState.COMPLETED
                session.result = result
                session.message = "reference snapshot acceptance completed"
        finally:
            with self._lock:
                now = self._monotonic()
                session.finished_at = now
                self._terminal_order += 1
                session.terminal_order = self._terminal_order
                self._prune_locked(now)
            session.lease.release()
            session.done.set()

    def _mark_commit_started(self, session: _AcceptanceSession) -> None:
        with self._lock:
            session.commit_started = True
            session.message = "committing reference snapshot"

    def _finish_locked(
        self,
        session: _AcceptanceSession,
        state: AcceptanceState,
        message: str,
    ) -> None:
        now = self._monotonic()
        session.state = state
        session.message = message
        session.finished_at = now
        self._terminal_order += 1
        session.terminal_order = self._terminal_order
        self._prune_locked(now)
        session.done.set()

    # -- lifecycle -----------------------------------------------------
    def _session(
        self, handle: ReferenceSnapshotAcceptanceHandle
    ) -> _AcceptanceSession:
        if not isinstance(handle, ReferenceSnapshotAcceptanceHandle):
            raise NotFound("acceptance handle is not valid")
        if not handle.acceptance_id or not handle.workspace_id or not handle.reference_id:
            raise NotFound("acceptance handle is incomplete")
        with self._lock:
            self._prune_locked(self._monotonic())
            session = self._sessions.get(handle.acceptance_id)
            if session is None:
                raise NotFound(
                    f"acceptance not found or expired: {handle.acceptance_id}"
                )
            if (
                session.handle.workspace_id != handle.workspace_id
                or session.handle.reference_id != handle.reference_id
            ):
                raise NotFound(
                    f"acceptance handle does not match its session: "
                    f"{handle.acceptance_id}"
                )
            return session

    def _validate_reference(self, command: AcceptReferenceSnapshot) -> None:
        workspace = self.workspace_service.open_workspace(
            OpenWorkspace(command.workspace_id)
        )
        reference = next(
            (
                item for item in workspace.references
                if item.reference_id == command.reference_id
            ),
            None,
        )
        if reference is None:
            raise NotFound(
                f"reference not found: {command.reference_id}"
            )
        if not reference.enabled or str(reference.status).upper() != "ACTIVE":
            raise ValidationError(
                f"reference is not active for acceptance: {command.reference_id}"
            )

    def _prune_locked(self, now: float) -> None:
        terminal = [
            session for session in self._sessions.values()
            if session.finished_at is not None
        ]
        for session in tuple(terminal):
            if now - session.finished_at >= _TERMINAL_TTL_SECONDS:
                self._sessions.pop(session.handle.acceptance_id, None)
        terminal = [
            session for session in self._sessions.values()
            if session.finished_at is not None
        ]
        if len(terminal) <= _MAX_TERMINAL_SESSIONS:
            return
        terminal.sort(key=lambda session: session.terminal_order)
        for session in terminal[:len(terminal) - _MAX_TERMINAL_SESSIONS]:
            self._sessions.pop(session.handle.acceptance_id, None)


def _task_state(state: AcceptanceState) -> TaskState:
    return {
        AcceptanceState.QUEUED: TaskState.QUEUED,
        AcceptanceState.RUNNING: TaskState.RUNNING,
        AcceptanceState.CANCELLING: TaskState.CANCELLING,
        AcceptanceState.COMPLETED: TaskState.COMPLETED,
        AcceptanceState.FAILED: TaskState.FAILED,
        AcceptanceState.CANCELLED: TaskState.CANCELLED,
    }[state]

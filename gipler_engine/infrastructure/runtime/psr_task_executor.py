"""Dedicated bounded executor for PSR background operations.

This component owns one worker thread and one queued-task slot. It is
infrastructure-only: it does not know about acceptance sessions, leases,
snapshots or the public facade API.
"""
from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable

from ...contracts.errors import OperationCancelled
from ...contracts.results import ShutdownReport


class PsrTaskState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    CANCELLING = "CANCELLING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class PsrTaskHandle:
    """Opaque handle owned by the submitter of one PSR task."""

    def __init__(
        self,
        task_id: str,
        task: Callable[[], object],
        cancellation: object | None = None,
        owner: object | None = None,
    ) -> None:
        self.task_id = task_id
        self._task = task
        self._cancellation = cancellation
        self._owner = owner
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._state = PsrTaskState.QUEUED
        self._result: object | None = None
        self._error: BaseException | None = None

    @property
    def state(self) -> PsrTaskState:
        with self._lock:
            return self._state

    @property
    def result(self) -> object | None:
        with self._lock:
            return self._result

    @property
    def error(self) -> BaseException | None:
        with self._lock:
            return self._error

    def wait(self, timeout: float | None = None) -> bool:
        return self._done.wait(timeout)

    def _mark_running(self) -> None:
        with self._lock:
            self._state = PsrTaskState.RUNNING

    def _mark_cancelling(self) -> None:
        with self._lock:
            if self._state in {
                PsrTaskState.QUEUED,
                PsrTaskState.RUNNING,
            }:
                self._state = PsrTaskState.CANCELLING

    def _mark_cancelled(
        self, error: BaseException | None = None
    ) -> None:
        with self._lock:
            self._state = PsrTaskState.CANCELLED
            self._error = error
        self._done.set()

    def _mark_finished(self, result: object, error: BaseException | None) -> None:
        with self._lock:
            self._result = result
            self._error = error
            self._state = (
                PsrTaskState.FAILED if error is not None
                else PsrTaskState.COMPLETED
            )
        self._done.set()

    def _request_cancellation(self) -> None:
        cancellation = self._cancellation
        cancel = getattr(cancellation, "cancel", None)
        if callable(cancel):
            cancel()

    def _run(self) -> None:
        try:
            result = self._task()
        except OperationCancelled as exc:
            self._mark_cancelled(exc)
            return
        except BaseException as exc:  # worker must survive task failures
            self._mark_finished(None, exc)
            return
        self._mark_finished(result, None)


@dataclass(frozen=True, slots=True)
class PsrTaskAdmission:
    """Result of trying to submit a task to the PSR executor."""

    accepted: bool
    task: PsrTaskHandle | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class PsrTaskCancelResult:
    """Result of an executor-level cancellation request."""

    accepted: bool
    state: PsrTaskState
    queued: bool = False


class PsrTaskExecutor:
    """One-worker, one-queued-slot PSR executor.

    Capacity is one running task plus one queued task. ``submit`` never blocks
    waiting for space; rejected submissions are not executed.
    """

    def __init__(self, *, thread_name: str = "gipler-psr") -> None:
        self._thread_name = thread_name
        self._condition = threading.Condition(threading.Lock())
        self._queue: deque[PsrTaskHandle] = deque()
        self._active: PsrTaskHandle | None = None
        self._worker: threading.Thread | None = None
        self._closing = False
        self._closed = False

    def submit(
        self,
        task: Callable[[], object],
        cancellation: object | None = None,
    ) -> PsrTaskAdmission:
        if not callable(task):
            raise TypeError("task must be callable")
        with self._condition:
            if self._closing or self._closed:
                return PsrTaskAdmission(False, reason="closed")
            if len(self._queue) >= 1:
                return PsrTaskAdmission(False, reason="capacity")
            handle = PsrTaskHandle(
                f"psr-task-{uuid.uuid4().hex}",
                task,
                cancellation=cancellation,
                owner=self,
            )
            self._queue.append(handle)
            if self._worker is None:
                worker = threading.Thread(
                    target=self._run,
                    name=self._thread_name,
                )
                self._worker = worker
                worker.start()
            self._condition.notify_all()
            return PsrTaskAdmission(True, task=handle)

    def cancel(self, task: PsrTaskHandle) -> PsrTaskCancelResult:
        with self._condition:
            owner = getattr(task, "_owner", None)
            if owner is not self:
                return PsrTaskCancelResult(
                    False, task.state, queued=False
                )
            if task.state in {
                PsrTaskState.COMPLETED,
                PsrTaskState.FAILED,
                PsrTaskState.CANCELLED,
            }:
                return PsrTaskCancelResult(False, task.state)
            if task in self._queue:
                self._queue.remove(task)
                task._mark_cancelled()
                self._condition.notify_all()
                return PsrTaskCancelResult(
                    True, PsrTaskState.CANCELLED, queued=True
                )
            if self._active is task:
                if task.state is PsrTaskState.CANCELLING:
                    return PsrTaskCancelResult(False, task.state)
                task._mark_cancelling()
                task._request_cancellation()
                self._condition.notify_all()
                return PsrTaskCancelResult(True, task.state)
            return PsrTaskCancelResult(False, task.state)

    def close(self, timeout: float = 10.0) -> ShutdownReport:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            if self._closed:
                return ShutdownReport(clean=True)
            first_attempt = not self._closing
            if first_attempt:
                self._closing = True
                while self._queue:
                    self._queue.popleft()._mark_cancelled()
                if self._active is not None:
                    self._active._mark_cancelling()
                    self._active._request_cancellation()
            self._condition.notify_all()
            worker = self._worker
            if worker is None:
                self._closed = True
                return ShutdownReport(clean=True)

        while True:
            with self._condition:
                pending = self._pending_ids()
                if not pending and not worker.is_alive():
                    self._closed = True
                    return ShutdownReport(clean=True)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return ShutdownReport(
                        clean=False,
                        pending_tasks=pending,
                        message="PSR executor close timeout",
                    )
                self._condition.wait(timeout=remaining)
            # Worker may be in its final loop transition after notifying.
            if not pending:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    worker.join(timeout=remaining)

    def _pending_ids(self) -> tuple[str, ...]:
        pending: list[str] = []
        if self._active is not None:
            pending.append(self._active.task_id)
        pending.extend(task.task_id for task in self._queue)
        return tuple(pending)

    def _run(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closing:
                    self._condition.wait()
                if not self._queue and self._closing:
                    self._condition.notify_all()
                    return
                task = self._queue.popleft()
                self._active = task
                task._mark_running()
            try:
                task._run()
            finally:
                with self._condition:
                    self._active = None
                    self._condition.notify_all()

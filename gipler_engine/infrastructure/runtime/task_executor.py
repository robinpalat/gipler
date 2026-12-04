from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, wait
from typing import Callable, TypeVar

from ...contracts.ports.execution import CancellationToken
from ...contracts.results import ShutdownReport

T = TypeVar("T")


class ThreadTaskExecutor:
    """Task executor with tracked futures and a timeout-aware shutdown."""

    def __init__(self, max_workers: int = 2) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="gipler-engine",
        )
        self._lock = threading.RLock()
        self._shutdown_lock = threading.Lock()
        self._closing = False
        self._closed = False
        self._executor_shutdown = False
        self._futures: dict[Future, str] = {}
        self._tokens: dict[Future, object] = {}

    def submit(
        self,
        task: Callable[[CancellationToken], T],
        token: CancellationToken,
    ) -> Future[T]:
        with self._lock:
            if self._closing or self._closed:
                raise RuntimeError("task executor is shutting down")
            future = self._executor.submit(task, token)
            task_id = f"engine-task-{uuid.uuid4().hex}"
            self._futures[future] = task_id
            self._tokens[future] = token
            future.add_done_callback(self._discard)
        return future

    def _discard(self, future: Future) -> None:
        with self._lock:
            self._futures.pop(future, None)
            self._tokens.pop(future, None)

    def shutdown(self, *, cancel: bool, timeout: float) -> ShutdownReport:
        with self._shutdown_lock:
            with self._lock:
                if self._closed:
                    return ShutdownReport(clean=True)
                first_attempt = not self._closing
                if first_attempt:
                    self._closing = True
                    if cancel:
                        for token in tuple(self._tokens.values()):
                            cancel_token = getattr(token, "cancel", None)
                            if callable(cancel_token):
                                cancel_token()

            if first_attempt:
                self._executor.shutdown(
                    wait=False, cancel_futures=cancel
                )
                with self._lock:
                    self._executor_shutdown = True

            deadline = time.monotonic() + max(0.0, float(timeout))
            while True:
                with self._lock:
                    pending = tuple(self._futures.items())
                if not pending:
                    self._executor.shutdown(wait=True)
                    with self._lock:
                        self._closed = True
                    return ShutdownReport(clean=True)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return ShutdownReport(
                        clean=False,
                        pending_tasks=tuple(task_id for _, task_id in pending),
                        message="task executor shutdown timeout",
                    )
                wait(
                    tuple(future for future, _ in pending),
                    timeout=remaining,
                )

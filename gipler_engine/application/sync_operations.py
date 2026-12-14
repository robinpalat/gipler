"""Registry for synchronous operations that use container-owned resources."""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass

from ..contracts.errors import Unavailable


@dataclass(frozen=True, slots=True)
class SynchronousOperationWait:
    idle: bool
    pending_ids: tuple[str, ...] = ()


class SynchronousOperationHandle:
    """Single-use handle owned by one registry admission."""

    def __init__(self, registry: "SynchronousOperationRegistry",
                 operation_id: str) -> None:
        self._registry = registry
        self.operation_id = operation_id
        self._released = False
        self._release_lock = threading.Lock()

    def _mark_released(self) -> None:
        with self._release_lock:
            if self._released:
                raise RuntimeError("synchronous operation already ended")
            self._released = True


class SynchronousOperationRegistry:
    """Atomic synchronous-operation admission and idle waiting."""

    def __init__(self) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._accepting = True
        self._active: dict[str, str] = {}

    def begin_operation(self, label: str = "") -> SynchronousOperationHandle:
        with self._condition:
            if not self._accepting:
                raise Unavailable("engine is shutting down")
            operation_id = f"sync-operation-{uuid.uuid4().hex}"
            self._active[operation_id] = str(label or "")
            return SynchronousOperationHandle(self, operation_id)

    def end_operation(self, handle: SynchronousOperationHandle) -> None:
        if not isinstance(handle, SynchronousOperationHandle):
            raise RuntimeError("unknown synchronous operation handle")
        if handle._registry is not self:
            raise RuntimeError("synchronous operation handle belongs to another registry")
        handle._mark_released()
        with self._condition:
            if handle.operation_id not in self._active:
                raise RuntimeError("synchronous operation handle is not active")
            self._active.pop(handle.operation_id, None)
            self._condition.notify_all()

    def close_admissions(self) -> None:
        with self._condition:
            self._accepting = False

    def wait_for_idle(self, timeout: float) -> SynchronousOperationWait:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._condition:
            while self._active:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return SynchronousOperationWait(
                        False, tuple(self._active)
                    )
                self._condition.wait(timeout=remaining)
            return SynchronousOperationWait(True)

    def active_ids(self) -> tuple[str, ...]:
        with self._condition:
            return tuple(self._active)

    def active_count(self) -> int:
        with self._condition:
            return len(self._active)

    def is_accepting(self) -> bool:
        with self._condition:
            return self._accepting

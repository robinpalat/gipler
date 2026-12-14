from __future__ import annotations
from concurrent.futures import Future
from typing import Callable, Protocol, TypeVar
from ..results import ShutdownReport

T = TypeVar("T")

class CancellationToken(Protocol):
    @property
    def cancelled(self) -> bool: ...
    def raise_if_cancelled(self) -> None: ...

class TaskExecutor(Protocol):
    def submit(self, task: Callable[[CancellationToken], T],
               token: CancellationToken) -> Future[T]: ...
    def shutdown(self, *, cancel: bool, timeout: float) -> ShutdownReport: ...

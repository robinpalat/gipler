"""Asynchronous staged Reference snapshot capture for the Reference dialog."""
from __future__ import annotations

import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal, Slot


class SnapshotCaptureWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)
    capture_cancelled = Signal()

    def __init__(self, capture: Callable[[object], object], parent=None) -> None:
        super().__init__(parent)
        self._capture = capture
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @Slot()
    def run(self) -> None:
        try:
            result = self._capture(self)
        except Exception as exc:
            if self._cancel.is_set():
                self.capture_cancelled.emit()
            else:
                self.failed.emit(f"{type(exc).__name__}: {exc}")
            return
        if self._cancel.is_set():
            self.capture_cancelled.emit()
            return
        self.finished.emit(result)

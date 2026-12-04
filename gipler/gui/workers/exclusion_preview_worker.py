"""Worker asíncrono del servicio de previsualización de exclusiones."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal, Slot

from gipler.exclusion_preview import (
    ExclusionPreviewRequest,
    ExclusionPreviewResult,
    PreviewValidity,
    build_exclusion_preview,
)


class ExclusionPreviewWorker(QObject):
    result_ready = Signal(object)
    finished = Signal(object)
    failed = Signal(str, str)
    cancelled = Signal(object)
    progress = Signal(int, str)

    def __init__(self, request: ExclusionPreviewRequest, parent=None):
        super().__init__(parent)
        self.request = request
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def close(self) -> None:
        self._cancel.set()

    def release(self) -> None:
        self.request = None

    def _emit_progress(self, value: int, text: str) -> None:
        try:
            self.progress.emit(value, text)
        except RuntimeError:
            pass

    def _emit(self, signal, value) -> None:
        try:
            signal.emit(value)
        except RuntimeError:
            pass

    @Slot()
    def run(self) -> None:
        request = self.request
        if request is None:
            self.failed.emit("invalid_request", "la solicitud fue liberada")
            return
        try:
            result = build_exclusion_preview(
                request,
                cancel_requested=self._cancel.is_set,
                progress=self._emit_progress,
            )
        except Exception as exc:
            self.failed.emit("unexpected_error", str(exc))
            return
        self._emit(self.result_ready, result)
        if result.validity == PreviewValidity.ERROR:
            self.failed.emit(
                result.error_code.value if result.error_code else "error",
                result.error_message,
            )
        elif result.validity == PreviewValidity.CANCELLED:
            self._emit(self.cancelled, result)
        else:
            self._emit(self.finished, result)

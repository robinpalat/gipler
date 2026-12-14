"""Single post-execution refresh coordinator for operation flows."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QObject


def _copy_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Copy", source)


class PostExecutionRefreshCoordinator(QObject):
    """Request one engine reanalysis after an operation terminal event.

    It deliberately delegates analysis to the existing EngineAnalysisController
    through the window hook; it never updates models directly. Duplicate
    terminal signals from the same execution are collapsed.
    """

    def __init__(self, window, parent=None) -> None:
        qt_parent = parent
        if qt_parent is None and isinstance(window, QObject):
            qt_parent = window
        super().__init__(qt_parent)
        self.window = window
        self._pending = False
        self._waiting_for_previous = False
        self._result = None
        self._message = ""

    @property
    def pending(self) -> bool:
        return self._pending

    @property
    def waiting_for_previous(self) -> bool:
        return self._waiting_for_previous

    def request(self, result=None, message: str = "") -> bool:
        if self._pending:
            return False
        window = self.window
        if getattr(window, "_engine_controller", None) is None:
            window.status.showMessage(
                message
                or _copy_text(
                    "La operación terminó; actualice el análisis manualmente."
                )
            )
            return False
        self._pending = True
        self._result = result
        self._message = str(message or "")
        window._preserve_operation_dialog = True
        window._prepare_post_execution_refresh(result, self._message)
        if getattr(window, "_engine_busy", False):
            # Do not start a second analysis over the current one. Wait for
            # the previous analysis to reach a terminal state; its result is
            # suppressed and the pending refresh starts afterwards.
            self._waiting_for_previous = True
            window.cancel_engine_analysis()
            return True
        return self._start_pending()

    def previous_analysis_finished(self) -> bool:
        """Called by the window when the analysis being cancelled terminates."""
        if not self._waiting_for_previous:
            return False
        self._waiting_for_previous = False
        return self._start_pending()

    def _start_pending(self) -> bool:
        window = self.window
        started = window._start_engine_analysis()
        if not started:
            self._pending = False
            window._preserve_operation_dialog = False
        return bool(started)

    def analysis_finished(self) -> None:
        self._pending = False
        self._waiting_for_previous = False
        self._result = None
        self._message = ""
        if hasattr(self.window, "_preserve_operation_dialog"):
            self.window._preserve_operation_dialog = False

"""Worker de recuperación manual de temporales huérfanos."""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal, Slot

from gipler.temp_cleanup import cleanup_orphan_temporaries


class TempCleanupWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, directory: str, parent=None):
        super().__init__(parent)
        self.directory = directory

    @Slot()
    def run(self) -> None:
        try:
            self.finished.emit(cleanup_orphan_temporaries(self.directory))
        except Exception as exc:
            self.failed.emit(str(exc))

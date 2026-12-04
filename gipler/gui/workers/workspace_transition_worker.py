"""Background preparation for switching the active workspace."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal, Slot



class WorkspaceTransitionWorker(QObject):
    """Loads profile, analysis and engine container outside the GUI thread."""

    prepared = Signal(int, object, object, object)
    failed = Signal(int, str, str)

    def __init__(
        self,
        generation: int,
        profile_id: str,
        build_container: Callable[[object], object],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.generation = int(generation)
        self.profile_id = str(profile_id)
        self._build_container = build_container

    @Slot()
    def run(self) -> None:
        from gipler import profile as profile_module
        from gipler import profile_analysis as analysis_module

        try:
            profile = profile_module.load_profile(self.profile_id)
        except Exception as exc:
            self.failed.emit(
                self.generation, "profile", f"{type(exc).__name__}: {exc}"
            )
            return
        try:
            analysis = analysis_module.analyze_profile(profile)
        except Exception as exc:
            self.failed.emit(
                self.generation, "analysis", f"{type(exc).__name__}: {exc}"
            )
            return
        try:
            container = self._build_container(profile)
        except Exception as exc:
            self.failed.emit(
                self.generation, "engine", f"{type(exc).__name__}: {exc}"
            )
            return
        self.prepared.emit(self.generation, profile, analysis, container)

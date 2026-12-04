from __future__ import annotations

class TuiAdapter:
    """TUI adapter skeleton. Consumes EngineFacade/contracts only."""
    def __init__(self, facade: object) -> None:
        self.facade = facade

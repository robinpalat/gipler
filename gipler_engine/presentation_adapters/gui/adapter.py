from __future__ import annotations

class GuiAdapter:
    """GUI-facing adapter skeleton. Consumes EngineFacade/contracts only."""
    def __init__(self, facade: object, event_bridge: object | None = None) -> None:
        self.facade = facade
        self.event_bridge = event_bridge

from __future__ import annotations

class GuiCommandDispatcher:
    """Converts GUI actions into contract commands."""
    def __init__(self, facade: object) -> None:
        self.facade = facade

from __future__ import annotations

class GuiEventBridge:
    """Marshals worker-thread notifications to the GUI thread. No Qt import here."""
    def __init__(self, publisher: object) -> None:
        self.publisher = publisher

    def subscribe(self, handler: object) -> object:
        raise NotImplementedError

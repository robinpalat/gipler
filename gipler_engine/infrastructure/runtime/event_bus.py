from __future__ import annotations
from typing import Callable

from ...contracts.events import ApplicationEvent

class _Subscription:
    def __init__(self, bus: "InProcessEventPublisher", handler: Callable[[ApplicationEvent], None]) -> None:
        self.bus = bus
        self.handler = handler

    def cancel(self) -> None:
        self.bus._handlers.discard(self.handler)

class InProcessEventPublisher:
    """In-process notifications; not an event store."""
    def __init__(self) -> None:
        self._handlers: set[Callable[[ApplicationEvent], None]] = set()

    def publish(self, event: ApplicationEvent) -> None:
        for handler in tuple(self._handlers):
            handler(event)

    def subscribe(self, handler: Callable[[ApplicationEvent], None]):
        self._handlers.add(handler)
        return _Subscription(self, handler)

from __future__ import annotations
from typing import Callable, Protocol
from ..events import ApplicationEvent

class Subscription(Protocol):
    def cancel(self) -> None: ...

class EventPublisher(Protocol):
    def publish(self, event: ApplicationEvent) -> None: ...
    def subscribe(self, handler: Callable[[ApplicationEvent], None]) -> Subscription: ...

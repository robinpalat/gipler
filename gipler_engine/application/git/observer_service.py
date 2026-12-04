from __future__ import annotations

class GitObservationService:
    """Optional read-only Git observation; never determines membership/comparison."""
    def __init__(self, observer: object) -> None:
        self.observer = observer

    def observe(self, request: object) -> object:
        raise NotImplementedError

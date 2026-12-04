from __future__ import annotations

class OperationJournalService:
    """Application-level intent, phase, completion and reconciliation coordination."""
    def __init__(self, store: object) -> None:
        self.store = store

    def begin(self, intent: object) -> str:
        raise NotImplementedError

    def complete(self, intent_id: str, result: object) -> None:
        raise NotImplementedError

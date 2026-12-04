from __future__ import annotations

class RelevanceService:
    """Applies RelevancePolicy to comparisons, auxiliary differences and findings."""
    def __init__(self, policy: object) -> None:
        self.policy = policy

    def filter(self, entries: object, findings: object = ()) -> object:
        raise NotImplementedError

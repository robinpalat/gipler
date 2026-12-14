from __future__ import annotations

class GitIntegrationService:
    """Optional conventional Git operations, separate from analysis."""
    def __init__(self, executor: object) -> None:
        self.executor = executor

    def execute(self, command: object) -> object:
        raise NotImplementedError

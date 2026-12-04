from __future__ import annotations
from typing import Protocol
from ..dto import GitCommandDTO, GitCommandResultDTO, GitObservationDTO, GitObservationRequest

class GitObserver(Protocol):
    def observe(self, request: GitObservationRequest) -> GitObservationDTO: ...

class GitCommandExecutor(Protocol):
    def execute(self, command: GitCommandDTO) -> GitCommandResultDTO: ...

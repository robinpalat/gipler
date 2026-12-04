from __future__ import annotations
from typing import Protocol
from ..dto import HashRequest, HashResultDTO

class ContentHasher(Protocol):
    def fingerprint(self, request: HashRequest) -> HashResultDTO: ...

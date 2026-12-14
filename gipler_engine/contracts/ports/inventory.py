from __future__ import annotations
from typing import Protocol
from ..dto import CaptureRequest, CaptureResultDTO

class InventoryReader(Protocol):
    def capture(self, request: CaptureRequest) -> CaptureResultDTO: ...

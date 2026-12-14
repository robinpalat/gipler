from __future__ import annotations
from enum import StrEnum

class RootAvailability(StrEnum):
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    INACCESSIBLE = "INACCESSIBLE"
    PARTIALLY_READABLE = "PARTIALLY_READABLE"

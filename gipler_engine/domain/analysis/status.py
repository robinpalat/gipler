from __future__ import annotations
from enum import StrEnum

class AnalysisValidity(StrEnum):
    COMPLETE = "COMPLETE"
    PARTIAL = "PARTIAL"
    INVALID = "INVALID"

class Freshness(StrEnum):
    CURRENT = "CURRENT"
    STALE = "STALE"

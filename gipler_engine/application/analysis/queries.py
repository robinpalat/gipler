from __future__ import annotations

class AnalysisQueryService:
    """Read queries over analysis results and read models."""
    def entries(self, query: object) -> object:
        raise NotImplementedError

    def relevant(self, query: object) -> object:
        raise NotImplementedError

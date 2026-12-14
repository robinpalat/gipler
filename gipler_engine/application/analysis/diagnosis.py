from __future__ import annotations

class DiagnosisService:
    """Builds findings from comparisons, captures and optional Git observations."""
    def diagnose(self, comparisons: object, captures: object, git: object | None = None) -> object:
        raise NotImplementedError

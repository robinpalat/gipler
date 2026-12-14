from __future__ import annotations

class WorkspaceAnalysisCoordinator:
    """Coordinates capture, membership, comparison, diagnosis and aggregation."""
    def __init__(self, captures: object, membership: object, comparison: object,
                 diagnosis: object, assembler: object) -> None:
        self.captures = captures
        self.membership = membership
        self.comparison = comparison
        self.diagnosis = diagnosis
        self.assembler = assembler

    def start(self, workspace_id: str, reference_ids: tuple[str, ...] = ()) -> object:
        raise NotImplementedError

from __future__ import annotations

class AnalysisAggregator:
    """Builds domain ReferenceAnalysis/WorkspaceAnalysis results."""
    def reference(self, reference_id: str, revision_id: str, master_capture: object,
                  reference_capture: object, comparisons: object = (),
                  findings: object = ()) -> object:
        raise NotImplementedError

    def workspace(self, workspace_id: str, revision_id: str,
                  references: object) -> object:
        raise NotImplementedError

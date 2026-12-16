"""Two-phase staged snapshot capture and final PSR acceptance."""
from __future__ import annotations

from pathlib import Path

from gipler_engine.application.psr.staging import stage_reference_snapshot
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import CreateWorkspace, ReferenceDraft
from gipler_engine.contracts.dto import CaptureRequest
from gipler_engine.contracts.queries import ReferenceSnapshotQuery


def test_staged_snapshot_can_be_accepted_after_workspace_creation(
    tmp_path: Path,
) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (reference / "a.txt").write_text("content", encoding="utf-8")
    container = build_engine(str(tmp_path / "config"), ":memory:")
    try:
        workspace = container.facade.create_workspace(CreateWorkspace(
            "W",
            str(master),
            ReferenceDraft("R", str(reference), reference_id="ref"),
            workspace_id="ws-staged",
        ))
        capture = container.inventory_capture.capture(CaptureRequest(
            root_id="ref",
            root_path=str(reference),
            revision_id=workspace.revision_id,
        ))
        staged = stage_reference_snapshot(
            workspace_id=workspace.workspace_id,
            reference_id="ref",
            normalization="nfc",
            capture=capture,
        )
        accepted = container.facade.accept_staged_reference_snapshot(
            staged, workspace.revision_id
        )
        assert accepted.accepted is True
        state = container.facade.get_reference_snapshot_state(
            ReferenceSnapshotQuery(workspace.workspace_id, "ref")
        )
        assert state.active is not None
        assert state.active.snapshot_id == staged.identity.snapshot_id
        assert state.active.root_path == str(reference)
    finally:
        container.shutdown(timeout_seconds=1.0)

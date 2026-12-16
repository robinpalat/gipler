"""Read model for administrative E_R/I_R/X_R entries."""
from __future__ import annotations

from pathlib import Path

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    OpenWorkspace,
    ReferenceDraft,
    UpdateMembershipRules,
    UpdateReferenceScope,
)
from gipler_engine.contracts.dto import InitialScopeDTO


def test_admin_entries_expose_e_r_i_r_x_r_origins_and_kinds(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "excluded.txt").write_text("x", encoding="utf-8")
    (reference / "excluded.txt").write_text("x", encoding="utf-8")
    (master / "tests").mkdir()
    (master / "tests" / "a.txt").write_text("a", encoding="utf-8")
    (master / "vendor").mkdir()
    (reference / "ref-dir").mkdir()

    container = build_engine(str(tmp_path / "config"), ":memory:")
    try:
        workspace = container.facade.create_workspace(CreateWorkspace(
            "W",
            str(master),
            ReferenceDraft("R", str(reference), reference_id="ref"),
            workspace_id="ws-admin",
        ))
        workspace = container.facade.update_membership_rules(UpdateMembershipRules(
            workspace.workspace_id,
            "ref",
            workspace.revision_id,
            (("REFERENCE", "excluded.txt"), ("REFERENCE", "ref-dir"), ("MASTER", "vendor")),
        ))
        workspace = container.facade.update_reference_scope(UpdateReferenceScope(
            workspace.workspace_id,
            "ref",
            workspace.revision_id,
            InitialScopeDTO(
                state="COMPLETE",
                excluded_master_paths=("tests/a.txt", "missing", "excluded.txt"),
            ),
        ))
        view = container.facade.get_reference_admin_entries(
            workspace.workspace_id, "ref"
        )
        by_path = {entry.relative_path: entry for entry in view.entries}
        assert by_path["excluded.txt"].origins == ("E_R", "X_R")
        assert by_path["excluded.txt"].kind == "file"
        assert by_path["ref-dir"].origins == ("E_R",)
        assert by_path["ref-dir"].kind == "directory"
        assert by_path["vendor"].origins == ("I_R",)
        assert by_path["vendor"].kind == "directory"
        assert by_path["tests/a.txt"].origins == ("X_R",)
        assert by_path["tests/a.txt"].kind == "file"
        assert by_path["missing"].origins == ("X_R",)
        assert by_path["missing"].kind == "unknown"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_admin_entries_reconstruct_after_container_reopen(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "tests").mkdir()
    (master / "tests" / "a.txt").write_text("a", encoding="utf-8")

    container = build_engine(str(tmp_path / "config"), ":memory:")
    try:
        workspace = container.facade.create_workspace(CreateWorkspace(
            "W",
            str(master),
            ReferenceDraft("R", str(reference), reference_id="ref"),
            workspace_id="ws-admin-reopen",
        ))
        workspace = container.facade.update_membership_rules(UpdateMembershipRules(
            workspace.workspace_id,
            "ref",
            workspace.revision_id,
            (("MASTER", "i-rule.txt"), ("REFERENCE", "e-rule.txt")),
        ))
        container.facade.update_reference_scope(UpdateReferenceScope(
            workspace.workspace_id,
            "ref",
            workspace.revision_id,
            InitialScopeDTO(
                state="COMPLETE",
                excluded_master_paths=("tests/a.txt",),
            ),
        ))
    finally:
        container.shutdown(timeout_seconds=1.0)

    reopened = build_engine(str(tmp_path / "config"), ":memory:")
    try:
        view = reopened.facade.open_workspace(OpenWorkspace("ws-admin-reopen"))
        entries = reopened.facade.get_reference_admin_entries(
            view.workspace_id, "ref"
        ).entries
        by_path = {entry.relative_path: entry for entry in entries}
        assert by_path["i-rule.txt"].origins == ("I_R",)
        assert by_path["e-rule.txt"].origins == ("E_R",)
        assert by_path["tests/a.txt"].origins == ("X_R",)
        assert by_path["tests/a.txt"].kind == "file"
    finally:
        reopened.shutdown(timeout_seconds=1.0)

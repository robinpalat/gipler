"""Read-only physical revalidation tests for authorized tree manifests."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.application.analysis.membership import EffectiveInventory
from gipler_engine.application.operations.planning import (
    OperationPlanStore,
    OperationPlanningService,
)
from gipler_engine.application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from gipler_engine.application.operations.tree_revalidation import (
    TreeRevalidationService,
)
from gipler_engine.contracts.dto import CaptureRequest
from gipler_engine.domain.analysis.captures import CaptureStatus
from gipler_engine.domain.operations.plan import OperationDirection
from gipler_engine.domain.operations.tree_revalidation import TreeRevalidationState
from gipler_engine.domain.shared.ids import ReferenceId, RootId, WorkspaceId
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader


def _write(path: Path, text: str = "content") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _capture_roots(master_root: Path, reference_root: Path):
    reader = InventoryCaptureService(LocalInventoryReader())
    master = reader.capture(CaptureRequest(
        "master", str(master_root), "rev-1"
    ))
    reference = reader.capture(CaptureRequest(
        "ref-1", str(reference_root), "rev-1"
    ))
    return master, reference


def _effective(master, reference) -> EffectiveInventory:
    return EffectiveInventory(
        workspace_id=WorkspaceId("ws"),
        reference_id=ReferenceId("ref-1"),
        master_capture=master,
        reference_capture=reference,
        master_entries=master.entries,
        reference_entries=reference.entries,
        rules_revision_id="rules-1",
    )


def _authorized_plan(tmp_path: Path, *, tree: str = "tree"):
    master_root = tmp_path / "master"
    reference_root = tmp_path / "ref"
    master_root.mkdir()
    reference_root.mkdir()
    _write(master_root / tree / "dir" / "file.txt", "hello")
    _write(master_root / tree / "top.txt", "top")
    (master_root / tree / "empty").mkdir(parents=True)
    master, reference = _capture_roots(master_root, reference_root)
    effective = _effective(master, reference)
    store = OperationPlanStore()
    planning = OperationPlanningService(store)
    plan = planning.prepare_tree(
        effective,
        ComparisonService().compare_effective(effective),
        "analysis-1",
        "ws",
        "ref-1",
        root_path=tree,
        direction=OperationDirection.MASTER_TO_REFERENCE,
        source_root_path=str(master_root),
        destination_root_path=str(reference_root),
    )
    authorization = TreeOperationAuthorizationService(store).authorize(plan.tree_id)
    revalidation = TreeRevalidationService(
        store, InventoryCaptureService(LocalInventoryReader())
    )
    return (
        master_root, reference_root, store, plan, authorization, revalidation,
    )


def test_intact_tree_is_valid(tmp_path: Path) -> None:
    master, reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.VALID
    assert result.valid is True
    assert result.tree_id == plan.tree_id
    assert result.manifest_digest == plan.manifest_digest
    assert "tree/dir/file.txt" in result.checked_elements
    assert result.missing_elements == ()
    assert result.new_entries == ()
    assert result.type_changes == ()
    assert result.hash_changes == ()
    assert result.directory_identity_changes == ()
    assert result.blockers == ()
    assert result.uncertainties == ()
    assert master.is_dir()
    assert reference.is_dir()


def test_missing_file_makes_tree_stale(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    (master / "tree" / "top.txt").unlink()
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.STALE
    assert "tree/top.txt" in result.missing_elements


def test_modified_file_makes_tree_stale(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    (master / "tree" / "top.txt").write_text("changed", encoding="utf-8")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.STALE
    assert "tree/top.txt" in result.hash_changes
    assert "tree/top.txt" in result.modified_elements


def test_type_change_makes_tree_stale(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    (master / "tree" / "top.txt").unlink()
    (master / "tree" / "top.txt").mkdir()
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.STALE
    assert "tree/top.txt" in result.type_changes


def test_symlink_replacing_authorized_file_blocks_tree(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    target = master / "target.txt"
    target.write_text("target", encoding="utf-8")
    (master / "tree" / "top.txt").unlink()
    os.symlink(target, master / "tree" / "top.txt")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.BLOCKED
    assert "tree/top.txt" in result.type_changes
    assert any("symlink" in reason.lower() for reason in result.blockers)


def test_missing_directory_and_children_are_reported(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    (master / "tree" / "dir" / "file.txt").unlink()
    (master / "tree" / "dir").rmdir()
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.STALE
    assert "tree/dir" in result.missing_elements
    assert "tree/dir/file.txt" in result.missing_elements


def test_directory_identity_change_blocks_tree(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    directory = master / "tree" / "dir"
    file_content = (directory / "file.txt").read_text(encoding="utf-8")
    (directory / "file.txt").unlink()
    directory.rmdir()
    directory.mkdir()
    (directory / "file.txt").write_text(file_content, encoding="utf-8")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.BLOCKED
    assert "tree/dir" in result.directory_identity_changes
    assert any("identity" in reason.lower() for reason in result.blockers)


def test_new_entry_in_root_and_nested_directories_makes_tree_stale(
    tmp_path: Path,
) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    _write(master / "tree" / "new.txt", "new")
    _write(master / "tree" / "dir" / "nested-new.txt", "nested")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.STALE
    assert "tree/new.txt" in result.new_entries
    assert "tree/dir/nested-new.txt" in result.new_entries


def test_new_entry_under_empty_directory_makes_tree_stale(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    _write(master / "tree" / "empty" / "unexpected.txt", "unexpected")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.STALE
    assert "tree/empty/unexpected.txt" in result.new_entries


def test_destination_occupied_after_authorization_blocks_tree(tmp_path: Path) -> None:
    _master, reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    (reference / "tree").mkdir()
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.BLOCKED
    assert any("destination" in reason.lower() for reason in result.blockers)


def test_root_or_membership_or_context_change_is_stale(tmp_path: Path) -> None:
    master, reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    root_change = service.revalidate(
        plan.tree_id, source_root_path=str(master / "other")
    )
    assert root_change.state is TreeRevalidationState.STALE
    assert any("source" in reason.lower() for reason in root_change.stale_reasons)

    membership_change = service.revalidate(
        plan.tree_id, rules_revision_id="rules-2"
    )
    assert membership_change.state is TreeRevalidationState.STALE
    assert any("membership" in reason.lower() for reason in membership_change.stale_reasons)

    analysis_change = service.revalidate(plan.tree_id, analysis_id="analysis-2")
    assert analysis_change.state is TreeRevalidationState.STALE
    assert any("analysis" in reason.lower() for reason in analysis_change.stale_reasons)

    capture_change = service.revalidate(
        plan.tree_id, master_capture_id="other-capture"
    )
    assert capture_change.state is TreeRevalidationState.STALE
    assert any("capture" in reason.lower() for reason in capture_change.stale_reasons)


def test_other_manifest_authorization_cannot_be_reused(tmp_path: Path) -> None:
    master, reference, store, first, first_auth, service = _authorized_plan(tmp_path)
    _write(master / "tree" / "other.txt", "other")
    captured_master = InventoryCaptureService(LocalInventoryReader()).capture(
        CaptureRequest("master", str(master), "rev-1")
    )
    captured_reference = InventoryCaptureService(LocalInventoryReader()).capture(
        CaptureRequest("ref-1", str(reference), "rev-1")
    )
    effective = _effective(captured_master, captured_reference)
    second = OperationPlanningService(store).prepare_tree(
        effective,
        ComparisonService().compare_effective(effective),
        "analysis-1",
        "ws",
        "ref-1",
        root_path="tree",
        source_root_path=str(master),
        destination_root_path=str(reference),
    )
    auth_service = TreeOperationAuthorizationService(store)
    second_auth = auth_service.authorize(second.tree_id)
    assert second.tree_id != first.tree_id
    result = service.revalidate(second.tree_id)
    assert result.state is TreeRevalidationState.VALID
    assert result.authorization_id == second_auth.authorization_id
    assert first_auth.authorization_id != second_auth.authorization_id
    assert auth_service.validate(first_auth, tree_id=second.tree_id) is False


def test_incomplete_capture_is_partial_not_valid(tmp_path: Path) -> None:
    master, reference, store, plan, _auth, _service = _authorized_plan(tmp_path)
    source_capture = InventoryCaptureService(LocalInventoryReader()).capture(
        CaptureRequest("master", str(master), "rev-1")
    )
    destination_capture = InventoryCaptureService(LocalInventoryReader()).capture(
        CaptureRequest("ref-1", str(reference), "rev-1")
    )
    partial_source = replace(
        source_capture,
        result=replace(source_capture.result, status=CaptureStatus.PARTIAL),
    )

    class FakeCapture:
        def capture(self, request):
            if request.root_id == "master":
                return partial_source
            return destination_capture

    result = TreeRevalidationService(store, FakeCapture()).revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.PARTIAL
    assert result.uncertainties


def test_revalidation_has_no_physical_effects(tmp_path: Path) -> None:
    master, reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    before = {
        path.relative_to(tmp_path): (
            path.read_bytes() if path.is_file() else None,
            path.stat().st_mtime_ns,
        )
        for path in tmp_path.rglob("*")
    }
    result = service.revalidate(plan.tree_id)
    after = {
        path.relative_to(tmp_path): (
            path.read_bytes() if path.is_file() else None,
            path.stat().st_mtime_ns,
        )
        for path in tmp_path.rglob("*")
    }
    assert result.state is TreeRevalidationState.VALID
    assert before == after


def test_symlink_ancestor_blocks_tree(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(
        tmp_path, tree="outer/tree"
    )
    outer = master / "outer"
    moved = master / "outer-real"
    outer.rename(moved)
    os.symlink(moved, outer)
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.BLOCKED
    assert any("ancestor" in reason.lower() for reason in result.blockers)


def test_symlink_destination_ancestor_blocks_tree(tmp_path: Path) -> None:
    _master, reference, _store, plan, _auth, service = _authorized_plan(
        tmp_path, tree="outer/tree"
    )
    target = tmp_path / "destination-elsewhere"
    target.mkdir()
    os.symlink(target, reference / "outer")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.BLOCKED
    assert any("destination" in reason.lower() for reason in result.blockers)


def test_new_symlink_inside_tree_blocks_tree(tmp_path: Path) -> None:
    master, _reference, _store, plan, _auth, service = _authorized_plan(tmp_path)
    target = master / "target.txt"
    target.write_text("target", encoding="utf-8")
    os.symlink(target, master / "tree" / "new-link")
    result = service.revalidate(plan.tree_id)
    assert result.state is TreeRevalidationState.BLOCKED
    assert "tree/new-link" in result.new_entries
    assert any("symlink" in reason.lower() for reason in result.blockers)

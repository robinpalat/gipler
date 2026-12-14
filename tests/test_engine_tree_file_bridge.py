"""Tree-authorized file execution bridge tests."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.membership import EffectiveInventory
from gipler_engine.application.operations.file_executor import FileOperationExecutor
from gipler_engine.application.operations.planning import (
    OperationPlanStore,
    OperationPlanningService,
)
from gipler_engine.application.operations.revalidation import OperationRevalidationService
from gipler_engine.application.operations.target_reservations import (
    TargetReservationRegistry,
)
from gipler_engine.application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from gipler_engine.application.operations.tree_file_bridge import (
    TreeFileExecutionBridge,
)
from gipler_engine.application.operations.tree_revalidation import (
    TreeRevalidationService,
)
from gipler_engine.contracts.dto import CaptureRequest, PublishResultDTO
from gipler_engine.domain.operations.plan import OperationDirection
from gipler_engine.domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from gipler_engine.infrastructure.filesystem.hasher import LocalContentHasher
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)
from gipler_engine.infrastructure.publishing.directory_creator import SafeDirectoryCreator
from gipler_engine.infrastructure.publishing.safe_publisher import LocalSafePublisher

from .test_engine_operations_execution import FakeEvidence, FakePublisher


def _write(path: Path, text: str = "content") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _capture(root: Path, root_id: str):
    return InventoryCaptureService(LocalInventoryReader()).capture(
        CaptureRequest(root_id, str(root), "rev-1")
    )


def _tree_setup(
    tmp_path: Path, *,
    relative: str = "tree/file.txt",
    empty_dirs: tuple[str, ...] = (),
):
    master = tmp_path / "master"
    reference = tmp_path / "ref"
    master.mkdir()
    reference.mkdir()
    _write(master / relative, "tree-file")
    for empty_dir in empty_dirs:
        (master / empty_dir).mkdir(parents=True, exist_ok=True)
    master_capture = _capture(master, "master")
    reference_capture = _capture(reference, "ref-1")
    effective = EffectiveInventory(
        workspace_id="ws",
        reference_id="ref-1",
        master_capture=master_capture,
        reference_capture=reference_capture,
        master_entries=master_capture.entries,
        reference_entries=reference_capture.entries,
        rules_revision_id="rules-1",
    )
    store = OperationPlanStore()
    plan = OperationPlanningService(store).prepare_tree(
        effective,
        ComparisonService().compare_effective(effective),
        "analysis-1",
        "ws",
        "ref-1",
        root_path="tree",
        source_root_path=str(master),
        destination_root_path=str(reference),
    )
    auth = TreeOperationAuthorizationService(store).authorize(plan.tree_id)
    registry = TargetReservationRegistry()
    owner = registry.new_owner()
    root_path = reference / "tree"
    assert registry.reserve_subtree(str(root_path), owner)
    evidence = SqliteOperationEvidenceStore(str(tmp_path / "evidence.sqlite"))
    executor = FileOperationExecutor(
        LocalSafePublisher(),
        evidence,
        OperationRevalidationService(hasher=LocalContentHasher()),
        SafeDirectoryCreator(),
        registry,
    )
    revalidation = TreeRevalidationService(store, InventoryCaptureService(
        LocalInventoryReader()
    ))
    bridge = TreeFileExecutionBridge(store, executor, revalidation)
    return (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    )


def test_tree_authorized_file_executes_and_preserves_root_reservation(
    tmp_path: Path,
) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        operation = plan.file_operations[0]
        assert str(operation.operation_id) in {
            str(item) for item in auth.authorized_file_operation_ids
        }
        result = bridge.execute(plan.tree_id, str(operation.operation_id), owner)
        assert result.state.value == "SUCCEEDED"
        assert result.published is True
        assert (reference / "tree" / "file.txt").read_text(encoding="utf-8") == "tree-file"
        assert registry.owner_covers(str(root_path), owner) is True
        assert registry.active_paths() == (
            TargetReservationRegistry.normalize(str(root_path)),
        )
        phases = [
            item.phase for item in evidence.load(result.evidence[0]["intent_id"])
        ]
        assert "COMPLETED" in phases
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_rejects_operation_not_in_manifest(tmp_path: Path) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        from gipler_engine.contracts.errors import NotFound

        with pytest.raises(NotFound):
            bridge.execute(plan.tree_id, "op-not-in-tree", owner)
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_rejects_manifest_operation_not_authorized(
    tmp_path: Path,
) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        current = store.get_tree(plan.tree_id)
        reduced = replace(
            current.authorization,
            authorized_file_operation_ids=(),
        )
        store.replace_tree(replace(current, authorization=reduced))
        operation = plan.file_operations[0]
        result = bridge.execute(plan.tree_id, str(operation.operation_id), owner)
        assert result.state.value == "BLOCKED"
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_rejects_stale_obsolete_and_wrong_context(
    tmp_path: Path,
) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        operation = plan.file_operations[0]
        stale = bridge.execute(
            plan.tree_id, str(operation.operation_id), owner,
            expected_digest="wrong-digest",
        )
        assert stale.state.value == "STALE"
        wrong_workspace = bridge.execute(
            plan.tree_id, str(operation.operation_id), owner,
            expected_workspace_id="other-workspace",
        )
        assert wrong_workspace.state.value == "STALE"
        wrong_reference = bridge.execute(
            plan.tree_id, str(operation.operation_id), owner,
            expected_reference_id="other-reference",
        )
        assert wrong_reference.state.value == "STALE"
        wrong_direction = bridge.execute(
            plan.tree_id, str(operation.operation_id), owner,
            expected_direction=OperationDirection.REFERENCE_TO_MASTER,
        )
        assert wrong_direction.state.value == "STALE"
        assert not (reference / "tree" / "file.txt").exists()

        store.invalidate_tree(plan.tree_id, "membership changed")
        obsolete = bridge.execute(plan.tree_id, str(operation.operation_id), owner)
        assert obsolete.state.value == "STALE"
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_rejects_missing_or_wrong_ownership(tmp_path: Path) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        operation = plan.file_operations[0]
        other = registry.new_owner()
        absent = bridge.execute(plan.tree_id, str(operation.operation_id), other)
        assert absent.state.value == "BLOCKED"
        assert not (reference / "tree" / "file.txt").exists()
        assert registry.owner_covers(str(root_path), owner) is True
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_failure_preserves_root_reservation(tmp_path: Path) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        operation = plan.file_operations[0]
        failing_executor = FileOperationExecutor(
            FakePublisher(result=PublishResultDTO(
                "FAILED_PREPARATION", detail="simulated failure"
            )),
            FakeEvidence(),
            OperationRevalidationService(hasher=LocalContentHasher()),
            SafeDirectoryCreator(),
            registry,
        )
        revalidation = TreeRevalidationService(store, InventoryCaptureService(
            LocalInventoryReader()
        ))
        failing_bridge = TreeFileExecutionBridge(
            store, failing_executor, revalidation
        )
        result = failing_bridge.execute(
            plan.tree_id, str(operation.operation_id), owner
        )
        assert result.state.value == "FAILED"
        assert registry.owner_covers(str(root_path), owner) is True
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_release_of_child_does_not_release_root(tmp_path: Path) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        operation = plan.file_operations[0]
        result = bridge.execute(plan.tree_id, str(operation.operation_id), owner)
        assert result.state.value == "SUCCEEDED"
        assert registry.owner_covers(str(root_path), owner) is True
        assert TargetReservationRegistry.normalize(str(root_path)) in registry.active_paths()
        assert len(registry.active_paths()) == 1
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def test_tree_bridge_rejects_other_owner_overlap(tmp_path: Path) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root_path,
        evidence, bridge,
    ) = _tree_setup(tmp_path)
    try:
        operation = plan.file_operations[0]
        other = registry.new_owner()
        assert registry.claim(str(root_path / "other"), other) is False
        result = bridge.execute(plan.tree_id, str(operation.operation_id), other)
        assert result.state.value == "BLOCKED"
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root_path), owner)
        evidence.close()


def _fake_revalidation(state: TreeRevalidationState, *, on_revalidate=None):
    class FakeRevalidation:
        def revalidate(self, tree_id, **kwargs):
            if on_revalidate is not None:
                on_revalidate()
            return TreeRevalidationResult(
                tree_id=tree_id,
                authorization_id="auth-1",
                manifest_digest="digest-1",
                state=state,
                stale_reasons=(
                    ("simulated stale",) if state is TreeRevalidationState.STALE else ()
                ),
                blockers=(
                    ("simulated blocked",) if state is TreeRevalidationState.BLOCKED else ()
                ),
                uncertainties=(
                    ("simulated partial",) if state is TreeRevalidationState.PARTIAL else ()
                ),
            )

    return FakeRevalidation()


def test_revalidation_stale_after_new_source_entry_blocks(tmp_path: Path) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, bridge = _tree_setup(tmp_path)
    try:
        _write(master / "tree" / "extra.txt", "extra")
        result = bridge.execute(plan.tree_id, str(plan.file_operations[0].operation_id), owner)
        assert result.state.value == "STALE"
        assert not (reference / "tree" / "file.txt").exists()
        assert registry.owner_covers(str(root), owner) is True
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_revalidation_stale_after_source_file_change_blocks(tmp_path: Path) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, bridge = _tree_setup(tmp_path)
    try:
        (master / "tree" / "file.txt").write_text("changed", encoding="utf-8")
        result = bridge.execute(plan.tree_id, str(plan.file_operations[0].operation_id), owner)
        assert result.state.value == "STALE"
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_revalidation_stale_after_source_delete_and_type_change(tmp_path: Path) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, bridge = _tree_setup(tmp_path)
    try:
        (master / "tree" / "file.txt").unlink()
        result = bridge.execute(plan.tree_id, str(plan.file_operations[0].operation_id), owner)
        assert result.state.value == "STALE"

        (master / "tree" / "file.txt").mkdir()
        result = bridge.execute(plan.tree_id, str(plan.file_operations[0].operation_id), owner)
        assert result.state.value == "STALE"
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_revalidation_blocks_when_destination_appears(tmp_path: Path) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, bridge = _tree_setup(tmp_path)
    try:
        (reference / "tree").mkdir()
        result = bridge.execute(plan.tree_id, str(plan.file_operations[0].operation_id), owner)
        assert result.state.value == "BLOCKED"
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_nonvalid_revalidation_never_calls_file_executor(tmp_path: Path) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, _bridge = _tree_setup(tmp_path)

    class SpyExecutor:
        def __init__(self):
            self.reservations = registry
            self.called = False

        def execute(self, operation, context, cancellation=None):
            self.called = True
            raise AssertionError("file executor must not be called")

    try:
        for state in (
            TreeRevalidationState.STALE,
            TreeRevalidationState.BLOCKED,
            TreeRevalidationState.PARTIAL,
        ):
            spy = SpyExecutor()
            bridge = TreeFileExecutionBridge(
                store, spy, _fake_revalidation(state)
            )
            result = bridge.execute(
                plan.tree_id, str(plan.file_operations[0].operation_id), owner
            )
            assert result.state.value in {"STALE", "BLOCKED"}
            assert spy.called is False
            assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_reservation_lost_during_revalidation_blocks_before_file_executor(
    tmp_path: Path,
) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, _bridge = _tree_setup(tmp_path)

    class SpyExecutor:
        def __init__(self):
            self.reservations = registry
            self.called = False

        def execute(self, operation, context, cancellation=None):
            self.called = True
            raise AssertionError("file executor must not be called")

    def release_root():
        registry.release(str(root), owner)

    spy = SpyExecutor()
    bridge = TreeFileExecutionBridge(
        store, spy, _fake_revalidation(
            TreeRevalidationState.VALID, on_revalidate=release_root
        )
    )
    try:
        result = bridge.execute(
            plan.tree_id, str(plan.file_operations[0].operation_id), owner
        )
        assert result.state.value == "BLOCKED"
        assert spy.called is False
        assert not (reference / "tree" / "file.txt").exists()
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_reservation_missing_before_revalidation_blocks_before_capture(
    tmp_path: Path,
) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, _bridge = _tree_setup(tmp_path)

    class SpyRevalidation:
        def __init__(self):
            self.called = False

        def revalidate(self, tree_id, **kwargs):
            self.called = True
            raise AssertionError("revalidation must not be called")

    class SpyExecutor:
        def __init__(self):
            self.reservations = registry
            self.called = False

        def execute(self, operation, context, cancellation=None):
            self.called = True
            raise AssertionError("file executor must not be called")

    spy_revalidation = SpyRevalidation()
    spy_executor = SpyExecutor()
    bridge = TreeFileExecutionBridge(store, spy_executor, spy_revalidation)
    other = registry.new_owner()
    try:
        result = bridge.execute(
            plan.tree_id, str(plan.file_operations[0].operation_id), other
        )
        assert result.state.value == "BLOCKED"
        assert spy_revalidation.called is False
        assert spy_executor.called is False
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_revalidation_does_not_modify_manifest_or_authorization(tmp_path: Path) -> None:
    master, reference, store, plan, auth, registry, owner, root, evidence, bridge = _tree_setup(tmp_path)
    try:
        before = store.get_tree(plan.tree_id)
        result = bridge.execute(plan.tree_id, str(plan.file_operations[0].operation_id), owner)
        after = store.get_tree(plan.tree_id)
        assert result.state.value == "SUCCEEDED"
        assert after.manifest_digest == before.manifest_digest
        assert after.authorization == before.authorization
        assert after.elements == before.elements
    finally:
        registry.release(str(root), owner)
        evidence.close()


def test_revalidation_stale_after_structural_directory_disappears(
    tmp_path: Path,
) -> None:
    (
        master, reference, store, plan, auth, registry, owner, root,
        evidence, bridge,
    ) = _tree_setup(tmp_path, relative="tree/dir/file.txt")
    try:
        (master / "tree" / "dir" / "file.txt").unlink()
        (master / "tree" / "dir").rmdir()
        result = bridge.execute(
            plan.tree_id, str(plan.file_operations[0].operation_id), owner
        )
        assert result.state.value in {"STALE", "BLOCKED"}
        assert not (reference / "tree" / "dir" / "file.txt").exists()
        assert registry.owner_covers(str(root), owner) is True
    finally:
        registry.release(str(root), owner)
        evidence.close()

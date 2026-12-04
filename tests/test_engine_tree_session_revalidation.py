"""Tests for expectation-aware revalidation of running tree sessions."""
from __future__ import annotations

import hashlib
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.membership import EffectiveInventory
from gipler_engine.application.operations.planning import (
    OperationPlanStore,
    OperationPlanningService,
)
from gipler_engine.application.operations.target_reservations import (
    TargetReservationRegistry,
)
from gipler_engine.application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from gipler_engine.application.operations.tree_execution_session import (
    TreeExecutionSession,
)
from gipler_engine.application.operations.tree_revalidation import (
    TreeRevalidationService,
)
from gipler_engine.application.operations.tree_session_revalidation import (
    TreeSessionRevalidationService,
)
from gipler_engine.contracts.dto import CaptureRequest
from gipler_engine.domain.analysis.captures import CaptureStatus
from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.operations.plan import PlanState
from gipler_engine.domain.operations.tree import TreeElementRole
from gipler_engine.domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationExpectation,
    TreeDestinationRootState,
    TreeExecutionSessionStatus,
    TreeExpectedDirectory,
    TreeExpectedFile,
    TreePhysicalIdentity,
    TreeUncertainEffect,
)
from gipler_engine.domain.shared.ids import OperationId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _setup(tmp_path: Path):
    master = tmp_path / "master"
    reference = tmp_path / "ref"
    master.mkdir()
    reference.mkdir()
    _write(master / "tree" / "dir" / "file.txt", "nested")
    _write(master / "tree" / "top.txt", "top")
    capture = InventoryCaptureService(LocalInventoryReader())
    master_capture = capture.capture(CaptureRequest("master", str(master), "rev-1"))
    reference_capture = capture.capture(CaptureRequest("ref-1", str(reference), "rev-1"))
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
    authorization = TreeOperationAuthorizationService(store)
    authorization.authorize(plan.tree_id)
    reservations = TargetReservationRegistry()
    revalidation = TreeRevalidationService(
        store, InventoryCaptureService(LocalInventoryReader())
    )
    session = TreeExecutionSession.create(
        store=store,
        reservations=reservations,
        authorization=authorization,
        revalidation=revalidation,
        tree_id=plan.tree_id,
        expected_digest=plan.manifest_digest,
        expected_workspace_id="ws",
        expected_reference_id="ref-1",
    )
    return store, reservations, session, reference / "tree", revalidation


class FakeSession:
    def __init__(
        self,
        base: TreeExecutionSession,
        expectation: TreeDestinationExpectation,
        *,
        status: TreeExecutionSessionStatus = TreeExecutionSessionStatus.RUNNING,
        root_reserved: bool = True,
    ) -> None:
        self.base = base
        self._expectation = expectation
        self._status = status
        self._root_reserved = root_reserved

    def __getattr__(self, name):
        return getattr(self.base, name)

    @property
    def expectation(self) -> TreeDestinationExpectation:
        return self._expectation

    @property
    def status(self) -> TreeExecutionSessionStatus:
        return self._status

    @property
    def root_reserved(self) -> bool:
        return self._root_reserved


def _identity(path: Path) -> TreePhysicalIdentity:
    stat = path.stat()
    return TreePhysicalIdentity(stat.st_dev, stat.st_ino)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_destination(root: Path) -> None:
    _write(root / "dir" / "file.txt", "nested")
    _write(root / "top.txt", "top")


def _present_expectation(
    session: TreeExecutionSession,
    root: Path,
    *,
    only_file: bool = False,
) -> TreeDestinationExpectation:
    tree = session._store.get_tree(session.tree_id)
    operation_id = tree.file_operations[0].operation_id
    expectation = session.expectation.with_root_present(_identity(root))
    if not only_file:
        expectation = expectation.with_directory(
            TreeExpectedDirectory(
                relative_path=RelativePath("tree/dir"),
                role=TreeElementRole.STRUCTURAL_DIRECTORY,
                identity=_identity(root / "dir"),
            )
        )
    files = ("tree/top.txt",) if only_file else (
        "tree/dir/file.txt", "tree/top.txt",
    )
    for relative in files:
        path = root / relative.removeprefix("tree/")
        expectation = expectation.with_file(
            TreeExpectedFile(
                relative_path=RelativePath(relative),
                sha256=_hash(path),
                operation_id=operation_id,
                identity=_identity(path),
            )
        )
    return expectation


def _present_service(tmp_path: Path):
    store, reservations, session, root, revalidation = _setup(tmp_path)
    assert session.start() is True
    _create_destination(root)
    fake = FakeSession(session, _present_expectation(session, root))
    return (
        store, reservations, session, fake, root,
        TreeSessionRevalidationService(revalidation),
    )


def test_non_running_session_is_blocked(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation = _setup(tmp_path)
    assert session.start() is True
    fake = FakeSession(
        session, session.expectation,
        status=TreeExecutionSessionStatus.CLOSED,
    )
    result = TreeSessionRevalidationService(_revalidation).revalidate(fake)
    session.close()
    assert result.state is TreeRevalidationState.BLOCKED


def test_absent_expected_root_is_valid_from_a_running_session(tmp_path: Path) -> None:
    _store, reservations, session, root, _revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        result = session.revalidate()
        assert result.state is TreeRevalidationState.VALID
        assert result.valid is True
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert reservations.owner_covers(str(root), session.owner) is True
        assert not root.exists()
    finally:
        session.close()


def test_present_expected_tree_is_valid(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.VALID
        assert result.valid is True
        assert result.missing_elements == ()
        assert result.new_entries == ()
        assert result.hash_changes == ()
        assert session.status is TreeExecutionSessionStatus.RUNNING
    finally:
        session.close()


def test_unknown_destination_root_is_never_valid(tmp_path: Path) -> None:
    store, reservations, session, root, revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        expectation = replace(
            session.expectation,
            root_state=TreeDestinationRootState.UNKNOWN,
        )
        fake = FakeSession(session, expectation)
        result = TreeSessionRevalidationService(revalidation).revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert any("unknown" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_expected_file_hash_change_is_stale(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        (root / "top.txt").write_text("changed", encoding="utf-8")
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.STALE
        assert "tree/top.txt" in result.hash_changes
        assert "tree/top.txt" in result.modified_elements
    finally:
        session.close()


def test_missing_expected_file_is_stale(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        (root / "dir" / "file.txt").unlink()
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.STALE
        assert "tree/dir/file.txt" in result.missing_elements
    finally:
        session.close()


def test_unexpected_destination_entry_is_blocked(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        _write(root / "extra.txt", "extra")
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert "tree/extra.txt" in result.new_entries
        assert any("unexpected" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_destination_root_disappearing_is_blocked(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        import shutil
        shutil.rmtree(root)
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert any("root disappeared" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_expected_directory_replaced_by_symlink_is_blocked(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        (root / "dir" / "file.txt").unlink()
        (root / "dir").rmdir()
        target = tmp_path / "elsewhere"
        target.mkdir()
        os.symlink(target, root / "dir")
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert "tree/dir" in result.type_changes
        assert any("symlink" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_uncertain_effect_is_partial_not_valid(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        fake._expectation = fake.expectation.with_uncertain_effect(
            TreeUncertainEffect(
                RelativePath("tree/unknown.txt"),
                EntryKind.FILE,
                "publication evidence is incomplete",
            )
        )
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.PARTIAL
        assert result.valid is False
        assert any("uncertain" in item.lower() for item in result.uncertainties)
    finally:
        session.close()


def test_stale_authorization_is_not_masked_by_expectation(tmp_path: Path) -> None:
    store, reservations, session, root, _revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        tree = store.get_tree(session.tree_id)
        store.replace_tree(replace(tree, state=PlanState.STALE, authorization=None))
        result = session.revalidate()
        assert result.state is TreeRevalidationState.STALE
    finally:
        session.close()


def test_root_identity_change_is_blocked(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        import shutil
        shutil.rmtree(root)
        _create_destination(root)
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert "tree" in result.directory_identity_changes
        assert any("identity" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_directory_identity_change_is_blocked(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        content = (root / "dir" / "file.txt").read_text(encoding="utf-8")
        (root / "dir" / "file.txt").unlink()
        (root / "dir").rmdir()
        _write(root / "dir" / "file.txt", content)
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert "tree/dir" in result.directory_identity_changes
        assert any("identity" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_extra_file_while_expectation_root_present_is_blocked(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        _write(root / "dir" / "extra.txt", "extra")
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert "tree/dir/extra.txt" in result.new_entries
    finally:
        session.close()


def test_expectation_mismatch_is_rejected_without_caller_override(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        fake._expectation = replace(fake.expectation, tree_id="another-tree")
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.BLOCKED
        assert any("expectation" in reason.lower() for reason in result.blockers)
        with pytest.raises(TypeError):
            service.revalidate(fake, expectation=fake.expectation)
    finally:
        session.close()


def test_reservation_loss_blocks_revalidation(tmp_path: Path) -> None:
    store, reservations, session, root, _revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        reservations.release(str(root), session.owner)
        result = session.revalidate()
        assert result.state is TreeRevalidationState.BLOCKED
        assert any("reservation" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_revalidation_does_not_mutate_expectation_or_tree(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        before = fake.expectation.canonical()
        tree_before = store.get_tree(session.tree_id).canonical_manifest()
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.VALID
        assert fake.expectation.canonical() == before
        assert store.get_tree(session.tree_id).canonical_manifest() == tree_before
        assert fake.expectation is fake.expectation
    finally:
        session.close()


def test_revalidation_has_no_physical_effects(tmp_path: Path) -> None:
    store, reservations, session, fake, root, service = _present_service(tmp_path)
    try:
        before = {
            path.relative_to(root): (
                path.read_bytes() if path.is_file() else None,
                path.stat().st_mtime_ns,
            )
            for path in root.rglob("*")
            if not path.is_symlink()
        }
        result = service.revalidate(fake)
        after = {
            path.relative_to(root): (
                path.read_bytes() if path.is_file() else None,
                path.stat().st_mtime_ns,
            )
            for path in root.rglob("*")
            if not path.is_symlink()
        }
        assert result.state is TreeRevalidationState.VALID
        assert before == after
    finally:
        session.close()


def test_incomplete_capture_is_partial_not_valid(tmp_path: Path) -> None:
    store, reservations, session, root, revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        master = tmp_path / "master"
        reference = tmp_path / "ref"
        reader = InventoryCaptureService(LocalInventoryReader())
        source_capture = reader.capture(CaptureRequest("master", str(master), "rev-1"))
        destination_capture = reader.capture(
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

        session._session_revalidation = TreeSessionRevalidationService(
            TreeRevalidationService(store, FakeCapture())
        )
        result = session.revalidate()
        assert result.state is TreeRevalidationState.PARTIAL
        assert result.valid is False
        assert result.uncertainties
    finally:
        session.close()


def test_concurrent_session_revalidations_are_serialized(tmp_path: Path) -> None:
    store, reservations, session, root, _revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        started = threading.Event()
        release = threading.Event()
        state = {"active": 0, "max": 0, "calls": 0}
        guard = threading.Lock()

        class BlockingRevalidation:
            def revalidate(self, tree_id, **kwargs):
                with guard:
                    state["active"] += 1
                    state["calls"] += 1
                    state["max"] = max(state["max"], state["active"])
                started.set()
                release.wait(2.0)
                with guard:
                    state["active"] -= 1
                return TreeRevalidationResult(
                    tree_id=tree_id,
                    authorization_id=session.authorization.authorization_id,
                    manifest_digest=session.manifest_digest,
                    state=TreeRevalidationState.VALID,
                )

        session._session_revalidation = TreeSessionRevalidationService(
            BlockingRevalidation()
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(session.revalidate)
            assert started.wait(1.0)
            second = pool.submit(session.revalidate)
            time.sleep(0.05)
            release.set()
            first.result(timeout=3.0)
            second.result(timeout=3.0)
        assert state["calls"] == 2
        assert state["max"] == 1
    finally:
        session.close()


def test_unexpected_revalidation_failure_blocks_without_mutating_session(
    tmp_path: Path,
) -> None:
    store, reservations, session, root, _revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        before = session.expectation.canonical()

        class BrokenRevalidation:
            def revalidate(self, tree_id, **kwargs):
                raise RuntimeError("capture exploded")

        session._session_revalidation = TreeSessionRevalidationService(
            BrokenRevalidation()
        )
        result = session.revalidate()
        assert result.state is TreeRevalidationState.BLOCKED
        assert any("capture exploded" in reason for reason in result.blockers)
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.root_reserved is True
        assert reservations.owner_covers(str(root), session.owner) is True
        assert session.expectation.canonical() == before
    finally:
        session.close()


def test_direct_revalidation_rejects_a_foreign_expectation(tmp_path: Path) -> None:
    store, reservations, session, root, revalidation = _setup(tmp_path)
    try:
        assert session.start() is True
        foreign = replace(session.expectation, tree_id="another-tree")
        result = revalidation.revalidate(
            session.tree_id,
            expectation=foreign,
        )
        assert result.state is TreeRevalidationState.BLOCKED
        assert any("expectation" in reason.lower() for reason in result.blockers)
    finally:
        session.close()


def test_incomplete_destination_capture_is_partial_not_valid(tmp_path: Path) -> None:
    store, reservations, session, fake, root, _service = _present_service(tmp_path)
    try:
        reader = InventoryCaptureService(LocalInventoryReader())
        source_capture = reader.capture(
            CaptureRequest("master", str(tmp_path / "master"), "rev-1")
        )
        destination_capture = reader.capture(
            CaptureRequest("ref-1", str(tmp_path / "ref"), "rev-1")
        )
        partial_destination = replace(
            destination_capture,
            result=replace(
                destination_capture.result, status=CaptureStatus.PARTIAL
            ),
        )

        class FakeCapture:
            def capture(self, request):
                if request.root_id == "master":
                    return source_capture
                return partial_destination

        service = TreeSessionRevalidationService(
            TreeRevalidationService(store, FakeCapture())
        )
        result = service.revalidate(fake)
        assert result.state is TreeRevalidationState.PARTIAL
        assert result.valid is False
        assert any(
            "incomplete" in item.lower() for item in result.uncertainties
        )
    finally:
        session.close()

"""Integration tests for session-owned structure creation and expectation updates."""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
from gipler_engine.application.operations.tree_structure import (
    TreeStructureCreationService,
)
from gipler_engine.contracts.directory_creation import (
    DirectoryCreationError,
    DirectoryPreparation,
)
from gipler_engine.contracts.dto import CaptureRequest
from gipler_engine.domain.operations.tree import TreeElementRole
from gipler_engine.domain.operations.tree_execution import (
    TreeDirectoryResult,
    TreeDirectoryState,
    TreeStructureCreationResult,
)
from gipler_engine.domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationRootState,
    TreeEvidenceState,
    TreeExecutionSessionStatus,
    TreePhysicalIdentity,
)
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader
from gipler_engine.infrastructure.publishing.directory_creator import SafeDirectoryCreator


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _identity(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return int(stat.st_dev), int(stat.st_ino)


def _setup(
    tmp_path: Path,
    *,
    with_empty: bool = False,
    empty_source: bool = False,
    structure=None,
    session_revalidation=None,
    directory_creator=None,
    authority=None,
):
    master = tmp_path / "master"
    reference = tmp_path / "ref"
    master.mkdir()
    reference.mkdir()
    if empty_source:
        (master / "tree").mkdir(parents=True)
    else:
        _write(master / "tree" / "dir" / "file.txt", "nested")
        _write(master / "tree" / "top.txt", "top")
    if with_empty:
        (master / "tree" / "empty").mkdir(parents=True)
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
    if structure is None and directory_creator is None:
        structure = TreeStructureCreationService(
            SafeDirectoryCreator(), reservations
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
        structure=structure,
        session_revalidation=session_revalidation,
        directory_creator=directory_creator,
        authority=authority,
    )
    return store, reservations, session, reference / "tree", revalidation, structure


class FailingCreator:
    def __init__(self, base: SafeDirectoryCreator, fail_at: int = 2) -> None:
        self.base = base
        self.fail_at = fail_at
        self.calls = 0

    def prepare_directory(
        self, root, path, *, cancellation=None, expected_identities=None
    ):
        self.calls += 1
        if self.calls == self.fail_at:
            raise DirectoryCreationError(
                DirectoryPreparation(str(root), path, "", {}),
                "simulated failure",
                code="FAILED",
            )
        return self.base.prepare_directory(
            root,
            path,
            cancellation=cancellation,
            expected_identities=expected_identities,
        )

    def cleanup(self, preparation, *, in_use=None, cancellation=None):
        return self.base.cleanup(
            preparation, in_use=in_use, cancellation=cancellation
        )


class ExternalAfterRootCreator:
    def __init__(self, base: SafeDirectoryCreator, marker: Path) -> None:
        self.base = base
        self.marker = marker
        self.calls = 0

    def prepare_directory(
        self, root, path, *, cancellation=None, expected_identities=None
    ):
        self.calls += 1
        preparation = self.base.prepare_directory(
            root,
            path,
            cancellation=cancellation,
            expected_identities=expected_identities,
        )
        if path == "tree":
            self.marker.write_text("external", encoding="utf-8")
            return preparation
        raise DirectoryCreationError(
            DirectoryPreparation(str(root), path, "", {}),
            "simulated failure after root",
            code="FAILED",
        )

    def cleanup(self, preparation, *, in_use=None, cancellation=None):
        return self.base.cleanup(
            preparation, in_use=in_use, cancellation=cancellation
        )


class FakeStructure:
    def __init__(self, result=None, *, error=None) -> None:
        self.result = result
        self.error = error

    def create_structure(self, tree, owner, *, cancellation=None):
        if self.error is not None:
            raise self.error
        return self.result


class SequencedSessionRevalidation:
    def __init__(self, actual, second_factory) -> None:
        self.actual = actual
        self.second_factory = second_factory
        self.calls = 0

    def revalidate(self, session, cancellation=None):
        self.calls += 1
        if self.calls == 1:
            return self.actual.revalidate(session, cancellation)
        return self.second_factory(session)


class BlockingStructure:
    def __init__(self, base: TreeStructureCreationService) -> None:
        self.base = base
        self.started = threading.Event()
        self.release = threading.Event()

    def create_structure(self, tree, owner, *, cancellation=None):
        self.started.set()
        self.release.wait(3.0)
        return self.base.create_structure(tree, owner, cancellation=cancellation)


def _result_for(
    session: TreeExecutionSession,
    directories=(),
    *,
    completed: bool = False,
    cleanup_complete: bool = True,
    blockers=(),
) -> TreeStructureCreationResult:
    tree = session._store.get_tree(session.tree_id)
    auth = tree.authorization
    return TreeStructureCreationResult(
        tree_id=tree.tree_id,
        authorization_id=auth.authorization_id if auth is not None else "",
        manifest_digest=tree.manifest_digest,
        directories=tuple(directories),
        completed=completed,
        cleanup_complete=cleanup_complete,
        blockers=tuple(blockers),
    )


def test_complete_creation_records_root_and_directories(tmp_path: Path) -> None:
    store, reservations, session, root, _revalidation, _structure = _setup(
        tmp_path, with_empty=True
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert result.cleanup_complete is True
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.root_reserved is True
        assert root.is_dir()
        assert not (root / "top.txt").exists()
        assert not (root / "dir" / "file.txt").exists()
        expectation = session.expectation
        assert expectation.root_state is TreeDestinationRootState.PRESENT
        assert expectation.root_identity == TreePhysicalIdentity(*_identity(root))
        assert expectation.root_evidence is not None
        assert expectation.root_evidence.state is TreeEvidenceState.SESSION_VERIFIED
        directory_map = {
            item.relative_path.value: item
            for item in expectation.expected_directories
        }
        assert set(directory_map) == {"tree/dir", "tree/empty"}
        assert directory_map["tree/dir"].role is TreeElementRole.STRUCTURAL_DIRECTORY
        assert directory_map["tree/empty"].role is TreeElementRole.EMPTY_DIRECTORY
        for path, item in directory_map.items():
            assert item.identity == TreePhysicalIdentity(*_identity(root.parent / path))
            assert item.created_by_session is True
            assert item.evidence is not None
            assert item.evidence.state is TreeEvidenceState.SESSION_VERIFIED
        assert session.revalidate().state is TreeRevalidationState.VALID
        assert reservations.owner_covers(str(root), session.owner) is True
    finally:
        session.close()


def test_root_only_empty_tree_becomes_present(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(
        tmp_path, empty_source=True
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert result.directories[0].role is TreeElementRole.EMPTY_DIRECTORY
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
        assert session.expectation.root_identity == TreePhysicalIdentity(*_identity(root))
        assert session.expectation.expected_directories == ()
        assert session.revalidate().state is TreeRevalidationState.VALID
    finally:
        session.close()


@pytest.mark.parametrize(
    ("state", "expected_status"),
    (
        (TreeRevalidationState.STALE, TreeExecutionSessionStatus.PARTIAL),
        (
            TreeRevalidationState.BLOCKED,
            TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
        ),
    ),
)
def test_post_creation_revalidation_failure_stops_session(
    tmp_path: Path, state: TreeRevalidationState,
    expected_status: TreeExecutionSessionStatus,
) -> None:
    store, reservations, session, root, revalidation, _structure = _setup(tmp_path)
    actual = TreeSessionRevalidationService(revalidation)

    def second(session):
        return TreeRevalidationResult(
            tree_id=session.tree_id,
            authorization_id=session.authorization.authorization_id,
            manifest_digest=session.manifest_digest,
            state=state,
            stale_reasons=("simulated stale",)
            if state is TreeRevalidationState.STALE else (),
            blockers=("simulated blocked",)
            if state is TreeRevalidationState.BLOCKED else (),
        )

    session._session_revalidation = SequencedSessionRevalidation(actual, second)
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert session.status is expected_status
        assert session.root_reserved is False
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
        assert root.is_dir()
    finally:
        session.close()


def test_preflight_block_without_effects_preserves_external_root(
    tmp_path: Path,
) -> None:
    store, reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    try:
        assert session.start() is True
        root.mkdir()
        marker = root / "external.txt"
        marker.write_text("external", encoding="utf-8")
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.root_reserved is False
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert marker.read_text(encoding="utf-8") == "external"
    finally:
        session.close()


def test_failure_after_partial_creation_with_verified_cleanup_can_continue(
    tmp_path: Path,
) -> None:
    base = SafeDirectoryCreator()
    creator = FailingCreator(base, fail_at=2)
    structure = TreeStructureCreationService(creator, TargetReservationRegistry())
    _store, _reservations, session, root, _revalidation, _structure = _setup(
        tmp_path, structure=None
    )
    session._structure = structure = TreeStructureCreationService(
        creator, session._reservations
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is False
        assert result.cleanup_complete is True
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert not root.exists()
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
    finally:
        session.close()


def test_incomplete_cleanup_stops_for_reconciliation(tmp_path: Path) -> None:
    base = SafeDirectoryCreator()
    reservation_registry = TargetReservationRegistry()
    structure = TreeStructureCreationService(base, reservation_registry)
    store, _reservations, session, root, _revalidation, _structure = _setup(
        tmp_path, structure=structure
    )
    marker = root / "external.txt"
    creator = ExternalAfterRootCreator(base, marker)
    session._structure = TreeStructureCreationService(
        creator, session._reservations
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is False
        assert result.cleanup_complete is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.root_reserved is False
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert marker.read_text(encoding="utf-8") == "external"
    finally:
        session.close()


def test_identity_unavailable_never_updates_expectation(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    tree = session._store.get_tree(session.tree_id)
    role_map = dict(session._ordered_structure_roles(tree))
    zero_dirs = tuple(
        TreeDirectoryResult(
            relative_path=path,
            role=role,
            state=TreeDirectoryState.CREATED,
            device=0,
            inode=0,
        )
        for path, role in role_map.items()
    )
    session._structure = FakeStructure(
        _result_for(session, zero_dirs, completed=True)
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_contradictory_result_is_not_recorded(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    tree = session._store.get_tree(session.tree_id)
    ordered = session._ordered_structure_roles(tree)
    partial = tuple(
        TreeDirectoryResult(
            relative_path=path,
            role=role,
            state=TreeDirectoryState.CREATED,
            device=1,
            inode=1,
        )
        for path, role in ordered[:-1]
    )
    session._structure = FakeStructure(
        _result_for(session, partial, completed=True)
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_unexpected_creation_exception_stops_for_reconciliation(
    tmp_path: Path,
) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    session._structure = FakeStructure(error=RuntimeError("creation exploded"))
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is False
        assert result.cleanup_complete is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert "creation exploded" in session.last_error
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_external_root_appearing_during_creation_is_not_adopted(
    tmp_path: Path,
) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    session._structure = FakeStructure()
    try:
        assert session.start() is True
        root.mkdir()
        marker = root / "external.txt"
        marker.write_text("external", encoding="utf-8")
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert marker.read_text(encoding="utf-8") == "external"
    finally:
        session.close()


def test_reservation_loss_blocks_creation_without_effects(tmp_path: Path) -> None:
    _store, reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    try:
        assert session.start() is True
        reservations.release(str(root), session.owner)
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.root_reserved is False
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_foreign_owner_conflict_blocks_without_stealing_reservation(
    tmp_path: Path,
) -> None:
    _store, reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    other = reservations.new_owner()
    try:
        assert session.start() is True
        reservations.release(str(root), session.owner)
        assert reservations.reserve_subtree(str(root), other) is True
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert reservations.owner_covers(str(root), other) is True
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        reservations.release(str(root), other)
        session.close()


def test_two_creation_calls_are_serialized_and_only_one_records(
    tmp_path: Path,
) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(
        tmp_path, with_empty=True
    )
    try:
        assert session.start() is True
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: session.create_structure(), range(2)))
        assert sorted(result.completed for result in results) == [False, True]
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
        assert root.is_dir()
    finally:
        session.close()


def test_close_waits_for_creation_and_then_releases_root(tmp_path: Path) -> None:
    _store, reservations, session, root, _revalidation, structure = _setup(tmp_path)
    blocking = BlockingStructure(structure)
    session._structure = blocking
    try:
        assert session.start() is True
        with ThreadPoolExecutor(max_workers=1) as pool:
            creation = pool.submit(session.create_structure)
            assert blocking.started.wait(1.0)
            closer = ThreadPoolExecutor(max_workers=1)
            close_future = closer.submit(session.close)
            time.sleep(0.05)
            assert close_future.done() is False
            blocking.release.set()
            assert creation.result(timeout=3.0).completed is True
            close_future.result(timeout=3.0)
            closer.shutdown(wait=True)
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert reservations.active_paths() == ()
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
    finally:
        blocking.release.set()
        session.close()


def test_unverified_partial_result_does_not_update_expectation(
    tmp_path: Path,
) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    tree = session._store.get_tree(session.tree_id)
    ordered = session._ordered_structure_roles(tree)
    root_path, root_role = ordered[0]
    dirs = (
        TreeDirectoryResult(
            relative_path=root_path,
            role=root_role,
            state=TreeDirectoryState.CREATED,
            device=1,
            inode=2,
        ),
        TreeDirectoryResult(
            relative_path=ordered[1][0],
            role=ordered[1][1],
            state=TreeDirectoryState.NOT_EXECUTED,
        ),
    )
    session._structure = FakeStructure(
        _result_for(session, dirs, completed=False, cleanup_complete=False)
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_creation_does_not_mutate_authorization_or_manifest(tmp_path: Path) -> None:
    store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    tree_before = store.get_tree(session.tree_id)
    auth_before = tree_before.authorization
    manifest_before = tree_before.canonical_manifest()
    try:
        assert session.start() is True
        assert session.create_structure().completed is True
        tree_after = store.get_tree(session.tree_id)
        assert tree_after.authorization == auth_before
        assert tree_after.canonical_manifest() == manifest_before
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
        assert root.is_dir()
    finally:
        session.close()


def test_structure_failure_before_effects_keeps_running(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    tree = session._store.get_tree(session.tree_id)
    not_executed = tuple(
        TreeDirectoryResult(
            relative_path=path,
            role=role,
            state=TreeDirectoryState.NOT_EXECUTED,
            detail="simulated block before effects",
        )
        for path, role in session._ordered_structure_roles(tree)
    )
    session._structure = FakeStructure(
        _result_for(
            session,
            not_executed,
            completed=False,
            cleanup_complete=True,
            blockers=("simulated block before effects",),
        )
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.root_reserved is True
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_preflight_partial_stops_without_effects(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)

    class PartialSessionRevalidation:
        def revalidate(self, session, cancellation=None):
            return TreeRevalidationResult(
                tree_id=session.tree_id,
                authorization_id=session.authorization.authorization_id,
                manifest_digest=session.manifest_digest,
                state=TreeRevalidationState.PARTIAL,
                uncertainties=("simulated partial preflight",),
            )

    session._session_revalidation = PartialSessionRevalidation()
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is False
        assert session.status is TreeExecutionSessionStatus.PARTIAL
        assert session.root_reserved is False
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_nonexistent_complete_result_does_not_update_expectation(
    tmp_path: Path,
) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(tmp_path)
    tree = session._store.get_tree(session.tree_id)
    fake_dirs = tuple(
        TreeDirectoryResult(
            relative_path=path,
            role=role,
            state=TreeDirectoryState.CREATED,
            device=1,
            inode=1,
        )
        for path, role in session._ordered_structure_roles(tree)
    )
    session._structure = FakeStructure(
        _result_for(session, fake_dirs, completed=True)
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
        assert not root.exists()
    finally:
        session.close()


def test_directory_creator_injection_builds_structure_support(tmp_path: Path) -> None:
    _store, _reservations, session, root, _revalidation, _structure = _setup(
        tmp_path, directory_creator=SafeDirectoryCreator()
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
        assert root.is_dir()
    finally:
        session.close()

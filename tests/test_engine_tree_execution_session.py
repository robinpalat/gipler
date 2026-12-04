"""Lifecycle tests for the basic tree execution session."""
from __future__ import annotations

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
from gipler_engine.contracts.dto import CaptureRequest
from gipler_engine.contracts.errors import Blocked, StaleRevision
from gipler_engine.domain.operations.plan import PlanState
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationRootState,
    TreeExecutionSessionStatus,
)
from gipler_engine.domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from gipler_engine.domain.shared.errors import InvalidOperation
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader


def _write(path: Path, text: str = "content") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _setup(tmp_path: Path, *, revalidation=None):
    master = tmp_path / "master"
    reference = tmp_path / "ref"
    master.mkdir()
    reference.mkdir()
    _write(master / "tree" / "file.txt", "tree-file")
    capture = InventoryCaptureService(LocalInventoryReader())
    master_capture = capture.capture(CaptureRequest(
        "master", str(master), "rev-1"
    ))
    reference_capture = capture.capture(CaptureRequest(
        "ref-1", str(reference), "rev-1"
    ))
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
    if revalidation is None:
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
    root = reference / "tree"
    return store, reservations, session, root


def test_session_construction_does_not_reserve_or_create_anything(
    tmp_path: Path,
) -> None:
    store, reservations, session, root = _setup(tmp_path)
    assert session.status is TreeExecutionSessionStatus.CREATED
    assert session.root_reserved is False
    assert reservations.active_paths() == ()
    assert session.tree_id
    assert session.manifest_digest
    assert session.workspace_id == "ws"
    assert session.reference_id == "ref-1"
    assert session.direction.value == "MASTER_TO_REFERENCE"
    assert session.source_root_path.endswith("master")
    assert session.destination_root_path.endswith("ref")
    assert session.expectation.root_state is TreeDestinationRootState.ABSENT
    assert session.expectation.expected_directories == ()
    assert session.expectation.expected_files == ()
    assert session.file_results == ()
    assert not root.exists()


def test_unauthorized_tree_is_rejected(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    tree = store.get_tree(session.tree_id)
    store.replace_tree(replace(tree, state=PlanState.DRAFT, authorization=None))
    with pytest.raises(Blocked):
        TreeExecutionSession.create(
            store=store,
            reservations=reservations,
            authorization=TreeOperationAuthorizationService(store),
            revalidation=TreeRevalidationService(
                store, InventoryCaptureService(LocalInventoryReader())
            ),
            tree_id=session.tree_id,
            expected_digest=session.manifest_digest,
        )


def test_wrong_digest_or_context_is_rejected(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    with pytest.raises(StaleRevision):
        TreeExecutionSession.create(
            store=store,
            reservations=reservations,
            authorization=TreeOperationAuthorizationService(store),
            revalidation=TreeRevalidationService(
                store, InventoryCaptureService(LocalInventoryReader())
            ),
            tree_id=session.tree_id,
            expected_digest="not-the-digest",
        )
    with pytest.raises(StaleRevision):
        TreeExecutionSession.create(
            store=store,
            reservations=reservations,
            authorization=TreeOperationAuthorizationService(store),
            revalidation=TreeRevalidationService(
                store, InventoryCaptureService(LocalInventoryReader())
            ),
            tree_id=session.tree_id,
            expected_workspace_id="other",
        )
    with pytest.raises(StaleRevision):
        TreeExecutionSession.create(
            store=store,
            reservations=reservations,
            authorization=TreeOperationAuthorizationService(store),
            revalidation=TreeRevalidationService(
                store, InventoryCaptureService(LocalInventoryReader())
            ),
            tree_id=session.tree_id,
            expected_reference_id="other",
        )


def test_start_reserves_root_without_physical_effects(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    try:
        assert session.start() is True
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.root_reserved is True
        assert reservations.owner_covers(str(root), session.owner) is True
        assert root.exists() is False
        assert session.expectation.root_state is TreeDestinationRootState.ABSENT
    finally:
        session.close()


def test_concurrent_start_only_acquires_one_lifecycle(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: session.start(), range(2)))
        assert sorted(results) == [False, True]
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert reservations.owner_covers(str(root), session.owner) is True
        assert len(reservations.active_paths()) == 1
    finally:
        session.close()


def test_reservation_failure_leaves_session_created_and_foreign_reservation(
    tmp_path: Path,
) -> None:
    store, reservations, session, root = _setup(tmp_path)
    other = reservations.new_owner()
    assert reservations.reserve_subtree(str(root), other) is True
    try:
        assert session.start() is False
        assert session.status is TreeExecutionSessionStatus.CREATED
        assert session.root_reserved is False
        assert reservations.owner_covers(str(root), other) is True
        session.close()
        assert reservations.owner_covers(str(root), other) is True
    finally:
        reservations.release(str(root), other)


def test_start_rechecks_logical_context_after_creation(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    tree = store.get_tree(session.tree_id)
    store.replace_tree(replace(tree, state=PlanState.STALE))
    try:
        with pytest.raises((Blocked, StaleRevision)):
            session.start()
        assert session.status is TreeExecutionSessionStatus.CREATED
        assert session.root_reserved is False
        assert not root.exists()
    finally:
        session.close()


def test_cancel_then_close_releases_root(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    assert session.start() is True
    assert session.cancel() is TreeExecutionSessionStatus.CANCELLING
    assert session.status is TreeExecutionSessionStatus.CANCELLING
    session.close()
    assert session.status is TreeExecutionSessionStatus.CLOSED
    assert reservations.active_paths() == ()
    assert not root.exists()


def test_close_is_idempotent_and_releases_only_own_root(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    other = reservations.new_owner()
    other_path = tmp_path / "other"
    assert reservations.reserve_subtree(str(other_path), other) is True
    try:
        assert session.start() is True
        session.close()
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert reservations.owner_covers(str(root), session.owner) is False
        assert reservations.owner_covers(str(other_path), other) is True
        session.close()
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert reservations.owner_covers(str(other_path), other) is True
        assert reservations.active_paths() == (
            TargetReservationRegistry.normalize(str(other_path)),
        )
    finally:
        reservations.release(str(other_path), other)


def test_terminal_sessions_cannot_start_again(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    assert session.start() is True
    session.mark_failed("simulated")
    assert session.status is TreeExecutionSessionStatus.FAILED
    assert session.root_reserved is False
    assert session.start() is False
    session.close()
    assert session.status is TreeExecutionSessionStatus.FAILED


def test_invalid_lifecycle_transitions_and_partial_states(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    with pytest.raises(InvalidOperation):
        session.cancel()
    with pytest.raises(InvalidOperation):
        session.mark_partial()

    assert session.start() is True
    session.mark_partial("simulated partial")
    assert session.status is TreeExecutionSessionStatus.PARTIAL
    assert session.root_reserved is False
    session.close()
    assert session.status is TreeExecutionSessionStatus.PARTIAL
    assert not root.exists()


def test_reconciliation_state_releases_root(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    assert session.start() is True
    session.mark_reconciliation_required("simulated discrepancy")
    assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
    assert session.root_reserved is False
    assert not root.exists()


def test_expectation_is_read_only_from_the_caller(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    before = session.expectation.canonical()
    with pytest.raises(AttributeError):
        session.expectation = session.expectation
    assert session.start() is True
    session.close()
    assert session.expectation.canonical() == before
    assert session.expectation.root_state is TreeDestinationRootState.ABSENT


def test_owner_identity_is_session_owned(tmp_path: Path) -> None:
    store, reservations, session, root = _setup(tmp_path)
    assert reservations.is_valid_owner(session.owner) is True
    other = reservations.new_owner()
    assert session.owner is not other
    assert session.start() is True
    assert reservations.owner_covers(str(root), session.owner) is True
    session.close()
    assert session.root_reserved is False


def _fake_result(state: TreeRevalidationState, tree_id: str = "tree") -> TreeRevalidationResult:
    return TreeRevalidationResult(
        tree_id=tree_id,
        authorization_id="auth",
        manifest_digest="digest",
        state=state,
        stale_reasons=("simulated stale",) if state is TreeRevalidationState.STALE else (),
        blockers=("simulated blocked",) if state is TreeRevalidationState.BLOCKED else (),
        uncertainties=("simulated partial",) if state is TreeRevalidationState.PARTIAL else (),
    )


@pytest.mark.parametrize("state", (
    TreeRevalidationState.STALE,
    TreeRevalidationState.BLOCKED,
    TreeRevalidationState.PARTIAL,
))
def test_nonvalid_preflight_blocks_and_releases_own_reservation(
    tmp_path: Path, state: TreeRevalidationState,
) -> None:
    class FakeRevalidation:
        def revalidate(self, tree_id, **kwargs):
            return _fake_result(state, tree_id)

    store, reservations, session, root = _setup(
        tmp_path, revalidation=FakeRevalidation()
    )
    try:
        assert session.start() is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.root_reserved is False
        assert reservations.active_paths() == ()
        assert not root.exists()
        assert session.start() is False
    finally:
        session.close()


def test_unexpected_preflight_exception_fails_closed(tmp_path: Path) -> None:
    class FakeRevalidation:
        def revalidate(self, tree_id, **kwargs):
            raise RuntimeError("capture exploded")

    store, reservations, session, root = _setup(
        tmp_path, revalidation=FakeRevalidation()
    )
    try:
        assert session.start() is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.root_reserved is False
        assert reservations.active_paths() == ()
        assert "capture exploded" in session.last_error
    finally:
        session.close()


def test_destination_present_blocks_preflight_without_adoption(
    tmp_path: Path,
) -> None:
    store, reservations, session, root = _setup(tmp_path)
    root.mkdir()
    marker = root / "external.txt"
    marker.write_text("external", encoding="utf-8")
    try:
        assert session.start() is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.root_reserved is False
        assert reservations.active_paths() == ()
        assert marker.read_text(encoding="utf-8") == "external"
    finally:
        session.close()


def test_reservation_lost_during_preflight_blocks_without_orphan(
    tmp_path: Path,
) -> None:
    store, reservations, session, root = _setup(tmp_path)

    class LosingRevalidation:
        def __init__(self):
            self.owner = None

        def revalidate(self, tree_id, **kwargs):
            assert self.owner is not None
            reservations.release(str(root), self.owner)
            return _fake_result(TreeRevalidationState.VALID, tree_id)

    fake = LosingRevalidation()
    # Re-create with a fake whose owner can be bound after construction.
    fake.owner = session.owner
    # Replace by constructing a new session with the same store using no helper.
    # Instead use the existing session's owner and fake by creating a wrapper
    # session through the public constructor's classmethod with a new owner is
    # not possible without a new validation service; use the public create with
    # the same store and fake.
    from gipler_engine.application.operations.tree_authorization import (
        TreeOperationAuthorizationService,
    )
    session2 = TreeExecutionSession.create(
        store=store,
        reservations=reservations,
        authorization=TreeOperationAuthorizationService(store),
        revalidation=fake,
        tree_id=session.tree_id,
        expected_digest=session.manifest_digest,
        expected_workspace_id="ws",
        expected_reference_id="ref-1",
    )
    fake.owner = session2.owner
    try:
        assert session2.start() is False
        assert session2.status is TreeExecutionSessionStatus.FAILED
        assert session2.root_reserved is False
        assert reservations.active_paths() == ()
    finally:
        session2.close()


def test_context_changed_during_preflight_blocks_and_releases(
    tmp_path: Path,
) -> None:
    store, reservations, session, root = _setup(tmp_path)
    tree = store.get_tree(session.tree_id)

    class InvalidatingRevalidation:
        def revalidate(self, tree_id, **kwargs):
            store.replace_tree(replace(tree, state=PlanState.STALE))
            return _fake_result(TreeRevalidationState.VALID, tree_id)

    from gipler_engine.application.operations.tree_authorization import (
        TreeOperationAuthorizationService,
    )
    session2 = TreeExecutionSession.create(
        store=store,
        reservations=reservations,
        authorization=TreeOperationAuthorizationService(store),
        revalidation=InvalidatingRevalidation(),
        tree_id=session.tree_id,
        expected_digest=session.manifest_digest,
        expected_workspace_id="ws",
        expected_reference_id="ref-1",
    )
    try:
        with pytest.raises((Blocked, StaleRevision)):
            session2.start()
        assert session2.status is TreeExecutionSessionStatus.FAILED
        assert session2.root_reserved is False
        assert reservations.active_paths() == ()
    finally:
        session2.close()


def test_start_and_close_are_serialized(tmp_path: Path) -> None:
    import threading
    import time

    started = threading.Event()
    release = threading.Event()

    class BlockingRevalidation:
        def revalidate(self, tree_id, **kwargs):
            started.set()
            release.wait(2.0)
            return _fake_result(TreeRevalidationState.VALID, tree_id)

    store, reservations, session, root = _setup(
        tmp_path, revalidation=BlockingRevalidation()
    )

    def run_start():
        return session.start()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_start)
        assert started.wait(1.0)
        try:
            # close must wait until preflight releases the lifecycle lock
            result = []
            closer = ThreadPoolExecutor(max_workers=1)
            close_future = closer.submit(session.close)
            time.sleep(0.05)
            assert close_future.done() is False
            release.set()
            assert future.result(timeout=2.0) is True
            close_future.result(timeout=2.0)
            closer.shutdown(wait=True)
            assert session.status is TreeExecutionSessionStatus.CLOSED
            assert reservations.active_paths() == ()
        finally:
            release.set()
            session.close()


def test_start_and_cancel_transition_after_preflight(tmp_path: Path) -> None:
    import threading

    started = threading.Event()
    release = threading.Event()

    class BlockingRevalidation:
        def revalidate(self, tree_id, **kwargs):
            started.set()
            release.wait(2.0)
            return _fake_result(TreeRevalidationState.VALID, tree_id)

    store, reservations, session, root = _setup(
        tmp_path, revalidation=BlockingRevalidation()
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(session.start)
        assert started.wait(1.0)
        release.set()
        assert future.result(timeout=2.0) is True
    try:
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.cancel() is TreeExecutionSessionStatus.CANCELLING
        session.close()
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert reservations.active_paths() == ()
    finally:
        session.close()


def test_cancel_waits_until_preflight_finishes(tmp_path: Path) -> None:
    import threading
    import time

    started = threading.Event()
    release = threading.Event()

    class BlockingRevalidation:
        def revalidate(self, tree_id, **kwargs):
            started.set()
            release.wait(2.0)
            return _fake_result(TreeRevalidationState.VALID, tree_id)

    store, reservations, session, root = _setup(
        tmp_path, revalidation=BlockingRevalidation()
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(session.start)
            assert started.wait(1.0)
            cancelled = []
            cancel_pool = ThreadPoolExecutor(max_workers=1)
            cancel_future = cancel_pool.submit(session.cancel)
            time.sleep(0.05)
            assert cancel_future.done() is False
            release.set()
            assert future.result(timeout=2.0) is True
            assert cancel_future.result(timeout=2.0) is TreeExecutionSessionStatus.CANCELLING
            cancel_pool.shutdown(wait=True)
        assert session.status is TreeExecutionSessionStatus.CANCELLING
        session.close()
        assert reservations.active_paths() == ()
    finally:
        release.set()
        session.close()

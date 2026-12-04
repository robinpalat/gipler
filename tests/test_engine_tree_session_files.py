"""Sequential tree file publication tests for TreeExecutionSession."""
from __future__ import annotations

import os
import threading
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
from gipler_engine.application.operations.tree_execution_session import (
    TreeExecutionSession,
)
from gipler_engine.application.operations.tree_file_bridge import (
    TreeFileExecutionBridge,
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
from gipler_engine.contracts.dto import CaptureRequest, PublishResultDTO
from gipler_engine.domain.operations.execution import (
    OperationExecutionResult,
    OperationExecutionState,
)
from gipler_engine.domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationRootState,
    TreeEvidenceState,
    TreeExecutionSessionStatus,
)
from gipler_engine.infrastructure.filesystem.hasher import LocalContentHasher
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader
from gipler_engine.infrastructure.publishing.directory_creator import SafeDirectoryCreator
from gipler_engine.infrastructure.publishing.safe_publisher import LocalSafePublisher

from .test_engine_operations_execution import FakeEvidence


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _setup(
    tmp_path: Path,
    files: dict[str, str] | None = None,
    *,
    publisher=None,
    start: bool = True,
    create_structure: bool = True,
    file_bridge=None,
    session_revalidation=None,
    empty_dir: bool = False,
    blocked_symlink: bool = False,
):
    if files is None:
        files = {
            "tree/a.txt": "A",
            "tree/c.txt": "C",
            "tree/dir/b.txt": "B",
        }
    master = tmp_path / "master"
    reference = tmp_path / "ref"
    master.mkdir()
    reference.mkdir()
    if files:
        for relative, content in files.items():
            _write(master / relative, content)
    else:
        (master / "tree").mkdir(parents=True)
    if empty_dir:
        (master / "tree" / "empty").mkdir(parents=True, exist_ok=True)
    if blocked_symlink:
        target = tmp_path / "blocked-target.txt"
        target.write_text("blocked", encoding="utf-8")
        os.symlink(target, master / "tree" / "blocked-link")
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
    evidence = FakeEvidence()
    executor = FileOperationExecutor(
        publisher or LocalSafePublisher(),
        evidence,
        OperationRevalidationService(hasher=LocalContentHasher()),
        SafeDirectoryCreator(),
        reservations,
    )
    bridge = file_bridge or TreeFileExecutionBridge(store, executor, revalidation)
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
        file_bridge=bridge,
        session_revalidation=session_revalidation,
    )
    root = reference / "tree"
    if start:
        assert session.start() is True
    if start and create_structure:
        assert session.create_structure().completed is True
    return (
        session, root, plan, store, reservations, revalidation, bridge,
        executor, evidence, master, reference,
    )


class Token:
    def __init__(self, cancelled: bool = False) -> None:
        self.cancelled = cancelled


class HookedPublisher:
    def __init__(
        self,
        base=None,
        *,
        fail_name: str = "",
        mutate_name: str = "",
        cancel_name: str = "",
        release_name: str = "",
        token: Token | None = None,
        reservations=None,
        owner=None,
        root: Path | None = None,
    ) -> None:
        self.base = base or LocalSafePublisher()
        self.fail_name = fail_name
        self.mutate_name = mutate_name
        self.cancel_name = cancel_name
        self.release_name = release_name
        self.token = token
        self.reservations = reservations
        self.owner = owner
        self.root = root
        self.calls: list[str] = []

    def cleanup_artifact(self, destination_path, artifact_name,
                         expected_identity=None, expected_hash=""):
        return self.base.cleanup_artifact(
            destination_path, artifact_name,
            expected_identity=expected_identity,
            expected_hash=expected_hash,
        )

    def publish(self, request):
        name = os.path.basename(request.destination_path)
        self.calls.append(name)
        if self.fail_name and name == self.fail_name:
            return PublishResultDTO(
                "FAILED_PREPARATION", detail="simulated publication failure"
            )
        result = self.base.publish(request)
        if self.mutate_name and name == self.mutate_name:
            Path(request.destination_path).write_text("tampered", encoding="utf-8")
        if self.cancel_name and name == self.cancel_name and self.token is not None:
            self.token.cancelled = True
        if (
            self.release_name
            and name == self.release_name
            and self.reservations is not None
            and self.owner is not None
            and self.root is not None
        ):
            self.reservations.release(str(self.root), self.owner)
        return result


class FakeBridge:
    def __init__(self, result) -> None:
        self.result = result

    def execute_for_session(self, session, operation_id, cancellation=None):
        if isinstance(self.result, Exception):
            raise self.result
        return replace(self.result, operation_id=operation_id)


def _fake_file_result(
    session: TreeExecutionSession,
    *,
    state: OperationExecutionState = OperationExecutionState.PARTIAL,
    published: bool = False,
) -> OperationExecutionResult:
    tree = session._store.get_tree(session.tree_id)
    operation = tree.file_operations[0]
    return OperationExecutionResult(
        operation_id=operation.operation_id,
        operation_kind=operation.kind.value,
        relative_path=operation.relative_path.value,
        state=state,
        published=published,
    )


def test_single_authorized_file_is_published_and_recorded(tmp_path: Path) -> None:
    session, root, plan, store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        operation = plan.file_operations[0]
        result = session.execute_files()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert result.published_files == ("tree/a.txt",)
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert (root / "a.txt").read_text(encoding="utf-8") == "A"
        expected = session.expectation.expected_files
        assert len(expected) == 1
        assert expected[0].relative_path.value == "tree/a.txt"
        assert expected[0].sha256 == operation.precondition.source_hash
        assert expected[0].operation_id == operation.operation_id
        assert expected[0].evidence is not None
        assert expected[0].evidence.state is TreeEvidenceState.SESSION_VERIFIED
        stat = (root / "a.txt").stat()
        assert expected[0].identity is not None
        assert (expected[0].identity.device, expected[0].identity.inode) == (
            stat.st_dev, stat.st_ino
        )
        assert session.file_results == (session.file_results[0],)
        assert session.revalidate().state is TreeRevalidationState.VALID
        assert reservations.owner_covers(str(root), session.owner) is True
    finally:
        session.close()


def test_multiple_files_are_executed_deterministically(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, bridge, _executor, _ev, _m, _r = _setup(
        tmp_path
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert result.published_files == (
            "tree/a.txt", "tree/c.txt", "tree/dir/b.txt",
        )
        assert [item.relative_path for item in session.file_results] == [
            "tree/a.txt", "tree/c.txt", "tree/dir/b.txt",
        ]
        assert [
            item.relative_path.value
            for item in session.expectation.expected_files
        ] == ["tree/a.txt", "tree/c.txt", "tree/dir/b.txt"]
        assert (root / "dir" / "b.txt").read_text(encoding="utf-8") == "B"
        assert session.status is TreeExecutionSessionStatus.RUNNING
    finally:
        session.close()


def test_unauthorized_file_is_not_published(tmp_path: Path) -> None:
    session, root, plan, store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        tree = store.get_tree(plan.tree_id)
        reduced = replace(
            tree.authorization,
            authorized_file_operation_ids=(),
            authorized_element_paths=(),
        )
        store.replace_tree(replace(tree, authorization=reduced))
        result = session.execute_files()
        assert result.state in {
            OperationExecutionState.BLOCKED,
            OperationExecutionState.STALE,
        }
        assert not (root / "a.txt").exists()
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_wrong_destination_hash_after_publication_requires_reconciliation(
    tmp_path: Path,
) -> None:
    publisher = HookedPublisher(mutate_name="a.txt")
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}, publisher=publisher
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert session.file_results[0].published is True
        assert (root / "a.txt").read_text(encoding="utf-8") == "tampered"
    finally:
        session.close()


def test_destination_appearing_before_publication_is_blocked(tmp_path: Path) -> None:
    session, root, plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        (root / "a.txt").write_text("external", encoding="utf-8")
        result = session.execute_files()
        assert result.state is OperationExecutionState.BLOCKED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert (root / "a.txt").read_text(encoding="utf-8") == "external"
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_symlink_destination_is_rejected_before_execution(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.write_text("outside", encoding="utf-8")
    session, root, plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        os.symlink(outside, root / "a.txt")
        result = session.execute_files()
        assert result.state is OperationExecutionState.BLOCKED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert outside.read_text(encoding="utf-8") == "outside"
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_failure_without_effects_stops_sequence_and_keeps_earlier_publications(
    tmp_path: Path,
) -> None:
    publisher = HookedPublisher(fail_name="c.txt")
    session, root, plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, publisher=publisher
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.PARTIAL
        assert session.status is TreeExecutionSessionStatus.PARTIAL
        assert [item.relative_path for item in session.file_results] == [
            "tree/a.txt", "tree/c.txt",
        ]
        assert [
            item.relative_path.value
            for item in session.expectation.expected_files
        ] == ["tree/a.txt"]
        assert (root / "a.txt").is_file()
        assert not (root / "c.txt").exists()
        assert not (root / "dir" / "b.txt").exists()
        assert publisher.calls == ["a.txt", "c.txt"]
    finally:
        session.close()


def test_first_failure_without_effects_is_failed(tmp_path: Path) -> None:
    publisher = HookedPublisher(fail_name="a.txt")
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, publisher=publisher
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.FAILED
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert not (root / "a.txt").exists()
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_ambiguous_published_result_requires_reconciliation(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    fake = FakeBridge(
        _fake_file_result(
            session,
            state=OperationExecutionState.RECONCILIATION_REQUIRED,
            published=True,
        )
    )
    session._file_bridge = fake
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert not (root / "a.txt").exists()
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_complete_result_without_physical_file_requires_reconciliation(
    tmp_path: Path,
) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    fake = FakeBridge(
        _fake_file_result(
            session,
            state=OperationExecutionState.SUCCEEDED,
            published=True,
        )
    )
    session._file_bridge = fake
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_cancellation_before_any_publication_preserves_cancellation_state(
    tmp_path: Path,
) -> None:
    token = Token(cancelled=True)
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        result = session.execute_files(token)
        assert result.state is OperationExecutionState.CANCELLED
        assert session.status is TreeExecutionSessionStatus.CANCELLING
        assert session.root_reserved is True
        assert not (root / "a.txt").exists()
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_cancellation_after_publication_preserves_verified_effects(
    tmp_path: Path,
) -> None:
    token = Token()
    publisher = HookedPublisher(cancel_name="a.txt", token=token)
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, publisher=publisher
    )
    try:
        result = session.execute_files(token)
        assert result.state is OperationExecutionState.PARTIAL
        assert result.cancelled is False
        assert session.status is TreeExecutionSessionStatus.PARTIAL
        assert session.expectation.expected_files[0].relative_path.value == "tree/a.txt"
        assert (root / "a.txt").is_file()
        assert not (root / "c.txt").exists()
    finally:
        session.close()


def test_reservation_loss_stops_without_recording_untrusted_file(
    tmp_path: Path,
) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        reservations.release(str(root), session.owner)
        result = session.execute_files()
        assert result.state is OperationExecutionState.FAILED
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert not (root / "a.txt").exists()
        assert session.expectation.expected_files == ()
    finally:
        session.close()


def test_foreign_owner_conflict_stops_without_stealing_reservation(
    tmp_path: Path,
) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    other = reservations.new_owner()
    try:
        reservations.release(str(root), session.owner)
        assert reservations.reserve_subtree(str(root), other) is True
        result = session.execute_files()
        assert result.state is OperationExecutionState.FAILED
        assert reservations.owner_covers(str(root), other) is True
        assert not (root / "a.txt").exists()
    finally:
        reservations.release(str(root), other)
        session.close()


def test_reservation_loss_after_publication_requires_reconciliation(
    tmp_path: Path,
) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    publisher = HookedPublisher(
        release_name="a.txt",
        reservations=reservations,
        owner=session.owner,
        root=root,
    )
    executor = FileOperationExecutor(
        publisher,
        FakeEvidence(),
        OperationRevalidationService(hasher=LocalContentHasher()),
        SafeDirectoryCreator(),
        reservations,
    )
    session._file_bridge = TreeFileExecutionBridge(
        _store, executor, _reval
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert (root / "a.txt").is_file()
    finally:
        session.close()


def test_unexpected_bridge_exception_requires_reconciliation(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    session._file_bridge = FakeBridge(RuntimeError("bridge exploded"))
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert "bridge exploded" in session.last_error
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_execution_requires_running_session(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}, start=False
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.FAILED
        assert session.status is TreeExecutionSessionStatus.CREATED
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_execution_requires_recorded_structure(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}, create_structure=False
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.BLOCKED
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_authorization_or_digest_change_prevents_execution(tmp_path: Path) -> None:
    session, root, plan, store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        tree = store.get_tree(plan.tree_id)
        changed = replace(tree, manifest_digest="f" * 64)
        store.replace_tree(changed)
        result = session.execute_files()
        assert result.state is OperationExecutionState.FAILED
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_execution_does_not_mutate_authorization_or_manifest(tmp_path: Path) -> None:
    session, root, plan, store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    before = store.get_tree(plan.tree_id)
    try:
        result = session.execute_files()
        after = store.get_tree(plan.tree_id)
        assert result.state is OperationExecutionState.SUCCEEDED
        assert after.authorization == before.authorization
        assert after.canonical_manifest() == before.canonical_manifest()
        assert (root / "a.txt").is_file()
    finally:
        session.close()


def test_second_sequence_call_does_not_republish(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        first = session.execute_files()
        second = session.execute_files()
        assert first.state is OperationExecutionState.SUCCEEDED
        assert second.state is OperationExecutionState.SUCCEEDED
        assert len(session.file_results) == 1
        assert (root / "a.txt").is_file()
    finally:
        session.close()


class CountingSessionRevalidation:
    def __init__(self, actual) -> None:
        self.actual = actual
        self.calls = 0
        self.states: list[TreeRevalidationState] = []

    def revalidate(self, session, cancellation=None):
        self.calls += 1
        result = self.actual.revalidate(session, cancellation)
        self.states.append(result.state)
        return result


def test_revalidation_runs_after_each_publication(tmp_path: Path) -> None:
    session, _root, _plan, _store, _res, revalidation, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path
    )
    counter = CountingSessionRevalidation(
        TreeSessionRevalidationService(revalidation)
    )
    session._session_revalidation = counter
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert counter.calls == 4
        assert counter.states == [TreeRevalidationState.VALID] * 4
    finally:
        session.close()


def test_uncertain_file_result_requires_reconciliation(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    fake = FakeBridge(
        _fake_file_result(
            session,
            state=OperationExecutionState.PARTIAL,
            published=False,
        )
    )
    session._file_bridge = fake
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_file_result_must_match_the_authorized_operation(tmp_path: Path) -> None:
    session, root, _plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    fake = FakeBridge(
        replace(
            _fake_file_result(
                session,
                state=OperationExecutionState.SUCCEEDED,
                published=True,
            ),
            relative_path="tree/not-authorized.txt",
        )
    )
    session._file_bridge = fake
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_failed_result_with_leftover_destination_requires_reconciliation(
    tmp_path: Path,
) -> None:
    session, root, plan, _store, _res, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )

    class LeftoverBridge:
        def execute_for_session(self, session, operation_id, cancellation=None):
            operation = plan.file_operations[0]
            Path(session._destination_path(operation.relative_path.value)).write_text(
                "partial", encoding="utf-8"
            )
            return _fake_file_result(
                session,
                state=OperationExecutionState.FAILED,
                published=False,
            )

    session._file_bridge = LeftoverBridge()
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.expectation.expected_files == ()
        assert (root / "a.txt").read_text(encoding="utf-8") == "partial"
    finally:
        session.close()


class SecondCallRevalidation:
    def __init__(self, actual, state: TreeRevalidationState) -> None:
        self.actual = actual
        self.state = state
        self.calls = 0

    def revalidate(self, session, cancellation=None):
        self.calls += 1
        if self.calls == 1:
            return self.actual.revalidate(session, cancellation)
        return TreeRevalidationResult(
            tree_id=session.tree_id,
            authorization_id=session.authorization.authorization_id,
            manifest_digest=session.manifest_digest,
            state=self.state,
            stale_reasons=("simulated stale",)
            if self.state is TreeRevalidationState.STALE else (),
            blockers=("simulated blocked",)
            if self.state is TreeRevalidationState.BLOCKED else (),
        )


@pytest.mark.parametrize(
    "state",
    (TreeRevalidationState.STALE, TreeRevalidationState.BLOCKED),
)
def test_post_publication_revalidation_failure_requires_reconciliation(
    tmp_path: Path, state: TreeRevalidationState,
) -> None:
    session, root, _plan, _store, _res, revalidation, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    session._session_revalidation = SecondCallRevalidation(
        TreeSessionRevalidationService(revalidation), state
    )
    try:
        result = session.execute_files()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert [
            item.relative_path.value
            for item in session.expectation.expected_files
        ] == ["tree/a.txt"]
        assert (root / "a.txt").is_file()
    finally:
        session.close()

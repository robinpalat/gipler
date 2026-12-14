"""Final tree verification and controlled session closure tests."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.operations.execution import OperationExecutionState
from gipler_engine.domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationRootState,
    TreeExecutionSessionStatus,
    TreeUncertainEffect,
)
from gipler_engine.domain.shared.paths import RelativePath

from .test_engine_tree_session_files import Token, _setup


def _execute_success(session) -> None:
    result = session.execute_files()
    assert result.state is OperationExecutionState.SUCCEEDED


class FixedSessionRevalidation:
    def __init__(self, state: TreeRevalidationState) -> None:
        self.state = state

    def revalidate(self, session, cancellation=None):
        return TreeRevalidationResult(
            tree_id=session.tree_id,
            authorization_id=session.authorization.authorization_id,
            manifest_digest=session.manifest_digest,
            state=self.state,
            stale_reasons=("simulated stale",)
            if self.state is TreeRevalidationState.STALE else (),
            blockers=("simulated blocked",)
            if self.state is TreeRevalidationState.BLOCKED else (),
            uncertainties=("simulated partial",)
            if self.state is TreeRevalidationState.PARTIAL else (),
        )


def test_complete_tree_is_finally_verified_and_closed(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, empty_dir=True
    )
    try:
        _execute_success(session)
        result = session.finalize()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert result.verification_satisfied is True
        assert result.reconciliation_required is False
        assert result.partial_manifest is False
        assert result.published_files == (
            "tree/a.txt", "tree/c.txt", "tree/dir/b.txt",
        )
        assert set(result.created_directories) == {
            "tree", "tree/dir", "tree/empty",
        }
        assert result.not_executed_elements == ()
        assert result.failed_elements == ()
        assert result.blocked_elements == ()
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert session.root_reserved is False
        assert reservations.active_paths() == ()
        assert session.final_result is result
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
    finally:
        session.close()


def test_empty_tree_is_finally_verified_and_closed(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, files={}, empty_dir=True
    )
    try:
        _execute_success(session)
        result = session.finalize()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert result.published_files == ()
        assert set(result.created_directories) == {"tree", "tree/empty"}
        assert result.not_executed_elements == ()
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert reservations.active_paths() == ()
    finally:
        session.close()


def test_partial_manifest_outside_authorization_does_not_block_success(
    tmp_path: Path,
) -> None:
    session, root, _plan, store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, blocked_symlink=True
    )
    try:
        _execute_success(session)
        tree = store.get_tree(session.tree_id)
        assert tree.blocked_count > 0
        result = session.finalize()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert result.partial_manifest is True
        assert result.blocked_elements
        assert result.published_files == (
            "tree/a.txt", "tree/c.txt", "tree/dir/b.txt",
        )
        assert session.status is TreeExecutionSessionStatus.CLOSED
    finally:
        session.close()


def test_authorized_file_pending_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path
    )
    try:
        result = session.finalize()
        assert result.state is OperationExecutionState.PARTIAL
        assert result.verification_satisfied is False
        assert result.not_executed_elements
        assert session.status is TreeExecutionSessionStatus.PARTIAL
        assert session.final_result is result
        assert session.root_reserved is False
        assert not (root / "a.txt").exists()
    finally:
        session.close()


def test_authorized_directory_pending_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, empty_dir=True
    )
    try:
        _execute_success(session)
        session._directory_results = tuple(
            item for item in session._directory_results
            if item.relative_path != "tree/empty"
        )
        result = session.finalize()
        assert result.state is not OperationExecutionState.SUCCEEDED
        assert result.verification_satisfied is False
        assert any(
            "directory has no result" in reason
            for reason in result.reasons
        )
        assert session.status is TreeExecutionSessionStatus.PARTIAL
        assert session.root_reserved is False
    finally:
        session.close()


def test_contradictory_expectation_cannot_succeed(tmp_path: Path) -> None:
    session, _root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        first = session.expectation.expected_files[0]
        bad = replace(first, sha256="0" * 64)
        session._expectation = replace(
            session.expectation, expected_files=(bad,)
        )
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.final_result is result
    finally:
        session.close()


def test_uncertain_effect_cannot_succeed(tmp_path: Path) -> None:
    session, _root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        session._expectation = replace(
            session.expectation,
            uncertain_effects=(
                TreeUncertainEffect(
                    RelativePath("tree/unknown.txt"),
                    EntryKind.FILE,
                    "uncertain publication",
                ),
            ),
        )
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert result.verification_satisfied is False
        assert any("uncertain" in item.lower() for item in result.reasons)
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
    finally:
        session.close()


def test_unexpected_physical_entry_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        (root / "extra.txt").write_text("external", encoding="utf-8")
        result = session.finalize()
        assert result.state is OperationExecutionState.BLOCKED
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert (root / "extra.txt").read_text(encoding="utf-8") == "external"
    finally:
        session.close()


def test_modified_file_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        (root / "a.txt").write_text("tampered", encoding="utf-8")
        result = session.finalize()
        assert result.state is OperationExecutionState.STALE
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.FAILED
        assert session.final_result is result
    finally:
        session.close()


def test_removed_directory_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, empty_dir=True
    )
    try:
        _execute_success(session)
        (root / "empty").rmdir()
        result = session.finalize()
        assert result.state is not OperationExecutionState.SUCCEEDED
        assert result.verification_satisfied is False
        assert session.status in {
            TreeExecutionSessionStatus.FAILED,
            TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
        }
    finally:
        session.close()


def test_changed_directory_identity_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, empty_dir=True
    )
    try:
        _execute_success(session)
        (root / "empty").rmdir()
        (root / "empty").mkdir()
        result = session.finalize()
        assert result.state is OperationExecutionState.BLOCKED
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
    finally:
        session.close()


@pytest.mark.parametrize(
    ("state", "expected_result", "expected_status"),
    (
        (
            TreeRevalidationState.PARTIAL,
            OperationExecutionState.PARTIAL,
            TreeExecutionSessionStatus.PARTIAL,
        ),
        (
            TreeRevalidationState.STALE,
            OperationExecutionState.STALE,
            TreeExecutionSessionStatus.FAILED,
        ),
        (
            TreeRevalidationState.BLOCKED,
            OperationExecutionState.BLOCKED,
            TreeExecutionSessionStatus.RECONCILIATION_REQUIRED,
        ),
    ),
)
def test_nonvalid_final_revalidation_cannot_succeed(
    tmp_path: Path,
    state: TreeRevalidationState,
    expected_result: OperationExecutionState,
    expected_status: TreeExecutionSessionStatus,
) -> None:
    session, _root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        session._session_revalidation = FixedSessionRevalidation(state)
        result = session.finalize()
        assert result.state is expected_result
        assert result.verification_satisfied is False
        assert session.status is expected_status
        assert session.final_result is result
    finally:
        session.close()


def test_lost_reservation_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        reservations.release(str(root), session.owner)
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.root_reserved is False
    finally:
        session.close()


def test_foreign_owner_conflict_cannot_succeed(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    other = reservations.new_owner()
    try:
        _execute_success(session)
        reservations.release(str(root), session.owner)
        assert reservations.reserve_subtree(str(root), other) is True
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert reservations.owner_covers(str(root), other) is True
    finally:
        reservations.release(str(root), other)
        session.close()


def test_final_result_is_preserved_after_idempotent_close(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        result = session.finalize()
        assert result.state is OperationExecutionState.SUCCEEDED
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert session.final_result is result
        session.close()
        session.close()
        again = session.finalize()
        assert again is result
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert session.final_result is result
        assert reservations.active_paths() == ()
        assert (root / "a.txt").read_text(encoding="utf-8") == "A"
    finally:
        session.close()


def test_no_new_operations_after_successful_close(tmp_path: Path) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        assert session.finalize().state is OperationExecutionState.SUCCEEDED
        after = session.execute_files()
        assert after.state is not OperationExecutionState.SUCCEEDED
        assert not (root / "c.txt").exists()
        structure = session.create_structure()
        assert structure.completed is False
    finally:
        session.close()


def test_release_failure_prevents_successful_close(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    original_release = reservations.release
    try:
        _execute_success(session)

        def failing_release(path, owner=None):
            return False

        reservations.release = failing_release
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert result.verification_satisfied is False
        assert any(
            "release could not be confirmed" in item.lower()
            for item in result.uncertainties
        )
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert session.final_result is result
        assert session.root_reserved is True
    finally:
        reservations.release = original_release
        session.close()


def test_unexpected_final_revalidation_exception_cannot_succeed(
    tmp_path: Path,
) -> None:
    session, _root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )

    class RaisingRevalidation:
        def revalidate(self, session, cancellation=None):
            raise RuntimeError("final capture exploded")

    try:
        _execute_success(session)
        session._session_revalidation = RaisingRevalidation()
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
        assert "final capture exploded" in session.last_error
        assert session.final_result is result
    finally:
        session.close()


def test_cancellation_before_final_verification_cannot_succeed(
    tmp_path: Path,
) -> None:
    session, root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        result = session.finalize(Token(cancelled=True))
        assert result.state is not OperationExecutionState.SUCCEEDED
        assert result.cancellation_requested is True
        assert session.status is TreeExecutionSessionStatus.PARTIAL
        assert session.root_reserved is False
        assert (root / "a.txt").is_file()
    finally:
        session.close()


def test_duplicate_file_results_cannot_succeed(tmp_path: Path) -> None:
    session, _root, _plan, _store, _reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        session._file_results.append(session._file_results[0])
        result = session.finalize()
        assert result.state is OperationExecutionState.RECONCILIATION_REQUIRED
        assert result.verification_satisfied is False
        assert any("duplicate" in item.lower() for item in result.reasons)
        assert session.status is TreeExecutionSessionStatus.RECONCILIATION_REQUIRED
    finally:
        session.close()


def test_cancelled_session_can_be_finalized_without_success(tmp_path: Path) -> None:
    session, root, _plan, _store, reservations, _reval, _bridge, _executor, _ev, _m, _r = _setup(
        tmp_path, {"tree/a.txt": "A"}
    )
    try:
        _execute_success(session)
        assert session.cancel() is TreeExecutionSessionStatus.CANCELLING
        result = session.finalize()
        assert result.state is OperationExecutionState.PARTIAL
        assert result.cancellation_requested is True
        assert result.verification_satisfied is False
        assert session.status is TreeExecutionSessionStatus.CLOSED
        assert session.root_reserved is False
        assert reservations.active_paths() == ()
        assert session.final_result is result
    finally:
        session.close()

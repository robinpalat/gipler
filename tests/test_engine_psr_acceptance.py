"""Application-level tests for explicit Reference Snapshot acceptance."""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    CreateWorkspace,
    OpenWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    RestoreReference,
    RetireReference,
    UpdateReference,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import (
    Conflict,
    NotFound,
    OperationCancelled,
    StaleRevision,
    ValidationError,
)
from gipler_engine.contracts.queries import ReferenceSnapshotQuery
from gipler_engine.contracts.results import SnapshotState
from gipler_engine.domain.analysis.captures import (
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.application.psr.mapping import snapshot_manifest_digest


def _container(tmp_path: Path, workspace_id: str = ""):
    return build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        workspace_id,
        str(tmp_path / "psr.sqlite"),
    )


def _workspace(container, master: Path, reference: Path):
    view = container.facade.create_workspace(CreateWorkspace(
        "Workspace",
        str(master),
        ReferenceDraft("Reference", str(reference)),
    ))
    return view, view.references[0].reference_id


def _accept(container, workspace_id: str, reference_id: str,
            expected_revision: str = ""):
    return container.facade.accept_reference_snapshot(
        AcceptReferenceSnapshot(workspace_id, reference_id, expected_revision)
    )


def _state(container, workspace_id: str, reference_id: str):
    return container.facade.get_reference_snapshot_state(
        ReferenceSnapshotQuery(workspace_id, reference_id)
    )


def _with_capture_result(capture: InventoryCapture, **changes) -> InventoryCapture:
    return InventoryCapture(
        capture.root_id,
        capture.revision_id,
        replace(capture.result, **changes),
        capture.entries,
    )


def _files(tmp_path: Path):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (reference / "a.txt").write_text("alpha", encoding="utf-8")
    return master, reference


def test_initial_acceptance_and_public_state(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        before = _state(container, view.workspace_id, reference_id)
        assert before.state is SnapshotState.NO_ACCEPTED_PSR
        assert container.facade.get_reference_snapshot(
            ReferenceSnapshotQuery(view.workspace_id, reference_id)
        ) is None

        result = _accept(container, view.workspace_id, reference_id)

        assert result.accepted is True
        assert result.idempotent is False
        assert result.snapshot.reference_id == reference_id
        assert result.snapshot.sequence == 1
        assert result.snapshot.entries[0].relative_path == "a.txt"
        after = _state(container, view.workspace_id, reference_id)
        assert after.state is SnapshotState.ACCEPTED
        assert after.active == result.snapshot
        assert after.previous is None
        assert container.facade.get_reference_snapshot(
            ReferenceSnapshotQuery(view.workspace_id, reference_id)
        ) == result.snapshot
        assert container.facade.get_previous_reference_snapshot(
            ReferenceSnapshotQuery(view.workspace_id, reference_id)
        ) is None
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_acceptance_persists_directories_and_symlinks(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    (reference / "folder").mkdir()
    (reference / "folder" / "nested.txt").write_text("nested", encoding="utf-8")
    (reference / "link").symlink_to("a.txt")
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        result = _accept(container, view.workspace_id, reference_id)
        entries = {entry.relative_path: entry for entry in result.snapshot.entries}
        assert entries["folder"].kind == "DIRECTORY"
        assert entries["folder/nested.txt"].kind == "FILE"
        assert entries["link"].kind == "SYMLINK"
        assert entries["link"].link_target == "a.txt"
        assert entries["a.txt"].content_hash
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replacement_retains_previous_snapshot(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        first = _accept(container, view.workspace_id, reference_id)
        (reference / "a.txt").write_text("beta", encoding="utf-8")

        second = _accept(container, view.workspace_id, reference_id)

        assert second.accepted is True
        assert second.snapshot.sequence == 2
        state = _state(container, view.workspace_id, reference_id)
        assert state.active == second.snapshot
        assert state.previous == first.snapshot
        assert state.active.previous_snapshot_id == first.snapshot.snapshot_id
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_idempotent_acceptance_survives_reopen(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    view, reference_id = _workspace(container, master, reference)
    first = _accept(container, view.workspace_id, reference_id)
    container.shutdown(timeout_seconds=1.0)

    reopened = _container(tmp_path)
    try:
        again = _accept(reopened, view.workspace_id, reference_id)
        assert again.accepted is False
        assert again.idempotent is True
        assert again.snapshot.snapshot_id == first.snapshot.snapshot_id
        state = _state(reopened, view.workspace_id, reference_id)
        assert state.active == first.snapshot
        assert state.previous is None
    finally:
        reopened.shutdown(timeout_seconds=1.0)


def test_permission_only_change_does_not_create_or_rotate_snapshot(
    tmp_path: Path,
) -> None:
    master, reference = _files(tmp_path)
    os.chmod(reference / "a.txt", 0o644)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        first = _accept(container, view.workspace_id, reference_id)
        os.chmod(reference / "a.txt", 0o600)

        second = _accept(container, view.workspace_id, reference_id)

        assert second.accepted is False
        assert second.idempotent is True
        assert second.snapshot.snapshot_id == first.snapshot.snapshot_id
        assert second.snapshot.entries[0].mode == 0o644
        state = _state(container, view.workspace_id, reference_id)
        assert state.active == first.snapshot
        assert state.previous is None
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_mtime_only_change_does_not_create_or_rotate_snapshot(
    tmp_path: Path,
) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        first = _accept(container, view.workspace_id, reference_id)
        os.utime(reference / "a.txt", (1_700_000_000, 1_700_000_000))

        second = _accept(container, view.workspace_id, reference_id)

        assert second.accepted is False
        assert second.idempotent is True
        assert second.snapshot.snapshot_id == first.snapshot.snapshot_id
        state = _state(container, view.workspace_id, reference_id)
        assert state.active == first.snapshot
        assert state.previous is None
    finally:
        container.shutdown(timeout_seconds=1.0)


class _Cancellation:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelled("cancelled by test")


def test_cancellation_before_capture_persists_nothing(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        cancellation = _Cancellation()
        cancellation.cancel()
        with pytest.raises(OperationCancelled):
            container.psr_acceptance.accept(
                AcceptReferenceSnapshot(view.workspace_id, reference_id),
                cancellation=cancellation,
            )
        assert _state(container, view.workspace_id, reference_id).state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_after_capture_prevents_commit(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        cancellation = _Cancellation()
        original = container.inventory_capture.capture

        def capture_then_cancel(request):
            capture = original(request)
            cancellation.cancel()
            return capture

        with patch.object(
            container.inventory_capture,
            "capture",
            side_effect=capture_then_cancel,
        ):
            with pytest.raises(OperationCancelled):
                container.psr_acceptance.accept(
                    AcceptReferenceSnapshot(view.workspace_id, reference_id),
                    cancellation=cancellation,
                )
        assert _state(container, view.workspace_id, reference_id).state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cancellation_at_commit_start_does_not_interrupt_commit(
    tmp_path: Path,
) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        cancellation = _Cancellation()

        result = container.psr_acceptance.accept(
            AcceptReferenceSnapshot(view.workspace_id, reference_id),
            cancellation=cancellation,
            on_commit_started=cancellation.cancel,
        )

        assert result.accepted is True
        assert _state(container, view.workspace_id, reference_id).state is (
            SnapshotState.ACCEPTED
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_workspace_and_reference_must_exist(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        with pytest.raises(NotFound):
            _accept(container, "missing-workspace", "missing-reference")
        view, reference_id = _workspace(container, master, reference)
        with pytest.raises(NotFound):
            _accept(container, view.workspace_id, "missing-reference")
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_retired_or_disabled_reference_is_rejected(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        retired = container.facade.retire_reference(RetireReference(
            view.workspace_id, reference_id, view.revision_id
        ))
        with pytest.raises(ValidationError):
            _accept(container, view.workspace_id, reference_id)
        restored = container.facade.restore_reference(RestoreReference(
            view.workspace_id, reference_id, retired.revision_id
        ))
        container.facade.update_reference(UpdateReference(
            view.workspace_id,
            reference_id,
            restored.revision_id,
            ReferenceChanges(enabled=False),
        ))
        with pytest.raises(ValidationError):
            _accept(container, view.workspace_id, reference_id)
        assert _state(container, view.workspace_id, reference_id).state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_reference_root_is_not_treated_as_empty(tmp_path: Path) -> None:
    master = tmp_path / "master"
    master.mkdir()
    missing = tmp_path / "missing-reference"
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, missing)
        with pytest.raises(ValidationError):
            _accept(container, view.workspace_id, reference_id)
        state = _state(container, view.workspace_id, reference_id)
        assert state.state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        container.shutdown(timeout_seconds=1.0)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": CaptureStatus.PARTIAL},
        {"status": CaptureStatus.INVALID},
        {"availability": RootAvailability.PARTIALLY_READABLE},
        {"errors": ("READ_ERROR:a.txt",)},
        {"unstable": ("a.txt",)},
        {"cancelled": True},
        {"secure": False},
        {"root_device": 0},
        {"root_inode": 0},
    ],
)
def test_unacceptable_capture_states_are_rejected(tmp_path: Path, changes) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        original = container.inventory_capture.capture

        def capture_with_changes(request):
            return _with_capture_result(original(request), **changes)

        with patch.object(
            container.inventory_capture, "capture", side_effect=capture_with_changes
        ):
            with pytest.raises(ValidationError):
                _accept(container, view.workspace_id, reference_id)
        assert _state(container, view.workspace_id, reference_id).state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_workspace_mutation_during_capture_is_blocked_by_acceptance_lease(
    tmp_path: Path,
) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        original = container.inventory_capture.capture

        def capture_then_change(request):
            capture = original(request)
            current = container.facade.open_workspace(OpenWorkspace(view.workspace_id))
            container.facade.update_reference(UpdateReference(
                view.workspace_id,
                reference_id,
                current.revision_id,
                ReferenceChanges(name="Changed during capture"),
            ))
            return capture

        with patch.object(
            container.inventory_capture, "capture", side_effect=capture_then_change
        ):
            with pytest.raises(Conflict):
                _accept(container, view.workspace_id, reference_id)
        assert _state(container, view.workspace_id, reference_id).state is (
            SnapshotState.NO_ACCEPTED_PSR
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_expected_workspace_revision_is_enforced(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        updated = container.facade.update_workspace(UpdateWorkspace(
            view.workspace_id, view.revision_id, name="Renamed"
        ))
        with pytest.raises(StaleRevision):
            _accept(container, view.workspace_id, reference_id, view.revision_id)
        assert updated.revision_id != view.revision_id
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_root_substitution_does_not_inherit_previous_snapshot(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        first = _accept(container, view.workspace_id, reference_id)
        old = tmp_path / "reference-old"
        reference.rename(old)
        reference.mkdir()
        (reference / "a.txt").write_text("different-root", encoding="utf-8")

        with pytest.raises(Conflict):
            _accept(container, view.workspace_id, reference_id)

        state = _state(container, view.workspace_id, reference_id)
        assert state.active == first.snapshot
        assert state.previous is None
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_rejected_new_capture_preserves_active_and_previous(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        first = _accept(container, view.workspace_id, reference_id)
        (reference / "a.txt").write_text("beta", encoding="utf-8")
        second = _accept(container, view.workspace_id, reference_id)
        original = container.inventory_capture.capture

        def capture_partial(request):
            return _with_capture_result(
                original(request), status=CaptureStatus.PARTIAL
            )

        with patch.object(
            container.inventory_capture, "capture", side_effect=capture_partial
        ):
            with pytest.raises(ValidationError):
                _accept(container, view.workspace_id, reference_id)

        state = _state(container, view.workspace_id, reference_id)
        assert state.active == second.snapshot
        assert state.previous == first.snapshot
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_persistence_failure_preserves_active_snapshot(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        first = _accept(container, view.workspace_id, reference_id)
        (reference / "a.txt").write_text("beta", encoding="utf-8")

        with patch.object(
            container.psr_store, "accept", side_effect=RuntimeError("boom")
        ):
            with pytest.raises(RuntimeError):
                _accept(container, view.workspace_id, reference_id)

        state = _state(container, view.workspace_id, reference_id)
        assert state.active == first.snapshot
        assert state.previous is None
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_changed_active_snapshot_causes_service_conflict(tmp_path: Path) -> None:
    master, reference = _files(tmp_path)
    first_container = _container(tmp_path)
    second_container = _container(tmp_path)
    try:
        view, reference_id = _workspace(first_container, master, reference)
        _accept(first_container, view.workspace_id, reference_id)
        (reference / "a.txt").write_text("concurrent-change", encoding="utf-8")
        barrier = threading.Barrier(2)

        def capture_then_wait(original, request):
            capture = original(request)
            barrier.wait(timeout=5.0)
            return capture

        left_capture = first_container.inventory_capture.capture
        right_capture = second_container.inventory_capture.capture

        def run(container, original):
            def capture(request):
                return capture_then_wait(original, request)
            with patch.object(container.inventory_capture, "capture",
                              side_effect=capture):
                try:
                    return _accept(container, view.workspace_id, reference_id)
                except Conflict as exc:
                    return exc

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda item: run(*item),
                ((first_container, left_capture),
                 (second_container, right_capture)),
            ))
        assert sum(1 for item in results if isinstance(item, Conflict)) == 1
        assert sum(1 for item in results if not isinstance(item, Conflict)) == 1
        state = _state(first_container, view.workspace_id, reference_id)
        assert state.active is not None
        assert state.active.sequence == 2
        assert state.previous is not None
    finally:
        first_container.shutdown(timeout_seconds=1.0)
        second_container.shutdown(timeout_seconds=1.0)


def test_digest_used_by_service_and_store_is_the_canonical_domain_digest(
    tmp_path: Path,
) -> None:
    master, reference = _files(tmp_path)
    container = _container(tmp_path)
    try:
        view, reference_id = _workspace(container, master, reference)
        result = _accept(container, view.workspace_id, reference_id)
        stored = container.psr_store.get_active(view.workspace_id, reference_id)
        assert stored is not None
        assert result.snapshot.manifest_digest == stored.manifest_digest
        assert snapshot_manifest_digest(stored.entries) == stored.manifest_digest
    finally:
        container.shutdown(timeout_seconds=1.0)

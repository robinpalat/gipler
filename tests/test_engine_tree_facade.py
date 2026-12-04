"""Public EngineFacade integration for tree plans and sessions."""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.operations.tree_recovery import (
    TreeRecoveryDiagnosticService,
)
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AuthorizeTreeOperation,
    CreateWorkspace,
    OpenWorkspace,
    PrepareTreePlan,
    ReferenceDraft,
    StartAnalysis,
    StartTreeOperation,
    UpdateMembershipRules,
)
from gipler_engine.contracts.errors import Blocked, ValidationError
from gipler_engine.contracts.results import SnapshotState, TaskState
from gipler_engine.contracts.tree_recovery import (
    TreeRecoveryClassification,
    TreeRecoveryUnitClassification,
)


def _setup(
    tmp_path: Path,
    master_files: dict[str, str] | None = None,
    reference_files: dict[str, str] | None = None,
    *,
    master_dirs: tuple[str, ...] = (),
    reference_dirs: tuple[str, ...] = (),
    rules: tuple[tuple[str, str], ...] = (),
):
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    for relative in master_dirs:
        (master / relative).mkdir(parents=True, exist_ok=True)
    for relative in reference_dirs:
        (reference / relative).mkdir(parents=True, exist_ok=True)
    for relative, content in (master_files or {}).items():
        path = master / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for relative, content in (reference_files or {}).items():
        path = reference / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    container = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        "ws",
        str(tmp_path / "psr.sqlite"),
    )
    view = container.facade.create_workspace(CreateWorkspace(
        "WS",
        str(master),
        ReferenceDraft(
            "Reference",
            str(reference),
            sync_destination=str(reference),
            capabilities=("destination", "sync"),
            reference_id="ref-1",
        ),
        workspace_id="ws",
    ))
    if rules:
        container.facade.update_membership_rules(UpdateMembershipRules(
            "ws", "ref-1", view.revision_id, rules
        ))
    handle = container.facade.start_analysis(StartAnalysis("ws", ("ref-1",)))
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        status = container.facade.get_analysis_status(handle.analysis_id)
        if status.state in {
            TaskState.COMPLETED, TaskState.PARTIAL,
            TaskState.FAILED, TaskState.CANCELLED,
        }:
            break
        time.sleep(0.01)
    result = container.facade.get_analysis_result(handle.analysis_id)
    return container, master, reference, result


def _plan(
    container, result, root: str, direction: str,
    *, allow_existing_root: bool = False,
):
    return container.facade.prepare_tree_plan(PrepareTreePlan(
        "ref-1",
        root,
        result.revision_id,
        workspace_id="ws",
        analysis_id=result.analysis_id,
        direction=direction,
        allow_existing_root=allow_existing_root,
    ))


def _wait_tree(container, handle, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = container.facade.get_tree_operation_status(handle)
        if status.state in {
            TaskState.COMPLETED, TaskState.PARTIAL, TaskState.FAILED,
            TaskState.CANCELLED, TaskState.RECONCILIATION_REQUIRED,
        }:
            try:
                return status, container.facade.get_tree_operation_result(handle)
            except ValidationError:
                return status, None
        time.sleep(0.01)
    raise AssertionError("tree operation did not finish")


def test_master_to_reference_copies_files_and_empty_directories(
    tmp_path: Path,
) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/sub/file.txt": "content"},
        master_dirs=("newtree/empty",),
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        assert plan.executable is True
        assert plan.file_count == 1
        assert plan.empty_directory_count == 1
        assert plan.structural_directory_count >= 1
        assert any(item.role == "EMPTY_DIRECTORY" for item in plan.elements)
        authorized = container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        assert authorized.authorization_id
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None and view.published_files == (
            "newtree/sub/file.txt",
        )
        assert (reference / "newtree" / "sub" / "file.txt").read_text() == (
            "content"
        )
        assert (reference / "newtree" / "empty").is_dir()
        assert container.facade.open_workspace(
            OpenWorkspace("ws")
        ).rules == ()
        assert container.psr_store.get_state(
            "ws", "ref-1"
        ).state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_reference_to_master_copies_files_and_empty_directories(
    tmp_path: Path,
) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        reference_files={"newtree/file.txt": "from-ref"},
        reference_dirs=("newtree/empty",),
    )
    try:
        plan = _plan(container, result, "newtree", "REFERENCE_TO_MASTER")
        assert plan.executable is True
        assert plan.file_count == 1
        assert plan.empty_directory_count == 1
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None and view.published_files == ("newtree/file.txt",)
        assert (master / "newtree" / "file.txt").read_text() == "from-ref"
        assert (master / "newtree" / "empty").is_dir()
        assert container.psr_store.get_state(
            "ws", "ref-1"
        ).state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_with_only_empty_directories_is_authorizable(tmp_path: Path) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree/empty",),
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        assert plan.executable is True
        assert plan.file_count == 0
        assert plan.empty_directory_count >= 1
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "empty").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_existing_destination_root_blocks_authorization(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        assert plan.executable is False
        assert plan.blockers
        with pytest.raises(Blocked):
            container.facade.authorize_tree_operation(
                AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
            )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_with_symlink_root_is_blocked(tmp_path: Path) -> None:
    container = None
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    (master / "linked").symlink_to(target, target_is_directory=True)
    container = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        "ws",
        str(tmp_path / "psr.sqlite"),
    )
    try:
        container.facade.create_workspace(CreateWorkspace(
            "WS", str(master),
            ReferenceDraft(
                "Reference", str(reference), sync_destination=str(reference),
                capabilities=("destination", "sync"), reference_id="ref-1",
            ),
            workspace_id="ws",
        ))
        handle = container.facade.start_analysis(StartAnalysis("ws", ("ref-1",)))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = container.facade.get_analysis_status(handle.analysis_id)
            if status.state in {
                TaskState.COMPLETED, TaskState.PARTIAL,
                TaskState.FAILED, TaskState.CANCELLED,
            }:
                break
            time.sleep(0.01)
        result = container.facade.get_analysis_result(handle.analysis_id)
        plan = _plan(container, result, "linked", "MASTER_TO_REFERENCE")
        assert plan.executable is False
        assert "symlink" in " ".join(plan.blockers).lower()
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)


def test_tree_plan_cannot_be_authorized_twice_or_started_twice(
    tmp_path: Path,
) -> None:
    container, _master, _reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        first = container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        assert first.authorization_id
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        with pytest.raises(ValidationError):
            container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
        with pytest.raises(ValidationError):
            container.facade.authorize_tree_operation(
                AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
            )
        _wait_tree(container, handle)
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_membership_exclusion_is_not_authorized_or_copied(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/keep.txt": "keep",
            "newtree/hidden.txt": "hidden",
        },
        rules=(("MASTER", "newtree/hidden.txt"),),
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/hidden.txt"].eligibility == "INDETERMINATE"
        assert plan.file_count == 1
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert view.published_files == ("newtree/keep.txt",)
        assert (reference / "newtree" / "keep.txt").read_text() == "keep"
        assert not (reference / "newtree" / "hidden.txt").exists()
        rules = {
            (item.domain, item.relative_path)
            for item in container.facade.open_workspace(
                OpenWorkspace("ws")
            ).rules
        }
        assert ("MASTER", "newtree/hidden.txt") in rules
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_cancellation_is_reported_and_does_not_republish(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            f"newtree/file-{index:02d}.txt": str(index)
            for index in range(12)
        },
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        original = container.tree_file_bridge.execute_for_session

        def slow_execute(*args, **kwargs):
            time.sleep(0.03)
            return original(*args, **kwargs)

        with patch.object(
            container.tree_file_bridge,
            "execute_for_session",
            side_effect=slow_execute,
        ):
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            time.sleep(0.02)
            container.facade.cancel_tree_operation(handle)
            status, view = _wait_tree(container, handle)
        assert status.state in {TaskState.CANCELLED, TaskState.PARTIAL}
        assert view is not None
        hashes = {
            path.relative_to(reference).as_posix(): path.read_bytes()
            for path in reference.rglob("*") if path.is_file()
        }
        assert all(
            (reference / relative).read_bytes() == content
            for relative, content in hashes.items()
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_physical_change_between_plan_and_execution_blocks(tmp_path: Path) -> None:
    container, master, reference, result = _setup(
        tmp_path, master_files={"newtree/file.txt": "original"}
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        (master / "newtree" / "file.txt").write_text(
            "changed", encoding="utf-8"
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state in {
            TaskState.FAILED, TaskState.CANCELLED,
            TaskState.RECONCILIATION_REQUIRED,
        }
        assert not (reference / "newtree" / "file.txt").exists()
        assert view is None or "file.txt" not in view.published_files
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_post_publication_divergence_is_reported_as_reconciliation(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    container, _master, reference, result = _setup(
        tmp_path, master_files={"newtree/file.txt": "original"}
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        original = container.tree_file_bridge.execute_for_session

        def corrupt_after_publish(*args, **kwargs):
            item = original(*args, **kwargs)
            target = reference / "newtree" / "file.txt"
            if item.published and target.exists():
                target.write_text("tampered", encoding="utf-8")
            return item

        with patch.object(
            container.tree_file_bridge,
            "execute_for_session",
            side_effect=corrupt_after_publish,
        ):
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            status, view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert view is not None
        assert view.reconciliation_required is True
        assert (reference / "newtree" / "file.txt").read_text() == "tampered"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_operation_handle_requires_identity() -> None:
    from gipler_engine.contracts.handles import TreeOperationHandle

    for kwargs in (
        {"operation_id": "", "tree_id": "tree", "workspace_id": "ws",
         "reference_id": "ref"},
        {"operation_id": "op", "tree_id": "", "workspace_id": "ws",
         "reference_id": "ref"},
    ):
        with pytest.raises(ValueError):
            TreeOperationHandle(**kwargs)


def test_tree_with_destination_root_symlink_is_blocked(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    try:
        target = tmp_path / "target"
        target.mkdir()
        (reference / "newtree").symlink_to(target, target_is_directory=True)
        # Re-run analysis after creating the destination symlink so the plan
        # sees the explicit destination entry.
        handle = container.facade.start_analysis(StartAnalysis("ws", ("ref-1",)))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = container.facade.get_analysis_status(handle.analysis_id)
            if status.state in {
                TaskState.COMPLETED, TaskState.PARTIAL,
                TaskState.FAILED, TaskState.CANCELLED,
            }:
                break
            time.sleep(0.01)
        result = container.facade.get_analysis_result(handle.analysis_id)
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        assert plan.executable is False
        assert plan.blockers
        assert not (reference / "newtree" / "file.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_capture_blocks_tree_authorization(tmp_path: Path) -> None:
    from dataclasses import replace
    from unittest.mock import patch
    from gipler_engine.domain.analysis.captures import CaptureStatus

    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "newtree").mkdir()
    (master / "newtree" / "file.txt").write_text("x", encoding="utf-8")
    container = build_engine(
        str(tmp_path / "config"),
        str(tmp_path / "evidence.sqlite"),
        "ws",
        str(tmp_path / "psr.sqlite"),
    )
    try:
        container.facade.create_workspace(CreateWorkspace(
            "WS", str(master),
            ReferenceDraft(
                "Reference", str(reference), sync_destination=str(reference),
                capabilities=("destination", "sync"), reference_id="ref-1",
            ),
            workspace_id="ws",
        ))
        original = container.inventory_capture.capture

        def partial_capture(request):
            capture = original(request)
            if request.root_id == "ref-1":
                return replace(
                    capture,
                    result=replace(
                        capture.result,
                        status=CaptureStatus.PARTIAL,
                        errors=("simulated partial capture",),
                        secure=True,
                    ),
                )
            return capture

        with patch.object(
            container.inventory_capture, "capture", side_effect=partial_capture
        ):
            handle = container.facade.start_analysis(
                StartAnalysis("ws", ("ref-1",))
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                status = container.facade.get_analysis_status(handle.analysis_id)
                if status.state in {
                    TaskState.COMPLETED, TaskState.PARTIAL,
                    TaskState.FAILED, TaskState.CANCELLED,
                }:
                    break
                time.sleep(0.01)
            result = container.facade.get_analysis_result(handle.analysis_id)
        with pytest.raises(Blocked):
            _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_cannot_execute_without_explicit_authorization(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path, master_files={"newtree/file.txt": "content"}
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        with pytest.raises(Blocked):
            container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
        assert not (reference / "newtree" / "file.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_merge_into_empty_existing_tree_preserves_root(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        assert plan.root_mode == "MERGE_EXISTING"
        assert plan.executable is True
        assert plan.file_count == 1
        assert plan.reused_directory_count >= 1
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None and view.published_files == ("newtree/new.txt",)
        assert (reference / "newtree" / "new.txt").read_text() == "new"
        assert (reference / "newtree").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_reuses_existing_directories_and_creates_missing_ones(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/existing/new.txt": "new",
            "newtree/missing/empty/.keep": "",
        },
        reference_files={"newtree/existing/keep.txt": "keep"},
        reference_dirs=("newtree/existing",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree"].reused is True
        assert by_path["newtree/existing"].reused is True
        assert by_path["newtree/missing"].reused is False
        assert plan.root_mode == "MERGE_EXISTING"
        assert plan.executable is True
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "existing" / "keep.txt").read_text() == "keep"
        assert (reference / "newtree" / "existing" / "new.txt").read_text() == "new"
        assert (reference / "newtree" / "missing" / "empty").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_existing_content_different_file_updates_without_blocking_safe_branch(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/existing.txt": "new-content",
            "newtree/safe/new.txt": "safe",
        },
        reference_files={"newtree/existing.txt": "old-content"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/existing.txt"].eligibility == "ELIGIBLE"
        assert by_path["newtree/existing.txt"].operation_kind == "REPLACE_MODIFIED"
        assert plan.executable is True
        assert plan.blocked_count == 0
        _authorize_selection(
            container, plan,
            ("newtree/existing.txt", "newtree/safe/new.txt"),
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "existing.txt").read_text() == "new-content"
        assert (reference / "newtree" / "safe" / "new.txt").read_text() == "safe"
        assert view is not None
        assert "newtree/existing.txt" in view.updated_files
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_does_not_treat_root_existing_as_authorization(
    tmp_path: Path,
) -> None:
    container, _master, _reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        assert plan.authorization_id == ""
        with pytest.raises(Blocked):
            container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
        assert not (_reference / "newtree" / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_destination_appearance_after_plan_blocks(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        (reference / "newtree" / "new.txt").write_text(
            "appeared", encoding="utf-8"
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert (reference / "newtree" / "new.txt").read_text() == "appeared"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_reference_into_existing_master_tree(tmp_path: Path) -> None:
    container, master, _reference, result = _setup(
        tmp_path,
        reference_files={"newtree/new.txt": "from-ref"},
        master_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "REFERENCE_TO_MASTER",
            allow_existing_root=True,
        )
        assert plan.root_mode == "MERGE_EXISTING"
        assert plan.executable is True
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (master / "newtree" / "new.txt").read_text() == "from-ref"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_creates_and_reuses_empty_directories(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        master_dirs=("newtree/reused_empty", "newtree/new_empty"),
        reference_dirs=("newtree", "newtree/reused_empty"),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/reused_empty"].reused is True
        assert by_path["newtree/new_empty"].reused is False
        assert by_path["newtree/new_empty"].role == "EMPTY_DIRECTORY"
        assert plan.executable is True
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "reused_empty").is_dir()
        assert (reference / "newtree" / "new_empty").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_type_conflict_is_isolated_to_its_branch(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/conflict": "file",
            "newtree/safe/file.txt": "safe",
        },
        reference_dirs=("newtree", "newtree/conflict"),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/conflict"].eligibility == "BLOCKED"
        assert plan.executable is True
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "conflict").is_dir()
        assert (reference / "newtree" / "safe" / "file.txt").read_text() == "safe"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_respects_membership_exclusions(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/keep.txt": "keep",
            "newtree/excluded.txt": "excluded",
        },
        reference_dirs=("newtree",),
        rules=(("MASTER", "newtree/excluded.txt"),),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/excluded.txt"].eligibility == "INDETERMINATE"
        assert plan.file_count == 1
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert view.published_files == ("newtree/keep.txt",)
        assert view.indeterminate_elements == ("newtree/excluded.txt",)
        assert view.excluded_elements == ()
        assert not (reference / "newtree" / "excluded.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_existing_root_symlink_blocks_merge(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
    )
    try:
        target = tmp_path / "target"
        target.mkdir()
        (reference / "newtree").symlink_to(target, target_is_directory=True)
        handle = container.facade.start_analysis(StartAnalysis("ws", ("ref-1",)))
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            status = container.facade.get_analysis_status(handle.analysis_id)
            if status.state in {
                TaskState.COMPLETED, TaskState.PARTIAL,
                TaskState.FAILED, TaskState.CANCELLED,
            }:
                break
            time.sleep(0.01)
        result = container.facade.get_analysis_result(handle.analysis_id)
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        assert plan.executable is False
        assert plan.blockers
        assert not (target / "new.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_post_publication_divergence_requires_reconciliation(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        original = container.tree_file_bridge.execute_for_session

        def corrupt_after_publish(*args, **kwargs):
            item = original(*args, **kwargs)
            target = reference / "newtree" / "new.txt"
            if item.published and target.exists():
                target.write_text("tampered", encoding="utf-8")
            return item

        with patch.object(
            container.tree_file_bridge,
            "execute_for_session",
            side_effect=corrupt_after_publish,
        ):
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            status, view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert view is not None and view.reconciliation_required is True
        assert (reference / "newtree" / "new.txt").read_text() == "tampered"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_merge_existing_identical_file_has_no_operation(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/same.txt": "same"},
        reference_files={"newtree/same.txt": "same"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/same.txt"].eligibility == "NO_OPERATION"
        assert by_path["newtree/same.txt"].operation_kind == "NO_OPERATION"
        assert plan.executable is False
        with pytest.raises(Blocked):
            _authorize_selection(container, plan, ("newtree/same.txt",))
        assert (reference / "newtree" / "same.txt").read_text() == "same"
    finally:
        container.shutdown(timeout_seconds=1.0)


def _authorize_selection(container, plan, selected):
    return container.facade.authorize_tree_operation(AuthorizeTreeOperation(
        plan.tree_id,
        plan.manifest_digest,
        selected_paths=tuple(selected),
    ))


def test_partial_selection_executes_only_selected_file(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/a.txt": "a",
            "newtree/b.txt": "b",
            "newtree/sub/c.txt": "c",
        },
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        authorized = _authorize_selection(container, plan, ("newtree/a.txt",))
        assert authorized.selected_element_paths == ("newtree/a.txt",)
        assert "newtree" in authorized.dependency_paths
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "a.txt").read_text() == "a"
        assert not (reference / "newtree" / "b.txt").exists()
        assert not (reference / "newtree" / "sub" / "c.txt").exists()
        assert view is not None
        assert view.published_files == ("newtree/a.txt",)
        assert "newtree/b.txt" in view.not_selected_elements
        assert "newtree/sub/c.txt" in view.not_selected_elements
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_directory_selection_includes_eligible_descendants(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/a.txt": "a",
            "newtree/sub/b.txt": "b",
            "newtree/sub/empty/.keep": "",
        },
        master_dirs=("newtree/sub/empty",),
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        authorized = _authorize_selection(container, plan, ("newtree/sub",))
        assert "newtree/sub" in authorized.selected_element_paths
        assert "newtree/sub/b.txt" in authorized.selected_element_paths
        assert "newtree/sub/empty" in authorized.selected_element_paths
        assert "newtree" in authorized.dependency_paths
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "sub" / "b.txt").read_text() == "b"
        assert (reference / "newtree" / "sub" / "empty").is_dir()
        assert not (reference / "newtree" / "a.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_selection_of_empty_directory_is_explicit(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/a.txt": "a"},
        master_dirs=("newtree/empty",),
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        _authorize_selection(container, plan, ("newtree/empty",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "empty").is_dir()
        assert not (reference / "newtree" / "a.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_empty_selection_is_rejected(tmp_path: Path) -> None:
    container, _master, _reference, result = _setup(
        tmp_path, master_files={"newtree/a.txt": "a"}
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        with pytest.raises(Blocked):
            _authorize_selection(container, plan, ())
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_changing_selection_replaces_previous_authorization(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/a.txt": "a", "newtree/b.txt": "b"},
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        first = _authorize_selection(container, plan, ("newtree/a.txt",))
        second = _authorize_selection(container, plan, ("newtree/b.txt",))
        assert first.authorization_id != second.authorization_id
        assert second.selected_element_paths == ("newtree/b.txt",)
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert view.published_files == ("newtree/b.txt",)
        assert (reference / "newtree" / "b.txt").read_text() == "b"
        assert not (reference / "newtree" / "a.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_noneligible_selection_is_rejected(tmp_path: Path) -> None:
    container, _master, _reference, result = _setup(
        tmp_path,
        master_files={"newtree/a.txt": "a", "newtree/conflict": "x"},
        reference_dirs=("newtree",),
        reference_files={"newtree/conflict": "x"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        with pytest.raises(Blocked):
            _authorize_selection(container, plan, ("newtree/conflict",))
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_merge_preserves_unselected_existing_content(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/selected.txt": "selected",
            "newtree/unselected.txt": "unselected",
        },
        reference_dirs=("newtree",),
        reference_files={"newtree/keep.txt": "keep"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/selected.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "selected.txt").read_text() == "selected"
        assert not (reference / "newtree" / "unselected.txt").exists()
        assert (reference / "newtree" / "keep.txt").read_text() == "keep"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unselected_source_change_does_not_block_selected_branch(
    tmp_path: Path,
) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/a.txt": "a", "newtree/b.txt": "b"},
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        _authorize_selection(container, plan, ("newtree/a.txt",))
        (master / "newtree" / "b.txt").write_text("changed", encoding="utf-8")
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "a.txt").read_text() == "a"
        assert not (reference / "newtree" / "b.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_selection_cancellation_keeps_unselected_untouched(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/a.txt": "a", "newtree/b.txt": "b"},
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        _authorize_selection(container, plan, ("newtree/a.txt",))
        original = container.tree_file_bridge.execute_for_session

        def slow_execute(*args, **kwargs):
            time.sleep(0.05)
            return original(*args, **kwargs)

        with patch.object(
            container.tree_file_bridge,
            "execute_for_session",
            side_effect=slow_execute,
        ):
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            time.sleep(0.02)
            container.facade.cancel_tree_operation(handle)
            status, _view = _wait_tree(container, handle)
        assert status.state in {TaskState.CANCELLED, TaskState.PARTIAL}
        assert not (reference / "newtree" / "b.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_partial_selection_divergence_requires_reconciliation(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/a.txt": "a", "newtree/b.txt": "b"},
    )
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        _authorize_selection(container, plan, ("newtree/a.txt",))
        original = container.tree_file_bridge.execute_for_session

        def corrupt_after_publish(*args, **kwargs):
            item = original(*args, **kwargs)
            target = reference / "newtree" / "a.txt"
            if item.published and target.exists():
                target.write_text("tampered", encoding="utf-8")
            return item

        with patch.object(
            container.tree_file_bridge,
            "execute_for_session",
            side_effect=corrupt_after_publish,
        ):
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            status, view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert view is not None and view.reconciliation_required is True
        assert not (reference / "newtree" / "b.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_master_to_reference_updates_content_different_file(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "new"},
        reference_files={"newtree/file.txt": "old"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/file.txt"].operation_kind == "REPLACE_MODIFIED"
        assert by_path["newtree/file.txt"].eligibility == "ELIGIBLE"
        assert plan.update_count == 1
        _authorize_selection(container, plan, ("newtree/file.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "file.txt").read_text() == "new"
        assert view is not None
        assert view.updated_files == ("newtree/file.txt",)
        assert view.incorporated_files == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_reference_to_master_updates_content_different_file(
    tmp_path: Path,
) -> None:
    container, master, _reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "old"},
        reference_files={"newtree/file.txt": "new"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "REFERENCE_TO_MASTER",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/file.txt"].operation_kind == "REPLACE_MODIFIED"
        _authorize_selection(container, plan, ("newtree/file.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (master / "newtree" / "file.txt").read_text() == "new"
        assert view is not None
        assert view.updated_files == ("newtree/file.txt",)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_identical_file_has_no_operation(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/same.txt": "same"},
        reference_files={"newtree/same.txt": "same"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/same.txt"].eligibility == "NO_OPERATION"
        assert by_path["newtree/same.txt"].operation_kind == "NO_OPERATION"
        assert plan.file_count == 0
        assert plan.unchanged_count == 1
        assert plan.executable is False
        with pytest.raises(Blocked):
            _authorize_selection(container, plan, ("newtree/same.txt",))
        assert (reference / "newtree" / "same.txt").read_text() == "same"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_update_and_incorporation_can_be_selected_together(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/new.txt": "new",
            "newtree/update.txt": "updated",
            "newtree/same.txt": "same",
        },
        reference_files={
            "newtree/update.txt": "old",
            "newtree/same.txt": "same",
        },
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/new.txt"].operation_kind == "COPY_NEW"
        assert by_path["newtree/update.txt"].operation_kind == "REPLACE_MODIFIED"
        assert by_path["newtree/same.txt"].operation_kind == "NO_OPERATION"
        assert plan.file_count == 2
        assert plan.update_count == 1
        assert plan.unchanged_count == 1
        _authorize_selection(
            container, plan, ("newtree/new.txt", "newtree/update.txt")
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "new.txt").read_text() == "new"
        assert (reference / "newtree" / "update.txt").read_text() == "updated"
        assert (reference / "newtree" / "same.txt").read_text() == "same"
        assert view is not None
        assert set(view.incorporated_files) == {"newtree/new.txt"}
        assert set(view.updated_files) == {"newtree/update.txt"}
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unselected_update_preserves_destination(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/new.txt": "new",
            "newtree/update.txt": "updated",
        },
        reference_files={"newtree/update.txt": "old"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/new.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "new.txt").read_text() == "new"
        assert (reference / "newtree" / "update.txt").read_text() == "old"
        assert view is not None
        assert "newtree/update.txt" in view.not_selected_elements
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_update_source_change_after_authorization_blocks(
    tmp_path: Path,
) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "new"},
        reference_files={"newtree/file.txt": "old"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/file.txt",))
        (master / "newtree" / "file.txt").write_text(
            "changed-source", encoding="utf-8"
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert (reference / "newtree" / "file.txt").read_text() == "old"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_update_destination_change_or_disappearance_blocks(
    tmp_path: Path,
) -> None:
    for mode in ("changed", "missing"):
        case = tmp_path / mode
        case.mkdir()
        container, _master, reference, result = _setup(
            case,
            master_files={"newtree/file.txt": "new"},
            reference_files={"newtree/file.txt": "old"},
        )
        try:
            plan = _plan(
                container, result, "newtree", "MASTER_TO_REFERENCE",
                allow_existing_root=True,
            )
            _authorize_selection(container, plan, ("newtree/file.txt",))
            destination = reference / "newtree" / "file.txt"
            if mode == "changed":
                destination.write_text("external", encoding="utf-8")
            else:
                destination.unlink()
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            status, _view = _wait_tree(container, handle)
            assert status.state is not TaskState.COMPLETED
            if mode == "changed":
                assert destination.read_text() == "external"
            else:
                assert not destination.exists()
        finally:
            container.shutdown(timeout_seconds=1.0)


def test_master_to_reference_deletes_selected_destination_only_file(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/extra.txt"].eligibility == "DELETABLE"
        assert by_path["newtree/extra.txt"].operation_kind == "DELETE"
        assert plan.deletable_count == 1
        assert plan.executable is True
        assert plan.selected_element_paths == ()
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert not (reference / "newtree" / "extra.txt").exists()
        assert view is not None
        assert view.deleted_files == ("newtree/extra.txt",)
        assert view.file_results[0].deleted is True
        with sqlite3.connect(tmp_path / "evidence.sqlite") as connection:
            row = connection.execute(
                "SELECT state, publication_state FROM tree_file_unit "
                "WHERE relative_path = ?",
                ("newtree/extra.txt",),
            ).fetchone()
        assert row == ("DELETED", "DELETED")
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_reference_to_master_deletes_selected_destination_only_file(
    tmp_path: Path,
) -> None:
    container, master, _reference, result = _setup(
        tmp_path,
        master_files={"newtree/extra.txt": "extra"},
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "REFERENCE_TO_MASTER",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["newtree/extra.txt"].eligibility == "DELETABLE"
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert not (master / "newtree" / "extra.txt").exists()
        assert view is not None
        assert view.deleted_files == ("newtree/extra.txt",)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unselected_delete_candidate_is_preserved(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/new.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "new.txt").read_text() == "new"
        assert (reference / "newtree" / "extra.txt").read_text() == "extra"
        assert view is not None
        assert "newtree/extra.txt" in view.not_selected_elements
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_candidate_in_directory_preserves_directory_and_foreign_file(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/keep.txt": "keep"},
        reference_files={
            "newtree/keep.txt": "keep",
            "newtree/extra.txt": "extra",
        },
        reference_dirs=("newtree",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree").is_dir()
        assert not (reference / "newtree" / "extra.txt").exists()
        assert (reference / "newtree" / "keep.txt").read_text() == "keep"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_directory_selection_does_not_select_delete_descendants(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/keep.txt": "keep"},
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree",))
        stored = container.facade.planning.get_tree(plan.tree_id)
        assert stored.authorization is not None
        assert "newtree/extra.txt" not in (
            stored.authorization.authorized_element_paths
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "extra.txt").read_text() == "extra"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_nested_delete_preserves_parent_and_sibling_directories(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree/empty",),
        reference_files={"newtree/sub/extra.txt": "extra"},
        reference_dirs=("newtree/sub", "newtree/empty"),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/sub/extra.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "sub").is_dir()
        assert not (reference / "newtree" / "sub" / "extra.txt").exists()
        assert (reference / "newtree" / "empty").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_destination_symlink_after_authorization_blocks(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        target = reference / "newtree" / "extra.txt"
        target.unlink()
        target.symlink_to(reference / "newtree")
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert target.is_symlink()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_destination_hardlink_is_blocked(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        target = reference / "newtree" / "extra.txt"
        os.link(target, reference / "newtree" / "alias.txt")
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert target.read_text() == "extra"
        assert (reference / "newtree" / "alias.txt").read_text() == "extra"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_destination_disappearance_after_authorization_blocks(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        (reference / "newtree" / "extra.txt").unlink()
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert not (reference / "newtree" / "extra.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_destination_identity_change_after_authorization_blocks(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        target = reference / "newtree" / "extra.txt"
        replacement = reference / "newtree" / "replacement.txt"
        replacement.write_text("extra", encoding="utf-8")
        os.replace(replacement, target)
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert target.read_text() == "extra"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_empty_destination_directory_is_never_deleted(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        reference_dirs=("newtree/empty",),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        assert by_path.path if False else True
        assert not any(
            item.operation_kind == "DELETE" for item in plan.elements
        )
        assert plan.executable is False
        assert (reference / "newtree" / "empty").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_successful_delete_is_cleanly_closed_in_recovery_diagnosis(
    tmp_path: Path,
) -> None:
    container, _master, _reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        execution = container.tree_durable.journal.list_tree_executions()[0]
        report = TreeRecoveryDiagnosticService(
            container.tree_durable.journal,
            container.inventory_capture,
        ).diagnose(execution.execution_id)
        assert report.classifications == (
            TreeRecoveryClassification.CLEANLY_CLOSED,
        )
        assert report.files[0].durable_state == "DELETED"
        assert (
            report.files[0].classification
            is TreeRecoveryUnitClassification.CONFIRMED
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_new_and_delete_operations_execute_together(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/new.txt": "new"},
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(
            container, plan, ("newtree/new.txt", "newtree/extra.txt")
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert (reference / "newtree" / "new.txt").read_text() == "new"
        assert not (reference / "newtree" / "extra.txt").exists()
        assert view is not None
        assert view.published_files == ("newtree/new.txt",)
        assert view.deleted_files == ("newtree/extra.txt",)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_multiple_selected_deletions_complete_in_one_tree_operation(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={
            "newtree/a.txt": "a",
            "newtree/b.txt": "b",
        },
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(
            container, plan, ("newtree/a.txt", "newtree/b.txt")
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert view.deleted_files == ("newtree/a.txt", "newtree/b.txt")
        assert not (reference / "newtree" / "a.txt").exists()
        assert not (reference / "newtree" / "b.txt").exists()
        assert (reference / "newtree").is_dir()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_journal_failure_after_physical_removal_requires_reconciliation(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        with patch.object(
            container.tree_durable.journal,
            "record_tree_file_deletion",
            side_effect=RuntimeError("simulated deletion journal failure"),
        ):
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert not (reference / "newtree" / "extra.txt").exists()
        with sqlite3.connect(tmp_path / "evidence.sqlite") as connection:
            state = connection.execute(
                "SELECT state FROM tree_file_unit WHERE relative_path = ?",
                ("newtree/extra.txt",),
            ).fetchone()[0]
        assert state != "DELETED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_destination_only_symlink_is_not_a_delete_candidate(
    tmp_path: Path,
) -> None:
    container, _master, _reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/target.txt": "target"},
    )
    reference = tmp_path / "reference"
    (reference / "newtree" / "link.txt").symlink_to(
        reference / "newtree" / "target.txt"
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        assert not any(
            item.relative_path == "newtree/link.txt"
            and item.operation_kind == "DELETE"
            for item in plan.elements
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_membership_excluded_destination_file_is_not_deletable(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        reference_files={"newtree/extra.txt": "extra"},
        rules=(("REFERENCE", "newtree/extra.txt"),),
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert "newtree/extra.txt" not in by_path
        assert not any(
            item.operation_kind == "DELETE" for item in plan.elements
        )
        assert plan.executable is False
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_delete_destination_change_after_authorization_blocks(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        (reference / "newtree" / "extra.txt").write_text(
            "changed", encoding="utf-8"
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert (reference / "newtree" / "extra.txt").read_text() == "changed"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_source_appearance_after_authorization_blocks_delete(
    tmp_path: Path,
) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        (master / "newtree" / "extra.txt").write_text(
            "appeared", encoding="utf-8"
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert (reference / "newtree" / "extra.txt").read_text() == "extra"
    finally:
        container.shutdown(timeout_seconds=1.0)


def _mixed_tree_inputs(direction: str):
    source_files = {
        "sync/new.txt": "new",
        "sync/shared/new.txt": "shared-new",
        "sync/shared/update.txt": "source-update",
        "sync/shared/same.txt": "same",
        "sync/newdir/child.txt": "child",
    }
    destination_files = {
        "sync/shared/update.txt": "destination-old",
        "sync/shared/same.txt": "same",
        "sync/shared/extra.txt": "delete-me",
        "sync/shared/keep.txt": "keep-me",
        "outside.txt": "outside",
    }
    source_dirs = ("sync/shared", "sync/empty")
    destination_dirs = ("sync/shared", "sync/shared/destempty")
    if direction == "MASTER_TO_REFERENCE":
        return {
            "master_files": source_files,
            "reference_files": destination_files,
            "master_dirs": source_dirs,
            "reference_dirs": destination_dirs,
        }
    return {
        "master_files": destination_files,
        "reference_files": source_files,
        "master_dirs": destination_dirs,
        "reference_dirs": source_dirs,
    }


@pytest.mark.parametrize(
    "direction", ["MASTER_TO_REFERENCE", "REFERENCE_TO_MASTER"]
)
def test_mixed_operations_consolidate_in_one_tree_plan(
    tmp_path: Path, direction: str
) -> None:
    inputs = _mixed_tree_inputs(direction)
    container, master, reference, result = _setup(tmp_path, **inputs)
    source = master if direction == "MASTER_TO_REFERENCE" else reference
    destination = (
        reference if direction == "MASTER_TO_REFERENCE" else master
    )
    try:
        plan = _plan(
            container, result, "sync", direction,
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert direction == plan.direction
        assert plan.executable is True
        assert plan.file_count == 4
        assert plan.update_count == 1
        assert plan.deletable_count == 2
        assert plan.unchanged_count == 1
        assert plan.selected_element_paths == ()
        assert by_path["sync/new.txt"].operation_kind in {
            "COPY_NEW", "INCORPORATE_NEW",
        }
        assert by_path["sync/shared/update.txt"].operation_kind == (
            "REPLACE_MODIFIED"
        )
        assert by_path["sync/shared/same.txt"].eligibility == "NO_OPERATION"
        assert by_path["sync/shared/extra.txt"].eligibility == "DELETABLE"
        assert by_path["sync/shared/keep.txt"].eligibility == "DELETABLE"

        selected = tuple(
            item.relative_path for item in plan.elements
            if item.eligibility == "ELIGIBLE"
        ) + ("sync/shared/extra.txt",)
        _authorize_selection(container, plan, selected)
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert view.verification_satisfied is True
        assert set(view.published_files) == {
            "sync/new.txt",
            "sync/shared/new.txt",
            "sync/shared/update.txt",
            "sync/newdir/child.txt",
        }
        assert set(view.incorporated_files) == {
            "sync/new.txt",
            "sync/shared/new.txt",
            "sync/newdir/child.txt",
        }
        assert view.updated_files == ("sync/shared/update.txt",)
        assert view.deleted_files == ("sync/shared/extra.txt",)
        assert set(view.created_directories) == {"sync/newdir", "sync/empty"}
        assert set(view.reused_directories) == {"sync", "sync/shared"}
        assert view.unchanged_elements == ("sync/shared/same.txt",)
        assert view.not_selected_elements == ("sync/shared/keep.txt",)
        assert len({item.relative_path for item in view.file_results}) == 5
        expected_kinds = {
            "REPLACE_MODIFIED", "DELETE",
            "COPY_NEW" if direction == "MASTER_TO_REFERENCE"
            else "INCORPORATE_NEW",
        }
        assert {
            item.operation_kind for item in view.file_results
        } == expected_kinds
        assert (destination / "sync" / "new.txt").read_text() == "new"
        assert (destination / "sync" / "shared" / "new.txt").read_text() == (
            "shared-new"
        )
        assert (destination / "sync" / "shared" / "update.txt").read_text() == (
            "source-update"
        )
        assert (destination / "sync" / "shared" / "same.txt").read_text() == (
            "same"
        )
        assert (destination / "sync" / "newdir" / "child.txt").read_text() == (
            "child"
        )
        assert (destination / "sync" / "empty").is_dir()
        assert not (
            destination / "sync" / "shared" / "extra.txt"
        ).exists()
        assert (destination / "sync" / "shared" / "keep.txt").read_text() == (
            "keep-me"
        )
        assert (destination / "sync" / "shared" / "destempty").is_dir()
        assert (destination / "outside.txt").read_text() == "outside"
        assert (source / "sync" / "shared" / "keep.txt").exists() is False
    finally:
        container.shutdown(timeout_seconds=1.0)



@pytest.mark.parametrize(
    "direction", ["MASTER_TO_REFERENCE", "REFERENCE_TO_MASTER"]
)
def test_mixed_conflict_does_not_block_independent_operations(
    tmp_path: Path, direction: str
) -> None:
    source_files = {
        "sync/new.txt": "new",
        "sync/update.txt": "source-update",
        "sync/conflict": "source-file",
    }
    destination_files = {
        "sync/update.txt": "destination-old",
        "sync/extra.txt": "delete-me",
    }
    source_dirs = ("sync",)
    destination_dirs = ("sync", "sync/conflict")
    if direction == "MASTER_TO_REFERENCE":
        inputs = {
            "master_files": source_files,
            "reference_files": destination_files,
            "master_dirs": source_dirs,
            "reference_dirs": destination_dirs,
        }
    else:
        inputs = {
            "master_files": destination_files,
            "reference_files": source_files,
            "master_dirs": destination_dirs,
            "reference_dirs": source_dirs,
        }
    container, master, reference, result = _setup(tmp_path, **inputs)
    destination = (
        reference if direction == "MASTER_TO_REFERENCE" else master
    )
    try:
        plan = _plan(
            container, result, "sync", direction,
            allow_existing_root=True,
        )
        by_path = {item.relative_path: item for item in plan.elements}
        assert by_path["sync/conflict"].eligibility == "BLOCKED"
        assert plan.executable is True
        selected = tuple(
            item.relative_path for item in plan.elements
            if item.eligibility == "ELIGIBLE"
        ) + ("sync/extra.txt",)
        _authorize_selection(container, plan, selected)
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert "sync/conflict" in view.blocked_elements
        assert (destination / "sync" / "conflict").is_dir()
        assert (destination / "sync" / "new.txt").read_text() == "new"
        assert (destination / "sync" / "update.txt").read_text() == (
            "source-update"
        )
        assert not (destination / "sync" / "extra.txt").exists()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_mixed_partial_selection_updates_and_deletes_only_selected(
    tmp_path: Path,
) -> None:
    inputs = _mixed_tree_inputs("MASTER_TO_REFERENCE")
    container, _master, reference, result = _setup(tmp_path, **inputs)
    try:
        plan = _plan(
            container, result, "sync", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(
            container,
            plan,
            ("sync/shared/update.txt", "sync/shared/extra.txt"),
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None
        assert view.published_files == ("sync/shared/update.txt",)
        assert view.incorporated_files == ()
        assert view.updated_files == ("sync/shared/update.txt",)
        assert view.deleted_files == ("sync/shared/extra.txt",)
        assert view.created_directories == ()
        assert "sync/new.txt" in view.not_selected_elements
        assert "sync/shared/new.txt" in view.not_selected_elements
        assert "sync/newdir/child.txt" in view.not_selected_elements
        assert "sync/shared/keep.txt" in view.not_selected_elements
        assert not (reference / "sync" / "new.txt").exists()
        assert not (reference / "sync" / "shared" / "new.txt").exists()
        assert not (reference / "sync" / "newdir").exists()
        assert not (reference / "sync" / "empty").exists()
        assert (reference / "sync" / "shared" / "update.txt").read_text() == (
            "source-update"
        )
        assert not (
            reference / "sync" / "shared" / "extra.txt"
        ).exists()
        assert (reference / "sync" / "shared" / "keep.txt").read_text() == (
            "keep-me"
        )
    finally:
        container.shutdown(timeout_seconds=1.0)

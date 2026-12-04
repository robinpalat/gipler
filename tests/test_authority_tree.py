"""Convergence of tree operations onto the unified durable Authority.

These tests assert physical effects and durable states: an Authority
acquisition is acquired before tree effects, linked to the tree journal
execution, validated before each effect, and released or retained according to
the confirmed outcome.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import sqlite3
import uuid
from pathlib import Path

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    FILE,
    SUBTREE,
    AuthorityLockManager,
    AuthorityService,
    AuthorityStore,
    ScopeRequest,
    resolve_target,
    scopes_for_tree,
)
from gipler_engine.contracts.commands import (
    AuthorizeTreeOperation,
    PreparePlan,
    StartOperation,
    StartTreeOperation,
)
from gipler_engine.contracts.errors import Blocked, Conflict
from gipler_engine.contracts.results import TaskState

from .test_engine_operations_execution import _authorize
from .test_engine_tree_facade import _plan, _setup, _wait_tree


def _attach_authority(container, tmp_path: Path):
    database = str(tmp_path / "authority" / "tree-authority.sqlite3")
    lock_dir = str(tmp_path / "authority" / "locks")
    service = AuthorityService(
        AuthorityStore(database),
        AuthorityLockManager(lock_dir),
        process_instance_id=f"tree-test-{os.getpid()}-{uuid.uuid4().hex}",
    )
    container.authority = service
    container.facade.authority = service
    return service, database


def _acquisitions(database: str):
    with sqlite3.connect(database) as connection:
        return connection.execute(
            "SELECT state, creation_state, execution_id FROM acquisition "
            "ORDER BY rowid"
        ).fetchall()


def _start(container, plan):
    container.facade.authorize_tree_operation(
        AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
    )
    return container.facade.start_tree_operation(
        StartTreeOperation(plan.tree_id, plan.manifest_digest)
    )


def test_tree_success_releases_authority_and_publishes(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/sub/file.txt": "content"},
        master_dirs=("newtree/empty",),
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        handle = _start(container, plan)
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None and view.published_files == (
            "newtree/sub/file.txt",
        )
        assert (reference / "newtree" / "sub" / "file.txt").read_text() == (
            "content"
        )
        rows = _acquisitions(database)
        assert rows
        assert rows[-1][0] == "RELEASED"
        assert rows[-1][1] == "LINKED"
        assert rows[-1][2].startswith("tree-execution-")
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_start_is_blocked_by_file_lease_inside_root(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/sub/file.txt": "content"},
        reference_dirs=("newtree",),
    )
    service, _database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        blocker_path = reference / "newtree" / "blocker.txt"
        identity = resolve_target(str(blocker_path), FILE)
        blocker = service.acquire(
            [ScopeRequest(identity, EXCLUSIVE)], request_key="file-blocker"
        )
        service.begin_build(blocker)
        service.record_created(blocker, "file-blocker-execution")
        service.link(blocker, "file-blocker-execution")
        try:
            handle = container.facade.start_tree_operation(
                StartTreeOperation(plan.tree_id, plan.manifest_digest)
            )
            status, _view = _wait_tree(container, handle)
            assert status.state is TaskState.FAILED
            assert not (reference / "newtree" / "sub").exists()
        finally:
            blocker.abort()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_file_operation_is_blocked_by_running_tree_scope(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "newtree/treefile.txt": "tree",
            "newtree/newfile.txt": "new",
        },
        reference_dirs=("newtree",),
    )
    service, _database = _attach_authority(container, tmp_path)
    try:
        tree_plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(
                tree_plan.tree_id, tree_plan.manifest_digest
            )
        )
        tree = container.planning.get_tree(tree_plan.tree_id)
        tree_acquisition = service.acquire(
            scopes_for_tree(tree), request_key="tree-scope-holder"
        )
        service.begin_build(tree_acquisition)
        service.record_created(
            tree_acquisition, "tree-scope-holder-execution"
        )
        service.link(tree_acquisition, "tree-scope-holder-execution")
        try:
            file_plan = container.facade.prepare_operation_plan(PreparePlan(
                "ref-1",
                (),
                result.revision_id,
                workspace_id="ws",
                analysis_id=result.analysis_id,
            ))
            _authorize(container, file_plan)
            with pytest.raises((Conflict, Blocked)):
                container.facade.start_operation(
                    StartOperation(file_plan.plan_id)
                )
            assert not (reference / "newtree" / "newfile.txt").exists()
        finally:
            tree_acquisition.abort()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_disjoint_tree_roots_same_volume_fail_closed(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={
            "tree-a/a.txt": "a",
            "tree-b/b.txt": "b",
        },
    )
    service, _database = _attach_authority(container, tmp_path)
    try:
        plan_a = _plan(container, result, "tree-a", "MASTER_TO_REFERENCE")
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan_a.tree_id, plan_a.manifest_digest)
        )
        tree_a = container.planning.get_tree(plan_a.tree_id)
        holder = service.acquire(
            scopes_for_tree(tree_a), request_key="tree-a-holder"
        )
        service.begin_build(holder)
        service.record_created(holder, "tree-a-holder-execution")
        service.link(holder, "tree-a-holder-execution")
        try:
            plan_b = _plan(container, result, "tree-b", "MASTER_TO_REFERENCE")
            handle = _start(container, plan_b)
            status, _view = _wait_tree(container, handle)
            assert status.state is TaskState.FAILED
            assert not (reference / "tree-b").exists()
        finally:
            holder.abort()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_broken_authority_blocks_tree_before_effects(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    try:
        container.facade.authority = object()
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        container.facade.authorize_tree_operation(
            AuthorizeTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.FAILED
        assert not (reference / "newtree").exists()
    finally:
        container.facade.authority = None
        container.shutdown(timeout_seconds=1.0)


def test_interruption_after_root_keeps_recovery_lease(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/sub/file.txt": "content"},
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        original = container.tree_structure.create_structure

        def interrupted(*args, **kwargs):
            created = original(*args, **kwargs)
            raise RuntimeError("simulated process interruption")

        container.tree_structure.create_structure = interrupted
        handle = _start(container, plan)
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert (reference / "newtree").is_dir()
        assert not (reference / "newtree" / "sub" / "file.txt").exists()
        rows = _acquisitions(database)
        assert rows[-1][0] == "RECOVERY_REQUIRED"
        report = container.shutdown(timeout_seconds=1.0)
        assert report.clean
        # The uncertain lease survives shutdown for a future reconciliation.
        assert _acquisitions(database)[-1][0] == "RECOVERY_REQUIRED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_journal_persistence_failure_keeps_recovery_lease(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        original = container.evidence_store.persist_tree_final_result

        def failing(*args, **kwargs):
            raise RuntimeError("journal persistence unavailable")

        container.evidence_store.persist_tree_final_result = failing
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        handle = _start(container, plan)
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert (reference / "newtree" / "file.txt").exists()
        rows = _acquisitions(database)
        assert rows[-1][0] == "RECOVERY_REQUIRED"
    finally:
        container.evidence_store.persist_tree_final_result = original
        container.shutdown(timeout_seconds=1.0)


def test_fencing_loss_blocks_file_publication(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        original = container.tree_structure.create_structure

        def lose_authority(*args, **kwargs):
            created = original(*args, **kwargs)
            with sqlite3.connect(database) as connection:
                row = connection.execute(
                    "SELECT acquisition_id FROM acquisition "
                    "WHERE state = 'ACTIVE' ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
            assert row is not None
            service.store.mark_recovery(
                row[0], "simulated fencing loss before publication"
            )
            return created

        container.tree_structure.create_structure = lose_authority
        handle = _start(container, plan)
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.RECONCILIATION_REQUIRED
        assert (reference / "newtree").is_dir()
        assert not (reference / "newtree" / "file.txt").exists()
        rows = _acquisitions(database)
        assert rows[-1][0] == "RECOVERY_REQUIRED"
    finally:
        container.tree_structure.create_structure = original
        container.shutdown(timeout_seconds=1.0)


def test_hardlink_outside_tree_root_fails_closed(tmp_path: Path) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    service, _database = _attach_authority(container, tmp_path)
    try:
        first = reference / "other.txt"
        first.write_text("other", encoding="utf-8")
        outside = tmp_path / "outside-link.txt"
        os.link(first, outside)
        identity = resolve_target(str(outside), FILE)
        blocker = service.acquire(
            [ScopeRequest(identity, EXCLUSIVE)], request_key="hardlink-blocker"
        )
        service.begin_build(blocker)
        service.record_created(blocker, "hardlink-blocker-execution")
        service.link(blocker, "hardlink-blocker-execution")
        try:
            plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
            handle = _start(container, plan)
            status, _view = _wait_tree(container, handle)
            assert status.state is TaskState.FAILED
            assert not (reference / "newtree" / "sub").exists()
        finally:
            blocker.abort()
    finally:
        container.shutdown(timeout_seconds=1.0)


def _tree_scope_holder(
    store_path: str, lock_dir: str, root: str,
    ready, stop, results,
) -> None:
    try:
        service = AuthorityService(
            AuthorityStore(store_path),
            AuthorityLockManager(lock_dir),
            process_instance_id=f"holder-{os.getpid()}",
        )
        acquisition = service.acquire(
            [ScopeRequest(resolve_target(root, SUBTREE), EXCLUSIVE)],
            request_key=f"holder-{os.getpid()}",
        )
        service.begin_build(acquisition)
        service.record_created(acquisition, f"holder-{os.getpid()}")
        service.link(acquisition, f"holder-{os.getpid()}")
    except Exception as exc:  # noqa: BLE001 - reported to parent
        results.put(f"ERROR:{type(exc).__name__}")
        return
    results.put("OK")
    ready.set()
    stop.wait(20)
    acquisition.close()
    service.store.close()


def test_tree_scope_multiprocess_exclusion(tmp_path: Path) -> None:
    root = tmp_path / "reference-tree"
    root.mkdir()
    database = str(tmp_path / "authority" / "shared.sqlite3")
    lock_dir = str(tmp_path / "authority" / "locks")
    service = AuthorityService(
        AuthorityStore(database),
        AuthorityLockManager(lock_dir),
        process_instance_id="parent",
    )
    methods = mp.get_all_start_methods()
    ctx = mp.get_context("fork" if "fork" in methods else "spawn")
    ready = ctx.Event()
    stop = ctx.Event()
    results = ctx.Queue()
    process = ctx.Process(target=_tree_scope_holder, args=(
        database, lock_dir, str(root), ready, stop, results,
    ))
    process.start()
    try:
        assert results.get(timeout=30) == "OK"
        assert ready.wait(30)
        with pytest.raises(Conflict):
            service.acquire(
                [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
                request_key="parent-attempt",
            )
    finally:
        stop.set()
        process.join(30)
        service.store.close()
    # After the holder exits, the scope becomes acquirable again.
    service = AuthorityService(
        AuthorityStore(database),
        AuthorityLockManager(lock_dir),
        process_instance_id="parent-after",
    )
    try:
        acquisition = service.acquire(
            [ScopeRequest(resolve_target(str(root), SUBTREE), EXCLUSIVE)],
            request_key="parent-after-attempt",
        )
        acquisition.abort()
    finally:
        service.store.close()


def test_authority_loss_before_structure_prevents_directories(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    service, database = _attach_authority(container, tmp_path)
    try:
        original = container.tree_structure.create_structure

        def lose_before_effect(*args, **kwargs):
            with sqlite3.connect(database) as connection:
                row = connection.execute(
                    "SELECT acquisition_id FROM acquisition "
                    "WHERE state = 'ACTIVE' ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
            assert row is not None
            service.store.mark_recovery(
                row[0], "simulated authority loss before structure"
            )
            return original(*args, **kwargs)

        container.tree_structure.create_structure = lose_before_effect
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        handle = _start(container, plan)
        status, _view = _wait_tree(container, handle)
        assert status.state in {
            TaskState.FAILED, TaskState.RECONCILIATION_REQUIRED,
        }
        assert not (reference / "newtree").exists()
        rows = _acquisitions(database)
        assert rows[-1][0] == "RECOVERY_REQUIRED"
    finally:
        container.tree_structure.create_structure = original
        container.shutdown(timeout_seconds=1.0)


def test_tree_cancel_before_effects_releases_authority(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from gipler_engine.domain.operations.execution import (
        OperationExecutionState,
    )

    from .test_engine_tree_session_structure import _setup as _session_setup

    database = str(tmp_path / "authority" / "cancel.sqlite3")
    service = AuthorityService(
        AuthorityStore(database),
        AuthorityLockManager(str(tmp_path / "authority" / "cancel-locks")),
        process_instance_id="cancel-owner",
    )
    try:
        _store, _reservations, session, root, _revalidation, _structure = (
            _session_setup(tmp_path, authority=service)
        )
        try:
            assert session.start() is True
            result = session.finalize(SimpleNamespace(cancelled=True))
            assert result.state is OperationExecutionState.CANCELLED
            assert not root.exists()
            rows = _acquisitions(database)
            assert rows[-1][0] == "RELEASED"
        finally:
            session.close()
    finally:
        service.store.close()


def test_tree_cancel_after_structure_retains_recovery(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from gipler_engine.domain.operations.execution import (
        OperationExecutionState,
    )

    from .test_engine_tree_session_structure import _setup as _session_setup

    database = str(tmp_path / "authority" / "cancel2.sqlite3")
    service = AuthorityService(
        AuthorityStore(database),
        AuthorityLockManager(str(tmp_path / "authority" / "cancel2-locks")),
        process_instance_id="cancel2-owner",
    )
    try:
        _store, _reservations, session, root, _revalidation, _structure = (
            _session_setup(tmp_path, authority=service)
        )
        try:
            assert session.start() is True
            created = session.create_structure()
            assert created.completed is True
            assert root.is_dir()
            result = session.finalize(SimpleNamespace(cancelled=True))
            assert result.state is OperationExecutionState.PARTIAL
            rows = _acquisitions(database)
            assert rows[-1][0] == "RECOVERY_REQUIRED"
        finally:
            session.close()
    finally:
        service.store.close()


def test_tree_delete_validates_authority_and_deletes(
    tmp_path: Path,
) -> None:
    from .test_engine_tree_facade import _authorize_selection

    container, _master, reference, result = _setup(
        tmp_path,
        master_dirs=("newtree",),
        reference_files={"newtree/extra.txt": "extra"},
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(
            container, result, "newtree", "MASTER_TO_REFERENCE",
            allow_existing_root=True,
        )
        _authorize_selection(container, plan, ("newtree/extra.txt",))
        handle = container.facade.start_tree_operation(
            StartTreeOperation(plan.tree_id, plan.manifest_digest)
        )
        status, view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        assert view is not None and view.deleted_files == (
            "newtree/extra.txt",
        )
        assert not (reference / "newtree" / "extra.txt").exists()
        rows = _acquisitions(database)
        assert rows[-1][0] == "RELEASED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_hardlinked_source_same_volume_fails_closed(
    tmp_path: Path,
) -> None:
    container, master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        os.link(master / "newtree" / "file.txt", tmp_path / "source-link.txt")
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        handle = _start(container, plan)
        status, _view = _wait_tree(container, handle)
        assert status.state in {
            TaskState.FAILED, TaskState.RECONCILIATION_REQUIRED,
        }
        assert not (reference / "newtree").exists()
        rows = _acquisitions(database)
        # A hardlinked source on the destination volume is rejected by the
        # approved conservative policy instead of being tracked heuristically.
        assert rows[-1][0] in {"RELEASED", "RECOVERY_REQUIRED"}
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_close_after_structure_keeps_recovery(
    tmp_path: Path,
) -> None:
    from .test_engine_tree_session_structure import _setup as _session_setup

    database = str(tmp_path / "authority" / "close.sqlite3")
    service = AuthorityService(
        AuthorityStore(database),
        AuthorityLockManager(str(tmp_path / "authority" / "close-locks")),
        process_instance_id="close-owner",
    )
    try:
        _store, _reservations, session, root, _revalidation, _structure = (
            _session_setup(tmp_path, authority=service)
        )
        try:
            assert session.start() is True
            assert session.create_structure().completed is True
            # Simulate shutdown/close without a confirmed final result.
            session.close()
            assert root.is_dir()
            assert _acquisitions(database)[-1][0] == "RECOVERY_REQUIRED"
        finally:
            session.close()
    finally:
        service.store.close()


def test_ambiguous_publish_is_not_success_and_keeps_recovery(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    _service, database = _attach_authority(container, tmp_path)
    publisher = container.safe_publisher
    real_publish = publisher.publish
    calls: list[int] = []

    def ambiguous(request):
        calls.append(1)
        real_publish(request)
        raise RuntimeError("publication durability unknown")

    try:
        with patch.object(publisher, "publish", side_effect=ambiguous):
            plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
            handle = _start(container, plan)
            status, _view = _wait_tree(container, handle)
        assert status.state is not TaskState.COMPLETED
        assert len(calls) == 1
        assert _acquisitions(database)[-1][0] == "RECOVERY_REQUIRED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_tree_marks_effects_started_for_recovery_evidence(
    tmp_path: Path,
) -> None:
    container, _master, reference, result = _setup(
        tmp_path,
        master_files={"newtree/file.txt": "content"},
    )
    _service, database = _attach_authority(container, tmp_path)
    try:
        plan = _plan(container, result, "newtree", "MASTER_TO_REFERENCE")
        handle = _start(container, plan)
        status, _view = _wait_tree(container, handle)
        assert status.state is TaskState.COMPLETED
        with sqlite3.connect(database) as connection:
            effects_started = connection.execute(
                "SELECT effects_started FROM acquisition "
                "WHERE execution_id LIKE 'tree-execution-%' "
                "ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        assert effects_started is not None
        assert int(effects_started[0]) == 1
    finally:
        container.shutdown(timeout_seconds=1.0)

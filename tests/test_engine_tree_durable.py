"""Durable tree identity, locking and interprocess exclusion tests."""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.operations.target_reservations import (
    TargetReservationRegistry,
)
from gipler_engine.application.operations.tree_durable import (
    DurableTreeExecutionService,
)
from gipler_engine.contracts.errors import Conflict, ValidationError
from gipler_engine.contracts.tree_durable import (
    DurableTreeLockCategory,
    TreeDestinationLockState,
    TreeExecutionDurableState,
    TreeRecoveryState,
    normalize_destination_path,
)
from gipler_engine.infrastructure.persistence.destination_lock import (
    LocalDestinationFileLocker,
)
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)

from .test_engine_tree_file_bridge import _tree_setup


def _compact(value: dict) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _digest(value: dict) -> str:
    return hashlib.sha256(_compact(value).encode("utf-8")).hexdigest()


def _payload(
    root: str,
    *,
    tree_id: str = "tree-fake",
    workspace_id: str = "ws",
    reference_id: str = "ref-1",
    destination_root_path: str = "/tmp/ref",
    source_root_path: str = "/tmp/master",
) -> tuple[dict, str, dict]:
    manifest = {
        "workspace_id": workspace_id,
        "reference_id": reference_id,
        "direction": "MASTER_TO_REFERENCE",
        "root_relative_path": root,
        "source_root_id": "master",
        "destination_root_id": "ref-1",
        "source_root_path": source_root_path,
        "destination_root_path": destination_root_path,
        "analysis_id": "analysis-1",
        "master_capture_id": "master-capture",
        "reference_capture_id": "reference-capture",
        "rules_revision_id": "rules-1",
        "elements": [],
        "marker": f"manifest:{root}",
    }
    manifest_digest = _digest(manifest)
    authorization = {
        "tree_id": tree_id,
        "manifest_digest": manifest_digest,
        "authorization_id": f"auth:{root}",
        "workspace_id": workspace_id,
        "reference_id": reference_id,
        "analysis_id": "analysis-1",
        "direction": "MASTER_TO_REFERENCE",
        "root_relative_path": root,
        "source_root_id": "master",
        "destination_root_id": "ref-1",
        "source_root_path": source_root_path,
        "destination_root_path": destination_root_path,
        "rules_revision_id": "rules-1",
        "master_capture_id": "master-capture",
        "reference_capture_id": "reference-capture",
        "authorized_element_paths": [root],
        "authorized_file_operation_ids": [],
        "authorized_structural_directories": [],
        "authorized_empty_directories": [],
    }
    return manifest, manifest_digest, authorization


def _create_fake(
    store: SqliteOperationEvidenceStore,
    instance_id: str,
    root: str,
    *,
    destination_root_path: str = "/tmp/ref",
    tree_id: str = "tree-fake",
    execution_id: str | None = None,
):
    manifest, manifest_digest, authorization = _payload(
        root,
        tree_id=tree_id,
        destination_root_path=destination_root_path,
    )
    return store.create_tree_execution(
        process_instance_id=instance_id,
        workspace_id="ws",
        reference_id="ref-1",
        workspace_revision_id="ws-rev",
        analysis_id="analysis-1",
        tree_id=tree_id,
        manifest_digest=manifest_digest,
        authorization_id=str(authorization["authorization_id"]),
        direction="MASTER_TO_REFERENCE",
        root_relative_path=root,
        source_root_id="master",
        source_root_path=str(Path("/tmp/master")),
        destination_root_id="ref-1",
        destination_root_path=str(destination_root_path),
        rules_revision_id="rules-1",
        master_capture_id="master-capture",
        reference_capture_id="reference-capture",
        manifest=manifest,
        authorization=authorization,
        normalized_destination_path=str(
            Path(destination_root_path) / root
        ),
        execution_id=execution_id,
    )


def _real_tree(tmp_path: Path):
    (
        _master, _reference, plan_store, plan, _auth, registry, owner,
        root_path, evidence, _bridge,
    ) = _tree_setup(tmp_path)
    registry.release(str(root_path), owner)
    tree = plan_store.get_tree(plan.tree_id)
    return tree, evidence


def _hold_os_lock(lock_directory, path, ready, release) -> None:
    locker = LocalDestinationFileLocker(lock_directory)
    handle = locker.acquire(path)
    ready.set()
    release.wait(10)
    handle.release()


def _acquire_and_exit(lock_directory, path, ready) -> None:
    locker = LocalDestinationFileLocker(lock_directory)
    locker.acquire(path)
    ready.set()


def _create_durable_and_exit(store_path, root, destination_root, ready) -> None:
    store = SqliteOperationEvidenceStore(store_path)
    try:
        instance = store.register_process_instance()
        _create_fake(
            store,
            instance.instance_id,
            root,
            destination_root_path=destination_root,
        )
        ready.set()
    finally:
        store.close()


def test_identity_manifest_and_lock_are_durable(tmp_path: Path) -> None:
    tree, journal = _real_tree(tmp_path)
    locker = LocalDestinationFileLocker(str(tmp_path / "locks"))
    service = DurableTreeExecutionService(journal, locker)
    try:
        opened = service.open_execution(tree, workspace_revision_id="ws-rev")
        assert opened.identity.execution_id.startswith("tree-execution-")
        assert opened.identity.state is TreeExecutionDurableState.ACTIVE
        assert opened.identity.recovery_state is TreeRecoveryState.NONE
        assert opened.identity.fencing_token == 1
        assert opened.lock.state is TreeDestinationLockState.ACTIVE
        assert opened.lock.normalized_path == normalize_destination_path(
            str(tmp_path / "ref" / "tree")
        )
        manifest = journal.get_tree_execution_manifest(
            opened.identity.execution_id
        )
        assert manifest.manifest == tree.canonical_manifest()
        assert manifest.manifest_digest == tree.manifest_digest
        assert manifest.authorization["tree_id"] == tree.tree_id
        assert service.validate(opened.identity.execution_id).execution_id == (
            opened.identity.execution_id
        )
        assert len(service.catalog().active_current) == 1
        released = service.release(opened.identity.execution_id)
        assert released.state is TreeDestinationLockState.RELEASED
        assert journal.get_tree_execution(
            opened.identity.execution_id
        ).state is TreeExecutionDurableState.CLOSED
        assert len(service.catalog().entries) == 1
        assert service.catalog().entries[0].category is (
            DurableTreeLockCategory.RELEASED
        )
    finally:
        service.close()
        journal.close()


def test_manifest_and_authorization_mismatch_are_rejected(tmp_path: Path) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "journal.sqlite"))
    try:
        instance = journal.register_process_instance()
        manifest, digest, authorization = _payload("tree")
        with pytest.raises(ValidationError, match="manifest digest"):
            journal.create_tree_execution(
                process_instance_id=instance.instance_id,
                workspace_id="ws",
                reference_id="ref-1",
                workspace_revision_id="ws-rev",
                analysis_id="analysis-1",
                tree_id="tree-fake",
                manifest_digest="0" * 64,
                authorization_id=str(authorization["authorization_id"]),
                direction="MASTER_TO_REFERENCE",
                root_relative_path="tree",
                source_root_id="master",
                source_root_path="/tmp/master",
                destination_root_id="ref-1",
                destination_root_path="/tmp/ref",
                rules_revision_id="rules-1",
                master_capture_id="master-capture",
                reference_capture_id="reference-capture",
                manifest=manifest,
                authorization=authorization,
                normalized_destination_path="/tmp/ref/tree",
            )
        bad_auth = dict(authorization)
        bad_auth["tree_id"] = "another-tree"
        with pytest.raises(ValidationError, match="authorization snapshot"):
            journal.create_tree_execution(
                process_instance_id=instance.instance_id,
                workspace_id="ws",
                reference_id="ref-1",
                workspace_revision_id="ws-rev",
                analysis_id="analysis-1",
                tree_id="tree-fake",
                manifest_digest=digest,
                authorization_id=str(authorization["authorization_id"]),
                direction="MASTER_TO_REFERENCE",
                root_relative_path="tree",
                source_root_id="master",
                source_root_path="/tmp/master",
                destination_root_id="ref-1",
                destination_root_path="/tmp/ref",
                rules_revision_id="rules-1",
                master_capture_id="master-capture",
                reference_capture_id="reference-capture",
                manifest=manifest,
                authorization=bad_auth,
                normalized_destination_path="/tmp/ref/tree",
            )
        assert journal.list_tree_executions() == ()
        assert journal.list_tree_destination_locks() == ()
    finally:
        journal.close()


def test_equal_hierarchical_and_parent_destinations_conflict(tmp_path: Path) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "journal.sqlite"))
    try:
        instance = journal.register_process_instance()
        first = _create_fake(
            journal, instance.instance_id, "tree/a",
            destination_root_path=str(tmp_path / "ref"),
        )
        with pytest.raises(Conflict, match="already locked"):
            _create_fake(
                journal, instance.instance_id, "tree/a",
                destination_root_path=str(tmp_path / "ref"),
            )
        with pytest.raises(Conflict, match="overlaps"):
            _create_fake(
                journal, instance.instance_id, "tree/a/sub",
                destination_root_path=str(tmp_path / "ref"),
            )
        with pytest.raises(Conflict, match="overlaps"):
            _create_fake(
                journal, instance.instance_id, "tree",
                destination_root_path=str(tmp_path / "ref"),
            )
        sibling = _create_fake(
            journal, instance.instance_id, "tree/b",
            destination_root_path=str(tmp_path / "ref"),
        )
        assert sibling.lock.state is TreeDestinationLockState.ACTIVE
        journal.release_tree_destination_lock(
            first.identity.execution_id,
            instance.instance_id,
            first.identity.fencing_token,
        )
    finally:
        journal.close()


def test_fencing_token_increments_and_siblings_coexist(tmp_path: Path) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "journal.sqlite"))
    try:
        instance = journal.register_process_instance()
        first = _create_fake(
            journal, instance.instance_id, "tree/a",
            destination_root_path=str(tmp_path / "ref"),
        )
        assert first.identity.fencing_token == 1
        journal.release_tree_destination_lock(
            first.identity.execution_id,
            instance.instance_id,
            first.identity.fencing_token,
        )
        second = _create_fake(
            journal, instance.instance_id, "tree/a",
            destination_root_path=str(tmp_path / "ref"),
        )
        assert second.identity.fencing_token == 2
        sibling = _create_fake(
            journal, instance.instance_id, "tree/b",
            destination_root_path=str(tmp_path / "ref"),
        )
        assert sibling.identity.fencing_token == 1
    finally:
        journal.close()


def test_wrong_owner_and_fence_are_rejected(tmp_path: Path) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "journal.sqlite"))
    try:
        owner_instance = journal.register_process_instance()
        other_instance = journal.register_process_instance()
        opened = _create_fake(
            journal, owner_instance.instance_id, "tree",
            destination_root_path=str(tmp_path / "ref"),
        )
        execution_id = opened.identity.execution_id
        fence = opened.identity.fencing_token
        with pytest.raises(Conflict):
            journal.renew_tree_execution(
                execution_id, other_instance.instance_id, fence
            )
        with pytest.raises(Conflict):
            journal.renew_tree_execution(
                execution_id, owner_instance.instance_id, fence + 1
            )
        with pytest.raises(Conflict):
            journal.release_tree_destination_lock(
                execution_id, other_instance.instance_id, fence
            )
        with pytest.raises(Conflict):
            journal.release_tree_destination_lock(
                execution_id, owner_instance.instance_id, fence + 1
            )
        renewed = journal.renew_tree_execution(
            execution_id, owner_instance.instance_id, fence
        )
        assert renewed.execution_id == execution_id
        released = journal.release_tree_destination_lock(
            execution_id, owner_instance.instance_id, fence
        )
        assert released.state is TreeDestinationLockState.RELEASED
        assert journal.release_tree_destination_lock(
            execution_id, owner_instance.instance_id, fence
        ).state is TreeDestinationLockState.RELEASED
    finally:
        journal.close()


def test_heartbeat_expiry_requires_review_and_blocks_new_execution(
    tmp_path: Path,
) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "journal.sqlite"))
    try:
        instance = journal.register_process_instance()
        opened = _create_fake(
            journal, instance.instance_id, "tree",
            destination_root_path=str(tmp_path / "ref"),
        )
        execution_id = opened.identity.execution_id
        journal.heartbeat_process_instance(instance.instance_id)
        assert journal.renew_tree_execution(
            execution_id, instance.instance_id, opened.identity.fencing_token
        ).execution_id == execution_id
        future = "2099-01-01T00:00:00+00:00"
        expired = journal.mark_expired_tree_locks(0, now=future)
        assert len(expired) == 1
        assert expired[0].state is TreeDestinationLockState.RECOVERY_REQUIRED
        assert journal.get_tree_execution(execution_id).recovery_state is (
            TreeRecoveryState.REVIEW_REQUIRED
        )
        with pytest.raises(Conflict):
            journal.validate_tree_execution_authority(
                execution_id, instance.instance_id,
                opened.identity.fencing_token,
            )
        with pytest.raises(Conflict):
            _create_fake(
                journal, instance.instance_id, "tree",
                destination_root_path=str(tmp_path / "ref"),
            )
        with pytest.raises(Conflict):
            journal.release_tree_destination_lock(
                execution_id, instance.instance_id,
                opened.identity.fencing_token,
            )
    finally:
        journal.close()


def test_catalog_reconstructs_and_blocks_reservations(tmp_path: Path) -> None:
    tree, journal = _real_tree(tmp_path)
    locker = LocalDestinationFileLocker(str(tmp_path / "locks"))
    service = DurableTreeExecutionService(journal, locker)
    foreign_instance = journal.register_process_instance()
    released_instance = journal.register_process_instance()
    try:
        current = service.open_execution(tree, workspace_revision_id="ws-rev")
        foreign = _create_fake(
            journal, foreign_instance.instance_id, "other/tree",
            destination_root_path=str(tmp_path / "ref"),
            tree_id="tree-foreign",
        )
        released = _create_fake(
            journal, released_instance.instance_id, "released/tree",
            destination_root_path=str(tmp_path / "ref"),
            tree_id="tree-released",
        )
        journal.release_tree_destination_lock(
            released.identity.execution_id,
            released_instance.instance_id,
            released.identity.fencing_token,
        )
        catalog = service.catalog()
        assert len(catalog.active_current) == 1
        assert len(catalog.active_foreign) == 1
        assert len(catalog.by_category(DurableTreeLockCategory.RELEASED)) == 1
        assert catalog.blocked_paths == tuple(sorted({
            current.lock.normalized_path,
            foreign.lock.normalized_path,
        }))
        registry = TargetReservationRegistry()
        installed = catalog.install_blocked_reservations(registry)
        assert set(installed) == set(catalog.blocked_paths)
        other_owner = registry.new_owner()
        for path in catalog.blocked_paths:
            assert registry.claim(path, other_owner) is False
        assert registry.claim(
            normalize_destination_path(str(tmp_path / "ref" / "free")),
            other_owner,
        ) is True
    finally:
        service.close()
        journal.close()


def test_inconsistent_lock_is_reported(tmp_path: Path) -> None:
    journal = SqliteOperationEvidenceStore(str(tmp_path / "journal.sqlite"))
    instance = journal.register_process_instance()
    locker = LocalDestinationFileLocker(str(tmp_path / "locks"))
    service = DurableTreeExecutionService(journal, locker)
    try:
        opened = _create_fake(
            journal, instance.instance_id, "tree",
            destination_root_path=str(tmp_path / "ref"),
        )
        connection = sqlite3.connect(str(tmp_path / "journal.sqlite"))
        try:
            connection.execute(
                "DELETE FROM tree_execution_manifest WHERE execution_id = ?",
                (opened.identity.execution_id,),
            )
            connection.commit()
        finally:
            connection.close()
        catalog = service.catalog()
        assert len(catalog.inconsistent) == 1
        assert "manifest" in catalog.inconsistent[0].reason
    finally:
        service.close()
        journal.close()


def test_os_lock_excludes_a_real_second_process(tmp_path: Path) -> None:
    lock_dir = str(tmp_path / "locks")
    path = str(tmp_path / "ref" / "tree")
    context = multiprocessing.get_context("fork")
    ready = context.Event()
    release = context.Event()
    process = context.Process(
        target=_hold_os_lock, args=(lock_dir, path, ready, release)
    )
    process.start()
    try:
        assert ready.wait(5)
        locker = LocalDestinationFileLocker(lock_dir)
        with pytest.raises(Conflict):
            locker.acquire(path)
    finally:
        release.set()
        process.join(5)
        if process.is_alive():
            process.terminate()
            process.join(5)
    locker = LocalDestinationFileLocker(lock_dir)
    handle = locker.acquire(path)
    handle.release()


def test_os_lock_is_released_when_process_terminates(tmp_path: Path) -> None:
    lock_dir = str(tmp_path / "locks")
    path = str(tmp_path / "ref" / "tree")
    context = multiprocessing.get_context("fork")
    ready = context.Event()
    process = context.Process(
        target=_acquire_and_exit, args=(lock_dir, path, ready)
    )
    process.start()
    assert ready.wait(5)
    process.join(5)
    assert process.exitcode == 0
    locker = LocalDestinationFileLocker(lock_dir)
    handle = locker.acquire(path)
    handle.release()


def test_durable_lock_survives_process_termination_and_blocks_new_execution(
    tmp_path: Path,
) -> None:
    store_path = str(tmp_path / "journal.sqlite")
    root = "tree"
    destination_root = str(tmp_path / "ref")
    context = multiprocessing.get_context("fork")
    ready = context.Event()
    process = context.Process(
        target=_create_durable_and_exit,
        args=(store_path, root, destination_root, ready),
    )
    process.start()
    assert ready.wait(5)
    process.join(5)
    assert process.exitcode == 0
    journal = SqliteOperationEvidenceStore(store_path)
    try:
        locks = journal.list_tree_destination_locks()
        assert len(locks) == 1
        assert locks[0].state is TreeDestinationLockState.ACTIVE
        instance = journal.register_process_instance()
        with pytest.raises(Conflict):
            _create_fake(
                journal, instance.instance_id, root,
                destination_root_path=destination_root,
            )
    finally:
        journal.close()


def test_open_rolls_back_os_handle_if_durable_creation_fails(
    tmp_path: Path,
) -> None:
    tree, journal = _real_tree(tmp_path)
    lock_dir = str(tmp_path / "locks")
    service = DurableTreeExecutionService(
        journal, LocalDestinationFileLocker(lock_dir)
    )
    path = normalize_destination_path(str(tmp_path / "ref" / "tree"))
    try:
        with patch.object(
            journal,
            "create_tree_execution",
            side_effect=RuntimeError("simulated durable failure"),
        ):
            with pytest.raises(RuntimeError, match="durable failure"):
                service.open_execution(tree, workspace_revision_id="ws-rev")
        locker = LocalDestinationFileLocker(lock_dir)
        handle = locker.acquire(path)
        handle.release()
        assert service._authorities == {}
    finally:
        service.close()
        journal.close()


def test_release_failure_keeps_os_handle_until_retry(tmp_path: Path) -> None:
    tree, journal = _real_tree(tmp_path)
    lock_dir = str(tmp_path / "locks")
    service = DurableTreeExecutionService(
        journal, LocalDestinationFileLocker(lock_dir)
    )
    opened = service.open_execution(tree, workspace_revision_id="ws-rev")
    path = opened.lock.normalized_path
    try:
        with patch.object(
            journal,
            "release_tree_destination_lock",
            side_effect=RuntimeError("simulated release failure"),
        ):
            with pytest.raises(RuntimeError, match="release failure"):
                service.release(opened.identity.execution_id)
        locker = LocalDestinationFileLocker(lock_dir)
        with pytest.raises(Conflict):
            locker.acquire(path)
        service.release(opened.identity.execution_id)
        handle = locker.acquire(path)
        handle.release()
    finally:
        service.close()
        journal.close()

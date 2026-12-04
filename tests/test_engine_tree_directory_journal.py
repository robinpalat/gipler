"""Durable directory intent/result and session integration tests."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from gipler_engine.application.analysis.capture import InventoryCaptureService
from gipler_engine.application.operations.target_reservations import (
    TargetReservationRegistry,
)
from gipler_engine.application.operations.tree_authorization import (
    TreeOperationAuthorizationService,
)
from gipler_engine.application.operations.tree_durable import (
    DurableTreeExecutionService,
)
from gipler_engine.application.operations.tree_execution_session import (
    TreeExecutionSession,
)
from gipler_engine.application.operations.tree_revalidation import (
    TreeRevalidationService,
)
from gipler_engine.application.operations.tree_structure import (
    DirectoryJournalError,
    TreeStructureCreationService,
)
from gipler_engine.contracts.directory_creation import (
    DirectoryCreationError,
    DirectoryPreparation,
)
from gipler_engine.contracts.tree_durable import (
    TreeDirectoryCleanupState,
    TreeDirectoryEffectState,
    TreeDirectoryUnitState,
    TreeDirectoryVerificationState,
    TreeExecutionDurableState,
)
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationRootState,
    TreeExecutionSessionStatus,
)
from gipler_engine.infrastructure.filesystem.inventory_reader import (
    LocalInventoryReader,
)
from gipler_engine.infrastructure.persistence.destination_lock import (
    LocalDestinationFileLocker,
)
from gipler_engine.infrastructure.persistence.evidence_store import (
    SqliteOperationEvidenceStore,
)
from gipler_engine.infrastructure.publishing.directory_creator import (
    SafeDirectoryCreator,
)

from .test_engine_tree_file_bridge import _tree_setup


class FailingJournal:
    def __init__(self, base, method: str, *, after: bool = False) -> None:
        self.base = base
        self.method = method
        self.after = after

    def __getattr__(self, name):
        return getattr(self.base, name)

    def _call(self, name, *args, **kwargs):
        if name == self.method:
            if self.after:
                result = getattr(self.base, name)(*args, **kwargs)
                raise RuntimeError(f"simulated journal failure after {name}")
            raise RuntimeError(f"simulated journal failure before {name}")
        return getattr(self.base, name)(*args, **kwargs)

    def record_tree_directory_intent(self, *args, **kwargs):
        return self._call("record_tree_directory_intent", *args, **kwargs)

    def record_tree_directory_observed(self, *args, **kwargs):
        return self._call("record_tree_directory_observed", *args, **kwargs)

    def confirm_tree_directory(self, *args, **kwargs):
        return self._call("confirm_tree_directory", *args, **kwargs)

    def record_tree_directory_failure(self, *args, **kwargs):
        return self._call("record_tree_directory_failure", *args, **kwargs)

    def record_tree_directory_cleanup_intent(self, *args, **kwargs):
        return self._call("record_tree_directory_cleanup_intent", *args, **kwargs)

    def record_tree_directory_cleanup_result(self, *args, **kwargs):
        return self._call("record_tree_directory_cleanup_result", *args, **kwargs)


def _setup(tmp_path: Path, *, empty: bool = False):
    (
        _master, _reference, plan_store, plan, _auth, registry, _owner,
        _root_path, journal, _bridge,
    ) = _tree_setup(
        tmp_path,
        relative="tree/dir/file.txt",
        empty_dirs=("tree/empty",) if empty else (),
    )
    tree = plan_store.get_tree(plan.tree_id)
    registry.release(str(tmp_path / "ref" / "tree"), _owner)
    owner = registry.new_owner()
    assert registry.reserve_subtree(str(tmp_path / "ref" / "tree"), owner)
    locker = LocalDestinationFileLocker(str(tmp_path / "locks"))
    durable = DurableTreeExecutionService(journal, locker)
    opened = durable.open_execution(tree, workspace_revision_id="ws-rev")
    structure = TreeStructureCreationService(SafeDirectoryCreator(), registry)
    return (
        tree, journal, durable, opened, structure, owner, registry, tmp_path,
    )


def _create_structure(tree, journal, opened, structure, owner, *, use_journal=True):
    return structure.create_structure(
        tree,
        owner,
        journal=journal if use_journal else None,
        execution_id=opened.identity.execution_id,
        process_instance_id=opened.identity.process_instance_id,
        fencing_token=opened.identity.fencing_token,
    )


def _release(durable, opened) -> None:
    try:
        durable.release(opened.identity.execution_id)
    except Exception:
        durable.close()


def test_root_structural_and_successful_units_are_durable(tmp_path: Path) -> None:
    tree, journal, durable, opened, structure, owner, registry, _tmp = _setup(
        tmp_path, empty=True
    )
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.completed is True
        units = {
            item.relative_path: item
            for item in journal.list_tree_directory_units(
                opened.identity.execution_id
            )
        }
        assert set(units) == {"tree", "tree/dir", "tree/empty"}
        assert units["tree"].role == "ROOT"
        assert units["tree/dir"].role == "STRUCTURAL_DIRECTORY"
        assert units["tree/empty"].role == "EMPTY_DIRECTORY"
        for unit in units.values():
            assert unit.intent_state.value == "RECORDED"
            assert unit.state is TreeDirectoryUnitState.CONFIRMED
            assert unit.effect_state is TreeDirectoryEffectState.OBSERVED
            assert unit.verification_state is TreeDirectoryVerificationState.VALID
            assert unit.cleanup_state is TreeDirectoryCleanupState.NOT_REQUIRED
            assert unit.device > 0 and unit.inode > 0
            assert unit.intent_at
            assert unit.observed_at
            assert unit.confirmed_at
        tree_unit = units["tree"]
        directory_unit = units["tree/dir"]
        assert tree_unit.intent_at <= tree_unit.observed_at <= tree_unit.confirmed_at
        assert directory_unit.intent_at <= directory_unit.observed_at <= (
            directory_unit.confirmed_at
        )
        assert (tmp_path / "ref" / "tree" / "dir" / "file.txt").exists() is False
        assert (tmp_path / "ref" / "tree" / "dir").is_dir()
    finally:
        _release(durable, opened)
        journal.close()


def test_intent_failure_before_mkdir_has_no_physical_effect(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, structure, owner, _registry, _tmp = _setup(
        tmp_path
    )
    failing = FailingJournal(journal, "record_tree_directory_intent")
    try:
        with pytest.raises(DirectoryJournalError):
            _create_structure(tree, failing, opened, structure, owner)
        assert not (tmp_path / "ref" / "tree").exists()
        assert journal.list_tree_directory_units(
            opened.identity.execution_id
        ) == ()
    finally:
        _release(durable, opened)
        journal.close()


def test_observation_failure_after_mkdir_is_ambiguous(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, structure, owner, _registry, _tmp = _setup(
        tmp_path
    )
    failing = FailingJournal(
        journal, "record_tree_directory_observed", after=False
    )
    try:
        with pytest.raises(DirectoryJournalError):
            _create_structure(tree, failing, opened, structure, owner)
        assert (tmp_path / "ref" / "tree").is_dir()
        units = journal.list_tree_directory_units(
            opened.identity.execution_id
        )
        assert len(units) == 1
        assert units[0].state is TreeDirectoryUnitState.INTENT_RECORDED
        assert units[0].effect_state is TreeDirectoryEffectState.NOT_OBSERVED
    finally:
        _release(durable, opened)
        journal.close()


def test_confirmation_failure_after_observation_is_not_confirmed(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, structure, owner, _registry, _tmp = _setup(
        tmp_path
    )
    failing = FailingJournal(journal, "confirm_tree_directory")
    try:
        with pytest.raises(DirectoryJournalError):
            _create_structure(tree, failing, opened, structure, owner)
        assert (tmp_path / "ref" / "tree").is_dir()
        units = journal.list_tree_directory_units(
            opened.identity.execution_id
        )
        assert len(units) == 1
        assert units[0].state is TreeDirectoryUnitState.EFFECT_OBSERVED
        assert units[0].effect_state is TreeDirectoryEffectState.OBSERVED
        assert units[0].verification_state is (
            TreeDirectoryVerificationState.PENDING
        )
    finally:
        _release(durable, opened)
        journal.close()


def test_ambiguous_physical_creation_is_not_adopted_or_deleted(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, _structure, owner, _registry, _tmp = _setup(
        tmp_path
    )
    base = SafeDirectoryCreator()

    class CreatedThenFail:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            preparation = base.prepare_directory(
                root, path, cancellation=cancellation,
                expected_identities=expected_identities,
            )
            if path == "tree/dir":
                raise DirectoryCreationError(
                    preparation, "simulated post-create failure",
                    code="FAILED",
                )
            return preparation

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return base.cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(CreatedThenFail(), _registry)
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.completed is False
        assert result.cleanup_complete is False
        assert (tmp_path / "ref" / "tree").is_dir()
        assert (tmp_path / "ref" / "tree" / "dir").is_dir()
        units = {
            item.relative_path: item
            for item in journal.list_tree_directory_units(
                opened.identity.execution_id
            )
        }
        assert units["tree"].state is TreeDirectoryUnitState.CONFIRMED
        assert units["tree/dir"].state in {
            TreeDirectoryUnitState.AMBIGUOUS,
            TreeDirectoryUnitState.RECONCILIATION_REQUIRED,
        }
        assert units["tree"].cleanup_state in {
            TreeDirectoryCleanupState.NOT_REQUIRED,
            TreeDirectoryCleanupState.CLEANUP_INTENT_RECORDED,
        }
    finally:
        _release(durable, opened)
        journal.close()


def test_cleanup_intent_failure_prevents_removal(tmp_path: Path) -> None:
    tree, journal, durable, opened, _structure, owner, registry, _tmp = _setup(
        tmp_path
    )
    base = SafeDirectoryCreator()

    class FailSecond:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            if path == "tree/dir":
                raise DirectoryCreationError(
                    DirectoryPreparation(str(root), path, "", {}),
                    "simulated failure", code="FAILED",
                )
            return base.prepare_directory(
                root, path, cancellation=cancellation,
                expected_identities=expected_identities,
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return base.cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(FailSecond(), registry)
    failing = FailingJournal(
        journal, "record_tree_directory_cleanup_intent"
    )
    try:
        result = _create_structure(tree, failing, opened, structure, owner)
        assert result.completed is False
        assert result.cleanup_complete is False
        assert (tmp_path / "ref" / "tree").is_dir()
        root_unit = next(
            item for item in journal.list_tree_directory_units(
                opened.identity.execution_id
            )
            if item.relative_path == "tree"
        )
        assert root_unit.cleanup_state is (
            TreeDirectoryCleanupState.NOT_REQUIRED
        )
    finally:
        _release(durable, opened)
        journal.close()


def test_cleanup_result_failure_after_removal_is_ambiguous(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, _structure, owner, registry, _tmp = _setup(
        tmp_path
    )
    base = SafeDirectoryCreator()

    class FailSecond:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            if path == "tree/dir":
                raise DirectoryCreationError(
                    DirectoryPreparation(str(root), path, "", {}),
                    "simulated failure", code="FAILED",
                )
            return base.prepare_directory(
                root, path, cancellation=cancellation,
                expected_identities=expected_identities,
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return base.cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(FailSecond(), registry)
    failing = FailingJournal(
        journal, "record_tree_directory_cleanup_result"
    )
    try:
        result = _create_structure(tree, failing, opened, structure, owner)
        assert result.completed is False
        assert result.cleanup_complete is False
        assert not (tmp_path / "ref" / "tree").exists()
        root_unit = next(
            item for item in journal.list_tree_directory_units(
                opened.identity.execution_id
            )
            if item.relative_path == "tree"
        )
        assert root_unit.cleanup_state is (
            TreeDirectoryCleanupState.CLEANUP_INTENT_RECORDED
        )
    finally:
        _release(durable, opened)
        journal.close()


def test_cleanup_rejects_nonempty_or_changed_directory(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, _structure, owner, registry, _tmp = _setup(
        tmp_path
    )
    base = SafeDirectoryCreator()
    marker = tmp_path / "ref" / "tree" / "external.txt"

    class AddExternalAfterRoot:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            preparation = base.prepare_directory(
                root, path, cancellation=cancellation,
                expected_identities=expected_identities,
            )
            if path == "tree":
                marker.write_text("external", encoding="utf-8")
                return preparation
            raise DirectoryCreationError(
                DirectoryPreparation(str(root), path, "", {}),
                "simulated failure", code="FAILED",
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return base.cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(AddExternalAfterRoot(), registry)
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.cleanup_complete is False
        assert marker.read_text(encoding="utf-8") == "external"
        root_unit = next(
            item for item in journal.list_tree_directory_units(
                opened.identity.execution_id
            )
            if item.relative_path == "tree"
        )
        assert root_unit.cleanup_state in {
            TreeDirectoryCleanupState.CLEANUP_FAILED,
            TreeDirectoryCleanupState.CLEANUP_AMBIGUOUS,
        }
    finally:
        _release(durable, opened)
        journal.close()


def test_cancellation_records_intent_and_cleanup(tmp_path: Path) -> None:
    tree, journal, durable, opened, structure, owner, _registry, _tmp = _setup(
        tmp_path
    )

    class CancelAfterFirst:
        def __init__(self):
            self.calls = 0
            self.cancelled = False

        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            self.calls += 1
            if self.calls == 2:
                self.cancelled = True
                raise DirectoryCreationError(
                    DirectoryPreparation(str(root), path, "", {}),
                    "simulated cancellation", cancelled=True,
                    code="CANCELLED",
                )
            return SafeDirectoryCreator().prepare_directory(
                root, path, cancellation=cancellation,
                expected_identities=expected_identities,
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return SafeDirectoryCreator().cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(CancelAfterFirst(), _registry)
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.cancelled is True
        assert result.completed is False
        assert not (tmp_path / "ref" / "tree").exists()
        units = journal.list_tree_directory_units(
            opened.identity.execution_id
        )
        assert len(units) == 2
        assert any(
            item.cleanup_state is TreeDirectoryCleanupState.CLEANED_CONFIRMED
            for item in units
        )
    finally:
        _release(durable, opened)
        journal.close()


def test_session_uses_durable_execution_and_updates_expectation_after_journal(
    tmp_path: Path,
) -> None:
    (
        _master, _reference, plan_store, plan, _auth, registry, _owner,
        root_path, journal, _bridge,
    ) = _tree_setup(tmp_path, relative="tree/dir/file.txt")
    registry.release(str(root_path), _owner)
    tree = plan_store.get_tree(plan.tree_id)
    revalidation = TreeRevalidationService(
        plan_store, InventoryCaptureService(LocalInventoryReader())
    )
    locker = LocalDestinationFileLocker(str(tmp_path / "locks"))
    durable = DurableTreeExecutionService(journal, locker)
    structure = TreeStructureCreationService(SafeDirectoryCreator(), registry)
    session = TreeExecutionSession.create(
        store=plan_store,
        reservations=registry,
        authorization=TreeOperationAuthorizationService(plan_store),
        revalidation=revalidation,
        tree_id=tree.tree_id,
        expected_digest=tree.manifest_digest,
        structure=structure,
        durable_service=durable,
        workspace_revision_id="ws-rev",
    )
    try:
        assert session.start() is True
        result = session.create_structure()
        assert result.completed is True
        assert session.status is TreeExecutionSessionStatus.RUNNING
        assert session.durable_execution is not None
        assert session.expectation.root_state is TreeDestinationRootState.PRESENT
        execution_id = session.durable_execution.identity.execution_id
        units = journal.list_tree_directory_units(execution_id)
        assert {item.relative_path for item in units} == {"tree", "tree/dir"}
        assert all(item.state is TreeDirectoryUnitState.CONFIRMED for item in units)
        durable.release(execution_id)
    finally:
        session.close()
        journal.close()


def test_physical_failure_after_intent_has_no_directory(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, _structure, owner, registry, _tmp = _setup(
        tmp_path
    )

    class AlwaysFail:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            raise DirectoryCreationError(
                DirectoryPreparation(str(root), path, "", {}),
                "simulated pre-effect failure", code="FAILED",
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return SafeDirectoryCreator().cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(AlwaysFail(), registry)
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.completed is False
        assert not (tmp_path / "ref" / "tree").exists()
        unit = journal.list_tree_directory_units(
            opened.identity.execution_id
        )[0]
        assert unit.relative_path == "tree"
        assert unit.intent_state.value == "RECORDED"
        assert unit.state is TreeDirectoryUnitState.AMBIGUOUS
        assert unit.effect_state is TreeDirectoryEffectState.AMBIGUOUS
        assert unit.verification_state is (
            TreeDirectoryVerificationState.AMBIGUOUS
        )
    finally:
        _release(durable, opened)
        journal.close()


def test_lost_authority_prevents_directory_effect(tmp_path: Path) -> None:
    tree, journal, durable, opened, structure, owner, _registry, _tmp = _setup(
        tmp_path
    )
    try:
        durable.release(opened.identity.execution_id)
        with pytest.raises(DirectoryJournalError):
            _create_structure(tree, journal, opened, structure, owner)
        assert not (tmp_path / "ref" / "tree").exists()
        assert journal.list_tree_directory_units(
            opened.identity.execution_id
        ) == ()
    finally:
        durable.close()
        journal.close()


def test_cleanup_identity_change_is_not_declared_cleaned(tmp_path: Path) -> None:
    tree, journal, durable, opened, _structure, owner, registry, _tmp = _setup(
        tmp_path
    )
    base = SafeDirectoryCreator()

    class ReplaceRootThenFail:
        def prepare_directory(self, root, path, *, cancellation=None,
                              expected_identities=None):
            if path == "tree/dir":
                root_path = tmp_path / "ref" / "tree"
                root_path.rmdir()
                root_path.mkdir()
                raise DirectoryCreationError(
                    DirectoryPreparation(str(root), path, "", {}),
                    "simulated failure after root identity change",
                    code="FAILED",
                )
            return base.prepare_directory(
                root, path, cancellation=cancellation,
                expected_identities=expected_identities,
            )

        def cleanup(self, preparation, *, in_use=None, cancellation=None):
            return base.cleanup(
                preparation, in_use=in_use, cancellation=cancellation
            )

    structure = TreeStructureCreationService(ReplaceRootThenFail(), registry)
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.cleanup_complete is False
        assert (tmp_path / "ref" / "tree").is_dir()
        root_unit = next(
            item for item in journal.list_tree_directory_units(
                opened.identity.execution_id
            )
            if item.relative_path == "tree"
        )
        assert root_unit.cleanup_state in {
            TreeDirectoryCleanupState.CLEANUP_FAILED,
            TreeDirectoryCleanupState.CLEANUP_AMBIGUOUS,
        }
    finally:
        _release(durable, opened)
        journal.close()


def test_journal_records_allow_filesystem_divergence_detection(
    tmp_path: Path,
) -> None:
    tree, journal, durable, opened, structure, owner, _registry, _tmp = _setup(
        tmp_path
    )
    try:
        result = _create_structure(tree, journal, opened, structure, owner)
        assert result.completed is True
        root_path = tmp_path / "ref" / "tree"
        (root_path / "dir").rmdir()
        root_path.rmdir()
        units = journal.list_tree_directory_units(
            opened.identity.execution_id
        )
        assert all(item.state is TreeDirectoryUnitState.CONFIRMED for item in units)
        assert not root_path.exists()
        assert any(item.relative_path == "tree" for item in units)
        assert any(item.relative_path == "tree/dir" for item in units)
    finally:
        _release(durable, opened)
        journal.close()

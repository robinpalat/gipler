"""Unit tests for session status and destination-expectation contracts."""
from __future__ import annotations

from dataclasses import replace

import pytest

from gipler_engine.domain.inventory.entries import EntryKind
from gipler_engine.domain.operations.plan import OperationDirection
from gipler_engine.domain.operations.tree import TreeElementRole
from gipler_engine.domain.operations.tree_session import (
    TreeDestinationExpectation,
    TreeDestinationRootState,
    TreeEvidenceReference,
    TreeEvidenceState,
    TreeExecutionSessionStatus,
    TreeExpectedDirectory,
    TreeExpectedFile,
    TreeExpectedPathState,
    TreePhysicalIdentity,
    TreeUncertainEffect,
)
from gipler_engine.domain.shared.ids import (
    AnalysisId,
    OperationId,
    ReferenceId,
    RootId,
    WorkspaceId,
)
from gipler_engine.domain.shared.paths import RelativePath


DIGEST = "a" * 64
SHA = "b" * 64


def _initial() -> TreeDestinationExpectation:
    return TreeDestinationExpectation.initial(
        tree_id="tree-1",
        manifest_digest=DIGEST,
        authorization_id="auth-1",
        workspace_id=WorkspaceId("ws"),
        reference_id=ReferenceId("ref-1"),
        analysis_id=AnalysisId("analysis-1"),
        direction=OperationDirection.MASTER_TO_REFERENCE,
        source_root_id=RootId("master"),
        destination_root_id=RootId("ref-1"),
        source_root_path="/master",
        destination_root_path="/ref",
        root_relative_path=RelativePath("tree"),
    )


def _dir(path: str, role=TreeElementRole.STRUCTURAL_DIRECTORY) -> TreeExpectedDirectory:
    return TreeExpectedDirectory(
        relative_path=RelativePath(path),
        role=role,
        identity=TreePhysicalIdentity(1, 2),
        evidence=TreeEvidenceReference(
            TreeEvidenceState.SESSION_VERIFIED, detail="created in session"
        ),
    )


def _file(path: str, operation_id: str = "op-1") -> TreeExpectedFile:
    return TreeExpectedFile(
        relative_path=RelativePath(path),
        sha256=SHA,
        operation_id=OperationId(operation_id),
        identity=TreePhysicalIdentity(3, 4),
        evidence=TreeEvidenceReference(
            TreeEvidenceState.JOURNAL_RECORDED,
            intent_id="intent-1",
            phase="PUBLISHED",
        ),
    )


def test_session_status_values_are_stable() -> None:
    assert {item.value for item in TreeExecutionSessionStatus} == {
        "CREATED", "RUNNING", "CANCELLING", "CLOSED", "FAILED", "PARTIAL",
        "RECONCILIATION_REQUIRED",
    }


def test_initial_expectation_has_absent_root() -> None:
    expectation = _initial()
    assert expectation.root_state is TreeDestinationRootState.ABSENT
    assert expectation.root_identity is None
    assert expectation.expected_directories == ()
    assert expectation.expected_files == ()
    assert expectation.uncertain_effects == ()
    assert expectation.path_state("tree") is TreeExpectedPathState.ROOT_ABSENT
    assert expectation.path_state("tree/missing") is TreeExpectedPathState.ABSENT


def test_registers_root_directories_files_and_empty_dirs() -> None:
    expectation = (
        _initial()
        .with_root_present(
            TreePhysicalIdentity(10, 11),
            TreeEvidenceReference(
                TreeEvidenceState.SESSION_VERIFIED, detail="root created"
            ),
        )
        .with_directory(_dir("tree/dir"))
        .with_directory(_dir("tree/empty", TreeElementRole.EMPTY_DIRECTORY))
        .with_file(_file("tree/dir/a.txt"))
    )
    assert expectation.root_state is TreeDestinationRootState.PRESENT
    assert expectation.root_identity == TreePhysicalIdentity(10, 11)
    assert expectation.path_state("tree") is TreeExpectedPathState.ROOT_PRESENT
    assert expectation.path_state("tree/dir") is TreeExpectedPathState.DIRECTORY
    assert expectation.path_state("tree/dir/a.txt") is TreeExpectedPathState.FILE
    assert expectation.path_state("tree/empty") is TreeExpectedPathState.DIRECTORY
    assert expectation.path_state("tree/other") is TreeExpectedPathState.ABSENT
    assert len(expectation.verified_effects) == 3


def test_uncertain_effect_is_distinct_from_verified_effect() -> None:
    expectation = (
        _initial()
        .with_root_present()
        .with_file(_file("tree/file.txt"))
        .with_uncertain_effect(TreeUncertainEffect(
            RelativePath("tree/unknown.txt"),
            EntryKind.FILE,
            "publication evidence incomplete",
        ))
    )
    assert expectation.path_state("tree/unknown.txt") is TreeExpectedPathState.UNCERTAIN
    with pytest.raises(ValueError):
        expectation.with_file(_file("tree/unknown.txt"))
    with pytest.raises(ValueError):
        expectation.with_uncertain_effect(TreeUncertainEffect(
            RelativePath("tree/file.txt"), EntryKind.FILE, "conflict"
        ))


def test_duplicate_and_type_conflicts_are_rejected() -> None:
    expectation = _initial().with_root_present().with_directory(_dir("tree/a"))
    with pytest.raises(ValueError):
        expectation.with_directory(_dir("tree/a"))
    with pytest.raises(ValueError):
        expectation.with_file(_file("tree/a"))

    file_parent = _initial().with_root_present().with_file(_file("tree/a"))
    with pytest.raises(ValueError):
        file_parent.with_directory(_dir("tree/a/b"))


def test_missing_parent_is_rejected() -> None:
    expectation = _initial().with_root_present()
    with pytest.raises(ValueError):
        expectation.with_directory(_dir("tree/a/b"))
    with pytest.raises(ValueError):
        expectation.with_file(_file("tree/a/b.txt"))


@pytest.mark.parametrize("path", ("", "/absolute", "../outside", "tree/../outside"))
def test_invalid_relative_paths_are_rejected(path: str) -> None:
    with pytest.raises(ValueError):
        TreeExpectedDirectory(
            relative_path=path,
            role=TreeElementRole.STRUCTURAL_DIRECTORY,
        )
    with pytest.raises(ValueError):
        TreeExpectedFile(
            relative_path=path,
            sha256=SHA,
            operation_id=OperationId("op-1"),
        )


def test_invalid_hash_identity_ids_and_roots_are_rejected() -> None:
    with pytest.raises(ValueError):
        TreeExpectedFile(
            relative_path=RelativePath("tree/a.txt"),
            sha256="not-a-hash",
            operation_id=OperationId("op-1"),
        )
    with pytest.raises(ValueError):
        TreePhysicalIdentity(-1, 2)
    with pytest.raises(ValueError):
        TreeExpectedFile(
            relative_path=RelativePath("tree/a.txt"),
            sha256=SHA,
            operation_id=OperationId(""),
        )
    with pytest.raises(ValueError):
        TreeDestinationExpectation.initial(
            tree_id="",
            manifest_digest=DIGEST,
            authorization_id="auth-1",
            workspace_id=WorkspaceId("ws"),
            reference_id=ReferenceId("ref-1"),
            analysis_id=AnalysisId("analysis-1"),
            direction=OperationDirection.MASTER_TO_REFERENCE,
            source_root_id=RootId("master"),
            destination_root_id=RootId("ref-1"),
            source_root_path="/master",
            destination_root_path="/ref",
            root_relative_path=RelativePath("tree"),
        )
    with pytest.raises(ValueError):
        TreeDestinationExpectation.initial(
            tree_id="tree-1",
            manifest_digest=DIGEST,
            authorization_id="auth-1",
            workspace_id=WorkspaceId("ws"),
            reference_id=ReferenceId("ref-1"),
            analysis_id=AnalysisId("analysis-1"),
            direction=OperationDirection.MASTER_TO_REFERENCE,
            source_root_id=RootId("master"),
            destination_root_id=RootId("ref-1"),
            source_root_path="relative-master",
            destination_root_path="/ref",
            root_relative_path=RelativePath("tree"),
        )


def test_root_transition_is_single_and_requires_absent_root() -> None:
    expectation = _initial()
    present = expectation.with_root_present()
    assert present.root_state is TreeDestinationRootState.PRESENT
    with pytest.raises(ValueError):
        present.with_root_present()


def test_absent_root_rejects_effects_and_unknown_root_rejects_verified_effects() -> None:
    with pytest.raises(ValueError):
        _initial().with_directory(_dir("tree/a"))
    with pytest.raises(ValueError):
        replace(
            _initial(),
            root_state=TreeDestinationRootState.UNKNOWN,
            expected_directories=(_dir("tree/a"),),
        )


def test_canonical_representation_is_deterministic_and_immutable() -> None:
    base = _initial().with_root_present()
    first = (
        base.with_directory(_dir("tree/z"))
        .with_directory(_dir("tree/a"))
        .with_file(_file("tree/a/f.txt"))
    )
    second = (
        base.with_directory(_dir("tree/a"))
        .with_directory(_dir("tree/z"))
        .with_file(_file("tree/a/f.txt"))
    )
    assert first.canonical() == second.canonical()
    before = base.canonical()
    _ = base.with_directory(_dir("tree/other"))
    assert base.canonical() == before


def test_evidence_distinguishes_session_journal_and_insufficient() -> None:
    session = TreeEvidenceReference(
        TreeEvidenceState.SESSION_VERIFIED, detail="available in this process"
    )
    journal = TreeEvidenceReference(
        TreeEvidenceState.JOURNAL_RECORDED,
        intent_id="intent-1",
        phase="PUBLISHED",
    )
    insufficient = TreeEvidenceReference(
        TreeEvidenceState.INSUFFICIENT, detail="journal not confirmed"
    )
    assert session.state is TreeEvidenceState.SESSION_VERIFIED
    assert journal.state is TreeEvidenceState.JOURNAL_RECORDED
    assert insufficient.state is TreeEvidenceState.INSUFFICIENT
    with pytest.raises(ValueError):
        TreeEvidenceReference(TreeEvidenceState.JOURNAL_RECORDED)
    with pytest.raises(ValueError):
        TreeEvidenceReference(TreeEvidenceState.INSUFFICIENT)


def test_hash_and_manifest_digest_are_normalized() -> None:
    expectation = replace(
        _initial(),
        manifest_digest=DIGEST.upper(),
    )
    assert expectation.manifest_digest == DIGEST
    file_entry = TreeExpectedFile(
        relative_path=RelativePath("tree/a.txt"),
        sha256=SHA.upper(),
        operation_id=OperationId("op-1"),
    )
    assert file_entry.sha256 == SHA


def test_root_identity_can_be_unavailable_explicitly() -> None:
    expectation = _initial().with_root_present(identity=None)
    assert expectation.root_state is TreeDestinationRootState.PRESENT
    assert expectation.root_identity is None


def test_unknown_root_is_representable_but_not_a_verified_effect() -> None:
    unknown = replace(_initial(), root_state=TreeDestinationRootState.UNKNOWN)
    assert unknown.path_state("tree") is TreeExpectedPathState.ROOT_UNKNOWN
    with pytest.raises(ValueError):
        replace(
            unknown,
            expected_files=(_file("tree/a.txt"),),
        )

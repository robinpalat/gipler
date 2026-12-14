"""Canonical identity and digest tests for tree recovery reports."""
from __future__ import annotations

import json
from dataclasses import fields, replace

from gipler_engine.contracts.tree_durable import (
    TreeDestinationLockState,
    TreeExecutionDurableState,
    TreeExecutionFinalResultDTO,
    TreeExecutionIdentityDTO,
    TreeFinalReleaseState,
    TreeFinalVerificationState,
    TreeJournalConsistencyState,
    TreeRecoveryState,
)
from gipler_engine.contracts.tree_recovery import (
    TREE_RECOVERY_REPORT_DIGEST_ALGORITHM,
    TREE_RECOVERY_REPORT_FORMAT,
    TreeRecoveryCaptureDTO,
    TreeRecoveryClassification,
    TreeRecoveryDirectoryUnitDTO,
    TreeRecoveryFileUnitDTO,
    TreeRecoveryLockDTO,
    TreeRecoveryObservationState,
    TreeRecoveryReport,
    TreeRecoverySummaryDTO,
    TreeRecoveryUnitClassification,
    canonical_tree_recovery_report,
    tree_recovery_report_digest,
    tree_recovery_report_json,
    verify_tree_recovery_report_digest,
)


def _execution() -> TreeExecutionIdentityDTO:
    return TreeExecutionIdentityDTO(
        execution_id="exec-1",
        process_instance_id="instance-1",
        workspace_id="ws",
        reference_id="ref-1",
        workspace_revision_id="ws-rev",
        analysis_id="analysis-1",
        tree_id="tree-1",
        manifest_digest="a" * 64,
        authorization_id="auth-1",
        direction="MASTER_TO_REFERENCE",
        root_relative_path="tree",
        source_root_id="master",
        source_root_path="/tmp/master",
        source_device=1,
        source_inode=2,
        destination_root_id="reference",
        destination_root_path="/tmp/ref",
        destination_device=3,
        destination_inode=4,
        rules_revision_id="rules-1",
        master_capture_id="master-capture",
        reference_capture_id="reference-capture",
        state=TreeExecutionDurableState.CLOSED,
        recovery_state=TreeRecoveryState.NONE,
        fencing_token=7,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:01:00+00:00",
        heartbeat_at="2026-01-01T00:01:00+00:00",
    )


def _final_result() -> TreeExecutionFinalResultDTO:
    return TreeExecutionFinalResultDTO(
        execution_id="exec-1",
        manifest_digest="a" * 64,
        authorization_id="auth-1",
        direction="MASTER_TO_REFERENCE",
        state="SUCCEEDED",
        verification_state=TreeFinalVerificationState.VALID,
        consistency_state=TreeJournalConsistencyState.VALID,
        release_state=TreeFinalReleaseState.RELEASED,
        result={"z": 1, "a": ["b", None]},
        authorized_count=4,
        confirmed_count=4,
        not_applied_count=0,
        failed_count=0,
        ambiguous_count=0,
        reasons=("clean",),
        uncertainties=(),
        verified_at="2026-01-01T00:01:00+00:00",
        closed_at="2026-01-01T00:02:00+00:00",
        created_at="2026-01-01T00:01:00+00:00",
    )


def _directory() -> TreeRecoveryDirectoryUnitDTO:
    return TreeRecoveryDirectoryUnitDTO(
        relative_path="tree",
        role="ROOT",
        durable_state="CONFIRMED",
        intent_state="RECORDED",
        effect_state="OBSERVED",
        verification_state="VALID",
        cleanup_state="NOT_REQUIRED",
        unit_id="dir-unit-1",
        device=10,
        inode=11,
        mode=0o40755,
        observed_state=TreeRecoveryObservationState.OBSERVED,
        observed_kind="DIRECTORY",
        observed_device=10,
        observed_inode=11,
        classification=TreeRecoveryUnitClassification.CONFIRMED,
        detail="",
        intent_at="2026-01-01T00:00:10+00:00",
        observed_at="2026-01-01T00:00:11+00:00",
        confirmed_at="2026-01-01T00:00:12+00:00",
    )


def _file() -> TreeRecoveryFileUnitDTO:
    return TreeRecoveryFileUnitDTO(
        relative_path="tree/file.txt",
        operation_id="op-1",
        operation_kind="COPY_NEW",
        direction="MASTER_TO_REFERENCE",
        durable_state="CONFIRMED",
        publication_state="PUBLISHED",
        verification_state="VALID",
        unit_id="file-unit-1",
        intent_state="RECORDED",
        individual_intent_id="intent-1",
        individual_status="SUCCEEDED",
        individual_phases=("REVALIDATED", "PUBLISHING", "PUBLISHED", "COMPLETED"),
        individual_evidence=(
            {
                "phase": "PUBLISHED",
                "data": {"published_hash": "b" * 64},
                "created_at": "2026-01-01T00:00:20+00:00",
            },
        ),
        individual_intent={
            "intent_id": "intent-1",
            "tree_unit_id": "file-unit-1",
            "preconditions": {"source_hash": "b" * 64},
        },
        expected_hash="b" * 64,
        published_hash="b" * 64,
        source_device=20,
        source_inode=21,
        destination_device=30,
        destination_inode=31,
        observed_state=TreeRecoveryObservationState.OBSERVED,
        observed_kind="FILE",
        observed_hash="b" * 64,
        observed_device=30,
        observed_inode=31,
        journal_consistency="VALID",
        classification=TreeRecoveryUnitClassification.CONFIRMED,
        detail="",
        intent_at="2026-01-01T00:00:15+00:00",
        published_at="2026-01-01T00:00:20+00:00",
        confirmed_at="2026-01-01T00:00:21+00:00",
    )


def _report() -> TreeRecoveryReport:
    return TreeRecoveryReport(
        execution_id="exec-1",
        workspace_id="ws",
        reference_id="ref-1",
        tree_id="tree-1",
        manifest_digest="a" * 64,
        authorization_id="auth-1",
        direction="MASTER_TO_REFERENCE",
        root_relative_path="tree",
        process_instance_id="instance-1",
        execution_state="CLOSED",
        recovery_state="NONE",
        fencing_token=7,
        inspected_at="2026-01-01T00:03:00+00:00",
        journal_complete=True,
        physical_complete=True,
        manifest={
            "z": 1,
            "a": {"nested": ["x", None]},
        },
        authorization={
            "authorization_id": "auth-1",
            "authorized_element_paths": ["tree", "tree/file.txt"],
        },
        authorization_digest="c" * 64,
        manifest_created_at="2026-01-01T00:00:00+00:00",
        capture=TreeRecoveryCaptureDTO(
            root_id="reference",
            revision_id="capture-rev",
            capture_id="capture-1",
            status="COMPLETE",
            availability="AVAILABLE",
            secure=True,
            errors=(),
            unstable=(),
            started_at="2026-01-01T00:02:30+00:00",
            finished_at="2026-01-01T00:02:40+00:00",
            root_path="/tmp/ref",
            root_device=3,
            root_inode=4,
            normalization="nfc",
        ),
        classifications=(TreeRecoveryClassification.CLEANLY_CLOSED,),
        execution=_execution(),
        final_result=_final_result(),
        lock=TreeRecoveryLockDTO(
            normalized_path="/tmp/ref/tree",
            execution_id="exec-1",
            process_instance_id="instance-1",
            fencing_token=7,
            state="RELEASED",
            acquired_at="2026-01-01T00:00:00+00:00",
            heartbeat_at="2026-01-01T00:01:00+00:00",
            released_at="2026-01-01T00:02:00+00:00",
            lease_expired=False,
            physical_lock_state="UNKNOWN",
            related_locks=(),
            detail="",
        ),
        directories=(_directory(),),
        files=(_file(),),
        root_observed_state=TreeRecoveryObservationState.OBSERVED,
        root_observed_kind="DIRECTORY",
        root_observed_device=10,
        root_observed_inode=11,
        root_classification=TreeRecoveryUnitClassification.CONFIRMED,
        unexpected_paths=(),
        summary=TreeRecoverySummaryDTO(
            directory_total=1,
            file_total=1,
            confirmed=2,
        ),
        uncertainties=(),
        reasons=("clean",),
        journal_error="",
    )


def test_equivalent_reports_have_same_digest_and_json() -> None:
    first = _report()
    second = _report()
    assert first.digest() == second.digest()
    assert first.canonical_json() == second.canonical_json()
    assert first.report_digest == second.report_digest
    assert tree_recovery_report_digest(first) == first.digest()


def test_canonical_payload_includes_every_report_field() -> None:
    report = _report()
    payload = report.canonical_payload()
    assert payload["format"] == TREE_RECOVERY_REPORT_FORMAT
    assert payload["digest_algorithm"] == TREE_RECOVERY_REPORT_DIGEST_ALGORITHM
    assert set(payload["report"]) == {
        item.name for item in fields(TreeRecoveryReport)
    }
    assert payload["report"]["classifications"] == ["CLEANLY_CLOSED"]
    assert payload["report"]["manifest"]["a"]["nested"][1] is None
    assert payload["report"]["capture"]["status"] == "COMPLETE"
    assert payload["report"]["files"][0]["individual_intent"]["intent_id"] == (
        "intent-1"
    )


def test_classification_change_changes_digest() -> None:
    report = _report()
    changed = replace(
        report,
        classifications=(TreeRecoveryClassification.PHYSICAL_DIVERGENCE,),
    )
    assert changed.digest() != report.digest()


def test_file_evidence_change_changes_digest() -> None:
    report = _report()
    file = replace(report.files[0], published_hash="d" * 64)
    changed = replace(report, files=(file,))
    assert changed.digest() != report.digest()

    evidence = (
        {
            "phase": "PUBLISHED",
            "data": {"published_hash": "e" * 64},
            "created_at": "2026-01-01T00:00:20+00:00",
        },
    )
    file = replace(report.files[0], individual_evidence=evidence)
    changed = replace(report, files=(file,))
    assert changed.digest() != report.digest()


def test_physical_identity_change_changes_digest() -> None:
    report = _report()
    directory = replace(report.directories[0], observed_inode=999)
    changed = replace(report, directories=(directory,))
    assert changed.digest() != report.digest()

    file = replace(report.files[0], destination_device=999)
    changed = replace(report, files=(file,))
    assert changed.digest() != report.digest()


def test_uncertainty_divergence_and_unexpected_paths_change_digest() -> None:
    report = _report()
    uncertainty = replace(report, uncertainties=("new uncertainty",))
    divergence = replace(
        report,
        classifications=(
            TreeRecoveryClassification.PHYSICAL_DIVERGENCE,
            TreeRecoveryClassification.REVIEW_REQUIRED,
        ),
    )
    unexpected = replace(
        report, unexpected_paths=("tree/unexpected.txt",)
    )
    digests = {
        report.digest(),
        uncertainty.digest(),
        divergence.digest(),
        unexpected.digest(),
    }
    assert len(digests) == 4


def test_timestamp_change_changes_digest() -> None:
    report = _report()
    changed = replace(report, inspected_at="2026-01-01T00:03:01+00:00")
    assert changed.digest() != report.digest()

    lock_changed = replace(
        report,
        lock=replace(report.lock, heartbeat_at="2026-01-01T00:01:01+00:00"),
    )
    assert lock_changed.digest() != report.digest()


def test_reordering_mapping_keys_does_not_change_digest() -> None:
    report = _report()
    reordered = replace(
        report,
        manifest={
            "a": {"nested": ["x", None]},
            "z": 1,
        },
        authorization={
            "authorized_element_paths": ["tree", "tree/file.txt"],
            "authorization_id": "auth-1",
        },
        files=(
            replace(
                report.files[0],
                individual_intent={
                    "preconditions": {"source_hash": "b" * 64},
                    "tree_unit_id": "file-unit-1",
                    "intent_id": "intent-1",
                },
            ),
        ),
    )
    assert reordered.digest() == report.digest()


def test_canonical_representation_is_reproducible() -> None:
    report = _report()
    first = report.canonical_json()
    second = report.canonical_json()
    assert first == second
    assert json.loads(first) == report.canonical_payload()
    assert tree_recovery_report_json(report) == first
    assert canonical_tree_recovery_report(report) == report.canonical_payload()


def test_verification_rejects_wrong_and_malformed_digests() -> None:
    report = _report()
    assert report.verify_digest(report.digest()) is True
    assert verify_tree_recovery_report_digest(report, report.digest()) is True
    assert report.verify_digest("0" * 64) is False
    assert report.verify_digest("not-a-digest") is False
    assert report.verify_digest("") is False


def test_report_is_not_modified_during_identity_operations() -> None:
    report = _report()
    equivalent = _report()
    canonical_before = report.canonical_json()
    report.canonical_payload()
    report.canonical_json()
    report.digest()
    report.report_digest
    report.verify_digest(report.digest())
    assert report == equivalent
    assert report.canonical_json() == canonical_before


def test_none_enums_empty_collections_and_unexpected_paths_are_explicit() -> None:
    report = _report()
    empty = replace(
        report,
        final_result=None,
        classifications=(),
        directories=(),
        files=(),
        unexpected_paths=("tree/link", "tree/extra"),
    )
    payload = empty.canonical_payload()["report"]
    assert payload["final_result"] is None
    assert payload["classifications"] == []
    assert payload["directories"] == []
    assert payload["files"] == []
    assert payload["unexpected_paths"] == ["tree/link", "tree/extra"]
    assert empty.digest() != report.digest()

    enum_changed = replace(
        report,
        root_observed_state=TreeRecoveryObservationState.UNKNOWN,
        root_classification=TreeRecoveryUnitClassification.UNKNOWN,
        lock=replace(
            report.lock, state=TreeDestinationLockState.RELEASED.value
        ),
    )
    assert enum_changed.canonical_payload()["report"]["root_observed_state"] == (
        "UNKNOWN"
    )


def test_manifest_authorization_capture_and_lock_changes_change_digest() -> None:
    report = _report()
    variants = (
        replace(report, manifest={"different": True}),
        replace(report, authorization={"different": True}),
        replace(
            report,
            capture=replace(report.capture, status="PARTIAL"),
        ),
        replace(
            report,
            lock=replace(report.lock, related_locks=("other:ACTIVE",)),
        ),
        replace(
            report,
            execution=replace(report.execution, fencing_token=8),
        ),
        replace(
            report,
            final_result=replace(
                report.final_result,
                reasons=("different",),
            ),
        ),
    )
    digests = {report.digest()} | {item.digest() for item in variants}
    assert len(digests) == len(variants) + 1


def test_diagnostic_report_exposes_identity_context(tmp_path) -> None:
    from gipler_engine.application.analysis.capture import (
        InventoryCaptureService,
    )
    from gipler_engine.application.operations.tree_recovery import (
        TreeRecoveryDiagnosticService,
    )
    from gipler_engine.infrastructure.filesystem.inventory_reader import (
        LocalInventoryReader,
    )

    from .test_engine_tree_file_journal import _session_setup

    session, journal, durable, _tree, _plan_store, _registry, _tmp = (
        _session_setup(tmp_path)
    )
    execution_id = session.durable_execution.identity.execution_id
    try:
        assert session.execute_files().state.value == "SUCCEEDED"
        report = TreeRecoveryDiagnosticService(
            journal,
            InventoryCaptureService(LocalInventoryReader()),
        ).diagnose(execution_id)
        assert report.manifest
        assert report.authorization
        assert report.authorization_digest
        assert report.manifest_created_at
        assert report.capture is not None
        assert report.capture.status == "COMPLETE"
        assert report.capture.secure is True
        assert report.files[0].individual_intent
        assert report.files[0].individual_evidence
        assert len(report.digest()) == 64
        assert report.verify_digest(report.report_digest) is True
    finally:
        durable.close()
        session.close()
        journal.close()

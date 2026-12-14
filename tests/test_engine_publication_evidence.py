"""Durable publication evidence and temporary artifact lifecycle tests."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest.mock import patch

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.dto import OperationIntentDTO
from gipler_engine.contracts.results import ItemResultStatus, ReconciliationClassification
from gipler_engine.infrastructure.persistence.evidence_store import SqliteOperationEvidenceStore
from gipler_engine.infrastructure.publishing import safe_publisher

from tests.test_engine_reconciliation_diagnosis import (
    _execute,
    _intent,
    _latest_intent,
    _prepare,
    _query,
)


def _publication(container, intent_id: str) -> dict:
    for phase in container.evidence_store.load(intent_id):
        if phase.phase == "PUBLISHED":
            return dict(phase.data)
    raise AssertionError("no PUBLISHED phase")


def _cleanup(container, intent_id: str) -> dict:
    for phase in container.evidence_store.load(intent_id):
        if phase.phase == "CLEANUP":
            return dict(phase.data)
    raise AssertionError("no CLEANUP phase")


def _phases(container, intent_id: str) -> list[str]:
    return [phase.phase for phase in container.evidence_store.load(intent_id)]


def _association(container, intent_id: str) -> dict:
    for phase in container.evidence_store.load(intent_id):
        if phase.phase == "ARTIFACT_RESERVED":
            return dict(phase.data)
    raise AssertionError("no ARTIFACT_RESERVED phase")


def _temporary(reference: Path, name: str) -> Path:
    return reference / name


def test_copy_new_records_verified_durable_publication(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "SUCCEEDED"
        assert item.published is True
        data = _publication(container, _intent(report))
        assert data["publication_reached"] is True
        assert data["publication_kind"] == "COPY_NEW"
        assert data["verified"] is True
        assert data["durability"] == "confirmed"
        assert data["cleanup_confirmed"] is False
        assert data["artifact_preserved"] is True
        assert data["rollback_state"] == "NOT_APPLICABLE"
        assert data["published_hash"] == hashlib.sha256(b"new").hexdigest()
        assert data["published_identity"]["inode"] == os.lstat(reference / "new.txt").st_ino
        cleanup = _cleanup(container, _intent(report))
        assert cleanup["confirmed"] is True
        assert cleanup["attempted"] is True
        phases = _phases(container, _intent(report))
        assert phases.index("ARTIFACT_RESERVED") < phases.index("PUBLISHED")
        assert phases.index("PUBLISHED") < phases.index("CLEANUP")
        association = _association(container, _intent(report))
        assert association["association_state"] == "RESERVED"
        assert association["publication_reached"] is False
        assert not list(reference.glob(".gipler-publish-*.tmp"))
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        assert diagnosis.publication_recorded is True
        assert diagnosis.publication_verified is True
        assert diagnosis.publication_durability == "confirmed"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_copy_new_cleanup_failure_keeps_publication_success(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    real_unlink = os.unlink

    def failing_unlink(path):
        if ".gipler-publish-" in os.path.basename(str(path)):
            raise OSError("simulated cleanup failure")
        return real_unlink(path)

    try:
        with patch("os.unlink", side_effect=failing_unlink):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "SUCCEEDED"
        assert item.published is True
        data = _publication(container, _intent(report))
        assert data["publication_reached"] is True
        assert data["verified"] is True
        assert data["cleanup_confirmed"] is False
        assert data["artifact_preserved"] is True
        cleanup = _cleanup(container, _intent(report))
        assert cleanup["attempted"] is True
        assert cleanup["confirmed"] is False
        assert cleanup["error"]
        phases = _phases(container, _intent(report))
        assert phases.index("PUBLISHED") < phases.index("CLEANUP")
        artifact = _temporary(reference, data["artifact_name"])
        assert artifact.exists()
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        assert diagnosis.publication_recorded is True
        assert diagnosis.post_publication_error
        assert diagnosis.temporaries[0].attribution == "DURABLE_INTENT_ARTIFACT"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_modified_records_publication_and_cleans_previous(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    try:
        report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "SUCCEEDED"
        data = _publication(container, _intent(report))
        assert data["publication_kind"] == "REPLACE_MODIFIED"
        assert data["verified"] is True
        assert data["durability"] == "confirmed"
        assert data["rollback_state"] == "NOT_ATTEMPTED"
        assert data["cleanup_confirmed"] is False
        assert data["artifact_preserved"] is True
        cleanup = _cleanup(container, _intent(report))
        assert cleanup["confirmed"] is True
        phases = _phases(container, _intent(report))
        assert phases.index("ARTIFACT_RESERVED") < phases.index("PUBLISHED")
        assert phases.index("PUBLISHED") < phases.index("CLEANUP")
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "master"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_post_exchange_failure_preserves_previous_artifact(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    destination = str(reference / "replace.txt")
    real_hash = safe_publisher._hash_file
    real_exchange = safe_publisher._exchange_paths
    state = {"exchanged": False}

    def exchange(first, second):
        result = real_exchange(first, second)
        if result and second == destination:
            state["exchanged"] = True
        return result

    def failing_hash(path):
        if state["exchanged"] and os.path.abspath(path) == destination:
            raise OSError("simulated post-exchange verification failure")
        return real_hash(path)

    try:
        with patch.object(safe_publisher, "_exchange_paths", exchange), \
             patch.object(safe_publisher, "_hash_file", failing_hash):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "RECONCILIATION_REQUIRED"
        assert item.published is True
        data = _publication(container, _intent(report))
        assert data["verified"] is False
        assert data["artifact_preserved"] is True
        assert data["artifact_role"] == "PREVIOUS_CONTENT"
        assert data["post_publication_error"]
        assert _temporary(reference, data["artifact_name"]).read_text(
            encoding="utf-8"
        ) == "old"
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "master"
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is (
            ReconciliationClassification.PUBLISHED_NOT_JOURNAL_CONFIRMED
        )
        assert diagnosis.publication_verified is False
        assert diagnosis.artifact_preserved is True
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_successful_rollback_is_recorded_and_not_reconciliation(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    destination = str(reference / "replace.txt")
    real_hash = safe_publisher._hash_file
    real_exchange = safe_publisher._exchange_paths
    state = {"exchanged": False, "misleading_done": False}

    def exchange(first, second):
        result = real_exchange(first, second)
        if result and second == destination:
            state["exchanged"] = True
        return result

    def misleading_old_hash(path):
        if (
            state["exchanged"]
            and not state["misleading_done"]
            and ".gipler-publish-" in os.path.basename(path)
        ):
            state["misleading_done"] = True
            return "0" * 64
        return real_hash(path)

    try:
        with patch.object(safe_publisher, "_exchange_paths", exchange), \
             patch.object(safe_publisher, "_hash_file", misleading_old_hash):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "BLOCKED"
        assert item.published is True
        data = _publication(container, _intent(report))
        assert data["rollback_state"] == "SUCCEEDED"
        assert data["verified"] is False
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "old"
        cleanup = _cleanup(container, _intent(report))
        assert cleanup["confirmed"] is True
        assert not list(reference.glob(".gipler-publish-*.tmp"))
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.NOT_PUBLISHED
        assert diagnosis.publication_recorded is True
        assert diagnosis.rollback_state == "SUCCEEDED"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unsafe_rollback_preserves_uncertain_artifact(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    destination = str(reference / "replace.txt")
    real_exchange = safe_publisher._exchange_paths
    changed = {"done": False}

    def racing_exchange(first, second):
        if second == destination and not changed["done"]:
            Path(destination).write_text("concurrent", encoding="utf-8")
            changed["done"] = True
        return real_exchange(first, second)

    try:
        with patch.object(safe_publisher, "_exchange_paths", racing_exchange):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "RECONCILIATION_REQUIRED"
        assert item.published is True
        data = _publication(container, _intent(report))
        assert data["rollback_state"] == "UNSAFE"
        assert data["artifact_preserved"] is True
        assert _temporary(reference, data["artifact_name"]).exists()
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "concurrent"
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(_intent(report), master, reference)
        )
        assert diagnosis.classification is ReconciliationClassification.ROLLBACK_UNSAFE
        assert diagnosis.temporaries[0].attribution == "DURABLE_INTENT_ARTIFACT"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_publication_evidence_failure_does_not_report_unpublished(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    real_record = container.evidence_store.record_phase

    def failing_record(intent_id, phase, data):
        if phase == "PUBLISHED":
            raise RuntimeError("simulated journal failure after publication")
        return real_record(intent_id, phase, data)

    try:
        with patch.object(
            container.evidence_store, "record_phase", side_effect=failing_record
        ):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "RECONCILIATION_REQUIRED"
        assert item.published is True
        assert (reference / "new.txt").read_text(encoding="utf-8") == "new"
        intent_id = _intent(report)
        phases = {phase.phase for phase in container.evidence_store.load(intent_id)}
        assert "PUBLISHED" not in phases
        assert "UNCERTAIN" in phases
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.classification is not ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        assert diagnosis.publication_recorded is False
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_preserved_artifact_survives_restart_and_is_attributed(
    tmp_path: Path,
) -> None:
    container, view, master, reference, plan, evidence = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    destination = str(reference / "replace.txt")
    real_hash = safe_publisher._hash_file
    real_exchange = safe_publisher._exchange_paths
    state = {"exchanged": False}

    def exchange(first, second):
        result = real_exchange(first, second)
        if result and second == destination:
            state["exchanged"] = True
        return result

    def failing_hash(path):
        if state["exchanged"] and os.path.abspath(path) == destination:
            raise OSError("simulated post-exchange failure")
        return real_hash(path)

    try:
        with patch.object(safe_publisher, "_exchange_paths", exchange), \
             patch.object(safe_publisher, "_hash_file", failing_hash):
            report = _execute(container, plan, master, reference)
        intent_id = _intent(report)
        data = _publication(container, intent_id)
        artifact_name = data["artifact_name"]
        assert artifact_name
        assert _temporary(reference, artifact_name).exists()
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = build_engine(
        str(tmp_path / "config"), str(evidence), view.workspace_id
    )
    try:
        diagnosis = restarted.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.publication_recorded is True
        assert diagnosis.publication_reached is True
        assert diagnosis.publication_verified is False
        assert diagnosis.artifact_name == artifact_name
        assert diagnosis.artifact_preserved is True
        matching = [
            item for item in diagnosis.temporaries
            if item.attribution == "DURABLE_INTENT_ARTIFACT"
        ]
        assert len(matching) == 1
        assert matching[0].artifact_role == "PREVIOUS_CONTENT"
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_old_journal_is_diagnosed_without_publication_evidence(
    tmp_path: Path,
) -> None:
    container, _, master, reference, _, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = container.evidence_store.begin_intent(OperationIntentDTO(
            intent_id="intent-old",
            operation_id="op-old",
            plan_id="plan-old",
            reference_id="ref-old",
            relative_path="new.txt",
            operation_kind="COPY_NEW",
            revision_id="rev-old",
            preconditions={
                "source_hash": (
                    "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
                ),
                "destination_absent": True,
            },
        ))
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "old"}
        )
        container.evidence_store.complete(
            intent_id, ItemResultStatus.SUCCEEDED,
            {"published": True, "verified": True},
        )
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.publication_recorded is False
        assert diagnosis.artifact_association_recorded is False
        assert diagnosis.classification is not ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME
        assert any("older journal" in item for item in diagnosis.uncertainties)
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_existing_journal_accepts_new_publication_evidence(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy.sqlite"
    first = SqliteOperationEvidenceStore(str(path))
    intent_id = first.begin_intent(OperationIntentDTO(
        intent_id="intent-legacy",
        operation_id="op-legacy",
        plan_id="plan-legacy",
        reference_id="ref-legacy",
        relative_path="file.txt",
        operation_kind="COPY_NEW",
        revision_id="rev-legacy",
        preconditions={"source_hash": "a" * 64, "destination_absent": True},
    ))
    first.record_phase(intent_id, "PUBLISHING", {"source": "a" * 64})
    first._connection.close()

    second = SqliteOperationEvidenceStore(str(path))
    try:
        second.record_phase(intent_id, "PUBLISHED", {
            "publication_reached": True,
            "publication_kind": "COPY_NEW",
            "verified": True,
            "durability": "confirmed",
            "published_hash": "a" * 64,
            "published_identity": {},
            "rollback_state": "NOT_APPLICABLE",
            "artifact_name": "",
            "artifact_preserved": False,
        })
        phases = [item.phase for item in second.load(intent_id)]
        assert "PUBLISHING" in phases
        assert "PUBLISHED" in phases
    finally:
        second._connection.close()



def test_association_persistence_failure_prevents_publication(tmp_path: Path) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    real_record = container.evidence_store.record_phase

    def failing_record(intent_id, phase, data):
        if phase == "ARTIFACT_RESERVED":
            raise RuntimeError("simulated association failure")
        return real_record(intent_id, phase, data)

    try:
        with patch.object(
            container.evidence_store, "record_phase", side_effect=failing_record
        ):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "BLOCKED"
        assert item.published is False
        assert not (reference / "new.txt").exists()
        assert not list(reference.glob(".gipler-publish-*.tmp"))
        intent_id = _latest_intent(tmp_path / "evidence.sqlite")
        phases = _phases(container, intent_id)
        assert "ARTIFACT_RESERVED" not in phases
        assert "PUBLISHED" not in phases
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_replace_published_failure_preserves_old_content_and_association(
    tmp_path: Path,
) -> None:
    container, view, master, reference, plan, evidence = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    real_record = container.evidence_store.record_phase

    def failing_record(intent_id, phase, data):
        if phase == "PUBLISHED":
            raise RuntimeError("simulated PUBLISHED failure")
        return real_record(intent_id, phase, data)

    try:
        with patch.object(
            container.evidence_store, "record_phase", side_effect=failing_record
        ):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "RECONCILIATION_REQUIRED"
        assert item.published is True
        assert (reference / "replace.txt").read_text(encoding="utf-8") == "master"
        intent_id = _intent(report)
        association = _association(container, intent_id)
        artifact = _temporary(reference, association["artifact_name"])
        assert artifact.read_text(encoding="utf-8") == "old"
        phases = _phases(container, intent_id)
        assert "PUBLISHED" not in phases
        assert "CLEANUP" not in phases
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.publication_recorded is False
        assert diagnosis.artifact_association_recorded is True
        assert diagnosis.artifact_name == association["artifact_name"]
        assert diagnosis.temporaries[0].attribution == "DURABLE_INTENT_ARTIFACT"
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = build_engine(
        str(tmp_path / "config"), str(evidence), view.workspace_id
    )
    try:
        diagnosis = restarted.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.artifact_association_recorded is True
        assert diagnosis.artifact_name == association["artifact_name"]
        assert _temporary(reference, association["artifact_name"]).exists()
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_copy_new_published_failure_preserves_staging_and_association(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    real_record = container.evidence_store.record_phase

    def failing_record(intent_id, phase, data):
        if phase == "PUBLISHED":
            raise RuntimeError("simulated PUBLISHED failure")
        return real_record(intent_id, phase, data)

    try:
        with patch.object(
            container.evidence_store, "record_phase", side_effect=failing_record
        ):
            report = _execute(container, plan, master, reference)
        item = report.results[0]
        assert item.state.value == "RECONCILIATION_REQUIRED"
        assert item.published is True
        intent_id = _intent(report)
        association = _association(container, intent_id)
        artifact = _temporary(reference, association["artifact_name"])
        assert artifact.exists()
        assert artifact.read_text(encoding="utf-8") == "new"
        assert "CLEANUP" not in _phases(container, intent_id)
        diagnosis = container.facade.get_reconciliation_diagnosis(
            _query(intent_id, master, reference)
        )
        assert diagnosis.publication_recorded is False
        assert diagnosis.artifact_association_recorded is True
        assert diagnosis.temporaries[0].attribution == "DURABLE_INTENT_ARTIFACT"
    finally:
        container.shutdown(timeout_seconds=1.0)



def test_replace_cleanup_waits_for_durable_published_and_sees_old_content(
    tmp_path: Path,
) -> None:
    container, _, master, reference, plan, evidence = _prepare(
        tmp_path, {"replace.txt": "master"}, {"replace.txt": "old"}
    )
    original_cleanup = container.safe_publisher.cleanup_artifact
    seen = {}

    def observed_cleanup(destination, artifact_name, identity, expected_hash):
        seen["phases"] = _phases(
            container, _latest_intent(evidence)
        )
        seen["content"] = (reference / artifact_name).read_text(encoding="utf-8")
        return original_cleanup(
            destination, artifact_name, identity, expected_hash
        )

    try:
        with patch.object(
            container.safe_publisher,
            "cleanup_artifact",
            side_effect=observed_cleanup,
        ):
            report = _execute(container, plan, master, reference)
        assert "ARTIFACT_RESERVED" in seen["phases"]
        assert "PUBLISHED" in seen["phases"]
        assert seen["content"] == "old"
        assert "CLEANUP" in _phases(container, _intent(report))
    finally:
        container.shutdown(timeout_seconds=1.0)

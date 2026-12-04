"""Read-only recovery inspection tests."""
from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path
from unittest.mock import patch

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.dto import OperationIntentDTO
from gipler_engine.contracts.queries import RecoveryIncidentQuery
from gipler_engine.contracts.results import ItemResultStatus, RecoveryCondition

from tests.test_engine_reconciliation_diagnosis import (
    _prepare,
    _snapshot,
)
from tests.test_engine_publication_evidence import (
    _cleanup,
    _execute,
    _intent,
    _latest_intent,
    _publication,
)


def _rquery(view, master: Path, reference: Path, *, intent_id: str = "",
            workspace_id: str | None = None, roots: bool = True):
    return RecoveryIncidentQuery(
        intent_id=intent_id,
        workspace_id=workspace_id if workspace_id is not None else view.workspace_id,
        master_root=str(master) if roots else "",
        reference_root=str(reference) if roots else "",
    )


def _new_intent(container, view, relative_path: str,
                preconditions: dict | None = None) -> str:
    return container.evidence_store.begin_intent(OperationIntentDTO(
        intent_id=f"intent-recovery-{os.urandom(4).hex()}",
        operation_id=f"op-recovery-{os.urandom(4).hex()}",
        plan_id=f"plan-recovery-{os.urandom(4).hex()}",
        reference_id=view.references[0].reference_id,
        relative_path=relative_path,
        operation_kind="COPY_NEW",
        revision_id="rev-recovery",
        preconditions=preconditions or {
            "source_hash": hashlib.sha256(b"new").hexdigest(),
            "destination_absent": True,
        },
    ))


def _artifact_data(reference: Path, name: str, content: str,
                   role: str = "PREVIOUS_CONTENT") -> tuple[dict, Path]:
    path = reference / name
    path.write_text(content, encoding="utf-8")
    st = os.lstat(path)
    data = {
        "intent_id": "",
        "artifact_name": name,
        "operation_kind": "COPY_NEW",
        "artifact_role": role,
        "artifact_expected_hash": hashlib.sha256(
            content.encode("utf-8")
        ).hexdigest(),
        "artifact_staging_hash": hashlib.sha256(
            content.encode("utf-8")
        ).hexdigest(),
        "artifact_identity": {
            "device": int(st.st_dev),
            "inode": int(st.st_ino),
            "mode": int(st.st_mode),
            "size": int(st.st_size),
        },
        "destination_name": "new.txt",
        "association_state": "RESERVED",
        "publication_reached": False,
    }
    return data, path


def test_normal_success_has_no_recovery_incident(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _execute(container, plan, master, reference)
        page = container.facade.list_recovery_incidents(
            _rquery(view, master, reference)
        )
        assert page.complete is True
        assert page.total == 0
        intent_id = _latest_intent(tmp_path / "evidence.sqlite")
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert incident.conditions == ()
        assert incident.complete is True
        assert incident.context_verified is True
        assert incident.diagnosis.publication_recorded is True
        resolved = container.facade.get_recovery_incident(
            RecoveryIncidentQuery(
                intent_id=intent_id,
                workspace_id=view.workspace_id,
            )
        )
        assert resolved.complete is True
        assert resolved.context_verified is True
        assert resolved.missing_context == ()
        report = container.facade.get_recovery_report(intent_id)
        assert report.clean is True
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_pending_with_publishing_is_recovery_incident(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "REVALIDATED", {"source": "x"}
        )
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.NEEDS_REVIEW in incident.conditions
        assert RecoveryCondition.PUBLICATION_UNCERTAIN in incident.conditions
        assert incident.intent_status == "PENDING"
        assert "PUBLISHING" in incident.phases
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_artifact_reserved_without_published_is_locatable(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        name = ".gipler-publish-recovery1.tmp"
        artifact, path = _artifact_data(reference, name, "old")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        artifact["intent_id"] = intent_id
        container.evidence_store.record_phase(
            intent_id, "ARTIFACT_RESERVED", artifact
        )
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.PUBLICATION_UNCERTAIN in incident.conditions
        assert RecoveryCondition.ARTIFACT_RETAINED in incident.conditions
        assert len(incident.associated_artifacts) == 1
        assert incident.associated_artifacts[0].path == str(path)
        assert incident.diagnosis.publication_recorded is False
        assert incident.diagnosis.artifact_association_recorded is True
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_published_without_cleanup_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        (reference / "new.txt").write_text("new", encoding="utf-8")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.record_phase(intent_id, "PUBLISHED", {
            "publication_reached": True,
            "publication_kind": "COPY_NEW",
            "verified": True,
            "durability": "confirmed",
            "cleanup_eligible": True,
            "cleanup_confirmed": False,
            "artifact_name": "",
            "artifact_preserved": False,
            "rollback_state": "NOT_APPLICABLE",
        })
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.CLEANUP_UNCONFIRMED in incident.conditions
        assert incident.diagnosis.classification.value == (
            "PUBLICATION_OUTCOME_MISSING"
        )
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_cleanup_attempted_unconfirmed_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    real_unlink = os.unlink

    def failing_unlink(path):
        if ".gipler-publish-" in os.path.basename(str(path)):
            raise OSError("cleanup blocked")
        return real_unlink(path)

    try:
        with patch("os.unlink", side_effect=failing_unlink):
            report = _execute(container, plan, master, reference)
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=_intent(report))
        )
        assert RecoveryCondition.CLEANUP_UNCONFIRMED in incident.conditions
        assert RecoveryCondition.ARTIFACT_RETAINED in incident.conditions
        assert incident.diagnosis.cleanup_attempted is True
        assert incident.diagnosis.cleanup_confirmed is False
        assert len(incident.associated_artifacts) == 1
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unconfirmed_with_verified_publication_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        with patch.object(
            container.evidence_store, "complete",
            side_effect=RuntimeError("completion unavailable"),
        ):
            report = _execute(container, plan, master, reference)
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=_intent(report))
        )
        assert incident.intent_status == "UNCONFIRMED"
        assert RecoveryCondition.PUBLICATION_UNCERTAIN in incident.conditions
        assert incident.diagnosis.publication_verified is True
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_rollback_unsafe_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.record_phase(intent_id, "PUBLISHED", {
            "publication_reached": True,
            "publication_kind": "REPLACE_MODIFIED",
            "verified": False,
            "durability": "uncertain",
            "cleanup_eligible": False,
            "artifact_name": "",
            "artifact_preserved": False,
            "rollback_state": "UNSAFE",
        })
        container.evidence_store.mark_uncertain(intent_id, "rollback unsafe")
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.ROLLBACK_UNSAFE in incident.conditions
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_associated_artifact_missing_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.record_phase(intent_id, "ARTIFACT_RESERVED", {
            "artifact_name": ".gipler-publish-missing.tmp",
            "artifact_role": "PREVIOUS_CONTENT",
            "artifact_expected_hash": "a" * 64,
            "artifact_staging_hash": "b" * 64,
            "artifact_identity": {},
            "association_state": "RESERVED",
            "publication_reached": False,
        })
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.ARTIFACT_MISSING in incident.conditions
        assert incident.associated_artifacts == ()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_associated_artifact_hash_divergence_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        name = ".gipler-publish-diverge.tmp"
        artifact, path = _artifact_data(reference, name, "old")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        artifact["intent_id"] = intent_id
        container.evidence_store.record_phase(
            intent_id, "ARTIFACT_RESERVED", artifact
        )
        path.write_text("changed", encoding="utf-8")
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.ARTIFACT_RETAINED in incident.conditions
        assert RecoveryCondition.ARTIFACT_DIVERGED in incident.conditions
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_unattributed_temporary_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, plan, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _execute(container, plan, master, reference)
        orphan = reference / ".gipler-publish-orphan.tmp"
        orphan.write_text("orphan", encoding="utf-8")
        incident = container.facade.get_recovery_incident(
            _rquery(
                view, master, reference,
                intent_id=_latest_intent(tmp_path / "evidence.sqlite"),
            )
        )
        assert RecoveryCondition.NEEDS_REVIEW in incident.conditions
        assert len(incident.unattributed_artifacts) == 1
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_old_journal_without_new_phases_is_compatible(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        (reference / "new.txt").write_text("new", encoding="utf-8")
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        container.evidence_store.complete(
            intent_id, ItemResultStatus.SUCCEEDED,
            {"published": True, "verified": True},
        )
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert incident.conditions == ()
        assert incident.diagnosis.publication_recorded is False
        assert incident.diagnosis.artifact_association_recorded is False
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_missing_context_returns_partial_unknown(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        incident = container.facade.get_recovery_incident(
            RecoveryIncidentQuery(intent_id=intent_id)
        )
        assert RecoveryCondition.UNKNOWN in incident.conditions
        assert incident.complete is False
        assert "master_root" in incident.missing_context
        assert "reference_root" in incident.missing_context
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_wrong_reference_context_is_rejected(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        incident = container.facade.get_recovery_incident(
            RecoveryIncidentQuery(
                intent_id=intent_id,
                workspace_id=view.workspace_id,
                master_root=str(master),
                reference_root=str(master),
            )
        )
        assert incident.context_verified is False
        assert incident.context_error
        assert incident.complete is False
        assert RecoveryCondition.UNKNOWN in incident.conditions
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_inconsistent_journal_is_reported(tmp_path: Path) -> None:
    container, view, master, reference, _, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        intent_id = _new_intent(container, view, "new.txt")
        container.evidence_store.record_phase(
            intent_id, "PUBLISHING", {"source": "x"}
        )
        connection = sqlite3.connect(evidence)
        try:
            connection.execute(
                "UPDATE operation_intents SET status='SUCCEEDED' WHERE intent_id=?",
                (intent_id,),
            )
            connection.commit()
        finally:
            connection.close()
        incident = container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert RecoveryCondition.EVIDENCE_INCONSISTENT in incident.conditions
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_multiple_incidents_are_enumerated(tmp_path: Path) -> None:
    container, view, master, reference, _, _ = _prepare(
        tmp_path, {"new.txt": "new", "second.txt": "second"}, {}
    )
    try:
        first = _new_intent(container, view, "new.txt")
        second = _new_intent(container, view, "second.txt")
        container.evidence_store.record_phase(first, "PUBLISHING", {"source": "x"})
        page = container.facade.list_recovery_incidents(
            _rquery(view, master, reference)
        )
        ids = {item.intent_id for item in page.incidents}
        assert first in ids
        assert second in ids
        assert page.total >= 2
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_recovery_inspection_after_restart(tmp_path: Path) -> None:
    container, view, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _execute(container, plan, master, reference)
        intent_id = _latest_intent(evidence)
    finally:
        container.shutdown(timeout_seconds=1.0)

    restarted = build_engine(
        str(tmp_path / "config"), str(evidence), view.workspace_id
    )
    try:
        incident = restarted.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        assert incident.complete is True
        assert incident.conditions == ()
        assert incident.diagnosis.publication_recorded is True
    finally:
        restarted.shutdown(timeout_seconds=1.0)


def test_recovery_inspection_is_read_only(tmp_path: Path) -> None:
    container, view, master, reference, plan, evidence = _prepare(
        tmp_path, {"new.txt": "new"}, {}
    )
    try:
        _execute(container, plan, master, reference)
        intent_id = _latest_intent(evidence)
        before = _snapshot(tmp_path)
        page = container.facade.list_recovery_incidents(
            _rquery(view, master, reference)
        )
        container.facade.get_recovery_incident(
            _rquery(view, master, reference, intent_id=intent_id)
        )
        container.facade.get_recovery_report(intent_id)
        after = _snapshot(tmp_path)
        assert page.complete is True
        assert before == after
    finally:
        container.shutdown(timeout_seconds=1.0)

"""Read-only discovery and inspection of interrupted operations."""
from __future__ import annotations

import os

from ...contracts.dto import JournalSnapshotDTO
from ...contracts.errors import NotFound
from ...contracts.queries import RecoveryIncidentQuery, ReconciliationDiagnosisQuery
from ...contracts.read_models import (
    RecoveryIncidentPage,
    RecoveryIncidentView,
)
from ...contracts.results import RecoveryCondition, ReconciliationClassification
from ...domain.operations.plan import OperationDirection


class OperationRecoveryService:
    """Inspect historical intents without modifying files or journal state.

    Physical recovery, cleanup, retries and rollback are intentionally outside
    this service.
    """

    def __init__(self, journal_reader, diagnostics, workspace_repository=None) -> None:
        self.journal_reader = journal_reader
        self.diagnostics = diagnostics
        self.workspace_repository = workspace_repository

    def list_incidents(self, query: RecoveryIncidentQuery) -> RecoveryIncidentPage:
        collection = self.journal_reader.load_all_snapshots()
        if not collection.complete:
            return RecoveryIncidentPage(
                complete=False,
                journal_error=collection.error,
            )
        incidents = []
        for snapshot in collection.snapshots:
            if snapshot.intent is None:
                continue
            incident = self._incident(snapshot, query)
            if incident.conditions:
                incidents.append(incident)
        return RecoveryIncidentPage(
            incidents=tuple(incidents),
            total=len(incidents),
            complete=True,
        )

    def get_incident(self, query: RecoveryIncidentQuery) -> RecoveryIncidentView:
        if not query.intent_id:
            raise NotFound("recovery inspection requires an intent id")
        snapshot = self.journal_reader.load_snapshot(query.intent_id)
        if not snapshot.complete:
            return RecoveryIncidentView(
                intent_id=query.intent_id,
                conditions=(
                    RecoveryCondition.NEEDS_REVIEW,
                    RecoveryCondition.UNKNOWN,
                ),
                complete=False,
                journal_complete=False,
                journal_error=snapshot.error,
                uncertainties=(
                    snapshot.error or "journal snapshot is unavailable",
                ),
            )
        if snapshot.intent is None:
            raise NotFound(f"intent not found: {query.intent_id}")
        return self._incident(snapshot, query)

    def get_recovery_report(self, intent_id: str):
        from ...contracts.read_models import RecoveryReport

        incident = self.get_incident(RecoveryIncidentQuery(intent_id))
        pending = (intent_id,) if incident.conditions else ()
        conditions = ", ".join(item.value for item in incident.conditions)
        message = conditions or "no recovery issues detected"
        if incident.missing_context:
            message += "; missing context: " + ", ".join(incident.missing_context)
        if incident.journal_error:
            message += f"; journal: {incident.journal_error}"
        return RecoveryReport(
            clean=not bool(incident.conditions),
            pending=pending,
            message=message,
        )

    # -- construction --------------------------------------------------
    def _incident(self, snapshot: JournalSnapshotDTO,
                  query: RecoveryIncidentQuery) -> RecoveryIncidentView:
        intent = snapshot.intent
        if intent is None:
            raise ValueError("snapshot has no intent")
        (
            master_root,
            reference_root,
            context_verified,
            context_error,
            missing,
            historical_master,
            historical_reference,
            historical_verified,
            historical_error,
        ) = self._resolve_context(intent, query)
        diagnosis = self.diagnostics.diagnose(ReconciliationDiagnosisQuery(
            intent.intent_id, master_root, reference_root
        ))
        phases = tuple(item.phase for item in snapshot.evidence)
        phase_set = set(phases)
        publication = self._phase_data(snapshot, "PUBLISHED")
        association = self._phase_data(snapshot, "ARTIFACT_RESERVED")
        cleanup = self._phase_data(snapshot, "CLEANUP")
        recovery_result = self._phase_data(snapshot, "RECOVERY_RESULT")
        recovery_cleanup = self._phase_data(snapshot, "RECOVERY_CLEANUP")
        intent_status = (intent.status or "").upper()
        artifact_name = str(
            publication.get("artifact_name", "")
            or association.get("artifact_name", "")
            or ""
        )
        rollback_state = str(
            publication.get("rollback_state", "") or ""
        ).upper()
        cleanup_confirmed = (
            bool(cleanup.get("confirmed", False))
            if cleanup
            else bool(publication.get("cleanup_confirmed", False))
        )
        cleanup_attempted = bool(cleanup.get("attempted", False)) if cleanup else False
        cleanup_eligible = bool(publication.get("cleanup_eligible", False))
        recovery_state = str(recovery_result.get("state", "")).upper()
        recovery_action = str(
            recovery_result.get("action_type", "") or ""
        ).upper()
        recovery_succeeded = recovery_state == "SUCCEEDED"
        recovery_restored = (
            recovery_succeeded
            and recovery_action == "RESTORE_PREVIOUS_CONTENT"
        )
        recovery_cleanup_confirmed = bool(
            recovery_cleanup.get("confirmed", False)
            and artifact_name
            and recovery_cleanup.get("artifact_name") == artifact_name
        )
        effective_cleanup_confirmed = (
            cleanup_confirmed or recovery_cleanup_confirmed
        )

        conditions: list[RecoveryCondition] = []
        uncertainties = list(diagnosis.uncertainties)
        incidents = list(diagnosis.incidents)
        missing_context = list(missing)
        missing_context.extend(
            item for item in diagnosis.missing_context if item not in missing_context
        )
        if context_error:
            uncertainties.append(context_error)

        if intent_status in {"PENDING", "UNCONFIRMED"}:
            conditions.append(RecoveryCondition.NEEDS_REVIEW)
        elif intent_status.startswith("FAILED") or intent_status in {
            "BLOCKED", "STALE", "CANCELLED", "SKIPPED",
        }:
            conditions.append(RecoveryCondition.NEEDS_REVIEW)
        if intent_status == "PENDING" and "PUBLISHING" in phase_set:
            conditions.append(RecoveryCondition.PUBLICATION_UNCERTAIN)
        if "ARTIFACT_RESERVED" in phase_set and "PUBLISHED" not in phase_set:
            conditions.append(RecoveryCondition.PUBLICATION_UNCERTAIN)
        if (
            "PUBLISHING" in phase_set
            and "PUBLISHED" not in phase_set
            and not (
                intent_status == "SUCCEEDED"
                and "COMPLETED" in phase_set
            )
        ):
            conditions.append(RecoveryCondition.PUBLICATION_UNCERTAIN)
        if intent_status == "UNCONFIRMED":
            conditions.append(RecoveryCondition.PUBLICATION_UNCERTAIN)
        if rollback_state in {"UNSAFE", "FAILED"}:
            conditions.append(RecoveryCondition.ROLLBACK_UNSAFE)
        restore_resolves_inconsistency = bool(
            recovery_restored
            and diagnosis.destination is not None
            and diagnosis.expected_destination_hash
            and diagnosis.destination.sha256
            == diagnosis.expected_destination_hash
        )
        if (
            diagnosis.classification is ReconciliationClassification.EVIDENCE_INCONSISTENT
            and not restore_resolves_inconsistency
        ):
            conditions.append(RecoveryCondition.EVIDENCE_INCONSISTENT)
        if (
            diagnosis.classification is ReconciliationClassification.UNKNOWN
            and (
                intent_status != "SUCCEEDED"
                or bool(conditions)
                or bool(context_error)
            )
        ):
            conditions.append(RecoveryCondition.UNKNOWN)
        if (
            cleanup_eligible
            and not effective_cleanup_confirmed
            and not recovery_restored
        ):
            conditions.append(RecoveryCondition.CLEANUP_UNCONFIRMED)
        if (
            cleanup_attempted
            and not effective_cleanup_confirmed
            and not recovery_restored
        ):
            conditions.append(RecoveryCondition.CLEANUP_UNCONFIRMED)
        if "RECOVERY_STARTED" in phase_set and "RECOVERY_RESULT" not in phase_set:
            conditions.append(RecoveryCondition.RECOVERY_INCOMPLETE)
        if recovery_result:
            recovery_result_state = str(
                recovery_result.get("state", "")
            ).upper()
            physical_value = recovery_result.get("physical_changed")
            physical_changed = (
                physical_value if isinstance(physical_value, bool) else None
            )
            if recovery_result_state == "RECONCILIATION_REQUIRED":
                conditions.append(RecoveryCondition.RECOVERY_INCOMPLETE)
            elif recovery_result_state in {"FAILED", "BLOCKED"} and (
                physical_changed is not False
            ):
                conditions.append(RecoveryCondition.RECOVERY_INCOMPLETE)

        associated = tuple(
            item for item in diagnosis.temporaries
            if item.attribution == "DURABLE_INTENT_ARTIFACT"
        )
        unattributed = tuple(
            item for item in diagnosis.temporaries
            if item.attribution != "DURABLE_INTENT_ARTIFACT"
        )
        artifact_hash = str(
            publication.get("artifact_hash", "")
            or association.get("artifact_expected_hash", "")
            or association.get("artifact_staging_hash", "")
            or ""
        )
        if artifact_name:
            matching = tuple(
                item for item in associated
                if os.path.basename(item.path) == artifact_name
            )
            if effective_cleanup_confirmed:
                if matching:
                    conditions.append(RecoveryCondition.ARTIFACT_DIVERGED)
                    conditions.append(RecoveryCondition.EVIDENCE_INCONSISTENT)
            elif not matching and diagnosis.physical_complete:
                conditions.append(RecoveryCondition.ARTIFACT_MISSING)
            else:
                conditions.append(RecoveryCondition.ARTIFACT_RETAINED)
                expected_identity = diagnosis.artifact_identity
                diverged = False
                for item in matching:
                    if item.status != "OBSERVED" or item.kind != "FILE":
                        diverged = True
                    if artifact_hash and item.sha256 and item.sha256 != artifact_hash:
                        diverged = True
                    if expected_identity is not None and item.identity is not None:
                        if (
                            expected_identity.device
                            and item.identity.device
                            and expected_identity.device != item.identity.device
                        ):
                            diverged = True
                        if (
                            expected_identity.inode
                            and item.identity.inode
                            and expected_identity.inode != item.identity.inode
                        ):
                            diverged = True
                if diverged:
                    conditions.append(RecoveryCondition.ARTIFACT_DIVERGED)
        if unattributed:
            conditions.append(RecoveryCondition.NEEDS_REVIEW)
        if conditions and RecoveryCondition.NEEDS_REVIEW not in conditions:
            conditions.insert(0, RecoveryCondition.NEEDS_REVIEW)
        conditions = list(dict.fromkeys(conditions))

        complete = bool(
            snapshot.complete
            and diagnosis.journal_complete
            and diagnosis.physical_complete
            and not context_error
            and not missing_context
        )
        return RecoveryIncidentView(
            intent_id=intent.intent_id,
            conditions=tuple(conditions),
            operation_id=intent.operation_id,
            plan_id=intent.plan_id,
            reference_id=intent.reference_id,
            relative_path=intent.relative_path,
            operation_kind=intent.operation_kind,
            intent_status=intent_status,
            phases=phases,
            diagnosis=diagnosis,
            associated_artifacts=associated,
            unattributed_artifacts=unattributed,
            incidents=tuple(dict.fromkeys(incidents)),
            uncertainties=tuple(dict.fromkeys(uncertainties)),
            missing_context=tuple(dict.fromkeys(missing_context)),
            complete=complete,
            journal_complete=diagnosis.journal_complete,
            physical_complete=diagnosis.physical_complete,
            context_verified=context_verified,
            context_error=context_error,
            workspace_id=query.workspace_id,
            master_root=master_root,
            reference_root=reference_root,
            journal_error=diagnosis.journal_error,
            historical_master_root=historical_master,
            historical_reference_root=historical_reference,
            historical_verified=historical_verified,
            historical_error=historical_error,
            physical_verified=False,
        )

    @staticmethod
    def _phase_data(snapshot: JournalSnapshotDTO, phase: str) -> dict:
        for item in reversed(snapshot.evidence):
            if item.phase == phase:
                return dict(item.data)
        return {}

    def _resolve_context(self, intent, query: RecoveryIncidentQuery):
        master_root = query.master_root
        reference_root = query.reference_root
        missing: list[str] = []
        context_verified = False
        context_error = ""
        if query.workspace_id and self.workspace_repository is not None:
            try:
                config = self.workspace_repository.load(query.workspace_id)
            except Exception as exc:
                context_error = f"workspace context unavailable: {exc}"
                master_root = ""
                reference_root = ""
            else:
                reference = next(
                    (item for item in config.references
                     if item.reference_id == intent.reference_id),
                    None,
                )
                if reference is None:
                    context_error = (
                        "intent reference is not present in the supplied workspace"
                    )
                    master_root = ""
                    reference_root = ""
                else:
                    configured_master = config.master_root
                    configured_reference = reference.analysis_root
                    if master_root and _same_path(master_root, configured_master):
                        pass
                    elif not master_root:
                        master_root = configured_master
                    else:
                        context_error = "master root does not match workspace config"
                        master_root = ""
                    if reference_root and _same_path(
                        reference_root, configured_reference
                    ):
                        pass
                    elif not reference_root:
                        reference_root = configured_reference
                    else:
                        context_error = (
                            "reference root does not match workspace config"
                        )
                        reference_root = ""
                    context_verified = not context_error
        if not master_root:
            missing.append("master_root")
        if not reference_root:
            missing.append("reference_root")
        if not query.workspace_id:
            context_verified = False

        # Procedencia histórica: raíces registradas por la ejecución
        # interrumpida, independientes de la configuración actual.
        source, destination, direction = _historical_roots(intent)
        historical_master = ""
        historical_reference = ""
        historical_verified = False
        historical_error = ""
        if not source or not destination:
            historical_error = (
                "the intent does not record its physical execution roots"
            )
        elif direction == OperationDirection.MASTER_TO_REFERENCE.value:
            historical_master, historical_reference = source, destination
        elif direction == OperationDirection.REFERENCE_TO_MASTER.value:
            historical_master, historical_reference = destination, source
        else:
            historical_error = (
                "the intent direction is missing or ambiguous"
            )
        if not historical_error:
            if not master_root or not reference_root:
                historical_error = (
                    "the queried roots cannot be resolved for the intent"
                )
            elif not (
                _same_path(master_root, historical_master)
                and _same_path(reference_root, historical_reference)
            ):
                historical_error = (
                    "the queried roots do not match the roots recorded by "
                    "the interrupted execution"
                )
            else:
                historical_verified = True
        return (
            master_root,
            reference_root,
            context_verified,
            context_error,
            tuple(missing),
            historical_master,
            historical_reference,
            historical_verified,
            historical_error,
        )


def _same_path(first: str, second: str) -> bool:
    return os.path.abspath(os.path.expanduser(first)) == os.path.abspath(
        os.path.expanduser(second)
    )


def _historical_roots(intent) -> tuple[str, str, str]:
    """Raíces físicas registradas al ejecutar (source, destination, direction).

    Se prefieren los campos del intent y se recurre a sus precondiciones
    durables, que también las registran.
    """
    preconditions = getattr(intent, "preconditions", {}) or {}
    source = str(
        getattr(intent, "source_root_path", "")
        or preconditions.get("source_root", "")
        or ""
    )
    destination = str(
        getattr(intent, "destination_root_path", "")
        or preconditions.get("destination_root", "")
        or ""
    )
    direction = str(
        getattr(intent, "direction", "")
        or preconditions.get("direction", "")
        or ""
    )
    return source, destination, direction

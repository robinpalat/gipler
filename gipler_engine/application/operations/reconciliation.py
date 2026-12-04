"""Application service for read-only reconciliation diagnostics."""
from __future__ import annotations

import os

from ...contracts.dto import (
    JournalIntentRecordDTO,
    PhysicalObservationDTO,
    PhysicalObservationSetDTO,
)
from ...contracts.queries import ReconciliationDiagnosisQuery
from ...contracts.read_models import (
    ReconciliationDiagnosisView,
    ReconciliationEvidenceView,
    ReconciliationIdentityView,
    ReconciliationObservationView,
)
from ...contracts.results import ReconciliationClassification
from ...domain.reconciliation.models import (
    HistoricalEvidence,
    JournalPhase,
    ObservationKind,
    ObservationStatus,
    PhysicalIdentity,
    PhysicalObservation,
    ReconciliationClassification as DomainClassification,
    TemporaryObservation,
)
from ...domain.reconciliation.policy import classify

_STATUS_MAP = {
    "OBSERVED": ObservationStatus.OBSERVED,
    "ABSENT": ObservationStatus.ABSENT,
    "SYMLINK": ObservationStatus.SYMLINK,
    "UNSAFE_PATH": ObservationStatus.UNSAFE_PATH,
    "ACCESS_ERROR": ObservationStatus.ACCESS_ERROR,
    "UNSTABLE": ObservationStatus.UNSTABLE,
    "UNKNOWN": ObservationStatus.UNKNOWN,
}
_KIND_MAP = {
    "FILE": ObservationKind.FILE,
    "DIRECTORY": ObservationKind.DIRECTORY,
    "SYMLINK": ObservationKind.SYMLINK,
    "OTHER": ObservationKind.OTHER,
}


class ReconciliationDiagnosticService:
    """Diagnose one intent from a safe journal snapshot plus physical facts."""

    def __init__(self, journal_reader, physical_observer) -> None:
        self.journal_reader = journal_reader
        self.physical_observer = physical_observer

    def diagnose(
        self, query: ReconciliationDiagnosisQuery
    ) -> ReconciliationDiagnosisView:
        if not query.intent_id:
            return self._unknown(
                query.intent_id,
                "intent id is required",
                missing_context=("intent_id",),
            )
        snapshot = self.journal_reader.load_snapshot(query.intent_id)
        if not snapshot.complete:
            return self._unknown(
                query.intent_id,
                snapshot.error or "journal snapshot is unavailable",
            )
        if snapshot.intent is None:
            return self._unknown(
                query.intent_id,
                "intent was not found in the journal",
                journal_complete=True,
            )

        historical = self._historical(snapshot.intent, snapshot.evidence)
        missing_context = tuple(
            name
            for name, value in (
                ("master_root", query.master_root),
                ("reference_root", query.reference_root),
            )
            if not value
        )
        try:
            observed = self.physical_observer.observe(
                query.master_root,
                query.reference_root,
                historical.relative_path,
            )
        except Exception as exc:
            observed = PhysicalObservationSetDTO(
                source=PhysicalObservationDTO(
                    role="source", status="UNKNOWN",
                ),
                destination=PhysicalObservationDTO(
                    role="destination", status="UNKNOWN",
                ),
                complete=False,
                error=f"{type(exc).__name__}: {exc}",
            )

        source = self._observation(observed.source)
        destination = self._observation(observed.destination)
        publication = historical.publication_payload()
        association = historical.artifact_association_payload()
        cleanup = historical.cleanup_payload()
        artifact_name = str(
            publication.get("artifact_name", "")
            or association.get("artifact_name", "")
            or ""
        )
        artifact_hash = str(
            publication.get("artifact_hash", "")
            or association.get("artifact_expected_hash", "")
            or association.get("artifact_staging_hash", "")
            or ""
        )
        artifact_role = str(
            publication.get("artifact_role", "")
            or association.get("artifact_role", "")
            or ""
        )
        temporaries = tuple(
            TemporaryObservation(
                observation=self._observation(item),
                matches_expected_source=bool(
                    item.sha256
                    and historical.expected_source_hash
                    and item.sha256 == historical.expected_source_hash
                ),
                matches_expected_previous=bool(
                    item.sha256
                    and historical.expected_destination_hash
                    and item.sha256 == historical.expected_destination_hash
                ),
                attribution=(
                    "DURABLE_INTENT_ARTIFACT"
                    if artifact_name
                    and os.path.basename(item.path) == artifact_name
                    else "UNATTRIBUTED"
                ),
                artifact_role=(
                    artifact_role
                    if artifact_name
                    and os.path.basename(item.path) == artifact_name
                    else ""
                ),
            )
            for item in observed.temporaries
        )
        decision = classify(
            historical,
            source,
            destination,
            temporaries,
            journal_complete=True,
            physical_complete=observed.complete,
            missing_context=missing_context,
        )
        uncertainties = list(decision.uncertainties)
        if missing_context:
            uncertainties.append(
                "journal does not persist physical roots; caller context is required"
            )
        if not observed.complete and observed.error:
            uncertainties.append(f"physical observation incomplete: {observed.error}")
        cleanup_value = (
            cleanup.get("confirmed")
            if cleanup
            else publication.get("cleanup_confirmed")
        )
        cleanup_confirmed = (
            cleanup_value if isinstance(cleanup_value, bool) else None
        )
        cleanup_attempted = bool(cleanup.get("attempted", False)) if cleanup else False
        cleanup_error = str(cleanup.get("error", "") or "") if cleanup else ""
        if artifact_name:
            matching = [
                item for item in temporaries
                if item.attribution == "DURABLE_INTENT_ARTIFACT"
            ]
            if cleanup_confirmed:
                if matching:
                    uncertainties.append(
                        "cleanup is durably confirmed but the artifact is still present"
                    )
            elif not matching:
                uncertainties.append(
                    "durable publication or artifact evidence names a preserved "
                    "artifact that is not present at the expected location"
                )
            elif artifact_hash and any(
                item.observation.sha256 and item.observation.sha256 != artifact_hash
                for item in matching
            ):
                uncertainties.append(
                    "preserved artifact content does not match its durable hash"
                )
        post_publication_error = str(
            publication.get("post_publication_error", "") or ""
        )
        if cleanup_attempted and not cleanup_confirmed and cleanup_error:
            post_publication_error = post_publication_error or cleanup_error
        artifact_preserved = bool(
            publication.get("artifact_preserved", False) or association
        ) and not bool(cleanup_confirmed)
        uncertainties.append(
            "physical observation is point-in-time; concurrent external changes "
            "are not excluded"
        )
        verified_value = publication.get("verified")
        publication_verified = (
            verified_value if isinstance(verified_value, bool) else None
        )
        return ReconciliationDiagnosisView(
            intent_id=historical.intent_id,
            classification=self._classification(decision.classification),
            journal_complete=True,
            physical_complete=observed.complete,
            intent_found=True,
            operation_id=historical.operation_id,
            plan_id=historical.plan_id,
            reference_id=historical.reference_id,
            relative_path=historical.relative_path,
            operation_kind=historical.operation_kind,
            revision_id=historical.revision_id,
            intent_status=historical.status,
            created_at=historical.created_at,
            completed_at=historical.completed_at,
            expected_source_hash=historical.expected_source_hash,
            expected_destination_hash=historical.expected_destination_hash,
            destination_was_absent=historical.destination_was_absent,
            preconditions=dict(historical.preconditions),
            evidence=tuple(
                ReconciliationEvidenceView(
                    phase=phase.phase,
                    data=dict(phase.data),
                    created_at=phase.created_at,
                )
                for phase in historical.phases
            ),
            source=self._view_observation(source),
            destination=self._view_observation(destination),
            temporaries=tuple(
                self._view_observation(
                    item.observation,
                    matches_expected_source=item.matches_expected_source,
                    matches_expected_previous=item.matches_expected_previous,
                    attribution=item.attribution,
                    artifact_role=item.artifact_role,
                )
                for item in temporaries
            ),
            inferences=decision.inferences,
            uncertainties=tuple(dict.fromkeys(uncertainties)),
            incidents=decision.incidents,
            missing_context=decision.missing_context,
            publication_recorded=bool(publication),
            artifact_association_recorded=bool(association),
            artifact_expected_hash=str(
                association.get("artifact_expected_hash", "") or ""
            ),
            artifact_hash=artifact_hash,
            artifact_identity=self._identity_view(
                publication.get("artifact_identity", {})
                or association.get("artifact_identity", {})
            ),
            cleanup_recorded=bool(cleanup),
            cleanup_attempted=cleanup_attempted,
            cleanup_error=cleanup_error,
            publication_reached=bool(publication.get("publication_reached", False)),
            publication_verified=publication_verified,
            publication_durability=str(
                publication.get("durability", "") or ""
            ),
            publication_kind=str(
                publication.get("publication_kind", "") or ""
            ),
            published_hash=str(publication.get("published_hash", "") or ""),
            published_identity=self._identity_view(
                publication.get("published_identity", {})
            ),
            rollback_state=str(publication.get("rollback_state", "") or ""),
            rollback_detail=str(publication.get("rollback_detail", "") or ""),
            post_publication_error=post_publication_error,
            cleanup_eligible=bool(
                publication.get("cleanup_eligible", False)
            ),
            cleanup_confirmed=cleanup_confirmed,
            artifact_name=artifact_name,
            artifact_preserved=artifact_preserved,
            artifact_role=artifact_role,
        )

    @staticmethod
    def _historical(intent: JournalIntentRecordDTO, evidence) -> HistoricalEvidence:
        return HistoricalEvidence(
            intent_id=intent.intent_id,
            operation_id=intent.operation_id,
            plan_id=intent.plan_id,
            reference_id=intent.reference_id,
            relative_path=intent.relative_path,
            operation_kind=intent.operation_kind,
            revision_id=intent.revision_id,
            preconditions=dict(intent.preconditions),
            created_at=intent.created_at,
            status=intent.status,
            completed_at=intent.completed_at,
            phases=tuple(
                JournalPhase(
                    phase=item.phase,
                    data=dict(item.data),
                    created_at=item.created_at,
                )
                for item in evidence
            ),
        )

    @staticmethod
    def _observation(observation: PhysicalObservationDTO) -> PhysicalObservation:
        identity = None
        if observation.identity is not None:
            source = observation.identity
            identity = PhysicalIdentity(
                device=source.device,
                inode=source.inode,
                mode=source.mode,
                size=source.size,
                mtime_ns=source.mtime_ns,
                ctime_ns=source.ctime_ns,
                nlink=source.nlink,
            )
        return PhysicalObservation(
            role=observation.role,
            path=observation.path,
            status=_STATUS_MAP.get(observation.status, ObservationStatus.UNKNOWN),
            kind=_KIND_MAP.get(observation.kind, ObservationKind.NONE),
            sha256=observation.sha256,
            identity=identity,
            error=observation.error,
        )

    @staticmethod
    @staticmethod
    def _identity_view(value) -> ReconciliationIdentityView | None:
        if not isinstance(value, dict) or not value:
            return None
        return ReconciliationIdentityView(
            device=int(value.get("device", 0) or 0),
            inode=int(value.get("inode", 0) or 0),
            mode=int(value.get("mode", 0) or 0),
            size=int(value.get("size", 0) or 0),
            mtime_ns=int(value.get("mtime_ns", 0) or 0),
            ctime_ns=int(value.get("ctime_ns", 0) or 0),
            nlink=int(value.get("nlink", 0) or 0),
        )

    @staticmethod
    def _view_observation(
        observation: PhysicalObservation,
        *,
        matches_expected_source: bool = False,
        matches_expected_previous: bool = False,
        attribution: str = "OBSERVED",
        artifact_role: str = "",
    ) -> ReconciliationObservationView:
        identity = None
        if observation.identity is not None:
            source = observation.identity
            identity = ReconciliationIdentityView(
                device=source.device,
                inode=source.inode,
                mode=source.mode,
                size=source.size,
                mtime_ns=source.mtime_ns,
                ctime_ns=source.ctime_ns,
                nlink=source.nlink,
            )
        return ReconciliationObservationView(
            role=observation.role,
            path=observation.path,
            status=observation.status.value,
            kind=observation.kind.value,
            sha256=observation.sha256,
            identity=identity,
            error=observation.error,
            matches_expected_source=matches_expected_source,
            matches_expected_previous=matches_expected_previous,
            attribution=attribution,
            artifact_role=artifact_role,
        )

    @staticmethod
    def _classification(
        classification: DomainClassification,
    ) -> ReconciliationClassification:
        return ReconciliationClassification(classification.value)

    @staticmethod
    def _unknown(
        intent_id: str,
        reason: str,
        *,
        journal_complete: bool = False,
        missing_context: tuple[str, ...] = (),
    ) -> ReconciliationDiagnosisView:
        return ReconciliationDiagnosisView(
            intent_id=intent_id,
            classification=ReconciliationClassification.UNKNOWN,
            journal_complete=journal_complete,
            physical_complete=False,
            intent_found=False,
            uncertainties=(reason,),
            missing_context=missing_context,
            journal_error=reason if not journal_complete else "",
        )

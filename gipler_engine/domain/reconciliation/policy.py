"""Conservative classification rules for reconciliation diagnostics."""
from __future__ import annotations

from .models import (
    DiagnosisDecision,
    HistoricalEvidence,
    ObservationKind,
    ObservationStatus,
    PhysicalObservation,
    ReconciliationClassification,
    TemporaryObservation,
)

_UNSAFE_STATUSES = {
    ObservationStatus.SYMLINK,
    ObservationStatus.UNSAFE_PATH,
    ObservationStatus.ACCESS_ERROR,
    ObservationStatus.UNSTABLE,
    ObservationStatus.UNKNOWN,
}

_FAILURE_STATUSES = {
    "FAILED_PREPARATION",
    "FAILED_VERIFICATION",
    "BLOCKED",
    "STALE",
    "SKIPPED",
    "CANCELLED",
}


def classify(
    historical: HistoricalEvidence | None,
    source: PhysicalObservation | None,
    destination: PhysicalObservation | None,
    temporaries: tuple[TemporaryObservation, ...] = (),
    *,
    journal_complete: bool,
    physical_complete: bool,
    journal_error: str = "",
    missing_context: tuple[str, ...] = (),
) -> DiagnosisDecision:
    """Classify without upgrading uncertainty into success or failure."""
    inferences: list[str] = []
    uncertainties: list[str] = []
    incidents: list[str] = []
    missing = list(missing_context)

    if journal_error:
        uncertainties.append(f"journal snapshot unavailable: {journal_error}")
    if not journal_complete or historical is None:
        return DiagnosisDecision(
            ReconciliationClassification.UNKNOWN,
            uncertainties=(
                "historical evidence is unavailable or incomplete",
                *uncertainties,
            ),
            missing_context=tuple(missing),
            incidents=tuple(incidents),
        )
    if destination is None:
        return DiagnosisDecision(
            ReconciliationClassification.UNKNOWN,
            uncertainties=("destination was not observed",),
            missing_context=tuple(missing),
            incidents=tuple(incidents),
        )

    expected_source = historical.expected_source_hash
    expected_previous = historical.expected_destination_hash
    status = (historical.status or "").upper()
    phases = historical.phase_names()
    completed = historical.completed_payload()
    completed_status = str(completed.get("status", "") or "").upper()
    published_value = completed.get("published")
    published = published_value if isinstance(published_value, bool) else None
    verified_value = completed.get("verified")
    verified = verified_value if isinstance(verified_value, bool) else None
    has_publishing = "PUBLISHING" in phases
    has_uncertain = "UNCERTAIN" in phases
    has_completed = "COMPLETED" in phases

    destination_regular = (
        destination.status is ObservationStatus.OBSERVED
        and destination.kind is ObservationKind.FILE
        and bool(destination.sha256)
    )
    destination_absent = destination.status is ObservationStatus.ABSENT
    destination_matches_source = bool(
        destination_regular and expected_source
        and destination.sha256 == expected_source
    )
    destination_matches_previous = bool(
        destination_regular and expected_previous
        and destination.sha256 == expected_previous
    )
    destination_other_content = bool(
        destination_regular
        and not destination_matches_source
        and not destination_matches_previous
    )
    destination_unexpected_type = destination.status is ObservationStatus.OBSERVED and (
        destination.kind in {ObservationKind.DIRECTORY, ObservationKind.OTHER}
    )

    if source is not None:
        if source.status is ObservationStatus.SYMLINK:
            incidents.append("source is a symlink and was not followed")
            uncertainties.append("source could not be verified safely")
        elif source.status in {
            ObservationStatus.UNSAFE_PATH,
            ObservationStatus.ACCESS_ERROR,
            ObservationStatus.UNSTABLE,
        }:
            incidents.append(
                f"source observation was inconclusive: {source.status.value}"
                + (f" ({source.error})" if source.error else "")
            )
            uncertainties.append("source observation was inconclusive")

    if destination_matches_source:
        inferences.append(
            "destination content matches the expected source hash; this is "
            "compatible with publication but does not prove authorship"
        )
    elif destination_matches_previous:
        inferences.append(
            "destination content matches the expected previous hash; this is "
            "compatible with a preserved or restored previous version"
        )
    elif destination_other_content:
        inferences.append(
            "destination content matches neither the expected source nor the "
            "expected previous hash"
        )

    unattributed_temporaries = tuple(
        item for item in temporaries
        if item.attribution != "DURABLE_INTENT_ARTIFACT"
    )
    attributed_temporaries = tuple(
        item for item in temporaries
        if item.attribution == "DURABLE_INTENT_ARTIFACT"
    )
    if attributed_temporaries:
        inferences.append(
            "a preserved temporary artifact is durably associated with this intent"
        )
    if unattributed_temporaries:
        uncertainties.append(
            "temporary artifacts without durable intent association are present"
        )
        if any(
            item.observation.status in {
                ObservationStatus.ACCESS_ERROR,
                ObservationStatus.UNSAFE_PATH,
                ObservationStatus.UNSTABLE,
                ObservationStatus.SYMLINK,
            }
            for item in unattributed_temporaries
        ):
            uncertainties.append("one or more temporary artifacts could not be observed safely")
    if not expected_source and not destination_absent:
        uncertainties.append("the journal has no expected source hash")
    if missing:
        uncertainties.append("physical context is incomplete")

    if destination.status in _UNSAFE_STATUSES or not physical_complete:
        return DiagnosisDecision(
            ReconciliationClassification.UNKNOWN,
            inferences=tuple(inferences),
            uncertainties=(
                "destination could not be observed safely or completely",
                *uncertainties,
            ),
            incidents=tuple(incidents),
            missing_context=tuple(missing),
        )

    if (
        destination.status is ObservationStatus.OBSERVED
        and destination.kind is ObservationKind.FILE
        and not destination.sha256
    ):
        return DiagnosisDecision(
            ReconciliationClassification.UNKNOWN,
            inferences=tuple(inferences),
            uncertainties=(
                "destination content hash is unavailable",
                *uncertainties,
            ),
            incidents=tuple(incidents),
            missing_context=tuple(missing),
        )

    if destination_regular and not expected_source:
        return DiagnosisDecision(
            ReconciliationClassification.UNKNOWN,
            inferences=tuple(inferences),
            uncertainties=(
                "destination exists but expected source hash is missing",
                *uncertainties,
            ),
            incidents=tuple(incidents),
            missing_context=tuple(missing),
        )

    def decision(
        classification: ReconciliationClassification,
        *extra_inferences: str,
        extra_uncertainties: tuple[str, ...] = (),
    ) -> DiagnosisDecision:
        return DiagnosisDecision(
            classification,
            inferences=tuple(inferences) + tuple(extra_inferences),
            uncertainties=tuple(uncertainties) + extra_uncertainties,
            incidents=tuple(incidents),
            missing_context=tuple(missing),
        )

    publication = historical.publication_payload()
    association = historical.artifact_association_payload()
    cleanup = historical.cleanup_payload()
    if association:
        inferences.append(
            "a durable artifact association was recorded before publication"
        )
    if cleanup:
        if bool(cleanup.get("confirmed", False)):
            inferences.append("durable evidence records a confirmed cleanup")
        elif bool(cleanup.get("attempted", False)):
            uncertainties.append(
                "cleanup was attempted but not durably confirmed"
            )
    if publication:
        publication_reached = bool(publication.get("publication_reached", False))
        publication_verified = publication.get("verified")
        publication_verified = (
            publication_verified if isinstance(publication_verified, bool) else None
        )
        publication_durability = str(publication.get("durability", "") or "")
        rollback_state = str(
            publication.get("rollback_state", "NOT_APPLICABLE") or "NOT_APPLICABLE"
        )
        if not publication_reached:
            uncertainties.append(
                "PUBLISHED evidence exists but does not record physical publication"
            )
        else:
            if rollback_state == "SUCCEEDED":
                if destination_matches_previous or destination_absent:
                    return decision(
                        ReconciliationClassification.NOT_PUBLISHED,
                        "PUBLISHED evidence records a successful rollback and the "
                        "destination is absent or matches the previous content",
                    )
                if destination_matches_source:
                    return decision(
                        ReconciliationClassification.EVIDENCE_INCONSISTENT,
                        "PUBLISHED evidence records a successful rollback but the "
                        "destination matches the expected source",
                    )
                return decision(
                    ReconciliationClassification.ROLLBACK_UNSAFE,
                    "PUBLISHED evidence records a rollback but the destination is "
                    "neither the source nor the previous content",
                )
            if rollback_state in {"FAILED", "UNSAFE"}:
                return decision(
                    ReconciliationClassification.ROLLBACK_UNSAFE,
                    "PUBLISHED evidence records an unsafe or failed rollback",
                )
            if status == "SUCCEEDED":
                if publication_verified is not True or publication_durability != "confirmed":
                    return decision(
                        ReconciliationClassification.EVIDENCE_INCONSISTENT,
                        "SUCCEEDED is not supported by verified and durable "
                        "PUBLISHED evidence",
                    )
                if destination_matches_source:
                    return decision(
                        ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME,
                        "durable PUBLISHED evidence and current destination agree",
                        extra_uncertainties=(
                            "confirmation is historical; later external changes "
                            "are not excluded",
                        ),
                    )
                return decision(
                    ReconciliationClassification.EVIDENCE_INCONSISTENT,
                    "durable PUBLISHED evidence exists but the current destination "
                    "does not match the expected source",
                )
            if status == "PENDING":
                return decision(
                    ReconciliationClassification.PUBLICATION_OUTCOME_MISSING,
                    "physical publication is recorded but no completion outcome is",
                )
            if status == "UNCONFIRMED" or has_uncertain:
                extra: tuple[str, ...] = ()
                if publication_verified is not True:
                    extra = extra + ("recorded publication was not verified",)
                if publication_durability != "confirmed":
                    extra = extra + ("recorded publication durability was not confirmed",)
                if destination_matches_source:
                    return decision(
                        ReconciliationClassification.PUBLISHED_NOT_JOURNAL_CONFIRMED,
                        "PUBLISHED evidence records publication, but the journal did "
                        "not confirm a completed success",
                        extra_uncertainties=extra,
                    )
                if destination_matches_previous or destination_absent:
                    return decision(
                        ReconciliationClassification.UNKNOWN,
                        "PUBLISHED evidence exists but the current destination is "
                        "not the published content and the final outcome is unresolved",
                        extra_uncertainties=extra,
                    )
                return decision(
                    ReconciliationClassification.ROLLBACK_UNSAFE,
                    "PUBLISHED evidence exists and the destination diverged without "
                    "a successful recorded rollback",
                    extra_uncertainties=extra,
                )
            if status in _FAILURE_STATUSES or status == "FAILED_PUBLICATION":
                if destination_matches_source:
                    return decision(
                        ReconciliationClassification.EVIDENCE_INCONSISTENT,
                        "PUBLISHED evidence contradicts a failure status while the "
                        "destination matches the expected source",
                    )
                return decision(
                    ReconciliationClassification.DESTINATION_DIVERGED,
                    "PUBLISHED evidence exists but the current destination diverged",
                )
    else:
        if association:
            uncertainties.append(
                "artifact association exists but no PUBLISHED phase was durably "
                "recorded (publication outcome remains incomplete)"
            )
        else:
            uncertainties.append(
                "intent has no durable PUBLISHED phase (older journal or crash window)"
            )

    if status == "SUCCEEDED":
        if has_uncertain:
            return decision(
                ReconciliationClassification.EVIDENCE_INCONSISTENT,
                "journal reports SUCCEEDED while also containing an UNCERTAIN phase",
            )
        if published is not True or not has_completed:
            return decision(
                ReconciliationClassification.EVIDENCE_INCONSISTENT,
                "journal reports SUCCEEDED without a durable published/verified completion",
            )
        if destination_matches_source:
            return decision(
                ReconciliationClassification.CONFIRMED_AT_PUBLISH_TIME,
                "journal completion and current destination content agree",
                extra_uncertainties=(
                    "confirmation is historical; later external changes are not excluded",
                ),
            )
        return decision(
            ReconciliationClassification.EVIDENCE_INCONSISTENT,
            "journal reports confirmed publication but the current destination does not match",
        )

    if status == "UNCONFIRMED" or has_uncertain:
        extra = ()
        if not has_uncertain:
            extra = ("uncertainty was not durably recorded in the journal",)
        if destination_matches_source:
            return decision(
                ReconciliationClassification.PUBLISHED_NOT_JOURNAL_CONFIRMED,
                "current destination content is compatible with publication, "
                "but the journal did not confirm it",
                extra_uncertainties=extra,
            )
        if destination_matches_previous:
            return decision(
                ReconciliationClassification.UNKNOWN,
                "the destination matches the previous expected content, but the "
                "rollback or publication outcome is not durable",
                extra_uncertainties=extra,
            )
        if destination_unexpected_type or (
            destination_other_content and not historical.destination_was_absent
        ):
            return decision(
                ReconciliationClassification.ROLLBACK_UNSAFE,
                "journal is uncertain and the destination is not the published "
                "or previous expected content",
                extra_uncertainties=extra,
            )
        if destination_absent and not historical.destination_was_absent:
            return decision(
                ReconciliationClassification.ROLLBACK_UNSAFE,
                "journal is uncertain and the expected previous destination is absent",
                extra_uncertainties=extra,
            )
        return decision(
            ReconciliationClassification.UNKNOWN,
            "journal is uncertain and the physical outcome cannot be resolved",
            extra_uncertainties=extra,
        )

    if not has_completed and status in _FAILURE_STATUSES | {"FAILED_PUBLICATION"}:
        return decision(
            ReconciliationClassification.EVIDENCE_INCONSISTENT,
            "a failure status has no durable completion evidence",
        )

    if status == "PENDING":
        if has_completed:
            return decision(
                ReconciliationClassification.EVIDENCE_INCONSISTENT,
                "intent is PENDING but a COMPLETED phase is present",
            )
        if has_publishing:
            return decision(
                ReconciliationClassification.PUBLICATION_OUTCOME_MISSING,
                "PUBLISHING is durable but no completion or reconciliation outcome is",
            )
        if destination_matches_source:
            return decision(
                ReconciliationClassification.EVIDENCE_INCONSISTENT,
                "destination matches the expected source without a durable "
                "publication outcome",
            )
        if destination_absent or destination_matches_previous:
            return decision(
                ReconciliationClassification.NOT_PUBLISHED,
                "no durable publication outcome exists and the destination is "
                "absent or still matches the previous expected content",
            )
        return decision(
            ReconciliationClassification.DESTINATION_DIVERGED,
            "the destination diverged without a durable publication outcome",
        )

    if status in _FAILURE_STATUSES or status == "FAILED_PUBLICATION":
        if published is True or verified is True:
            return decision(
                ReconciliationClassification.EVIDENCE_INCONSISTENT,
                "a failure status contains published or verified completion data",
            )
        if destination_matches_source:
            return decision(
                ReconciliationClassification.EVIDENCE_INCONSISTENT,
                "the journal reports no publication but the destination matches "
                "the expected source",
            )
        if destination_matches_previous or destination_absent:
            extra = ()
            if status == "FAILED_PUBLICATION":
                extra = (
                    "a failure path can hide a publication completed before an "
                    "exception, so current absence is not absolute proof",
                )
            if has_publishing:
                extra = extra + (
                    "PUBLISHING was durable, so a publication attempt may have occurred",
                )
            return decision(
                ReconciliationClassification.NOT_PUBLISHED,
                "journal reports a pre-publication or failed publication and the "
                "destination is absent or unchanged",
                extra_uncertainties=extra,
            )
        return decision(
            ReconciliationClassification.DESTINATION_DIVERGED,
            "journal reports failure but the destination contains other content",
        )

    return decision(
        ReconciliationClassification.UNKNOWN,
        f"unrecognized journal status: {status or completed_status or '<empty>'}",
    )

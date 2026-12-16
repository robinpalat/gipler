"""Read-only assessment of possible recovery actions."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace

from ...contracts.queries import RecoveryIncidentQuery
from ...contracts.read_models import (
    RecoveryActionContextView,
    RecoveryActionPlanView,
    RecoveryActionView,
    RecoveryIncidentView,
)
from ...contracts.results import (
    RecoveryActionCertainty,
    RecoveryActionType,
    RecoveryCondition,
    RecoveryPlanState,
)


class RecoveryActionPlanner:
    """Build an explicit, non-executable recovery proposal for one incident."""

    def __init__(self, recovery_service) -> None:
        self.recovery_service = recovery_service

    def plan(self, query: RecoveryIncidentQuery) -> RecoveryActionPlanView:
        incident = self.recovery_service.get_incident(query)
        return self._build_plan(incident, query)

    def validate(
        self, plan: RecoveryActionPlanView, query: RecoveryIncidentQuery
    ) -> RecoveryActionPlanView:
        current = self.plan(query)
        if current.plan_id == plan.plan_id:
            return current
        return replace(
            plan,
            state=RecoveryPlanState.OBSOLETE,
            execution_authorized=False,
            uncertainties=tuple(dict.fromkeys((
                *plan.uncertainties,
                "the recovery plan is obsolete because the incident, journal "
                "evidence or physical observation changed",
            ))),
        )

    # -- plan construction ---------------------------------------------
    def _build_plan(self, incident: RecoveryIncidentView,
                    query: RecoveryIncidentQuery) -> RecoveryActionPlanView:
        diagnosis = incident.diagnosis
        context = RecoveryActionContextView(
            workspace_id=incident.workspace_id,
            master_root=incident.master_root,
            reference_root=incident.reference_root,
            verified=incident.context_verified,
            explicit=bool(query.master_root and query.reference_root),
            error=incident.context_error,
            missing_context=incident.missing_context,
            historical_master_root=incident.historical_master_root,
            historical_reference_root=incident.historical_reference_root,
            historical_verified=incident.historical_verified,
            historical_error=incident.historical_error,
            physical_verified=incident.physical_verified,
        )
        context_available = not incident.context_error and not incident.missing_context
        destructive_context = (
            incident.context_verified
            and incident.historical_verified
            and context_available
            and context.explicit
        )
        conditions = set(incident.conditions)
        actions: list[RecoveryActionView] = []
        target = incident.relative_path or incident.intent_id

        def add(action_type: RecoveryActionType, action_target: str,
                admissible: bool, reason: str, *,
                preconditions: tuple[str, ...] = (),
                evidence: tuple[str, ...] = (),
                risks: tuple[str, ...] = (),
                certainty: RecoveryActionCertainty =
                RecoveryActionCertainty.UNKNOWN,
                invalidations: tuple[str, ...] = ()) -> None:
            action_id = (
                f"{incident.intent_id}:{action_type.value}:"
                f"{action_target or '-'}"
            )
            actions.append(RecoveryActionView(
                action_id=action_id,
                intent_id=incident.intent_id,
                action_type=action_type,
                target=action_target,
                admissible=admissible,
                reason=reason,
                preconditions=preconditions,
                evidence=evidence,
                risks=risks,
                certainty=certainty,
                invalidation_conditions=invalidations,
            ))

        common_invalidations = (
            "journal evidence for the intent changes",
            "workspace or physical context changes",
            "destination identity or hash changes",
            "artifact identity or hash changes",
            "incident conditions change",
        )

        add(
            RecoveryActionType.VERIFY_DESTINATION,
            target,
            context_available and not incident.context_error,
            (
                "re-observe destination and associated artifacts before any "
                "future decision"
                if context_available and not incident.context_error
                else "physical roots are missing or contradictory"
            ),
            preconditions=(
                "physical roots are available",
                "observation remains read-only",
            ),
            evidence=("reconciliation diagnosis", "physical observation"),
            risks=("observation is point-in-time",),
            certainty=(
                RecoveryActionCertainty.MEDIUM
                if incident.context_verified
                else RecoveryActionCertainty.LOW
            ),
            invalidations=common_invalidations,
        )

        if diagnosis is None:
            add(
                RecoveryActionType.MANUAL_REVIEW,
                target,
                True,
                "diagnosis is incomplete; manual inspection is required",
                evidence=("journal snapshot",),
                risks=("incomplete evidence",),
                certainty=RecoveryActionCertainty.UNKNOWN,
                invalidations=common_invalidations,
            )
            return self._plan(incident, query, context, actions, common_invalidations)

        expected_source = diagnosis.published_hash or diagnosis.expected_source_hash
        expected_previous = diagnosis.expected_destination_hash
        dest = diagnosis.destination
        dest_safe = bool(
            dest is not None
            and dest.status == "OBSERVED"
            and dest.kind == "FILE"
            and dest.sha256
        )
        dest_matches_published = bool(
            dest_safe and expected_source and dest.sha256 == expected_source
        )
        dest_matches_previous = bool(
            dest_safe and expected_previous and dest.sha256 == expected_previous
        )
        publication_ok = bool(
            diagnosis.publication_recorded
            and diagnosis.publication_reached
            and diagnosis.publication_verified is True
            and diagnosis.publication_durability == "confirmed"
        )
        rollback_state = (diagnosis.rollback_state or "").upper()
        cleanup_confirmed = diagnosis.cleanup_confirmed is True
        cleanup_eligible = diagnosis.cleanup_eligible
        artifact_name = diagnosis.artifact_name
        artifact_role = (diagnosis.artifact_role or "").upper()
        artifact_expected_hash = (
            diagnosis.artifact_hash
            or diagnosis.artifact_expected_hash
            or (
                expected_previous
                if artifact_role == "PREVIOUS_CONTENT"
                else expected_source
            )
        )
        associated = tuple(incident.associated_artifacts)
        matching = tuple(
            item for item in associated
            if artifact_name and os.path.basename(item.path) == artifact_name
        )
        artifact_present = bool(matching)
        artifact_ok = bool(
            artifact_present
            and artifact_expected_hash
            and all(
                item.status == "OBSERVED"
                and item.kind == "FILE"
                and item.sha256 == artifact_expected_hash
                and _identity_matches(diagnosis.artifact_identity, item)
                for item in matching
            )
        )
        inconsistent = bool({
            RecoveryCondition.EVIDENCE_INCONSISTENT,
            RecoveryCondition.ARTIFACT_DIVERGED,
        } & conditions)
        recovery_incomplete = RecoveryCondition.RECOVERY_INCOMPLETE in conditions
        unique_previous = bool(
            artifact_role == "PREVIOUS_CONTENT"
            and not publication_ok
        )

        for item in associated:
            add(
                RecoveryActionType.KEEP_ARTIFACT,
                item.path,
                True,
                "preserve the durable intent artifact without modifying it",
                evidence=("ARTIFACT_RESERVED", "PUBLISHED", "physical observation"),
                risks=("artifact may be stale or externally modified",),
                certainty=(
                    RecoveryActionCertainty.HIGH if artifact_ok
                    else RecoveryActionCertainty.LOW
                ),
                invalidations=common_invalidations,
            )
        if artifact_name and not artifact_present:
            add(
                RecoveryActionType.KEEP_ARTIFACT,
                artifact_name,
                False,
                "the durably associated artifact is absent",
                evidence=("ARTIFACT_RESERVED", "PUBLISHED"),
                risks=("missing artifact",),
                certainty=RecoveryActionCertainty.UNKNOWN,
                invalidations=common_invalidations,
            )
        for item in incident.unattributed_artifacts:
            add(
                RecoveryActionType.KEEP_ARTIFACT,
                item.path,
                True,
                "preserve an unattributed temporary; it cannot be safely removed",
                evidence=("physical observation",),
                risks=("artifact is not associated with this intent",),
                certainty=RecoveryActionCertainty.LOW,
                invalidations=common_invalidations,
            )

        remove_preconditions = (
            "context verified against workspace configuration",
            "artifact identity and hash match durable evidence",
            "durable publication or rollback evidence proves the artifact is no longer needed",
            "no contradictory incident evidence",
        )
        remove_reason = ""
        remove_allowed = False
        if recovery_incomplete:
            remove_reason = (
                "an earlier recovery action is incomplete; manual review is required"
            )
        elif not destructive_context:
            if not incident.historical_verified:
                remove_reason = (
                    "destructive actions require the roots recorded by the "
                    "interrupted execution: "
                    + (
                        incident.historical_error
                        or "historical provenance is not verified"
                    )
                )
            else:
                remove_reason = (
                    "destructive actions require explicit caller roots "
                    "verified against the workspace"
                )
        elif not artifact_present:
            remove_reason = "associated artifact is missing"
        elif not artifact_ok:
            remove_reason = (
                "artifact identity or hash does not match durable evidence"
            )
        elif cleanup_confirmed:
            remove_reason = "cleanup is already confirmed"
        elif inconsistent:
            remove_reason = "incident evidence is contradictory or divergent"
        elif unique_previous:
            remove_reason = (
                "artifact may be the only recoverable copy of previous content"
            )
        elif artifact_role == "STAGING_COPY":
            if publication_ok and dest_matches_published:
                remove_allowed = True
                remove_reason = (
                    "staging is a duplicate of a verified durable publication"
                )
            else:
                remove_reason = (
                    "publication is not verified, durable and reflected at destination"
                )
        elif artifact_role == "ROLLED_BACK_COPY":
            if rollback_state == "SUCCEEDED" and dest_matches_previous:
                remove_allowed = True
                remove_reason = (
                    "rollback is durably confirmed and previous content is restored"
                )
            else:
                remove_reason = (
                    "rollback is not durably verified at destination"
                )
        elif artifact_role == "PREVIOUS_CONTENT":
            if publication_ok and cleanup_eligible and dest_matches_published:
                remove_allowed = True
                remove_reason = (
                    "publication is verified and durable; previous content is "
                    "no longer needed"
                )
            else:
                remove_reason = (
                    "durable evidence does not prove previous content is expendable"
                )
        else:
            remove_reason = "artifact role is not eligible for removal"
        add(
            RecoveryActionType.REMOVE_STAGING,
            artifact_name or target,
            remove_allowed,
            remove_reason,
            preconditions=remove_preconditions,
            evidence=("ARTIFACT_RESERVED", "PUBLISHED", "CLEANUP"),
            risks=(
                "deleting the only recoverable previous copy",
                "removing an artifact that changed after observation",
            ),
            certainty=(
                RecoveryActionCertainty.HIGH if remove_allowed
                else RecoveryActionCertainty.UNKNOWN
            ),
            invalidations=common_invalidations,
        )
        if incident.unattributed_artifacts:
            add(
                RecoveryActionType.REMOVE_STAGING,
                target,
                False,
                "unattributed temporaries cannot be removed by this plan",
                evidence=("physical observation",),
                risks=("unattributed artifact may belong to another operation",),
                certainty=RecoveryActionCertainty.UNKNOWN,
                invalidations=common_invalidations,
            )

        restore_reason = ""
        restore_allowed = False
        if recovery_incomplete:
            restore_reason = (
                "an earlier recovery action is incomplete; manual review is required"
            )
        elif artifact_role != "PREVIOUS_CONTENT":
            restore_reason = "no previous-content artifact is durably associated"
        elif not destructive_context:
            if not incident.historical_verified:
                restore_reason = (
                    "restore requires the roots recorded by the interrupted "
                    "execution: "
                    + (
                        incident.historical_error
                        or "historical provenance is not verified"
                    )
                )
            else:
                restore_reason = (
                    "restore requires explicit caller roots verified against "
                    "the workspace"
                )
        elif not artifact_present:
            restore_reason = "previous-content artifact is missing"
        elif not artifact_ok:
            restore_reason = (
                "previous-content artifact identity or hash is not verified"
            )
        elif not publication_ok:
            restore_reason = (
                "durable publication evidence is insufficient for a safe restore"
            )
        elif rollback_state in {"SUCCEEDED", "UNSAFE", "FAILED"}:
            restore_reason = "rollback state does not permit a restore proposal"
        elif not dest_safe:
            restore_reason = "destination could not be observed safely"
        elif dest_matches_previous:
            restore_reason = "destination already matches previous content"
        elif not dest_matches_published:
            restore_reason = (
                "destination contains unknown or externally modified content"
            )
        elif cleanup_confirmed:
            restore_reason = "cleanup is already confirmed"
        elif inconsistent:
            restore_reason = "incident evidence is contradictory or divergent"
        else:
            restore_allowed = True
            restore_reason = (
                "durable previous content is verified and destination is the "
                "known published content"
            )
        add(
            RecoveryActionType.RESTORE_PREVIOUS_CONTENT,
            artifact_name or target,
            restore_allowed,
            restore_reason,
            preconditions=(
                "context verified against workspace configuration",
                "previous artifact hash and identity match durable evidence",
                "destination is the known published content",
                "no external modification or contradictory evidence",
                "future execution must revalidate all preconditions",
            ),
            evidence=("ARTIFACT_RESERVED", "PUBLISHED", "CLEANUP", "physical observation"),
            risks=(
                "overwriting content changed after observation",
                "restoring the wrong historical version",
            ),
            certainty=(
                RecoveryActionCertainty.HIGH if restore_allowed
                else RecoveryActionCertainty.UNKNOWN
            ),
            invalidations=common_invalidations,
        )

        add(
            RecoveryActionType.NO_ACTION,
            target,
            not incident.conditions,
            (
                "no recovery issues are currently identified"
                if not incident.conditions
                else "the incident has unresolved conditions"
            ),
            evidence=("recovery incident", "reconciliation diagnosis"),
            risks=("conditions may change",),
            certainty=(
                RecoveryActionCertainty.HIGH if not incident.conditions
                else RecoveryActionCertainty.UNKNOWN
            ),
            invalidations=common_invalidations,
        )
        add(
            RecoveryActionType.MANUAL_REVIEW,
            incident.intent_id,
            bool(incident.conditions or not incident.complete),
            (
                "manual review is required for unresolved conditions"
                if incident.conditions or not incident.complete
                else "no manual review is required for a clean completed intent"
            ),
            evidence=("recovery incident", "reconciliation diagnosis"),
            risks=("manual action may be unsafe without revalidation",),
            certainty=RecoveryActionCertainty.UNKNOWN,
            invalidations=common_invalidations,
        )
        return self._plan(incident, query, context, actions, common_invalidations)

    def _plan(self, incident: RecoveryIncidentView,
              query: RecoveryIncidentQuery,
              context: RecoveryActionContextView,
              actions: list[RecoveryActionView],
              common_invalidations: tuple[str, ...]) -> RecoveryActionPlanView:
        fingerprint = _fingerprint(incident, query)
        admissible = tuple(item for item in actions if item.admissible)
        rejected = tuple(item for item in actions if not item.admissible)
        preconditions = tuple(dict.fromkeys(
            value for item in admissible for value in item.preconditions
        ))
        risks = tuple(dict.fromkeys(
            value for item in actions for value in item.risks
        ))
        invalidations = tuple(dict.fromkeys((
            *common_invalidations,
            *(value for item in actions for value in item.invalidation_conditions),
        )))
        state = (
            RecoveryPlanState.BLOCKED
            if incident.journal_error and not admissible
            else RecoveryPlanState.PROPOSED
        )
        return RecoveryActionPlanView(
            plan_id=f"recovery-plan-{fingerprint[:24]}",
            intent_id=incident.intent_id,
            incident_id=incident.intent_id,
            state=state,
            execution_authorized=False,
            fingerprint=fingerprint,
            context=context,
            evidence_sources=tuple(dict.fromkeys((
                *incident.phases,
                "physical observation",
                "reconciliation diagnosis",
            ))),
            actions=tuple(actions),
            admissible_action_ids=tuple(item.action_id for item in admissible),
            rejected_action_ids=tuple(item.action_id for item in rejected),
            incident_conditions=incident.conditions,
            preconditions=preconditions,
            risks=risks,
            uncertainties=tuple(dict.fromkeys((
                *incident.uncertainties,
                *(
                    (
                        "physical root identity (device/inode) is not "
                        "recorded in the intent; only path provenance is "
                        "verified",
                    )
                    if (
                        not incident.physical_verified
                        and any(
                            action.action_type in _DESTRUCTIVE_ACTIONS
                            for action in actions
                        )
                    )
                    else ()
                ),
            ))),
            invalidation_conditions=invalidations,
        )


_DESTRUCTIVE_ACTIONS = frozenset({
    RecoveryActionType.REMOVE_STAGING,
    RecoveryActionType.RESTORE_PREVIOUS_CONTENT,
})


def _identity_matches(expected, observation) -> bool:
    if expected is None or observation.identity is None:
        return False
    if expected.device and observation.identity.device and (
        expected.device != observation.identity.device
    ):
        return False
    if expected.inode and observation.identity.inode and (
        expected.inode != observation.identity.inode
    ):
        return False
    return bool(expected.device or expected.inode)


def _fingerprint(incident: RecoveryIncidentView,
                 query: RecoveryIncidentQuery) -> str:
    diagnosis = incident.diagnosis
    payload = {
        "intent_id": incident.intent_id,
        "status": incident.intent_status,
        "phases": incident.phases,
        "conditions": [item.value for item in incident.conditions],
        "context": {
            "workspace_id": incident.workspace_id,
            "master_root": incident.master_root,
            "reference_root": incident.reference_root,
            "verified": incident.context_verified,
            "error": incident.context_error,
            "missing": incident.missing_context,
        },
        "diagnosis": None if diagnosis is None else {
            "classification": diagnosis.classification.value,
            "journal_complete": diagnosis.journal_complete,
            "physical_complete": diagnosis.physical_complete,
            "artifact_name": diagnosis.artifact_name,
            "artifact_preserved": diagnosis.artifact_preserved,
            "artifact_identity": _identity_payload(diagnosis.artifact_identity),
            "artifact_expected_hash": diagnosis.artifact_expected_hash,
            "publication_recorded": diagnosis.publication_recorded,
            "publication_reached": diagnosis.publication_reached,
            "publication_verified": diagnosis.publication_verified,
            "publication_durability": diagnosis.publication_durability,
            "published_hash": diagnosis.published_hash,
            "rollback_state": diagnosis.rollback_state,
            "cleanup_confirmed": diagnosis.cleanup_confirmed,
            "cleanup_eligible": diagnosis.cleanup_eligible,
            "destination": _observation_payload(diagnosis.destination),
            "source": _observation_payload(diagnosis.source),
            "temporaries": [
                _observation_payload(item) for item in diagnosis.temporaries
            ],
        },
    }
    encoded = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _identity_payload(identity) -> dict | None:
    if identity is None:
        return None
    return {
        "device": identity.device,
        "inode": identity.inode,
        "mode": identity.mode,
        "size": identity.size,
        "mtime_ns": identity.mtime_ns,
        "ctime_ns": identity.ctime_ns,
        "nlink": identity.nlink,
    }


def _observation_payload(item) -> dict | None:
    if item is None:
        return None
    identity = item.identity
    return {
        "path": item.path,
        "status": item.status,
        "kind": item.kind,
        "sha256": item.sha256,
        "identity": None if identity is None else {
            "device": identity.device,
            "inode": identity.inode,
            "mode": identity.mode,
            "size": identity.size,
            "mtime_ns": identity.mtime_ns,
            "ctime_ns": identity.ctime_ns,
            "nlink": identity.nlink,
        },
        "attribution": item.attribution,
        "artifact_role": item.artifact_role,
    }

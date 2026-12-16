"""Controlled, single-action recovery execution with mandatory revalidation."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from ...contracts.commands import ExecuteRecoveryAction
from ...contracts.errors import Blocked
from ...contracts.queries import RecoveryIncidentQuery
from ...contracts.read_models import (
    RecoveryActionResultView,
    RecoveryIncidentView,
)
from ...contracts.results import (
    EXECUTABLE_RECOVERY_ACTIONS,
    RecoveryActionType,
    RecoveryExecutionState,
    RecoveryPlanState,
)


class _RecoveryAuthorityError(Exception):
    """Raised when durable authority cannot be secured for a recovery effect."""


class RecoveryActionExecutor:
    """Execute exactly one explicitly confirmed recovery action.

    This service never executes actions in bulk, never retries and never
    performs automatic recovery at startup.
    """

    _EXECUTABLE = EXECUTABLE_RECOVERY_ACTIONS

    def __init__(self, planner, recovery_service, evidence_store,
                 safe_publisher, authority=None) -> None:
        self.planner = planner
        self.recovery_service = recovery_service
        self.evidence = evidence_store
        self.publisher = safe_publisher
        self.authority = authority

    def execute(self, command: ExecuteRecoveryAction) -> RecoveryActionResultView:
        plan = command.plan
        if plan is None:
            return self._blocked("", "", None, "recovery plan is required")
        if plan.state is RecoveryPlanState.OBSOLETE:
            return self._stale(plan, command.action_id, "recovery plan is obsolete")
        if plan.state is RecoveryPlanState.BLOCKED:
            return self._blocked(
                plan.intent_id, command.action_id, plan,
                "recovery plan is blocked",
            )
        if not command.action_id:
            return self._blocked(plan.intent_id, "", plan, "action id is required")
        if command.confirmation != command.action_id:
            return self._blocked(
                plan.intent_id, command.action_id, plan,
                "explicit confirmation must match the action id",
            )
        action = next(
            (item for item in plan.actions
             if item.action_id == command.action_id),
            None,
        )
        if action is None:
            return self._blocked(
                plan.intent_id, command.action_id, plan,
                "action does not belong to the plan",
            )
        if action.action_type not in self._EXECUTABLE:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "action type is not destructively executable",
            )
        if not action.admissible:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                f"action is not admissible: {action.reason}",
                action.action_type,
            )
        if not self._same_context(plan, command):
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "execution context does not match the plan context",
                action.action_type,
            )

        query = RecoveryIncidentQuery(
            intent_id=plan.intent_id,
            workspace_id=plan.context.workspace_id,
            master_root=plan.context.master_root,
            reference_root=plan.context.reference_root,
        )
        try:
            current = self.planner.plan(query)
        except Exception as exc:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                f"revalidation failed: {type(exc).__name__}: {exc}",
            )
        if current.plan_id != plan.plan_id:
            return self._stale(
                plan, action.action_id,
                "plan fingerprint changed during revalidation",
            )
        current_action = next(
            (item for item in current.actions
             if item.action_id == action.action_id),
            None,
        )
        if current_action is None or not current_action.admissible:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "action is no longer admissible under current evidence",
                action.action_type,
            )
        # La procedencia histórica se revalida aquí: no basta con que las
        # raíces del plan coincidan con las del comando.
        if not current.context.historical_verified:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "historical root provenance is not verified: "
                + (
                    current.context.historical_error
                    or "unknown reason"
                ),
                action.action_type,
            )
        try:
            incident = self.recovery_service.get_incident(query)
        except Exception as exc:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                f"incident revalidation failed: {type(exc).__name__}: {exc}",
            )
        if action.action_type is RecoveryActionType.REMOVE_STAGING:
            return self._remove_staging(plan, action, incident, query)
        return self._restore_previous(plan, action, incident, query)

    # -- durable authority around physical recovery effects ------------
    def _recovery_effect_id(self, plan, action) -> str:
        return (
            f"recovery:{plan.intent_id}:{action.action_id}:"
            f"{uuid.uuid4().hex}"
        )

    def _acquire_authority(self, plan, action, entries):
        if self.authority is None:
            return None
        from ...authority.identity import FILE, IdentityError, resolve_target
        from ...authority.service import ScopeRequest

        scopes = []
        for path, mode in entries:
            if not path:
                raise _RecoveryAuthorityError(
                    "recovery path is not available under durable authority"
                )
            try:
                identity = resolve_target(path, FILE)
            except IdentityError as exc:
                raise _RecoveryAuthorityError(
                    f"recovery identity error: {exc}"
                ) from exc
            scopes.append(ScopeRequest(identity, mode))
        effect_id = self._recovery_effect_id(plan, action)
        try:
            acquisition = self.authority.acquire(scopes, request_key=effect_id)
        except Exception as exc:
            raise _RecoveryAuthorityError(
                f"durable authority acquisition failed: {exc}"
            ) from exc
        try:
            self.authority.begin_build(acquisition)
            self.authority.record_created(acquisition, effect_id)
            self.authority.link(acquisition, effect_id)
        except Exception as exc:
            acquisition.abort()
            raise _RecoveryAuthorityError(
                f"durable authority linkage failed: {exc}"
            ) from exc
        return acquisition

    def _validate_authority(self, acquisition) -> None:
        if acquisition is None:
            return
        for resource_id in acquisition.resource_ids:
            acquisition.mark_effect()
            try:
                acquisition.validate(resource_id, "EXCLUSIVE")
            except Exception as exc:
                raise Blocked(
                    f"durable authority validation failed: {exc}"
                ) from exc

    def _settle_authority(self, acquisition, *, uncertain: bool) -> None:
        if acquisition is None:
            return
        if uncertain:
            acquisition.mark_recovery("recovery effect outcome uncertain")
        else:
            acquisition.close()

    def _rotate_restored_destination(self, acquisition, destination: str) -> bool:
        if acquisition is None:
            return True
        from ...authority.identity import FILE, IdentityError, resolve_target
        from ...authority.lock import EXCLUSIVE, PHASE_OBJECT, LockSpec

        path = os.path.realpath(os.path.abspath(destination))
        resource_id = None
        for candidate in acquisition.resource_ids:
            resource = self.authority.store.get_resource(candidate)
            if os.path.realpath(resource.get("canonical_path") or "") == path:
                resource_id = candidate
                break
        if resource_id is None:
            return True
        try:
            current = resolve_target(path, FILE)
            resource = self.authority.store.get_resource(resource_id)
            if (
                current.object_key is None
                or current.object_id is None
                or resource.get("object_id") == current.object_id
            ):
                return True
            acquisition.extend_locks([
                LockSpec(current.object_key, EXCLUSIVE, PHASE_OBJECT)
            ])
            self.authority.store.rotate_object(
                resource_id, current, acquisition.acquisition_id
            )
            return True
        except Exception:
            return False

    # -- REMOVE_STAGING ------------------------------------------------
    def _remove_staging(self, plan, action, incident: RecoveryIncidentView,
                        query: RecoveryIncidentQuery):
        validation = self._validate_artifact(incident, action, require_previous=False)
        if validation["error"]:
            return self._blocked(
                plan.intent_id, action.action_id, plan, validation["error"]
            )
        if not plan.context.verified or not plan.context.explicit:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "destructive execution requires explicit verified context",
            )
        destination = self._destination_path(incident)
        if not destination:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "destination path is not safely available",
            )
        before = self._before_state(incident, validation)
        started = self._write_phase(
            plan.intent_id, "RECOVERY_STARTED", {
                "action_id": action.action_id,
                "action_type": action.action_type.value,
                "plan_id": plan.plan_id,
                "plan_fingerprint": plan.fingerprint,
                "before": before,
                "started_at": self._now(),
            },
        )
        if not started:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "recovery start evidence could not be persisted",
            )
        phases = ["RECOVERY_STARTED"]
        acquisition = None
        try:
            acquisition = self._acquire_authority(
                plan, action,
                [(validation["artifact"].path, "EXCLUSIVE")],
            )
            self._validate_authority(acquisition)
        except Exception as exc:
            self._settle_authority(acquisition, uncertain=False)
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                f"durable authority unavailable: {exc}",
            )
        settled = False
        try:
            try:
                confirmed, error = self.publisher.cleanup_artifact(
                    destination,
                    os.path.basename(validation["artifact"].path),
                    validation["identity"],
                    validation["hash"],
                )
            except Exception as exc:
                confirmed, error = False, f"{type(exc).__name__}: {exc}"
            cleanup_data = {
                "action_id": action.action_id,
                "artifact_name": validation["artifact_name"],
                "attempted": True,
                "confirmed": bool(confirmed),
                "error": error,
                "recorded_at": self._now(),
            }
            if self._write_phase(plan.intent_id, "RECOVERY_CLEANUP", cleanup_data):
                phases.append("RECOVERY_CLEANUP")
            after_incident = self._observe_after(query)
            after = self._after_state(after_incident, validation["artifact_name"])
            artifact_absent = not bool(after.get("artifact_present"))
            physical_changed = artifact_absent
            if confirmed and artifact_absent:
                state = RecoveryExecutionState.SUCCEEDED
                message = "staging removed and verified absent"
            elif physical_changed:
                state = RecoveryExecutionState.RECONCILIATION_REQUIRED
                message = (
                    "artifact appears absent but cleanup durability was not confirmed"
                    + (f": {error}" if error else "")
                )
            else:
                state = RecoveryExecutionState.FAILED
                message = error or "artifact was not removed"
            result = self._finish(
                plan, action, state, message,
                physical_changed=physical_changed,
                before=before, after=after,
                artifact_name=validation["artifact_name"],
                preserved_artifacts=tuple(
                    item.path for item in after_incident.unattributed_artifacts
                ) + tuple(
                    item.path for item in after_incident.associated_artifacts
                ),
                phases=phases,
            )
            self._settle_authority(
                acquisition,
                uncertain=(
                    state is RecoveryExecutionState.RECONCILIATION_REQUIRED
                    or not result.evidence_recorded
                ),
            )
            settled = True
            return result
        finally:
            if not settled:
                self._settle_authority(acquisition, uncertain=True)

    # -- RESTORE_PREVIOUS_CONTENT -------------------------------------
    def _restore_previous(self, plan, action, incident: RecoveryIncidentView,
                          query: RecoveryIncidentQuery):
        validation = self._validate_artifact(incident, action, require_previous=True)
        if validation["error"]:
            return self._blocked(
                plan.intent_id, action.action_id, plan, validation["error"]
            )
        if not plan.context.verified or not plan.context.explicit:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "restore requires explicit verified context",
            )
        diagnosis = incident.diagnosis
        destination = self._destination_path(incident)
        if not destination:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "destination path is not safely available",
            )
        destination_observation = diagnosis.destination if diagnosis else None
        published_hash = (
            (diagnosis.published_hash or diagnosis.expected_source_hash)
            if diagnosis else ""
        )
        previous_hash = validation["hash"]
        if (
            destination_observation is None
            or destination_observation.status != "OBSERVED"
            or destination_observation.kind != "FILE"
            or not published_hash
            or destination_observation.sha256 != published_hash
        ):
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "destination is not the known published content",
            )
        before = self._before_state(incident, validation)
        started = self._write_phase(
            plan.intent_id, "RECOVERY_STARTED", {
                "action_id": action.action_id,
                "action_type": action.action_type.value,
                "plan_id": plan.plan_id,
                "plan_fingerprint": plan.fingerprint,
                "before": before,
                "started_at": self._now(),
            },
        )
        if not started:
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                "recovery start evidence could not be persisted",
            )
        phases = ["RECOVERY_STARTED"]
        acquisition = None
        try:
            acquisition = self._acquire_authority(
                plan, action,
                [
                    (destination, "EXCLUSIVE"),
                    (validation["artifact"].path, "EXCLUSIVE"),
                ],
            )
            self._validate_authority(acquisition)
        except Exception as exc:
            self._settle_authority(acquisition, uncertain=False)
            return self._blocked(
                plan.intent_id, action.action_id, plan,
                f"durable authority unavailable: {exc}",
            )
        settled = False
        try:
            def record_association(data):
                payload = dict(data)
                payload.update({
                    "action_id": action.action_id,
                    "plan_fingerprint": plan.fingerprint,
                    "recovery": True,
                })
                self.evidence.record_phase(
                    plan.intent_id, "RECOVERY_ARTIFACT_RESERVED", payload
                )

            from ...contracts.dto import PublishRequest

            try:
                publish_result = self.publisher.publish(PublishRequest(
                    intent_id=plan.intent_id,
                    source_path=validation["artifact"].path,
                    destination_path=destination,
                    entry_kind="RECOVERY_RESTORE",
                    expected_source_hash=previous_hash,
                    expected_previous_hash=published_hash,
                    expected_destination_absent=False,
                    association_recorder=record_association,
                ))
            except Exception as exc:
                self._settle_authority(acquisition, uncertain=True)
                settled = True
                return self._finish(
                    plan, action, RecoveryExecutionState.RECONCILIATION_REQUIRED,
                    f"restore raised after starting: {type(exc).__name__}: {exc}",
                    physical_changed=True,
                    before=before,
                    after={},
                    artifact_name=validation["artifact_name"],
                    preserved_artifacts=(validation["artifact"].path,),
                    phases=phases,
                )
            published = bool(getattr(publish_result, "published", False))
            if not published:
                state = (
                    RecoveryExecutionState.BLOCKED
                    if getattr(publish_result, "status", "") == "BLOCKED"
                    else RecoveryExecutionState.FAILED
                )
                self._settle_authority(acquisition, uncertain=False)
                settled = True
                return self._finish(
                    plan, action, state,
                    str(getattr(publish_result, "detail", "") or "restore did not publish"),
                    physical_changed=False,
                    before=before,
                    after={},
                    artifact_name=validation["artifact_name"],
                    preserved_artifacts=(validation["artifact"].path,),
                    phases=phases,
                )

            published_data = {
                "action_id": action.action_id,
                "action_type": action.action_type.value,
                "plan_id": plan.plan_id,
                "plan_fingerprint": plan.fingerprint,
                "publication": self._publication_payload(publish_result),
                "before": before,
                "recorded_at": self._now(),
            }
            if not self._write_phase(
                plan.intent_id, "RECOVERY_PUBLISHED", published_data
            ):
                self._settle_authority(acquisition, uncertain=True)
                settled = True
                return self._finish(
                    plan, action, RecoveryExecutionState.RECONCILIATION_REQUIRED,
                    "restore occurred but recovery publication evidence was not durable",
                    physical_changed=True,
                    before=before,
                    after={},
                    artifact_name=validation["artifact_name"],
                    preserved_artifacts=(
                        validation["artifact"].path,
                        self._result_artifact_path(
                            plan, publish_result, destination
                        ),
                    ),
                    phases=phases,
                )
            phases.append("RECOVERY_PUBLISHED")

            success = bool(
                getattr(publish_result, "verified", False)
                and getattr(publish_result, "durability", "") == "confirmed"
                and getattr(publish_result, "rollback_state", "NOT_APPLICABLE")
                in {"NOT_APPLICABLE", "NOT_ATTEMPTED"}
            )
            cleanup_confirmed = False
            cleanup_error = ""
            cleanup_name = str(getattr(publish_result, "artifact_name", "") or "")
            preserved = [validation["artifact"].path]
            rotation_ok = True
            if success:
                if cleanup_name:
                    try:
                        cleanup_confirmed, cleanup_error = (
                            self.publisher.cleanup_artifact(
                                destination,
                                cleanup_name,
                                dict(
                                    getattr(
                                        publish_result,
                                        "artifact_identity",
                                        {},
                                    ) or {}
                                ),
                                str(
                                    getattr(publish_result, "artifact_hash", "")
                                    or ""
                                ),
                            )
                        )
                    except Exception as exc:
                        cleanup_confirmed = False
                        cleanup_error = f"{type(exc).__name__}: {exc}"
                    cleanup_data = {
                        "action_id": action.action_id,
                        "artifact_name": cleanup_name,
                        "attempted": True,
                        "confirmed": cleanup_confirmed,
                        "error": cleanup_error,
                        "recorded_at": self._now(),
                    }
                    if self._write_phase(
                        plan.intent_id, "RECOVERY_CLEANUP", cleanup_data
                    ):
                        phases.append("RECOVERY_CLEANUP")
                    if not cleanup_confirmed:
                        preserved.append(
                            self._result_artifact_path(
                                plan, publish_result, destination
                            )
                        )
                after_incident = self._observe_after(query)
                after = self._after_state(
                    after_incident, validation["artifact_name"]
                )
                dest_ok = bool(
                    after.get("destination_sha256") == previous_hash
                )
                original_ok = bool(
                    after.get("artifact_present")
                    and after.get("artifact_hash") == previous_hash
                )
                if dest_ok and original_ok:
                    state = RecoveryExecutionState.SUCCEEDED
                    message = (
                        "previous content restored and verified"
                        + (
                            f"; restore staging retained: {cleanup_error}"
                            if cleanup_error else ""
                        )
                    )
                    rotation_ok = self._rotate_restored_destination(
                        acquisition, destination
                    )
                else:
                    state = RecoveryExecutionState.RECONCILIATION_REQUIRED
                    message = (
                        "restore publication completed but post-action "
                        "verification failed"
                    )
            else:
                after_incident = self._observe_after(query)
                after = self._after_state(
                    after_incident, validation["artifact_name"]
                )
                state = RecoveryExecutionState.RECONCILIATION_REQUIRED
                message = (
                    "restore changed physical state without a verified durable result"
                )
                result_artifact = self._result_artifact_path(
                    plan, publish_result, destination
                )
                if result_artifact:
                    preserved.append(result_artifact)
            result = self._finish(
                plan, action, state, message,
                physical_changed=True,
                before=before, after=after,
                artifact_name=validation["artifact_name"],
                preserved_artifacts=tuple(
                    item for item in dict.fromkeys(preserved) if item
                ),
                phases=phases,
            )
            self._settle_authority(
                acquisition,
                uncertain=(
                    state is RecoveryExecutionState.RECONCILIATION_REQUIRED
                    or not result.evidence_recorded
                    or not rotation_ok
                ),
            )
            settled = True
            return result
        finally:
            if not settled:
                self._settle_authority(acquisition, uncertain=True)

    # -- validation and evidence --------------------------------------
    def _validate_artifact(self, incident: RecoveryIncidentView, action,
                           *, require_previous: bool) -> dict:
        diagnosis = incident.diagnosis
        if diagnosis is None:
            return {"error": "diagnosis is incomplete"}
        name = diagnosis.artifact_name
        if not name:
            return {"error": "no durable artifact is associated"}
        matching = tuple(
            item for item in incident.associated_artifacts
            if os.path.basename(item.path) == name
        )
        if not matching:
            return {"error": "durable artifact is absent"}
        artifact = matching[0]
        if (
            artifact.status != "OBSERVED"
            or artifact.kind != "FILE"
            or not artifact.sha256
        ):
            return {"error": "artifact is not a safely observed regular file"}
        expected_hash = (
            diagnosis.artifact_hash
            or diagnosis.artifact_expected_hash
            or (
                diagnosis.expected_destination_hash
                if require_previous
                else diagnosis.published_hash
            )
        )
        if not expected_hash or artifact.sha256 != expected_hash:
            return {"error": "artifact hash does not match durable evidence"}
        identity = diagnosis.artifact_identity
        if (
            identity is None
            or artifact.identity is None
            or (
                identity.device
                and artifact.identity.device
                and identity.device != artifact.identity.device
            )
            or (
                identity.inode
                and artifact.identity.inode
                and identity.inode != artifact.identity.inode
            )
        ):
            return {"error": "artifact identity does not match durable evidence"}
        if require_previous:
            if diagnosis.artifact_role != "PREVIOUS_CONTENT":
                return {"error": "artifact is not previous content"}
            if not plan_restore_evidence(diagnosis):
                return {"error": "durable restore evidence is insufficient"}
        return {
            "error": "",
            "artifact": artifact,
            "artifact_name": name,
            "hash": expected_hash,
            "identity": {
                "device": artifact.identity.device,
                "inode": artifact.identity.inode,
            },
        }

    def _finish(self, plan, action, state: RecoveryExecutionState,
                message: str, *, physical_changed: bool, before: dict,
                after: dict, artifact_name: str,
                preserved_artifacts: tuple[str, ...],
                phases: list[str]) -> RecoveryActionResultView:
        preserved_artifacts = tuple(
            item for item in preserved_artifacts if item
        )
        data = {
            "action_id": action.action_id,
            "action_type": action.action_type.value,
            "intent_id": plan.intent_id,
            "plan_id": plan.plan_id,
            "plan_fingerprint": plan.fingerprint,
            "state": state.value,
            "message": message,
            "physical_changed": physical_changed,
            "before": before,
            "after": after,
            "artifact_name": artifact_name,
            "preserved_artifacts": list(preserved_artifacts),
            "finished_at": self._now(),
        }
        try:
            recorded_data = dict(data)
            recorded_data["recorded"] = True
            self.evidence.record_phase(
                plan.intent_id, "RECOVERY_RESULT", recorded_data
            )
            recorded = True
            phases.append("RECOVERY_RESULT")
        except Exception:
            recorded = False
        if physical_changed and not recorded:
            state = RecoveryExecutionState.RECONCILIATION_REQUIRED
            message = (
                message
                + "; physical change occurred but RECOVERY_RESULT was not durable"
            )
        return RecoveryActionResultView(
            action_id=action.action_id,
            intent_id=plan.intent_id,
            plan_id=plan.plan_id,
            action_type=action.action_type,
            state=state,
            message=message,
            fingerprint=plan.fingerprint,
            physical_changed=physical_changed,
            evidence_recorded=recorded,
            evidence_phases=tuple(phases),
            before=before,
            after=after,
            artifact_name=artifact_name,
            preserved_artifacts=tuple(preserved_artifacts),
            error="" if recorded else "RECOVERY_RESULT was not durably recorded",
        )

    def _write_phase(self, intent_id: str, phase: str, data: dict) -> bool:
        try:
            self.evidence.record_phase(intent_id, phase, dict(data))
            return True
        except Exception:
            return False

    def _observe_after(self, query: RecoveryIncidentQuery):
        return self.recovery_service.get_incident(query)

    def _before_state(self, incident: RecoveryIncidentView,
                      validation: dict) -> dict:
        return {
            "artifact_path": validation["artifact"].path,
            "artifact_hash": validation["hash"],
            "artifact_identity": validation["identity"],
            "destination": self._observation_payload(
                incident.diagnosis.destination if incident.diagnosis else None
            ),
        }

    def _after_state(self, incident: RecoveryIncidentView,
                     artifact_name: str) -> dict:
        diagnosis = incident.diagnosis
        matching = tuple(
            item for item in incident.associated_artifacts
            if os.path.basename(item.path) == artifact_name
        )
        return {
            "artifact_present": bool(matching),
            "artifact_hash": matching[0].sha256 if matching else "",
            "destination": self._observation_payload(
                diagnosis.destination if diagnosis else None
            ),
            "destination_sha256": (
                diagnosis.destination.sha256
                if diagnosis and diagnosis.destination else ""
            ),
        }

    @staticmethod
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
        }

    @staticmethod
    def _publication_payload(result) -> dict:
        return {
            "status": str(getattr(result, "status", "")),
            "published": bool(getattr(result, "published", False)),
            "verified": bool(getattr(result, "verified", False)),
            "durability": str(getattr(result, "durability", "")),
            "detail": str(getattr(result, "detail", "")),
            "post_publication_error": str(
                getattr(result, "post_publication_error", "") or ""
            ),
            "rollback_state": str(getattr(result, "rollback_state", "")),
            "artifact_name": str(getattr(result, "artifact_name", "") or ""),
            "artifact_hash": str(getattr(result, "artifact_hash", "") or ""),
            "artifact_identity": dict(
                getattr(result, "artifact_identity", {}) or {}
            ),
            "published_hash": str(getattr(result, "published_hash", "") or ""),
            "published_identity": dict(
                getattr(result, "published_identity", {}) or {}
            ),
        }

    @staticmethod
    def _result_artifact_path(plan, result, destination: str) -> str:
        name = str(getattr(result, "artifact_name", "") or "")
        if name and destination:
            return os.path.join(os.path.dirname(destination), name)
        return ""

    @staticmethod
    def _destination_path(incident: RecoveryIncidentView) -> str:
        relative = incident.relative_path
        if (
            not relative
            or relative.startswith("/")
            or ".." in relative.split("/")
            or "\x00" in relative
            or not incident.reference_root
        ):
            return ""
        return os.path.join(incident.reference_root, *relative.split("/"))

    @staticmethod
    def _same_context(plan, command) -> bool:
        if command.workspace_id != plan.context.workspace_id:
            return False
        return (
            _same_path(command.master_root, plan.context.master_root)
            and _same_path(
                command.reference_root, plan.context.reference_root
            )
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _blocked(intent_id: str, action_id: str, plan, message: str,
                 action_type: RecoveryActionType = RecoveryActionType.MANUAL_REVIEW):
        return RecoveryActionResultView(
            action_id=action_id,
            intent_id=intent_id,
            plan_id=getattr(plan, "plan_id", ""),
            action_type=action_type,
            state=RecoveryExecutionState.BLOCKED,
            message=message,
            fingerprint=getattr(plan, "fingerprint", ""),
            error=message,
        )

    @staticmethod
    def _stale(plan, action_id: str, message: str):
        action = next(
            (item for item in getattr(plan, "actions", ())
             if item.action_id == action_id),
            None,
        )
        action_type = (
            action.action_type if action is not None
            else RecoveryActionType.MANUAL_REVIEW
        )
        return RecoveryActionResultView(
            action_id=action_id,
            intent_id=plan.intent_id,
            plan_id=plan.plan_id,
            action_type=action_type,
            state=RecoveryExecutionState.STALE,
            message=message,
            fingerprint=plan.fingerprint,
            error=message,
        )


def plan_restore_evidence(diagnosis) -> bool:
    return bool(
        diagnosis
        and diagnosis.publication_recorded
        and diagnosis.publication_reached
        and diagnosis.publication_verified is True
        and diagnosis.publication_durability == "confirmed"
        and (diagnosis.rollback_state or "NOT_APPLICABLE")
        in {"NOT_APPLICABLE", "NOT_ATTEMPTED"}
        and diagnosis.cleanup_confirmed is not True
    )


def _same_path(first: str, second: str) -> bool:
    if not first or not second:
        return first == second
    return os.path.abspath(os.path.expanduser(first)) == os.path.abspath(
        os.path.expanduser(second)
    )

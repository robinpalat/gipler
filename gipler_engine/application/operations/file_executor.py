"""Shared execution of one physical file operation."""
from __future__ import annotations

import os
from dataclasses import dataclass

from ...contracts.directory_creation import (
    DirectoryCleanupReport,
    DirectoryCreationError,
    DirectoryCreator,
    DirectoryPreparation,
)
from ...contracts.dto import OperationIntentDTO, PublishRequest
from ...contracts.errors import Blocked, StaleRevision
from ...contracts.results import ItemResultStatus
from ...domain.inventory.entries import EntryKind
from ...domain.operations.execution import (
    OperationExecutionResult,
    OperationExecutionState,
)
from ...domain.operations.plan import (
    OperationAuthorizationState,
    OperationDirection,
    OperationKind,
    PlanState,
    PlannedOperation,
)
from .target_reservations import ReservationOwner, TargetReservationRegistry


@dataclass(frozen=True, slots=True)
class FileExecutionContext:
    plan_id: str
    reference_id: str
    direction: OperationDirection
    plan_state: PlanState
    revision_id: str
    source_root_path: str
    destination_root_path: str
    target_owner: ReservationOwner | None = None
    tree_execution_id: str = ""
    tree_unit_id: str = ""
    intent_link_recorder: object | None = None
    authority_validator: object | None = None


def _is_cancelled(cancellation: object | None) -> bool:
    return cancellation is not None and bool(
        getattr(cancellation, "cancelled", False)
    )


def operation_item_status(status: str) -> ItemResultStatus:
    if status == "ROLLED_BACK":
        return ItemResultStatus.BLOCKED
    if status == "DURABILITY_UNCONFIRMED":
        return ItemResultStatus.UNCONFIRMED
    try:
        return ItemResultStatus(status)
    except ValueError:
        return ItemResultStatus.FAILED_PUBLICATION


def operation_result(operation: PlannedOperation,
                     state: OperationExecutionState,
                     detail: str = "", published: bool = False,
                     reconciliation_required: bool = False,
                     journal_confirmed: bool = False,
                     reconciliation_recorded: bool = False,
                     deleted: bool = False,
                     evidence: tuple[dict, ...] = ()) -> OperationExecutionResult:
    return OperationExecutionResult(
        operation_id=operation.operation_id,
        operation_kind=operation.kind.value,
        relative_path=operation.relative_path.value,
        state=state,
        detail=detail,
        published=published,
        reconciliation_required=reconciliation_required,
        journal_confirmed=journal_confirmed,
        reconciliation_recorded=reconciliation_recorded,
        deleted=deleted,
        evidence=evidence,
    )


class FileOperationExecutor:
    """Execute one authorized file operation; no plan store or coordinator state."""

    def __init__(
        self,
        publisher: object,
        evidence: object,
        revalidation: object,
        directory_creator: DirectoryCreator | None,
        reservations: TargetReservationRegistry,
        deleter: object | None = None,
    ) -> None:
        self.publisher = publisher
        self.evidence = evidence
        self.revalidation = revalidation
        self.directory_creator = directory_creator
        self.reservations = reservations
        self.deleter = deleter

    def _claim_target(self, destination: str,
                      owner: ReservationOwner | None) -> bool:
        return self.reservations.claim(destination, owner)

    def _release_target(self, destination: str,
                        owner: ReservationOwner | None) -> bool:
        return self.reservations.release(destination, owner)

    def _execute_delete(
        self,
        operation: PlannedOperation,
        context: FileExecutionContext,
        cancellation: object | None,
        source_root: str,
        destination_root: str,
        source: str,
        destination: str,
    ) -> OperationExecutionResult:
        if operation.precondition.destination_absent:
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "delete requires an existing destination",
            )
        if operation.precondition.destination_kind != EntryKind.FILE.value:
            return operation_result(
                operation, OperationExecutionState.BLOCKED,
                "delete destination must be a regular file",
            )
        intent_id = ""
        try:
            intent = OperationIntentDTO(
                intent_id=f"intent-{os.urandom(8).hex()}",
                operation_id=operation.operation_id,
                plan_id=context.plan_id,
                reference_id=context.reference_id,
                relative_path=operation.relative_path.value,
                operation_kind=operation.kind.value,
                revision_id=context.revision_id,
                preconditions={
                    "source_kind": operation.precondition.source_kind,
                    "source_hash": operation.precondition.source_hash,
                    "destination_absent": False,
                    "destination_kind": EntryKind.FILE.value,
                    "destination_hash": operation.precondition.destination_hash,
                    "destination_size": operation.precondition.destination_size,
                    "direction": context.direction.value,
                    "source_root": source_root,
                    "destination_root": destination_root,
                },
                direction=context.direction.value,
                source_root_path=source_root,
                destination_root_path=destination_root,
                tree_execution_id=context.tree_execution_id,
                tree_unit_id=context.tree_unit_id,
            )
            try:
                intent_id = self.evidence.begin_intent(intent)
                if context.intent_link_recorder is not None:
                    context.intent_link_recorder(intent_id)
                self.evidence.record_phase(intent_id, "REVALIDATED", {
                    "source_absent": True,
                    "destination_hash": operation.precondition.destination_hash,
                })
            except Exception as exc:
                return operation_result(
                    operation, OperationExecutionState.FAILED,
                    f"deletion evidence unavailable: {type(exc).__name__}: {exc}",
                )
            if _is_cancelled(cancellation):
                self._complete_safely(
                    intent_id, ItemResultStatus.SKIPPED,
                    {"reason": "cancellation requested before deletion"},
                )
                return operation_result(
                    operation, OperationExecutionState.CANCELLED,
                    "cancellation requested before deletion",
                )
            if context.authority_validator is not None:
                try:
                    context.authority_validator()
                except Exception as exc:
                    self._complete_safely(
                        intent_id, ItemResultStatus.BLOCKED, {
                            "reason": (
                                "durable authority was lost before deletion"
                            ),
                            "deleted": False,
                        }
                    )
                    return operation_result(
                        operation, OperationExecutionState.BLOCKED,
                        "durable authority was lost before deletion: "
                        f"{type(exc).__name__}: {exc}",
                    )
            if self.deleter is None:
                self._complete_safely(
                    intent_id, ItemResultStatus.FAILED_PREPARATION,
                    {"reason": "file deleter is unavailable"},
                )
                return operation_result(
                    operation, OperationExecutionState.FAILED,
                    "file deleter is unavailable",
                )
            try:
                self.evidence.record_phase(intent_id, "DELETING", {
                    "destination_hash": operation.precondition.destination_hash,
                })
            except Exception as exc:
                self._complete_safely(
                    intent_id, ItemResultStatus.FAILED_PREPARATION,
                    {"reason": "deletion evidence unavailable before delete"},
                )
                return operation_result(
                    operation, OperationExecutionState.FAILED,
                    "deletion evidence unavailable before delete: "
                    f"{type(exc).__name__}: {exc}",
                )
            result = self.deleter.delete(
                destination_root=destination_root,
                relative_path=operation.relative_path.value,
                expected_device=int(operation.precondition.destination_device),
                expected_inode=int(operation.precondition.destination_inode),
                expected_size=int(operation.precondition.destination_size),
                expected_hash=operation.precondition.destination_hash,
                source_root=source_root,
                source_relative_path=operation.relative_path.value,
                cancellation=cancellation,
            )
            status = str(getattr(result, "status", "FAILED"))
            deleted = bool(getattr(result, "deleted", False))
            detail = str(getattr(result, "detail", ""))
            if status == "DELETED" and deleted:
                try:
                    self.evidence.record_phase(intent_id, "DELETED", {
                        "durability": getattr(
                            result, "durability", "unconfirmed"
                        ),
                        "hash": getattr(result, "sha256", ""),
                        "device": int(getattr(result, "device", 0) or 0),
                        "inode": int(getattr(result, "inode", 0) or 0),
                        "size": int(getattr(result, "size", 0) or 0),
                    })
                except Exception as exc:
                    self._mark_uncertain_safely(
                        intent_id,
                        "deletion succeeded but durable evidence failed",
                    )
                    return operation_result(
                        operation,
                        OperationExecutionState.RECONCILIATION_REQUIRED,
                        "deletion succeeded but durable evidence failed: "
                        f"{type(exc).__name__}: {exc}",
                        deleted=True, reconciliation_required=True,
                    )
                if getattr(result, "durability", "unconfirmed") != "confirmed":
                    self._mark_uncertain_safely(
                        intent_id, "deletion durability is unconfirmed"
                    )
                    return operation_result(
                        operation,
                        OperationExecutionState.RECONCILIATION_REQUIRED,
                        detail or "deletion durability is unconfirmed",
                        deleted=True, reconciliation_required=True,
                    )
                self._complete_safely(
                    intent_id, ItemResultStatus.SUCCEEDED,
                    {"deleted": True, "hash": getattr(result, "sha256", "")},
                )
                return operation_result(
                    operation, OperationExecutionState.SUCCEEDED,
                    detail or "deleted and verified absent",
                    deleted=True,
                    evidence=(
                        {"phase": "DELETED", "deleted": True,
                         "hash": getattr(result, "sha256", "")},
                    ),
                )
            if status == "RECONCILIATION_REQUIRED" or deleted:
                self.evidence.record_phase(intent_id, "DELETED", {
                    "durability": "unconfirmed",
                    "detail": detail,
                })
                self._mark_uncertain_safely(
                    intent_id, detail or "deletion outcome is uncertain"
                )
                return operation_result(
                    operation,
                    OperationExecutionState.RECONCILIATION_REQUIRED,
                    detail or "deletion outcome is uncertain",
                    deleted=True, reconciliation_required=True,
                )
            if status == "CANCELLED":
                self._complete_safely(
                    intent_id, ItemResultStatus.SKIPPED,
                    {"reason": detail or "cancelled before delete"},
                )
                return operation_result(
                    operation, OperationExecutionState.CANCELLED,
                    detail or "cancelled before delete",
                )
            if status in {"BLOCKED", "CHANGED", "UNSAFE"}:
                self._complete_safely(
                    intent_id, ItemResultStatus.BLOCKED,
                    {"reason": detail or status},
                )
                return operation_result(
                    operation, OperationExecutionState.BLOCKED,
                    detail or status,
                )
            self._complete_safely(
                intent_id, ItemResultStatus.FAILED_PUBLICATION,
                {"reason": detail or status},
            )
            return operation_result(
                operation, OperationExecutionState.FAILED,
                detail or status,
            )
        finally:
            self._release_target(destination, context.target_owner)
            if intent_id:
                try:
                    self.evidence.record_phase(intent_id, "FINISHED", {
                        "operation_id": operation.operation_id,
                    })
                except Exception:
                    pass

    def execute(self, operation: PlannedOperation, context: FileExecutionContext,
                cancellation: object | None = None) -> OperationExecutionResult:
        if context.plan_state is PlanState.STALE:
            return operation_result(operation, OperationExecutionState.STALE,
                                    "operation plan is stale")
        if operation.authorization_state is not OperationAuthorizationState.AUTHORIZED:
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                "operation is not authorized")
        if _is_cancelled(cancellation):
            return operation_result(operation, OperationExecutionState.CANCELLED,
                                "cancellation requested")

        source_root = context.source_root_path
        destination_root = context.destination_root_path
        source = os.path.join(os.path.abspath(source_root),
                              *operation.relative_path.value.split("/"))
        destination = os.path.join(os.path.abspath(destination_root),
                                   *operation.relative_path.value.split("/"))
        if not self._claim_target(destination, context.target_owner):
            return operation_result(operation, OperationExecutionState.BLOCKED,
                                "destination is already being executed")
        if operation.kind is OperationKind.DELETE:
            return self._execute_delete(
                operation, context, cancellation, source_root,
                destination_root, source, destination,
            )
        intent_id = ""
        try:
            try:
                if self.revalidation is not None:
                    self.revalidation.revalidate(
                        operation, source_root, destination_root
                    )
            except StaleRevision as exc:
                return operation_result(operation, OperationExecutionState.STALE, str(exc))
            except Blocked as exc:
                return operation_result(operation, OperationExecutionState.BLOCKED, str(exc))

            intent = OperationIntentDTO(
                intent_id=f"intent-{os.urandom(8).hex()}",
                operation_id=operation.operation_id,
                plan_id=context.plan_id,
                reference_id=context.reference_id,
                relative_path=operation.relative_path.value,
                operation_kind=operation.kind.value,
                revision_id=context.revision_id,
                preconditions={
                    "source_kind": operation.precondition.source_kind,
                    "source_hash": operation.precondition.source_hash,
                    "destination_absent": operation.precondition.destination_absent,
                    "destination_kind": operation.precondition.destination_kind,
                    "destination_hash": operation.precondition.destination_hash,
                    "create_parent_directories": (
                        operation.precondition.create_parent_directories
                    ),
                    "parent_directories": list(operation.parent_directories),
                    "direction": context.direction.value,
                    "source_root": context.source_root_path,
                    "destination_root": context.destination_root_path,
                },
                direction=context.direction.value,
                source_root_path=source_root,
                destination_root_path=destination_root,
                tree_execution_id=context.tree_execution_id,
                tree_unit_id=context.tree_unit_id,
            )
            try:
                intent_id = self.evidence.begin_intent(intent)
                if context.intent_link_recorder is not None:
                    try:
                        context.intent_link_recorder(intent_id)
                    except Exception as exc:
                        self._complete_safely(
                            intent_id, ItemResultStatus.FAILED, {
                                "reason": "tree unit link could not be established",
                                "published": False,
                            }
                        )
                        return operation_result(
                            operation, OperationExecutionState.FAILED,
                            "tree unit link could not be established: "
                            f"{type(exc).__name__}: {exc}",
                        )
                self.evidence.record_phase(intent_id, "REVALIDATED", {
                    "source": operation.precondition.source_hash,
                    "destination": operation.precondition.destination_hash,
                })
            except Exception as exc:
                return operation_result(operation, OperationExecutionState.FAILED,
                                    f"evidence unavailable before publication: {exc}")

            preparation: DirectoryPreparation | None = None
            if operation.precondition.create_parent_directories:
                if self.directory_creator is None:
                    self._complete_safely(intent_id, ItemResultStatus.BLOCKED, {
                        "reason": "directory creator is unavailable"
                    })
                    return operation_result(
                        operation, OperationExecutionState.BLOCKED,
                        "directory creator is unavailable",
                    )
                try:
                    self.evidence.record_phase(intent_id, "DIRECTORY_INTENT", {
                        "root": destination_root,
                        "relative_path": operation.relative_path.value,
                        "parent_directories": list(operation.parent_directories),
                    })
                except Exception as exc:
                    self._complete_safely(intent_id, ItemResultStatus.FAILED, {
                        "reason": "directory intent evidence unavailable",
                        "published": False,
                    })
                    return operation_result(
                        operation, OperationExecutionState.FAILED,
                        f"directory intent evidence unavailable: {exc}",
                    )
                try:
                    preparation = self.directory_creator.prepare(
                        destination_root,
                        operation.relative_path.value,
                        cancellation=cancellation,
                    )
                except DirectoryCreationError as exc:
                    cleanup = self._cleanup_directories(
                        intent_id, exc.preparation, destination
                    )
                    self._complete_safely(
                        intent_id,
                        ItemResultStatus.CANCELLED
                        if exc.cancelled else ItemResultStatus.FAILED_PREPARATION,
                        {
                            "reason": str(exc),
                            "published": False,
                            "directory_cleanup": cleanup.message,
                        },
                    )
                    state = (
                        OperationExecutionState.CANCELLED
                        if exc.cancelled else OperationExecutionState.FAILED
                    )
                    reconciliation_recorded = self._directory_reconciliation(
                        intent_id, cleanup
                    )
                    return operation_result(
                        operation, state, str(exc),
                        reconciliation_required=bool(cleanup.remaining),
                        reconciliation_recorded=reconciliation_recorded,
                        evidence=(
                            {"phase": "DIRECTORY_CLEANUP", **cleanup.evidence()},
                        ),
                    )
                try:
                    self.evidence.record_phase(
                        intent_id, "DIRECTORY_PREPARED", preparation.evidence()
                    )
                except Exception as exc:
                    cleanup = self._cleanup_directories(
                        intent_id, preparation, destination
                    )
                    self._complete_safely(intent_id, ItemResultStatus.FAILED, {
                        "reason": "directory evidence unavailable",
                        "published": False,
                    })
                    reconciliation_recorded = self._directory_reconciliation(
                        intent_id, cleanup
                    )
                    return operation_result(
                        operation, OperationExecutionState.FAILED,
                        f"directory evidence unavailable: {exc}",
                        reconciliation_required=bool(cleanup.remaining),
                        reconciliation_recorded=reconciliation_recorded,
                    )
                if _is_cancelled(cancellation):
                    cleanup = self._cleanup_directories(
                        intent_id, preparation, destination
                    )
                    self._complete_safely(intent_id, ItemResultStatus.SKIPPED, {
                        "reason": "cancelled after directory preparation",
                        "published": False,
                    })
                    reconciliation_recorded = self._directory_reconciliation(
                        intent_id, cleanup
                    )
                    return operation_result(
                        operation, OperationExecutionState.CANCELLED,
                        "cancelled after directory preparation",
                        reconciliation_required=bool(cleanup.remaining),
                        reconciliation_recorded=reconciliation_recorded,
                    )

            if context.authority_validator is not None:
                try:
                    context.authority_validator()
                except Exception as exc:
                    cleanup = self._cleanup_directories(
                        intent_id, preparation, destination
                    )
                    self._complete_safely(
                        intent_id, ItemResultStatus.BLOCKED, {
                            "reason": "durable authority was lost before publication",
                            "published": False,
                            "directory_cleanup": cleanup.message,
                        }
                    )
                    reconciliation_recorded = self._directory_reconciliation(
                        intent_id, cleanup
                    )
                    return operation_result(
                        operation, OperationExecutionState.BLOCKED,
                        "durable authority was lost before publication: "
                        f"{type(exc).__name__}: {exc}",
                        reconciliation_required=bool(cleanup.remaining),
                        reconciliation_recorded=reconciliation_recorded,
                    )

            if _is_cancelled(cancellation):
                self._complete_safely(intent_id, ItemResultStatus.SKIPPED, {
                    "reason": "cancelled before publication"
                })
                return operation_result(operation, OperationExecutionState.CANCELLED,
                                    "cancelled before publication")

            try:
                self.evidence.record_phase(intent_id, "PUBLISHING", {
                    "source": operation.precondition.source_hash,
                    "destination": operation.precondition.destination_hash,
                })
                publish_request = PublishRequest(
                    intent_id=intent_id,
                    source_path=source,
                    destination_path=destination,
                    entry_kind=operation.kind.value,
                    expected_source_hash=operation.precondition.source_hash,
                    expected_previous_hash=operation.precondition.destination_hash,
                    expected_destination_absent=operation.precondition.destination_absent,
                    expected_parent_identity=(
                        preparation.parent_identity if preparation is not None
                        else {}
                    ),
                    cancellation=cancellation,
                    association_recorder=lambda data: self.evidence.record_phase(
                        intent_id, "ARTIFACT_RESERVED", data
                    ),
                )
                publish_result = self.publisher.publish(publish_request)
            except Exception as exc:
                cleanup = self._cleanup_directories(
                    intent_id, preparation, destination
                )
                self._complete_safely(intent_id, ItemResultStatus.FAILED_PUBLICATION, {
                    "reason": str(exc),
                    "published": False,
                    "directory_cleanup": cleanup.message,
                })
                reconciliation_recorded = self._directory_reconciliation(
                    intent_id, cleanup
                )
                return operation_result(
                    operation, OperationExecutionState.FAILED, str(exc),
                    reconciliation_required=bool(cleanup.remaining),
                    reconciliation_recorded=reconciliation_recorded,
                    evidence=(
                        {"phase": "DIRECTORY_CLEANUP", **cleanup.evidence()},
                    ),
                )

            published = bool(getattr(publish_result, "published", False))
            verified = bool(getattr(publish_result, "verified", False))
            status = str(getattr(publish_result, "status", "FAILED_PREPARATION"))
            detail = str(getattr(publish_result, "detail", ""))
            durability = str(getattr(publish_result, "durability", "unconfirmed"))
            rollback_state = str(
                getattr(publish_result, "rollback_state", "NOT_APPLICABLE")
            )
            post_error = str(
                getattr(publish_result, "post_publication_error", "") or ""
            )
            directory_cleanup = None
            if not published and preparation is not None:
                directory_cleanup = self._cleanup_directories(
                    intent_id, preparation, destination
                )
            publication_data = self._publication_evidence(
                operation, publish_request, publish_result,
                context,
            )
            if directory_cleanup is not None:
                publication_data["directory_cleanup"] = directory_cleanup.evidence()
            if published:
                publication_recorded = self._record_publication_safely(
                    intent_id, publication_data
                )
                cleanup_data = {
                    "attempted": False,
                    "confirmed": False,
                    "recorded": False,
                    "artifact_name": str(
                        getattr(publish_result, "artifact_name", "") or ""
                    ),
                    "artifact_role": str(
                        getattr(publish_result, "artifact_role", "") or ""
                    ),
                    "cleanup_eligible": bool(
                        getattr(publish_result, "cleanup_eligible", False)
                    ),
                    "error": "",
                }
                if publication_recorded:
                    cleanup_data = self._cleanup_publication_safely(
                        intent_id, operation, destination, publish_request,
                        publish_result,
                    )
                    if cleanup_data["attempted"] and cleanup_data["error"]:
                        post_error = post_error or cleanup_data["error"]
                if not publication_recorded:
                    reconciliation_recorded = self._mark_uncertain_safely(
                        intent_id,
                        "physical publication evidence could not be persisted",
                    )
                    return operation_result(
                        operation,
                        OperationExecutionState.RECONCILIATION_REQUIRED,
                        (
                            detail or "publication occurred but its evidence "
                            "could not be persisted"
                        ) + ("" if reconciliation_recorded else
                             " (uncertainty not durably recorded)"),
                        published=True, reconciliation_required=True,
                        reconciliation_recorded=reconciliation_recorded,
                        evidence=(
                            {"intent_id": intent_id, "phase": "PUBLISHED",
                             "recorded": False, "verified": verified,
                             "durability": durability},
                            {"intent_id": intent_id, "phase": "UNCERTAIN",
                             "reconciliation_recorded": reconciliation_recorded},
                        ),
                    )

                if rollback_state == "SUCCEEDED":
                    journal_confirmed = self._complete_safely(
                        intent_id, ItemResultStatus.BLOCKED,
                        {"published": True, "verified": False,
                         "durability": durability,
                         "rollback_state": rollback_state,
                         "post_publication_error": post_error,
                         "cleanup_attempted": cleanup_data["attempted"],
                         "cleanup_confirmed": cleanup_data["confirmed"]},
                    )
                    reconciliation_recorded = False
                    if not journal_confirmed:
                        reconciliation_recorded = self._mark_uncertain_safely(
                            intent_id,
                            "rollback result could not be completed",
                        )
                    return operation_result(
                        operation, OperationExecutionState.BLOCKED,
                        detail or "publication was rolled back",
                        published=True,
                        journal_confirmed=journal_confirmed,
                        reconciliation_recorded=reconciliation_recorded,
                        evidence=(
                            {"intent_id": intent_id, "phase": "PUBLISHED",
                             "verified": False, "durability": durability,
                             "rollback_state": rollback_state,
                             "cleanup_attempted": cleanup_data["attempted"],
                             "cleanup_confirmed": cleanup_data["confirmed"]},
                        ),
                    )

                if verified and durability == "confirmed":
                    journal_confirmed = self._complete_safely(
                        intent_id, ItemResultStatus.SUCCEEDED,
                        {"published": True, "verified": True,
                         "durability": durability,
                         "post_publication_error": post_error,
                         "cleanup_attempted": cleanup_data["attempted"],
                         "cleanup_confirmed": cleanup_data["confirmed"]},
                    )
                    if journal_confirmed:
                        return operation_result(
                            operation, OperationExecutionState.SUCCEEDED,
                            post_error or detail,
                            published=True, journal_confirmed=True,
                            evidence=(
                                {"intent_id": intent_id, "phase": "PUBLISHED",
                                 "verified": True, "durability": durability,
                                 "cleanup_confirmed": cleanup_data["confirmed"]},
                            ),
                        )
                    reconciliation_recorded = self._mark_uncertain_safely(
                        intent_id,
                        "publication completion could not be persisted",
                    )
                    return operation_result(
                        operation,
                        OperationExecutionState.RECONCILIATION_REQUIRED,
                        (
                            detail or "publication could not be confirmed"
                        ) + ("" if reconciliation_recorded else
                             " (uncertainty not durably recorded)"),
                        published=True, reconciliation_required=True,
                        reconciliation_recorded=reconciliation_recorded,
                        evidence=(
                            {"intent_id": intent_id, "phase": "PUBLISHED",
                             "verified": True, "durability": durability},
                            {"intent_id": intent_id, "phase": "UNCERTAIN",
                             "reconciliation_recorded": reconciliation_recorded},
                        ),
                    )

                reason = (
                    detail
                    or post_error
                    or (
                        "published file could not be verified"
                        if not verified
                        else "publication durability could not be confirmed"
                    )
                )
                if rollback_state in {"FAILED", "UNSAFE"}:
                    reason = (
                        "publication rollback was not safe: "
                        + (rollback_state or "unknown")
                        + (f" ({detail})" if detail else "")
                    )
                reconciliation_recorded = self._mark_uncertain_safely(
                    intent_id, reason
                )
                return operation_result(
                    operation, OperationExecutionState.RECONCILIATION_REQUIRED,
                    reason + ("" if reconciliation_recorded else
                              " (uncertainty not durably recorded)"),
                    published=True, reconciliation_required=True,
                    reconciliation_recorded=reconciliation_recorded,
                    evidence=(
                        {"intent_id": intent_id, "phase": "PUBLISHED",
                         "verified": verified, "durability": durability,
                         "rollback_state": rollback_state,
                         "post_publication_error": post_error,
                         "cleanup_attempted": cleanup_data["attempted"],
                         "cleanup_confirmed": cleanup_data["confirmed"]},
                        {"intent_id": intent_id, "phase": "UNCERTAIN",
                         "reconciliation_recorded": reconciliation_recorded},
                    ),
                )

            mapped = operation_item_status(status)
            reconciliation_recorded = self._directory_reconciliation(
                intent_id, directory_cleanup
            )
            completion_data = {
                "published": False, "status": status, "detail": detail,
            }
            if directory_cleanup is not None:
                completion_data["directory_cleanup"] = (
                    directory_cleanup.evidence()
                )
            journal_confirmed = self._complete_safely(
                intent_id, mapped, completion_data
            )
            result_evidence = []
            if directory_cleanup is not None:
                result_evidence.append({
                    "phase": "DIRECTORY_CLEANUP",
                    **directory_cleanup.evidence(),
                })
            if _is_cancelled(cancellation):
                result_evidence.append(
                    {"intent_id": intent_id, "phase": "CANCELLED"}
                )
                return operation_result(
                    operation, OperationExecutionState.CANCELLED,
                    detail or "cancelled before publication",
                    reconciliation_required=bool(
                        directory_cleanup and directory_cleanup.remaining
                    ),
                    reconciliation_recorded=reconciliation_recorded,
                    evidence=tuple(result_evidence),
                )
            result_evidence.append(
                {"intent_id": intent_id, "phase": "COMPLETED"}
            )
            return operation_result(
                operation,
                OperationExecutionState.BLOCKED if mapped is ItemResultStatus.BLOCKED
                else OperationExecutionState.FAILED,
                detail or status,
                journal_confirmed=journal_confirmed,
                reconciliation_required=bool(
                    directory_cleanup and directory_cleanup.remaining
                ),
                reconciliation_recorded=reconciliation_recorded,
                evidence=tuple(result_evidence),
            )
        finally:
            self._release_target(destination, context.target_owner)
            if intent_id:
                try:
                    self.evidence.record_phase(intent_id, "FINISHED", {
                        "operation_id": operation.operation_id,
                    })
                except Exception:
                    pass

    def _cleanup_publication_safely(self, intent_id: str, operation,
                                    destination: str,
                                    request: PublishRequest,
                                    result) -> dict:
        artifact_name = str(getattr(result, "artifact_name", "") or "")
        artifact_role = str(getattr(result, "artifact_role", "") or "")
        eligible = bool(getattr(result, "cleanup_eligible", False))
        preserved = bool(getattr(result, "artifact_preserved", False))
        data = {
            "attempted": False,
            "confirmed": False,
            "recorded": False,
            "artifact_name": artifact_name,
            "artifact_role": artifact_role,
            "cleanup_eligible": eligible,
            "error": "",
        }
        if not artifact_name:
            return data
        if not preserved:
            data["error"] = "artifact was not present for cleanup"
            data["recorded"] = self._record_cleanup_safely(intent_id, data)
            return data
        if not eligible:
            data["error"] = "cleanup was not authorized by the publication outcome"
            data["recorded"] = self._record_cleanup_safely(intent_id, data)
            return data
        cleanup = getattr(self.publisher, "cleanup_artifact", None)
        if not callable(cleanup):
            data["error"] = "publisher does not support deferred cleanup"
            data["recorded"] = self._record_cleanup_safely(intent_id, data)
            return data
        data["attempted"] = True
        try:
            confirmed, error = cleanup(
                destination,
                artifact_name,
                dict(getattr(result, "artifact_identity", {}) or {}),
                str(getattr(result, "artifact_hash", "") or ""),
            )
            data["confirmed"] = bool(confirmed)
            data["error"] = str(error or "")
        except Exception as exc:
            data["error"] = f"{type(exc).__name__}: {exc}"
        data["recorded"] = self._record_cleanup_safely(intent_id, data)
        return data

    def _record_cleanup_safely(self, intent_id: str, data: dict) -> bool:
        try:
            recorded = dict(data)
            recorded["recorded"] = True
            self.evidence.record_phase(
                intent_id, "CLEANUP", recorded
            )
            return True
        except Exception:
            return False

    @staticmethod
    def _publication_evidence(operation, request: PublishRequest,
                              result, context: FileExecutionContext) -> dict:
        return {
            "publication_reached": bool(
                getattr(result, "published", False)
            ),
            "publication_kind": operation.kind.value,
            "direction": context.direction.value,
            "source_root": context.source_root_path,
            "destination_root": context.destination_root_path,
            "verified": bool(getattr(result, "verified", False)),
            "durability": str(getattr(result, "durability", "unconfirmed")),
            "expected_source_hash": request.expected_source_hash,
            "published_hash": str(getattr(result, "published_hash", "") or ""),
            "published_identity": dict(
                getattr(result, "published_identity", {}) or {}
            ),
            "rollback_state": str(
                getattr(result, "rollback_state", "NOT_APPLICABLE")
            ),
            "rollback_detail": str(
                getattr(result, "rollback_detail", "") or ""
            ),
            "post_publication_error": str(
                getattr(result, "post_publication_error", "") or ""
            ),
            "cleanup_eligible": bool(
                getattr(result, "cleanup_eligible", False)
            ),
            "cleanup_confirmed": bool(
                getattr(result, "cleanup_confirmed", False)
            ),
            "artifact_name": str(
                getattr(result, "artifact_name", "") or ""
            ),
            "artifact_preserved": bool(
                getattr(result, "artifact_preserved", False)
            ),
            "artifact_role": str(
                getattr(result, "artifact_role", "") or ""
            ),
            "artifact_hash": str(
                getattr(result, "artifact_hash", "") or ""
            ),
            "artifact_identity": dict(
                getattr(result, "artifact_identity", {}) or {}
            ),
            "detail": str(getattr(result, "detail", "") or ""),
        }

    def _record_publication_safely(self, intent_id: str, data: dict) -> bool:
        try:
            self.evidence.record_phase(intent_id, "PUBLISHED", data)
            return True
        except Exception:
            return False

    def _directory_reconciliation(
        self, intent_id: str, cleanup: DirectoryCleanupReport | None,
    ) -> bool:
        if cleanup is None or cleanup.complete:
            return False
        return self._mark_uncertain_safely(
            intent_id, "created parent directories could not be cleaned safely"
        )

    def _cleanup_directories(
        self, intent_id: str, preparation: DirectoryPreparation | None,
        destination: str,
    ) -> DirectoryCleanupReport:
        if preparation is None or not preparation.created:
            return DirectoryCleanupReport(safe=True, message="no directories created")
        creator = self.directory_creator
        if creator is None:
            return DirectoryCleanupReport(
                safe=False,
                remaining=tuple(item.absolute_path for item in preparation.created),
                message="directory creator is unavailable",
            )

        def in_use(path: str) -> bool:
            targets = self.reservations.active_paths()
            for target in targets:
                if target == destination:
                    continue
                try:
                    common = os.path.commonpath((path, target))
                except ValueError:
                    continue
                if common == path:
                    return True
            return False

        try:
            report = creator.cleanup(
                preparation, in_use=in_use
            )
        except Exception as exc:
            report = DirectoryCleanupReport(
                safe=False,
                remaining=tuple(
                    item.absolute_path for item in preparation.created
                ),
                message=f"directory cleanup unavailable: {exc}",
            )
        try:
            self.evidence.record_phase(
                intent_id, "DIRECTORY_CLEANUP", report.evidence()
            )
        except Exception:
            pass
        return report

    def _complete_safely(self, intent_id: str, status: ItemResultStatus,
                         data: dict) -> bool:
        try:
            self.evidence.complete(intent_id, status, data)
            return True
        except Exception:
            return False

    def _mark_uncertain_safely(self, intent_id: str, reason: str) -> bool:
        try:
            self.evidence.mark_uncertain(intent_id, reason)
            return True
        except Exception:
            return False

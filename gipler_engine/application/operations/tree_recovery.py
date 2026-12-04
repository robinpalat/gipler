"""Read-only recovery diagnostics for durable tree executions."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Callable

from ...contracts.dto import CaptureRequest
from ...contracts.errors import NotFound
from ...contracts.queries import ReconciliationDiagnosisQuery
from ...contracts.tree_durable import (
    TreeDestinationLockState,
    TreeExecutionDurableState,
    TreeExecutionFinalResultDTO,
    TreeExecutionIdentityDTO,
    TreeExecutionManifestDTO,
    TreeFileUnitDTO,
    TreeFinalReleaseState,
    TreeFinalVerificationState,
    TreeJournalConsistencyState,
    TreeRecoveryState,
    normalize_destination_path,
)
from ...contracts.tree_recovery import (
    TreeRecoveryCaptureDTO,
    TreeRecoveryClassification,
    TreeRecoveryDirectoryUnitDTO,
    TreeRecoveryFileUnitDTO,
    TreeRecoveryLockDTO,
    TreeRecoveryObservationState,
    TreeRecoveryReport,
    TreeRecoverySummaryDTO,
    TreeRecoveryUnitClassification,
)
from ...domain.analysis.captures import CaptureStatus, InventoryCapture
from ...domain.inventory.entries import EntryKind, ObservationState


class TreeRecoveryDiagnosticService:
    """Build an immutable report without changing journals, locks or filesystem."""

    def __init__(
        self,
        journal,
        inventory_capture=None,
        *,
        individual_diagnostics=None,
        lease_timeout_seconds: int = 300,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.journal = journal
        self.inventory_capture = inventory_capture
        self.individual_diagnostics = individual_diagnostics
        self.lease_timeout_seconds = max(0, int(lease_timeout_seconds))
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def diagnose(self, execution_id: str) -> TreeRecoveryReport:
        now = self._now()
        try:
            execution = self.journal.get_tree_execution(execution_id)
        except NotFound:
            return self._unavailable(
                execution_id,
                now,
                "tree execution was not found",
            )
        except Exception as exc:
            return self._unavailable(
                execution_id,
                now,
                f"tree execution could not be read: {type(exc).__name__}: {exc}",
            )

        uncertainties: list[str] = []
        reasons: list[str] = []
        classes: set[TreeRecoveryClassification] = set()
        journal_complete = True
        journal_error = ""
        final_result: TreeExecutionFinalResultDTO | None = None
        manifest: TreeExecutionManifestDTO | None = None
        directories = ()
        files = ()
        lock = TreeRecoveryLockDTO()
        lock_read_error = False
        capture: InventoryCapture | None = None
        capture_report: TreeRecoveryCaptureDTO | None = None

        try:
            manifest = self.journal.get_tree_execution_manifest(execution_id)
        except NotFound:
            journal_complete = False
            journal_error = "tree execution manifest was not found"
        except Exception as exc:
            journal_complete = False
            journal_error = (
                "tree execution manifest could not be read: "
                f"{type(exc).__name__}: {exc}"
            )
        if journal_error:
            reasons.append(journal_error)
            classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)

        try:
            final_result = self.journal.get_tree_final_result(execution_id)
        except NotFound:
            final_result = None
        except Exception as exc:
            journal_complete = False
            journal_error = (
                journal_error
                or (
                    "tree final result could not be read: "
                    f"{type(exc).__name__}: {exc}"
                )
            )
            reasons.append(journal_error)
            classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)

        try:
            directories = self.journal.list_tree_directory_units(execution_id)
            files = self.journal.list_tree_file_units(execution_id)
        except Exception as exc:
            journal_complete = False
            journal_error = (
                journal_error
                or (
                    "tree units could not be read: "
                    f"{type(exc).__name__}: {exc}"
                )
            )
            reasons.append(journal_error)
            classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)

        evidence_problems: list[str] = []
        if files:
            try:
                evidence_problems.extend(
                    self.journal.validate_tree_file_units(execution_id)
                )
            except Exception as exc:
                journal_complete = False
                journal_error = (
                    journal_error
                    or (
                        "tree file unit consistency could not be checked: "
                        f"{type(exc).__name__}: {exc}"
                    )
                )
                reasons.append(journal_error)
        if manifest is not None:
            evidence_problems.extend(
                self._journal_structure_problems(
                    execution,
                    manifest,
                    directories,
                    files,
                    final_result,
                    uncertainties,
                )
            )
        if evidence_problems:
            reasons.extend(evidence_problems)
            classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)

        root_path = os.path.join(
            execution.destination_root_path, execution.root_relative_path
        )
        try:
            lock = self._lock_report(execution, root_path, now, uncertainties)
        except Exception as exc:
            lock_read_error = True
            uncertainties.append(
                "tree destination lock state could not be read: "
                f"{type(exc).__name__}: {exc}"
            )
            classes.add(TreeRecoveryClassification.ACTIVE_OR_UNKNOWN)
        if not lock_read_error:
            lock_problems = self._lock_consistency_problems(
                execution, final_result, lock
            )
            if lock_problems:
                evidence_problems.extend(lock_problems)
                reasons.extend(lock_problems)
                classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)

        file_reports: tuple[TreeRecoveryFileUnitDTO, ...] = tuple(
            self._file_report(execution, unit, uncertainties)
            for unit in files
        )

        unexpected_paths: tuple[str, ...] = ()
        physical_complete = False
        root_entry = None
        if (
            journal_complete
            and manifest is not None
            and self.inventory_capture is not None
        ):
            try:
                capture = self.inventory_capture.capture(
                    CaptureRequest(
                        root_id=execution.destination_root_id,
                        root_path=execution.destination_root_path,
                        revision_id=execution.manifest_digest,
                    )
                )
                capture_report = self._capture_report(capture)
                physical_complete = self._capture_complete(capture)
                if not physical_complete:
                    errors = "; ".join(capture.result.errors[:3])
                    detail = f": {errors}" if errors else ""
                    uncertainties.append(
                        "destination inventory capture was partial or unsecure"
                        + detail
                    )
                entries = {
                    entry.relative_path.value: entry
                    for entry in capture.entries
                }
                root_entry = entries.get(execution.root_relative_path)
                expected_paths = self._authorized_paths(manifest, execution)
                expected_paths.update(
                    str(getattr(item, "relative_path", ""))
                    for item in (*directories, *files)
                )
                expected_paths.discard("")
                actual_paths = {
                    path
                    for path in entries
                    if self._within_root(path, execution.root_relative_path)
                }
                unexpected_paths = tuple(
                    sorted(actual_paths - expected_paths)
                )
                file_reports = tuple(
                    self._file_report(
                        execution,
                        unit,
                        uncertainties,
                        entries.get(unit.relative_path),
                        physical_complete,
                    )
                    for unit in files
                )
            except Exception as exc:
                uncertainties.append(
                    "destination inventory could not be captured: "
                    f"{type(exc).__name__}: {exc}"
                )
        else:
            if self.inventory_capture is None:
                uncertainties.append(
                    "physical inspection was not supplied; no physical "
                    "conclusion is safe"
                )
            else:
                uncertainties.append(
                    "physical units were not inspected because journal context "
                    "is incomplete"
                )

        directory_reports = tuple(
            self._directory_report(
                unit,
                None if capture is None else {
                    entry.relative_path.value: entry
                    for entry in capture.entries
                }.get(unit.relative_path),
                physical_complete,
                uncertainties,
            )
            for unit in directories
        )

        physical_divergence = self._has_physical_divergence(
            root_entry,
            directory_reports,
            file_reports,
            unexpected_paths,
            physical_complete,
        )
        if physical_divergence:
            classes.add(TreeRecoveryClassification.PHYSICAL_DIVERGENCE)
            reasons.append("physical tree contents diverge from durable evidence")
        if unexpected_paths:
            reasons.append(
                "unexpected destination objects: "
                + ", ".join(unexpected_paths)
            )

        if lock.state != TreeDestinationLockState.RELEASED.value:
            classes.add(TreeRecoveryClassification.ACTIVE_OR_UNKNOWN)
            uncertainties.append(
                "destination lock is not durably released; process termination "
                "cannot be proven from heartbeat or PID"
            )
        if lock.lease_expired:
            uncertainties.append(
                "destination lock lease is expired; expiry alone is not proof "
                "that its process terminated"
            )
        uncertainties.append(
            "OS-level lock ownership was not probed to preserve read-only semantics"
        )

        if execution.recovery_state in {
            TreeRecoveryState.REVIEW_REQUIRED,
            TreeRecoveryState.IN_PROGRESS,
        }:
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)
            reasons.append(
                f"execution recovery state is {execution.recovery_state.value}"
            )
        final_classes = self._final_result_classifications(
            execution, final_result
        )
        if final_classes:
            classes.update(final_classes)
            reasons.append("durable final result is not a clean success")
        if self._interrupted(execution):
            classes.add(TreeRecoveryClassification.INTERRUPTED)
            reasons.append(
                f"execution is {execution.state.value} and has not cleanly closed"
            )
        if self._needs_reconciliation(
            execution, final_result, lock, directory_reports, file_reports
        ):
            classes.add(TreeRecoveryClassification.RECONCILIATION_REQUIRED)

        unit_classifications = {
            item.classification for item in (*directory_reports, *file_reports)
        }
        if (
            unit_classifications
            - {
                TreeRecoveryUnitClassification.CONFIRMED,
                TreeRecoveryUnitClassification.NOT_APPLIED,
            }
        ):
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)

        if (
            journal_error
            or evidence_problems
            or physical_divergence
            or unexpected_paths
            or final_result is None
            and execution.state is TreeExecutionDurableState.CLOSED
        ):
            if classes - {
                TreeRecoveryClassification.EVIDENCE_INCONSISTENT,
                TreeRecoveryClassification.PHYSICAL_DIVERGENCE,
            }:
                classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)

        if self._cleanly_closed(
            execution,
            final_result,
            lock,
            journal_complete,
            journal_error,
            evidence_problems,
            physical_complete,
            physical_divergence,
            unexpected_paths,
            directory_reports,
            file_reports,
        ):
            classes.add(TreeRecoveryClassification.CLEANLY_CLOSED)

        if not classes:
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)

        summary = self._summary(
            directory_reports, file_reports, unexpected_paths
        )
        root_report = next(
            (
                item
                for item in directory_reports
                if item.relative_path == execution.root_relative_path
            ),
            None,
        )
        if root_report is not None:
            root_observed_state = root_report.observed_state
            root_observed_kind = root_report.observed_kind
            root_observed_device = root_report.observed_device
            root_observed_inode = root_report.observed_inode
            root_classification = root_report.classification
        elif root_entry is not None:
            root_observed_state = self._observe_entry(
                root_entry, physical_complete, []
            )[0]
            root_observed_kind = root_entry.kind.value
            root_observed_device = root_entry.metadata.device
            root_observed_inode = root_entry.metadata.inode
            root_classification = TreeRecoveryUnitClassification.UNEXPECTED
        else:
            root_observed_state = (
                TreeRecoveryObservationState.ABSENT
                if physical_complete
                else TreeRecoveryObservationState.UNKNOWN
            )
            root_observed_kind = ""
            root_observed_device = 0
            root_observed_inode = 0
            root_classification = TreeRecoveryUnitClassification.UNKNOWN
        return TreeRecoveryReport(
            execution_id=execution.execution_id,
            workspace_id=execution.workspace_id,
            reference_id=execution.reference_id,
            tree_id=execution.tree_id,
            manifest_digest=execution.manifest_digest,
            authorization_id=execution.authorization_id,
            direction=execution.direction,
            root_relative_path=execution.root_relative_path,
            process_instance_id=execution.process_instance_id,
            execution_state=execution.state.value,
            recovery_state=execution.recovery_state.value,
            fencing_token=execution.fencing_token,
            inspected_at=now.isoformat(),
            journal_complete=journal_complete,
            physical_complete=physical_complete,
            manifest=manifest.manifest if manifest is not None else {},
            authorization=(
                manifest.authorization if manifest is not None else {}
            ),
            authorization_digest=(
                manifest.authorization_digest
                if manifest is not None else ""
            ),
            manifest_created_at=(
                manifest.created_at if manifest is not None else ""
            ),
            capture=capture_report,
            classifications=tuple(
                item for item in TreeRecoveryClassification if item in classes
            ),
            execution=execution,
            final_result=final_result,
            lock=lock,
            directories=directory_reports,
            files=file_reports,
            root_observed_state=root_observed_state,
            root_observed_kind=root_observed_kind,
            root_observed_device=root_observed_device,
            root_observed_inode=root_observed_inode,
            root_classification=root_classification,
            unexpected_paths=unexpected_paths,
            summary=summary,
            uncertainties=tuple(dict.fromkeys(uncertainties)),
            reasons=tuple(dict.fromkeys(reasons)),
            journal_error=journal_error,
        )

    def _unavailable(
        self, execution_id: str, now: datetime, reason: str
    ) -> TreeRecoveryReport:
        return TreeRecoveryReport(
            execution_id=execution_id,
            inspected_at=now.isoformat(),
            classifications=(
                TreeRecoveryClassification.EVIDENCE_INCONSISTENT,
                TreeRecoveryClassification.ACTIVE_OR_UNKNOWN,
            ),
            uncertainties=(
                "journal context is unavailable; no physical conclusion is safe",
            ),
            reasons=(reason,),
            journal_error=reason,
        )

    def _final_result_classifications(
        self,
        execution: TreeExecutionIdentityDTO,
        final_result: TreeExecutionFinalResultDTO | None,
    ) -> set[TreeRecoveryClassification]:
        if final_result is None:
            return set()
        classes: set[TreeRecoveryClassification] = set()
        if (
            final_result.consistency_state
            is TreeJournalConsistencyState.INCONSISTENT
        ):
            classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)
        if final_result.verification_state in {
            TreeFinalVerificationState.DIVERGED,
            TreeFinalVerificationState.BLOCKED,
        }:
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)
        if final_result.verification_state is TreeFinalVerificationState.PENDING:
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)
        if (
            final_result.consistency_state
            is TreeJournalConsistencyState.UNKNOWN
        ):
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)
        if final_result.release_state in {
            TreeFinalReleaseState.HELD,
            TreeFinalReleaseState.UNCERTAIN,
        }:
            classes.add(TreeRecoveryClassification.RECONCILIATION_REQUIRED)
        if (
            final_result.release_state is TreeFinalReleaseState.RELEASED
            and (
                final_result.verification_state
                is not TreeFinalVerificationState.VALID
                or final_result.consistency_state
                is not TreeJournalConsistencyState.VALID
            )
        ):
            classes.add(TreeRecoveryClassification.EVIDENCE_INCONSISTENT)
        if (
            execution.state is TreeExecutionDurableState.CLOSED
            and final_result.state != "SUCCEEDED"
        ):
            classes.add(TreeRecoveryClassification.REVIEW_REQUIRED)
        return classes

    def _journal_structure_problems(
        self,
        execution: TreeExecutionIdentityDTO,
        manifest: TreeExecutionManifestDTO,
        directories,
        files: tuple[TreeFileUnitDTO, ...],
        final_result: TreeExecutionFinalResultDTO | None,
        uncertainties: list[str],
    ) -> list[str]:
        problems: list[str] = []
        auth = manifest.authorization
        if str(manifest.manifest_digest).lower() != execution.manifest_digest.lower():
            problems.append("execution manifest digest does not match identity")
        if str(auth.get("authorization_id", "")) != execution.authorization_id:
            problems.append("authorization id does not match execution identity")
        authorization_digest = str(
            auth.get("manifest_digest", "")
        ).lower()
        if authorization_digest != execution.manifest_digest.lower():
            problems.append(
                "authorization manifest digest does not match identity"
            )
        if str(auth.get("direction", "")) != execution.direction:
            problems.append("authorization direction does not match execution")
        if (
            str(auth.get("root_relative_path", ""))
            != execution.root_relative_path
        ):
            problems.append("authorization root does not match execution")

        authorized_ops = {
            str(item) for item in auth.get("authorized_file_operation_ids", ())
        }
        unit_ops = {unit.operation_id for unit in files}
        if unit_ops - authorized_ops:
            problems.append(
                "durable file units contain unauthorized operations"
            )
        if authorized_ops - unit_ops:
            note = (
                "authorized file operations have no durable file units: "
                + ", ".join(sorted(authorized_ops - unit_ops))
            )
            if (
                execution.state is TreeExecutionDurableState.CLOSED
                or (
                    final_result is not None
                    and final_result.state == "SUCCEEDED"
                )
            ):
                problems.append(note)
            else:
                uncertainties.append(note)
        authorized_paths = {
            str(item) for item in auth.get("authorized_element_paths", ())
        }
        unit_paths = {
            str(item.relative_path) for item in (*directories, *files)
        }
        if unit_paths - authorized_paths:
            problems.append("durable units contain unauthorized paths")

        expected_dirs = {execution.root_relative_path}
        expected_dirs.update(
            str(item)
            for item in auth.get("authorized_structural_directories", ())
        )
        expected_dirs.update(
            str(item)
            for item in auth.get("authorized_empty_directories", ())
        )
        unit_dirs = {item.relative_path for item in directories}
        if expected_dirs - unit_dirs:
            note = (
                "authorized directories have no durable units: "
                + ", ".join(sorted(expected_dirs - unit_dirs))
            )
            if (
                execution.state is TreeExecutionDurableState.CLOSED
                or (
                    final_result is not None
                    and final_result.state == "SUCCEEDED"
                )
            ):
                problems.append(note)
            else:
                uncertainties.append(note)
        if unit_dirs - expected_dirs:
            problems.append("durable directory units contain unauthorized paths")

        if final_result is not None:
            if (
                final_result.manifest_digest.lower()
                != execution.manifest_digest.lower()
            ):
                problems.append("final result manifest digest does not match")
            if final_result.authorization_id != execution.authorization_id:
                problems.append("final result authorization id does not match")
            if final_result.direction != execution.direction:
                problems.append("final result direction does not match")
            if (
                final_result.release_state is TreeFinalReleaseState.RELEASED
                and execution.state is not TreeExecutionDurableState.CLOSED
            ):
                problems.append(
                    "final result is released while execution is not closed"
                )
            if (
                execution.state is TreeExecutionDurableState.CLOSED
                and final_result.release_state
                is not TreeFinalReleaseState.RELEASED
            ):
                problems.append(
                    "closed execution final result is not released"
                )
        elif execution.state is TreeExecutionDurableState.CLOSED:
            problems.append("closed execution has no durable final result")
        return problems

    def _lock_consistency_problems(
        self,
        execution: TreeExecutionIdentityDTO,
        final_result: TreeExecutionFinalResultDTO | None,
        lock: TreeRecoveryLockDTO,
    ) -> list[str]:
        problems: list[str] = []
        lock_state = lock.state
        if lock_state != "ABSENT" and (
            lock.execution_id != execution.execution_id
            or lock.process_instance_id != execution.process_instance_id
            or lock.fencing_token != execution.fencing_token
        ):
            problems.append("destination lock owner does not match execution")
        if (
            execution.state is TreeExecutionDurableState.CLOSED
            and lock_state != TreeDestinationLockState.RELEASED.value
        ):
            problems.append("closed execution still holds an unreleased lock")
        if (
            final_result is not None
            and final_result.release_state is TreeFinalReleaseState.RELEASED
            and lock_state != TreeDestinationLockState.RELEASED.value
        ):
            problems.append("final result is released but its lock is not")
        if (
            execution.state is TreeExecutionDurableState.ACTIVE
            and lock_state == TreeDestinationLockState.RELEASED.value
        ):
            problems.append("active execution has a released destination lock")
        return problems

    def _authorized_paths(
        self,
        manifest: TreeExecutionManifestDTO,
        execution: TreeExecutionIdentityDTO,
    ) -> set[str]:
        auth = manifest.authorization
        paths = {
            str(item)
            for item in auth.get("authorized_element_paths", ())
            if str(item)
        }
        paths.add(execution.root_relative_path)
        paths.update(
            str(item)
            for item in auth.get("authorized_structural_directories", ())
            if str(item)
        )
        paths.update(
            str(item)
            for item in auth.get("authorized_empty_directories", ())
            if str(item)
        )
        return paths

    def _lock_report(
        self,
        execution: TreeExecutionIdentityDTO,
        root_path: str,
        now: datetime,
        uncertainties: list[str],
    ) -> TreeRecoveryLockDTO:
        normalized = normalize_destination_path(root_path)
        try:
            durable = self.journal.get_tree_destination_lock(normalized)
        except NotFound:
            return TreeRecoveryLockDTO(
                normalized_path=normalized,
                execution_id=execution.execution_id,
                process_instance_id=execution.process_instance_id,
                fencing_token=execution.fencing_token,
                state="ABSENT",
                detail="no durable destination lock exists for this tree root",
            )
        related: set[str] = set()
        for item in self.journal.list_tree_destination_locks():
            if item.normalized_path == normalized:
                continue
            if self._paths_overlap(item.normalized_path, normalized):
                related.add(f"{item.execution_id}:{item.state.value}")
        lease_expired = False
        if durable.heartbeat_at:
            try:
                heartbeat = self._parse_time(durable.heartbeat_at)
                lease_expired = (
                    now - heartbeat
                    > timedelta(seconds=self.lease_timeout_seconds)
                )
            except (TypeError, ValueError):
                uncertainties.append(
                    "destination lock heartbeat timestamp is invalid"
                )
        else:
            uncertainties.append("destination lock has no heartbeat timestamp")
        if (
            durable.execution_id != execution.execution_id
            or durable.process_instance_id != execution.process_instance_id
            or durable.fencing_token != execution.fencing_token
        ):
            uncertainties.append(
                "destination lock owner or fencing token does not match execution"
            )
        return TreeRecoveryLockDTO(
            normalized_path=durable.normalized_path,
            execution_id=durable.execution_id,
            process_instance_id=durable.process_instance_id,
            fencing_token=durable.fencing_token,
            state=durable.state.value,
            acquired_at=durable.acquired_at,
            heartbeat_at=durable.heartbeat_at,
            released_at=durable.released_at,
            lease_expired=lease_expired,
            physical_lock_state="UNKNOWN",
            related_locks=tuple(sorted(related)),
            detail=(
                "durable lock state only; OS lock ownership was not probed"
            ),
        )

    def _directory_report(
        self,
        unit,
        entry,
        physical_complete: bool,
        uncertainties: list[str],
    ) -> TreeRecoveryDirectoryUnitDTO:
        observed, detail = self._observe_entry(
            entry, physical_complete, uncertainties
        )
        classification = self._classify_directory(unit, observed, entry)
        return TreeRecoveryDirectoryUnitDTO(
            relative_path=unit.relative_path,
            role=str(unit.role),
            durable_state=unit.state.value,
            intent_state=unit.intent_state.value,
            effect_state=unit.effect_state.value,
            verification_state=unit.verification_state.value,
            cleanup_state=unit.cleanup_state.value,
            unit_id=unit.unit_id,
            device=unit.device,
            inode=unit.inode,
            mode=unit.mode,
            observed_state=observed,
            observed_kind="" if entry is None else entry.kind.value,
            observed_device=0 if entry is None else entry.metadata.device,
            observed_inode=0 if entry is None else entry.metadata.inode,
            classification=classification,
            detail=detail,
            intent_at=unit.intent_at,
            observed_at=unit.observed_at,
            confirmed_at=unit.confirmed_at,
            cleanup_intent_at=unit.cleanup_intent_at,
            cleanup_completed_at=unit.cleanup_completed_at,
        )

    def _file_report(
        self,
        execution: TreeExecutionIdentityDTO,
        unit: TreeFileUnitDTO,
        uncertainties: list[str],
        entry=None,
        physical_complete: bool = False,
    ) -> TreeRecoveryFileUnitDTO:
        individual_status = ""
        phases: tuple[str, ...] = ()
        individual_evidence: tuple[dict, ...] = ()
        individual_intent: dict = {}
        individual_classification = ""
        consistency = TreeJournalConsistencyState.UNKNOWN.value
        if unit.individual_intent_id:
            try:
                intent = self.journal.get_operation_intent(
                    unit.individual_intent_id
                )
                evidence = self.journal.load(unit.individual_intent_id)
                individual_status = str(intent.status)
                individual_intent = self._intent_payload(intent)
                phases = tuple(item.phase for item in evidence)
                individual_evidence = tuple(
                    self._evidence_payload(item) for item in evidence
                )
                mismatched = (
                    intent.tree_unit_id != unit.unit_id
                    or intent.operation_id != unit.operation_id
                    or intent.relative_path != unit.relative_path
                    or intent.operation_kind != unit.operation_kind
                )
                if mismatched or (
                    unit.state.value == "CONFIRMED"
                    and (
                        individual_status != "SUCCEEDED"
                        or "PUBLISHED" not in phases
                        or "COMPLETED" not in phases
                    )
                ) or (
                    unit.state.value == "DELETED"
                    and (
                        individual_status != "SUCCEEDED"
                        or "DELETED" not in phases
                        or "COMPLETED" not in phases
                    )
                ):
                    consistency = (
                        TreeJournalConsistencyState.INCONSISTENT.value
                    )
                else:
                    consistency = TreeJournalConsistencyState.VALID.value
            except Exception as exc:
                consistency = TreeJournalConsistencyState.INCONSISTENT.value
                uncertainties.append(
                    f"individual intent {unit.individual_intent_id} for "
                    f"{unit.relative_path} could not be read: "
                    f"{type(exc).__name__}: {exc}"
                )
        if (
            unit.state.value in {"CONFIRMED", "DELETED"}
            and not unit.individual_intent_id
        ):
            consistency = TreeJournalConsistencyState.INCONSISTENT.value
        if self.individual_diagnostics is not None and unit.individual_intent_id:
            try:
                diagnosis = self.individual_diagnostics.diagnose(
                    ReconciliationDiagnosisQuery(
                        intent_id=unit.individual_intent_id,
                        master_root=execution.source_root_path,
                        reference_root=execution.destination_root_path,
                    )
                )
                individual_classification = diagnosis.classification.value
            except Exception as exc:
                uncertainties.append(
                    f"individual diagnosis for {unit.relative_path} failed: "
                    f"{type(exc).__name__}: {exc}"
                )
        observed, detail = self._observe_entry(
            entry, physical_complete, uncertainties
        )
        classification = self._classify_file(unit, observed, entry)
        return TreeRecoveryFileUnitDTO(
            relative_path=unit.relative_path,
            operation_id=unit.operation_id,
            operation_kind=unit.operation_kind,
            direction=unit.direction,
            durable_state=unit.state.value,
            publication_state=unit.publication_state.value,
            verification_state=unit.verification_state.value,
            unit_id=unit.unit_id,
            intent_state=unit.intent_state.value,
            individual_intent_id=unit.individual_intent_id,
            individual_status=individual_status,
            individual_phases=phases,
            individual_evidence=individual_evidence,
            individual_intent=individual_intent,
            individual_classification=individual_classification,
            expected_hash=unit.expected_hash,
            published_hash=unit.published_hash,
            source_device=unit.source_device,
            source_inode=unit.source_inode,
            destination_device=unit.destination_device,
            destination_inode=unit.destination_inode,
            observed_state=observed,
            observed_kind="" if entry is None else entry.kind.value,
            observed_hash=(
                ""
                if entry is None or entry.fingerprint is None
                else entry.fingerprint.value
            ),
            observed_device=0 if entry is None else entry.metadata.device,
            observed_inode=0 if entry is None else entry.metadata.inode,
            journal_consistency=consistency,
            classification=classification,
            detail=detail,
            intent_at=unit.intent_at,
            individual_linked_at=unit.individual_linked_at,
            published_at=unit.published_at,
            verified_at=unit.verified_at,
            confirmed_at=unit.confirmed_at,
        )

    def _capture_report(
        self, capture: InventoryCapture
    ) -> TreeRecoveryCaptureDTO:
        result = capture.result
        return TreeRecoveryCaptureDTO(
            root_id=str(capture.root_id),
            revision_id=str(capture.revision_id),
            capture_id=result.capture_id,
            status=result.status.value,
            availability=result.availability.value,
            secure=bool(result.secure),
            cancelled=bool(result.cancelled),
            errors=tuple(result.errors),
            unstable=tuple(result.unstable),
            started_at=result.started_at,
            finished_at=result.finished_at,
            root_path=result.root_path,
            root_device=result.root_device,
            root_inode=result.root_inode,
            normalization=result.normalization,
        )

    @staticmethod
    def _intent_payload(intent) -> dict:
        return {
            "intent_id": intent.intent_id,
            "operation_id": intent.operation_id,
            "plan_id": intent.plan_id,
            "reference_id": intent.reference_id,
            "relative_path": intent.relative_path,
            "operation_kind": intent.operation_kind,
            "revision_id": intent.revision_id,
            "preconditions": intent.preconditions,
            "direction": intent.direction,
            "source_root_path": intent.source_root_path,
            "destination_root_path": intent.destination_root_path,
            "tree_execution_id": intent.tree_execution_id,
            "tree_unit_id": intent.tree_unit_id,
        }

    @staticmethod
    def _evidence_payload(evidence) -> dict:
        return {
            "intent_id": evidence.intent_id,
            "phase": evidence.phase,
            "data": evidence.data,
            "created_at": evidence.created_at,
        }

    def _observe_entry(
        self,
        entry,
        physical_complete: bool,
        uncertainties: list[str],
    ) -> tuple[TreeRecoveryObservationState, str]:
        if entry is None:
            if physical_complete:
                return TreeRecoveryObservationState.ABSENT, "path is absent"
            return (
                TreeRecoveryObservationState.UNKNOWN,
                "path was not observed by a complete, secure inventory",
            )
        if not entry.exists:
            return TreeRecoveryObservationState.ABSENT, "entry does not exist"
        if entry.observation is ObservationState.UNSTABLE:
            uncertainties.append(
                f"physical entry was unstable: {entry.relative_path.value}"
            )
            return TreeRecoveryObservationState.UNSTABLE, "entry was unstable"
        if entry.observation is ObservationState.ERROR:
            return TreeRecoveryObservationState.ACCESS_ERROR, "entry read error"
        if entry.kind is EntryKind.SYMLINK:
            return TreeRecoveryObservationState.SYMLINK, "entry is a symlink"
        return TreeRecoveryObservationState.OBSERVED, ""

    def _classify_directory(
        self, unit, observed: TreeRecoveryObservationState, entry
    ) -> TreeRecoveryUnitClassification:
        state = unit.state.value
        if observed in {
            TreeRecoveryObservationState.SYMLINK,
            TreeRecoveryObservationState.UNSAFE_PATH,
            TreeRecoveryObservationState.UNSTABLE,
            TreeRecoveryObservationState.ACCESS_ERROR,
        }:
            return TreeRecoveryUnitClassification.DIVERGED
        if observed is TreeRecoveryObservationState.UNKNOWN:
            return TreeRecoveryUnitClassification.UNKNOWN
        if state == "DELETED":
            if observed is TreeRecoveryObservationState.ABSENT:
                return TreeRecoveryUnitClassification.CONFIRMED
            return TreeRecoveryUnitClassification.DIVERGED
        if observed is TreeRecoveryObservationState.ABSENT:
            if state == "CONFIRMED":
                return TreeRecoveryUnitClassification.MISSING
            if state == "NOT_APPLIED":
                return TreeRecoveryUnitClassification.NOT_APPLIED
            if state == "FAILED":
                return TreeRecoveryUnitClassification.FAILED
            if state in {"AMBIGUOUS", "RECONCILIATION_REQUIRED"}:
                return TreeRecoveryUnitClassification.AMBIGUOUS
            return TreeRecoveryUnitClassification.AMBIGUOUS
        if entry is None or entry.kind is not EntryKind.DIRECTORY:
            return TreeRecoveryUnitClassification.DIVERGED
        if (
            unit.device
            and unit.inode
            and (
                entry.metadata.device != unit.device
                or entry.metadata.inode != unit.inode
            )
        ):
            return TreeRecoveryUnitClassification.DIVERGED
        if state == "CONFIRMED":
            return TreeRecoveryUnitClassification.CONFIRMED
        if state == "FAILED":
            return TreeRecoveryUnitClassification.AMBIGUOUS
        return TreeRecoveryUnitClassification.AMBIGUOUS

    def _classify_file(
        self, unit, observed: TreeRecoveryObservationState, entry
    ) -> TreeRecoveryUnitClassification:
        state = unit.state.value
        if observed in {
            TreeRecoveryObservationState.SYMLINK,
            TreeRecoveryObservationState.UNSAFE_PATH,
            TreeRecoveryObservationState.UNSTABLE,
            TreeRecoveryObservationState.ACCESS_ERROR,
        }:
            return TreeRecoveryUnitClassification.DIVERGED
        if observed is TreeRecoveryObservationState.UNKNOWN:
            return TreeRecoveryUnitClassification.UNKNOWN
        if state == "DELETED":
            if observed is TreeRecoveryObservationState.ABSENT:
                return TreeRecoveryUnitClassification.CONFIRMED
            return TreeRecoveryUnitClassification.DIVERGED
        if observed is TreeRecoveryObservationState.ABSENT:
            if state == "CONFIRMED":
                return TreeRecoveryUnitClassification.MISSING
            if state == "NOT_APPLIED":
                return TreeRecoveryUnitClassification.NOT_APPLIED
            if state == "FAILED":
                return TreeRecoveryUnitClassification.FAILED
            if state == "DIVERGED":
                return TreeRecoveryUnitClassification.DIVERGED
            if state in {"AMBIGUOUS", "RECONCILIATION_REQUIRED"}:
                return TreeRecoveryUnitClassification.AMBIGUOUS
            return TreeRecoveryUnitClassification.AMBIGUOUS
        if entry is None or entry.kind is not EntryKind.FILE:
            return TreeRecoveryUnitClassification.DIVERGED
        expected_hash = unit.published_hash or unit.expected_hash
        observed_hash = (
            "" if entry.fingerprint is None else entry.fingerprint.value
        )
        if expected_hash and observed_hash != expected_hash:
            return TreeRecoveryUnitClassification.DIVERGED
        if (
            unit.destination_device
            and unit.destination_inode
            and (
                entry.metadata.device != unit.destination_device
                or entry.metadata.inode != unit.destination_inode
            )
        ):
            return TreeRecoveryUnitClassification.DIVERGED
        if state == "CONFIRMED":
            return TreeRecoveryUnitClassification.CONFIRMED
        if state == "FAILED":
            return TreeRecoveryUnitClassification.AMBIGUOUS
        return TreeRecoveryUnitClassification.AMBIGUOUS

    def _has_physical_divergence(
        self,
        root_entry,
        directories,
        files,
        unexpected_paths,
        physical_complete: bool,
    ) -> bool:
        if unexpected_paths:
            return True
        for item in (*directories, *files):
            if item.classification in {
                TreeRecoveryUnitClassification.DIVERGED,
                TreeRecoveryUnitClassification.MISSING,
            }:
                return True
        if physical_complete and root_entry is None:
            return True
        return False

    def _needs_reconciliation(
        self,
        execution: TreeExecutionIdentityDTO,
        final_result: TreeExecutionFinalResultDTO | None,
        lock: TreeRecoveryLockDTO,
        directories,
        files,
    ) -> bool:
        if execution.recovery_state is TreeRecoveryState.REVIEW_REQUIRED:
            return True
        if final_result is not None and final_result.release_state in {
            TreeFinalReleaseState.HELD,
            TreeFinalReleaseState.UNCERTAIN,
        }:
            return True
        if lock.state == TreeDestinationLockState.RECOVERY_REQUIRED.value:
            return True
        return any(
            item.classification in {
                TreeRecoveryUnitClassification.AMBIGUOUS,
                TreeRecoveryUnitClassification.MISSING,
                TreeRecoveryUnitClassification.DIVERGED,
            }
            for item in (*directories, *files)
        )

    def _interrupted(self, execution: TreeExecutionIdentityDTO) -> bool:
        return execution.state in {
            TreeExecutionDurableState.PREPARED,
            TreeExecutionDurableState.ACTIVE,
            TreeExecutionDurableState.VERIFYING,
            TreeExecutionDurableState.VERIFIED_PENDING_RELEASE,
        }

    def _cleanly_closed(
        self,
        execution: TreeExecutionIdentityDTO,
        final_result: TreeExecutionFinalResultDTO | None,
        lock: TreeRecoveryLockDTO,
        journal_complete: bool,
        journal_error: str,
        evidence_problems,
        physical_complete: bool,
        physical_divergence: bool,
        unexpected_paths,
        directories,
        files,
    ) -> bool:
        if not journal_complete or journal_error or evidence_problems:
            return False
        if not physical_complete:
            return False
        if execution.state is not TreeExecutionDurableState.CLOSED:
            return False
        if lock.state != TreeDestinationLockState.RELEASED.value:
            return False
        if physical_divergence or unexpected_paths:
            return False
        if final_result is None:
            return False
        if (
            final_result.state != "SUCCEEDED"
            or final_result.verification_state
            is not TreeFinalVerificationState.VALID
            or final_result.consistency_state
            is not TreeJournalConsistencyState.VALID
            or final_result.release_state is not TreeFinalReleaseState.RELEASED
        ):
            return False
        if any(
            item.journal_consistency != "VALID" for item in files
        ):
            return False
        return all(
            item.classification is TreeRecoveryUnitClassification.CONFIRMED
            for item in (*directories, *files)
        )

    def _summary(
        self, directories, files, unexpected_paths
    ) -> TreeRecoverySummaryDTO:
        items = (*directories, *files)
        counts = {
            "CONFIRMED": 0,
            "NOT_APPLIED": 0,
            "FAILED": 0,
            "AMBIGUOUS": 0,
            "DIVERGED": 0,
            "MISSING": 0,
            "UNKNOWN": 0,
        }
        for item in items:
            counts[item.classification.value] = (
                counts.get(item.classification.value, 0) + 1
            )
        return TreeRecoverySummaryDTO(
            directory_total=len(directories),
            file_total=len(files),
            confirmed=counts["CONFIRMED"],
            not_applied=counts["NOT_APPLIED"],
            failed=counts["FAILED"],
            ambiguous=counts["AMBIGUOUS"],
            divergent=counts["DIVERGED"],
            missing=counts["MISSING"],
            unexpected=len(unexpected_paths),
            pending=counts["UNKNOWN"],
        )

    def _capture_complete(self, capture: InventoryCapture) -> bool:
        return (
            capture.result.status is CaptureStatus.COMPLETE
            and capture.result.secure
            and not capture.result.cancelled
            and not capture.result.errors
            and not capture.result.unstable
        )

    def _within_root(self, path: str, root: str) -> bool:
        return path == root or path.startswith(root.rstrip("/") + "/")

    def _paths_overlap(self, left: str, right: str) -> bool:
        left = normalize_destination_path(left)
        right = normalize_destination_path(right)
        if left == right:
            return True
        try:
            common = os.path.commonpath((left, right))
        except ValueError:
            return False
        return common == left or common == right

    def _now(self) -> datetime:
        value = self.clock()
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return self._parse_time(str(value))

    def _parse_time(self, value: str) -> datetime:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

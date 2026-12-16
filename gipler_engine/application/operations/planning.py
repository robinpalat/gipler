"""Planning-only Operations service. No file is read, created or modified."""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timezone

from ...contracts.errors import Blocked, NotFound, StaleRevision, ValidationError
from ...contracts.read_models import AnalysisResultView
from ...contracts.results import Freshness, Validity
from ...domain.comparison.results import ComparisonOutcome, ComparisonResult
from ...domain.inventory.entries import EntryKind, InventoryEntry, ObservationState
from ...domain.membership.evaluator import covers_path
from ...domain.operations.plan import (
    OperationAuthorizationState,
    OperationDirection,
    OperationKind,
    OperationPlan,
    PlanState,
    PlannedOperation,
)
from ...domain.operations.tree import (
    PlannedTreeOperation,
    TreeEligibility,
    TreeElement,
    TreeElementRole,
)
from ...domain.operations.preconditions import OperationPrecondition
from ...domain.shared.ids import (
    AnalysisId, OperationId, PlanId, ReferenceId, RevisionId,
)
from ...domain.shared.paths import RelativePath
from ..analysis.membership import EffectiveInventory


class OperationPlanStore:
    """In-memory phase-1 plan store. No historical persistence by design."""

    def __init__(self) -> None:
        self._plans: dict[str, OperationPlan] = {}
        self._trees: dict[str, PlannedTreeOperation] = {}
        self._lock = threading.RLock()

    def put(self, plan: OperationPlan) -> None:
        with self._lock:
            self._plans[str(plan.plan_id)] = plan

    def get(self, plan_id: str) -> OperationPlan:
        with self._lock:
            plan = self._plans.get(str(plan_id))
        if plan is None:
            raise NotFound(f"operation plan not found: {plan_id}")
        return plan

    def replace(self, plan: OperationPlan) -> None:
        self.put(plan)

    def invalidate(self, plan_id: str, reason: str = "") -> OperationPlan:
        with self._lock:
            plan = self._plans.get(str(plan_id))
            if plan is None:
                raise NotFound(f"operation plan not found: {plan_id}")
            stale = plan.stale(reason)
            self._plans[str(plan_id)] = stale
            return stale

    def invalidate_for_workspace(self, workspace_id: str, reference_id: str = "",
                                 reason: str = "") -> tuple[OperationPlan, ...]:
        with self._lock:
            changed: list[OperationPlan] = []
            for plan_id, plan in tuple(self._plans.items()):
                if str(plan.workspace_id) != str(workspace_id):
                    continue
                if reference_id and str(plan.reference_id) != str(reference_id):
                    continue
                if plan.state is PlanState.STALE:
                    continue
                stale = plan.stale(reason)
                self._plans[plan_id] = stale
                changed.append(stale)
            for tree_id, tree in tuple(self._trees.items()):
                if str(tree.workspace_id) != str(workspace_id):
                    continue
                if reference_id and str(tree.reference_id) != str(reference_id):
                    continue
                if tree.state is PlanState.STALE:
                    continue
                self._trees[tree_id] = tree.stale(reason)
            return tuple(changed)

    def all(self) -> tuple[OperationPlan, ...]:
        with self._lock:
            return tuple(self._plans.values())

    # -- tree plans ----------------------------------------------------
    def put_tree(self, tree: PlannedTreeOperation) -> None:
        with self._lock:
            self._trees[str(tree.tree_id)] = tree

    def get_tree(self, tree_id: str) -> PlannedTreeOperation:
        with self._lock:
            tree = self._trees.get(str(tree_id))
        if tree is None:
            raise NotFound(f"tree plan not found: {tree_id}")
        return tree

    def replace_tree(self, tree: PlannedTreeOperation) -> None:
        self.put_tree(tree)

    def invalidate_tree(self, tree_id: str, reason: str = "") -> PlannedTreeOperation:
        with self._lock:
            tree = self._trees.get(str(tree_id))
            if tree is None:
                raise NotFound(f"tree plan not found: {tree_id}")
            stale = tree.stale(reason)
            self._trees[str(tree_id)] = stale
            return stale

    def all_trees(self) -> tuple[PlannedTreeOperation, ...]:
        with self._lock:
            return tuple(self._trees.values())


class OperationPlanningService:
    """Builds a plan from already-computed analysis evidence."""

    def __init__(self, store: OperationPlanStore | None = None,
                 clock: object | None = None) -> None:
        self.store = store or OperationPlanStore()
        self.clock = clock

    def prepare(
        self,
        effective: EffectiveInventory,
        comparisons: tuple[ComparisonResult, ...],
        analysis_id: str,
        workspace_id: str,
        reference_id: str,
        selection: tuple[str, ...] = (),
        analysis_result: AnalysisResultView | None = None,
        sync_destination: str = "",
        direction: OperationDirection = OperationDirection.MASTER_TO_REFERENCE,
        source_root_path: str = "",
        destination_root_path: str = "",
        membership_actions: bool = False,
    ) -> OperationPlan:
        self._validate_context(effective, analysis_id, workspace_id, reference_id,
                               analysis_result)
        master = {entry.relative_path.value: entry for entry in effective.master_entries}
        reference = {entry.relative_path.value: entry for entry in effective.reference_entries}
        selected = set(selection or ())
        operations: list[PlannedOperation] = []

        for result in comparisons:
            path = result.relative_path.value
            if selected and path not in selected:
                continue
            master_entry = master.get(path)
            reference_entry = reference.get(path)
            if direction is OperationDirection.REFERENCE_TO_MASTER:
                operation = self._incorporation_for(
                    effective, result, master_entry, reference_entry
                )
            else:
                operation = self._operation_for(
                    effective, result, master_entry, reference_entry
                )
            if operation is not None:
                operations.append(operation)
            if membership_actions:
                membership = self._membership_for(
                    effective, result, master_entry, reference_entry
                )
                if membership is not None:
                    operations.append(membership)

        plan = OperationPlan(
            plan_id=PlanId(f"plan-{uuid.uuid4().hex}"),
            workspace_id=effective.workspace_id,
            reference_id=ReferenceId(reference_id),
            analysis_id=AnalysisId(analysis_id),
            revision_id=effective.master_capture.revision_id,
            rules_revision_id=effective.rules_revision_id,
            master_capture_id=effective.master_capture.capture_id,
            reference_capture_id=effective.reference_capture.capture_id,
            created_at=self._now(),
            state=PlanState.DRAFT,
            operations=tuple(operations),
            sync_destination=sync_destination,
            direction=direction,
            source_root_path=source_root_path,
            destination_root_path=destination_root_path,
        )
        self.store.put(plan)
        return plan

    def _membership_for(
        self,
        effective: EffectiveInventory,
        result: ComparisonResult,
        master: InventoryEntry | None,
        reference: InventoryEntry | None,
    ) -> PlannedOperation | None:
        """Propone Indeterminar (nuevo en maestro) o Excluir (nuevo en referencia).

        Son operaciones de pertenencia reales, no copias etiquetadas: nunca
        pasan por el ejecutor físico de archivos.
        """
        path = result.relative_path.value
        # Una sola operación por archivo: Indeterminar es una acción
        # alternativa sobre la operación existente del maestro, no otra fila.
        # Sólo los nuevos de la referencia (sin operación física) reciben
        # su única operación de exclusión.
        if result.outcome is not ComparisonOutcome.ONLY_REFERENCE:
            return None
        entry = reference
        # Pendiente de decisión: visible, pero sin acción elegida.
        kind = OperationKind.UNDECIDED
        source_root = effective.reference_capture.root_id
        destination_root = effective.master_capture.root_id
        already = any(
            covers_path(rule.value, path)
            for rule in effective.excluded_paths
        )
        if already:
            return None
        if (
            entry is None
            or entry.kind is not EntryKind.FILE
            or entry.observation is not ObservationState.STABLE
            or entry.fingerprint is None
        ):
            return None
        return PlannedOperation(
            operation_id=OperationId(f"op-{uuid.uuid4().hex}"),
            kind=kind,
            relative_path=result.relative_path,
            source_root_id=source_root,
            destination_root_id=destination_root,
            precondition=OperationPrecondition(
                source_kind=entry.kind.value,
                source_hash=entry.fingerprint.value,
                revision_id=effective.rules_revision_id,
            ),
        )

    def set_operation_action(self, command) -> OperationPlan:
        """Cambia la acción de una operación conservando su identidad.

        Sólo se admite mientras la operación siga pendiente: una operación
        autorizada o rechazada no puede reinterpretarse.
        """
        plan = self.store.get(str(command.plan_id))
        if plan.state in (PlanState.EXECUTING, PlanState.STALE, PlanState.INVALID):
            raise Blocked(
                f"plan state does not allow changing actions: {plan.state.value}"
            )
        operation = plan.operation(OperationId(str(command.operation_id)))
        if operation is None:
            raise NotFound(f"operation not found in plan: {command.operation_id}")
        if operation.authorization_state is not OperationAuthorizationState.PENDING:
            raise Blocked(
                "only pending operations can change action: "
                f"{operation.authorization_state.value}"
            )
        try:
            kind = OperationKind(str(command.kind))
        except ValueError as exc:
            raise ValidationError(f"unknown operation kind: {command.kind}") from exc
        if kind is operation.kind:
            return plan
        updated = plan.with_operation(replace(operation, kind=kind))
        self.store.replace(updated)
        return updated

    def prepare_tree(
        self,
        effective: EffectiveInventory,
        comparisons: tuple[ComparisonResult, ...],
        analysis_id: str,
        workspace_id: str,
        reference_id: str,
        *,
        root_path: str,
        direction: OperationDirection = OperationDirection.MASTER_TO_REFERENCE,
        source_root_path: str = "",
        destination_root_path: str = "",
        analysis_result: AnalysisResultView | None = None,
        allow_existing_root: bool = False,
    ) -> PlannedTreeOperation:
        """Build a deterministic tree manifest without touching the filesystem.

        The manifest is derived from the original captures, filtered through the
        effective inventories and the existing comparison results. It never
        scans the filesystem to decide membership.
        """
        self._validate_context(
            effective, analysis_id, workspace_id, reference_id, analysis_result
        )
        root = RelativePath(root_path)
        forward = direction is OperationDirection.MASTER_TO_REFERENCE
        source_capture = (
            effective.master_capture if forward else effective.reference_capture
        )
        destination_capture = (
            effective.reference_capture if forward else effective.master_capture
        )
        source_original = {
            entry.relative_path.value: entry
            for entry in source_capture.entries
        }
        destination_original = {
            entry.relative_path.value: entry
            for entry in destination_capture.entries
        }
        source_effective = {
            entry.relative_path.value: entry
            for entry in (
                effective.master_entries if forward else effective.reference_entries
            )
        }
        destination_effective = {
            entry.relative_path.value: entry
            for entry in (
                effective.reference_entries if forward else effective.master_entries
            )
        }
        comparison_by_path = {
            result.relative_path.value: result for result in comparisons
        }
        source_root = source_original.get(root.value)
        source_effective_root = source_effective.get(root.value)
        destination_root = destination_original.get(root.value)
        destination_effective_root = destination_effective.get(root.value)
        root_membership, root_membership_reason = self._tree_membership(
            effective, root.value, direction
        )

        root_blockers: list[str] = []
        root_eligibility = TreeEligibility.ELIGIBLE
        root_kind = (
            source_root.kind if source_root is not None else EntryKind.DIRECTORY
        )
        root_role = TreeElementRole.ROOT
        destination_root_exists = (
            destination_root is not None or destination_effective_root is not None
        )
        root_reused = False
        root_destination_device = 0
        root_destination_inode = 0
        if source_root is None:
            root_blockers.append("source tree root is missing")
            root_eligibility = TreeEligibility.BLOCKED
        elif source_root.kind is EntryKind.SYMLINK:
            root_blockers.append("source tree root is a symlink")
            root_eligibility = TreeEligibility.BLOCKED
            root_role = TreeElementRole.SYMLINK
        elif source_root.kind is not EntryKind.DIRECTORY:
            root_blockers.append("source tree root is not a directory")
            root_eligibility = TreeEligibility.BLOCKED
            root_role = TreeElementRole.FILE
        elif source_root.observation is not ObservationState.STABLE:
            root_blockers.append("source tree root is not stable")
            root_eligibility = TreeEligibility.BLOCKED
        elif root_membership is not None:
            root_eligibility = root_membership
            if root_membership_reason:
                root_blockers.append(root_membership_reason)
        elif source_effective_root is None:
            root_blockers.append("source tree root is absent from effective inventory")
            root_eligibility = TreeEligibility.BLOCKED
        elif (
            source_effective_root.kind is not EntryKind.DIRECTORY
            or source_effective_root.observation is not ObservationState.STABLE
        ):
            root_blockers.append(
                "source tree root is not a stable effective directory"
            )
            root_eligibility = TreeEligibility.BLOCKED
        elif destination_root_exists:
            if not allow_existing_root:
                root_blockers.append("destination tree root already exists")
                root_eligibility = TreeEligibility.BLOCKED
            elif destination_root is None:
                root_blockers.append(
                    "destination tree root is not physically inspectable"
                )
                root_eligibility = TreeEligibility.BLOCKED
            elif destination_root.kind is EntryKind.SYMLINK:
                root_blockers.append("destination tree root is a symlink")
                root_eligibility = TreeEligibility.BLOCKED
            elif destination_root.kind is not EntryKind.DIRECTORY:
                root_blockers.append("destination tree root is not a directory")
                root_eligibility = TreeEligibility.BLOCKED
            elif destination_root.observation is not ObservationState.STABLE:
                root_blockers.append("destination tree root is not stable")
                root_eligibility = TreeEligibility.BLOCKED
            else:
                root_reused = True
                root_destination_device = int(destination_root.metadata.device)
                root_destination_inode = int(destination_root.metadata.inode)

        root_element = TreeElement(
            relative_path=root,
            kind=root_kind,
            role=root_role,
            eligibility=root_eligibility,
            reason="; ".join(root_blockers),
            source_kind=root_kind.value,
            source_hash=(
                source_root.fingerprint.value
                if source_root is not None
                and source_root.fingerprint is not None
                else ""
            ),
            source_observation=(
                source_root.observation.value if source_root is not None else ""
            ),
            source_device=(
                int(source_root.metadata.device) if source_root is not None else 0
            ),
            source_inode=(
                int(source_root.metadata.inode) if source_root is not None else 0
            ),
            destination_absent=not destination_root_exists,
            destination_device=root_destination_device,
            destination_inode=root_destination_inode,
            reused=root_reused,
            comparison_outcome=(
                comparison_by_path.get(root.value).outcome.value
                if root.value in comparison_by_path else ""
            ),
        )
        if root_eligibility is not TreeEligibility.ELIGIBLE:
            digest = self._tree_digest(
                workspace_id, reference_id, direction, root,
                source_capture.root_id, destination_capture.root_id,
                source_root_path, destination_root_path, analysis_id,
                effective.master_capture.capture_id,
                effective.reference_capture.capture_id,
                effective.rules_revision_id, (root_element,),
                allow_existing_root=allow_existing_root,
            )
            tree = self._tree_result(
                direction=direction,
                root=root,
                effective=effective,
                analysis_id=analysis_id,
                workspace_id=workspace_id,
                reference_id=reference_id,
                source_capture=source_capture,
                destination_capture=destination_capture,
                source_root_path=source_root_path,
                destination_root_path=destination_root_path,
                elements=(root_element,),
                file_operations=(),
                digest=digest,
                allow_existing_root=allow_existing_root,
                blockers=tuple(root_blockers),
            )
            self.store.put_tree(tree)
            return tree

        elements_by_path: dict[str, TreeElement] = {root.value: root_element}
        source_scope = sorted(
            (
                (path, entry)
                for path, entry in source_original.items()
                if path != root.value
                and path.startswith(root.value + "/")
            ),
            key=lambda item: item[0],
        )
        for path, entry in source_scope:
            membership, membership_reason = self._tree_membership(
                effective, path, direction
            )
            destination_entry = (
                destination_original.get(path)
                or destination_effective.get(path)
            )
            comparison = comparison_by_path.get(path)
            comparison_outcome = comparison.outcome.value if comparison else ""
            route_blocked = comparison_outcome in {
                ComparisonOutcome.TYPE_CONFLICT.value,
                ComparisonOutcome.NOT_COMPARABLE.value,
            }
            role = TreeElementRole.FILE
            eligibility = TreeEligibility.ELIGIBLE
            reason = ""
            reused = False
            destination_device = 0
            destination_inode = 0
            destination_hash = ""
            destination_size = 0
            operation_kind = ""
            if entry.kind is EntryKind.SYMLINK:
                role = TreeElementRole.SYMLINK
                eligibility = TreeEligibility.BLOCKED
                reason = "symlink descendants are not published"
            elif entry.kind is EntryKind.DIRECTORY:
                role = TreeElementRole.DIRECTORY
                if destination_entry is not None and allow_existing_root:
                    if destination_entry.kind is EntryKind.SYMLINK:
                        eligibility = TreeEligibility.BLOCKED
                        reason = "destination directory is a symlink"
                    elif destination_entry.kind is not EntryKind.DIRECTORY:
                        eligibility = TreeEligibility.BLOCKED
                        reason = "destination path has an incompatible type"
                    elif destination_entry.observation is not ObservationState.STABLE:
                        eligibility = TreeEligibility.BLOCKED
                        reason = "destination directory is not stable"
                    else:
                        reused = True
                        destination_device = int(destination_entry.metadata.device)
                        destination_inode = int(destination_entry.metadata.inode)
            elif entry.kind is not EntryKind.FILE:
                role = TreeElementRole.OTHER
                eligibility = TreeEligibility.BLOCKED
                reason = "unsupported inventory entry kind"

            if membership is not None:
                eligibility = membership
                if membership_reason:
                    reason = membership_reason
                reused = False
                operation_kind = ""
            elif eligibility is TreeEligibility.BLOCKED:
                pass
            elif entry.observation is not ObservationState.STABLE:
                eligibility = TreeEligibility.BLOCKED
                reason = "source entry is not stable"
                reused = False
                operation_kind = ""
            elif path not in source_effective:
                eligibility = TreeEligibility.BLOCKED
                reason = "source entry is absent from effective inventory"
                reused = False
                operation_kind = ""
            elif (
                entry.kind is EntryKind.DIRECTORY
                and destination_entry is not None
                and not reused
            ):
                eligibility = TreeEligibility.BLOCKED
                reason = "destination directory is not reusable"
            elif route_blocked:
                eligibility = TreeEligibility.BLOCKED
                reason = comparison.evidence.detail or comparison_outcome
                reused = False
            elif entry.kind is EntryKind.FILE and destination_entry is not None:
                if destination_entry.kind is EntryKind.SYMLINK:
                    eligibility = TreeEligibility.BLOCKED
                    reason = "destination file is a symlink"
                elif destination_entry.kind is not EntryKind.FILE:
                    eligibility = TreeEligibility.BLOCKED
                    reason = "destination path has an incompatible type"
                elif destination_entry.observation is not ObservationState.STABLE:
                    eligibility = TreeEligibility.BLOCKED
                    reason = "destination file is not stable"
                elif (
                    entry.fingerprint is None
                    or entry.fingerprint.algorithm != "sha256"
                    or destination_entry.fingerprint is None
                    or destination_entry.fingerprint.algorithm != "sha256"
                ):
                    eligibility = TreeEligibility.BLOCKED
                    reason = "regular file has no valid sha256 fingerprint"
                else:
                    destination_device = int(destination_entry.metadata.device)
                    destination_inode = int(destination_entry.metadata.inode)
                    destination_hash = destination_entry.fingerprint.value
                    destination_size = int(destination_entry.metadata.size)
                    source_hash = entry.fingerprint.value
                    if source_hash == destination_hash:
                        eligibility = TreeEligibility.NO_OPERATION
                        operation_kind = "NO_OPERATION"
                        reason = "identical content; no operation"
                    elif comparison_outcome == ComparisonOutcome.CONTENT_DIFFERENT.value:
                        eligibility = TreeEligibility.ELIGIBLE
                        operation_kind = "REPLACE_MODIFIED"
                    else:
                        eligibility = TreeEligibility.BLOCKED
                        reason = (
                            "existing file is not a content-different update: "
                            f"{comparison_outcome}"
                        )
            elif entry.kind is EntryKind.FILE:
                if (
                    entry.fingerprint is None
                    or entry.fingerprint.algorithm != "sha256"
                ):
                    eligibility = TreeEligibility.BLOCKED
                    reason = "regular file has no valid sha256 fingerprint"
                else:
                    expected_outcome = (
                        ComparisonOutcome.ONLY_MASTER.value if forward
                        else ComparisonOutcome.ONLY_REFERENCE.value
                    )
                    if (
                        comparison is not None
                        and comparison_outcome != expected_outcome
                    ):
                        eligibility = TreeEligibility.BLOCKED
                        reason = "file is not a new source-only entry"
                    else:
                        operation_kind = (
                            "COPY_NEW" if forward else "INCORPORATE_NEW"
                        )

            elements_by_path[path] = TreeElement(
                relative_path=RelativePath(path),
                kind=entry.kind,
                role=role,
                eligibility=eligibility,
                reason=reason,
                source_kind=entry.kind.value,
                source_hash=(
                    entry.fingerprint.value
                    if entry.fingerprint is not None else ""
                ),
                source_observation=entry.observation.value,
                source_device=int(entry.metadata.device),
                source_inode=int(entry.metadata.inode),
                destination_absent=destination_entry is None,
                destination_device=destination_device,
                destination_inode=destination_inode,
                destination_hash=destination_hash,
                destination_size=destination_size,
                reused=reused,
                operation_kind=operation_kind,
                comparison_outcome=comparison_outcome,
            )

        destination_scope = sorted(
            (
                (path, entry)
                for path, entry in destination_original.items()
                if path != root.value
                and path.startswith(root.value + "/")
                and path not in source_original
            ),
            key=lambda item: item[0],
        )
        for path, entry in destination_scope:
            membership, membership_reason = self._tree_membership(
                effective, path, direction
            )
            comparison = comparison_by_path.get(path)
            comparison_outcome = (
                comparison.outcome.value if comparison else ""
            )
            eligibility = TreeEligibility.DELETABLE
            reason = ""
            operation_kind = "DELETE"
            if entry.kind is EntryKind.SYMLINK:
                role = TreeElementRole.SYMLINK
                eligibility = TreeEligibility.BLOCKED
                reason = "destination symlink cannot be deleted"
                operation_kind = ""
            elif entry.kind is EntryKind.DIRECTORY:
                continue
            elif entry.kind is not EntryKind.FILE:
                role = TreeElementRole.OTHER
                eligibility = TreeEligibility.BLOCKED
                reason = "unsupported destination entry kind"
                operation_kind = ""
            elif membership is not None:
                role = TreeElementRole.FILE
                eligibility = membership
                reason = membership_reason
                operation_kind = ""
            elif entry.observation is not ObservationState.STABLE:
                role = TreeElementRole.FILE
                eligibility = TreeEligibility.BLOCKED
                reason = "destination file is not stable"
                operation_kind = ""
            elif (
                entry.fingerprint is None
                or entry.fingerprint.algorithm != "sha256"
            ):
                role = TreeElementRole.FILE
                eligibility = TreeEligibility.BLOCKED
                reason = "destination file has no valid sha256 fingerprint"
                operation_kind = ""
            else:
                role = TreeElementRole.FILE
                expected_outcome = (
                    ComparisonOutcome.ONLY_REFERENCE.value if forward
                    else ComparisonOutcome.ONLY_MASTER.value
                )
                if (
                    comparison is not None
                    and comparison_outcome != expected_outcome
                ):
                    eligibility = TreeEligibility.BLOCKED
                    reason = "destination-only file has contradictory comparison"
                    operation_kind = ""
            elements_by_path[path] = TreeElement(
                relative_path=RelativePath(path),
                kind=entry.kind,
                role=role,
                eligibility=eligibility,
                reason=reason,
                source_kind="",
                source_hash="",
                source_observation="",
                source_device=0,
                source_inode=0,
                destination_absent=False,
                destination_device=int(entry.metadata.device),
                destination_inode=int(entry.metadata.inode),
                destination_hash=(
                    entry.fingerprint.value
                    if entry.fingerprint is not None else ""
                ),
                destination_size=int(entry.metadata.size),
                reused=False,
                operation_kind=operation_kind,
                comparison_outcome=comparison_outcome,
            )

        for path in sorted(elements_by_path, key=lambda item: item.count("/")):
            if path == root.value or "/" not in path:
                continue
            parent_path = path.rsplit("/", 1)[0]
            parent = elements_by_path.get(parent_path)
            element = elements_by_path[path]
            if (
                parent is not None
                and parent.kind is EntryKind.DIRECTORY
                and parent.eligibility is TreeEligibility.BLOCKED
                and element.eligibility is TreeEligibility.ELIGIBLE
            ):
                elements_by_path[path] = replace(
                    element,
                    eligibility=TreeEligibility.BLOCKED,
                    reason=f"ancestor is blocked: {parent_path}",
                    reused=False,
                )

        # Directories become structural only when they contain an eligible
        # element; a directory with no physical descendants is an empty
        # directory and must be preserved explicitly.
        directory_paths = sorted(
            (
                path for path, entry in source_original.items()
                if path == root.value or (
                    entry.kind is EntryKind.DIRECTORY
                    and path.startswith(root.value + "/")
                )
            ),
            key=lambda path: (path.count("/"), path),
            reverse=True,
        )
        for path in directory_paths:
            element = elements_by_path.get(path)
            if element is None or element.kind is not EntryKind.DIRECTORY:
                continue
            original_children = [
                child_path for child_path in source_original
                if child_path.startswith(path + "/")
            ]
            eligible_descendants = [
                child for child_path, child in elements_by_path.items()
                if child_path.startswith(path + "/")
                and child.eligibility is TreeEligibility.ELIGIBLE
            ]
            if element.eligibility is not TreeEligibility.ELIGIBLE:
                continue
            if not original_children:
                if path == root.value:
                    role = TreeElementRole.ROOT
                else:
                    role = TreeElementRole.EMPTY_DIRECTORY
                elements_by_path[path] = replace(element, role=role)
            elif not eligible_descendants:
                if element.reused:
                    role = (
                        TreeElementRole.ROOT
                        if path == root.value
                        else TreeElementRole.STRUCTURAL_DIRECTORY
                    )
                    elements_by_path[path] = replace(element, role=role)
                else:
                    elements_by_path[path] = replace(
                        element,
                        eligibility=TreeEligibility.BLOCKED,
                        reason="directory has no eligible descendants",
                    )
            elif path == root.value:
                elements_by_path[path] = replace(
                    element, role=TreeElementRole.ROOT
                )
            else:
                elements_by_path[path] = replace(
                    element, role=TreeElementRole.STRUCTURAL_DIRECTORY
                )

        # A root with original descendants but no eligible descendants cannot
        # produce an executable tree.
        root_element = elements_by_path[root.value]
        has_original_descendants = any(
            path.startswith(root.value + "/") for path in source_original
        )
        has_eligible_descendants = any(
            item.eligibility is TreeEligibility.ELIGIBLE
            for path, item in elements_by_path.items()
            if path != root.value
        )
        if (
            has_original_descendants
            and not has_eligible_descendants
            and not root_element.reused
        ):
            root_blockers.append("tree has no eligible elements")
            elements_by_path[root.value] = replace(
                root_element,
                eligibility=TreeEligibility.BLOCKED,
                reason=(
                    root_element.reason + "; tree has no eligible elements"
                    if root_element.reason else "tree has no eligible elements"
                ),
            )

        ordered_elements = tuple(
            elements_by_path[path] for path in sorted(elements_by_path)
        )
        digest = self._tree_digest(
            workspace_id, reference_id, direction, root,
            source_capture.root_id, destination_capture.root_id,
            source_root_path, destination_root_path, analysis_id,
            effective.master_capture.capture_id,
            effective.reference_capture.capture_id,
            effective.rules_revision_id, ordered_elements,
            allow_existing_root=allow_existing_root,
        )
        tree_id = f"tree-{digest[:16]}"
        file_operations: list[PlannedOperation] = []
        file_elements: dict[str, TreeElement] = {}
        for index, element in enumerate(ordered_elements):
            if (
                element.role is not TreeElementRole.FILE
                or element.eligibility not in {
                    TreeEligibility.ELIGIBLE,
                    TreeEligibility.DELETABLE,
                }
            ):
                continue
            operation_id = OperationId(f"op-{digest[:12]}-{index}")
            operation = self._tree_file_operation(
                effective, direction, element, operation_id
            )
            file_operations.append(operation)
            file_elements[element.relative_path.value] = replace(
                element,
                operation_id=operation_id,
                operation_kind=operation.kind.value,
            )
        if file_elements:
            ordered_elements = tuple(
                file_elements.get(item.relative_path.value, item)
                for item in ordered_elements
            )
        tree = self._tree_result(
            direction=direction,
            root=root,
            effective=effective,
            analysis_id=analysis_id,
            workspace_id=workspace_id,
            reference_id=reference_id,
            source_capture=source_capture,
            destination_capture=destination_capture,
            source_root_path=source_root_path,
            destination_root_path=destination_root_path,
            elements=ordered_elements,
            file_operations=tuple(file_operations),
            digest=digest,
            allow_existing_root=allow_existing_root,
            blockers=tuple(root_blockers),
        )
        self.store.put_tree(tree)
        return tree

    def get_plan(self, plan_id: str) -> OperationPlan:
        return self.store.get(plan_id)

    def get_tree(self, tree_id: str) -> PlannedTreeOperation:
        return self.store.get_tree(tree_id)

    def invalidate_tree(self, tree_id: str, reason: str = "") -> PlannedTreeOperation:
        return self.store.invalidate_tree(tree_id, reason)

    def invalidate(self, plan_id: str, reason: str = "") -> OperationPlan:
        return self.store.invalidate(plan_id, reason)

    def invalidate_for_workspace(self, workspace_id: str, reference_id: str = "",
                                 reason: str = "") -> tuple[OperationPlan, ...]:
        return self.store.invalidate_for_workspace(
            workspace_id, reference_id=reference_id, reason=reason
        )

    @staticmethod
    def _tree_membership(
        effective: EffectiveInventory, path: str, direction: OperationDirection,
    ) -> tuple[TreeEligibility | None, str]:
        indeterminate = any(
            covers_path(rule.value, path)
            for rule in effective.indeterminate_paths
        )
        excluded = any(
            covers_path(rule.value, path)
            for rule in effective.excluded_paths
        )
        if direction is OperationDirection.MASTER_TO_REFERENCE:
            if indeterminate:
                return TreeEligibility.INDETERMINATE, "path is covered by I_R"
            if excluded:
                return TreeEligibility.EXCLUDED, "path is covered by E_R"
        else:
            if excluded:
                return TreeEligibility.EXCLUDED, "path is covered by E_R"
            if indeterminate:
                return TreeEligibility.INDETERMINATE, "path is covered by I_R"
        return None, ""

    @staticmethod
    def _tree_digest(
        workspace_id: str,
        reference_id: str,
        direction: OperationDirection,
        root: RelativePath,
        source_root_id,
        destination_root_id,
        source_root_path: str,
        destination_root_path: str,
        analysis_id: str,
        master_capture_id: str,
        reference_capture_id: str,
        rules_revision_id: str,
        elements: tuple[TreeElement, ...],
        *,
        allow_existing_root: bool = False,
    ) -> str:
        payload = {
            "workspace_id": str(workspace_id),
            "reference_id": str(reference_id),
            "direction": direction.value,
            "root_relative_path": root.value,
            "source_root_id": str(source_root_id),
            "destination_root_id": str(destination_root_id),
            "source_root_path": source_root_path,
            "destination_root_path": destination_root_path,
            "analysis_id": str(analysis_id),
            "master_capture_id": master_capture_id,
            "reference_capture_id": reference_capture_id,
            "rules_revision_id": rules_revision_id,
            "allow_existing_root": bool(allow_existing_root),
            "elements": [item.canonical() for item in elements],
        }
        encoded = json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _tree_file_operation(
        self,
        effective: EffectiveInventory,
        direction: OperationDirection,
        element: TreeElement,
        operation_id: OperationId,
    ) -> PlannedOperation:
        forward = direction is OperationDirection.MASTER_TO_REFERENCE
        source_root_id = (
            effective.master_capture.root_id
            if forward else effective.reference_capture.root_id
        )
        destination_root_id = (
            effective.reference_capture.root_id
            if forward else effective.master_capture.root_id
        )
        if element.operation_kind == OperationKind.DELETE.value:
            kind = OperationKind.DELETE
            destination_absent = False
            destination_kind = EntryKind.FILE.value
            destination_hash = element.destination_hash
            create_parent_directories = False
        elif element.operation_kind == OperationKind.REPLACE_MODIFIED.value:
            kind = OperationKind.REPLACE_MODIFIED
            destination_absent = False
            destination_kind = EntryKind.FILE.value
            destination_hash = element.destination_hash
            create_parent_directories = False
        else:
            kind = (
                OperationKind.COPY_NEW if forward
                else OperationKind.INCORPORATE_NEW
            )
            destination_absent = True
            destination_kind = ""
            destination_hash = ""
            create_parent_directories = True
        precondition = OperationPrecondition(
            source_kind=EntryKind.FILE.value,
            source_hash=element.source_hash,
            destination_absent=destination_absent,
            destination_kind=destination_kind,
            destination_hash=destination_hash,
            destination_size=element.destination_size,
            destination_device=element.destination_device,
            destination_inode=element.destination_inode,
            revision_id=effective.rules_revision_id,
            create_parent_directories=create_parent_directories,
        )
        return PlannedOperation(
            operation_id=operation_id,
            kind=kind,
            relative_path=element.relative_path,
            source_root_id=source_root_id,
            destination_root_id=destination_root_id,
            precondition=precondition,
            parent_directories=self._parent_directories(element.relative_path),
        )

    def _tree_result(
        self,
        *,
        direction: OperationDirection,
        root: RelativePath,
        effective: EffectiveInventory,
        analysis_id: str,
        workspace_id: str,
        reference_id: str,
        source_capture,
        destination_capture,
        source_root_path: str,
        destination_root_path: str,
        elements: tuple[TreeElement, ...],
        file_operations: tuple[PlannedOperation, ...],
        digest: str,
        allow_existing_root: bool = False,
        blockers: tuple[str, ...] = (),
    ) -> PlannedTreeOperation:
        return PlannedTreeOperation(
            tree_id=f"tree-{digest[:16]}",
            workspace_id=effective.workspace_id,
            reference_id=effective.reference_id,
            analysis_id=AnalysisId(analysis_id),
            direction=direction,
            root_relative_path=root,
            source_root_id=source_capture.root_id,
            destination_root_id=destination_capture.root_id,
            source_root_path=source_root_path,
            destination_root_path=destination_root_path,
            master_capture_id=effective.master_capture.capture_id,
            reference_capture_id=effective.reference_capture.capture_id,
            rules_revision_id=effective.rules_revision_id,
            elements=elements,
            file_operations=file_operations,
            manifest_digest=digest,
            allow_existing_root=allow_existing_root,
            blockers=blockers,
        )

    def _validate_context(
        self,
        effective: EffectiveInventory,
        analysis_id: str,
        workspace_id: str,
        reference_id: str,
        analysis_result: AnalysisResultView | None,
    ) -> None:
        if not analysis_id:
            raise ValidationError("analysis id is required")
        if str(effective.workspace_id) != str(workspace_id):
            raise ValidationError("analysis belongs to another workspace")
        if str(effective.reference_id) != str(reference_id):
            raise ValidationError("analysis belongs to another reference")
        if analysis_result is not None:
            if analysis_result.analysis_id != analysis_id:
                raise ValidationError("analysis result does not match analysis id")
            if str(analysis_result.workspace_id) != str(workspace_id):
                raise ValidationError("analysis result belongs to another workspace")
            if str(analysis_result.reference_id) != str(reference_id):
                raise ValidationError("analysis result belongs to another reference")
            if analysis_result.validity is not Validity.COMPLETE:
                raise Blocked("operations require a COMPLETE analysis")
            if analysis_result.freshness is not Freshness.CURRENT:
                raise Blocked("operations require a CURRENT analysis")
        if effective.validity.value != Validity.COMPLETE.value:
            raise Blocked("operations require COMPLETE effective inventories")
        if not effective.master_capture.capture_id or not effective.reference_capture.capture_id:
            raise Blocked("capture identity is unavailable")
        if not effective.rules_revision_id:
            raise Blocked("membership rules revision is unavailable")

    def _operation_for(
        self,
        effective: EffectiveInventory,
        result: ComparisonResult,
        master: InventoryEntry | None,
        reference: InventoryEntry | None,
    ) -> PlannedOperation | None:
        if result.outcome not in {
            ComparisonOutcome.ONLY_MASTER,
            ComparisonOutcome.CONTENT_DIFFERENT,
        }:
            return None
        if master is None or master.kind is not EntryKind.FILE:
            return None
        if master.observation is not ObservationState.STABLE:
            return None
        if master.fingerprint is None:
            return None
        if result.outcome is ComparisonOutcome.ONLY_MASTER:
            if reference is not None:
                return None
            kind = OperationKind.COPY_NEW
            destination_absent = True
            destination_kind = ""
            destination_hash = ""
        else:
            if reference is None or reference.kind is not EntryKind.FILE:
                return None
            if reference.observation is not ObservationState.STABLE:
                return None
            if reference.fingerprint is None:
                return None
            kind = OperationKind.REPLACE_MODIFIED
            destination_absent = False
            destination_kind = reference.kind.value
            destination_hash = reference.fingerprint.value

        precondition = OperationPrecondition(
            source_kind=master.kind.value,
            source_hash=master.fingerprint.value,
            source_link_target=master.link_target,
            destination_absent=destination_absent,
            destination_kind=destination_kind,
            destination_hash=destination_hash,
            destination_size=(
                int(reference.metadata.size)
                if reference is not None else 0
            ),
            destination_device=(
                int(reference.metadata.device)
                if reference is not None else 0
            ),
            destination_inode=(
                int(reference.metadata.inode)
                if reference is not None else 0
            ),
            revision_id=effective.rules_revision_id,
            create_parent_directories=kind is OperationKind.COPY_NEW,
        )
        return PlannedOperation(
            operation_id=OperationId(f"op-{uuid.uuid4().hex}"),
            kind=kind,
            relative_path=master.relative_path,
            source_root_id=effective.master_capture.root_id,
            destination_root_id=effective.reference_capture.root_id,
            precondition=precondition,
            parent_directories=(
                self._parent_directories(master.relative_path)
                if kind is OperationKind.COPY_NEW else ()
            ),
        )

    def _incorporation_for(
        self,
        effective: EffectiveInventory,
        result: ComparisonResult,
        master: InventoryEntry | None,
        reference: InventoryEntry | None,
    ) -> PlannedOperation | None:
        if result.outcome is not ComparisonOutcome.ONLY_REFERENCE:
            return None
        if master is not None or reference is None:
            return None
        if reference.kind is not EntryKind.FILE:
            return None
        if reference.observation is not ObservationState.STABLE:
            return None
        if reference.fingerprint is None:
            return None
        if reference.fingerprint.algorithm != "sha256":
            return None
        precondition = OperationPrecondition(
            source_kind=reference.kind.value,
            source_hash=reference.fingerprint.value,
            source_link_target=reference.link_target,
            destination_absent=True,
            destination_kind="",
            destination_hash="",
            revision_id=effective.rules_revision_id,
            create_parent_directories=True,
        )
        return PlannedOperation(
            operation_id=OperationId(f"op-{uuid.uuid4().hex}"),
            kind=OperationKind.INCORPORATE_NEW,
            relative_path=reference.relative_path,
            source_root_id=effective.reference_capture.root_id,
            destination_root_id=effective.master_capture.root_id,
            precondition=precondition,
            parent_directories=self._parent_directories(reference.relative_path),
        )

    @staticmethod
    def _parent_directories(path: RelativePath) -> tuple[str, ...]:
        parts = tuple(
            part for part in path.value.split("/") if part not in ("", ".")
        )
        return tuple("/".join(parts[:index]) for index in range(1, len(parts)))

    def _now(self) -> str:
        if self.clock is not None and hasattr(self.clock, "now_iso"):
            return str(self.clock.now_iso())
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

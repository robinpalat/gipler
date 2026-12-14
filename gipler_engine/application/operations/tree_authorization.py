"""Explicit authorization for one stored tree manifest."""
from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timezone

from ...contracts.errors import Blocked, NotFound, StaleRevision
from ...domain.operations.plan import PlanState
from ...domain.operations.tree import (
    PlannedTreeOperation,
    TreeAuthorization,
    resolve_tree_selection,
)
from .planning import OperationPlanStore


class TreeOperationAuthorizationService:
    """Authorize exactly the eligible elements of one current tree manifest."""

    def __init__(self, store: OperationPlanStore | None = None,
                 clock: object | None = None) -> None:
        self.store = store or OperationPlanStore()
        self.clock = clock

    def get_tree(self, tree_id: str) -> PlannedTreeOperation:
        return self.store.get_tree(tree_id)

    def invalidate(self, tree_id: str) -> PlannedTreeOperation:
        tree = self.store.get_tree(tree_id)
        if tree.authorization is None:
            return tree
        invalidated = replace(
            tree,
            authorization=None,
            state=(
                PlanState.STALE
                if tree.state is PlanState.STALE else PlanState.DRAFT
            ),
        )
        self.store.replace_tree(invalidated)
        return invalidated

    def authorize(
        self,
        tree_id: str,
        expected_digest: str = "",
        expected_revision: str = "",
        selected_paths: tuple[str, ...] | None = None,
    ) -> TreeAuthorization:
        tree = self.store.get_tree(tree_id)
        if tree.state is PlanState.STALE:
            raise StaleRevision("tree plan is stale")
        if expected_digest and expected_digest != tree.manifest_digest:
            raise StaleRevision("tree manifest digest changed")
        if expected_revision and expected_revision not in {
            tree.manifest_digest,
            str(tree.analysis_id),
            tree.rules_revision_id,
            tree.master_capture_id,
            tree.reference_capture_id,
        }:
            raise StaleRevision("tree plan revision changed")
        if not tree.executable or tree.blockers:
            raise Blocked("tree plan is not executable")
        selection = resolve_tree_selection(tree, selected_paths)
        if selection.errors:
            raise Blocked("; ".join(selection.errors))
        if tree.authorization is not None:
            if tree.authorization.manifest_digest != tree.manifest_digest:
                raise StaleRevision("tree authorization does not match manifest")
            if (
                tree.authorization.selected_element_paths
                == selection.selected_element_paths
            ):
                return tree.authorization

        authorization = TreeAuthorization(
            authorization_id=f"tree-authorization-{uuid.uuid4().hex}",
            tree_id=tree.tree_id,
            manifest_digest=tree.manifest_digest,
            workspace_id=tree.workspace_id,
            reference_id=tree.reference_id,
            analysis_id=tree.analysis_id,
            direction=tree.direction,
            root_relative_path=tree.root_relative_path,
            source_root_id=tree.source_root_id,
            destination_root_id=tree.destination_root_id,
            source_root_path=tree.source_root_path,
            destination_root_path=tree.destination_root_path,
            master_capture_id=tree.master_capture_id,
            reference_capture_id=tree.reference_capture_id,
            rules_revision_id=tree.rules_revision_id,
            authorized_element_paths=selection.authorized_element_paths,
            authorized_file_operation_ids=(
                selection.authorized_file_operation_ids
            ),
            authorized_structural_directories=(
                selection.authorized_structural_directories
            ),
            authorized_empty_directories=(
                selection.authorized_empty_directories
            ),
            selected_element_paths=selection.selected_element_paths,
            created_at=self._now(),
        )
        self.store.replace_tree(tree.with_authorization(authorization))
        return authorization

    def validate(
        self,
        authorization: TreeAuthorization,
        *,
        tree_id: str = "",
        expected_digest: str = "",
    ) -> bool:
        """Return whether this authorization still belongs to the stored plan."""
        try:
            tree = self.store.get_tree(authorization.tree_id)
        except NotFound:
            return False
        if tree.state is PlanState.STALE:
            return False
        if tree_id and tree.tree_id != tree_id:
            return False
        if expected_digest and expected_digest != tree.manifest_digest:
            return False
        if tree.authorization is None:
            return False
        if tree.authorization.authorization_id != authorization.authorization_id:
            return False
        if tree.authorization.manifest_digest != tree.manifest_digest:
            return False
        return True

    def _now(self) -> str:
        if self.clock is not None and hasattr(self.clock, "now_iso"):
            return str(self.clock.now_iso())
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

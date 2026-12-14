"""Widget-independent adapter over the public engine Workspace contracts."""
from __future__ import annotations

from gipler_engine.contracts.commands import (
    AddReference,
    CreateWorkspace,
    DeleteWorkspace,
    OpenWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    RemoveReference,
    RestoreReference,
    RetireReference,
    UpdateMembershipRules,
    UpdateReference,
    UpdateReferenceScope,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import Conflict, NotFound
from gipler_engine.contracts.read_models import (
    WorkspaceConfigView,
    WorkspaceDeletionResult,
    WorkspaceSummary,
)


class WorkspaceContextAdapter:
    """GUI-facing Workspace lifecycle boundary.

    This class deliberately depends only on public EngineFacade methods. It has
    no Qt imports, no repository access and no knowledge of legacy profiles.
    """

    def __init__(self, facade, workspace_id: str = "") -> None:
        self.facade = facade
        self.workspace_id = workspace_id
        self._view: WorkspaceConfigView | None = None

    @property
    def view(self) -> WorkspaceConfigView | None:
        return self._view

    def open(self, workspace_id: str) -> WorkspaceConfigView:
        view = self.facade.open_workspace(OpenWorkspace(workspace_id))
        self.workspace_id = view.workspace_id
        self._view = view
        return view

    def refresh(self) -> WorkspaceConfigView:
        if not self.workspace_id:
            raise Conflict("no active workspace is bound to the adapter")
        return self.open(self.workspace_id)

    def list_workspaces(self) -> tuple[WorkspaceSummary, ...]:
        return self.facade.list_workspaces()

    def create_workspace(
        self,
        command: CreateWorkspace,
        additional_references: tuple[ReferenceDraft, ...] = (),
    ) -> WorkspaceConfigView:
        view = self.facade.create_workspace(command)
        for reference in additional_references:
            view = self.facade.add_reference(AddReference(
                view.workspace_id,
                view.revision_id,
                reference,
            ))
        self.workspace_id = view.workspace_id
        self._view = view
        return view

    def has_reference(self, reference_id: str) -> bool:
        view = self._view or self.refresh()
        return any(
            item.reference_id == reference_id for item in view.references
        )

    def _require_reference(self, reference_id: str) -> WorkspaceConfigView:
        view = self._view or self.refresh()
        if not any(item.reference_id == reference_id for item in view.references):
            raise NotFound(f"reference not found in active workspace: {reference_id}")
        return view

    def add_reference(self, reference: ReferenceDraft) -> WorkspaceConfigView:
        view = self._view or self.refresh()
        updated = self.facade.add_reference(AddReference(
            view.workspace_id,
            view.revision_id,
            reference,
        ))
        self._view = updated
        return updated

    def update_reference(
        self,
        reference_id: str,
        changes: ReferenceChanges,
    ) -> WorkspaceConfigView:
        view = self._require_reference(reference_id)
        updated = self.facade.update_reference(UpdateReference(
            view.workspace_id,
            reference_id,
            view.revision_id,
            changes,
        ))
        self._view = updated
        return updated

    def remove_reference(self, reference_id: str) -> WorkspaceConfigView:
        view = self._require_reference(reference_id)
        updated = self.facade.remove_reference(RemoveReference(
            view.workspace_id,
            reference_id,
            view.revision_id,
        ))
        self._view = updated
        return updated

    def retire_reference(self, reference_id: str) -> WorkspaceConfigView:
        view = self._require_reference(reference_id)
        updated = self.facade.retire_reference(RetireReference(
            view.workspace_id,
            reference_id,
            view.revision_id,
        ))
        self._view = updated
        return updated

    def restore_reference(self, reference_id: str) -> WorkspaceConfigView:
        view = self._require_reference(reference_id)
        updated = self.facade.restore_reference(RestoreReference(
            view.workspace_id,
            reference_id,
            view.revision_id,
        ))
        self._view = updated
        return updated

    def membership_rules(
        self, reference_id: str
    ) -> tuple[tuple[str, str], ...]:
        view = self._require_reference(reference_id)
        return tuple(
            (rule.domain, rule.relative_path)
            for rule in view.rules
            if rule.reference_id == reference_id
        )

    def replace_membership_rules(
        self,
        reference_id: str,
        rules: tuple[tuple[str, str], ...],
    ) -> WorkspaceConfigView:
        view = self._require_reference(reference_id)
        updated = self.facade.update_membership_rules(UpdateMembershipRules(
            view.workspace_id,
            reference_id,
            view.revision_id,
            tuple(rules),
        ))
        self._view = updated
        return updated

    def update_reference_scope(
        self,
        reference_id: str,
        initial_scope,
        reference_rules: tuple[tuple[str, str], ...] | None = None,
        reference_exclusion_paths: tuple[str, ...] | None = None,
    ) -> WorkspaceConfigView:
        view = self._require_reference(reference_id)
        updated = self.facade.update_reference_scope(UpdateReferenceScope(
            view.workspace_id,
            reference_id,
            view.revision_id,
            initial_scope,
            reference_rules,
            reference_exclusion_paths,
        ))
        self._view = updated
        return updated

    def add_membership_rule(
        self, reference_id: str, domain: str, relative_path: str
    ) -> WorkspaceConfigView:
        rules = list(self.membership_rules(reference_id))
        candidate = (domain, relative_path)
        if candidate not in rules:
            rules.append(candidate)
        return self.replace_membership_rules(
            reference_id, tuple(rules)
        )

    def remove_membership_rule(
        self, reference_id: str, domain: str, relative_path: str
    ) -> WorkspaceConfigView:
        rules = tuple(
            rule for rule in self.membership_rules(reference_id)
            if rule != (domain, relative_path)
        )
        return self.replace_membership_rules(reference_id, rules)

    def update_workspace(
        self,
        *,
        name: str | None = None,
        master_root: str | None = None,
    ) -> WorkspaceConfigView:
        view = self._view or self.refresh()
        updated = self.facade.update_workspace(UpdateWorkspace(
            view.workspace_id,
            view.revision_id,
            name=name,
            master_root=master_root,
        ))
        self.workspace_id = updated.workspace_id
        self._view = updated
        return updated

    def delete_workspace(
        self,
        workspace_id: str,
        expected_revision: str | None = None,
    ) -> WorkspaceDeletionResult:
        if workspace_id == self.workspace_id:
            raise Conflict("the active workspace cannot be deleted")
        revision = expected_revision
        if revision is None:
            revision = self.facade.open_workspace(
                OpenWorkspace(workspace_id)
            ).revision_id
        return self.facade.delete_workspace(DeleteWorkspace(
            workspace_id,
            revision,
        ))

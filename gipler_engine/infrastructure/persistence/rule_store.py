"""Specialized membership-rule view over the canonical workspace document."""
from __future__ import annotations

from ...contracts.dto import MembershipRuleDTO, RuleSetDTO, WorkspaceConfigDTO
from ...contracts.errors import NotFound, ValidationError
from ...contracts.results import RevisionResult


class FileMembershipRuleRepository:
    """Rules are not a separate store: they live in the canonical workspace JSON."""

    def __init__(self, workspace_store: object, workspace_id: str = "") -> None:
        self.workspace_store = workspace_store
        self.workspace_id = workspace_id

    def list(self, reference_id: str) -> RuleSetDTO:
        if not reference_id:
            raise ValidationError("reference id is required")
        config = self._load()
        if reference_id not in {item.reference_id for item in config.references}:
            raise NotFound(f"reference not found in workspace: {reference_id}")
        rules = tuple(rule for rule in config.rules if rule.reference_id == reference_id)
        return RuleSetDTO(reference_id, rules, config.revision_id)

    def replace(self, reference_id: str, rules: tuple[MembershipRuleDTO, ...],
                expected_revision: str | None = None) -> RevisionResult:
        if not reference_id:
            raise ValidationError("reference id is required")
        config = self._load()
        if reference_id not in {item.reference_id for item in config.references}:
            raise NotFound(f"reference not found: {reference_id}")
        if any(rule.reference_id != reference_id for rule in rules):
            raise ValidationError("all rules must belong to the same reference")
        remaining = tuple(rule for rule in config.rules if rule.reference_id != reference_id)
        updated = WorkspaceConfigDTO(
            schema_version=config.schema_version,
            workspace_id=config.workspace_id,
            name=config.name,
            master_root=config.master_root,
            references=config.references,
            rules=(*remaining, *rules),
            revision_id=config.revision_id,
            normalization=config.normalization,
        )
        return self.workspace_store.save(updated, expected_revision)

    def _load(self) -> WorkspaceConfigDTO:
        if not self.workspace_id:
            raise ValidationError("workspace id is required for the rule repository")
        return self.workspace_store.load(self.workspace_id)

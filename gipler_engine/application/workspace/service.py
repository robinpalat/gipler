"""Workspace and reference use cases over the canonical configuration port."""
from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from dataclasses import replace

from ...contracts.commands import (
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
from ...contracts.dto import (
    InitialScopeDTO,
    MembershipRuleDTO,
    ReferenceConfigDTO,
    WorkspaceConfigDTO,
)
from ...contracts.errors import (
    ConfigurationCorrupted,
    NotFound,
    ValidationError,
)
from ...contracts.ports.persistence import WorkspaceRepository
from ...contracts.read_models import (
    MembershipRuleView,
    ReferenceScopeView,
    ReferenceSummary,
    WorkspaceConfigView,
    WorkspaceDeletionResult,
    WorkspaceSummary,
)
from ...domain.membership.evaluator import covers_path
from ...domain.membership.rules import MembershipDomain, MembershipRule
from ...domain.shared.availability import RootAvailability
from ...domain.shared.errors import InvalidMembershipRule, InvalidWorkspace
from ...domain.shared.ids import ReferenceId, RootId, WorkspaceId
from ...domain.shared.paths import RelativePath
from ...domain.workspace.entities import (
    MasterRoot,
    Reference,
    ReferenceScope,
    Workspace,
)
from ...domain.workspace.values import (
    ReferenceCapability,
    ReferenceStatus,
    ScopeInitializationState,
    SyncDestination,
)
from ..coordination import WorkspaceOperationLeases
from ..sync_operations import SynchronousOperationRegistry


class WorkspaceService:
    """Use cases for workspace, references and canonical membership rules."""

    def __init__(
        self,
        repository: WorkspaceRepository,
        leases: WorkspaceOperationLeases | None = None,
        sync_operations: SynchronousOperationRegistry | None = None,
    ) -> None:
        self.repository = repository
        self.leases = leases
        self.sync_operations = sync_operations

    @contextmanager
    def _sync_operation(self):
        if self.sync_operations is None:
            yield
            return
        handle = self.sync_operations.begin_operation("workspace mutation")
        try:
            yield
        finally:
            self.sync_operations.end_operation(handle)

    @contextmanager
    def _mutation(self, workspace_id: str):
        if self.leases is None:
            yield
            return
        lease = self.leases.acquire_workspace_exclusive(str(workspace_id))
        try:
            yield
        finally:
            lease.release()

    # -- creation/open -------------------------------------------------
    def create_workspace(self, command: CreateWorkspace) -> WorkspaceConfigView:
        with self._sync_operation():
            return self._create_workspace(command)

    def _create_workspace(self, command: CreateWorkspace) -> WorkspaceConfigView:
        reference = self._reference_from_draft(command.initial_reference)
        workspace_id = (
            uuid.uuid4().hex
            if command.workspace_id is None
            else command.workspace_id
        )
        workspace = Workspace(
            WorkspaceId(workspace_id),
            self._required(command.name, "workspace name"),
            MasterRoot(RootId("master"), self._required_path(command.master_root, "master root")),
            (reference,),
        )
        config = self._config_from_workspace(workspace, ())
        return self._save(config, None)

    def list_workspaces(self) -> tuple[WorkspaceSummary, ...]:
        summaries: list[WorkspaceSummary] = []
        for workspace_id in self.repository.list_ids():
            try:
                view = self.open_workspace(OpenWorkspace(workspace_id))
            except NotFound:
                continue
            except (ConfigurationCorrupted, OSError, ValidationError) as exc:
                summaries.append(WorkspaceSummary(
                    workspace_id=workspace_id,
                    name="",
                    master_root="",
                    reference_count=0,
                    availability="UNAVAILABLE",
                    revision_id="",
                    error=str(exc),
                ))
                continue
            summaries.append(WorkspaceSummary(
                workspace_id=view.workspace_id,
                name=view.name,
                master_root=view.master_root,
                reference_count=len(view.references),
                availability="AVAILABLE",
                revision_id=view.revision_id,
            ))
        summaries.sort(key=lambda item: (
            item.availability != "AVAILABLE",
            item.name.strip().casefold(),
            item.workspace_id,
        ))
        return tuple(summaries)

    def delete_workspace(self, command: DeleteWorkspace) -> WorkspaceDeletionResult:
        with self._sync_operation():
            workspace_id = self._required(command.workspace_id, "workspace id")
            revision = self._required(command.expected_revision, "workspace revision")
            with self._mutation(workspace_id):
                self.repository.delete(workspace_id, revision)
                return WorkspaceDeletionResult(workspace_id, deleted=True)

    def open_workspace(self, command: OpenWorkspace) -> WorkspaceConfigView:
        config = self.repository.load(self._required(command.workspace_id, "workspace id"))
        self._workspace_from_config(config)
        return self._view(config, config.revision_id)

    # -- workspace -----------------------------------------------------
    def update_workspace(self, command: UpdateWorkspace) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            config = self._load(command.workspace_id)
            workspace = self._workspace_from_config(config)
            if command.name is not None:
                workspace = replace(workspace, name=self._required(command.name, "workspace name"))
            if command.master_root is not None:
                workspace = replace(
                    workspace,
                    master=replace(
                        workspace.master,
                        path=self._required_path(command.master_root, "master root"),
                    ),
                )
            return self._save(self._config_from_workspace(workspace, config.rules), command.expected_revision)

    # -- references ----------------------------------------------------
    def add_reference(self, command: AddReference) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            config = self._load(command.workspace_id)
            workspace = self._workspace_from_config(config)
            reference = self._reference_from_draft(command.reference)
            if workspace.reference(reference.reference_id) is not None:
                raise ValidationError(f"reference already exists: {reference.reference_id}")
            workspace = replace(workspace, references=(*workspace.references, reference))
            return self._save(self._config_from_workspace(workspace, config.rules), command.expected_revision)

    def update_reference(self, command: UpdateReference) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            config = self._load(command.workspace_id)
            workspace = self._workspace_from_config(config)
            reference = self._require_reference(workspace, command.reference_id)
            reference = self._apply_changes(reference, command.changes)
            workspace = replace(
                workspace,
                references=tuple(
                    reference if item.reference_id == reference.reference_id else item
                    for item in workspace.references
                ),
            )
            return self._save(self._config_from_workspace(workspace, config.rules), command.expected_revision)

    def remove_reference(self, command: RemoveReference) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            config = self._load(command.workspace_id)
            workspace = self._workspace_from_config(config)
            self._require_reference(workspace, command.reference_id)
            references = tuple(
                item for item in workspace.references
                if item.reference_id != command.reference_id
            )
            if not references:
                raise ValidationError("workspace must contain at least one reference")
            workspace = replace(workspace, references=references)
            rules = tuple(
                rule for rule in config.rules if rule.reference_id != command.reference_id
            )
            return self._save(self._config_from_workspace(workspace, rules), command.expected_revision)

    def retire_reference(self, command: RetireReference) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            return self._set_reference_status(
                command.workspace_id, command.reference_id, command.expected_revision,
                ReferenceStatus.RETIRED,
            )

    def restore_reference(self, command: RestoreReference) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            return self._set_reference_status(
                command.workspace_id, command.reference_id, command.expected_revision,
                ReferenceStatus.ACTIVE,
            )

    def update_membership_rules(self, command: UpdateMembershipRules) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            config = self._load(command.workspace_id)
            workspace = self._workspace_from_config(config)
            self._require_reference(workspace, command.reference_id)
            rules = self._rules_from_pairs(command.reference_id, command.rules)
            remaining = tuple(
                rule for rule in config.rules if rule.reference_id != command.reference_id
            )
            return self._save(
                self._config_from_workspace(workspace, (*remaining, *rules)),
                command.expected_revision,
            )

    def apply_membership_decisions(
        self,
        workspace_id: str,
        reference_id: str,
        decisions: tuple[tuple[str, str], ...],
        expected_revision: str = "",
    ) -> WorkspaceConfigView:
        """Añade sólo las decisiones indicadas, conservando el resto de reglas.

        Lee las reglas vigentes y guarda con la revisión esperada: si el
        workspace cambió desde que se planificó, la escritura falla con
        StaleRevision en lugar de sobrescribir cambios concurrentes.
        """
        config = self._load(workspace_id)
        current = tuple(
            (str(rule.domain), str(rule.relative_path))
            for rule in config.rules
            if str(rule.reference_id) == str(reference_id)
        )
        updated = list(current)
        for domain, relative_path in decisions:
            pair = (str(domain), str(relative_path))
            if pair not in updated:
                updated.append(pair)
        if tuple(updated) == current:
            return self.open_workspace(OpenWorkspace(workspace_id))
        return self.update_membership_rules(UpdateMembershipRules(
            workspace_id,
            reference_id,
            expected_revision or config.revision_id,
            tuple(updated),
        ))

    def update_reference_scope(self, command: UpdateReferenceScope) -> WorkspaceConfigView:
        with self._sync_operation(), self._mutation(command.workspace_id):
            config = self._load(command.workspace_id)
            workspace = self._workspace_from_config(config)
            reference = self._require_reference(workspace, command.reference_id)
            scope = self._scope_from_dto(command.initial_scope)
            updated_reference = replace(reference, initial_scope=scope)
            workspace = replace(
                workspace,
                references=tuple(
                    updated_reference
                    if item.reference_id == reference.reference_id else item
                    for item in workspace.references
                ),
            )
            rules = config.rules
            reference_rules = tuple(
                rule for rule in config.rules
                if rule.reference_id == command.reference_id
            )
            if command.reference_rules is not None:
                reference_rules = self._rules_from_pairs(
                    command.reference_id, command.reference_rules
                )
            elif command.reference_exclusion_paths is not None:
                additions: list[MembershipRuleDTO] = []
                for raw_path in command.reference_exclusion_paths:
                    try:
                        normalized = RelativePath(raw_path).value
                    except (ValueError, InvalidMembershipRule) as exc:
                        raise ValidationError(str(exc)) from exc
                    if any(
                        item.domain == MembershipDomain.REFERENCE.value
                        and covers_path(item.relative_path, normalized)
                        for item in reference_rules
                    ):
                        continue
                    additions.append(MembershipRuleDTO(
                        command.reference_id,
                        MembershipDomain.REFERENCE.value,
                        normalized,
                    ))
                reference_rules = (*reference_rules, *additions)
            if (
                command.reference_rules is not None
                or command.reference_exclusion_paths is not None
            ):
                remaining = tuple(
                    rule for rule in config.rules
                    if rule.reference_id != command.reference_id
                )
                rules = (*remaining, *reference_rules)
            return self._save(
                self._config_from_workspace(workspace, rules),
                command.expected_revision,
            )

    # -- internals -----------------------------------------------------
    def _set_reference_status(
        self, workspace_id: str, reference_id: str, expected_revision: str,
        status: ReferenceStatus,
    ) -> WorkspaceConfigView:
        config = self._load(workspace_id)
        workspace = self._workspace_from_config(config)
        reference = self._require_reference(workspace, reference_id)
        reference = replace(reference, status=status)
        workspace = replace(
            workspace,
            references=tuple(
                reference if item.reference_id == reference.reference_id else item
                for item in workspace.references
            ),
        )
        return self._save(self._config_from_workspace(workspace, config.rules), expected_revision)

    def _load(self, workspace_id: str) -> WorkspaceConfigDTO:
        return self.repository.load(self._required(workspace_id, "workspace id"))

    def _save(self, config: WorkspaceConfigDTO, expected_revision: str | None) -> WorkspaceConfigView:
        result = self.repository.save(config, expected_revision)
        return self._view(config, result.revision_id)

    def _workspace_from_config(self, config: WorkspaceConfigDTO) -> Workspace:
        try:
            workspace = Workspace(
                WorkspaceId(config.workspace_id),
                self._required(config.name, "workspace name"),
                MasterRoot(RootId("master"), self._required_path(config.master_root, "master root")),
                tuple(self._reference_from_config(item) for item in config.references),
            )
            seen_rules: set[tuple[str, str, str]] = set()
            for rule in config.rules:
                if workspace.reference(ReferenceId(rule.reference_id)) is None:
                    raise ValidationError(f"rule references unknown reference: {rule.reference_id}")
                parsed = self._rule_from_dto(rule)
                key = (parsed.reference_id, parsed.domain.value, parsed.relative_path.value)
                if key in seen_rules:
                    raise ValidationError(f"duplicate membership rule: {parsed.relative_path.value}")
                seen_rules.add(key)
            return workspace
        except (InvalidWorkspace, ValueError, InvalidMembershipRule) as exc:
            raise ValidationError(str(exc)) from exc

    def _config_from_workspace(
        self, workspace: Workspace, rules: tuple[MembershipRuleDTO, ...] | tuple[MembershipRule, ...],
    ) -> WorkspaceConfigDTO:
        rule_dtos: list[MembershipRuleDTO] = []
        for rule in rules:
            if isinstance(rule, MembershipRule):
                rule_dtos.append(MembershipRuleDTO(
                    rule.reference_id, rule.domain.value, rule.relative_path.value,
                ))
            else:
                try:
                    domain = MembershipDomain(rule.domain).value
                    relative = RelativePath(rule.relative_path).value
                except (ValueError, InvalidMembershipRule) as exc:
                    raise ValidationError(str(exc)) from exc
                rule_dtos.append(MembershipRuleDTO(rule.reference_id, domain, relative))
        return WorkspaceConfigDTO(
            schema_version=1,
            workspace_id=workspace.workspace_id,
            name=workspace.name,
            master_root=workspace.master.path,
            references=tuple(self._reference_to_dto(item) for item in workspace.references),
            rules=tuple(rule_dtos),
            revision_id="",
        )

    def _reference_from_draft(self, draft: ReferenceDraft) -> Reference:
        try:
            capabilities = tuple(ReferenceCapability(value) for value in draft.capabilities)
            reference_id = ReferenceId(draft.reference_id or f"ref-{uuid.uuid4().hex[:12]}")
            return Reference(
                reference_id,
                self._required(draft.name, "reference name"),
                self._required_path(draft.analysis_root, "reference analysis root"),
                SyncDestination(self._required_path(draft.sync_destination, "sync destination"))
                if draft.sync_destination else None,
                capabilities,
                bool(draft.enabled),
                ReferenceStatus.ACTIVE,
                self._required(draft.normalization or "nfc", "normalization"),
                RootAvailability.AVAILABLE,
                self._scope_from_dto(draft.initial_scope) if draft.initial_scope else None,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def _reference_from_config(self, item: ReferenceConfigDTO) -> Reference:
        try:
            return Reference(
                ReferenceId(self._required(item.reference_id, "reference id")),
                self._required(item.name, "reference name"),
                self._required_path(item.analysis_root, "reference analysis root"),
                SyncDestination(self._required_path(item.sync_destination, "sync destination"))
                if item.sync_destination else None,
                tuple(ReferenceCapability(value) for value in item.capabilities),
                bool(item.enabled),
                ReferenceStatus(item.status),
                self._required(item.normalization or "nfc", "normalization"),
                RootAvailability(item.availability),
                self._scope_from_dto(item.initial_scope) if item.initial_scope else None,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

    def _reference_to_dto(self, reference: Reference) -> ReferenceConfigDTO:
        return ReferenceConfigDTO(
            reference_id=reference.reference_id,
            name=reference.name,
            analysis_root=reference.analysis_root,
            sync_destination=reference.sync_destination.path if reference.sync_destination else "",
            enabled=reference.enabled,
            capabilities=tuple(item.value for item in reference.capabilities),
            status=reference.status.value,
            normalization=reference.normalization,
            availability=reference.availability.value,
            initial_scope=(
                self._scope_to_dto(reference.initial_scope)
                if reference.initial_scope is not None else None
            ),
        )

    def _apply_changes(self, reference: Reference, changes: ReferenceChanges) -> Reference:
        updates = {}
        if changes.name is not None:
            updates["name"] = self._required(changes.name, "reference name")
        if changes.analysis_root is not None:
            updates["analysis_root"] = self._required_path(
                changes.analysis_root, "reference analysis root"
            )
        if changes.sync_destination is not None:
            try:
                updates["sync_destination"] = (
                    SyncDestination(self._required_path(
                        changes.sync_destination, "sync destination"
                    )) if changes.sync_destination else None
                )
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
        if changes.enabled is not None:
            updates["enabled"] = bool(changes.enabled)
        if changes.capabilities is not None:
            try:
                updates["capabilities"] = tuple(
                    ReferenceCapability(value) for value in changes.capabilities
                )
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
        if changes.normalization is not None:
            updates["normalization"] = self._required(changes.normalization, "normalization")
        if changes.initial_scope is not None:
            updates["initial_scope"] = self._scope_from_dto(changes.initial_scope)
        return replace(reference, **updates)

    def _rules_from_pairs(
        self, reference_id: str, rules: tuple[tuple[str, str], ...],
    ) -> tuple[MembershipRuleDTO, ...]:
        result: list[MembershipRuleDTO] = []
        seen: set[tuple[str, str]] = set()
        for domain, path in rules:
            try:
                parsed_domain = MembershipDomain(domain)
                normalized = RelativePath(path).value
            except (ValueError, InvalidMembershipRule) as exc:
                raise ValidationError(str(exc)) from exc
            key = (parsed_domain.value, normalized)
            if key in seen:
                raise ValidationError(f"duplicate membership rule: {normalized}")
            seen.add(key)
            result.append(MembershipRuleDTO(reference_id, parsed_domain.value, normalized))
        return tuple(result)

    def _rule_from_dto(self, dto: MembershipRuleDTO) -> MembershipRule:
        try:
            return MembershipRule(
                ReferenceId(dto.reference_id),
                MembershipDomain(dto.domain),
                RelativePath(dto.relative_path),
            )
        except (ValueError, InvalidMembershipRule) as exc:
            raise ValidationError(str(exc)) from exc

    def _view(self, config: WorkspaceConfigDTO, revision_id: str) -> WorkspaceConfigView:
        return WorkspaceConfigView(
            workspace_id=config.workspace_id,
            name=config.name,
            master_root=config.master_root,
            revision_id=revision_id,
            schema_version=config.schema_version,
            references=tuple(
                ReferenceSummary(
                    reference_id=item.reference_id,
                    name=item.name,
                    analysis_root=item.analysis_root,
                    sync_destination=item.sync_destination,
                    enabled=item.enabled,
                    capabilities=item.capabilities,
                    status=item.status,
                    normalization=item.normalization,
                    availability=item.availability,
                    initial_scope=(
                        ReferenceScopeView(
                            state=item.initial_scope.state,
                            snapshot_id=item.initial_scope.snapshot_id,
                            manifest_digest=item.initial_scope.manifest_digest,
                            root_path=item.initial_scope.root_path,
                            root_device=item.initial_scope.root_device,
                            root_inode=item.initial_scope.root_inode,
                            excluded_master_paths=item.initial_scope.excluded_master_paths,
                            initialized_at=item.initial_scope.initialized_at,
                        )
                        if item.initial_scope is not None else None
                    ),
                )
                for item in config.references
            ),
            rules=tuple(
                MembershipRuleView(
                    item.reference_id,
                    MembershipDomain(item.domain).value,
                    RelativePath(item.relative_path).value,
                )
                for item in config.rules
            ),
        )

    @staticmethod
    def _scope_from_dto(dto: InitialScopeDTO) -> ReferenceScope:
        try:
            state = ScopeInitializationState(str(dto.state).upper())
            paths = tuple(sorted({
                RelativePath(path).value
                for path in dto.excluded_master_paths
            }))
        except (ValueError, InvalidMembershipRule) as exc:
            raise ValidationError(str(exc)) from exc
        return ReferenceScope(
            state=state,
            snapshot_id=dto.snapshot_id,
            manifest_digest=dto.manifest_digest,
            root_path=dto.root_path,
            root_device=int(dto.root_device),
            root_inode=int(dto.root_inode),
            excluded_master_paths=tuple(RelativePath(path) for path in paths),
            initialized_at=dto.initialized_at,
        )

    @staticmethod
    def _scope_to_dto(scope: ReferenceScope) -> InitialScopeDTO:
        return InitialScopeDTO(
            state=scope.state.value,
            snapshot_id=scope.snapshot_id,
            manifest_digest=scope.manifest_digest,
            root_path=scope.root_path,
            root_device=int(scope.root_device),
            root_inode=int(scope.root_inode),
            excluded_master_paths=tuple(
                path.value for path in scope.excluded_master_paths
            ),
            initialized_at=scope.initialized_at,
        )

    @staticmethod
    def _require_reference(workspace: Workspace, reference_id: str) -> Reference:
        reference = workspace.reference(ReferenceId(reference_id))
        if reference is None:
            raise NotFound(f"reference not found: {reference_id}")
        return reference

    @staticmethod
    def _required(value: str | None, label: str) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValidationError(f"{label} must not be empty")
        return text

    @classmethod
    def _required_path(cls, value: str | None, label: str) -> str:
        text = cls._required(value, label)
        if not os.path.isabs(text):
            raise ValidationError(f"{label} must be an absolute path")
        return text


class ReferenceService:
    """Reference-focused facade over the same canonical workspace service."""

    def __init__(self, workspace_service: WorkspaceService) -> None:
        self.workspace = workspace_service

    def add(self, command: AddReference) -> WorkspaceConfigView:
        return self.workspace.add_reference(command)

    def update(self, command: UpdateReference) -> WorkspaceConfigView:
        return self.workspace.update_reference(command)

    def remove(self, command: RemoveReference) -> WorkspaceConfigView:
        return self.workspace.remove_reference(command)

    def retire(self, command: RetireReference) -> WorkspaceConfigView:
        return self.workspace.retire_reference(command)

    def restore(self, command: RestoreReference) -> WorkspaceConfigView:
        return self.workspace.restore_reference(command)

    def update_rules(self, command: UpdateMembershipRules) -> WorkspaceConfigView:
        return self.workspace.update_membership_rules(command)

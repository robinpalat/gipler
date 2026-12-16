"""Public commands. They are immutable request DTOs."""

from __future__ import annotations

from dataclasses import dataclass

from .dto import InitialScopeDTO


@dataclass(frozen=True, slots=True)
class StartAnalysis:
    workspace_id: str
    reference_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AcceptReferenceSnapshot:
    workspace_id: str
    reference_id: str
    expected_workspace_revision: str = ""


@dataclass(frozen=True, slots=True)
class PreparePlan:
    reference_id: str
    selection: tuple[str, ...]
    revision_id: str
    workspace_id: str = ""
    analysis_id: str = ""
    direction: str = "MASTER_TO_REFERENCE"
    # Incluye decisiones de pertenencia (Indeterminar/Excluir) en el plan.
    membership_actions: bool = False


@dataclass(frozen=True, slots=True)
class SetOperationAction:
    """Cambia la acción vigente de una operación existente (misma identidad)."""

    plan_id: str
    operation_id: str
    kind: str


@dataclass(frozen=True, slots=True)
class AuthorizePlan:
    plan_id: str
    revision_id: str
    entries: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AuthorizeOperation:
    plan_id: str
    operation_id: str
    expected_revision: str = ""


@dataclass(frozen=True, slots=True)
class RejectOperation:
    plan_id: str
    operation_id: str
    reason: str = ""
    expected_revision: str = ""


@dataclass(frozen=True, slots=True)
class StartOperation:
    plan_id: str
    operation_kind: str = "EXECUTION"


@dataclass(frozen=True, slots=True)
class PrepareTreePlan:
    reference_id: str
    root_path: str
    revision_id: str
    workspace_id: str = ""
    analysis_id: str = ""
    direction: str = "MASTER_TO_REFERENCE"
    allow_existing_root: bool = False


@dataclass(frozen=True, slots=True)
class AuthorizeTreeOperation:
    tree_id: str
    manifest_digest: str = ""
    expected_revision: str = ""
    selected_paths: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class StartTreeOperation:
    tree_id: str
    manifest_digest: str = ""


@dataclass(frozen=True, slots=True)
class CancelTreeOperation:
    operation_id: str


@dataclass(frozen=True, slots=True)
class CancelTask:
    task_id: str


@dataclass(frozen=True, slots=True)
class Shutdown:
    timeout_seconds: float = 10.0


@dataclass(frozen=True, slots=True)
class ReferenceDraft:
    name: str
    analysis_root: str
    sync_destination: str = ""
    capabilities: tuple[str, ...] = ()
    enabled: bool = True
    reference_id: str | None = None
    normalization: str = "nfc"
    initial_scope: InitialScopeDTO | None = None


@dataclass(frozen=True, slots=True)
class ReferenceChanges:
    name: str | None = None
    analysis_root: str | None = None
    sync_destination: str | None = None
    enabled: bool | None = None
    capabilities: tuple[str, ...] | None = None
    normalization: str | None = None
    initial_scope: InitialScopeDTO | None = None


@dataclass(frozen=True, slots=True)
class CreateWorkspace:
    name: str
    master_root: str
    initial_reference: ReferenceDraft
    workspace_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeleteWorkspace:
    workspace_id: str
    expected_revision: str


@dataclass(frozen=True, slots=True)
class OpenWorkspace:
    workspace_id: str


@dataclass(frozen=True, slots=True)
class UpdateWorkspace:
    workspace_id: str
    expected_revision: str
    name: str | None = None
    master_root: str | None = None


@dataclass(frozen=True, slots=True)
class AddReference:
    workspace_id: str
    expected_revision: str
    reference: ReferenceDraft


@dataclass(frozen=True, slots=True)
class UpdateReference:
    workspace_id: str
    reference_id: str
    expected_revision: str
    changes: ReferenceChanges


@dataclass(frozen=True, slots=True)
class RemoveReference:
    workspace_id: str
    reference_id: str
    expected_revision: str


@dataclass(frozen=True, slots=True)
class RetireReference:
    workspace_id: str
    reference_id: str
    expected_revision: str


@dataclass(frozen=True, slots=True)
class RestoreReference:
    workspace_id: str
    reference_id: str
    expected_revision: str


@dataclass(frozen=True, slots=True)
class UpdateMembershipRules:
    workspace_id: str
    reference_id: str
    expected_revision: str
    rules: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class UpdateReferenceScope:
    workspace_id: str
    reference_id: str
    expected_revision: str
    initial_scope: InitialScopeDTO
    reference_rules: tuple[tuple[str, str], ...] | None = None
    reference_exclusion_paths: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class ExecuteRecoveryAction:
    plan: object
    action_id: str
    confirmation: str
    workspace_id: str = ""
    master_root: str = ""
    reference_root: str = ""

"""Test-only helper to prepare canonical workspaces for bootstrap tests.

This module is deliberately under ``tests``. It must not be used by production
code or against an active EngineContainer; production mutation goes through the
facade and WorkspaceService lifecycle boundaries.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.contracts.commands import (
    AddReference,
    CreateWorkspace,
    OpenWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    UpdateReference,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import NotFound
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository


@dataclass(frozen=True, slots=True)
class EngineReferenceSpec:
    reference_id: str
    name: str
    analysis_root: str
    sync_destination: str = ""
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class EngineWorkspaceSpec:
    workspace_id: str
    name: str
    master_root: str
    references: tuple[EngineReferenceSpec, ...]


def ensure_engine_workspace(config_root: str, spec: EngineWorkspaceSpec) -> str:
    """Prepare a temporary canonical workspace for bootstrap tests only."""
    if not spec.references:
        raise ValueError("engine workspace requires at least one reference")
    repository = FileWorkspaceRepository(config_root)
    service = WorkspaceService(repository)
    try:
        view = service.open_workspace(OpenWorkspace(spec.workspace_id))
    except NotFound:
        service.create_workspace(CreateWorkspace(
            spec.name,
            spec.master_root,
            _draft(spec.references[0]),
            workspace_id=spec.workspace_id,
        ))
        view = service.open_workspace(OpenWorkspace(spec.workspace_id))

    if view.name != spec.name or view.master_root != spec.master_root:
        view = service.update_workspace(UpdateWorkspace(
            view.workspace_id,
            view.revision_id,
            name=spec.name,
            master_root=spec.master_root,
        ))

    existing = {item.reference_id: item for item in view.references}
    for reference in spec.references:
        current = existing.get(reference.reference_id)
        if current is None:
            view = service.add_reference(AddReference(
                view.workspace_id,
                view.revision_id,
                _draft(reference),
            ))
            continue
        changes = {}
        if current.name != reference.name:
            changes["name"] = reference.name
        if current.analysis_root != reference.analysis_root:
            changes["analysis_root"] = reference.analysis_root
        if current.sync_destination != reference.sync_destination:
            changes["sync_destination"] = reference.sync_destination
        if current.enabled != reference.enabled:
            changes["enabled"] = reference.enabled
        if changes:
            view = service.update_reference(UpdateReference(
                view.workspace_id,
                reference.reference_id,
                view.revision_id,
                ReferenceChanges(**changes),
            ))
    return view.workspace_id



def _draft(reference: EngineReferenceSpec) -> ReferenceDraft:
    return ReferenceDraft(
        name=reference.name,
        analysis_root=reference.analysis_root,
        sync_destination=(
            reference.sync_destination
            if reference.sync_destination and os.path.isabs(reference.sync_destination)
            else ""
        ),
        capabilities=("recognizer", "destination", "sync"),
        enabled=reference.enabled,
        reference_id=reference.reference_id,
    )

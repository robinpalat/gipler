"""Focused tests for public workspace lifecycle contracts."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    DeleteWorkspace,
    OpenWorkspace,
    ReferenceDraft,
    UpdateMembershipRules,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    NotFound,
    StaleRevision,
    ValidationError,
)
from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository


def _service(root: Path) -> WorkspaceService:
    return WorkspaceService(FileWorkspaceRepository(str(root)))


def _create(service: WorkspaceService, name: str = "Workspace",
            workspace_id: str | None = None,
            master: str = "/tmp/master", reference: str = "/tmp/reference"):
    return service.create_workspace(CreateWorkspace(
        name,
        master,
        ReferenceDraft("Reference", reference),
        workspace_id=workspace_id,
    ))


def test_create_generates_workspace_id(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    created = _create(service)
    assert created.workspace_id
    assert (tmp_path / "config" / f"{created.workspace_id}.json").exists()
    assert service.open_workspace(OpenWorkspace(created.workspace_id)).workspace_id == created.workspace_id


def test_create_with_supplied_workspace_id_and_initial_reference(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    created = _create(service, workspace_id="legacy-profile-id")
    assert created.workspace_id == "legacy-profile-id"
    assert len(created.references) == 1
    assert created.references[0].reference_id


def test_create_rejects_duplicate_workspace_id(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    _create(service, name="First", workspace_id="stable-id")
    with pytest.raises(Conflict):
        _create(service, name="Second", workspace_id="stable-id")
    opened = service.open_workspace(OpenWorkspace("stable-id"))
    assert opened.name == "First"


def test_create_rejects_invalid_supplied_workspace_id(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    with pytest.raises(ValidationError):
        _create(service, workspace_id="../escape")
    assert not any((tmp_path / "config").glob("*"))


def test_list_workspaces_returns_valid_and_unavailable_entries(tmp_path: Path) -> None:
    root = tmp_path / "config"
    service = _service(root)
    _create(service, name="Beta", workspace_id="beta")
    _create(service, name="Alpha", workspace_id="alpha")
    (root / "broken.json").write_text("{not valid json", encoding="utf-8")
    (root / "ignored.tmp").write_text("ignored", encoding="utf-8")

    listed = service.list_workspaces()
    assert [item.workspace_id for item in listed] == ["alpha", "beta", "broken"]
    by_id = {item.workspace_id: item for item in listed}
    assert by_id["alpha"].name == "Alpha"
    assert by_id["alpha"].availability == "AVAILABLE"
    assert by_id["alpha"].reference_count == 1
    assert by_id["broken"].availability == "UNAVAILABLE"
    assert by_id["broken"].error
    assert by_id["broken"].reference_count == 0


def test_list_workspaces_is_order_stable_and_immutable_tuple(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    _create(service, name="Same", workspace_id="b")
    _create(service, name="same", workspace_id="a")
    listed = service.list_workspaces()
    assert isinstance(listed, tuple)
    assert [item.workspace_id for item in listed] == ["a", "b"]


def test_delete_workspace_removes_only_configuration(tmp_path: Path) -> None:
    master = tmp_path / "master"
    reference = tmp_path / "reference"
    master.mkdir()
    reference.mkdir()
    (master / "keep.txt").write_text("master", encoding="utf-8")
    (reference / "keep.txt").write_text("reference", encoding="utf-8")
    evidence = tmp_path / "evidence.sqlite"
    evidence.write_text("unrelated evidence", encoding="utf-8")
    root = tmp_path / "config"
    service = _service(root)
    created = _create(
        service, workspace_id="to-delete",
        master=str(master), reference=str(reference),
    )
    reference_id = created.references[0].reference_id
    with_rules = service.update_membership_rules(UpdateMembershipRules(
        created.workspace_id,
        reference_id,
        created.revision_id,
        (("MASTER", "vendor/lib"), ("REFERENCE", "docs")),
    ))
    deleted = service.delete_workspace(DeleteWorkspace(
        with_rules.workspace_id, with_rules.revision_id
    ))
    assert deleted.deleted is True
    with pytest.raises(NotFound):
        service.open_workspace(OpenWorkspace("to-delete"))
    assert not (root / "to-delete.json").exists()
    assert (master / "keep.txt").read_text(encoding="utf-8") == "master"
    assert (reference / "keep.txt").read_text(encoding="utf-8") == "reference"
    assert evidence.read_text(encoding="utf-8") == "unrelated evidence"


def test_delete_missing_workspace_is_explicit(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    with pytest.raises(NotFound):
        service.delete_workspace(DeleteWorkspace("missing", "rev-missing"))


def test_delete_rejects_stale_revision(tmp_path: Path) -> None:
    service = _service(tmp_path / "config")
    created = _create(service, workspace_id="concurrent")
    updated = service.update_workspace(UpdateWorkspace(
        created.workspace_id, created.revision_id, name="Changed"
    ))
    with pytest.raises(StaleRevision):
        service.delete_workspace(DeleteWorkspace(
            created.workspace_id, created.revision_id
        ))
    assert service.open_workspace(OpenWorkspace("concurrent")).name == "Changed"
    service.delete_workspace(DeleteWorkspace(updated.workspace_id, updated.revision_id))


def test_delete_corrupted_workspace_is_explicit(tmp_path: Path) -> None:
    root = tmp_path / "config"
    root.mkdir()
    (root / "broken.json").write_text("{not valid json", encoding="utf-8")
    service = _service(root)
    with pytest.raises(ConfigurationCorrupted):
        service.delete_workspace(DeleteWorkspace("broken", "rev-any"))
    assert (root / "broken.json").exists()


def test_facade_lists_and_deletes_workspaces(tmp_path: Path) -> None:
    container = build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite")
    )
    try:
        created = container.facade.create_workspace(CreateWorkspace(
            "Facade", "/tmp/master", ReferenceDraft("Ref", "/tmp/ref"),
            workspace_id="facade-id",
        ))
        assert created.workspace_id == "facade-id"
        listed = container.facade.list_workspaces()
        assert len(listed) == 1
        assert listed[0].workspace_id == "facade-id"
        deleted = container.facade.delete_workspace(DeleteWorkspace(
            created.workspace_id, created.revision_id
        ))
        assert deleted.workspace_id == "facade-id"
        assert container.facade.list_workspaces() == ()
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_repository_list_ids_ignores_unrelated_files(tmp_path: Path) -> None:
    root = tmp_path / "config"
    repository = FileWorkspaceRepository(str(root))
    service = WorkspaceService(repository)
    _create(service, workspace_id="valid")
    (root / ".workspace.lock").write_text("", encoding="utf-8")
    (root / "notes.txt").write_text("not a workspace", encoding="utf-8")
    (root / ".valid.json.tmp").write_text("temp", encoding="utf-8")
    assert repository.list_ids() == ("valid",)

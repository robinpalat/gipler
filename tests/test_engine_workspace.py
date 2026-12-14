"""Functional tests for the workspace subsystem, using temporary directories only."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AddReference,
    CreateWorkspace,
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
from gipler_engine.contracts.errors import (
    ConfigurationCorrupted,
    NotFound,
    StaleRevision,
    ValidationError,
)
from gipler_engine.contracts.dto import InitialScopeDTO, MembershipRuleDTO
from gipler_engine.infrastructure.persistence.rule_store import (
    FileMembershipRuleRepository,
)
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)


def _service(root: str) -> WorkspaceService:
    return WorkspaceService(FileWorkspaceRepository(root))


def _create(service: WorkspaceService, name: str = "Workspace") -> object:
    return service.create_workspace(
        CreateWorkspace(
            name,
            "/tmp/master",
            ReferenceDraft("Referencia", "/tmp/reference", normalization="nfd"),
        )
    )


def test_create_open_and_stable_identity() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        assert created.workspace_id
        reference_id = created.references[0].reference_id
        opened = service.open_workspace(OpenWorkspace(created.workspace_id))
        assert opened.workspace_id == created.workspace_id
        assert opened.revision_id == created.revision_id
        assert opened.references[0].reference_id == reference_id
        assert opened.name == "Workspace"
        assert opened.master_root == "/tmp/master"
        assert opened.references[0].normalization == "nfd"
        path = Path(tmp, "config", f"{created.workspace_id}.json")
        assert path.exists()


def test_root_paths_must_be_absolute() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        with pytest.raises(ValidationError):
            service.create_workspace(
                CreateWorkspace("WS", "relative/master", ReferenceDraft("Ref", "/tmp/ref"))
            )
        with pytest.raises(ValidationError):
            service.create_workspace(
                CreateWorkspace("WS", "/tmp/master", ReferenceDraft("Ref", "relative/ref"))
            )
        with pytest.raises(ValidationError):
            service.create_workspace(
                CreateWorkspace(
                    "WS", "/tmp/master",
                    ReferenceDraft("Ref", "/tmp/ref", sync_destination="relative/destination"),
                )
            )


def test_update_workspace_preserves_identity_and_generates_revision() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        updated = service.update_workspace(
            UpdateWorkspace(created.workspace_id, created.revision_id, "Renamed", "/tmp/master-2")
        )
        assert updated.workspace_id == created.workspace_id
        assert updated.references[0].reference_id == created.references[0].reference_id
        assert updated.name == "Renamed"
        assert updated.master_root == "/tmp/master-2"
        assert updated.revision_id != created.revision_id


def test_multiple_references_and_independent_rules() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        first = created.references[0]
        two = service.add_reference(
            AddReference(created.workspace_id, created.revision_id, ReferenceDraft("Otra", "/tmp/other"))
        )
        second = two.references[1]
        with_rules = service.update_membership_rules(
            UpdateMembershipRules(
                two.workspace_id,
                first.reference_id,
                two.revision_id,
                (("MASTER", "./vendor//lib"), ("REFERENCE", "docs")),
            )
        )
        assert {rule.reference_id for rule in with_rules.rules} == {first.reference_id}
        rules = {rule.relative_path for rule in with_rules.rules}
        assert rules == {"vendor/lib", "docs"}
        after = service.update_membership_rules(
            UpdateMembershipRules(
                with_rules.workspace_id,
                second.reference_id,
                with_rules.revision_id,
                (("MASTER", "latent/path"),),
            )
        )
        by_ref = {}
        for rule in after.rules:
            by_ref.setdefault(rule.reference_id, set()).add(rule.relative_path)
        assert by_ref[first.reference_id] == {"vendor/lib", "docs"}
        assert by_ref[second.reference_id] == {"latent/path"}


def test_retire_restore_and_remove_preserve_rules_until_removal() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        reference = created.references[0]
        with_second = service.add_reference(
            AddReference(created.workspace_id, created.revision_id,
                         ReferenceDraft("Otra", "/tmp/other"))
        )
        with_rules = service.update_membership_rules(
            UpdateMembershipRules(with_second.workspace_id, reference.reference_id,
                                  with_second.revision_id, (("MASTER", "vendor"),))
        )
        retired = service.retire_reference(
            RetireReference(with_rules.workspace_id, reference.reference_id,
                            with_rules.revision_id)
        )
        assert retired.references[0].status == "RETIRED"
        assert len(retired.rules) == 1
        restored = service.restore_reference(
            RestoreReference(retired.workspace_id, reference.reference_id,
                             retired.revision_id)
        )
        assert restored.references[0].status == "ACTIVE"
        assert len(restored.rules) == 1
        removed = service.remove_reference(
            RemoveReference(restored.workspace_id, reference.reference_id,
                            restored.revision_id)
        )
        assert len(removed.references) == 1
        assert removed.references[0].name == "Otra"
        assert removed.rules == ()


def test_membership_rules_reject_duplicates_and_invalid_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        reference = created.references[0]
        with pytest.raises(ValidationError):
            service.update_membership_rules(
                UpdateMembershipRules(created.workspace_id, reference.reference_id,
                                      created.revision_id,
                                      (("MASTER", "vendor/lib"), ("MASTER", "./vendor//lib")))
            )
        with pytest.raises(ValidationError):
            service.update_membership_rules(
                UpdateMembershipRules(created.workspace_id, reference.reference_id,
                                      created.revision_id, (("MASTER", "../escape"),))
            )
        with pytest.raises(ValidationError):
            service.update_membership_rules(
                UpdateMembershipRules(created.workspace_id, reference.reference_id,
                                      created.revision_id, (("MASTER", "/absolute"),))
            )


def test_removing_reference_never_deletes_filesystem_content() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        reference_root = Path(tmp, "reference-root")
        reference_root.mkdir()
        marker = reference_root / "keep.txt"
        marker.write_text("do not delete", encoding="utf-8")
        service = _service(os.path.join(tmp, "config"))
        created = service.create_workspace(
            CreateWorkspace("WS", "/tmp/master", ReferenceDraft("Ref", str(reference_root)))
        )
        first = created.references[0]
        two = service.add_reference(
            AddReference(created.workspace_id, created.revision_id,
                         ReferenceDraft("Other", "/tmp/other"))
        )
        service.remove_reference(
            RemoveReference(two.workspace_id, first.reference_id, two.revision_id)
        )
        assert marker.exists()
        assert marker.read_text(encoding="utf-8") == "do not delete"


def test_remove_last_reference_is_rejected() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        with pytest.raises(ValidationError):
            service.remove_reference(
                RemoveReference(created.workspace_id, created.references[0].reference_id,
                                created.revision_id)
            )


def test_update_reference_keeps_status_and_id() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        reference = created.references[0]
        updated = service.update_reference(
            UpdateReference(
                created.workspace_id,
                reference.reference_id,
                created.revision_id,
                ReferenceChanges(
                    name="Renamed ref", analysis_root="/tmp/ref-2",
                    sync_destination="/tmp/sync-2", enabled=False,
                    capabilities=("recognizer", "sync"), normalization="none",
                ),
            )
        )
        assert updated.references[0].reference_id == reference.reference_id
        assert updated.references[0].name == "Renamed ref"
        assert updated.references[0].analysis_root == "/tmp/ref-2"
        assert updated.references[0].sync_destination == "/tmp/sync-2"
        assert updated.references[0].enabled is False
        assert updated.references[0].normalization == "none"
        assert updated.references[0].capabilities == ("recognizer", "sync")


def test_revision_conflict_is_detected() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "config")
        service = _service(root)
        created = _create(service)
        service.update_workspace(
            UpdateWorkspace(created.workspace_id, created.revision_id, "First")
        )
        with pytest.raises(StaleRevision):
            service.update_workspace(
                UpdateWorkspace(created.workspace_id, created.revision_id, "Second")
            )


def test_concurrent_writers_cannot_overwrite_silently() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "config")
        service = _service(root)
        created = _create(service)
        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def worker(name: str) -> None:
            snapshot = service.open_workspace(OpenWorkspace(created.workspace_id))
            barrier.wait(timeout=5)
            try:
                service.update_workspace(
                    UpdateWorkspace(created.workspace_id, snapshot.revision_id, name)
                )
                outcomes.append(f"ok:{name}")
            except StaleRevision:
                outcomes.append(f"stale:{name}")

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(worker, ("A", "B")))
        assert sum(value.startswith("ok:") for value in outcomes) == 1
        assert sum(value.startswith("stale:") for value in outcomes) == 1
        final = service.open_workspace(OpenWorkspace(created.workspace_id))
        assert final.name in {"A", "B"}


def test_atomic_write_failure_preserves_previous_document() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "config")
        service = _service(root)
        created = _create(service)
        with patch("gipler_engine.infrastructure.persistence.workspace_store.os.replace", side_effect=OSError("boom")):
            with pytest.raises(OSError):
                service.update_workspace(
                    UpdateWorkspace(created.workspace_id, created.revision_id, "Should not persist")
                )
        reopened = service.open_workspace(OpenWorkspace(created.workspace_id))
        assert reopened.name == "Workspace"
        assert reopened.revision_id == created.revision_id
        leftovers = [name for name in os.listdir(root) if ".tmp" in name]
        assert leftovers == []
        recovered = service.update_workspace(
            UpdateWorkspace(created.workspace_id, created.revision_id, "Recovered")
        )
        assert recovered.name == "Recovered"
        assert recovered.revision_id != created.revision_id


def test_corrupt_configuration_is_reported_and_not_overwritten() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "config")
        os.makedirs(root)
        workspace_id = "workspace-corrupt"
        path = os.path.join(root, f"{workspace_id}.json")
        with open(path, "w", encoding="utf-8") as file:
            file.write("{not valid json")
        repository = FileWorkspaceRepository(root)
        with pytest.raises(ConfigurationCorrupted):
            repository.load(workspace_id)
        with open(path, encoding="utf-8") as file:
            assert file.read() == "{not valid json"
        structural_path = os.path.join(root, "workspace-structural.json")
        with open(structural_path, "w", encoding="utf-8") as file:
            json.dump({"schema_version": 1, "workspace_id": "workspace-structural",
                       "name": "Broken", "master_root": "/tmp/master",
                       "revision_id": "rev-1", "references": []}, file)
        with pytest.raises(ConfigurationCorrupted):
            repository.load("workspace-structural")


def test_canonical_json_contains_rules_and_revision() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "config")
        service = _service(root)
        created = _create(service)
        reference = created.references[0]
        updated = service.update_membership_rules(
            UpdateMembershipRules(created.workspace_id, reference.reference_id,
                                  created.revision_id,
                                  (("MASTER", "indeterminado.txt"), ("REFERENCE", "excluido.txt")))
        )
        path = os.path.join(root, f"{created.workspace_id}.json")
        with open(path, encoding="utf-8") as file:
            document = json.load(file)
        assert document["schema_version"] == 1
        assert document["workspace_id"] == created.workspace_id
        assert document["revision_id"] == updated.revision_id
        assert document["references"][0]["reference_id"] == reference.reference_id
        assert document["membership_rules"]["indeterminados"][0]["relative_path"] == "indeterminado.txt"
        assert document["membership_rules"]["excluidos"][0]["relative_path"] == "excluido.txt"


def test_open_missing_workspace_raises_not_found() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        with pytest.raises(NotFound):
            service.open_workspace(OpenWorkspace("missing"))


def test_rule_repository_is_a_view_over_the_canonical_document() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "config")
        repository = FileWorkspaceRepository(root)
        service = WorkspaceService(repository)
        created = _create(service)
        reference = created.references[0]
        rules = FileMembershipRuleRepository(repository, created.workspace_id)
        before = rules.list(reference.reference_id)
        assert before.rules == ()
        assert before.revision_id == created.revision_id
        result = rules.replace(
            reference.reference_id,
            (MembershipRuleDTO(reference.reference_id, "REFERENCE", "docs"),),
            before.revision_id,
        )
        reopened = service.open_workspace(OpenWorkspace(created.workspace_id))
        assert reopened.revision_id == result.revision_id
        assert [(item.reference_id, item.domain, item.relative_path)
                for item in reopened.rules] == [(reference.reference_id, "REFERENCE", "docs")]


def test_composition_root_exposes_workspace_facade() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        container = build_engine(os.path.join(tmp, "config"), os.path.join(tmp, "evidence.sqlite"))
        try:
            created = container.facade.create_workspace(
                CreateWorkspace("Facade WS", "/tmp/master", ReferenceDraft("Ref", "/tmp/ref"))
            )
            opened = container.facade.open_workspace(OpenWorkspace(created.workspace_id))
            assert opened.workspace_id == created.workspace_id
        finally:
            container.shutdown(timeout_seconds=0.1)


def test_reference_initial_scope_persists_exact_paths_and_is_not_membership() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        service = _service(os.path.join(tmp, "config"))
        created = _create(service)
        reference_id = created.references[0].reference_id
        pending = InitialScopeDTO(state="PENDING")
        created = service.update_reference_scope(UpdateReferenceScope(
            created.workspace_id,
            reference_id,
            created.revision_id,
            pending,
        ))
        assert created.references[0].initial_scope.state == "PENDING"
        completed = InitialScopeDTO(
            state="COMPLETE",
            snapshot_id="snap-1",
            manifest_digest="digest-1",
            root_path="/tmp/reference",
            root_device=10,
            root_inode=20,
            excluded_master_paths=("tests/a.txt", "tests"),
            initialized_at="now",
        )
        updated = service.update_reference_scope(UpdateReferenceScope(
            created.workspace_id,
            reference_id,
            created.revision_id,
            completed,
            (("REFERENCE", "debian"),),
        ))
        opened = service.open_workspace(OpenWorkspace(updated.workspace_id))
        scope = opened.references[0].initial_scope
        assert scope is not None
        assert scope.state == "COMPLETE"
        assert scope.excluded_master_paths == ("tests", "tests/a.txt")
        assert scope.root_device == 10
        assert scope.root_inode == 20
        assert ("REFERENCE", "debian") in {
            (rule.domain, rule.relative_path) for rule in opened.rules
        }
        # Scope paths are configuration metadata, never I_R rules.
        assert ("MASTER", "tests") not in {
            (rule.domain, rule.relative_path) for rule in opened.rules
        }
        # Reopening after a new service instance preserves the scope.
        reopened = _service(os.path.join(tmp, "config")).open_workspace(
            OpenWorkspace(updated.workspace_id)
        )
        assert reopened.references[0].initial_scope.excluded_master_paths == (
            "tests", "tests/a.txt",
        )

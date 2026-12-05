"""Workspace context adapter and GiplerWindow lifecycle integration tests."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication

from gipler.gui.main_window import _build_engine_container
from gipler.gui.workspace_context import WorkspaceContextAdapter
from gipler.profile import Source, make_profile
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    OpenWorkspace,
    ReferenceDraft,
    UpdateWorkspace,
)
from gipler_engine.contracts.errors import Conflict, StaleRevision
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _window(tmp_path: Path):
    with patch(
        "gipler.profile.profiles_root",
        return_value=str(tmp_path / "profiles"),
    ):
        return make_profile_window(str(tmp_path), [])


def _facade(tmp_path: Path):
    return build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite")
    )


def _view(workspace_id: str, name: str, master_root: str,
          revision_id: str = "rev-current"):
    return SimpleNamespace(
        workspace_id=workspace_id,
        name=name,
        master_root=master_root,
        revision_id=revision_id,
        references=(),
    )


def test_adapter_uses_public_facade_lifecycle(tmp_path: Path) -> None:
    container = _facade(tmp_path)
    try:
        adapter = WorkspaceContextAdapter(container.facade)
        view = adapter.create_workspace(
            CreateWorkspace(
                "Workspace", str(tmp_path), ReferenceDraft("One", str(tmp_path)),
                workspace_id="ws-one",
            ),
            (ReferenceDraft("Two", str(tmp_path / "second"), reference_id="ref-two"),),
        )
        assert view.workspace_id == "ws-one"
        assert {item.reference_id for item in view.references} == {
            view.references[0].reference_id, "ref-two"
        }
        opened = adapter.open("ws-one")
        assert opened.workspace_id == "ws-one"
        updated = adapter.update_workspace(
            name="Renamed", master_root=str(tmp_path / "master")
        )
        assert updated.name == "Renamed"
        assert updated.master_root == str(tmp_path / "master")
        listed = adapter.list_workspaces()
        assert len(listed) == 1
        assert listed[0].workspace_id == "ws-one"
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_adapter_refuses_active_deletion_and_deletes_non_active(tmp_path: Path) -> None:
    container = _facade(tmp_path)
    try:
        adapter = WorkspaceContextAdapter(container.facade)
        adapter.create_workspace(CreateWorkspace(
            "Active", str(tmp_path), ReferenceDraft("R", str(tmp_path)),
            workspace_id="active",
        ))
        adapter.create_workspace(CreateWorkspace(
            "Other", str(tmp_path), ReferenceDraft("R2", str(tmp_path / "other")),
            workspace_id="other",
        ))
        adapter.open("active")
        with pytest.raises(Conflict):
            adapter.delete_workspace("active")
        assert container.facade.open_workspace(OpenWorkspace("active"))
        result = adapter.delete_workspace("other")
        assert result.deleted is True
        with pytest.raises(Exception):
            container.facade.open_workspace(OpenWorkspace("other"))
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_adapter_propagates_stale_revision(tmp_path: Path) -> None:
    container = _facade(tmp_path)
    try:
        adapter = WorkspaceContextAdapter(container.facade)
        adapter.create_workspace(CreateWorkspace(
            "Workspace", str(tmp_path), ReferenceDraft("R", str(tmp_path)),
            workspace_id="stale",
        ))
        current = adapter.view
        container.facade.update_workspace(UpdateWorkspace(
            "stale", current.revision_id, name="External"
        ))
        with pytest.raises(StaleRevision):
            adapter.update_workspace(name="Local")
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_build_engine_container_uses_public_creation_and_preserves_engine_values(
    tmp_path: Path,
) -> None:
    work = tmp_path / "work"
    reference_one = tmp_path / "one"
    reference_two = tmp_path / "two"
    for path in (work, reference_one, reference_two):
        path.mkdir()
    profile = make_profile("Legacy", str(work), profile_id="stable-profile")
    profile.sources = [
        Source(
            id="ref-one", name="One", root=str(reference_one),
            sync_destination=str(reference_one), order=0,
        ),
        Source(
            id="ref-two", name="Two", root=str(reference_two),
            sync_destination=str(reference_two), order=1,
        ),
    ]
    with patch("gipler.profile.profiles_root", return_value=str(tmp_path / "profiles")):
        container = _build_engine_container(profile)
        assert container is not None
        try:
            view = container.facade.open_workspace(OpenWorkspace(profile.id))
            assert view.workspace_id == profile.id
            assert {item.reference_id for item in view.references} == {
                "ref-one", "ref-two"
            }
            assert all(
                item.initial_scope is not None
                and item.initial_scope.state == "PENDING"
                for item in view.references
            )
            container.facade.update_workspace(UpdateWorkspace(
                view.workspace_id, view.revision_id, name="Engine Name"
            ))
        finally:
            container.shutdown(timeout_seconds=0.1)
        container = _build_engine_container(profile)
        assert container is not None
        try:
            reopened = container.facade.open_workspace(OpenWorkspace(profile.id))
            assert reopened.name == "Engine Name"
        finally:
            container.shutdown(timeout_seconds=0.1)


class _FakeAdapter:
    def __init__(self, view):
        self.view = view
        self.calls = []

    def update_workspace(self, *, name=None, master_root=None):
        self.calls.append((name, master_root))
        self.view = SimpleNamespace(
            workspace_id=self.view.workspace_id,
            name=name if name is not None else self.view.name,
            master_root=(
                master_root if master_root is not None else self.view.master_root
            ),
            revision_id="rev-next",
            references=self.view.references,
        )
        return self.view

    def refresh(self):
        return self.view


def test_window_master_root_update_invalidates_engine_state(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    new_root = tmp_path / "new-root"
    new_root.mkdir()
    adapter = _FakeAdapter(_view(window.profile.id, window.profile.name,
                                 window.profile.work_dir))
    try:
        window._workspace_adapter = adapter
        window.engine_facade = object()
        window._setup_engine_analysis()
        window._engine_result = object()
        with patch(
            "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
            return_value=str(new_root),
        ), patch("gipler.profile.save_profile", return_value=None), patch.object(
            window, "reanalyze", return_value="ok"
        ) as reanalyze:
            window._change_profile_work_dir()
        assert adapter.calls == [(None, str(new_root))]
        assert window.profile.work_dir == str(new_root)
        assert window._engine_result is None
        assert reanalyze.called
    finally:
        patcher.stop()
        window.close()


def test_window_revision_conflict_preserves_current_engine_state(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    original = _view(window.profile.id, window.profile.name, window.profile.work_dir)

    class StaleAdapter(_FakeAdapter):
        def update_workspace(self, *, name=None, master_root=None):
            raise StaleRevision("stale")

    adapter = StaleAdapter(original)
    try:
        window._workspace_adapter = adapter
        window.engine_facade = object()
        window._setup_engine_analysis()
        window._engine_result = object()
        old_controller = window._engine_controller
        with patch("PySide6.QtWidgets.QMessageBox.warning", return_value=None):
            assert window._update_engine_workspace(name="New name") is None
        assert window._engine_result is not None
        assert window._engine_controller is old_controller
    finally:
        patcher.stop()
        window.close()



def test_window_rejects_missing_master_root_without_engine_update(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    adapter = _FakeAdapter(_view(
        window.profile.id, window.profile.name, window.profile.work_dir
    ))
    try:
        window._workspace_adapter = adapter
        window.engine_facade = object()
        window._setup_engine_analysis()
        window._engine_result = object()
        with patch("PySide6.QtWidgets.QMessageBox.critical", return_value=None):
            result = window._update_engine_workspace(
                master_root=str(tmp_path / "missing")
            )
        assert result is None
        assert adapter.calls == []
        assert window._engine_result is not None
    finally:
        patcher.stop()
        window.close()


def test_reference_only_change_does_not_overwrite_engine_master(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    adapter = _FakeAdapter(_view(
        window.profile.id, window.profile.name, window.profile.work_dir
    ))
    changed = window.profile
    changed.sources = list(changed.sources)
    try:
        window._workspace_adapter = adapter
        window.engine_facade = object()
        window._setup_engine_analysis()
        with patch("gipler.profile.load_profile", return_value=changed), \
             patch.object(window, "reanalyze", return_value="ok"):
            window._on_workspace_changed(window.profile.id)
        assert adapter.calls == []
    finally:
        patcher.stop()
        window.close()


def test_build_engine_container_projects_sync_capability(tmp_path: Path) -> None:
    work = tmp_path / "work"
    synced = tmp_path / "synced"
    unsynced = tmp_path / "unsynced"
    for path in (work, synced, unsynced):
        path.mkdir()
    profile = make_profile("Capabilities", str(work), profile_id="capabilities")
    profile.sources = [
        Source(
            id="synced-ref",
            name="Synced",
            root=str(synced),
            sync_destination=str(synced),
            sync_enabled=True,
            acts_as_recognizer=True,
            acts_as_destination=True,
            order=0,
        ),
        Source(
            id="unsynced-ref",
            name="Unsynced",
            root=str(unsynced),
            sync_destination=str(unsynced),
            sync_enabled=False,
            acts_as_recognizer=True,
            acts_as_destination=True,
            order=1,
        ),
    ]
    with patch("gipler.profile.profiles_root", return_value=str(tmp_path / "profiles")):
        container = _build_engine_container(profile)
        assert container is not None
        try:
            view = container.facade.open_workspace(OpenWorkspace(profile.id))
            by_id = {item.reference_id: item for item in view.references}
            assert "sync" in by_id["synced-ref"].capabilities
            assert "recognizer" in by_id["synced-ref"].capabilities
            assert "sync" not in by_id["unsynced-ref"].capabilities
        finally:
            container.shutdown(timeout_seconds=0.1)


def _profile_for_capability_sync(tmp_path: Path, *, sync_enabled: bool):
    work = tmp_path / "work"
    reference = tmp_path / "reference"
    work.mkdir()
    reference.mkdir()
    marker = reference / "marker.txt"
    marker.write_text("keep", encoding="utf-8")
    profile = make_profile(
        "Capability lifecycle", str(work), profile_id="capability-lifecycle"
    )
    profile.sources = [
        Source(
            id="ref-capability",
            name="Reference",
            root=str(reference),
            sync_destination=str(reference),
            sync_enabled=sync_enabled,
            acts_as_recognizer=True,
            acts_as_destination=True,
            order=0,
        )
    ]
    return profile, reference, marker


def _legacy_workspace_for_capabilities(tmp_path: Path, profile, capabilities=()):
    repository = FileWorkspaceRepository(str(tmp_path / "engine-config"))
    service = WorkspaceService(repository)
    source = profile.sources[0]
    service.create_workspace(CreateWorkspace(
        profile.name,
        profile.work_dir,
        ReferenceDraft(
            source.name,
            source.root,
            sync_destination=source.sync_destination,
            capabilities=capabilities,
            reference_id=source.id,
        ),
        workspace_id=profile.id,
    ))


def test_existing_reference_without_capabilities_is_updated_on_bootstrap(
    tmp_path: Path,
) -> None:
    profile, reference, marker = _profile_for_capability_sync(
        tmp_path, sync_enabled=True
    )
    _legacy_workspace_for_capabilities(tmp_path, profile)
    with patch("gipler.profile.profiles_root", return_value=str(tmp_path / "profiles")):
        container = _build_engine_container(profile)
        assert container is not None
        try:
            view = container.facade.open_workspace(OpenWorkspace(profile.id))
            ref = next(
                item for item in view.references
                if item.reference_id == "ref-capability"
            )
            assert set(ref.capabilities) == {"recognizer", "destination", "sync"}
            assert ref.sync_destination == str(reference)
            assert marker.read_text(encoding="utf-8") == "keep"
        finally:
            container.shutdown(timeout_seconds=0.1)


def test_existing_reference_capability_update_is_idempotent(
    tmp_path: Path,
) -> None:
    profile, reference, marker = _profile_for_capability_sync(
        tmp_path, sync_enabled=True
    )
    _legacy_workspace_for_capabilities(
        tmp_path, profile, capabilities=("recognizer",)
    )
    with patch("gipler.profile.profiles_root", return_value=str(tmp_path / "profiles")):
        first = _build_engine_container(profile)
        assert first is not None
        try:
            first_view = first.facade.open_workspace(OpenWorkspace(profile.id))
        finally:
            first.shutdown(timeout_seconds=0.1)
        second = _build_engine_container(profile)
        assert second is not None
        try:
            second_view = second.facade.open_workspace(OpenWorkspace(profile.id))
        finally:
            second.shutdown(timeout_seconds=0.1)
    assert first_view.revision_id == second_view.revision_id
    ref = next(
        item for item in second_view.references
        if item.reference_id == "ref-capability"
    )
    assert set(ref.capabilities) == {"recognizer", "destination", "sync"}
    assert marker.read_text(encoding="utf-8") == "keep"


def test_profile_update_reprojects_sync_capability(
    tmp_path: Path,
) -> None:
    profile, reference, marker = _profile_for_capability_sync(
        tmp_path, sync_enabled=False
    )
    _legacy_workspace_for_capabilities(tmp_path, profile)
    with patch("gipler.profile.profiles_root", return_value=str(tmp_path / "profiles")):
        first = _build_engine_container(profile)
        assert first is not None
        try:
            first_view = first.facade.open_workspace(OpenWorkspace(profile.id))
            ref = next(
                item for item in first_view.references
                if item.reference_id == "ref-capability"
            )
            assert "sync" not in ref.capabilities
        finally:
            first.shutdown(timeout_seconds=0.1)
        profile.sources[0].sync_enabled = True
        second = _build_engine_container(profile)
        assert second is not None
        try:
            second_view = second.facade.open_workspace(OpenWorkspace(profile.id))
            ref = next(
                item for item in second_view.references
                if item.reference_id == "ref-capability"
            )
            assert "sync" in ref.capabilities
            assert ref.sync_destination == str(reference)
            assert marker.read_text(encoding="utf-8") == "keep"
        finally:
            second.shutdown(timeout_seconds=0.1)

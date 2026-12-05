"""Reference lifecycle adapter, controller and GUI invalidation tests."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from gipler.gui.reference_context import (
    ReferenceLifecycleController,
    ReferenceProjectionError,
)
from gipler.gui.workspace_context import WorkspaceContextAdapter
from gipler.profile import Profile, Source
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    UpdateMembershipRules,
)
from gipler_engine.contracts.errors import NotFound, ValidationError

from tests.test_gui_workspace_context import _window

app = QApplication.instance() or QApplication([])


def _facade(tmp_path: Path):
    return build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite")
    )


def _adapter_with_workspace(tmp_path: Path):
    container = _facade(tmp_path)
    adapter = WorkspaceContextAdapter(container.facade)
    adapter.create_workspace(CreateWorkspace(
        "Workspace",
        str(tmp_path),
        ReferenceDraft(
            "Initial", str(tmp_path / "initial"),
            reference_id="legacy-ref",
        ),
        workspace_id="ws-ref",
    ))
    return container, adapter


def _source(reference_id: str, root: Path, name: str = "Reference") -> Source:
    return Source(
        id=reference_id,
        name=name,
        root=str(root),
        sync_destination=str(root),
        acts_as_destination=True,
        sync_enabled=True,
    )


def test_adapter_add_preserves_id_and_rejects_duplicate(tmp_path: Path) -> None:
    (tmp_path / "initial").mkdir()
    (tmp_path / "second").mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    try:
        view = adapter.add_reference(ReferenceDraft(
            "Second", str(tmp_path / "second"), reference_id="migrated-ref"
        ))
        assert any(item.reference_id == "migrated-ref" for item in view.references)
        with pytest.raises(ValidationError):
            adapter.add_reference(ReferenceDraft(
                "Duplicate", str(tmp_path / "second"), reference_id="migrated-ref"
            ))
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_adapter_update_root_and_sync_destination_preserve_identity(
    tmp_path: Path,
) -> None:
    (tmp_path / "initial").mkdir()
    new_root = tmp_path / "relocated"
    new_root.mkdir()
    sync = tmp_path / "sync"
    sync.mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    try:
        view = adapter.update_reference("legacy-ref", ReferenceChanges(
            name="Renamed",
            analysis_root=str(new_root),
            sync_destination=str(sync),
        ))
        reference = next(
            item for item in view.references if item.reference_id == "legacy-ref"
        )
        assert reference.name == "Renamed"
        assert reference.analysis_root == str(new_root)
        assert reference.sync_destination == str(sync)
        assert reference.reference_id == "legacy-ref"
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_adapter_remove_cleans_rules_and_protects_last_reference(
    tmp_path: Path,
) -> None:
    (tmp_path / "initial").mkdir()
    (tmp_path / "second").mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    try:
        adapter.add_reference(ReferenceDraft(
            "Second", str(tmp_path / "second"), reference_id="second-ref"
        ))
        view = adapter.view or adapter.refresh()
        container.facade.update_membership_rules(UpdateMembershipRules(
            view.workspace_id,
            "second-ref",
            view.revision_id,
            (("MASTER", "vendor/lib"),),
        ))
        adapter.refresh()
        remaining = adapter.remove_reference("second-ref")
        assert all(rule.reference_id != "second-ref" for rule in remaining.rules)
        with pytest.raises(ValidationError):
            adapter.remove_reference("legacy-ref")
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_adapter_retire_restore_preserves_identity(tmp_path: Path) -> None:
    (tmp_path / "initial").mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    try:
        retired = adapter.retire_reference("legacy-ref")
        reference = next(
            item for item in retired.references
            if item.reference_id == "legacy-ref"
        )
        assert reference.status == "RETIRED"
        restored = adapter.restore_reference("legacy-ref")
        reference = next(
            item for item in restored.references
            if item.reference_id == "legacy-ref"
        )
        assert reference.status == "ACTIVE"
        assert reference.reference_id == "legacy-ref"
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_adapter_rejects_reference_from_another_workspace(
    tmp_path: Path,
) -> None:
    (tmp_path / "initial").mkdir()
    (tmp_path / "other").mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    try:
        adapter.create_workspace(CreateWorkspace(
            "Other", str(tmp_path), ReferenceDraft(
                "Other Ref", str(tmp_path / "other"), reference_id="other-ref"
            ),
            workspace_id="ws-other",
        ))
        adapter.open("ws-ref")
        assert adapter.has_reference("legacy-ref") is True
        assert adapter.has_reference("other-ref") is False
        with pytest.raises(NotFound):
            adapter.update_reference("other-ref", ReferenceChanges(name="No"))
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_reference_controller_engine_first_then_legacy_projection(
    tmp_path: Path,
) -> None:
    (tmp_path / "initial").mkdir()
    (tmp_path / "new").mkdir()
    moved = tmp_path / "moved"
    moved.mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    profile = Profile(id="ws-ref", name="Workspace", work_dir=str(tmp_path))
    saved = []
    try:
        controller = ReferenceLifecycleController(
            adapter, profile, save=lambda value: saved.append(value)
        )
        source = controller.add_source(_source("new-ref", tmp_path / "new"))
        assert source.id == "new-ref"
        assert profile.source("new-ref") is not None
        assert any(
            item.reference_id == "new-ref" for item in adapter.view.references
        )
        updated = _source("new-ref", moved, name="Moved")
        source = controller.update_source(source, updated)
        assert source.id == "new-ref"
        assert source.root == str(moved)
        reference = next(
            item for item in adapter.view.references
            if item.reference_id == "new-ref"
        )
        assert reference.analysis_root == str(moved)
        controller.remove_source("new-ref")
        assert profile.source("new-ref") is None
        assert all(
            item.reference_id != "new-ref" for item in adapter.view.references
        )
        assert len(saved) == 3
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_reference_controller_partial_legacy_failure_keeps_engine_mutation(
    tmp_path: Path,
) -> None:
    (tmp_path / "initial").mkdir()
    (tmp_path / "new").mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    profile = Profile(id="ws-ref", name="Workspace", work_dir=str(tmp_path))

    def broken_save(_profile):
        raise OSError("legacy projection failed")

    try:
        controller = ReferenceLifecycleController(
            adapter, profile, save=broken_save
        )
        with pytest.raises(ReferenceProjectionError):
            controller.add_source(_source("new-ref", tmp_path / "new"))
        assert any(
            item.reference_id == "new-ref" for item in adapter.view.references
        )
        assert profile.source("new-ref") is not None
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_reference_controller_rejects_unavailable_root(tmp_path: Path) -> None:
    (tmp_path / "initial").mkdir()
    container, adapter = _adapter_with_workspace(tmp_path)
    profile = Profile(id="ws-ref", name="Workspace", work_dir=str(tmp_path))
    try:
        controller = ReferenceLifecycleController(adapter, profile)
        with pytest.raises(ValueError):
            controller.add_source(_source("missing-ref", tmp_path / "missing"))
        assert all(
            item.reference_id != "missing-ref" for item in adapter.view.references
        )
    finally:
        container.shutdown(timeout_seconds=0.1)


class _FakeAdapter:
    def __init__(self, view):
        self.view = view
        self.workspace_id = view.workspace_id

    def refresh(self):
        return self.view

    def has_reference(self, reference_id: str) -> bool:
        return any(
            item.reference_id == reference_id for item in self.view.references
        )


def test_window_selection_rejects_reference_from_other_workspace(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        window.profile.sources = [
            Source(id="principal", name="Principal", root=str(tmp_path / "p")),
            Source(id="addons", name="Addons", root=str(tmp_path / "a")),
        ]
        refs = (
            SimpleNamespace(
                reference_id="addons", enabled=True, status="ACTIVE"
            ),
        )
        window._workspace_adapter = _FakeAdapter(SimpleNamespace(
            workspace_id=window.profile.id,
            revision_id="rev-1",
            references=refs,
        ))
        window._destination = "principal"
        assert window._validate_engine_reference_selection() is True
        assert window._destination == "addons"
    finally:
        patcher.stop()
        window.close()


def test_reference_change_invalidates_analysis_plans_and_controllers(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        refs = tuple(
            SimpleNamespace(
                reference_id=source.id, enabled=True, status="ACTIVE"
            )
            for source in window.profile.sources
        )
        window._workspace_adapter = _FakeAdapter(SimpleNamespace(
            workspace_id=window.profile.id,
            revision_id="rev-2",
            references=refs,
        ))
        window.engine_facade = object()
        window._setup_engine_analysis()
        window._engine_result = object()
        window._operation_plan_dialog = Mock()
        old_controller = window._engine_controller
        window._invalidate_after_reference_change()
        assert window._engine_result is None
        assert window._engine_controller is not old_controller
        assert window._operation_plan_dialog is None
    finally:
        patcher.stop()
        window.close()

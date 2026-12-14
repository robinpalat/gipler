"""Engine-backed membership adapter, mapping and GUI invalidation tests."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from PySide6.QtWidgets import QApplication

from gipler.gui.membership_context import (
    MembershipController,
    assess_legacy_membership,
)
from gipler.gui.profile_window import EngineRuleEntry, ProfileListPage
from gipler.gui.workspace_context import WorkspaceContextAdapter
from gipler.profile import Profile, Source
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    CreateWorkspace,
    ReferenceChanges,
    ReferenceDraft,
    UpdateReference,
)
from gipler_engine.contracts.errors import NotFound, StaleRevision

from tests.test_gui_workspace_context import _window

app = QApplication.instance() or QApplication([])


def _container_adapter(tmp_path: Path):
    container = build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite")
    )
    adapter = WorkspaceContextAdapter(container.facade)
    adapter.create_workspace(CreateWorkspace(
        "Workspace",
        str(tmp_path),
        ReferenceDraft("One", str(tmp_path / "one"), reference_id="ref-one"),
        workspace_id="ws-membership",
    ))
    adapter.add_reference(ReferenceDraft(
        "Two", str(tmp_path / "two"), reference_id="ref-two"
    ))
    return container, adapter


def test_membership_adapter_add_remove_and_independent_rules(
    tmp_path: Path,
) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    container, adapter = _container_adapter(tmp_path)
    try:
        first = MembershipController(adapter, "ref-one")
        second = MembershipController(adapter, "ref-two")
        first.add_indeterminate("vendor/lib")
        first.add_exclusion("docs/private")
        second.add_indeterminate("other")
        assert first.indeterminate_paths() == ("vendor/lib",)
        assert first.exclusion_paths() == ("docs/private",)
        assert second.indeterminate_paths() == ("other",)
        assert second.exclusion_paths() == ()
        from gipler_engine.domain.membership.evaluator import covers_path
        assert covers_path("docs/private", "docs/private/admin/file.txt")
        assert not covers_path("docs/private", "docs/public/file.txt")
        first.remove_indeterminate("vendor/lib")
        assert first.indeterminate_paths() == ()
        assert second.indeterminate_paths() == ("other",)
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_membership_paths_normalize_and_retain_latent_nested_rules(
    tmp_path: Path,
) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    container, adapter = _container_adapter(tmp_path)
    try:
        controller = MembershipController(adapter, "ref-one")
        controller.add_indeterminate("./vendor//lib/")
        controller.add_exclusion("missing/tree")
        controller.add_exclusion("missing")
        assert controller.indeterminate_paths() == ("vendor/lib",)
        assert set(controller.exclusion_paths()) == {"missing", "missing/tree"}
        reopened = WorkspaceContextAdapter(container.facade)
        reopened.open("ws-membership")
        assert set(MembershipController(
            reopened, "ref-one"
        ).exclusion_paths()) == {"missing", "missing/tree"}
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_membership_adapter_rejects_unknown_reference_and_stale_revision(
    tmp_path: Path,
) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    container, adapter = _container_adapter(tmp_path)
    try:
        with pytest.raises(NotFound):
            adapter.membership_rules("missing-ref")
        current = adapter.view
        first = next(
            item for item in current.references
            if item.reference_id == "ref-one"
        )
        container.facade.update_reference(UpdateReference(
            current.workspace_id,
            first.reference_id,
            current.revision_id,
            ReferenceChanges(name="External change"),
        ))
        controller = MembershipController(adapter, "ref-one")
        with pytest.raises(StaleRevision):
            controller.add_indeterminate("vendor")
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_legacy_membership_assessment_is_explicitly_unsupported(
    tmp_path: Path,
) -> None:
    profile = Profile(
        id="profile",
        name="Profile",
        work_dir=str(tmp_path),
        assignments={"path": "ref"},
        exclusions=["build"],
    )
    assessment = assess_legacy_membership(profile, "ref")
    assert assessment.indeterminate_rules == ()
    assert assessment.exclusion_rules == ()
    assert any("positive assignments" in item for item in assessment.unsupported)
    assert any("workspace-global" in item for item in assessment.unsupported)
    assert any("derived" in item for item in assessment.unsupported)


def test_engine_rule_page_exposes_add_remove_and_descendant_label() -> None:
    entries = (
        EngineRuleEntry("vendor", "MASTER", "directory"),
        EngineRuleEntry("vendor/lib", "MASTER", "file"),
        EngineRuleEntry("docs", "MASTER", "file"),
    )
    page = ProfileListPage(
        entries,
        "Sin reglas",
        mode="engine_indeterminate",
    )
    try:
        labels = [
            page._label(item) for item in entries
        ]
        assert "aplica a descendientes" in labels[0]
        assert labels[1] == "vendor/lib"
        added = []
        removed = []
        page.engine_add_requested.connect(added.append)
        page.engine_remove_requested.connect(removed.append)
        page.engine_add_requested.emit("new/path")
        page.engine_remove_requested.emit(entries[0])
        assert added == ["new/path"]
        assert removed == [entries[0]]
    finally:
        page.deleteLater()


class _FakeMembershipFacade:
    def __init__(self) -> None:
        self.open_workspace = Mock()
        self.update_membership_rules = Mock()


class _FakeMembershipAdapter:
    def __init__(self) -> None:
        self.workspace_id = "ws"
        self.facade = _FakeMembershipFacade()
        self.view = SimpleNamespace(
            workspace_id="ws",
            revision_id="rev-1",
            references=(
                SimpleNamespace(
                    reference_id="principal",
                    enabled=True,
                    status="ACTIVE",
                    analysis_root="/tmp/principal",
                ),
                SimpleNamespace(
                    reference_id="addons",
                    enabled=True,
                    status="ACTIVE",
                    analysis_root="/tmp/addons",
                ),
            ),
        )
        self._rules = {"principal": [], "addons": []}

    def refresh(self):
        return self.view

    def has_reference(self, reference_id: str) -> bool:
        return any(
            item.reference_id == reference_id
            for item in self.view.references
        )

    def membership_rules(self, reference_id: str):
        return tuple(self._rules[reference_id])

    def add_membership_rule(self, reference_id, domain, path):
        if (domain, path) not in self._rules[reference_id]:
            self._rules[reference_id].append((domain, path))
        self.view = SimpleNamespace(
            workspace_id=self.view.workspace_id,
            revision_id=f"rev-{len(self._rules[reference_id]) + 1}",
            references=self.view.references,
        )
        return self.view

    def remove_membership_rule(self, reference_id, domain, path):
        self._rules[reference_id] = [
            item for item in self._rules[reference_id]
            if item != (domain, path)
        ]
        self.view = SimpleNamespace(
            workspace_id=self.view.workspace_id,
            revision_id=f"rev-r{len(self._rules[reference_id])}",
            references=self.view.references,
        )
        return self.view


def test_window_membership_change_invalidates_engine_context_and_plans(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    try:
        window.profile.sources = [
            Source(
                id="principal", name="Principal",
                root=str(tmp_path / "principal"), order=0,
            ),
            Source(
                id="addons", name="Addons",
                root=str(tmp_path / "addons"), order=1,
            ),
        ]
        window._destination = "principal"
        window._workspace_adapter = _FakeMembershipAdapter()
        window.engine_facade = object()
        window._setup_engine_analysis()
        window._engine_result = object()
        window._operation_plan_dialog = Mock()
        old_controller = window._engine_controller
        window._add_engine_membership_rule("MASTER", "vendor/lib")
        assert window._workspace_adapter._rules["principal"] == [
            ("MASTER", "vendor/lib")
        ]
        page = window._profile_admin_pages["indeterminados"]
        assert page.mode == "engine_indeterminate"
        assert page._hierarchy[0].label == "Reglas I_R"
        vendor = page._hierarchy[0].children[0]
        assert vendor.path == "vendor"
        assert vendor.entry is None
        assert vendor.children[0].entry.path == "vendor/lib"
        assert window._engine_result is None
        assert window._engine_controller is not old_controller
        assert window._operation_plan_dialog is None
        window._remove_engine_membership_rule(
            "MASTER", EngineRuleEntry("vendor/lib", "MASTER")
        )
        assert window._workspace_adapter._rules["principal"] == []
    finally:
        patcher.stop()
        window.close()

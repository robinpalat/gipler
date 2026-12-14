"""GUI integration for initial Reference scope initialization."""
from __future__ import annotations

import os
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QDialog, QMessageBox

from .test_gui_psr_acceptance import _activate, _close, _wait_engine
from gipler_engine.contracts.dto import InitialScopeDTO


def _setup_scope(tmp_path: Path):
    window, patcher, container = _activate(tmp_path)
    master = Path(window.profile.work_dir)
    reference = Path(window.profile.sources[0].root)
    (master / "tests").mkdir()
    (master / "tests" / "a.txt").write_text("a", encoding="utf-8")
    (reference / "ref-only.txt").write_text("only ref", encoding="utf-8")
    window._workspace_adapter.update_reference_scope(
        "principal", InitialScopeDTO(state="PENDING")
    )
    return window, patcher, container, master, reference


def _fake_dialog(selected_by_title):
    class FakeDialog:
        calls = []

        def __init__(self, title, subtitle, nodes, **kwargs):
            self.title = title
            self.nodes = tuple(nodes)
            self.__class__.calls.append((title, self.nodes))

        def exec(self):
            return QDialog.Accepted

        def selected_paths(self):
            return tuple(selected_by_title.get(self.title, ()))

    return FakeDialog


def test_initialize_scope_accepts_snapshot_persists_exact_paths_and_e_r(
    tmp_path: Path,
) -> None:
    window, patcher, container, master, reference = _setup_scope(tmp_path)
    fake = _fake_dialog({
        "Elementos fuera del ámbito": ("tests/a.txt",),
        "Elementos ausentes en Master": ("ref-only.txt",),
    })
    try:
        with patch(
            "gipler.gui.scope_initialization.ScopeReviewDialog", fake
        ), patch.object(
            QMessageBox, "warning", return_value=None
        ), patch(
            "gipler.gui.scope_initialization.ReferenceScopeInitializer._confirm_integrity",
            return_value=True,
        ):
            window._initialize_reference_scope()
        assert fake.calls
        _wait_engine(window)
        view = window._workspace_adapter.view
        scope = view.references[0].initial_scope
        assert scope is not None
        assert scope.state == "COMPLETE"
        assert "tests/a.txt" in scope.excluded_master_paths
        rules = window._workspace_adapter.membership_rules("principal")
        assert ("REFERENCE", "ref-only.txt") in rules
        assert ("MASTER", "tests/a.txt") not in rules
        (master / "tests" / "new.txt").write_text("new", encoding="utf-8")
        window._start_engine_analysis()
        _wait_engine(window)
        rows = {row.path: row for row in window.rows}
        assert rows["tests/new.txt"].axis_a == "new_in_dev"
        assert "tests/a.txt" not in rows
        assert "ref-only.txt" not in rows
        assert (master / "tests" / "a.txt").exists()
        assert (reference / "ref-only.txt").exists()
    finally:
        _close(window, patcher, container)


def test_source_dialog_requires_explicit_postpone_for_wizard(tmp_path: Path) -> None:
    from gipler.gui.profile_window import SourceDialog

    dialog = SourceDialog(
        None, None, [], require_scope_postpone=True
    )
    try:
        assert dialog.save_button.isEnabled() is False
        dialog.postpone_button.click()
        assert dialog.save_button.isEnabled() is True
    finally:
        dialog.close()


def test_scope_review_dialog_defaults_out_of_scope_and_keeps_exact_candidates() -> None:
    from PySide6.QtCore import Qt
    from gipler.gui.scope_initialization_dialog import ScopeReviewDialog
    from gipler_engine.contracts.read_models import ScopeReviewNodeView

    nodes = (
        ScopeReviewNodeView(
            relative_path="tests",
            kind="DIRECTORY",
            is_directory=True,
            is_candidate=True,
            checked_by_default=True,
            children=(
                ScopeReviewNodeView(
                    relative_path="tests/a.txt",
                    kind="FILE",
                    is_directory=False,
                    is_candidate=True,
                    checked_by_default=True,
                ),
                ScopeReviewNodeView(
                    relative_path="tests/context",
                    kind="DIRECTORY",
                    is_directory=True,
                    is_candidate=False,
                ),
            ),
        ),
    )
    dialog = ScopeReviewDialog("Fuera de ámbito", "Revisión", nodes)
    try:
        assert dialog.selected_paths() == ("tests", "tests/a.txt")
        dialog._items_by_path["tests/a.txt"].setCheckState(
            0, Qt.CheckState.Unchecked
        )
        assert "tests" not in dialog.selected_paths()
        assert "tests/a.txt" not in dialog.selected_paths()
        context = dialog._items_by_path["tests/context"]
        assert not (context.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    finally:
        dialog.close()


def test_admin_views_show_e_r_i_r_and_x_r_with_origin(tmp_path: Path) -> None:
    window, patcher, container, _master, _reference = _setup_scope(tmp_path)
    try:
        window._workspace_adapter.update_reference_scope(
            "principal",
            InitialScopeDTO(
                state="COMPLETE",
                excluded_master_paths=("tests/a.txt",),
            ),
        )
        window._workspace_adapter.add_membership_rule(
            "principal", "MASTER", "i-rule.txt"
        )
        window._workspace_adapter.add_membership_rule(
            "principal", "REFERENCE", "e-rule.txt"
        )
        window._invalidate_after_membership_change()
        excluded_page = window._profile_admin_pages["excluidos"]
        assert {node.path for node in excluded_page._hierarchy} == {"e-rule.txt"}
        indeterminate_page = window._profile_admin_pages["indeterminados"]
        labels = [node.label for node in indeterminate_page._hierarchy]
        assert "Reglas I_R" in labels
        assert "Fuera del ámbito inicial X_R" in labels
        sections = {
            node.label: node for node in indeterminate_page._hierarchy
        }
        assert {
            child.path for child in sections["Reglas I_R"].children
        } == {"i-rule.txt"}
        xr_paths: set[str] = set()

        def visit(node) -> None:
            xr_paths.add(node.path)
            for child in node.children:
                visit(child)

        for root in sections["Fuera del ámbito inicial X_R"].children:
            visit(root)
        assert "tests/a.txt" in xr_paths
        xr_entry = next(
            entry
            for entry in window._engine_admin_entries()
            if entry.relative_path == "tests/a.txt"
        )
        assert xr_entry.origins == ("X_R",)
        xr_nodes: list = []

        def collect_entries(node) -> None:
            if node.entry is not None:
                xr_nodes.append(node.entry)
            for child in node.children:
                collect_entries(child)

        for root in sections["Fuera del ámbito inicial X_R"].children:
            collect_entries(root)
        assert xr_nodes
        assert all(entry.editable is False for entry in xr_nodes)
        assert all(entry.editable is True for node in excluded_page._hierarchy for entry in [node.entry] if entry is not None)
    finally:
        _close(window, patcher, container)


def test_excluded_engine_entries_are_hierarchical_and_keep_empty_dirs() -> None:
    from gipler.gui.profile_window import EngineRuleEntry, ProfileListPage

    entries = (
        EngineRuleEntry("empty", "REFERENCE", "directory", "E_R"),
        EngineRuleEntry("dir/file.txt", "REFERENCE", "file", "E_R"),
    )
    page = ProfileListPage(entries, "Sin reglas", mode="engine_excluded")
    try:
        roots = {node.path: node for node in page._hierarchy}
        assert roots["empty"].is_dir is True
        assert roots["empty"].children == []
        assert roots["dir"].entry is None
        assert roots["dir"].children[0].path == "dir/file.txt"
        assert roots["dir"].children[0].entry.origin == "E_R"
    finally:
        page.close()


def test_source_dialog_capture_gates_save_and_can_retry(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication
    from PySide6.QtTest import QTest
    from gipler.gui.profile_window import SourceDialog

    QApplication.instance() or QApplication([])
    reference = tmp_path / "reference"
    reference.mkdir()
    calls = {"count": 0}

    def capture(root, reference_id, cancellation):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("captura fallida")
        return {"snapshot": "ok"}

    dialog = SourceDialog(
        None,
        None,
        [],
        require_scope_postpone=True,
        snapshot_capture=capture,
        workspace_id="W",
    )
    dialog.name.setText("Reference")
    dialog.root.setText(str(reference))
    try:
        assert dialog.save_button.isEnabled() is False
        def wait_capture() -> None:
            deadline = time.monotonic() + 3.0
            while dialog._capture_active and time.monotonic() < deadline:
                QTest.qWait(10)

        dialog.snapshot_button.click()
        wait_capture()
        assert dialog.save_button.isEnabled() is False
        assert "Puede reintentarlo" in dialog.snapshot_status.text()
        dialog.snapshot_button.click()
        wait_capture()
        assert dialog.save_button.isEnabled() is True
        assert dialog.staged_snapshot == {"snapshot": "ok"}
        assert calls["count"] == 2
    finally:
        dialog.close()


def test_source_dialog_postpone_enables_pending_save_without_capture() -> None:
    from gipler.gui.profile_window import SourceDialog

    dialog = SourceDialog(
        None, None, [], require_scope_postpone=True,
        snapshot_capture=None,
    )
    try:
        assert dialog.save_button.isEnabled() is False
        assert dialog.snapshot_button.isEnabled() is False
        dialog.postpone_button.click()
        assert dialog.save_button.isEnabled() is True
        assert dialog.postponed is True
        assert dialog.staged_snapshot is None
    finally:
        dialog.close()


def test_wizard_finalizes_staged_snapshot_after_saving_profile(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from gipler.gui.workspace_dialogs import WorkspaceWizard
    from gipler.profile import Source, make_profile

    profile = make_profile("W", str(tmp_path), profile_id="wizard-profile")
    source = Source(id="ref", name="R", root=str(tmp_path), order=0)
    profile.add_source(source)
    wizard = WorkspaceWizard(None)
    wizard._staged_snapshots = {source.id: object()}
    facade = Mock()
    adapter = Mock()
    adapter.view = SimpleNamespace(revision_id="rev-1")
    container = SimpleNamespace(facade=facade)
    initializer = Mock()
    initializer.run = Mock(return_value=True)
    try:
        with patch(
            "gipler.gui.main_window._build_engine_container",
            return_value=container,
        ), patch(
            "gipler.gui.workspace_context.WorkspaceContextAdapter",
            return_value=adapter,
        ), patch(
            "gipler.gui.scope_initialization.ReferenceScopeInitializer",
            return_value=initializer,
        ):
            wizard._finalize_staged_snapshots(profile)
        facade.accept_staged_reference_snapshot.assert_called_once_with(
            wizard._staged_snapshots[source.id], "rev-1"
        )
        initializer.run.assert_called_once_with(
            profile.id, source.id, source.name, accept_snapshot=False
        )
        facade.shutdown.assert_called_once()
    finally:
        wizard.close()


def test_wizard_staged_capture_uses_real_inventory(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from gipler.gui.workspace_dialogs import WorkspaceWizard

    reference = tmp_path / "reference"
    reference.mkdir()
    (reference / "a.txt").write_text("alpha", encoding="utf-8")
    (reference / "folder").mkdir()
    wizard = WorkspaceWizard(None)
    try:
        snapshot = wizard._capture_snapshot(
            str(reference),
            "ref",
            SimpleNamespace(cancelled=False),
        )
        assert snapshot.identity.reference_id == "ref"
        assert snapshot.identity.workspace_id == wizard._profile_id
        paths = {entry.relative_path for entry in snapshot.entries}
        assert "a.txt" in paths
        assert "folder" in paths
    finally:
        wizard.close()


def test_main_window_rebuilds_admin_views_from_persisted_scope_on_open(
    tmp_path: Path,
) -> None:
    from gipler.gui.main_window import GiplerWindow, _build_engine_container
    from gipler.gui.workspace_context import WorkspaceContextAdapter
    from gipler.profile import make_profile, Source

    work = tmp_path / "work"
    reference = tmp_path / "reference"
    work.mkdir()
    reference.mkdir()
    profile = make_profile("W", str(work), profile_id="open-profile")
    profile.add_source(Source(
        id="ref", name="R", root=str(reference), order=0,
    ))
    container = _build_engine_container(profile)
    try:
        adapter = WorkspaceContextAdapter(container.facade, profile.id)
        adapter.open(profile.id)
        adapter.add_membership_rule("ref", "REFERENCE", "e.txt")
        adapter.add_membership_rule("ref", "MASTER", "i.txt")
        view = adapter.refresh()
        adapter.update_reference_scope(
            "ref",
            InitialScopeDTO(
                state="COMPLETE",
                excluded_master_paths=("x.txt",),
            ),
        )
        window = GiplerWindow(
            profile=profile, engine_container=container
        )
        try:
            excluded_page = window._profile_admin_pages["excluidos"]
            assert {node.path for node in excluded_page._hierarchy} == {"e.txt"}
            indeterminate_page = window._profile_admin_pages["indeterminados"]
            sections = {
                node.label: node for node in indeterminate_page._hierarchy
            }
            assert "Reglas I_R" in sections
            assert "Fuera del ámbito inicial X_R" in sections
            assert {
                child.path for child in sections["Reglas I_R"].children
            } == {"i.txt"}
        finally:
            window.close()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_activate_engine_container_refreshes_admin_pages(tmp_path: Path) -> None:
    from unittest.mock import patch
    from .test_gui_psr_acceptance import _activate, _close

    window, patcher, container = _activate(tmp_path)
    try:
        with patch.object(
            window, "_refresh_profile_admin_pages"
        ) as refresh, patch.object(
            window, "_update_scope_pending_notice"
        ):
            window._activate_engine_container(container)
        assert refresh.called
    finally:
        _close(window, patcher, container)

"""Centro de control de copias: clasificación, selección, sincronización y ejecución."""
from __future__ import annotations

import hashlib
import html
import os
import re
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from gipler.copy_preflight import (
    GROUP_ATTRIBUTES,
    GROUP_BLOCKED,
    GROUP_CONFLICTS,
    GROUP_PERMISSIONS,
    GROUP_SAFE,
    GROUP_WARNINGS,
    analyze_copy,
)
from gipler.gui.copy_safety_dialog import CopySafetyDialog
from gipler.gui.main_window import GiplerWindow
from gipler.gui.summary_panel import MetricLabel
from gipler.report import Row
from .helpers import make_profile, write

APP = QApplication.instance() or QApplication([])


def _visible_text(markup: str) -> str:
    return re.sub(r"<[^>]+>", "", html.unescape(markup))


def _wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _sha(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


class CopyPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dev = os.path.join(self.tmp.name, "dev")
        self.repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.dev)
        os.makedirs(self.repo)
        self.repos = {"ref": self.repo}

    def test_groups_are_derived_from_copy_engine(self):
        files = {
            "safe.txt": "new\n",
            "warning.txt": "warn\n",
            "conflict.txt": "conflict\n",
            "perm.txt": "same\n",
        }
        for name, text in files.items():
            write(os.path.join(self.dev, name), text)
        write(os.path.join(self.repo, "conflict.txt"), "local\n")
        write(os.path.join(self.repo, "perm.txt"), "same\n")
        os.chmod(os.path.join(self.dev, "perm.txt"), 0o755)
        os.chmod(os.path.join(self.repo, "perm.txt"), 0o644)
        rows = [
            Row(
                "safe.txt",
                "Ref",
                "ref",
                "new_in_dev",
                "untracked",
                [],
                selection_key=("ref", "safe.txt"),
            ),
            Row(
                "warning.txt",
                "Ref",
                "ref",
                "new_in_dev",
                "untracked",
                ["nota_no_bloqueante"],
                selection_key=("ref", "warning.txt"),
            ),
            Row(
                "conflict.txt",
                "Ref",
                "ref",
                "modified_in_dev",
                "tracked_modified",
                [],
                selection_key=("ref", "conflict.txt"),
            ),
            Row(
                "perm.txt",
                "Ref",
                "ref",
                "identical",
                "tracked_clean",
                [],
                perm="755→644",
                selection_key=("ref", "perm.txt"),
            ),
            Row(
                "missing.txt",
                "Ref",
                "ref",
                "missing_in_dev",
                "tracked_clean",
                [],
                selection_key=("ref", "missing.txt"),
            ),
        ]
        snapshot = {
            "dev": {
                name: _sha(os.path.join(self.dev, name))
                for name in ("safe.txt", "warning.txt", "conflict.txt")
            },
            "repos": {
                "ref": {
                    "conflict.txt": _sha(os.path.join(self.repo, "conflict.txt")),
                    "perm.txt": _sha(os.path.join(self.repo, "perm.txt")),
                }
            },
        }
        report = analyze_copy(
            rows,
            {row.selection_key for row in rows},
            self.dev,
            self.repos,
            snapshot,
            destination_names={"ref": "Ref"},
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_SAFE]}, {"safe.txt"}
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_WARNINGS]},
            {"warning.txt"},
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_CONFLICTS]},
            {"conflict.txt"},
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_PERMISSIONS]},
            {"perm.txt"},
        )
        self.assertEqual(
            {item.path for item in report.groups[GROUP_BLOCKED]},
            {"missing.txt"},
        )
        self.assertEqual(report.safe_keys, {("ref", "safe.txt")})
        self.assertEqual(report.warning_keys, {("ref", "warning.txt")})
        self.assertEqual(
            report.executable_keys,
            {("ref", "safe.txt"), ("ref", "warning.txt")},
        )


    def test_ignored_excluded_and_ambiguous_are_not_copied_as_safe(self):
        rows = [
            Row(
                "ignored.txt",
                "Ref",
                "ref",
                "new_in_dev",
                "ignored",
                [],
                selection_key=("ref", "ignored.txt"),
            ),
            Row(
                "excluded.txt",
                "Ref",
                "ref",
                "new_in_dev",
                "untracked",
                ["excluded"],
                selection_key=("ref", "excluded.txt"),
            ),
            Row(
                "ambiguous.txt",
                "",
                "ref",
                "new_in_dev",
                "untracked",
                ["ambiguous"],
            ),
        ]
        report = analyze_copy(
            rows,
            {("ref", "ignored.txt"), ("ref", "excluded.txt")},
            self.dev,
            self.repos,
            {"dev": {}, "repos": {}},
            destination_names={"ref": "Ref"},
        )
        self.assertFalse(report.safe_keys)
        self.assertNotIn(
            "ignored.txt",
            {item.path for item in report.groups[GROUP_BLOCKED]},
        )
        self.assertNotIn(
            "excluded.txt",
            {item.path for item in report.groups[GROUP_BLOCKED]},
        )
        self.assertIn(
            "ambiguous.txt",
            {item.path for item in report.groups[GROUP_BLOCKED]},
        )


class SummaryCounterColorTests(unittest.TestCase):
    def setUp(self):
        self.window = None

    def tearDown(self):
        if self.window is not None:
            self.window.close()

    def test_zero_is_neutral_and_positive_uses_semantic_color(self):
        from gipler.gui.theme import apply_theme, load_preference

        original = load_preference()
        try:
            for theme in ("oscuro", "claro"):
                apply_theme(theme)
                label = MetricLabel("Contador", "0", QColor("#00aa00").name())
                neutral = label.palette().color(label.foregroundRole())
                self.assertEqual(label.effective_color(), neutral)
                label.set_value(2)
                self.assertEqual(
                    label.effective_color().name(), "#00aa00"
                )
                label.set_value(0)
                self.assertEqual(label.effective_color(), neutral)
                blocked = MetricLabel("Bloqueado", "0", "#C0504D")
                blocked.set_value(1)
                self.assertEqual(
                    blocked.effective_color().name(), "#c0504d"
                )
        finally:
            apply_theme(original)

    def test_copy_counters_only_color_authorization_and_blocked_numbers(self):
        import tempfile

        from .helpers import make_profile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        profile, _work, _roots = make_profile(
            tmp.name,
            work_files={"safe.txt": "safe\n"},
            sources=[{"id": "ref", "name": "Ref", "files": {}}],
            assignments={"safe.txt": "ref"},
        )
        self.window = GiplerWindow(profile=profile)
        self.window.show()
        APP.processEvents()
        panel = self.window.inicio_panel
        self.window.synchronize_eligible()
        APP.processEvents()
        self.assertEqual(panel._copy_counter_color("contenido"), "")
        self.assertEqual(panel._copy_counter_color("permisos"), "")
        self.assertEqual(panel._copy_counter_color("atributos"), "")
        self.assertNotEqual(panel._copy_counter_color("autorizacion"), "")
        self.assertNotEqual(panel._copy_counter_color("bloqueados"), "")
        content = panel.copy_counters["contenido"]
        neutral = content.palette().color(content.foregroundRole())
        self.assertGreater(int(content._metric_value), 0)
        self.assertEqual(content.effective_color(), neutral)
        authorization = panel.copy_counters["autorizacion"]
        self.assertEqual(
            authorization.effective_color(),
            authorization.palette().color(
                authorization.foregroundRole()
            ),
        )


class CopyCenterWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def tearDown(self):
        window = getattr(self, "window", None)
        if window is not None:
            window.close()

    def _window(self, work_files, source_files, assignments=None):
        profile, work, roots = make_profile(
            self.tmp.name,
            work_files=work_files,
            sources=[{"id": "ref", "name": "Ref", "files": source_files}],
            assignments=assignments or {},
        )
        self.window = GiplerWindow(profile=profile)
        self.window.show()
        APP.processEvents()
        return self.window, work, roots["ref"]

    def _wait_execution(self):
        self.assertTrue(
            _wait_until(
                lambda: not self.window.is_executing
                and bool(getattr(self.window, "results", []))
            )
        )

    def test_panel_sections_safe_selection_and_sync_are_independent(self):
        window, _work, repo = self._window(
            {"a.txt": "a\n", "b.txt": "b\n"},
            {},
            {"a.txt": "ref", "b.txt": "ref"},
        )
        panel = window.inicio_panel
        from gipler.gui.summary_panel import MetricLabel

        self.assertFalse(hasattr(panel, "btn_prepare"))
        self.assertTrue(panel.copy_empty_label.isVisible())
        self.assertEqual(panel.copy_empty_label.text(), "")
        space_height = panel.copy_empty_label.height()
        counters_y = panel.copy_counters_box.mapTo(
            window, panel.copy_counters_box.rect().topLeft()
        ).y()
        foot_y = panel.foot.mapTo(
            window, panel.foot.rect().topLeft()
        ).y()
        self.assertIsInstance(panel.copy_counters["contenido"], MetricLabel)
        self.assertIn("0", panel.copy_counters["contenido"].text())

        before = set(window.selection_ctrl.keys)
        window.selection_ctrl.keys.add(("ref", "a.txt"))
        window._after_selection_change(before)
        self.assertTrue(panel.copy_empty_label.isVisible())
        self.assertEqual(panel.copy_empty_label.height(), space_height)
        self.assertEqual(
            panel.copy_counters_box.mapTo(
                window, panel.copy_counters_box.rect().topLeft()
            ).y(),
            counters_y,
        )
        self.assertEqual(
            panel.foot.mapTo(window, panel.foot.rect().topLeft()).y(),
            foot_y,
        )
        self.assertIn("1", panel.copy_counters["contenido"].text())

        window.synchronize_eligible()
        APP.processEvents()
        self.assertEqual(
            window.selection_ctrl.keys, {("ref", "a.txt"), ("ref", "b.txt")}
        )
        self.assertFalse(os.path.exists(os.path.join(repo, "a.txt")))
        self.assertIn("2", panel.copy_counters["contenido"].text())
        self.assertEqual(panel.copy_empty_label.height(), space_height)
        window.selection_ctrl.keys.clear()
        before = {("ref", "a.txt"), ("ref", "b.txt")}
        window._after_selection_change(before)
        self.assertIn("0", panel.copy_counters["contenido"].text())
        self.assertTrue(panel.copy_empty_label.isVisible())
        self.assertEqual(panel.copy_empty_label.height(), space_height)
        self.assertEqual(
            panel.foot.mapTo(window, panel.foot.rect().topLeft()).y(),
            foot_y,
        )
        window.synchronize_eligible()
        APP.processEvents()

        window._execute_from_panel()
        self._wait_execution()
        self.assertEqual(open(os.path.join(repo, "a.txt")).read(), "a\n")
        self.assertEqual(open(os.path.join(repo, "b.txt")).read(), "b\n")

    def test_selected_file_details_survive_multi_selection(self):
        window, _work, _repo = self._window(
            {"a.txt": "a\n", "b.txt": "b\n"},
            {},
            {"a.txt": "ref", "b.txt": "ref"},
        )
        panel = window.inicio_panel
        item = next(
            panel.list.item(index)
            for index in range(panel.list.count())
            if panel.list.item(index).data(Qt.UserRole).path == "a.txt"
        )
        panel.list.setCurrentItem(item)
        APP.processEvents()
        text = panel.file_info.text()
        visible = _visible_text(text)
        for expected in (
            "a.txt",
            "Ruta relativa:",
            "Nuevo",
            "Sin seguimiento",
            "Advertencias:",
            "Ruta:",
            "Permisos",
            "Ejecutable",
            "Modificado",
            "SHA-256",
        ):
            self.assertIn(expected, visible)
        window.selection_ctrl.keys.update({("ref", "a.txt"), ("ref", "b.txt")})
        before = set()
        window._after_selection_change(before)
        APP.processEvents()
        self.assertEqual(panel.file_info.text(), text)
        self.assertIn("2", panel.copy_counters["contenido"].text())
        item_b = next(
            panel.list.item(index)
            for index in range(panel.list.count())
            if panel.list.item(index).data(Qt.UserRole).path == "b.txt"
        )
        panel.list.setCurrentItem(item_b)
        APP.processEvents()
        self.assertIn("Ruta relativa:", _visible_text(panel.file_info.text()))
        self.assertIn("b.txt", _visible_text(panel.file_info.text()))
        self.assertIn("2", panel.copy_counters["contenido"].text())

    def test_safe_selection_updates_panel_without_copying(self):
        window, _work, repo = self._window(
            {"a.txt": "a\n", "dir/b.txt": "b\n"},
            {},
            {"a.txt": "ref", "dir/b.txt": "ref"},
        )
        window.select_safe_visible()
        APP.processEvents()
        self.assertEqual(
            window.selection_ctrl.keys,
            {("ref", "a.txt"), ("ref", "dir/b.txt")},
        )
        self.assertIn(
            "2", window.inicio_panel.copy_counters["contenido"].text()
        )
        self.assertTrue(window.inicio_panel.copy_empty_label.isVisible())
        self.assertEqual(window.inicio_panel.copy_empty_label.text(), "")
        self.assertFalse(os.path.exists(os.path.join(repo, "a.txt")))
        self.assertFalse(os.path.exists(os.path.join(repo, "dir/b.txt")))

    def test_section_headers_use_small_neutral_icons(self):
        window, _work, _repo = self._window(
            {"a.txt": "a\n"},
            {},
            {"a.txt": "ref"},
        )
        panel = window.inicio_panel
        self.assertEqual(
            [name for _label, name in panel._section_icons],
            ["tag", "file-text", "copy"],
        )
        for label, _name in panel._section_icons:
            self.assertEqual(label.size().width(), 16)
            self.assertEqual(label.size().height(), 16)
            self.assertFalse(label.pixmap().isNull())
            self.assertFalse(label.pixmap().toImage().isNull())

    def test_selected_file_content_is_secondary_and_theme_aware(self):
        from gipler.gui.theme import apply_theme, load_preference

        window, _work, _repo = self._window(
            {"a.txt": "a\n"},
            {},
            {"a.txt": "ref"},
        )
        panel = window.inicio_panel
        item = next(
            panel.list.item(index)
            for index in range(panel.list.count())
            if panel.list.item(index).data(Qt.UserRole).path == "a.txt"
        )
        panel.list.setCurrentItem(item)
        APP.processEvents()
        original = load_preference()
        try:
            for theme in ("oscuro", "claro"):
                apply_theme(theme)
                panel._apply_visual_style()
                APP.processEvents()
                secondary = panel._secondary_text_color().name()
                primary = panel.palette().color(
                    QPalette.ColorRole.Text
                ).name()
                muted = panel.palette().color(
                    QPalette.ColorRole.PlaceholderText
                ).name()
                self.assertIn(secondary, panel.file_info.styleSheet())
                self.assertNotEqual(secondary, primary)
                self.assertNotEqual(secondary, muted)
                self.assertIn(primary.lower(), panel.file_info.text().lower())
                self.assertLess(
                    panel.file_info.font().pointSizeF(),
                    panel.font().pointSizeF(),
                )
                visible = _visible_text(panel.file_info.text())
                self.assertIn("Ruta relativa:", visible)
                self.assertIn("a.txt", visible)
        finally:
            apply_theme(original)

    def test_permission_only_group_is_not_selected_for_sync(self):
        window, work, repo = self._window(
            {"perm.txt": "same\n"},
            {"perm.txt": "same\n"},
            {},
        )
        os.chmod(os.path.join(work, "perm.txt"), 0o755)
        os.chmod(os.path.join(repo, "perm.txt"), 0o644)
        window.reanalyze()
        APP.processEvents()
        panel = window.inicio_panel
        categorized = (
            set(window._copy_report.permission_keys)
            | set(window._copy_report.attribute_keys)
        )
        self.assertEqual(categorized, {("ref", "perm.txt")})
        window.selection_ctrl.keys.add(("ref", "perm.txt"))
        before = set()
        window._after_selection_change(before)
        permission_count = int(panel.copy_counters["permisos"]._metric_value)
        attribute_count = int(panel.copy_counters["atributos"]._metric_value)
        self.assertEqual(permission_count + attribute_count, 1)
        attribute_items = window._copy_report.groups[GROUP_ATTRIBUTES]
        self.assertTrue(
            any(
                "permiso de ejecución modificado" in item.note
                and "bit ejecutable" not in item.note
                for item in attribute_items
            )
        )
        window.synchronize_eligible()
        APP.processEvents()
        self.assertNotIn(("ref", "perm.txt"), window.selection_ctrl.keys)

    def test_revalidation_omit_executes_only_safe_operations(self):
        window, work, repo = self._window(
            {"safe.txt": "safe\n", "changed.txt": "changed\n"},
            {},
            {"safe.txt": "ref", "changed.txt": "ref"},
        )
        window.synchronize_eligible()
        APP.processEvents()
        write(os.path.join(repo, "changed.txt"), "intruso\n")
        seen = {}

        def fake_exec(dialog):
            seen["dialog"] = dialog
            self.assertFalse(dialog.authorize_btn.isEnabled())
            self.assertTrue(dialog.omit_btn.isEnabled())
            dialog.action = CopySafetyDialog.ACTION_OMIT
            return 0

        with patch.object(CopySafetyDialog, "exec", fake_exec):
            window._execute_from_panel()
        self.assertIn("dialog", seen)
        self._wait_execution()
        self.assertTrue(os.path.isfile(os.path.join(repo, "safe.txt")))
        self.assertEqual(open(os.path.join(repo, "changed.txt")).read(), "intruso\n")

    def test_authorize_warning_executes_only_after_express_confirmation(self):
        window, work, repo = self._window(
            {"warn.txt": "warn\n"},
            {},
            {"warn.txt": "ref"},
        )
        rows = window.profile_analysis.rows_by_source["ref"]
        row = next(row for row in rows if row.path == "warn.txt")
        row.incidences.append("nota_no_bloqueante")
        window._copy_report = None
        window._eligible_copy_keys = None
        window._update_summary()
        before = set(window.selection_ctrl.keys)
        window.selection_ctrl.keys.add(("ref", "warn.txt"))
        window._after_selection_change(before)
        self.assertIn(("ref", "warn.txt"), window.selection_ctrl.keys)
        self.assertIn(
            "1", window.inicio_panel.copy_counters["autorizacion"].text()
        )
        auth_counter = window.inicio_panel.copy_counters["autorizacion"]
        self.assertEqual(
            auth_counter.effective_color().name(),
            window.inicio_panel._copy_counter_color("autorizacion").lower(),
        )
        seen = {}

        def fake_exec(dialog):
            seen["dialog"] = dialog
            self.assertTrue(dialog.authorize_btn.isEnabled())
            dialog.action = CopySafetyDialog.ACTION_AUTHORIZE
            return 0

        with patch.object(CopySafetyDialog, "exec", fake_exec):
            window._execute_from_panel()
        self.assertIn("dialog", seen)
        self._wait_execution()
        self.assertEqual(open(os.path.join(repo, "warn.txt")).read(), "warn\n")

        def cancel_exec(dialog):
            dialog.action = CopySafetyDialog.ACTION_CANCEL
            return 0

        write(os.path.join(work, "warn.txt"), "warn2\n")
        window.reanalyze()
        APP.processEvents()
        rows = window.profile_analysis.rows_by_source["ref"]
        row = next(row for row in rows if row.path == "warn.txt")
        row.incidences.append("nota_no_bloqueante")
        window._copy_report = None
        window._eligible_copy_keys = None
        window._update_summary()
        window.selection_ctrl.keys.add(("ref", "warn.txt"))
        before_keys = set(window.selection_ctrl.keys)
        window._after_selection_change(before_keys)
        before = open(os.path.join(repo, "warn.txt")).read()
        with patch.object(CopySafetyDialog, "exec", cancel_exec):
            window._execute_from_panel()
        self.assertEqual(open(os.path.join(repo, "warn.txt")).read(), before)


if __name__ == "__main__":
    unittest.main()

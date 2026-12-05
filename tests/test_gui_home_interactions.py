"""Interacciones de inspección de archivos relevantes de Inicio."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.comparison_window import ComparisonWindow
from gipler.gui.summary_panel import SummaryPanel
from gipler.report import Row
from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])

SOURCES = [
    {"id": "principal", "name": "Principal"},
    {"id": "addons", "name": "Addons"},
]


def _row(path, axis_a="modified_in_dev", axis_b="tracked_clean",
         destination="principal", incidences=()):
    return Row(path, "núcleo", destination, axis_a, axis_b, list(incidences))


def _plain_text(html: str) -> str:
    document = QTextDocument()
    document.setHtml(html)
    return document.toPlainText()


class HomeInteractionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.dev = os.path.join(root, "dev")
        self.principal = os.path.join(root, "principal")
        self.addons = os.path.join(root, "addons")
        for directory in (self.dev, self.principal, self.addons):
            os.makedirs(directory)
        self.rows = [
            _row("dirA/shared.txt"),
            _row("dirB/shared.txt", axis_a="new_in_dev"),
            _row("addon/plugin.py", destination="addons"),
            _row("addon/orphan.py", axis_a="missing_in_dev", destination="addons"),
            _row("only-dev.txt", axis_a="new_in_dev", axis_b="untracked"),
            _row("only-repo.txt", axis_a="missing_in_dev"),
            _row("uncertain.txt", axis_a="modified_in_dev", destination=""),
        ]
        self._write(self.dev, "dirA/shared.txt", "dev A")
        self._write(self.principal, "dirA/shared.txt", "repo A")
        self._write(self.dev, "dirB/shared.txt", "dev B")
        self._write(self.dev, "addon/plugin.py", "addon dev")
        self._write(self.addons, "addon/plugin.py", "addon repo")
        self._write(self.addons, "addon/orphan.py", "orphan addon")
        self._write(self.dev, "only-dev.txt", "new")
        self._write(self.principal, "only-repo.txt", "orphan")
        self.window, self.patcher = make_profile_window(
            root, self.rows, sources=SOURCES
        )
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.window.close)

    @staticmethod
    def _write(root, relative, contents):
        path = os.path.join(root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(contents)

    def _item_for(self, path, destination=None):
        for index in range(self.window.inicio_panel.list.count()):
            item = self.window.inicio_panel.list.item(index)
            row = item.data(Qt.UserRole)
            if row.path == path and (destination is None or row.destination == destination):
                return item
        self.fail(f"No se encontró {path} en Inicio")

    def test_click_selects_inspection_and_updates_full_metadata(self):
        panel = self.window.inicio_panel
        item = self._item_for("dirA/shared.txt")
        self.window.selection_ctrl.add(("principal", "copy-target.txt"))
        self.window.ops_cache = ["prepared"]
        QTest.mouseClick(
            panel.list.viewport(),
            Qt.LeftButton,
            pos=panel.list.visualItemRect(item).center(),
        )
        app.processEvents()

        dev_root = self.window.profile.work_dir
        repo_root = self.window.meta["principal"]
        self.assertTrue(panel.file_info.alignment() & Qt.AlignTop)
        text = _plain_text(panel.file_info.text())
        self.assertIn("Ruta relativa: dirA/shared.txt", text)
        self.assertIn("Modificado", text)
        self.assertIn("Sin cambios", text)
        self.assertIn(os.path.join(dev_root, "dirA/shared.txt"), text)
        self.assertIn(os.path.join(repo_root, "dirA/shared.txt"), text)
        self.assertIn("Archivo · 15 B", text)
        self.assertIn("Permisos: 664", text)
        self.assertRegex(text, r"SHA-256:\s*[0-9a-f]{64}")
        self.assertIn("No existe", text)
        self.assertEqual(self.window.selection_ctrl.keys, {("principal", "copy-target.txt")})
        self.assertEqual(self.window.ops_cache, ["prepared"])
        self.assertIs(panel.list.currentItem(), item)

    def test_same_basename_keeps_distinct_row_and_metadata(self):
        panel = self.window.inicio_panel
        item = self._item_for("dirB/shared.txt")
        panel.list.setCurrentItem(item)
        dev_root = self.window.profile.work_dir
        text = _plain_text(panel.file_info.text())
        self.assertIn(os.path.join(dev_root, "dirB/shared.txt"), text)
        self.assertIn(
            os.path.join(self.window.meta["principal"], "dirB/shared.txt"),
            text,
        )
        self.assertNotIn(
            os.path.join(self.window.meta["principal"], "dirA/shared.txt"),
            text,
        )
        self.assertIn("No existe", text)

    def test_context_menu_selection_and_explorer_action(self):
        selector = self.window.inicio_panel.repository_selector
        selector.setCurrentIndex(selector.findData("addons"))
        item = self._item_for("addon/orphan.py", "addons")
        menu = self.window.inicio_panel.context_menu_for(item)
        texts = [action.text() for action in menu.actions()]
        assert texts[0].startswith("Copiar a ")
        select_action = next(
            action for action in menu.actions()
            if action.text() == "Seleccionar"
        )
        open_action = next(
            action for action in menu.actions()
            if action.text() == "Abrir en explorador"
        )
        select_action.trigger()
        self.assertIs(self.window.inicio_panel.list.currentItem(), item)
        with patch("PySide6.QtGui.QDesktopServices.openUrl", return_value=True) as open_url:
            open_action.trigger()
        target_url = open_url.call_args.args[0]
        self.assertEqual(
            target_url.toLocalFile(),
            os.path.join(self.window.profile.work_dir, "addon"),
        )

    def test_double_click_opens_existing_comparison_for_both_repositories(self):
        for path, destination in (
            ("dirA/shared.txt", "principal"),
            ("addon/plugin.py", "addons"),
        ):
            repo_root = self.window.meta[destination]
            selector = self.window.inicio_panel.repository_selector
            selector.setCurrentIndex(selector.findData(destination))
            item = self._item_for(path, destination)
            self.window.inicio_panel.list.itemDoubleClicked.emit(item)
            app.processEvents()
            opened = [
                child for child in self.window.findChildren(ComparisonWindow)
                if child.row.path == path
            ]
            self.assertTrue(opened)
            self.assertEqual(opened[-1].repo_root, repo_root)
            self.assertEqual(opened[-1].dev_root, self.window.profile.work_dir)
            opened[-1].close()

    def test_comparison_without_counterpart(self):
        for row, repo_root, expected in (
            (_row("only-dev.txt", "new_in_dev", "untracked"), self.principal, "sin contraparte"),
            (_row("only-repo.txt", "missing_in_dev"), self.principal, "solo existe"),
        ):
            window = ComparisonWindow(row, self.dev, repo_root)
            text = " ".join(
                window.diff.left.item(index).text()
                for index in range(window.diff.left.count())
            )
            self.assertIn(expected, text)
            window.close()

    def test_exclude_uses_profile_persistence_and_refreshes_home(self):
        item = self._item_for("only-dev.txt")
        self.window.selection_ctrl.add(("principal", "only-dev.txt"))
        self.window.ops_cache = ["prepared"]
        with patch("gipler.profile.add_exclusion", return_value=self.window.profile) as add:
            menu = self.window.inicio_panel.context_menu_for(item)
            exclude = next(
                action for action in menu.actions()
                if action.text() == "Excluir"
            )
            exclude.trigger()
            app.processEvents()
        self.assertTrue(add.called)
        self.assertEqual(
            add.call_args.args[0], self.window.profile.id
        )
        self.assertEqual(self.window.selection_ctrl.keys, set())
        self.assertEqual(self.window.ops_cache, [])

    def test_relevance_filter_uses_analysis_states_and_incidences(self):
        relevant = [
            _row(".gitignore", "modified_in_dev"),
            _row("translations/messages.mo", "new_in_dev", "untracked"),
            _row("default/config.xml", "missing_in_dev"),
            _row("ignored/with_issue.xml", "identical", "ignored",
                 incidences=("external_dependency",)),
            _row("images/img.11.png", "identical", "tracked_clean",
                 incidences=("present_in_both_repos",)),
            _row("ambiguous.xml", "identical", "tracked_clean",
                 incidences=("ambiguous",)),
        ]
        irrelevant = [
            _row("identical.txt", "identical", "tracked_clean"),
            _row("ordinary.txt", "identical", "tracked_clean"),
            _row("ignored/no_issue.xml", "identical", "ignored"),
        ]
        panel = self.window.inicio_panel
        panel.update_from(relevant + irrelevant)
        paths = {
            panel.list.item(index).data(Qt.UserRole).path
            for index in range(panel.list.count())
        }
        self.assertEqual(paths, {
            ".gitignore",
            "translations/messages.mo",
            "default/config.xml",
            "ignored/with_issue.xml",
            "images/img.11.png",
            "ambiguous.xml",
        })
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("faltantes_maestro")
        )
        missing_master = {
            panel.list.item(index).data(Qt.UserRole).path
            for index in range(panel.list.count())
        }
        self.assertEqual(missing_master, {"default/config.xml"})

    def test_main_navigation_uses_editorial_nav_buttons(self):
        from gipler.gui.navbutton import EditorialNavButton

        window = self.window
        self.assertTrue(
            all(
                isinstance(button, EditorialNavButton)
                for button in window.nav_buttons.values()
            )
        )
        self.assertTrue(
            all(
                isinstance(button, EditorialNavButton)
                for button in window.admin_buttons.values()
            )
        )
        self.assertFalse(hasattr(window, "repo_buttons"))
        self.assertFalse(hasattr(window, "nav_toolbar"))

    def test_repository_selector_scopes_items(self):
        selector = self.window.inicio_panel.repository_selector
        self.assertEqual(
            [selector.itemData(i) for i in range(selector.count())],
            ["principal", "addons"],
        )
        self.assertEqual(self._visible_paths(), {
            "dirA/shared.txt", "dirB/shared.txt", "only-dev.txt",
            "only-repo.txt",
        })

        selector.setCurrentIndex(selector.findData("addons"))
        self.assertEqual(
            self._visible_paths(), {"addon/plugin.py", "addon/orphan.py"}
        )
        self.assertEqual(
            self.window.inicio_panel.counters["ambito"][1].text(),
            "Archivos en ámbito: 2",
        )

    def test_four_view_modes_combine_with_both_repository_destinations(self):
        rows = [
            _row("shared/name.txt", "new_in_dev", "untracked", destination="principal"),
            _row("changed.txt", "modified_in_dev", "tracked_clean", destination="principal"),
            _row("missing.txt", "missing_in_dev", "tracked_clean", destination="principal"),
            _row("warning.txt", "identical", "tracked_modified", destination="principal"),
            _row("incident.txt", "identical", "tracked_clean", destination="principal", incidences=("ambiguous",)),
            _row("clean.txt", "identical", "tracked_clean", destination="principal"),
            _row("ignored.txt", "new_in_dev", "ignored", destination="principal"),
            _row("excluded.txt", "new_in_dev", "untracked", destination="principal", incidences=("excluded",)),
            _row("shared/name.txt", "modified_in_dev", "tracked_clean", destination="addons"),
            _row("addon-warning.txt", "identical", "tracked_modified", destination="addons"),
            _row("addon-incident.txt", "identical", "tracked_clean", destination="addons", incidences=("shared_file",)),
            _row("addon-clean.txt", "identical", "tracked_clean", destination="addons"),
        ]
        panel = SummaryPanel()
        self.addCleanup(panel.deleteLater)
        panel.set_destinations(
            [("principal", "Principal"), ("addons", "Addons")], "principal"
        )
        panel.update_from(rows)
        expected = {
            "principal": {
                "relevantes": {
                    "shared/name.txt", "changed.txt", "missing.txt",
                    "warning.txt", "incident.txt", "ignored.txt",
                },
                "faltantes_maestro": {"missing.txt"},
                "faltantes_referencia": {"shared/name.txt", "ignored.txt"},
                "excluidos": {"excluded.txt"},
                "advertencias": {"warning.txt"},
                "incidencias": {"incident.txt"},
                "todo": {
                    "shared/name.txt", "changed.txt", "missing.txt",
                    "warning.txt", "incident.txt", "clean.txt",
                    "ignored.txt", "excluded.txt",
                },
            },
            "addons": {
                "relevantes": {
                    "shared/name.txt", "addon-warning.txt",
                    "addon-incident.txt",
                },
                "faltantes_maestro": set(),
                "faltantes_referencia": set(),
                "excluidos": set(),
                "advertencias": {"addon-warning.txt"},
                "incidencias": {"addon-incident.txt"},
                "todo": {
                    "shared/name.txt", "addon-warning.txt",
                    "addon-incident.txt", "addon-clean.txt",
                },
            },
        }
        for destination, views in expected.items():
            panel.repository_selector.setCurrentIndex(
                panel.repository_selector.findData(destination)
            )
            for view, expected_paths in views.items():
                panel.view_selector.setCurrentIndex(panel.view_selector.findData(view))
                visible = {
                    panel.list.item(index).text()
                    for index in range(panel.list.count())
                }
                self.assertEqual(
                    visible,
                    expected_paths,
                    f"{destination}/{view}",
                )
                for index in range(panel.list.count()):
                    row = panel.list.item(index).data(Qt.UserRole)
                    self.assertEqual(row.destination, destination)

    def test_view_selector_is_accessible(self):
        panel = self.window.inicio_panel
        self.assertEqual(
            [panel.view_selector.itemData(index) for index in range(panel.view_selector.count())],
            [
                "relevantes",
                "faltantes_maestro",
                "faltantes_referencia",
                "excluidos",
                "indeterminados",
                "advertencias",
                "incidencias",
                "bloqueos_copia",
                "todo",
            ],
        )
        self.assertEqual(
            panel.repository_selector.accessibleName(),
            "Directorio de referencia de Inicio",
        )
        self.assertEqual(panel.view_selector.accessibleName(), "Tipo de vista de Inicio")

    def test_interactions_remain_available_in_each_view(self):
        rows = [
            _row("relevant.txt", "new_in_dev", "untracked"),
            _row("warning.txt", "identical", "tracked_modified"),
            _row("incident.txt", "identical", "tracked_clean", incidences=("ambiguous",)),
            _row("ordinary.txt", "identical", "tracked_clean"),
        ]
        panel = self.window.inicio_panel
        panel.update_from(rows)
        expected_paths = {
            "relevantes": "relevant.txt",
            "advertencias": "warning.txt",
            "incidencias": "incident.txt",
            "todo": "ordinary.txt",
        }
        selection = {("principal", "copy-target.txt")}
        self.window.selection_ctrl.keys.clear()
        self.window.selection_ctrl.keys.update(selection)
        self.window.ops_cache = ["prepared"]

        for view, path in expected_paths.items():
            panel.view_selector.setCurrentIndex(panel.view_selector.findData(view))
            item = self._item_for(path, "principal")
            panel.list.setCurrentItem(item)
            self.assertIn(path, panel.file_info.text())
            menu = panel.context_menu_for(item)
            texts = [action.text() for action in menu.actions()]
            assert texts[0].startswith("Copiar a ")
            assert "Seleccionar" in texts
            assert "Abrir en explorador" in texts
            assert "Excluir" in texts
            opened = QSignalSpy(panel.open_requested)
            panel.list.itemDoubleClicked.emit(item)
            self.assertEqual(opened.count(), 1)

        from gipler.gui.comparison_window import ComparisonWindow

        for opened_window in self.window.findChildren(ComparisonWindow):
            opened_window.close()
            opened_window.deleteLater()
        app.processEvents()
        self.assertEqual(self.window.selection_ctrl.keys, selection)
        self.assertEqual(self.window.ops_cache, ["prepared"])

    def _visible_paths(self):
        panel = self.window.inicio_panel
        return {panel.list.item(i).text() for i in range(panel.list.count())}

    def test_ignored_excluded_rows_do_not_appear_or_count_as_attention(self):
        rows = [
            _row("ignored/issue.txt", "modified_in_dev", "ignored",
                 incidences=("external_dependency",)),
            _row("local-excluded.txt", "new_in_dev", "untracked",
                 incidences=("excluded",)),
            _row("parent/child.txt", "new_in_dev", "untracked"),
            _row("keep.txt", "modified_in_dev", "tracked_clean"),
        ]
        self.window.inicio_panel.update_from(rows)

        self.assertEqual(
            self._visible_paths(),
            {"ignored/issue.txt", "parent/child.txt", "keep.txt"},
        )
        self.assertEqual(
            self.window.inicio_panel.counters["advertencias"][1].text(),
            "Advertencias: 0",
        )
        self.assertEqual(
            self.window.inicio_panel.counters["ambito"][1].text(),
            "Archivos en ámbito: 3",
        )

    def test_excluded_rows_are_not_prepared(self):
        from gipler import copy_engine

        rows = [
            _row("private/child.txt", "new_in_dev", "untracked",
                 incidences=("excluded",)),
            _row("manifest-excluded.txt", "new_in_dev", "untracked",
                 incidences=("excluded",)),
            _row("keep.txt", "new_in_dev", "untracked"),
        ]
        for row in rows:
            row.selection_key = (row.destination, row.path)
        self.window.rows = rows
        self.window.selection_ctrl.keys.clear()
        self.window.selection_ctrl.keys.update(
            ("principal", row.path) for row in rows
        )
        captured = {}

        def capture_selection(_rows, selection, *_args, **_kwargs):
            captured["selection"] = set(selection)
            return []

        with patch(
            "gipler.profile_analysis.ProfileAnalysis.copy_rows", return_value=rows
        ), patch.object(copy_engine, "build_operations", side_effect=capture_selection):
            self.assertEqual(self.window.prepare_operations(), [])

        self.assertEqual(captured["selection"], {("principal", "keep.txt")})

    def test_blocked_prepared_operation_is_not_user_relevant(self):
        blocked = _row("blocked.txt", "identical", "tracked_clean")
        blocked.selection_key = (blocked.destination, blocked.path)
        operation = SimpleNamespace(
            destination=blocked.destination,
            path=blocked.path,
            status="bloqueada",
        )
        panel = self.window.inicio_panel
        panel.update_from([blocked], [operation])
        self.assertEqual(panel.list.count(), 0)
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData("bloqueos_copia")
        )
        self.assertEqual(panel.list.count(), 1)
        self.assertIs(panel.list.item(0).data(Qt.UserRole), blocked)


if __name__ == "__main__":
    unittest.main()

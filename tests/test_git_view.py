"""Vista Git de primer nivel: filtros, aislamiento y selectores."""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QModelIndex, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from gipler.git_integration import GitOperationResult
from gipler.gui.main_window import GiplerWindow
from gipler.gui.models.comparison_tree import ComparisonTreeModel
from gipler.gui.models.filter_model import FilterModel, visible_file_count
from gipler.profile import (
    Source,
    capture_source_baseline,
    create_profile,
    load_profile,
    save_profile,
)
from .helpers import commit_all, git, make_repo, write

APP = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _visible_repo_items(window) -> tuple[set[str], set[str]]:
    files: set[str] = set()
    directories: set[str] = set()
    proxy = window.repo_proxy
    source = proxy.sourceModel()

    def walk(parent: QModelIndex) -> None:
        for row in range(proxy.rowCount(parent)):
            index = proxy.index(row, 0, parent)
            node = source.node_at(proxy.mapToSource(index))
            if node is not None:
                if node.row is not None:
                    files.add(node.path)
                elif node.is_dir:
                    directories.add(node.path)
            walk(index)

    walk(QModelIndex())
    return files, directories


def _visible_repo_paths(window) -> set[str]:
    return _visible_repo_items(window)[0]


def _eligible_paths(window) -> set[str]:
    return set(window.git_tree_model.commit_eligible)


def _selected_commit_paths(window) -> set[str]:
    return set(window.git_tree_model.commit_selected)


def _select_commit_paths(window, paths) -> None:
    window.git_tree_model.add_commit_paths(set(paths))
    window._update_commit_ui()


def _start_commit(window, message: str) -> None:
    bar = window.git_bars[window._destination]
    if not bar._commit_composing:
        bar._begin_commit()
    bar.commit_edit.setText(message)
    bar._confirm_commit()


def _stage_selection(window, timeout: float = 8.0) -> bool:
    bar = window.git_bars[window._destination]
    window._on_git_stage_requested()
    return _wait_until(lambda: not bar.controller.busy, timeout)


def _wait_commit_finished(window, timeout: float = 8.0) -> bool:
    bar = window.git_bars[window._destination]
    return _wait_until(
        lambda: not bar.controller.busy
        and not bar._refresh_after_operation.isActive(),
        timeout,
    )


def _index_for_path(window, path: str):
    proxy = window.repo_proxy
    source = proxy.sourceModel()

    def walk(parent: QModelIndex):
        for row in range(proxy.rowCount(parent)):
            index = proxy.index(row, 0, parent)
            node = source.node_at(proxy.mapToSource(index))
            if node is not None and node.path == path:
                return index
            found = walk(index)
            if found.isValid():
                return found
        return QModelIndex()

    return walk(QModelIndex())


class GitViewTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.home.name
        self.addCleanup(self._restore_home)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = os.path.join(self.tmp.name, "work")
        self.git_repo = os.path.join(self.tmp.name, "git-repo")
        self.plain_dir = os.path.join(self.tmp.name, "plain")
        os.makedirs(self.work)
        os.makedirs(self.plain_dir)
        self._make_git_repo()
        self.profile = create_profile("Vista Git", self.work)
        self.profile.sources = [
            Source(
                id="src_git",
                name="Repo Git",
                root=self.git_repo,
                order=0,
                acts_as_destination=True,
                sync_destination=self.git_repo,
                sync_enabled=True,
            ),
            Source(
                id="src_plain",
                name="Plano",
                root=self.plain_dir,
                order=1,
                acts_as_destination=True,
                sync_destination=self.plain_dir,
                sync_enabled=True,
            ),
        ]
        for source in self.profile.sources:
            source.baseline = capture_source_baseline(self.work, source.root)
        save_profile(self.profile)

    def _restore_home(self):
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home

    def _make_git_repo(self) -> None:
        repo = make_repo(self.tmp.name, "git-repo")
        for name in ("clean.txt", "modified.txt", "staged.txt", "both.txt"):
            write(os.path.join(repo, name), "base\n")
        write(os.path.join(repo, "gui/play.sh"), "base\n")
        write(os.path.join(repo, "practice/term_practice.sh"), "base\n")
        write(os.path.join(repo, "addons/other.sh"), "base\n")
        write(os.path.join(repo, "locale/en.txt"), "base\n")
        write(os.path.join(repo, "README.md"), "base\n")
        write(os.path.join(repo, ".gitignore"), "ignored.txt\n")
        git(repo, "add", ".")
        commit_all(repo, "base")
        git(repo, "checkout", "-q", "-b", "side")
        write(os.path.join(repo, "conflict.txt"), "side\n")
        git(repo, "add", "conflict.txt")
        git(repo, "commit", "-q", "-m", "side")
        git(repo, "checkout", "-q", "master")
        write(os.path.join(repo, "conflict.txt"), "main\n")
        git(repo, "add", "conflict.txt")
        git(repo, "commit", "-q", "-m", "main")
        subprocess.run(
            ["git", "-C", repo, "merge", "side"],
            check=False,
            capture_output=True,
            text=True,
        )
        write(os.path.join(repo, "modified.txt"), "unstaged\n")
        write(os.path.join(repo, "gui/play.sh"), "unstaged\n")
        write(os.path.join(repo, "practice/term_practice.sh"), "unstaged\n")
        write(os.path.join(repo, "staged.txt"), "staged\n")
        git(repo, "add", "staged.txt")
        write(os.path.join(repo, "both.txt"), "staged\n")
        git(repo, "add", "both.txt")
        write(os.path.join(repo, "both.txt"), "unstaged again\n")
        write(os.path.join(repo, "untracked.txt"), "new\n")
        write(os.path.join(repo, "ignored.txt"), "ignored\n")
        self.git_repo = repo

    def _window(self):
        window = GiplerWindow(profile=load_profile(self.profile.id))
        self.addCleanup(window.close)
        window.show()
        window._show_diferencias()
        window.set_destination("src_git")
        self.assertTrue(
            _wait_until(lambda: "src_git" in window.git_bars)
        )
        APP.processEvents()
        return window

    def _select_git_mode(self, window) -> None:
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("git"))
        APP.processEvents()
        _wait_until(lambda: window.git_bars["src_git"].available)

    def _set_git_filter(self, window, key: str) -> None:
        window.axis_b_box.setCurrentIndex(window.axis_b_box.findData(key))
        window.apply_filters()
        APP.processEvents()

    def test_contextual_toolbar_moves_git_actions_and_expands_commit(self):
        window = self._window()
        git_bar = window.git_bars["src_git"]

        self.assertTrue(window.sync_toolbar_controls.isVisible())
        self.assertFalse(window.git_bar_stack.isVisible())
        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("tracked_modified")
        )
        shared = window.context_label
        sync_text = shared.text()
        sync_font = shared.font()
        sync_alignment = int(shared.alignment())
        sync_object_name = shared.objectName()
        self.assertIn("visibles", sync_text)
        # El contador ya no ocupa espacio en el toolbar: la etiqueta
        # dinámica inferior es la que presenta esa información.
        self.assertFalse(shared.isVisible())
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: git_bar.available))
        self.assertEqual(window.axis_b_box.currentData(), "pendientes")

        self.assertFalse(window.sync_toolbar_controls.isVisible())
        self.assertTrue(window.git_bar_stack.isVisible())
        self.assertTrue(git_bar.fetch_button.isVisible())
        self.assertTrue(git_bar.pull_button.isVisible())
        self.assertTrue(git_bar.push_button.isVisible())
        self.assertTrue(git_bar.commit_button.isVisible())
        self.assertIs(window.context_label, shared)
        self.assertIs(window.visible_counter, shared)
        # La etiqueta de rama/estado Git vive dentro del propio GitBar,
        # no en la toolbar superior compartida.
        git_label = git_bar.context_label
        self.assertEqual(git_label.objectName(), sync_object_name)
        self.assertEqual(git_label.text(), git_bar.status.summary)
        # Ya no se muestra junto a los controles: vive en el pie de página.
        self.assertFalse(git_label.isVisible())
        self.assertIs(git_label.parent(), git_bar)
        self.assertIn(git_bar.status.summary, window.reference_footer.message())
        self.assertFalse(window.search_button.isVisible())
        self.assertTrue(window.filter_button.isVisible())
        toolbar_labels = [
            label.text()
            for label in window.filter_bar.findChildren(QLabel)
        ]
        self.assertIn("Vista", toolbar_labels)
        self.assertIn("Filtro", toolbar_labels)
        self.assertIsNone(window.dest_panel._header_extra)
        self.assertEqual(
            window.findChildren(type(git_bar.fetch_button)).count(
                git_bar.fetch_button
            ),
            1,
        )
        self.assertTrue(git_bar.stage_button.isVisible())
        self.assertTrue(git_bar.unstage_button.isVisible())
        self.assertTrue(git_bar.refresh_button.isVisible())
        self.assertTrue(window.dest_panel.commit_bar.isVisible())
        self.assertFalse(git_bar.commit_compose.isVisible())
        normal_height = git_bar.height()
        tree_y = window.dest_panel.tree.mapTo(
            window, window.dest_panel.tree.rect().topLeft()
        ).y()
        with patch.object(git_bar, "_can_commit", return_value=True):
            git_bar._begin_commit()
        APP.processEvents()
        self.assertTrue(git_bar.commit_compose.isVisible())
        self.assertTrue(git_bar.commit_edit.isVisible())
        # El contenedor adopta la altura real del campo sin superar la
        # fila de commit (altura fija) ni mover el árbol.
        self.assertLessEqual(
            git_bar.height(), window.dest_panel.commit_bar.height()
        )
        self.assertEqual(
            window.dest_panel.tree.mapTo(
                window, window.dest_panel.tree.rect().topLeft()
            ).y(),
            tree_y,
        )
        self.assertFalse(git_bar.fetch_button.isVisible())
        git_bar.cancel_commit()
        APP.processEvents()
        self.assertFalse(git_bar.commit_compose.isVisible())
        self.assertTrue(git_bar.fetch_button.isVisible())

        window.axis_b_box.setCurrentIndex(
            window.axis_b_box.findData("modified_unstaged")
        )
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))
        APP.processEvents()
        self.assertTrue(window.sync_toolbar_controls.isVisible())
        self.assertFalse(window.git_bar_stack.isVisible())
        self.assertEqual(window.axis_b_box.currentData(), "todos")

        self._select_git_mode(window)
        self.assertEqual(window.axis_b_box.currentData(), "modified_unstaged")
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))

    def test_git_view_filters_and_secondary_options(self):
        window = self._window()
        git_index = window.axis_a_box.findData("git")
        self.assertGreaterEqual(git_index, 0)
        self.assertTrue(window.axis_a_box.model().item(git_index).isEnabled())

        self._select_git_mode(window)
        self.assertEqual(window._view_mode, "git")
        self.assertIsNone(window.dev_panel.tree.model())
        self.assertTrue(window.repo_proxy.git_mode)
        self.assertIsNot(window.repo_proxy.sourceModel(), window.tree_model)
        self.assertEqual(window.axis_b_box.currentData(), "pendientes")
        labels = [
            window.axis_b_box.itemText(index)
            for index in range(window.axis_b_box.count())
        ]
        self.assertEqual(
            labels,
            [
                "Todos los estados",
                "Pendientes",
                "Cambios sin preparar",
                "Modificados sin preparar",
                "Preparados",
                "Sin seguimiento",
                "Ignorados",
                "Conflictos",
                "Tracked sin cambios",
            ],
        )
        self.assertTrue(window.filter_button.isVisible())
        self.assertTrue(
            window.axis_a_box.rect().contains(
                window.filter_button.geometry()
            )
        )

        expected = {
            "unstaged_changes": {
                "modified.txt",
                "both.txt",
                "gui/play.sh",
                "practice/term_practice.sh",
                "untracked.txt",
            },
            "modified_unstaged": {
                "modified.txt",
                "both.txt",
                "gui/play.sh",
                "practice/term_practice.sh",
            },
            "staged": {"staged.txt", "both.txt"},
            "untracked": {"untracked.txt"},
            "ignored": {"ignored.txt"},
            "conflicts": {"conflict.txt"},
            "tracked_clean": {
                "clean.txt",
                ".gitignore",
                "addons/other.sh",
                "locale/en.txt",
                "README.md",
            },
        }
        for key, paths in expected.items():
            self._set_git_filter(window, key)
            self.assertEqual(window.axis_b_box.currentData(), key)
            self.assertEqual(_visible_repo_paths(window), paths, key)

        self._set_git_filter(window, "todos")
        visible = _visible_repo_paths(window)
        self.assertIn("clean.txt", visible)
        self.assertIn("modified.txt", visible)
        self.assertIn("staged.txt", visible)
        self.assertIn("both.txt", visible)
        self.assertIn("untracked.txt", visible)
        self.assertIn("ignored.txt", visible)
        self.assertIn("conflict.txt", visible)

    def test_git_view_contextual_directories(self):
        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "modified_unstaged")
        files, directories = _visible_repo_items(window)
        self.assertEqual(
            files,
            {
                "modified.txt",
                "both.txt",
                "gui/play.sh",
                "practice/term_practice.sh",
            },
        )
        self.assertEqual(directories, {"gui", "practice"})
        self.assertNotIn("addons", directories)
        self.assertNotIn("locale", directories)

    def test_git_view_empty_result_message(self):
        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "untracked")
        self.assertFalse(window.dest_panel.empty_label.isVisible())
        window.repo_proxy.set_criteria(axis_b="nonexistent")
        window._update_counter()
        APP.processEvents()
        self.assertTrue(window.dest_panel.empty_label.isVisible())
        self.assertEqual(
            window.dest_panel.empty_label.text(),
            "No hay archivos que coincidan con este filtro",
        )
        self.assertFalse(window.dest_panel.tree.isVisible())

    def test_git_view_colors(self):
        from gipler.gui.theme import load_preference, semantic

        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "todos")
        theme = load_preference()
        untracked_index = _index_for_path(window, "untracked.txt")
        modified_index = _index_for_path(window, "modified.txt")
        self.assertTrue(untracked_index.isValid())
        self.assertTrue(modified_index.isValid())
        untracked_color = window.repo_proxy.data(
            untracked_index, Qt.ForegroundRole
        )
        modified_color = window.repo_proxy.data(
            modified_index, Qt.ForegroundRole
        )
        self.assertEqual(
            untracked_color.name().lower(),
            semantic(theme, "new_in_dev").lower(),
        )
        self.assertEqual(
            modified_color.name().lower(),
            semantic(theme, "modified_in_dev").lower(),
        )

    def test_git_refresh_updates_rows_and_preserves_eligible_selection(self):
        from gipler.gui.theme import load_preference, semantic

        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "todos")
        model = window.git_tree_model
        self.assertIsNotNone(model)
        resets: list[bool] = []
        model.modelAboutToBeReset.connect(lambda: resets.append(True))
        before_paths = sorted(node.path for node in model.file_nodes())
        self.assertEqual(len(before_paths), len(set(before_paths)))
        clean_index = _index_for_path(window, "clean.txt")
        self.assertTrue(clean_index.isValid())
        self.assertIn(
            "Tracked sin cambios",
            window.repo_proxy.data(
                clean_index.siblingAtColumn(1), Qt.DisplayRole
            ),
        )
        _select_commit_paths(window, {"modified.txt", "staged.txt"})
        index_before = subprocess.run(
            ["git", "-C", self.git_repo, "diff", "--cached", "--name-only", "-z"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

        write(os.path.join(self.git_repo, "clean.txt"), "external change\n")
        bar = window.git_bars[window._destination]
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and (item := window._git_files.get("clean.txt")) is not None
                and item.unstaged
            )
        )
        APP.processEvents()

        self.assertIs(window.git_tree_model, model)
        self.assertEqual(resets, [])
        self.assertEqual(
            _selected_commit_paths(window), {"modified.txt", "staged.txt"}
        )
        self.assertIn("clean.txt", _eligible_paths(window))
        # El contador vive únicamente en el pie de página.
        self.assertIn("2 seleccionados", window.reference_footer.message())
        self.assertFalse(hasattr(window.dest_panel, "commit_count_label"))
        clean_index = _index_for_path(window, "clean.txt")
        self.assertTrue(clean_index.isValid())
        self.assertEqual(
            window.repo_proxy.data(
                clean_index.siblingAtColumn(1), Qt.DisplayRole
            ),
            "Modificado · Sin preparar",
        )
        color = window.repo_proxy.data(clean_index, Qt.ForegroundRole)
        self.assertEqual(
            color.name().lower(),
            semantic(load_preference(), "modified_in_dev").lower(),
        )

        write(os.path.join(self.git_repo, "fresh.txt"), "fresh\n")
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and (item := window._git_files.get("fresh.txt")) is not None
                and item.untracked
            )
        )
        APP.processEvents()
        expected_paths = sorted(before_paths + ["fresh.txt"])
        self.assertEqual(len(resets), 1)
        after_add_paths = sorted(node.path for node in model.file_nodes())
        self.assertEqual(after_add_paths, expected_paths)
        self.assertEqual(len(after_add_paths), len(set(after_add_paths)))
        self.assertEqual(
            _selected_commit_paths(window), {"modified.txt", "staged.txt"}
        )
        fresh_index = _index_for_path(window, "fresh.txt")
        self.assertTrue(fresh_index.isValid())
        self.assertEqual(
            window.repo_proxy.data(
                fresh_index.siblingAtColumn(1), Qt.DisplayRole
            ),
            "Nuevo · Sin seguimiento",
        )

        window._refresh_git_eligibility()
        window._refresh_git_eligibility()
        self.assertEqual(len(resets), 1)
        after_paths = sorted(node.path for node in model.file_nodes())
        self.assertEqual(after_paths, expected_paths)
        self.assertEqual(
            _selected_commit_paths(window), {"modified.txt", "staged.txt"}
        )
        clean_index = _index_for_path(window, "clean.txt")
        self.assertEqual(
            window.repo_proxy.data(
                clean_index.siblingAtColumn(1), Qt.DisplayRole
            ),
            "Modificado · Sin preparar",
        )
        fresh_index = _index_for_path(window, "fresh.txt")
        self.assertEqual(
            window.repo_proxy.data(
                fresh_index.siblingAtColumn(1), Qt.DisplayRole
            ),
            "Nuevo · Sin seguimiento",
        )
        index_after = subprocess.run(
            ["git", "-C", self.git_repo, "diff", "--cached", "--name-only", "-z"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(index_after, index_before)

    def test_header_remains_fixed_when_git_filter_is_empty(self):
        window = self._window()
        self._select_git_mode(window)
        header_y = window.dest_panel.header.geometry().y()
        stack_y = window.git_bar_stack.geometry().y()
        window.repo_proxy.set_criteria(axis_b="nonexistent")
        window._update_counter()
        APP.processEvents()
        self.assertEqual(window.dest_panel.header.geometry().y(), header_y)
        self.assertEqual(window.git_bar_stack.geometry().y(), stack_y)
        self.assertTrue(window.dest_panel.empty_label.isVisible())
        self.assertFalse(window.dest_panel.tree.isVisible())

    def test_git_controls_share_one_row_with_select_all(self):
        window = self._window()
        git_bar = window.git_bars["src_git"]
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: git_bar.available))
        self.assertTrue(window.git_toolbar.isVisible())
        self.assertIs(window.git_bar_stack.parent(), window.git_toolbar)
        self.assertIsNone(window.filter_bar.findChild(type(window.git_bar_stack)))
        # La descripción de rama/estado se traslada al pie de página.
        self.assertFalse(git_bar.context_label.isVisible())
        self.assertIn("Git · ", window.reference_footer.message())
        self.assertIn(git_bar.status.summary, window.reference_footer.message())
        for button in (
            git_bar.fetch_button,
            git_bar.pull_button,
            git_bar.push_button,
            git_bar.stage_button,
            git_bar.unstage_button,
            git_bar.commit_button,
            git_bar.refresh_button,
        ):
            self.assertTrue(button.isVisible())

        def y_of(widget):
            return widget.mapTo(window, widget.rect().topLeft()).y()

        def x_range(widget):
            left = widget.mapTo(window, widget.rect().topLeft()).x()
            right = widget.mapTo(window, widget.rect().topRight()).x()
            return left, right

        # Orden vertical: encabezado -> fila única (Seleccionar todos + Git).
        commit_bar = window.dest_panel.commit_bar
        self.assertLess(y_of(window.dest_panel.header_row), y_of(commit_bar))
        self.assertIs(window.git_toolbar.parent(), commit_bar)
        row_top = y_of(commit_bar)
        self.assertGreaterEqual(y_of(window.git_toolbar), row_top)
        self.assertLessEqual(
            y_of(window.git_toolbar), row_top + commit_bar.height()
        )
        self.assertGreaterEqual(
            y_of(window.dest_panel.select_all_commit), row_top
        )

        # Checkbox a la izquierda; controles Git agrupados a la derecha.
        row_left, row_right = x_range(commit_bar)
        checkbox_left, checkbox_right = x_range(
            window.dest_panel.select_all_commit
        )
        stack_left, stack_right = x_range(window.git_bar_stack)
        self.assertEqual(checkbox_left, row_left)
        self.assertGreater(stack_left, checkbox_right)
        self.assertEqual(stack_right, row_right)
        # Comparte el ancho del panel derecho, nunca del izquierdo.
        self.assertEqual(row_left, x_range(window.dest_panel)[0] + 12)
        self.assertGreater(row_left, x_range(window.dev_panel)[1])

        # Sigue al divisor del splitter (se mueve hacia la izquierda).
        total = sum(window.splitter.sizes())
        left = max(120, total // 3)
        window.splitter.setSizes([left, total - left])
        APP.processEvents()
        moved_left, moved_right = x_range(commit_bar)
        self.assertLess(moved_left, row_left)
        self.assertEqual(x_range(window.git_bar_stack)[1], moved_right)
        self.assertGreater(moved_left, x_range(window.dev_panel)[1])

        # Y al redimensionar la ventana.
        window.resize(1100, 700)
        APP.processEvents()
        resized_left, _resized_right = x_range(commit_bar)
        self.assertEqual(
            resized_left, x_range(window.dest_panel)[0] + 12
        )
        self.assertGreater(resized_left, x_range(window.dev_panel)[1])

        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))
        APP.processEvents()
        self.assertFalse(window.git_toolbar.isVisible())
        self.assertFalse(window.git_bar_stack.isVisible())

    def test_git_refresh_reads_current_repository_state(self):
        window = self._window()
        self._select_git_mode(window)
        bar = window.git_bars["src_git"]
        self.assertTrue(_wait_until(lambda: bar.available))
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))
        before_result = window._engine_result
        before_rows = window.rows
        write(os.path.join(self.git_repo, "nuevo-externo.txt"), "nuevo\n")
        bar.refresh_button.click()
        self.assertTrue(_wait_until(
            lambda: "nuevo-externo.txt" in _visible_repo_paths(window)
        ))
        # Git se actualiza sin tocar el análisis de Gipler.
        self.assertIs(window._engine_result, before_result)
        self.assertIs(window.rows, before_rows)

    def test_git_state_refreshes_after_operation_inside_git_view(self):
        window = self._window()
        self._select_git_mode(window)
        bar = window.git_bars["src_git"]
        self.assertTrue(_wait_until(lambda: bar.available))
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))
        write(os.path.join(self.git_repo, "nuevo-operacion.txt"), "x\n")
        # Mismo gancho que invoca el final de una sincronización: no reanaliza
        # Gipler, sólo invalida y refresca Git.
        window._prepare_post_execution_refresh()
        self.assertTrue(_wait_until(
            lambda: "nuevo-operacion.txt" in _visible_repo_paths(window)
        ))

    def test_git_query_error_does_not_show_stale_state(self):
        import shutil

        window = self._window()
        self._select_git_mode(window)
        bar = window.git_bars["src_git"]
        self.assertTrue(_wait_until(lambda: bar.available))
        self.assertTrue(_wait_until(lambda: _visible_repo_paths(window)))
        shutil.rmtree(os.path.join(self.git_repo, ".git"))
        bar.refresh_status()
        self.assertTrue(_wait_until(lambda: not bar.controller.busy))
        APP.processEvents()
        # El error no se oculta tras la lista anterior como si fuera vigente:
        # la vista Git se abandona y se presenta el fallo.
        self.assertIsNone(window.git_tree_model)
        self.assertEqual(window.axis_a_box.currentData(), "todos")
        presentation = bar.observation_presentation
        self.assertIsNotNone(presentation)
        self.assertTrue(getattr(presentation, "code", ""))

    def test_individual_checkbox_updates_footer_counter(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))
        self.assertTrue(_wait_until(lambda: bool(_eligible_paths(window))))
        path = sorted(_eligible_paths(window))[0]
        index = window.repo_proxy.mapToSource(_index_for_path(window, path))
        self.assertTrue(index.isValid())
        self.assertTrue(window.git_tree_model.setData(
            index, Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole
        ))
        APP.processEvents()
        self.assertEqual(_selected_commit_paths(window), {path})
        self.assertIn("1 seleccionados", window.reference_footer.message())
        self.assertTrue(window.git_tree_model.setData(
            index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole
        ))
        APP.processEvents()
        self.assertEqual(_selected_commit_paths(window), set())
        self.assertIn("0 seleccionados", window.reference_footer.message())

    def test_select_all_checkbox_selects_and_clears_every_eligible_file(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))
        self.assertTrue(_wait_until(lambda: bool(_eligible_paths(window))))
        expected = window._visible_eligible_paths()
        check = window.dest_panel.select_all_commit
        self.assertTrue(check.isEnabled())
        check.click()
        APP.processEvents()
        self.assertEqual(_selected_commit_paths(window), expected)
        self.assertEqual(check.checkState(), Qt.CheckState.Checked)
        self.assertIn(
            f"{len(expected)} seleccionados", window.reference_footer.message()
        )
        check.click()
        APP.processEvents()
        self.assertEqual(_selected_commit_paths(window), set())
        self.assertEqual(check.checkState(), Qt.CheckState.Unchecked)
        self.assertIn("0 seleccionados", window.reference_footer.message())

    def test_footer_is_split_under_each_panel(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))

        def x_range(widget):
            left = widget.mapTo(window, QPoint(0, 0)).x()
            right = widget.mapTo(window, widget.rect().topRight()).x()
            return left, right

        # Dos pies independientes, uno bajo cada panel, con la misma altura.
        self.assertIs(window.master_footer.parent(), window.master_pane)
        self.assertIs(window.reference_footer.parent(), window.reference_pane)
        self.assertEqual(
            window.master_footer.height(), window.reference_footer.height()
        )
        master_left, master_right = x_range(window.master_footer)
        reference_left, reference_right = x_range(window.reference_footer)
        panel_left, panel_right = x_range(window.dev_panel)
        dest_left, dest_right = x_range(window.dest_panel)
        self.assertEqual((master_left, master_right), (panel_left, panel_right))
        self.assertEqual(
            (reference_left, reference_right), (dest_left, dest_right)
        )
        # La división inferior coincide con la del splitter superior.
        self.assertEqual(
            reference_left - master_right, dest_left - panel_right
        )

        # En Grid, el maestro declara la no aplicabilidad y la referencia informa.
        self.assertIn("Git", window.master_footer.message())
        self.assertIn("no aplicable", window.master_footer.message())
        self.assertIn("Git · ", window.reference_footer.message())
        self.assertIn("seleccionados", window.reference_footer.message())

        # Al mover el splitter, ambos pies adaptan sus anchuras.
        sizes = window.splitter.sizes()
        window.splitter.setSizes([sizes[0] - 80, sizes[1] + 80])
        APP.processEvents()
        moved_master_right = x_range(window.master_footer)[1]
        moved_reference_left = x_range(window.reference_footer)[0]
        self.assertLess(moved_master_right, master_right)
        self.assertEqual(
            moved_reference_left - moved_master_right,
            x_range(window.dest_panel)[0] - x_range(window.dev_panel)[1],
        )

        # En una vista convencional se conserva la información contextual.
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))
        APP.processEvents()
        self.assertIn("visibles", window.reference_footer.message())

    def test_single_bottom_strip_in_diferencias(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))
        # Una sola franja inferior: la barra global no se superpone.
        self.assertFalse(window.status.isVisible())
        # Los mensajes generales se integran en la zona de referencia.
        window.status.showMessage("mensaje general de prueba")
        self.assertIn(
            "mensaje general de prueba", window.reference_footer.message()
        )
        window._show_inicio()
        APP.processEvents()
        self.assertTrue(window.status.isVisible())

    def test_select_all_label_reflects_the_selection_model(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(_wait_until(lambda: window.git_tree_model is not None))
        self.assertTrue(_wait_until(lambda: bool(_eligible_paths(window))))
        check = window.dest_panel.select_all_commit
        self.assertEqual(check.text(), "Seleccionar todo")

        check.click()
        APP.processEvents()
        self.assertEqual(check.checkState(), Qt.CheckState.Checked)
        self.assertEqual(check.text(), "Deseleccionar todo")

        path = sorted(window._visible_eligible_paths())[0]
        index = window.repo_proxy.mapToSource(_index_for_path(window, path))
        window.git_tree_model.setData(
            index, Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole
        )
        APP.processEvents()
        self.assertEqual(check.text(), "Seleccionar todo")

        check.click()
        APP.processEvents()
        self.assertEqual(check.checkState(), Qt.CheckState.Checked)
        self.assertEqual(check.text(), "Deseleccionar todo")

    def test_splitter_position_survives_every_view(self):
        window = self._window()
        self._select_git_mode(window)
        splitter = window.splitter
        splitter.setSizes([420, 780])
        APP.processEvents()
        splitter.splitterMoved.emit(splitter.sizes()[0], 1)
        APP.processEvents()
        preferred = list(splitter.sizes())
        for key in (
            "excluidos", "indeterminados", "todos", "new_in_dev",
            "identical", "not_comparable", "diferencias", "git",
        ):
            if key in ("excluidos", "indeterminados"):
                window._show_profile_admin(key)
            else:
                window.axis_a_box.setCurrentIndex(
                    window.axis_a_box.findData(key)
                )
            APP.processEvents()
            APP.processEvents()
            self.assertEqual(splitter.sizes(), preferred, key)

    def test_git_bar_hidden_in_normal_views(self):
        window = self._window()
        bar = window.git_bars["src_git"]
        self.assertFalse(window.git_bar_stack.isVisible())
        self.assertFalse(bar.isVisible())
        self.assertFalse(window.dest_panel.commit_bar.isVisible())
        for key in (
            "todos",
            "new_in_dev",
            "modified_in_dev",
            "identical",
            "missing_in_dev",
            "not_comparable",
            "diferencias",
        ):
            window.axis_a_box.setCurrentIndex(
                window.axis_a_box.findData(key)
            )
            window.apply_filters()
            APP.processEvents()
            self.assertFalse(
                window.git_bar_stack.isVisible(), key
            )
            self.assertFalse(bar.isVisible(), key)
            self.assertFalse(
                window.dest_panel.commit_bar.isVisible(), key
            )

    def test_git_bar_visible_in_git_view(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(window.git_bar_stack.isVisible())
        self.assertTrue(window.git_bars["src_git"].isVisible())
        self.assertTrue(window.dest_panel.commit_bar.isVisible())

    def test_git_bar_transition_repeated(self):
        window = self._window()
        for _ in range(3):
            self._select_git_mode(window)
            self.assertTrue(window.git_bar_stack.isVisible())
            window.axis_a_box.setCurrentIndex(
                window.axis_a_box.findData("todos")
            )
            APP.processEvents()
            self.assertFalse(window.git_bar_stack.isVisible())
            self.assertFalse(window.dest_panel.commit_bar.isVisible())

    def test_commit_selection_and_filter_preserved_across_transition(self):
        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "untracked")
        _select_commit_paths(window, {"untracked.txt"})
        window.axis_a_box.setCurrentIndex(
            window.axis_a_box.findData("todos")
        )
        APP.processEvents()
        self.assertFalse(window.git_bar_stack.isVisible())
        self._select_git_mode(window)
        self.assertEqual(window.axis_b_box.currentData(), "untracked")
        self.assertEqual(
            _selected_commit_paths(window), {"untracked.txt"}
        )

    def test_git_bar_hidden_for_non_git_reference(self):
        window = self._window()
        window._show_diferencias()
        window.set_destination("src_plain")
        APP.processEvents()
        self.assertFalse(window.git_bar_stack.isVisible())
        self.assertFalse(window.dest_panel.commit_bar.isVisible())
        git_index = window.axis_a_box.findData("git")
        self.assertFalse(
            window.axis_a_box.model().item(git_index).isEnabled()
        )

    def test_normal_header_has_no_git_empty_space(self):
        window = self._window()
        self.assertFalse(window.git_bar_stack.isVisible())
        self.assertEqual(
            window.dest_panel.header.geometry().height(),
            window.dev_panel.header.geometry().height(),
        )

    def test_git_view_default_pending_filter(self):
        window = self._window()
        self._select_git_mode(window)
        # Vista agregada por defecto: todo cambio aún sin confirmar.
        self.assertEqual(window.axis_b_box.currentData(), "pendientes")
        files, directories = _visible_repo_items(window)
        self.assertEqual(
            files,
            {
                "modified.txt",
                "both.txt",
                "gui/play.sh",
                "practice/term_practice.sh",
                "untracked.txt",
                "staged.txt",
                "conflict.txt",
            },
        )
        # Ignorados y tracked sin cambios quedan fuera.
        self.assertNotIn("ignored.txt", files)
        self.assertNotIn("clean.txt", files)
        self.assertIn("gui", directories)
        self.assertIn("practice", directories)

    def test_git_view_specific_filters_and_restoration(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertEqual(window.axis_b_box.currentData(), "pendientes")
        self._set_git_filter(window, "staged")
        self.assertEqual(
            _visible_repo_paths(window), {"staged.txt", "both.txt"}
        )
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))
        APP.processEvents()
        self.assertEqual(window.axis_b_box.currentData(), "todos")
        self.assertEqual(
            [
                window.axis_b_box.itemText(index)
                for index in range(window.axis_b_box.count())
            ],
            [
                "Todos",
                "Archivos",
                "Directorios",
                "Enlaces simbólicos",
                "Con diferencias de permisos",
                "Con incidencias",
            ],
        )
        self._select_git_mode(window)
        self.assertEqual(window.axis_b_box.currentData(), "staged")

    def test_git_view_uses_only_reference_repository(self):
        window = self._window()
        write(os.path.join(self.plain_dir, "solo-plano.txt"), "plano\n")
        self._select_git_mode(window)
        self.assertEqual(
            window.repo_proxy.repo_root,
            os.path.realpath(self.git_repo),
        )
        self.assertNotIn("solo-plano.txt", _visible_repo_paths(window))
        self.assertIn("modified.txt", _visible_repo_paths(window))

    def test_switch_between_git_and_normal_views(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertEqual(window._view_mode, "git")
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("todos"))
        APP.processEvents()
        self.assertEqual(window._view_mode, "todos")
        self.assertIs(window.dev_panel.tree.model(), window.proxy)
        self.assertFalse(window.repo_proxy.git_mode)
        self.assertIs(window.repo_proxy.sourceModel(), window.tree_model)
        self.assertIsNone(window.git_tree_model)
        self.assertEqual(
            [
                window.axis_b_box.itemText(index)
                for index in range(window.axis_b_box.count())
            ],
            [
                "Todos",
                "Archivos",
                "Directorios",
                "Enlaces simbólicos",
                "Con diferencias de permisos",
                "Con incidencias",
            ],
        )

    def test_reference_without_git_disables_git_mode(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertEqual(window._view_mode, "git")
        window._show_diferencias()
        window.set_destination("src_plain")
        APP.processEvents()
        self.assertEqual(window._view_mode, "diferencias")
        git_index = window.axis_a_box.findData("git")
        self.assertFalse(window.axis_a_box.model().item(git_index).isEnabled())
        self.assertIs(window.dev_panel.tree.model(), window.proxy)
        self.assertFalse(window.repo_proxy.git_mode)

    def test_reference_change_resets_git_state(self):
        window = self._window()
        self._select_git_mode(window)
        window._show_diferencias()
        window.set_destination("src_plain")
        APP.processEvents()
        window._show_diferencias()
        window.set_destination("src_git")
        APP.processEvents()
        self.assertTrue(
            window.axis_a_box.model()
            .item(window.axis_a_box.findData("git"))
            .isEnabled()
        )
        self.assertEqual(window._view_mode, "diferencias")
        self.assertIs(window.repo_proxy.sourceModel(), window.tree_model)
        self._select_git_mode(window)
        self.assertEqual(window._view_mode, "git")
        self.assertIn("modified.txt", _visible_repo_paths(window))

    def test_main_window_has_no_plus_tab(self):
        window = self._window()
        self.assertFalse(hasattr(window, "nav_toolbar"))
        self.assertFalse(window.nav_buttons)
        self.assertFalse(window.admin_buttons)

    def test_git_refresh_consolidates_updates_and_keeps_filter_in_sync(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertEqual(
            window.axis_b_box.currentData(), "pendientes"
        )
        self.assertNotIn("clean.txt", _visible_repo_paths(window))

        write(os.path.join(self.git_repo, "clean.txt"), "external\n")
        bar = window.git_bars[window._destination]
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and (item := window._git_files.get("clean.txt")) is not None
                and item.unstaged
            )
        )
        APP.processEvents()
        self.assertIn("clean.txt", _visible_repo_paths(window))

        calls = Counter()
        original_ui = window._update_commit_ui
        original_counter = window._update_counter
        original_apply = window.repo_proxy.apply

        def update_ui():
            calls["ui"] += 1
            return original_ui()

        def update_counter():
            calls["counter"] += 1
            return original_counter()

        def apply():
            calls["apply"] += 1
            return original_apply()

        window._update_commit_ui = update_ui
        window._update_counter = update_counter
        window.repo_proxy.apply = apply

        window._refresh_git_eligibility()

        self.assertEqual(calls["ui"], 1)
        self.assertEqual(calls["counter"], 1)
        self.assertEqual(calls["apply"], 0)

    def test_async_git_files_payload_avoids_sync_refresh(self):
        window = self._window()
        with patch(
            "gipler.git_integration.git_status_files",
            side_effect=AssertionError("git_status_files síncrono"),
        ):
            self._select_git_mode(window)
            bar = window.git_bars[window._destination]
            self.assertIsNotNone(bar.files)
            bar.refresh_status()
            self.assertTrue(
                _wait_until(
                    lambda: not bar.controller.busy
                    and bar.files is not None
                    and "modified.txt" in window._git_files
                )
            )
        self.assertEqual(bar.files_error, "")
        self.assertEqual(
            {item.path for item in bar.files}, set(window._git_files)
        )

    def test_git_rename_with_unchanged_counts_refreshes_files(self):
        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "todos")
        bar = window.git_bars[window._destination]
        self.assertIsNotNone(bar.files)
        status_before = bar.status
        old = os.path.join(self.git_repo, "untracked.txt")
        new = os.path.join(self.git_repo, "renamed.txt")
        os.rename(old, new)
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and "renamed.txt" in window._git_files
                and "untracked.txt" not in window._git_files
            )
        )
        self.assertEqual(bar.status, status_before)
        self.assertIn("renamed.txt", _visible_repo_paths(window))

    def test_files_error_clears_previous_git_rows(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertTrue(window._git_files)
        window._on_git_files_ready(window._destination, None, None, "error")
        self.assertEqual(window._git_files, {})
        self.assertEqual(window.git_tree_model.file_nodes(), [])

    def test_git_changed_files_expand_nested_ancestors(self):
        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "todos")
        write(os.path.join(self.git_repo, "deep/branch/staged.txt"), "new\n")
        git(self.git_repo, "add", "deep/branch/staged.txt")
        bar = window.git_bars[window._destination]
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and "deep/branch/staged.txt" in window._git_files
            )
        )
        APP.processEvents()
        for path in ("deep", "deep/branch"):
            index = _index_for_path(window, path)
            self.assertTrue(index.isValid(), path)
            self.assertTrue(window.dest_panel.tree.isExpanded(index), path)

    def test_git_refresh_preserves_expansion_without_structural_change(self):
        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "todos")
        gui_index = _index_for_path(window, "gui")
        self.assertTrue(gui_index.isValid())
        window.dest_panel.tree.expand(gui_index)
        APP.processEvents()
        self.assertTrue(window.dest_panel.tree.isExpanded(gui_index))

        write(os.path.join(self.git_repo, "addons/other.sh"), "changed\n")
        bar = window.git_bars[window._destination]
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and (
                    item := window._git_files.get("addons/other.sh")
                ) is not None
                and item.unstaged
            )
        )
        APP.processEvents()
        gui_index = _index_for_path(window, "gui")
        self.assertTrue(window.dest_panel.tree.isExpanded(gui_index))


if __name__ == "__main__":
    unittest.main()

class GitCommitViewTests(unittest.TestCase):
    """Flujo de commit visual en Vista Git, sin conflictos de merge."""

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.home.name
        self.addCleanup(self._restore_home)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = os.path.join(self.tmp.name, "work")
        self.git_repo = os.path.join(self.tmp.name, "git-repo")
        self.plain_dir = os.path.join(self.tmp.name, "plain")
        os.makedirs(self.work)
        os.makedirs(self.plain_dir)
        self._make_git_repo()
        self.profile = create_profile("Commit Git", self.work)
        self.profile.sources = [
            Source(
                id="src_git",
                name="Repo Git",
                root=self.git_repo,
                order=0,
                acts_as_destination=True,
                sync_destination=self.git_repo,
                sync_enabled=True,
            ),
            Source(
                id="src_plain",
                name="Plano",
                root=self.plain_dir,
                order=1,
                acts_as_destination=True,
                sync_destination=self.plain_dir,
                sync_enabled=True,
            ),
        ]
        for source in self.profile.sources:
            source.baseline = capture_source_baseline(self.work, source.root)
        save_profile(self.profile)

    def _restore_home(self):
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home

    def _make_git_repo(self) -> None:
        repo = make_repo(self.tmp.name, "git-repo")
        for name in ("clean.txt", "modified.txt", "staged.txt", "both.txt"):
            write(os.path.join(repo, name), "base\n")
        write(os.path.join(repo, "gui/play.sh"), "base\n")
        write(os.path.join(repo, "practice/term_practice.sh"), "base\n")
        write(os.path.join(repo, "addons/other.sh"), "base\n")
        write(os.path.join(repo, "locale/en.txt"), "base\n")
        write(os.path.join(repo, "README.md"), "base\n")
        write(os.path.join(repo, ".gitignore"), "ignored.txt\n")
        git(repo, "add", ".")
        commit_all(repo, "base")
        write(os.path.join(repo, "modified.txt"), "unstaged\n")
        write(os.path.join(repo, "gui/play.sh"), "unstaged\n")
        write(os.path.join(repo, "practice/term_practice.sh"), "unstaged\n")
        write(os.path.join(repo, "staged.txt"), "staged\n")
        git(repo, "add", "staged.txt")
        write(os.path.join(repo, "both.txt"), "staged\n")
        git(repo, "add", "both.txt")
        write(os.path.join(repo, "both.txt"), "unstaged again\n")
        write(os.path.join(repo, "untracked.txt"), "new\n")
        write(os.path.join(repo, "ignored.txt"), "ignored\n")
        self.git_repo = repo

    def _window(self):
        window = GiplerWindow(profile=load_profile(self.profile.id))
        self.addCleanup(window.close)
        window.show()
        window._show_diferencias()
        window.set_destination("src_git")
        self.assertTrue(
            _wait_until(lambda: "src_git" in window.git_bars)
        )
        APP.processEvents()
        return window

    def _select_git_mode(self, window) -> None:
        window.axis_a_box.setCurrentIndex(window.axis_a_box.findData("git"))
        APP.processEvents()
        _wait_until(lambda: window.git_bars["src_git"].available)

    def _set_git_filter(self, window, key: str) -> None:
        window.axis_b_box.setCurrentIndex(window.axis_b_box.findData(key))
        window.apply_filters()
        APP.processEvents()

    def test_commit_selection_individual_and_select_all(self):
        window = self._window()
        self._select_git_mode(window)
        self.assertEqual(
            _eligible_paths(window),
            {
                "modified.txt",
                "staged.txt",
                "both.txt",
                "gui/play.sh",
                "practice/term_practice.sh",
                "untracked.txt",
            },
        )
        self.assertEqual(_selected_commit_paths(window), set())
        bar = window.git_bars[window._destination]
        self.assertFalse(bar.stage_button.isEnabled())
        self.assertFalse(bar.unstage_button.isEnabled())
        self.assertTrue(window.dest_panel.select_all_commit.isEnabled())
        self.assertEqual(
            window.dest_panel.select_all_commit.checkState(),
            Qt.CheckState.Unchecked,
        )

        _select_commit_paths(window, {"modified.txt"})
        self.assertEqual(_selected_commit_paths(window), {"modified.txt"})
        self.assertTrue(bar.stage_button.isEnabled())
        self.assertFalse(bar.unstage_button.isEnabled())
        self.assertIn("1 seleccionados", window.reference_footer.message())
        self.assertEqual(
            window.dest_panel.select_all_commit.checkState(),
            Qt.CheckState.PartiallyChecked,
        )

        _select_commit_paths(window, {"untracked.txt"})
        self.assertEqual(
            _selected_commit_paths(window),
            {"modified.txt", "untracked.txt"},
        )
        self.assertEqual(
            window.dest_panel.select_all_commit.checkState(),
            Qt.CheckState.PartiallyChecked,
        )

        window._on_select_all_commit_changed(2)
        self.assertEqual(
            _selected_commit_paths(window),
            {
                "modified.txt",
                "both.txt",
                "gui/play.sh",
                "practice/term_practice.sh",
                "untracked.txt",
                # La vista Pendientes conserva lo preparado hasta el commit.
                "staged.txt",
            },
        )
        self.assertEqual(
            window.dest_panel.select_all_commit.checkState(),
            Qt.CheckState.Checked,
        )

        window._on_select_all_commit_changed(0)
        self.assertEqual(_selected_commit_paths(window), set())
        self.assertFalse(bar.stage_button.isEnabled())
        self.assertFalse(bar.unstage_button.isEnabled())
        self.assertEqual(
            window.dest_panel.select_all_commit.checkState(),
            Qt.CheckState.Unchecked,
        )

    def test_commit_selection_excludes_non_eligible_states(self):
        window = self._window()
        self._select_git_mode(window)
        eligible = _eligible_paths(window)
        self.assertIn("staged.txt", eligible)
        self.assertIn("both.txt", eligible)
        for path in ("clean.txt", "ignored.txt", "conflict.txt"):
            self.assertNotIn(path, eligible)

    def test_commit_selection_no_eligible_files(self):
        window = self._window()
        self._select_git_mode(window)
        window.git_tree_model.clear_commit_selection()
        self._set_git_filter(window, "ignored")
        window._update_commit_ui()
        self.assertEqual(window._visible_eligible_paths(), set())
        self.assertFalse(window.dest_panel.select_all_commit.isEnabled())
        bar = window.git_bars[window._destination]
        self.assertFalse(bar.stage_button.isEnabled())
        self.assertFalse(bar.unstage_button.isEnabled())

    def test_commit_uses_entire_staged_index(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt"})
        self.assertTrue(_stage_selection(window))
        _start_commit(window, "indice completo")
        self.assertTrue(_wait_commit_finished(window))
        self.assertTrue(window._git_files["modified.txt"].tracked_clean)
        self.assertTrue(window._git_files["staged.txt"].tracked_clean)
        self.assertEqual(_selected_commit_paths(window), set())
        bar = window.git_bars[window._destination]
        self.assertFalse(bar.commit_compose.isVisible())

    def test_commit_includes_staged_outside_selection(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt"})
        self.assertTrue(_stage_selection(window))
        _start_commit(window, "incluir preparados")
        self.assertTrue(_wait_commit_finished(window))
        self.assertTrue(window._git_files["modified.txt"].tracked_clean)
        self.assertTrue(window._git_files["staged.txt"].tracked_clean)

    def test_commit_composition_escape_cancels_without_changing_index(self):
        window = self._window()
        self._select_git_mode(window)
        bar = window.git_bars[window._destination]
        staged_before = subprocess.run(
            ["git", "-C", self.git_repo, "diff", "--cached", "--name-only", "-z"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        bar._begin_commit()
        bar.commit_edit.setText("mensaje que no debe confirmarse")
        QTest.keyClick(bar.commit_edit, Qt.Key.Key_Escape)
        self.assertFalse(bar.commit_compose.isVisible())
        self.assertEqual(bar.commit_edit.text(), "")
        self.assertTrue(bar.fetch_button.isVisible())
        staged_after = subprocess.run(
            ["git", "-C", self.git_repo, "diff", "--cached", "--name-only", "-z"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(staged_before, staged_after)

    def test_unstage_selected_file_keeps_worktree_changes(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"staged.txt"})
        bar = window.git_bars[window._destination]
        self.assertTrue(bar.unstage_button.isEnabled())
        window._on_git_unstage_requested()
        self.assertTrue(_wait_until(lambda: not bar.controller.busy))
        item = window._git_files["staged.txt"]
        self.assertFalse(item.staged)
        self.assertTrue(item.unstaged)
        with open(os.path.join(self.git_repo, "staged.txt"), encoding="utf-8") as file:
            self.assertEqual(file.read(), "staged\n")

    def test_commit_untracked_and_modified_together(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt", "untracked.txt"})
        self.assertTrue(_stage_selection(window))
        _start_commit(window, "mod y untracked")
        self.assertTrue(_wait_commit_finished(window))
        self.assertTrue(window._git_files["modified.txt"].tracked_clean)
        self.assertTrue(window._git_files["untracked.txt"].tracked_clean)

    def test_commit_with_staged_and_unstaged_changes(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"both.txt"})
        self.assertTrue(_stage_selection(window))
        _start_commit(window, "contenido completo")
        self.assertTrue(_wait_commit_finished(window))
        self.assertTrue(window._git_files["both.txt"].tracked_clean)

    def test_commit_empty_message_is_rejected(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt"})
        bar = window.git_bars[window._destination]
        bar._begin_commit()
        bar.commit_edit.setText("")
        bar._confirm_commit()
        self.assertIn(
            "no puede estar vacío",
            bar.commit_edit.toolTip(),
        )
        self.assertIn(
            "C0504D",
            bar.commit_edit.styleSheet(),
        )
        self.assertTrue(bar.commit_compose.isVisible())
        self.assertEqual(
            _selected_commit_paths(window), {"modified.txt"}
        )

    def test_commit_error_preserves_message(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt"})
        bar = window.git_bars[window._destination]
        bar._begin_commit()
        bar.commit_edit.setText("mensaje conservado")
        bar._on_operation_finished(
            GitOperationResult(
                kind="commit",
                repository=self.git_repo,
                ok=False,
                message="Error simulado",
            )
        )
        self.assertEqual(bar.commit_edit.text(), "mensaje conservado")
        self.assertIn("Error simulado", bar.commit_edit.toolTip())
        self.assertIn("C0504D", bar.commit_edit.styleSheet())
        self.assertTrue(bar.commit_compose.isVisible())

    def test_commit_selection_is_independent_of_sync_selection(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt"})
        self.assertEqual(window.selection_ctrl.keys, set())
        self.assertEqual(window.tree_model.checked_keys, set())

    def test_git_refresh_shows_conflict_and_keeps_eligible_selection(self):
        from gipler.gui.theme import load_preference, semantic

        window = self._window()
        self._select_git_mode(window)
        self._set_git_filter(window, "todos")
        model = window.git_tree_model
        repo = self.git_repo
        commit_all(repo, "local base")
        main = subprocess.run(
            ["git", "-C", repo, "symbolic-ref", "--short", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        git(repo, "checkout", "-qb", "feature")
        write(os.path.join(repo, "modified.txt"), "feature change\n")
        commit_all(repo, "feature change")
        git(repo, "checkout", "-q", main)
        write(os.path.join(repo, "modified.txt"), "main change\n")
        commit_all(repo, "main change")
        write(os.path.join(repo, "keep.txt"), "keep me\n")

        bar = window.git_bars[window._destination]
        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and (item := window._git_files.get("keep.txt")) is not None
                and item.untracked
            )
        )
        window.git_tree_model.add_commit_paths(
            {"modified.txt", "keep.txt"}
        )
        merge = subprocess.run(
            ["git", "-C", repo, "merge", "feature"],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(merge.returncode, 0)
        index_before = subprocess.run(
            ["git", "-C", repo, "diff", "--cached", "--name-only", "-z"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

        bar.refresh_status()
        self.assertTrue(
            _wait_until(
                lambda: not bar.controller.busy
                and bar.status is not None
                and bar.status.unmerged == 1
                and (item := window._git_files.get("modified.txt")) is not None
                and item.conflict
            )
        )
        APP.processEvents()

        self.assertIs(window.git_tree_model, model)
        self.assertNotIn(
            "modified.txt", window.git_tree_model.commit_selected
        )
        self.assertIn("keep.txt", window.git_tree_model.commit_selected)
        self.assertNotIn("modified.txt", _eligible_paths(window))
        self.assertIn("keep.txt", _eligible_paths(window))
        conflict_index = _index_for_path(window, "modified.txt")
        self.assertTrue(conflict_index.isValid())
        self.assertEqual(
            window.repo_proxy.data(
                conflict_index.siblingAtColumn(1), Qt.DisplayRole
            ),
            "Conflicto",
        )
        conflict_color = window.repo_proxy.data(
            conflict_index, Qt.ForegroundRole
        )
        self.assertEqual(
            conflict_color.name().lower(),
            semantic(load_preference(), "ambiguous").lower(),
        )
        self.assertFalse(bar.commit_button.isEnabled())
        self.assertFalse(bar.stage_button.isEnabled())
        self.assertFalse(bar.unstage_button.isEnabled())
        self.assertIn("conflictos", bar.commit_button.toolTip())
        self.assertIn("1 seleccionados", window.reference_footer.message())
        paths = [node.path for node in model.file_nodes()]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(paths), len(window._git_files))

        window._refresh_git_eligibility()
        self.assertIs(window.git_tree_model, model)
        self.assertIn("keep.txt", window.git_tree_model.commit_selected)
        conflict_index = _index_for_path(window, "modified.txt")
        self.assertEqual(
            window.repo_proxy.data(
                conflict_index.siblingAtColumn(1), Qt.DisplayRole
            ),
            "Conflicto",
        )
        index_after = subprocess.run(
            ["git", "-C", repo, "diff", "--cached", "--name-only", "-z"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(index_after, index_before)

    def test_commit_does_not_push_automatically(self):
        window = self._window()
        self._select_git_mode(window)
        _select_commit_paths(window, {"modified.txt"})
        self.assertTrue(_stage_selection(window))
        _start_commit(window, "sin push")
        self.assertTrue(_wait_commit_finished(window))
        bar = window.git_bars[window._destination]
        self.assertFalse(bar.controller.busy)
        self.assertNotEqual(bar.controller._purpose, "push")


def _optimization_row(path: str, statuses=()):
    return SimpleNamespace(
        path=path,
        destination="src",
        axis_a="identical",
        axis_b="Sin cambios",
        incidences=[],
        owner="git",
        git_statuses=frozenset(statuses),
        git_change="",
        git_stage="",
    )


def _changed_paths(model, changes):
    def record(top, bottom, _roles):
        changes.append(
            (top.internalPointer().path, bottom.internalPointer().path)
        )

    model.dataChanged.connect(record)


class GitModelOptimizationTests(unittest.TestCase):
    def test_eligibility_notifies_only_changed_paths_and_prunes_selection(self):
        rows = [
            _optimization_row("d/a.txt", {"modified_unstaged"}),
            _optimization_row("d/b.txt", {"modified_unstaged"}),
            _optimization_row("d/c.txt", {"untracked"}),
            _optimization_row("e/f.txt", {"modified_unstaged"}),
        ]
        model = ComparisonTreeModel(rows, "src")
        model.commit_mode = True
        model.commit_eligible = {"d/a.txt", "d/b.txt", "d/c.txt"}
        model.commit_selected = {"d/a.txt", "d/b.txt"}
        changes = []
        selections = []
        _changed_paths(model, changes)
        model.commit_selection_changed.connect(
            lambda paths: selections.append(set(paths))
        )

        model.set_commit_eligible(
            {"d/b.txt", "d/c.txt", "e/f.txt"}
        )

        self.assertEqual(
            {path for pair in changes for path in pair},
            {"d/a.txt", "e/f.txt"},
        )
        self.assertEqual(model.commit_selected, {"d/b.txt"})
        self.assertEqual(selections, [{"d/b.txt"}])

    def test_eligibility_groups_contiguous_siblings(self):
        rows = [
            _optimization_row("d/a.txt"),
            _optimization_row("d/b.txt"),
            _optimization_row("e/c.txt"),
        ]
        model = ComparisonTreeModel(rows, "src")
        model.commit_mode = True
        changes = []
        _changed_paths(model, changes)

        model.set_commit_eligible({"d/a.txt", "d/b.txt"})

        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0], ("d/a.txt", "d/b.txt"))

    def test_add_and_remove_only_notify_affected_paths(self):
        rows = [
            _optimization_row("d/a.txt", {"modified_unstaged"}),
            _optimization_row("d/b.txt", {"modified_unstaged"}),
            _optimization_row("d/c.txt", {"modified_unstaged"}),
        ]
        model = ComparisonTreeModel(rows, "src")
        model.commit_mode = True
        model.commit_eligible = {"d/a.txt", "d/b.txt", "d/c.txt"}
        changes = []
        selections = []
        _changed_paths(model, changes)
        model.commit_selection_changed.connect(
            lambda paths: selections.append(set(paths))
        )

        model.add_commit_paths({"d/a.txt", "d/b.txt"})
        self.assertEqual(changes, [("d/a.txt", "d/b.txt")])
        self.assertEqual(model.commit_selected, {"d/a.txt", "d/b.txt"})
        self.assertEqual(selections[-1], {"d/a.txt", "d/b.txt"})

        changes.clear()
        model.remove_commit_paths({"d/a.txt"})
        self.assertEqual(changes, [("d/a.txt", "d/a.txt")])
        self.assertEqual(model.commit_selected, {"d/b.txt"})
        self.assertEqual(selections[-1], {"d/b.txt"})

        changes.clear()
        selections.clear()
        model.add_commit_paths({"d/b.txt"})
        model.remove_commit_paths({"d/c.txt"})
        self.assertEqual(changes, [])
        self.assertEqual(selections, [])

    def test_clear_empty_selection_does_not_notify(self):
        model = ComparisonTreeModel(
            [_optimization_row("d/a.txt")], "src"
        )
        model.commit_mode = True
        model.commit_eligible = {"d/a.txt"}
        changes = []
        selections = []
        _changed_paths(model, changes)
        model.commit_selection_changed.connect(selections.append)

        model.clear_commit_selection()

        self.assertEqual(changes, [])
        self.assertEqual(selections, [])

    def test_filter_apply_is_noop_when_criteria_do_not_change(self):
        class CountingFilter(FilterModel):
            def __init__(self):
                self.invalidations = 0
                super().__init__()

            def invalidateFilter(self):
                self.invalidations += 1
                return super().invalidateFilter()

        rows = [
            _optimization_row("a.txt", {"modified_unstaged"}),
            _optimization_row("b.txt"),
        ]
        model = ComparisonTreeModel(rows, "src")
        proxy = CountingFilter()
        proxy.git_mode = True
        proxy.setSourceModel(model)
        proxy.set_criteria(axis_b="unstaged_changes")
        self.assertEqual(proxy.invalidations, 1)
        self.assertEqual(visible_file_count(proxy), 1)

        proxy.set_criteria(axis_b="unstaged_changes")
        proxy.apply()
        self.assertEqual(proxy.invalidations, 1)

        proxy.set_criteria(axis_b="unstaged_changes", search="a")
        self.assertEqual(proxy.invalidations, 2)

"""GUI regressions for analysis activity indicators."""
import os
import tempfile
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from gipler.report import Row
from gipler_engine.contracts.results import TaskState
from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _row(path, axis_a="new_in_dev", destination="principal"):
    return Row(path, "núcleo", destination, axis_a, "untracked", [])


class AnalysisActivityIndicatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.window, self.patcher = make_profile_window(
            self.tmp.name,
            [_row("file.txt")],
            work_files={"file.txt": "file"},
        )
        self.addCleanup(self.patcher.stop)
        self.addCleanup(self.window.close)

    def test_activity_toggles_global_and_local_indicators(self):
        window = self.window
        window._set_analysis_activity(True)
        self.assertTrue(window._activity_timer.isActive())
        self.assertFalse(window.analysis_activity.isHidden())
        for panel in (window.dev_panel, window.dest_panel):
            self.assertFalse(panel.busy_widget.isHidden())
            self.assertTrue(panel.tree.isHidden())
            self.assertEqual(panel.busy_widget.label.text(), "Analizando contenido…")
            self.assertTrue(panel.busy_widget.label.font().italic())

        window._set_analysis_activity(False)
        self.assertFalse(window._activity_timer.isActive())
        self.assertTrue(window.analysis_activity.isHidden())
        for panel in (window.dev_panel, window.dest_panel):
            self.assertTrue(panel.busy_widget.isHidden())

    def test_startup_widgets_are_not_transient_toplevel_windows(self):
        window = self.window
        widgets = [
            window.inicio_panel.copy_empty_label,
            window.dev_panel.folder_icon,
            window.dev_panel.title_label,
            window.dest_panel.folder_icon,
            window.dest_panel.title_label,
        ]
        for page in window._profile_admin_pages.values():
            widgets.extend(
                (
                    page.search,
                    page.list,
                    page.empty_label,
                    page.action_row,
                    page.restore_button,
                    page.rule_button,
                    page.preview_migration_button,
                    page.engine_add_button,
                    page.engine_remove_button,
                )
            )
        for widget in widgets:
            self.assertFalse(
                widget.isWindow(),
                f"{type(widget).__name__} quedó como ventana temporal",
            )

    def test_home_busy_keeps_toolbar_and_hides_rows(self):
        window = self.window
        window.show()
        app.processEvents()
        panel = window.inicio_panel
        window._set_analysis_activity(True)
        self.assertFalse(panel.selectors.isHidden())
        self.assertTrue(panel.list.isHidden())
        self.assertFalse(panel.busy_widget.isHidden())
        self.assertTrue(panel.empty_state_box.isHidden())
        self.assertTrue(panel.selection_tools.isHidden())
        self.assertTrue(panel.file_section.isHidden())
        self.assertTrue(panel.copy_section.isHidden())
        self.assertEqual(panel.list.count(), 0)
        self.assertFalse(panel.empty_state.text() == "")
        window._set_analysis_activity(False)
        self.assertFalse(panel.selectors.isHidden())
        self.assertFalse(panel.list.isHidden())
        self.assertTrue(panel.busy_widget.isHidden())

    def test_busy_before_show_keeps_right_panel_visible(self):
        window = self.window
        panel = window.inicio_panel
        window._set_analysis_activity(True)
        window.show()
        app.processEvents()
        sizes = panel._panel_splitter.sizes()
        self.assertEqual(len(sizes), 2)
        self.assertGreater(sizes[1], 0)
        self.assertFalse(panel.workspace_identity_row.isHidden())
        self.assertFalse(panel.status_header.isHidden())
        self.assertTrue(panel.file_section.isHidden())
        self.assertTrue(panel.copy_section.isHidden())

    def test_incomplete_analysis_keeps_detail_panels_hidden(self):
        window = self.window
        panel = window.inicio_panel
        panel.set_analysis_completed(False)
        window._set_analysis_activity(True)
        self.assertTrue(panel.file_section.isHidden())
        self.assertTrue(panel.copy_section.isHidden())
        window._set_analysis_activity(False)
        self.assertTrue(panel.file_section.isHidden())
        self.assertTrue(panel.copy_section.isHidden())
        self.assertFalse(panel.status_header.isHidden())

    def test_home_empty_state_keeps_toolbar_visible(self):
        panel = self.window.inicio_panel
        panel.set_empty_message("Sin archivos en esta vista", "search")
        panel.set_empty_state(True)
        self.assertFalse(panel.selectors.isHidden())
        self.assertFalse(panel.empty_state_box.isHidden())
        self.assertEqual(panel.empty_state.text(), "Sin archivos en esta vista")
        panel.set_empty_state(False)
        self.assertFalse(panel.selectors.isHidden())

    def test_status_and_cancel_control_activity(self):
        window = self.window
        window._on_engine_status(
            SimpleNamespace(
                state=TaskState.RUNNING,
                validity=None,
                freshness=None,
                message="",
            )
        )
        self.assertTrue(window._analysis_activity_active)
        self.assertTrue(window._activity_timer.isActive())
        window._on_engine_cancelled(None)
        self.assertFalse(window._analysis_activity_active)
        self.assertFalse(window._activity_timer.isActive())
        self.assertTrue(window.analysis_activity.isHidden())

    def test_busy_overlay_restores_previous_empty_state(self):
        panel = self.window.dev_panel
        panel.set_empty_message("Sin resultados")
        panel.set_analysis_busy(True)
        self.assertTrue(panel.empty_label.isHidden())
        panel.set_analysis_busy(False)
        self.assertFalse(panel.empty_label.isHidden())
        self.assertEqual(panel.empty_label.text(), "Sin resultados")

    def test_inactive_spinner_does_not_advance(self):
        window = self.window
        spinner = window.dev_panel.busy_widget.spinner
        window._set_analysis_activity(True)
        phase = spinner._phase
        window._advance_analysis_activity()
        self.assertNotEqual(spinner._phase, phase)
        window._set_analysis_activity(False)
        phase = spinner._phase
        window._advance_analysis_activity()
        self.assertEqual(spinner._phase, phase)


if __name__ == "__main__":
    unittest.main()

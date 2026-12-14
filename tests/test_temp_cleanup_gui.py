"""GUI de recuperación manual de temporales huérfanos (AUD-016)."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from gipler.copy_engine import _temp_marker_name
from gipler.gui.main_window import GiplerWindow
from gipler.gui.temp_cleanup_dialog import TempCleanupReportDialog
from gipler.profile import create_profile
from gipler.temp_cleanup import CleanupReport

APP = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


class _FakeReportDialog:
    instances: list["_FakeReportDialog"] = []

    def __init__(self, report, directory, parent=None):
        self.report = report
        self.directory = directory
        _FakeReportDialog.instances.append(self)

    def exec(self):
        return QDialog.Accepted


class TempCleanupGuiTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.home.name
        self.addCleanup(self._restore_home)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = os.path.join(self.tmp.name, "work")
        self.target = os.path.join(self.tmp.name, "target")
        os.makedirs(self.work)
        os.makedirs(self.target)
        self.profile = create_profile("Temporales", self.work)
        self.window = GiplerWindow(profile=self.profile)
        self.addCleanup(self.window.close)
        _FakeReportDialog.instances = []

    def _restore_home(self):
        if self.old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self.old_home

    def _orphan(self) -> tuple[str, str]:
        token = secrets.token_hex(16)
        temp_name = f".gipler-tmp-1234-{token}"
        marker_name = _temp_marker_name(token)
        temp_path = os.path.join(self.target, temp_name)
        with open(temp_path, "wb") as file:
            file.write(b"TEMP")
        stat_data = os.stat(temp_path)
        marker = {
            "version": 1,
            "token": token,
            "temp": temp_name,
            "device": stat_data.st_dev,
            "inode": stat_data.st_ino,
            "pid": 1234,
        }
        with open(
            os.path.join(self.target, marker_name), "w", encoding="utf-8"
        ) as file:
            json.dump(marker, file)
        return temp_name, marker_name

    def test_maintenance_action_is_available(self):
        menu = self.window._settings_menu()
        maintenance = next(
            action.menu()
            for action in menu.actions()
            if action.text() == "Mantenimiento"
        )
        labels = {action.text() for action in maintenance.actions()}
        self.assertIn("Recuperar temporales huérfanos", labels)

    def test_cancel_directory_selection_does_not_execute(self):
        with patch(
            "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
            return_value="",
        ), patch.object(
            self.window, "_start_temp_cleanup"
        ) as start:
            self.window._recover_orphan_temporaries()
        start.assert_not_called()

    def test_confirmation_can_cancel_before_execution(self):
        with patch(
            "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
            return_value=self.target,
        ), patch(
            "PySide6.QtWidgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ), patch.object(
            self.window, "_start_temp_cleanup"
        ) as start:
            self.window._recover_orphan_temporaries()
        start.assert_not_called()

    def test_confirmation_explains_scope_and_limitations(self):
        questions = []
        with patch(
            "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
            return_value=self.target,
        ), patch(
            "PySide6.QtWidgets.QMessageBox.question",
            side_effect=lambda *args, **kwargs: (
                questions.append(args) or QMessageBox.StandardButton.No
            ),
        ):
            self.window._recover_orphan_temporaries()
        self.assertEqual(len(questions), 1)
        text = questions[0][2]
        self.assertIn(self.target, text)
        self.assertIn("temporales", text)
        self.assertIn("propiedad", text)
        self.assertIn("lock", text)
        self.assertIn("subdirectorios", text)

    def test_recovery_runs_off_gui_thread_and_reports(self):
        temp_name, marker_name = self._orphan()
        thread_ids = []

        def fake_cleanup(directory):
            thread_ids.append(threading.get_ident())
            return CleanupReport(recovered=(temp_name,))

        with patch(
            "gipler.gui.workers.temp_cleanup_worker.cleanup_orphan_temporaries",
            side_effect=fake_cleanup,
        ), patch(
            "gipler.gui.temp_cleanup_dialog.TempCleanupReportDialog",
            _FakeReportDialog,
        ):
            self.window._start_temp_cleanup(self.target)
            self.assertTrue(
                _wait_until(lambda: not self.window._temp_cleanup_active)
            )
        self.assertEqual(len(thread_ids), 1)
        self.assertNotEqual(thread_ids[0], threading.get_ident())
        self.assertEqual(len(_FakeReportDialog.instances), 1)
        self.assertEqual(
            _FakeReportDialog.instances[0].report.recovered, (temp_name,)
        )
        self.assertEqual(_FakeReportDialog.instances[0].directory, self.target)

    def test_real_recovery_removes_orphan_through_gui(self):
        temp_name, marker_name = self._orphan()
        with patch(
            "gipler.gui.temp_cleanup_dialog.TempCleanupReportDialog",
            _FakeReportDialog,
        ):
            self.window._start_temp_cleanup(self.target)
            self.assertTrue(
                _wait_until(lambda: not self.window._temp_cleanup_active)
            )
        self.assertFalse(os.path.exists(os.path.join(self.target, temp_name)))
        self.assertFalse(os.path.exists(os.path.join(self.target, marker_name)))
        self.assertEqual(
            _FakeReportDialog.instances[0].report.recovered, (temp_name,)
        )

    def test_worker_failure_is_reported(self):
        criticals = []
        with patch(
            "gipler.gui.workers.temp_cleanup_worker.cleanup_orphan_temporaries",
            side_effect=RuntimeError("fallo simulado"),
        ), patch(
            "PySide6.QtWidgets.QMessageBox.critical",
            side_effect=lambda *args, **kwargs: criticals.append(args),
        ):
            self.window._start_temp_cleanup(self.target)
            self.assertTrue(
                _wait_until(lambda: not self.window._temp_cleanup_active)
            )
        self.assertEqual(len(criticals), 1)
        self.assertIn("fallo simulado", criticals[0][2])

    def test_simultaneous_recovery_is_blocked(self):
        self.window._temp_cleanup_active = True
        with patch(
            "PySide6.QtWidgets.QFileDialog.getExistingDirectory",
            side_effect=AssertionError("no debe seleccionar directorio"),
        ):
            self.window._recover_orphan_temporaries()
        self.window._temp_cleanup_active = False

    def test_empty_directory_reports_all_categories_empty(self):
        with patch(
            "gipler.gui.workers.temp_cleanup_worker.cleanup_orphan_temporaries",
            return_value=CleanupReport(),
        ), patch(
            "gipler.gui.temp_cleanup_dialog.TempCleanupReportDialog",
            _FakeReportDialog,
        ):
            self.window._start_temp_cleanup(self.target)
            self.assertTrue(
                _wait_until(lambda: not self.window._temp_cleanup_active)
            )
        report = _FakeReportDialog.instances[0].report
        self.assertEqual(report.recovered, ())
        self.assertEqual(report.active, ())
        self.assertEqual(report.foreign, ())
        self.assertEqual(report.invalid_markers, ())
        self.assertEqual(report.ambiguous, ())
        self.assertEqual(report.errors, ())

    def test_report_dialog_shows_all_categories_and_errors(self):
        report = CleanupReport(
            recovered=("tmp-ok",),
            active=("tmp-active",),
            foreign=("foreign.txt",),
            invalid_markers=("owner-bad.json",),
            ambiguous=("tmp-ambiguous",),
            errors=(("tmp-error", "permiso denegado"),),
        )
        dialog = TempCleanupReportDialog(report, "/tmp/ejemplo")
        self.addCleanup(dialog.close)
        text = dialog.details.toPlainText()
        self.assertIn("Recuperados (1)", text)
        self.assertIn("Activos conservados (1)", text)
        self.assertIn("Archivos ajenos conservados (1)", text)
        self.assertIn("Marcadores inválidos conservados (1)", text)
        self.assertIn("Casos ambiguos conservados (1)", text)
        self.assertIn("Errores (1)", text)
        self.assertIn("tmp-error: permiso denegado", text)
        self.assertIn("tmp-ok", text)
        self.assertIn("tmp-active", text)
        self.assertIn("foreign.txt", text)

    def test_close_is_blocked_while_recovery_is_active(self):
        self.window._temp_cleanup_active = True
        event = QCloseEvent()
        self.window.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.window._temp_cleanup_active = False

    def test_thread_resources_are_released_after_completion(self):
        with patch(
            "gipler.gui.workers.temp_cleanup_worker.cleanup_orphan_temporaries",
            return_value=CleanupReport(),
        ), patch(
            "gipler.gui.temp_cleanup_dialog.TempCleanupReportDialog",
            _FakeReportDialog,
        ):
            self.window._start_temp_cleanup(self.target)
            self.assertTrue(
                _wait_until(
                    lambda: not self.window._temp_cleanup_active
                    and self.window._temp_cleanup_thread is None
                )
            )
        self.assertIsNone(self.window._temp_cleanup_worker)


if __name__ == "__main__":
    unittest.main()

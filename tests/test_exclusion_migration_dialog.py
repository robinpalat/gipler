"""Diálogo de previsualización de migración (AUD-001 1B.3C)."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from gipler.exclusion_preview import (
    STALE_CONFIGURATION,
    ExclusionPreviewResult,
    PreviewTimings,
    PreviewValidity,
)
from gipler.gui.exclusion_migration_dialog import (
    STATE_ANALYZING,
    STATE_CANCELLED,
    STATE_EMPTY,
    STATE_ERROR,
    STATE_IDLE,
    STATE_INVALID,
    STATE_READY,
    STATE_STALE,
    ExclusionMigrationDialog,
)
from gipler.gui.profile_window import ProfileListPage
from gipler.ignore import ExclusionMigrationPreview
from gipler.profile import (
    capture_profile_configuration_hashes,
    create_profile,
    exclusions_path,
    load_profile,
    profile_path,
    save_profile,
)

APP = QApplication.instance() or QApplication([])


def _wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        APP.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    APP.processEvents()
    return predicate()


class ExclusionMigrationDialogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(self.work)

    def _write(self, relative, content=b"x"):
        path = os.path.join(self.work, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(content)
        return path

    def _profile(self, name="Diálogo", patterns=None):
        profile = create_profile(name, self.work, root=self.root)
        if patterns is not None:
            profile.exclusions = list(patterns)
            save_profile(profile, self.root)
        return load_profile(profile.id, self.root)

    def _dialog(self, profile, root=None):
        dialog = ExclusionMigrationDialog(
            profile,
            root=self.root if root is None else root,
        )
        dialog.show()
        self.addCleanup(self._cleanup_dialog, dialog)
        return dialog

    def _cleanup_dialog(self, dialog):
        if dialog._thread is not None and dialog._thread.isRunning():
            dialog._cancel_pending = True
            if dialog._worker is not None:
                dialog._worker.cancel()
            _wait_until(lambda: dialog._thread is None, 5)
        dialog.close()
        dialog.deleteLater()
        APP.processEvents()

    def _run(self, dialog):
        dialog.start_analysis()
        self.assertEqual(dialog.state, STATE_ANALYZING)
        self.assertTrue(
            _wait_until(
                lambda: dialog.state != STATE_ANALYZING
                and dialog._thread is None
            )
        )

    def test_opening_dialog_shows_profile_and_idle_state(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["dir/"])
        dialog = self._dialog(profile)

        self.assertEqual(dialog.state, STATE_IDLE)
        self.assertEqual(dialog.profile_name_label.text(), profile.name)
        self.assertEqual(dialog.profile_schema_label.text(), "1")
        self.assertIn("1 (heredada)", dialog.current_semantics_label.text())
        self.assertIn("2 (por componentes)", dialog.current_semantics_label.text())
        self.assertEqual(dialog.patterns_count_label.text(), "1")
        self.assertEqual(dialog.workspace_label.text(), self.work)
        self.assertEqual(dialog.analyze_button.text(), "Analizar")
        self.assertTrue(dialog.analyze_button.isEnabled())
        self.assertFalse(dialog.cancel_button.isEnabled())
        self.assertFalse(dialog.migrate_button.isEnabled())
        self.assertEqual(dialog.new_exclusions_model.rowCount(), 0)

    def test_analysis_reaches_available_state(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["missing"])
        dialog = self._dialog(profile)

        dialog.start_analysis()
        self.assertEqual(dialog.state, STATE_ANALYZING)
        self.assertFalse(dialog.analyze_button.isEnabled())
        self.assertTrue(dialog.cancel_button.isEnabled())
        self.assertTrue(
            _wait_until(
                lambda: dialog.state != STATE_ANALYZING
                and dialog._thread is None
            )
        )

        self.assertEqual(dialog.state, STATE_READY)
        self.assertIsNotNone(dialog.result)
        self.assertEqual(dialog.analyze_button.text(), "Volver a analizar")
        self.assertFalse(dialog.cancel_button.isEnabled())
        self.assertTrue(dialog.migrate_button.isEnabled())
        self.assertIn("sin cambios", dialog.status_label.text())
        self.assertTrue(dialog.migrate_button.isEnabled())

    def test_empty_inventory_state(self):
        profile = self._profile()
        dialog = self._dialog(profile)
        self._run(dialog)

        self.assertEqual(dialog.state, STATE_EMPTY)
        self.assertTrue(dialog.result.empty_inventory)
        self.assertTrue(dialog.result.confirmable)
        self.assertIn("Inventario vacío", dialog.status_label.text())
        self.assertTrue(dialog.migrate_button.isEnabled())

    def test_new_exclusions_and_inclusions_are_visualized(self):
        cases = (
            ("dir/", "other/dir/file.txt", "new_exclusions_model"),
            ("dir/file.txt", "x/dir/file.txt", "new_inclusions_model"),
        )
        for index, (pattern, path, model_name) in enumerate(cases):
            with self.subTest(pattern=pattern):
                work = os.path.join(self.tmp.name, f"work-{index}")
                os.makedirs(os.path.join(work, *path.split("/")[:-1]))
                with open(os.path.join(work, *path.split("/")), "wb") as file:
                    file.write(b"x")
                profile = create_profile(
                    f"Casos {index}", work, root=self.root
                )
                profile.exclusions = [pattern]
                save_profile(profile, self.root)
                dialog = self._dialog(load_profile(profile.id, self.root))
                self._run(dialog)
                self.assertEqual(dialog.state, STATE_READY)
                model = getattr(dialog, model_name)
                self.assertGreaterEqual(model.rowCount(), 1)
                values = {
                    model.data(model.index(row, 0))
                    for row in range(model.rowCount())
                }
                self.assertIn(path, values)
                self.assertTrue(dialog.migrate_button.isEnabled())

    def test_invalid_patterns_state_and_reasons(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)

        self.assertEqual(dialog.state, STATE_INVALID)
        self.assertGreaterEqual(dialog.invalid_patterns_model.rowCount(), 1)
        self.assertEqual(
            dialog.invalid_patterns_model.data(
                dialog.invalid_patterns_model.index(0, 0)
            ),
            "/absolute",
        )
        self.assertTrue(
            dialog.invalid_patterns_model.data(
                dialog.invalid_patterns_model.index(0, 1)
            )
        )
        self.assertIn("Patrones inválidos", dialog.status_label.text())
        self.assertFalse(dialog.migrate_button.isEnabled())

    def test_ambiguous_patterns_state(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["dir"])
        dialog = self._dialog(profile)
        self._run(dialog)

        self.assertEqual(dialog.state, STATE_READY)
        self.assertGreaterEqual(dialog.ambiguous_patterns_model.rowCount(), 1)
        self.assertEqual(
            dialog.ambiguous_patterns_model.data(
                dialog.ambiguous_patterns_model.index(0, 0)
            ),
            "dir",
        )
        self.assertIn("Nuevas exclusiones: 1", dialog.new_exclusions_label.text())

    def test_workspace_missing_is_error_state(self):
        profile = self._profile()
        os.rmdir(self.work)
        dialog = self._dialog(profile)
        self._run(dialog)

        self.assertEqual(dialog.state, STATE_ERROR)
        self.assertEqual(dialog.error_code, "workspace_missing")
        self.assertIn("workspace", dialog.status_label.text().casefold())
        self.assertIsNone(dialog.result)
        self.assertTrue(dialog.analyze_button.isEnabled())
        self.assertFalse(dialog.migrate_button.isEnabled())

    def _slow_preview(self, started, real):
        def slow(request, *, cancel_requested=None, progress=None):
            started.set()
            while not cancel_requested():
                time.sleep(0.01)
            return real(
                request,
                cancel_requested=cancel_requested,
                progress=progress,
            )

        return slow

    def test_cancel_action_uses_worker_and_reaches_cancelled_state(self):
        self._write("keep.txt")
        profile = self._profile()
        dialog = self._dialog(profile)
        started = threading.Event()
        from gipler.gui.workers import exclusion_preview_worker as worker_module

        real = worker_module.build_exclusion_preview
        with patch.object(
            worker_module,
            "build_exclusion_preview",
            side_effect=self._slow_preview(started, real),
        ):
            dialog.start_analysis()
            self.assertTrue(_wait_until(started.is_set))
            dialog.cancel_analysis()
            self.assertTrue(
                _wait_until(
                    lambda: dialog.state == STATE_CANCELLED
                    and dialog._thread is None
                )
            )
        self.assertEqual(dialog.state, STATE_CANCELLED)
        self.assertIn("cancelada", dialog.status_label.text().casefold())
        self.assertTrue(dialog.analyze_button.isEnabled())
        self.assertFalse(dialog.migrate_button.isEnabled())

    def test_close_during_analysis_cancels_and_waits(self):
        self._write("keep.txt")
        profile = self._profile()
        dialog = self._dialog(profile)
        started = threading.Event()
        from gipler.gui.workers import exclusion_preview_worker as worker_module

        real = worker_module.build_exclusion_preview
        with patch.object(
            worker_module,
            "build_exclusion_preview",
            side_effect=self._slow_preview(started, real),
        ):
            dialog.start_analysis()
            self.assertTrue(_wait_until(started.is_set))
            dialog.close()
            self.assertTrue(
                _wait_until(
                    lambda: dialog._thread is None and not dialog.isVisible()
                )
            )
        self.assertIsNone(dialog._thread)

    def test_stale_result_is_visualized(self):
        self._write("keep.txt")
        profile = self._profile()
        dialog = self._dialog(profile)
        from gipler.gui.workers import exclusion_preview_worker as worker_module

        real = worker_module.build_exclusion_preview

        def stale(request, *, cancel_requested=None, progress=None):
            result = real(
                request,
                cancel_requested=cancel_requested,
                progress=progress,
            )
            return replace(
                result,
                validity=PreviewValidity.STALE,
                stale_reasons=(STALE_CONFIGURATION,),
                warnings=("La configuración cambió durante el análisis.",),
            )

        with patch.object(
            worker_module,
            "build_exclusion_preview",
            side_effect=stale,
        ):
            dialog.start_analysis()
            self.assertTrue(
                _wait_until(
                    lambda: dialog.state == STATE_STALE
                    and dialog._thread is None
                )
            )
        self.assertEqual(dialog.state, STATE_STALE)
        self.assertIn("obsoleta", dialog.status_label.text().casefold())
        self.assertTrue(dialog.warnings_label.isVisible())
        self.assertFalse(dialog.migrate_button.isEnabled())

    def test_late_result_from_previous_request_is_ignored(self):
        self._write("keep.txt")
        first = self._profile("Primero")
        second = create_profile("Segundo", self.work, root=self.root)
        second = load_profile(second.id, self.root)
        dialog = self._dialog(first)
        started = threading.Event()
        from gipler.gui.workers import exclusion_preview_worker as worker_module

        real = worker_module.build_exclusion_preview
        with patch.object(
            worker_module,
            "build_exclusion_preview",
            side_effect=self._slow_preview(started, real),
        ):
            dialog.start_analysis()
            self.assertTrue(_wait_until(started.is_set))
            dialog.set_profile(second, root=self.root)
            self.assertTrue(_wait_until(lambda: dialog._thread is None))
        self.assertEqual(dialog.state, STATE_IDLE)
        self._run(dialog)
        self.assertEqual(dialog.state, STATE_READY)
        self.assertEqual(dialog.result.profile_id, second.id)

    def test_large_result_is_not_truncated(self):
        self._write("keep.txt")
        profile = self._profile()
        dialog = self._dialog(profile)
        count = 30000
        paths = tuple(f"bulk/f{index:05d}.txt" for index in range(count))
        preview = ExclusionMigrationPreview(newly_excluded=paths)
        result = ExclusionPreviewResult(
            request_id="large-request",
            profile_id=profile.id,
            profile_schema=profile.profile_schema,
            current_semantics=profile.exclusion_semantics,
            target_semantics=2,
            patterns=tuple(profile.exclusions),
            paths=paths,
            preview=preview,
            configuration_hashes=None,
            expected_hashes=None,
            inventory_fingerprint="f" * 64,
            inventory_path_count=len(paths),
            scopes=(),
            duplicate_path_count=0,
            warnings=(),
            stale_reasons=(),
            validity=PreviewValidity.VALID,
            timings=PreviewTimings(),
        )
        dialog._has_analyzed = True
        dialog._populate_result(result)
        dialog._set_state(STATE_READY)

        self.assertEqual(dialog.new_exclusions_model.rowCount(), count)
        self.assertEqual(
            dialog.new_exclusions_model.data(
                dialog.new_exclusions_model.index(0, 0),
                Qt.ItemDataRole.ToolTipRole,
            ),
            paths[0],
        )
        self.assertIn(str(count), dialog.tabs.tabText(0))
        self.assertEqual(dialog.migrate_button.isEnabled(), False)

    def test_dialog_does_not_write_or_migrate(self):
        self._write("keep.txt", b"content")
        profile = self._profile(patterns=["keep.txt"])
        dialog = self._dialog(profile)
        with open(profile_path(profile.id, self.root), "rb") as file:
            profile_before = file.read()
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            exclusions_before = file.read()
        with open(os.path.join(self.work, "keep.txt"), "rb") as file:
            work_before = file.read()
        with patch(
            "gipler.profile.migrate_profile_exclusions",
            side_effect=AssertionError("no debe migrar"),
        ), patch(
            "gipler.profile.save_profile",
            side_effect=AssertionError("no debe guardar"),
        ):
            self._run(dialog)

        with open(profile_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), profile_before)
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), exclusions_before)
        with open(os.path.join(self.work, "keep.txt"), "rb") as file:
            self.assertEqual(file.read(), work_before)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusion_semantics, 1)
        self.assertEqual(loaded.profile_schema, 1)

    def test_excluded_page_exposes_only_the_preview_entry_point(self):
        page = ProfileListPage(
            (),
            "sin entradas",
            mode="excluded",
        )
        self.addCleanup(page.deleteLater)
        self.assertFalse(page.preview_migration_button.isHidden())
        self.assertEqual(
            page.preview_migration_button.text(), "Previsualizar migración…"
        )
        calls: list[bool] = []
        page.migration_requested.connect(lambda: calls.append(True))
        page.preview_migration_button.click()
        self.assertEqual(calls, [True])

    def test_main_window_wires_the_admin_button_to_the_dialog(self):
        from gipler.gui.main_window import GiplerWindow

        self._write("keep.txt")
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name
        self.addCleanup(self._restore_home, old_home)
        profile = create_profile("Integración", self.work)
        window = GiplerWindow(profile=load_profile(profile.id))
        self.addCleanup(window.close)
        page = window._profile_admin_pages["excluidos"]
        with patch(
            "gipler.gui.exclusion_migration_dialog.ExclusionMigrationDialog"
        ) as dialog_class:
            page.preview_migration_button.click()
            dialog_class.assert_called_once()
            dialog_class.return_value.exec.assert_called_once()
            self.assertIsNone(window._exclusion_migration_dialog)


    def _select_invalid(self, dialog, row=0):
        dialog.tabs.setCurrentIndex(2)
        dialog.invalid_patterns_table.selectRow(row)
        APP.processEvents()

    def _edit_selected(self, dialog, text):
        dialog.pattern_edit.setText(text)
        APP.processEvents()
        dialog.apply_pattern_button.click()
        self.assertTrue(
            _wait_until(
                lambda: dialog.state != STATE_ANALYZING
                and dialog._thread is None
            )
        )

    def test_valid_edit_recalculates_and_clears_invalid_patterns(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self.assertEqual(dialog.state, STATE_INVALID)
        self._select_invalid(dialog)
        self._edit_selected(dialog, "dir/")

        self.assertEqual(dialog.state, STATE_READY)
        self.assertEqual(dialog.proposed_patterns, ("dir/",))
        self.assertEqual(dialog.patterns_count_label.text(), "1")
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 0)
        self.assertIn(
            "no contiene patrones inválidos",
            dialog.invalid_edit_status_label.text(),
        )
        self.assertTrue(dialog.migrate_button.isEnabled())
        self.assertEqual(load_profile(profile.id, self.root).exclusions, ["/absolute"])

    def test_edit_that_remains_invalid_updates_proposal_and_keeps_block(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self._select_invalid(dialog)
        self._edit_selected(dialog, "/still-invalid")

        self.assertEqual(dialog.state, STATE_INVALID)
        self.assertEqual(dialog.proposed_patterns, ("/still-invalid",))
        self.assertEqual(
            dialog.invalid_patterns_model.data(
                dialog.invalid_patterns_model.index(0, 0)
            ),
            "/still-invalid",
        )
        self.assertFalse(dialog.migrate_button.isEnabled())
        self.assertEqual(load_profile(profile.id, self.root).exclusions, ["/absolute"])

    def test_invalid_edit_is_not_incorporated(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self._select_invalid(dialog)
        dialog.pattern_edit.setText("bad\x00pattern")
        APP.processEvents()
        dialog.apply_pattern_button.click()
        APP.processEvents()

        self.assertTrue(dialog.pattern_edit_error.isVisible())
        self.assertEqual(dialog.proposed_patterns, ("/absolute",))
        self.assertEqual(dialog.state, STATE_INVALID)

    def test_confirmed_deletion_recalculates_and_is_not_persisted(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["/absolute", "dir/"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 1)
        with open(profile_path(profile.id, self.root), "rb") as file:
            profile_before = file.read()
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            exclusions_before = file.read()
        work_path = os.path.join(self.work, "other", "dir", "file.txt")
        with open(work_path, "rb") as file:
            work_before = file.read()
        self._select_invalid(dialog)
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.delete_pattern_button.click()
            self.assertTrue(
                _wait_until(
                    lambda: dialog.state != STATE_ANALYZING
                    and dialog._thread is None
                )
            )

        self.assertEqual(dialog.state, STATE_READY)
        self.assertEqual(dialog.proposed_patterns, ("dir/",))
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 0)
        self.assertTrue(dialog.migrate_button.isEnabled())
        self.assertEqual(
            load_profile(profile.id, self.root).exclusions,
            ["/absolute", "dir/"],
        )
        with open(profile_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), profile_before)
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), exclusions_before)
        with open(work_path, "rb") as file:
            self.assertEqual(file.read(), work_before)

    def test_cancelled_deletion_keeps_the_pattern(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self._select_invalid(dialog)
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.No,
        ):
            dialog.delete_pattern_button.click()
            APP.processEvents()

        self.assertEqual(dialog.proposed_patterns, ("/absolute",))
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 1)
        self.assertEqual(dialog.state, STATE_INVALID)

    def test_deleting_last_invalid_pattern_reaches_valid_proposal(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self._select_invalid(dialog)
        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            dialog.delete_pattern_button.click()
            self.assertTrue(
                _wait_until(
                    lambda: dialog.state != STATE_ANALYZING
                    and dialog._thread is None
                )
            )

        self.assertEqual(dialog.state, STATE_READY)
        self.assertEqual(dialog.proposed_patterns, ())
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 0)
        self.assertIn(
            "no contiene patrones inválidos",
            dialog.invalid_edit_status_label.text(),
        )
        self.assertTrue(dialog.migrate_button.isEnabled())

    def test_multiple_invalid_patterns_are_independent(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute", "/another"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 2)
        self._select_invalid(dialog, 0)
        self._edit_selected(dialog, "valid-pattern")

        self.assertEqual(dialog.state, STATE_INVALID)
        self.assertEqual(
            dialog.proposed_patterns, ("valid-pattern", "/another")
        )
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 1)
        self.assertEqual(
            dialog.invalid_patterns_model.data(
                dialog.invalid_patterns_model.index(0, 0)
            ),
            "/another",
        )

    def test_pattern_change_during_active_request_discards_old_result(self):
        self._write("other/dir/file.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        started = threading.Event()
        from gipler.gui.workers import exclusion_preview_worker as worker_module

        real = worker_module.build_exclusion_preview
        state = {"first": True}

        def slow_once(request, *, cancel_requested=None, progress=None):
            if state["first"]:
                state["first"] = False
                started.set()
                while not cancel_requested():
                    time.sleep(0.01)
            return real(
                request,
                cancel_requested=cancel_requested,
                progress=progress,
            )

        with patch.object(
            worker_module,
            "build_exclusion_preview",
            side_effect=slow_once,
        ):
            dialog.start_analysis()
            self.assertTrue(_wait_until(started.is_set))
            dialog._proposed_patterns = ["dir/"]
            dialog._apply_profile_info()
            dialog.start_analysis()
            self.assertTrue(
                _wait_until(
                    lambda: dialog.state == STATE_READY
                    and dialog._thread is None
                )
            )

        self.assertEqual(dialog.result.patterns, ("dir/",))
        self.assertEqual(dialog.result.original_patterns, ("/absolute",))
        self.assertEqual(dialog.proposed_patterns, ("dir/",))
        self.assertIn("other/dir", dialog.result.newly_excluded)

    def test_cancel_while_reanalysis_is_pending_stops_new_request(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        started = threading.Event()
        from gipler.gui.workers import exclusion_preview_worker as worker_module

        real = worker_module.build_exclusion_preview
        state = {"first": True}

        def slow_once(request, *, cancel_requested=None, progress=None):
            if state["first"]:
                state["first"] = False
                started.set()
                while not cancel_requested():
                    time.sleep(0.01)
            return real(
                request,
                cancel_requested=cancel_requested,
                progress=progress,
            )

        with patch.object(
            worker_module,
            "build_exclusion_preview",
            side_effect=slow_once,
        ):
            dialog.start_analysis()
            self.assertTrue(_wait_until(started.is_set))
            dialog._proposed_patterns = ["dir/"]
            dialog.start_analysis()
            dialog.cancel_analysis()
            self.assertTrue(
                _wait_until(
                    lambda: dialog.state == STATE_CANCELLED
                    and dialog._thread is None
                )
            )

        self.assertEqual(dialog.state, STATE_CANCELLED)
        self.assertEqual(dialog.proposed_patterns, ("dir/",))
        self.assertFalse(dialog.migrate_button.isEnabled())

    def test_external_profile_change_after_open_is_stale(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        changed = load_profile(profile.id, self.root)
        changed.name = "Modificado externamente"
        save_profile(changed, self.root)
        self._run(dialog)

        self.assertEqual(dialog.state, STATE_STALE)
        self.assertFalse(dialog.migrate_button.isEnabled())

    def test_edit_and_delete_do_not_write_configuration_or_workspace(self):
        self._write("keep.txt", b"content")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        with open(profile_path(profile.id, self.root), "rb") as file:
            profile_before = file.read()
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            exclusions_before = file.read()
        with open(os.path.join(self.work, "keep.txt"), "rb") as file:
            work_before = file.read()
        self._select_invalid(dialog)
        self._edit_selected(dialog, "dir/")
        self.assertEqual(dialog.invalid_patterns_model.rowCount(), 0)

        with open(profile_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), profile_before)
        with open(exclusions_path(profile.id, self.root), "rb") as file:
            self.assertEqual(file.read(), exclusions_before)
        with open(os.path.join(self.work, "keep.txt"), "rb") as file:
            self.assertEqual(file.read(), work_before)
        loaded = load_profile(profile.id, self.root)
        self.assertEqual(loaded.exclusions, ["/absolute"])
        self.assertEqual(loaded.exclusion_semantics, 1)
        self.assertTrue(dialog.migrate_button.isEnabled())

    def test_closing_discards_proposed_patterns(self):
        self._write("keep.txt")
        profile = self._profile(patterns=["/absolute"])
        dialog = self._dialog(profile)
        self._run(dialog)
        self._select_invalid(dialog)
        self._edit_selected(dialog, "dir/")
        self.assertEqual(dialog.proposed_patterns, ("dir/",))
        dialog.close()
        APP.processEvents()

        reopened = self._dialog(load_profile(profile.id, self.root))
        self.assertEqual(reopened.proposed_patterns, ("/absolute",))
        self.assertEqual(reopened.original_patterns, ("/absolute",))
        self.assertEqual(reopened.state, STATE_IDLE)

    @staticmethod
    def _restore_home(old_home):
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home


if __name__ == "__main__":
    unittest.main()

"""Integración de clasificación común en Inicio (AUD-002 etapa 2)."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gipler.classification import HomeView
from gipler.gui.main_window import GiplerWindow
from gipler.gui.summary_panel import SummaryPanel
from gipler.profile import Source, create_profile, load_profile, save_profile
from gipler.profile_analysis import analyze_profile
from gipler.report import Row

APP = QApplication.instance() or QApplication([])


class SummaryClassificationViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "profiles")
        self.work = os.path.join(self.tmp.name, "work")
        self.reference = os.path.join(self.tmp.name, "reference")
        os.makedirs(self.work)
        os.makedirs(self.reference)
        self._write(self.work, "both.txt", "same")
        self._write(self.reference, "both.txt", "same")
        self._write(self.work, "master-only.txt", "master")
        self._write(self.work, "excluded.txt", "excluded")
        self._write(self.work, "unknown.tsv", "unknown")
        self._write(self.reference, "ref-only.png", "png")
        profile = create_profile("Inicio clasificado", self.work, root=self.root)
        profile.exclusions = ["excluded.txt"]
        profile.sources = [
            Source(
                id="src_view",
                name="Referencia",
                root=self.reference,
                acts_as_destination=True,
                sync_enabled=True,
                sync_destination=self.reference,
            )
        ]
        save_profile(profile, self.root)
        self.profile = load_profile(profile.id, self.root)
        self.analysis = analyze_profile(self.profile)

    @staticmethod
    def _write(root, relative, content):
        path = os.path.join(root, *relative.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(content)

    def _panel(self):
        panel = SummaryPanel()
        self.addCleanup(panel.deleteLater)
        panel.set_destinations([("src_view", "Referencia")], "src_view")
        panel.set_location_roots(self.work, {"src_view": self.reference})
        panel.update_from_analysis(self.analysis, [], set(), set())
        return panel

    def _paths(self, panel):
        return [panel.list.item(index).text() for index in range(panel.list.count())]

    def _select_view(self, panel, view):
        panel.view_selector.setCurrentIndex(
            panel.view_selector.findData(str(view))
        )

    def test_view_selector_and_counters_follow_master_projection(self):
        panel = self._panel()
        self.assertEqual(
            [panel.view_selector.itemData(i) for i in range(panel.view_selector.count())],
            [str(view) for view in HomeView],
        )
        expected_counts = {
            HomeView.RELEVANT: 1,
            HomeView.MISSING_IN_MASTER: 1,
            HomeView.MISSING_IN_REFERENCE: 2,
            HomeView.EXCLUDED: 1,
            HomeView.INDETERMINATE: 2,
            HomeView.WARNINGS: 0,
            HomeView.INCIDENCES: 0,
            HomeView.COPY_BLOCKED: 1,
            HomeView.ALL: 5,
        }
        for view, expected in expected_counts.items():
            with self.subTest(view=view):
                self._select_view(panel, view)
                self.assertEqual(panel.list.count(), expected)
                for index in range(panel.list.count()):
                    item = panel.list.item(index)
                    classification = item.data(panel.CLASSIFICATION_ROLE)
                    self.assertTrue(classification.matches(view))

        expected_summary = {
            "ambito": 2,
            "nuevos": 0,
            "solo_referencia": 1,
            "modificados": 0,
            "indeterminados": 2,
            "advertencias": 0,
            "incidencias": 0,
            "excluidos": 1,
        }
        for key, expected in expected_summary.items():
            with self.subTest(counter=key):
                self.assertIn(
                    f"{expected}", panel.counters[key][1].text()
                )

    def test_master_only_files_are_not_invented_as_comparison_rows(self):
        panel = self._panel()
        self._select_view(panel, HomeView.ALL)
        item = next(
            panel.list.item(index)
            for index in range(panel.list.count())
            if panel.list.item(index).text() == "unknown.tsv"
        )
        self.assertIsNone(item.data(Qt.UserRole))
        classification = item.data(panel.CLASSIFICATION_ROLE)
        self.assertTrue(classification.present_in_master)
        self.assertFalse(classification.present_in_reference)
        self.assertEqual(classification.comparison, "n/a")
        self.assertTrue(classification.indeterminate)

    def test_warning_incidence_and_copy_block_views_are_separate(self):
        panel = SummaryPanel()
        self.addCleanup(panel.deleteLater)
        panel.set_destinations([("principal", "Principal")], "principal")
        rows = [
            Row(
                "warning.txt", "Ref", "principal", "identical",
                "tracked_modified", [], selection_key=("principal", "warning.txt"),
            ),
            Row(
                "incident.txt", "Ref", "principal", "identical",
                "tracked_clean", ["ambiguous"],
                selection_key=("principal", "incident.txt"),
            ),
            Row(
                "blocked.txt", "Ref", "principal", "new_in_dev",
                "tracked_clean", [], copy_blockers=("shared_file",),
                selection_key=("principal", "blocked.txt"),
            ),
        ]
        panel.update_from(rows, [], set(), set())

        expected = {
            HomeView.RELEVANT: {"warning.txt", "incident.txt", "blocked.txt"},
            HomeView.WARNINGS: {"warning.txt"},
            HomeView.INCIDENCES: {"incident.txt"},
            HomeView.COPY_BLOCKED: {"blocked.txt"},
            HomeView.MISSING_IN_REFERENCE: {"blocked.txt"},
        }
        for view, expected_paths in expected.items():
            with self.subTest(view=view):
                self._select_view(panel, view)
                self.assertEqual(set(self._paths(panel)), expected_paths)

        assert panel.counters["advertencias"][1].text() == "Advertencias: 1"
        assert panel.counters["incidencias"][1].text() == "Incidencias: 1"
        assert "bloqueos_copia" not in panel.counters
        assert panel.counters["nuevos"][1].text() == "Archivos nuevos: 1"
        assert panel.counters["ambito"][1].text() == "Archivos en ámbito: 3"

    def test_reference_switch_reprojects_counts(self):
        second_reference = os.path.join(self.tmp.name, "reference-2")
        os.makedirs(second_reference)
        self._write(self.work, "second-master.txt", "second")
        self._write(second_reference, "both.txt", "same")
        self._write(second_reference, "second-ref.txt", "second")
        profile = load_profile(self.profile.id, self.root)
        profile.sources.append(
            Source(id="src_view_2", name="Referencia 2", root=second_reference)
        )
        save_profile(profile, self.root)
        analysis = analyze_profile(load_profile(profile.id, self.root))

        panel = SummaryPanel()
        self.addCleanup(panel.deleteLater)
        panel.set_destinations(
            [("src_view", "Referencia"), ("src_view_2", "Referencia 2")],
            "src_view",
        )
        panel.update_from_analysis(analysis, [], set(), set())
        self.assertEqual(
            panel.counters["ambito"][1].text(),
            "Archivos en ámbito: 2",
        )
        panel.repository_selector.setCurrentIndex(
            panel.repository_selector.findData("src_view_2")
        )
        self.assertEqual(
            panel.counters["ambito"][1].text(),
            "Archivos en ámbito: 2",
        )
        self._select_view(panel, HomeView.MISSING_IN_MASTER)
        self.assertEqual(set(self._paths(panel)), {"second-ref.txt"})

    def test_main_window_uses_common_projection(self):
        window = GiplerWindow(profile=load_profile(self.profile.id, self.root))
        self.addCleanup(window.close)
        panel = window.inicio_panel
        self.assertEqual(
            panel.counters["ambito"][1].text(),
            "Archivos en ámbito: 2",
        )
        self.assertEqual(
            panel.counters["solo_referencia"][1].text(),
            "Solo en Reference: 1",
        )
        self.assertEqual(
            panel.counters["nuevos"][1].text(),
            "Archivos nuevos: 0",
        )
        self.assertEqual(
            panel.counters["modificados"][1].text(),
            "Archivos modificados: 0",
        )
        self._select_view(panel, HomeView.MISSING_IN_MASTER)
        self.assertEqual(self._paths(panel), ["ref-only.png"])


if __name__ == "__main__":
    unittest.main()

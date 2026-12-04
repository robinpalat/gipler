"""Inspector lateral derecho (Fase 3: contenido completo).

Tres pestañas: Resumen, Diferencias (visor de dos columnas), Información.
La metadatuología se lee del archivo seleccionado en el momento
(lstat + hash bajo demanda): no se recalculan inventarios del scanner.
"""
from __future__ import annotations

import os

from PySide6.QtWidgets import QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget

from gipler.gui.diff_view import DiffViewer
from gipler.inspector_metadata import META_LABELS, format_metadata, metadata_for_path
from gipler.report import Row


def _tui_text(source: str) -> str:
    from PySide6.QtCore import QCoreApplication

    return QCoreApplication.translate("Gipler.TUI", source)


class Inspector(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.tabs = QTabWidget()
        self.summary = QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.info = QPlainTextEdit()
        self.info.setReadOnly(True)
        self.diff = DiffViewer()
        self.tabs.addTab(self.summary, _tui_text("Resumen"))
        self.tabs.addTab(self.diff, "Diferencias")
        self.tabs.addTab(self.info, _tui_text("Información"))
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs)

    # -- metadatos compartidos (bajo demanda, solo del archivo seleccionado) --
    # Neutral metadata schema. Keys and values are not user-facing labels.
    _META_LABELS = META_LABELS

    @staticmethod
    def _meta(path: str) -> dict:
        return metadata_for_path(path)

    @staticmethod
    def _fmt(meta: dict) -> str:
        return format_metadata(meta, _tui_text)

    # -- API --------------------------------------------------------------
    def show_file(self, row: Row, dev_root: str, repo_root: str) -> None:
        """Actualiza las tres pestañas para la fila seleccionada."""
        dev_path = os.path.join(dev_root, row.path)
        repo_path = os.path.join(repo_root, row.path) if repo_root else ""
        dev_m = (
            self._meta(dev_path)
            if dev_path
            else {"exists": False, "availability": "no_location"}
        )
        repo_m = (
            self._meta(repo_path)
            if repo_path
            else {"exists": False, "availability": "no_destination"}
        )
        from gipler.report import markers, state_detail

        mark = markers(row)
        detail = state_detail(row)
        lines = [
            f"Ruta: {row.path}",
            f"Dev: {dev_path}",
            f"Repositorio: {repo_path or '(sin destino)'}",
            f"Propietario: {row.owner_label}",
            f"Destino: {row.destination_label}",
            f"Estado A (Dev↔repo): {row.axis_a}",
            f"Estado B (Git): {row.axis_b}",
            f"Incidencias: {', '.join(row.incidences) or 'ninguna'}",
            f"Existencia maestro: {dev_m.get('exists', False)} / referencia: {repo_m.get('exists', False)}",
        ]
        if mark:
            lines.append(f"Marcador: {mark}")
        if detail:
            lines.append(f"Detalle: {detail}")
        if row.perm:
            lines.append(f"Permisos Dev→repo: {row.perm}")
        if getattr(row, "exec_bit_changed", False):
            lines.append("Cambio de permiso de ejecución: sí")
        self.summary.setPlainText("\n".join(lines))
        self.info.setPlainText(
            "[Maestro]\n" + self._fmt(dev_m) + "\n\n[Referencia]\n" + self._fmt(repo_m)
        )
        # Diferencias: reutilizar el motor existente.
        self._fill_diff(row, dev_path, repo_path)

    def _fill_diff(self, row: Row, dev_path: str, repo_path: str) -> None:
        from gipler.comparator import make_diff

        if not os.path.lexists(dev_path) or not os.path.lexists(repo_path):
            self.diff.set_texts("", "")
            self.diff.table.setRowCount(1)
            self.diff.table.setItem(0, 0, __import__("PySide6.QtWidgets", fromlist=["QTableWidgetItem"]).QTableWidgetItem(
                f"(no comparable: existe en Dev={os.path.lexists(dev_path)} / repo={os.path.lexists(repo_path)})"
            ))
            return
        d = make_diff(dev_path, repo_path)
        if d is None:
            self.diff.table.setRowCount(1)
            self.diff.table.setItem(0, 0, __import__("PySide6.QtWidgets", fromlist=["QTableWidgetItem"]).QTableWidgetItem(
                "(binario o symlink: sin diff textual — ver metadatos en Información)"
            ))
            return
        dev_text = ""
        repo_text = ""
        try:
            with open(os.devnull):  # no-op, las lecturas ya las hizo make_diff
                pass
        except Exception:
            pass
        with open(dev_path, encoding="utf-8") as f:
            dev_text = f.read()
        with open(repo_path, encoding="utf-8") as f:
            repo_text = f.read()
        self.diff.set_texts(dev_text, repo_text, left="Maestro", right="Referencia")

    def find_in_diff(self, text: str):
        return self.diff.find_first(text)

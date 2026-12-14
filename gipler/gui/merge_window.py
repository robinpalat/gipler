"""Combinación de archivos (merge) con resolución de conflictos.

Los archivos originales nunca se modifican de forma automática. El
resultado se construye en memoria y solo se escribe cuando el usuario
elige explícitamente una ruta (o confirma reemplazar un original).
"""
from __future__ import annotations

import difflib
import os
from dataclasses import dataclass, field

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from gipler.gui.error_presentation import show_error
from gipler.gui.comparison_io import atomic_write_text, changed_since, file_signature
from gipler.gui.diff_view import DiffViewer
from gipler.gui.identity import apply_window_icon


def _compare_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Compare", source)


@dataclass
class MergeSegment:
    kind: str
    left: list[str] = field(default_factory=list)
    right: list[str] = field(default_factory=list)
    choice: str | None = None

    @property
    def is_conflict(self) -> bool:
        return self.kind != "equal"

    @property
    def resolved(self) -> bool:
        return not self.is_conflict or self.choice in ("left", "right")

    def lines(self) -> list[str]:
        if self.kind == "equal":
            return list(self.left)
        if self.choice == "right":
            return list(self.right)
        return list(self.left)


class MergeModel:
    """Modelo de dos vías con conflictos resueltos por segmento."""

    def __init__(self, segments: list[MergeSegment], trailing_newline: bool):
        self.segments = segments
        self.trailing_newline = trailing_newline

    @classmethod
    def from_texts(cls, left_text: str, right_text: str) -> "MergeModel":
        left_lines = left_text.splitlines()
        right_lines = right_text.splitlines()
        trailing = left_text.endswith("\n") or (
            not left_text and right_text.endswith("\n")
        )
        matcher = difflib.SequenceMatcher(a=left_lines, b=right_lines)
        segments: list[MergeSegment] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                segments.append(
                    MergeSegment(
                        "equal",
                        left=left_lines[i1:i2],
                        right=right_lines[j1:j2],
                        choice="both",
                    )
                )
            else:
                segments.append(
                    MergeSegment(
                        tag,
                        left=left_lines[i1:i2],
                        right=right_lines[j1:j2],
                    )
                )
        return cls(segments, trailing)

    @property
    def conflicts(self) -> list[int]:
        return [
            index
            for index, segment in enumerate(self.segments)
            if segment.is_conflict
        ]

    @property
    def pending(self) -> list[int]:
        return [
            index
            for index, segment in enumerate(self.segments)
            if segment.is_conflict and not segment.resolved
        ]

    def resolve(self, index: int, choice: str) -> bool:
        if choice not in ("left", "right"):
            return False
        if not 0 <= index < len(self.segments):
            return False
        segment = self.segments[index]
        if not segment.is_conflict:
            return False
        segment.choice = choice
        return True

    def lines_for(self, index: int) -> list[str]:
        return self.segments[index].lines()

    def build_lines(self) -> list[str]:
        lines: list[str] = []
        for segment in self.segments:
            lines.extend(segment.lines())
        return lines

    def build_result(self, *, require_resolved: bool = False) -> str:
        if require_resolved and self.pending:
            raise ValueError("quedan conflictos pendientes")
        lines = self.build_lines()
        text = "\n".join(lines)
        if self.trailing_newline and lines:
            text += "\n"
        return text

    def segment_line_offsets(self) -> list[tuple[int, int]]:
        offsets: list[tuple[int, int]] = []
        position = 0
        for segment in self.segments:
            count = len(segment.lines())
            offsets.append((position, position + count))
            position += count
        return offsets


class MergeWindow(QMainWindow):
    def __init__(
        self,
        left_text: str,
        right_text: str,
        *,
        left_label: str = "Estado A · Dev",
        right_label: str = "Estado B · Repositorio",
        left_path: str = "",
        right_path: str = "",
        suggested_path: str = "",
        parent=None,
    ):
        super().__init__(parent)
        apply_window_icon(self)
        self.left_path = left_path
        self.right_path = right_path
        self.suggested_path = suggested_path or left_path or right_path
        self._signatures = {
            "left": file_signature(left_path) if left_path else None,
            "right": file_signature(right_path) if right_path else None,
        }
        self._last_saved = ""
        self.model = MergeModel.from_texts(left_text, right_text)
        self._current_conflict = 0
        self.setWindowTitle(f"Combinar · {os.path.basename(suggested_path) or 'resultado'}")
        self.resize(1100, 760)
        self._build_ui(left_text, right_text, left_label, right_label)
        self._refresh()

    # -- interfaz ---------------------------------------------------------
    def _build_ui(
        self,
        left_text: str,
        right_text: str,
        left_label: str,
        right_label: str,
    ) -> None:
        self.sources = DiffViewer()
        self.sources.set_pane_titles(left_label, right_label)
        self.sources.set_texts(
            left_text, right_text, left=left_label, right=right_label
        )
        result_box = QWidget()
        result_layout = QVBoxLayout(result_box)
        result_layout.setContentsMargins(6, 4, 6, 4)
        result_layout.setSpacing(4)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.pending_label = QLabel()
        self.conflict_label = QLabel()
        self.left_button = self._button(
            "◀ Usar izquierdo", "Incorporar este conflicto desde el archivo izquierdo"
        )
        self.right_button = self._button(
            "Usar derecho ▶", "Incorporar este conflicto desde el archivo derecho"
        )
        self.previous_button = self._button("◀◀", "Conflicto anterior")
        self.next_button = self._button("▶▶", "Conflicto siguiente")
        self.save_button = self._button(
            "Guardar resultado…", "Elegir una ruta nueva para el resultado"
        )
        self.replace_button = self._button(
            "Reemplazar original…",
            "Reemplazar un original de forma explícita",
        )
        self.left_button.clicked.connect(lambda: self._resolve_current("left"))
        self.right_button.clicked.connect(lambda: self._resolve_current("right"))
        self.previous_button.clicked.connect(lambda: self._step_conflict(-1))
        self.next_button.clicked.connect(lambda: self._step_conflict(1))
        self.save_button.clicked.connect(self._save_as)
        self.replace_button.clicked.connect(self._replace_original)
        header.addWidget(self.pending_label)
        header.addWidget(self.conflict_label)
        header.addStretch(1)
        header.addWidget(self.previous_button)
        header.addWidget(self.next_button)
        header.addWidget(self.left_button)
        header.addWidget(self.right_button)
        header.addWidget(self.save_button)
        header.addWidget(self.replace_button)
        result_layout.addLayout(header)
        self.result = QPlainTextEdit()
        self.result.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = self.font()
        from PySide6.QtGui import QFontDatabase

        fixed = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        size = fixed.pointSizeF()
        if size > 0:
            fixed.setPointSizeF(max(7.5, size - 1.0))
        self.result.setFont(fixed if fixed.pointSizeF() > 0 else font)
        self.result.textChanged.connect(self._on_result_edited)
        result_layout.addWidget(self.result, 1)
        self._result_manual = False
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.sources)
        splitter.addWidget(result_box)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([380, 380])
        self.setCentralWidget(splitter)

    @staticmethod
    def _button(text: str, tooltip: str) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tooltip)
        button.setAutoRaise(True)
        return button

    # -- estado -----------------------------------------------------------
    def _refresh(self, *, preserve_manual: bool = False) -> None:
        pending = len(self.model.pending)
        total = len(self.model.conflicts)
        self.pending_label.setText(f"Conflictos pendientes: {pending}/{total}")
        if total:
            self._current_conflict = min(
                max(self._current_conflict, 0), total - 1
            )
            segment_index = self.model.conflicts[self._current_conflict]
            segment = self.model.segments[segment_index]
            side = {
                "left": "izquierdo",
                "right": "derecho",
            }.get(segment.choice or "", "sin resolver")
            self.conflict_label.setText(
                f"Conflicto {self._current_conflict + 1}/{total} · {side}"
            )
        else:
            self.conflict_label.setText(_compare_text("Sin conflictos"))
        has_conflicts = bool(total)
        self.previous_button.setEnabled(has_conflicts)
        self.next_button.setEnabled(has_conflicts)
        self.left_button.setEnabled(has_conflicts)
        self.right_button.setEnabled(has_conflicts)
        if not preserve_manual or not self._result_manual:
            self.result.blockSignals(True)
            try:
                self.result.setPlainText(self.model.build_result())
            finally:
                self.result.blockSignals(False)
            self._result_manual = False

    def _on_result_edited(self) -> None:
        self._result_manual = True

    def current_result(self) -> str:
        if self._result_manual:
            return self.result.toPlainText()
        return self.model.build_result()

    def _current_segment_index(self) -> int | None:
        conflicts = self.model.conflicts
        if not conflicts:
            return None
        self._current_conflict = min(
            max(self._current_conflict, 0), len(conflicts) - 1
        )
        return conflicts[self._current_conflict]

    def _step_conflict(self, delta: int) -> None:
        conflicts = self.model.conflicts
        if not conflicts:
            return
        self._current_conflict = (
            self._current_conflict + delta
        ) % len(conflicts)
        self._refresh(preserve_manual=True)
        self._focus_current_conflict()

    def _resolve_current(self, choice: str) -> None:
        index = self._current_segment_index()
        if index is None:
            return
        segment = self.model.segments[index]
        if not segment.resolved:
            self.model.resolve(index, choice)
        else:
            self.model.resolve(index, choice)
        self._refresh()
        self._focus_current_conflict()

    def _focus_current_conflict(self) -> None:
        index = self._current_segment_index()
        if index is None:
            return
        offsets = self.model.segment_line_offsets()
        if index >= len(offsets):
            return
        start, _end = offsets[index]
        block = self.result.document().findBlockByNumber(max(0, start))
        if block.isValid():
            cursor = self.result.textCursor()
            cursor.setPosition(block.position())
            self.result.setTextCursor(cursor)
            self.result.centerCursor()

    # -- guardado ---------------------------------------------------------
    def _save_as(self) -> None:
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Guardar resultado combinado",
            self.suggested_path or os.path.expanduser("~"),
        )
        if not path:
            return
        target = os.path.realpath(path)
        originals = {
            os.path.realpath(item)
            for item in (self.left_path, self.right_path)
            if item
        }
        allow_original = False
        if target in originals:
            answer = QMessageBox.question(
                self,
                "Reemplazar original",
                "La ruta elegida es uno de los archivos originales.\n"
                "¿Desea reemplazarlo explícitamente con el resultado combinado?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            allow_original = True
        try:
            saved = self.save_result(path, allow_original=allow_original)
        except (OSError, ValueError) as exc:
            show_error(self, _compare_text("No se pudo guardar"), exc)
            return
        if not saved:
            QMessageBox.warning(
                self,
                _compare_text("No se pudo guardar"),
                _compare_text("No se escribió el resultado combinado."),
            )

    def save_result(self, path: str, *, allow_original: bool = False) -> bool:
        """Escribe el resultado; los originales requieren confirmación."""
        if not path:
            return False
        target = os.path.realpath(path)
        originals = {
            os.path.realpath(item)
            for item in (self.left_path, self.right_path)
            if item
        }
        if target in originals and not allow_original:
            return False
        text = self.merge_text()
        atomic_write_text(path, text)
        self._last_saved = path
        self._refresh()
        return True

    def merge_text(self) -> str:
        if self._result_manual:
            return self.result.toPlainText()
        if self.model.pending:
            raise ValueError("quedan conflictos pendientes")
        return self.model.build_result(require_resolved=True)

    def _replace_original(self) -> None:
        options: list[tuple[str, str]] = []
        if self.left_path:
            options.append(("left", "Archivo izquierdo"))
        if self.right_path:
            options.append(("right", "Archivo derecho"))
        if not options:
            QMessageBox.warning(
                self, "Reemplazar original", _compare_text("No hay originales disponibles.")
            )
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle(_compare_text("Reemplazar original"))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(
            _compare_text("El resultado combinado reemplazará un archivo original. "
            "Esta acción es explícita e irreversible.")
        )
        buttons = {}
        for key, label in options:
            buttons[key] = dialog.addButton(label, QMessageBox.ButtonRole.ActionRole)
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        clicked = dialog.clickedButton()
        selected = next(
            (key for key, button in buttons.items() if button is clicked), None
        )
        if selected is None:
            return
        path = self.left_path if selected == "left" else self.right_path
        side = selected
        baseline = self._signatures.get(side)
        if changed_since(path, baseline):
            confirm = QMessageBox.question(
                self,
                _compare_text("Archivo modificado externamente"),
                _compare_text("El archivo original cambió desde que se abrió la combinación.\n"
                "¿Desea reemplazarlo de todos modos?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
        try:
            text = self.merge_text()
        except ValueError:
            QMessageBox.warning(
                self,
                _compare_text("Conflictos pendientes"),
                _compare_text("Resuelva todos los conflictos antes de reemplazar un original."),
            )
            return
        try:
            atomic_write_text(path, text)
        except OSError as exc:
            show_error(self, _compare_text("No se pudo guardar"), exc)
            return
        self._signatures[side] = file_signature(path)
        self._last_saved = path

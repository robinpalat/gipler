"""Extensión editable del visor de diferencias.

Mantiene la presentación alineada de ``diff_view.DiffViewer`` (mismos
colores, gutter, numeración y scroll sincronizado) pero convierte ambos
paneles en superficies editables. El contenido lógico de cada lado se
reconstruye a partir de las filas visibles descartando el relleno de
alineación, de modo que guardar nunca incluye líneas sintéticas.
"""
from __future__ import annotations

import difflib

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QKeySequence, QTextCursor
from PySide6.QtWidgets import QMenu, QPlainTextEdit

from gipler.gui.diff_view import DiffViewer, _DiffPane, align_lines

SIDE_LEFT = "left"
SIDE_RIGHT = "right"


class EditableDiffPane(_DiffPane):
    """Panel de texto editable que conserva gutter y resaltados."""

    edit_committed = Signal()
    undo_requested = Signal()
    redo_requested = Signal()
    transfer_requested = Signal(str, bool)

    def __init__(self):
        super().__init__()
        self._editing_guard = False
        self._editing_enabled = False
        self._display_to_logical: list[int | None] = []
        self.side = ""
        self.textChanged.connect(self._on_text_changed)
        self.setUndoRedoEnabled(True)

    def _on_text_changed(self) -> None:
        if self._editing_guard or not self._editing_enabled:
            return
        self.edit_committed.emit()

    def display_to_logical(self) -> list[int | None]:
        return list(self._display_to_logical)

    def apply_rows(self, rows, styles, markers, row_map) -> None:
        self._editing_guard = True
        try:
            self._editing_enabled = True
            if self.isReadOnly():
                self.setReadOnly(False)
            if (
                self.textInteractionFlags()
                != Qt.TextInteractionFlag.TextEditorInteraction
            ):
                self.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextEditorInteraction
                )
            self.set_rows(rows, styles, markers)
            self._display_to_logical = list(row_map)
        finally:
            self._editing_guard = False

    def set_message(self, text: str) -> None:  # type: ignore[override]
        self._editing_guard = True
        try:
            self._editing_enabled = False
            super().set_message(text)
            self.setReadOnly(True)
            self.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
            self._display_to_logical = []
        finally:
            self._editing_guard = False

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if self._editing_enabled:
            if event.matches(QKeySequence.StandardKey.Undo):
                self.undo_requested.emit()
                event.accept()
                return
            if event.matches(QKeySequence.StandardKey.Redo):
                self.redo_requested.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        menu = self.createStandardContextMenu()
        if self._editing_enabled and self.side:
            destination = (
                SIDE_RIGHT if self.side == SIDE_LEFT else SIDE_LEFT
            )
            target = "derecho" if destination == SIDE_RIGHT else "izquierdo"
            menu.addSeparator()
            insert_action = menu.addAction(
                f"Insertar selección en el panel {target}"
            )
            insert_action.triggered.connect(
                lambda: self.transfer_requested.emit(destination, False)
            )
            replace_action = menu.addAction(
                f"Reemplazar bloque en el panel {target}"
            )
            replace_action.triggered.connect(
                lambda: self.transfer_requested.emit(destination, True)
            )
        menu.exec(event.globalPos())


class EditableDiffViewer(DiffViewer):
    """Dos paneles editables con recálculo dinámico de diferencias."""

    PANE_CLASS = EditableDiffPane

    content_changed = Signal(str)
    modified_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._models = {SIDE_LEFT: "", SIDE_RIGHT: ""}
        self._baseline = {SIDE_LEFT: "", SIDE_RIGHT: ""}
        self._undo: dict[str, list[str]] = {SIDE_LEFT: [], SIDE_RIGHT: []}
        self._redo: dict[str, list[str]] = {SIDE_LEFT: [], SIDE_RIGHT: []}
        self._dirty = {SIDE_LEFT: False, SIDE_RIGHT: False}
        self._display_rows = {SIDE_LEFT: [], SIDE_RIGHT: []}
        self._display_maps = {SIDE_LEFT: [], SIDE_RIGHT: []}
        self._titles = ("Dev", "Repositorio")
        self._pending_sides: set[str] = set()
        self._loaded = False
        self._rendering = False
        self._edit_timer = QTimer(self)
        self._edit_timer.setSingleShot(True)
        self._edit_timer.setInterval(180)
        self._edit_timer.timeout.connect(self._flush_pending)
        self.left.side = SIDE_LEFT
        self.right.side = SIDE_RIGHT
        self.left.transfer_requested.connect(
            lambda destination, replace: self.transfer(
                SIDE_LEFT, destination, replace=replace
            )
        )
        self.right.transfer_requested.connect(
            lambda destination, replace: self.transfer(
                SIDE_RIGHT, destination, replace=replace
            )
        )
        self.left.edit_committed.connect(
            lambda: self._schedule_commit(SIDE_LEFT)
        )
        self.right.edit_committed.connect(
            lambda: self._schedule_commit(SIDE_RIGHT)
        )
        self.left.undo_requested.connect(lambda: self.undo(SIDE_LEFT))
        self.right.undo_requested.connect(lambda: self.undo(SIDE_RIGHT))
        self.left.redo_requested.connect(lambda: self.redo(SIDE_LEFT))
        self.right.redo_requested.connect(lambda: self.redo(SIDE_RIGHT))
        self._palette_changing = False

    def changeEvent(self, event) -> None:  # type: ignore[override]
        from PySide6.QtCore import QEvent

        if event.type() != QEvent.Type.PaletteChange:
            super().changeEvent(event)
            return
        if getattr(self, "_palette_changing", False):
            return
        self._palette_changing = True
        try:
            if getattr(self, "_pending_sides", None):
                self._flush_pending()
            super().changeEvent(event)
        finally:
            self._palette_changing = False

    # -- estado -----------------------------------------------------------
    def pane(self, side: str) -> EditableDiffPane:
        return self.left if side == SIDE_LEFT else self.right

    @staticmethod
    def other_side(side: str) -> str:
        return SIDE_RIGHT if side == SIDE_LEFT else SIDE_LEFT

    def side_text(self, side: str) -> str:
        self._flush_pending()
        return self._models[side]

    def texts(self) -> tuple[str, str]:
        self._flush_pending()
        return self._models[SIDE_LEFT], self._models[SIDE_RIGHT]

    def is_dirty(self, side: str | None = None) -> bool:
        self._flush_pending()
        if side is None:
            return any(self._dirty.values())
        return bool(self._dirty[side])

    def dirty_sides(self) -> tuple[str, ...]:
        self._flush_pending()
        return tuple(side for side in (SIDE_LEFT, SIDE_RIGHT) if self._dirty[side])

    def mark_saved(self, side: str, text: str | None = None) -> None:
        self._flush_pending()
        if text is not None:
            self._models[side] = text
        self._baseline[side] = self._models[side]
        self._dirty[side] = self._models[side] != self._baseline[side]
        self.modified_changed.emit()

    def reset_history(self) -> None:
        self._undo = {SIDE_LEFT: [], SIDE_RIGHT: []}
        self._redo = {SIDE_LEFT: [], SIDE_RIGHT: []}

    # -- carga y render ---------------------------------------------------
    def load_texts(
        self,
        dev_text: str,
        repo_text: str,
        left: str = "Dev",
        right: str = "Repositorio",
        *,
        show_identical_message: bool = True,
    ) -> None:
        self._edit_timer.stop()
        self._pending_sides.clear()
        self._models = {SIDE_LEFT: str(dev_text), SIDE_RIGHT: str(repo_text)}
        self._baseline = dict(self._models)
        self._dirty = {SIDE_LEFT: False, SIDE_RIGHT: False}
        self.reset_history()
        self._loaded = not show_identical_message
        self._titles = (left, right)
        self.set_texts(dev_text, repo_text, left=left, right=right)
        self.modified_changed.emit()

    def set_texts(
        self,
        dev_text: str,
        repo_text: str,
        left: str = "Dev",
        right: str = "Repositorio",
    ) -> None:
        """Repinta los textos actuales (también usado al cambiar de tema)."""
        self._flush_pending()
        initial = not self._loaded
        self._titles = (left, right)
        self._models = {SIDE_LEFT: str(dev_text), SIDE_RIGHT: str(repo_text)}
        if initial:
            self._baseline = dict(self._models)
        self._render_models(initial=initial)
        self._loaded = True

    def _render_models(self, *, initial: bool = False) -> None:
        self._rendering = True
        try:
            dev_text = self._models[SIDE_LEFT]
            repo_text = self._models[SIDE_RIGHT]
            self._last_texts = (
                dev_text,
                repo_text,
                self._titles[0],
                self._titles[1],
            )
            dev_lines = dev_text.splitlines()
            repo_lines = repo_text.splitlines()
            if dev_lines == repo_lines and initial:
                message = "(idéntico en ambos lados — sin diferencias)"
                self.left.set_message(message)
                self.right.set_message(message)
                self._display_rows = {SIDE_LEFT: [], SIDE_RIGHT: []}
                self._display_maps = {SIDE_LEFT: [], SIDE_RIGHT: []}
                return
            colors = self._diff_colors()
            from PySide6.QtGui import QColor

            aligned = align_lines(
                dev_lines,
                repo_lines,
                QColor(colors["added_bg"]),
                QColor(colors["added_fg"]),
                QColor(colors["removed_bg"]),
                QColor(colors["removed_fg"]),
            )
            self._apply_aligned(aligned)
        finally:
            self._rendering = False

    def _apply_aligned(self, aligned: dict[str, list]) -> None:
        left_cursor = self._capture_cursor(SIDE_LEFT)
        right_cursor = self._capture_cursor(SIDE_RIGHT)
        left_scroll = self._scroll_state(SIDE_LEFT)
        right_scroll = self._scroll_state(SIDE_RIGHT)
        self.left.apply_rows(
            aligned["left_rows"],
            aligned["left_styles"],
            aligned["left_markers"],
            aligned["left_map"],
        )
        self.right.apply_rows(
            aligned["right_rows"],
            aligned["right_styles"],
            aligned["right_markers"],
            aligned["right_map"],
        )
        self._display_rows = {
            SIDE_LEFT: list(aligned["left_rows"]),
            SIDE_RIGHT: list(aligned["right_rows"]),
        }
        self._display_maps = {
            SIDE_LEFT: list(aligned["left_map"]),
            SIDE_RIGHT: list(aligned["right_map"]),
        }
        self._restore_cursor(SIDE_LEFT, left_cursor, aligned["left_map"])
        self._restore_cursor(SIDE_RIGHT, right_cursor, aligned["right_map"])
        self._restore_scroll(SIDE_LEFT, left_scroll)
        self._restore_scroll(SIDE_RIGHT, right_scroll)

    def set_message(self, left_text: str, right_text: str | None = None) -> None:
        self._edit_timer.stop()
        self._pending_sides.clear()
        super().set_message(left_text, right_text)
        self._display_rows = {SIDE_LEFT: [], SIDE_RIGHT: []}
        self._display_maps = {SIDE_LEFT: [], SIDE_RIGHT: []}

    def _capture_cursor(self, side: str) -> tuple[int, int, list, int]:
        pane = self.pane(side)
        cursor = pane.textCursor()
        block = cursor.block()
        old_map = list(self._display_maps.get(side) or [])
        return block.blockNumber(), cursor.positionInBlock(), old_map, cursor.position()

    def _restore_cursor(
        self, side: str, captured: tuple[int, int, list, int], row_map: list
    ) -> None:
        pane = self.pane(side)
        row, column, old_map, _position = captured
        if not pane.blockCount():
            return
        logical = None
        if 0 <= row < len(old_map):
            logical = old_map[row]
        target = min(max(row, 0), pane.blockCount() - 1)
        if logical is not None:
            matches = [
                index for index, value in enumerate(row_map) if value == logical
            ]
            if matches:
                target = min(matches, key=lambda index: abs(index - row))
        block = pane.document().findBlockByNumber(target)
        if not block.isValid():
            return
        cursor = QTextCursor(block)
        cursor.movePosition(
            QTextCursor.MoveOperation.Right,
            QTextCursor.MoveMode.MoveAnchor,
            min(column, max(0, len(block.text()))),
        )
        pane.setTextCursor(cursor)

    def _scroll_state(self, side: str) -> tuple[int, int]:
        pane = self.pane(side)
        return (
            pane.verticalScrollBar().value(),
            pane.horizontalScrollBar().value(),
        )

    def _restore_scroll(self, side: str, state: tuple[int, int]) -> None:
        pane = self.pane(side)
        pane.verticalScrollBar().setValue(state[0])
        pane.horizontalScrollBar().setValue(state[1])

    # -- edición ----------------------------------------------------------
    def _schedule_commit(self, side: str) -> None:
        if self._rendering or not self._loaded:
            return
        self._pending_sides.add(side)
        self._edit_timer.start()

    def _flush_pending(self) -> None:
        if not self._pending_sides:
            return
        self._edit_timer.stop()
        sides = set(self._pending_sides)
        self._pending_sides.clear()
        changed: list[str] = []
        for side in sides:
            text = self._extract_text(side)
            if text == self._models[side]:
                continue
            self._undo[side].append(self._models[side])
            if len(self._undo[side]) > 200:
                del self._undo[side][0]
            self._redo[side].clear()
            self._models[side] = text
            self._dirty[side] = text != self._baseline[side]
            changed.append(side)
        if not changed:
            return
        self._render_models(initial=False)
        self.modified_changed.emit()
        for side in changed:
            self.content_changed.emit(side)

    def _extract_text(self, side: str) -> str:
        pane = self.pane(side)
        current: list[str] = []
        block = pane.document().begin()
        while block.isValid():
            current.append(block.text())
            block = block.next()
        rows = self._display_rows.get(side) or []
        row_map = self._display_maps.get(side) or []
        matcher = difflib.SequenceMatcher(a=rows, b=current)
        logical: list[str] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for offset in range(i2 - i1):
                    index = i1 + offset
                    padding = (
                        index < len(row_map) and row_map[index] is None
                    )
                    if padding and rows[index] == "":
                        continue
                    logical.append(current[j1 + offset])
            else:
                logical.extend(current[j1:j2])
        if not logical:
            return ""
        text = "\n".join(logical)
        if self._models[side].endswith("\n"):
            text += "\n"
        return text

    def undo(self, side: str) -> None:
        self._flush_pending()
        if not self._undo[side]:
            return
        self._redo[side].append(self._models[side])
        self._models[side] = self._undo[side].pop()
        self._dirty[side] = self._models[side] != self._baseline[side]
        self._render_models(initial=False)
        self.modified_changed.emit()
        self.content_changed.emit(side)

    def redo(self, side: str) -> None:
        self._flush_pending()
        if not self._redo[side]:
            return
        self._undo[side].append(self._models[side])
        self._models[side] = self._redo[side].pop()
        self._dirty[side] = self._models[side] != self._baseline[side]
        self._render_models(initial=False)
        self.modified_changed.emit()
        self.content_changed.emit(side)

    def can_undo(self, side: str) -> bool:
        return bool(self._undo[side])

    def can_redo(self, side: str) -> bool:
        return bool(self._redo[side])

    # -- transferencia ----------------------------------------------------
    def _block_range(self, pane: QPlainTextEdit) -> tuple[int, int]:
        cursor = pane.textCursor()
        document = pane.document()
        start_block = document.findBlock(cursor.selectionStart())
        end_block = document.findBlock(cursor.selectionEnd())
        if (
            cursor.hasSelection()
            and end_block.isValid()
            and end_block != start_block
            and end_block.position() == cursor.selectionEnd()
        ):
            end_block = end_block.previous()
        start = max(0, start_block.blockNumber())
        end = max(start, end_block.blockNumber())
        return start, end

    def _source_lines(self, source: str, start: int, end: int) -> list[str]:
        pane = self.pane(source)
        row_map = self._display_maps.get(source) or []
        lines: list[str] = []
        for row in range(start, end + 1):
            block = pane.document().findBlockByNumber(row)
            if not block.isValid():
                continue
            text = block.text()
            padding = row < len(row_map) and row_map[row] is None
            if padding and text == "":
                continue
            lines.append(text)
        return lines

    @staticmethod
    def _partial_selection(pane: QPlainTextEdit) -> str:
        cursor = pane.textCursor()
        if not cursor.hasSelection():
            return ""
        start_block = pane.document().findBlock(cursor.selectionStart())
        end_block = pane.document().findBlock(cursor.selectionEnd())
        if start_block != end_block:
            return ""
        full_line = (
            cursor.selectionStart() == start_block.position()
            and cursor.selectionEnd()
            >= start_block.position() + len(start_block.text())
        )
        if full_line:
            return ""
        return cursor.selectedText().replace("\u2029", "\n")

    def transfer(self, source: str, destination: str, *, replace: bool = True) -> bool:
        """Transfiere la selección/línea actual entre paneles.

        ``replace=True`` reemplaza el bloque equivalente del destino;
        ``replace=False`` inserta el contenido en la posición actual.
        Los fragmentos parciales se insertan en el cursor del destino.
        Devuelve ``True`` si se modificó el destino.
        """
        self._flush_pending()
        source_pane = self.pane(source)
        dest_pane = self.pane(destination)
        fragment = self._partial_selection(source_pane)
        if fragment:
            dest_cursor = dest_pane.textCursor()
            dest_cursor.insertText(fragment)
            dest_pane.setTextCursor(dest_cursor)
            dest_pane.setFocus()
            self._pending_sides.add(destination)
            self._flush_pending()
            return True
        start, end = self._block_range(source_pane)
        lines = self._source_lines(source, start, end)
        if not lines:
            return False
        dest_cursor = dest_pane.textCursor()
        dest_start, dest_end = self._block_range(dest_pane)
        if dest_cursor.hasSelection():
            start_row, end_row = dest_start, dest_end
        else:
            start_row = min(start, max(0, dest_pane.blockCount() - 1))
            end_row = min(start_row + (end - start), max(0, dest_pane.blockCount() - 1))
            if start >= dest_pane.blockCount():
                start_row = end_row = max(0, dest_pane.blockCount() - 1)
        cursor = QTextCursor(dest_pane.document())
        start_block = dest_pane.document().findBlockByNumber(start_row)
        if not start_block.isValid():
            return False
        if replace:
            end_block = dest_pane.document().findBlockByNumber(end_row)
            if not end_block.isValid():
                end_block = start_block
            cursor.setPosition(start_block.position())
            cursor.setPosition(
                end_block.position() + end_block.length() - 1,
                QTextCursor.MoveMode.KeepAnchor,
            )
            cursor.insertText("\n".join(lines))
        else:
            cursor.setPosition(start_block.position())
            if start_row >= dest_pane.blockCount() - 1:
                cursor.movePosition(QTextCursor.MoveOperation.End)
                cursor.insertText("\n" + "\n".join(lines))
            else:
                cursor.insertText("\n".join(lines) + "\n")
        dest_pane.setTextCursor(cursor)
        dest_pane.setFocus()
        self._pending_sides.add(destination)
        self._flush_pending()
        return True

    def transfer_cursor_line(self, source: str) -> bool:
        return self.transfer(source, EditableDiffViewer.other_side(source), replace=True)

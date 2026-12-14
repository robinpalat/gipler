"""Modelos de sólo lectura para la vista Formatos (AUD-002).

Presentan extensiones y cantidades en los mismos paneles/árboles de la
vista Diferencias. No contienen rutas de archivo ni acciones de copia.
"""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from gipler.format_distribution import ExtensionCount, display_extension

_HEADERS = ("Extensión", "Cantidad")


class FormatExtensionModel(QAbstractTableModel):
    def __init__(self, rows=(), parent=None):
        super().__init__(parent)
        self._rows: tuple[tuple[str, int], ...] = tuple(rows)

    def rows(self) -> tuple[tuple[str, int], ...]:
        return self._rows

    def rowCount(self, parent=QModelIndex()) -> int:  # type: ignore[override]
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # type: ignore[override]
        return 0 if parent.isValid() else len(_HEADERS)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        extension, count = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return display_extension(extension) if index.column() == 0 else str(count)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            if index.column() == 0:
                return (
                    Qt.AlignmentFlag.AlignLeft
                    | Qt.AlignmentFlag.AlignVCenter
                )
            return (
                Qt.AlignmentFlag.AlignRight
                | Qt.AlignmentFlag.AlignVCenter
            )
        return None

    def headerData(
        self,
        section: int,
        orientation,
        role=Qt.ItemDataRole.DisplayRole,
    ):
        if (
            role == Qt.ItemDataRole.DisplayRole
            and orientation == Qt.Orientation.Horizontal
            and 0 <= section < len(_HEADERS)
        ):
            return _HEADERS[section]
        return None

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled


def split_distribution(
    distribution: tuple[ExtensionCount, ...],
) -> tuple[tuple[tuple[str, int], ...], tuple[tuple[str, int], ...]]:
    """Separa el agregado en filas independientes para cada panel.

    Se omiten los ceros: una extensión ausente en un directorio no se
    representa en ese panel.
    """
    master = tuple(
        (row.extension, row.master) for row in distribution if row.master
    )
    reference = tuple(
        (row.extension, row.reference) for row in distribution if row.reference
    )
    return master, reference

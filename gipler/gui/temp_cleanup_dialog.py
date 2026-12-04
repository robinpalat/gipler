"""Presentación del informe de recuperación de temporales."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
)

from gipler.temp_cleanup import CleanupReport


def format_cleanup_report(report: CleanupReport, directory: str) -> str:
    lines = [
        QCoreApplication.translate(
            "Gipler.Settings", "Directorio inspeccionado: %1"
        ).replace("%1", directory),
        "",
        QCoreApplication.translate(
            "Gipler.Settings",
            "La recuperación sólo elimina temporales cuya propiedad, identidad "
            "y estado abandonado pueden verificarse. Los casos dudosos se "
            "conservan.",
        ),
        "",
    ]
    sections = (
        (
            QCoreApplication.translate("Gipler.Settings", "Recuperados"),
            report.recovered,
            "",
        ),
        (
            QCoreApplication.translate(
                "Gipler.Settings", "Activos conservados"
            ),
            report.active,
            QCoreApplication.translate("Gipler.Settings", "lock activo"),
        ),
        (
            QCoreApplication.translate(
                "Gipler.Settings", "Archivos ajenos conservados"
            ),
            report.foreign,
            QCoreApplication.translate(
                "Gipler.Settings", "sin propiedad verificable"
            ),
        ),
        (
            QCoreApplication.translate(
                "Gipler.Settings", "Marcadores inválidos conservados"
            ),
            report.invalid_markers,
            QCoreApplication.translate("Gipler.Settings", "marcador inválido"),
        ),
        (
            QCoreApplication.translate(
                "Gipler.Settings", "Casos ambiguos conservados"
            ),
            report.ambiguous,
            QCoreApplication.translate("Gipler.Settings", "caso ambiguo"),
        ),
    )
    for title, names, reason in sections:
        lines.append(f"{title} ({len(names)}):")
        if names:
            for name in names:
                suffix = f"  [{reason}]" if reason else ""
                lines.append(f"  - {name}{suffix}")
        else:
            lines.append(
                "  "
                + QCoreApplication.translate("Gipler.Settings", "(ninguno)")
            )
        lines.append("")
    lines.append(
        QCoreApplication.translate("Gipler.Settings", "Errores")
        + f" ({len(report.errors)}):"
    )
    if report.errors:
        for name, detail in report.errors:
            label = name or QCoreApplication.translate(
                "Gipler.Settings", "directorio"
            )
            lines.append(f"  - {label}: {detail}")
    else:
        lines.append(
            "  " + QCoreApplication.translate("Gipler.Settings", "(ninguno)")
        )
    lines.extend(
        [
            "",
            QCoreApplication.translate(
                "Gipler.Settings", "No se modifican archivos de destino."
            ),
            QCoreApplication.translate(
                "Gipler.Settings",
                "La protección frente a procesos externos que ignoran los locks "
                "es limitada; ante cualquier duda el archivo se conserva.",
            ),
        ]
    )
    return "\n".join(lines)


class TempCleanupReportDialog(QDialog):
    def __init__(
        self,
        report: CleanupReport,
        directory: str,
        parent=None,
    ):
        super().__init__(parent)
        self.report = report
        self.directory = directory
        self.setWindowTitle(
            QCoreApplication.translate(
                "Gipler.Settings", "Recuperación de temporales huérfanos"
            )
        )
        self.setMinimumSize(720, 520)
        layout = QVBoxLayout(self)
        summary = QLabel(
            QCoreApplication.translate(
                "Gipler.Settings",
                "Inspección completada. Revise los resultados antes de cerrar.",
            )
        )
        summary.setWordWrap(True)
        layout.addWidget(summary)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.details.setPlainText(format_cleanup_report(report, directory))
        self.details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self.details, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

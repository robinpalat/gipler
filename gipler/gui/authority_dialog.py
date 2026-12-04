"""Read-only operational diagnostics for durable Authority."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from gipler.gui.identity import apply_window_icon


def _text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Authority", source)


def _source_label(source: str) -> str:
    return {
        "config": _text("Configuración de la instalación"),
        "environment": _text("Variable de entorno"),
        "explicit": _text("Inicio explícito del motor"),
        "environment+config": _text(
            "Variable de entorno y configuración"
        ),
        "explicit+config": _text(
            "Inicio explícito y configuración"
        ),
        "runtime": _text("Compartida con otra instancia activa"),
    }.get(source, source or _text("Desconocido"))


def _integrity_label(integrity: str) -> str:
    return {
        "ok": _text("Correcta"),
        "disabled": _text("No aplica"),
        "missing": _text("Aún no inicializada"),
        "incompatible": _text("Incompatible"),
        "corrupted": _text("Dañada"),
        "unreadable": _text("No accesible"),
    }.get(integrity, integrity)


def _state_label(state: str) -> str:
    return {
        "RESERVED": _text("reservada"),
        "ACTIVE": _text("activa"),
        "RECOVERY_REQUIRED": _text("requiere reconciliación"),
        "RELEASING": _text("liberando"),
        "AMBIGUOUS": _text("resultado incierto"),
    }.get(state, "")


def _counts(counts: dict[str, int]) -> str:
    if not counts:
        return "0"
    return ", ".join(
        f"{key}={value}" for key, value in sorted(counts.items())
    )


def _details(status) -> str:
    if not status.enabled:
        if status.runtime_instances:
            lines = [
                _text(
                    "La configuración compartida está desactivada, pero otra "
                    "instancia usa la coordinación duradera."
                ),
                _text(
                    "Las operaciones físicas de esta instancia están "
                    "bloqueadas hasta que se detenga la otra instancia o se "
                    "active la configuración compartida."
                ),
            ]
        else:
            lines = [
                _text(
                    "La coordinación duradera no está activa en esta "
                    "instalación."
                ),
                _text("Gipler usa el comportamiento habitual."),
            ]
        if status.config_path:
            lines.append(
                f"{_text('Configuración compartida')}: {status.config_path}"
            )
        if status.runtime_instances:
            lines.extend([
                "",
                _text("Otra instancia está usando la coordinación:"),
            ])
            for instance in status.runtime_instances:
                if instance.alive is False:
                    continue
                lines.append(
                    f"  · PID {instance.process_id} · {instance.host} · "
                    f"{instance.database_path}"
                )
        if status.runtime_error:
            lines.extend([
                "",
                f"{_text('Diagnóstico')}: {status.runtime_error}",
            ])
        if not status.runtime_instances:
            lines.append(
                _text(
                    "Para activarla de forma explícita: "
                    "gipler-cli authority-enable"
                )
            )
        return "\n".join(lines)
    lines = [
        f"{_text('Origen')}: {_source_label(status.source)}",
        f"{_text('Base de datos')}: {status.database_path}",
        f"{_text('Bloqueos')}: {status.lock_directory}",
        (
            f"{_text('Esquema')}: v{status.schema_version} "
            f"({_text('esperado')} v{status.expected_schema_version})"
        ),
        f"{_text('Integridad')}: {_integrity_label(status.integrity)}",
        f"{_text('Adquisiciones')}: {_counts(status.acquisition_counts)}",
        f"{_text('Reservas')}: {_counts(status.lease_counts)}",
    ]
    if status.runtime_instances:
        running = sum(
            1 for instance in status.runtime_instances
            if instance.alive is not False
        )
        lines.append(f"{_text('Procesos con coordinación')}: {running}")
    if status.runtime_error:
        lines.append(
            f"{_text('Diagnóstico de instancias')}: {status.runtime_error}"
        )
    if status.error:
        lines.extend(["", f"{_text('Diagnóstico')}: {status.error}"])
    if not status.pending:
        lines.extend(["", _text("No hay operaciones pendientes.")])
        return "\n".join(lines)
    lines.extend([
        "",
        _text(
            "Operaciones pendientes. Gipler no las libera automáticamente."
        ),
        _text(
            "No elimine registros ni fuerce la liberación; conserve la "
            "evidencia para el diagnóstico."
        ),
    ])
    for item in status.pending:
        lines.append("")
        label = _state_label(item.state)
        state = f"[{item.state}]" + (f" {label}" if label else "")
        lines.append(f"• {item.acquisition_id}  {state}")
        lines.append(
            f"  {_text('Ejecución')}: {item.execution_id or '—'}"
        )
        lines.append(
            f"  {_text('Creada')}: {item.created_at}"
        )
        lines.append(
            f"  {_text('Efectos iniciados')}: "
            f"{_text('sí') if item.effects_started else _text('no')}"
        )
        if item.creation_state not in {"LINKED", "B_CREATED"}:
            lines.append(
                f"  {_text('Fase de creación')}: {item.creation_state}"
            )
        if item.recovery_reason:
            lines.append(
                f"  {_text('Motivo')}: {item.recovery_reason}"
            )
        if item.owner_alive is not None:
            lines.append(
                f"  {_text('Propietario activo')}: "
                f"{_text('sí') if item.owner_alive else _text('no')}"
            )
        for lease in item.leases:
            lines.append(
                f"  {lease.kind} {lease.path} "
                f"({lease.mode}, {lease.state})"
            )
    return "\n".join(lines)


class AuthorityDiagnosticsDialog(QDialog):
    """Explain whether durable coordination is active and what blocks it."""

    def __init__(self, provider, parent=None):
        super().__init__(parent)
        self._provider = provider
        self._last_details = ""
        self.setWindowTitle(_text("Coordinación duradera"))
        apply_window_icon(self)
        self.setMinimumSize(560, 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)

        title = QLabel(_text("Coordinación duradera"))
        font = title.font()
        font.setPointSizeF(font.pointSizeF() + 3)
        font.setWeight(font.Weight.DemiBold)
        title.setFont(font)
        layout.addWidget(title)

        self._headline = QLabel()
        self._headline.setWordWrap(True)
        layout.addWidget(self._headline)

        self._details_view = QPlainTextEdit()
        self._details_view.setReadOnly(True)
        self._details_view.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth
        )
        self._details_view.setFont(
            QFontDatabase.systemFont(QFontDatabase.FixedFont)
        )
        layout.addWidget(self._details_view, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        refresh = QPushButton(_text("Actualizar"))
        refresh.clicked.connect(self.refresh)
        actions.addWidget(refresh)
        copy = QPushButton(_text("Copiar detalles"))
        copy.clicked.connect(self._copy_details)
        actions.addWidget(copy)
        actions.addStretch(1)
        close = QPushButton(_text("Cerrar"))
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.refresh()

    def refresh(self) -> None:
        try:
            status = self._provider()
        except Exception as exc:  # noqa: BLE001 - diagnostic boundary
            self._headline.setText(
                _text("No se pudo consultar la coordinación duradera.")
            )
            self._last_details = f"{type(exc).__name__}: {exc}"
            self._details_view.setPlainText(self._last_details)
            return
        if status.runtime_error:
            self._headline.setText(
                _text(
                    "Requiere atención. No se puede verificar si otra "
                    "instancia usa la coordinación."
                )
            )
        elif not status.enabled and status.in_use:
            self._headline.setText(
                _text(
                    "En uso por otra instancia. La configuración compartida "
                    "está desactivada."
                )
            )
        elif not status.enabled:
            self._headline.setText(
                _text("Desactivada. Gipler usa el comportamiento habitual.")
            )
        elif status.blocking:
            self._headline.setText(
                _text(
                    "Requiere atención. No se ejecutarán operaciones "
                    "mientras la base no sea válida."
                )
            )
        elif not status.healthy:
            self._headline.setText(
                _text(
                    "Activa. La base de datos se inicializará al abrir "
                    "operaciones."
                )
            )
        elif status.has_pending:
            count = len(status.pending)
            if count == 1:
                message = _text(
                    "Activa. Hay 1 operación pendiente que requiere revisión."
                )
            else:
                message = _text(
                    "Activa. Hay %1 operaciones pendientes que requieren "
                    "revisión."
                ).replace("%1", str(count))
            self._headline.setText(message)
        else:
            self._headline.setText(
                _text("Activa. No hay operaciones pendientes.")
            )
        self._last_details = _details(status)
        self._details_view.setPlainText(self._last_details)

    def _copy_details(self) -> None:
        QApplication.clipboard().setText(self._last_details)

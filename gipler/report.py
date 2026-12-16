"""Fase 4 — Informe (spec §8, Fase 4 del encargo).

Texto legible agrupado: 1 principal, 2 addons, 3 nuevos, 4 modificados,
5 idénticos, 6 modificaciones locales, 7 ignorados, 8 huérfanos,
9 ambigüedades e incidencias.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RowMeta:
    """Metadatos de una entrada ya escaneada, sin consultas adicionales."""

    exists: bool = False
    kind: str = ""
    size: int = 0
    mtime: float = 0.0
    mode: int = 0
    link_target: str = ""
    sha256: str = ""
    git_state: str = ""
    git_change: str = ""
    git_stage: str = ""


NO_OWNER_LABEL = "sin determinar"
NO_DESTINATION_LABEL = "sin determinar"

# Presentation labels for stable Git status codes. The codes remain the
# authoritative values; this table only prevents raw codes in user text.
GIT_STATUS_LABELS = {
    "CONFLICT": "Conflicto",
    "UNTRACKED": "Nuevo · Sin seguimiento",
    "IGNORED": "Ignorado",
    "STAGED_AND_UNSTAGED": "Preparado + cambios pendientes",
    "STAGED_ADDED": "Nuevo · Preparado",
    "STAGED_DELETED": "Eliminado · Preparado",
    "STAGED_RENAMED": "Renombrado · Preparado",
    "STAGED": "Modificado · Preparado",
    "UNSTAGED_DELETED": "Eliminado · Sin preparar",
    "MODIFIED_UNSTAGED": "Modificado · Sin preparar",
    "TRACKED_CLEAN": "Tracked sin cambios",
}


def _git_text(source: str, n: int = -1) -> str:
    try:
        from PySide6.QtCore import QCoreApplication
    except ImportError:
        return source
    return QCoreApplication.translate("Gipler.Git", source, None, n)


def display_axis_b(value) -> str:
    text = str(value or "")
    label = GIT_STATUS_LABELS.get(text, text)
    return _git_text(label)


def entry_origin(row) -> str:
    """Origen de una fila: ``master``, ``reference``, ``both`` o ``""``.

    Prefiere la presencia por lado ya escaneada (``meta_a``/``meta_b``) y cae
    al eje de comparación cuando no está disponible. No consulta el sistema
    de archivos.
    """
    if row is None:
        return ""
    meta_a = getattr(row, "meta_a", None)
    meta_b = getattr(row, "meta_b", None)
    if meta_a is not None and meta_b is not None:
        in_master = bool(meta_a.exists)
        in_reference = bool(meta_b.exists)
        if in_master and not in_reference:
            return "master"
        if in_reference and not in_master:
            return "reference"
        if in_master and in_reference:
            return "both"
        return ""
    axis = str(getattr(row, "axis_a", "") or "")
    if axis == "new_in_dev":
        return "master"
    if axis == "missing_in_dev":
        return "reference"
    if axis in {"identical", "modified_in_dev", "not_comparable"}:
        return "both"
    return ""


class Row:
    def __init__(
        self,
        path: str,
        owner: str | None,
        destination: str | None,
        axis_a: str,
        axis_b: str,
        incidences: list[str],
        extra: list[str] | None = None,
        git_change: str = "",
        git_stage: str = "",
        perm: str = "",
        selection_key: tuple[str, str] | None = None,
        copy_blockers: tuple[str, ...] = (),
        copy_status: str = "",
        meta_a: RowMeta | None = None,
        meta_b: RowMeta | None = None,
        temporal_state: str = "",
        temporal_reason: str = "",
        warnings: tuple[str, ...] = (),
        relevant: bool = False,
    ):
        self.path = path
        # Absence is represented by an empty value, never by a visible label.
        # A literal user-provided name such as "sin determinar" is data and
        # must not be reclassified as absence.
        self.owner = "" if owner is None else str(owner)
        self.destination = "" if destination is None else str(destination)
        self.axis_a = axis_a
        self.axis_b = axis_b
        self.incidences = incidences
        self.extra = extra or []
        # Desglose orthogonal (no altera axis_a ni axis_b):
        self.git_change = git_change  # contenido | permisos | contenido+permisos
        self.git_stage = git_stage    # staged | unstaged | staged+unstaged
        self.perm = perm              # permisos Dev→repo, vacío si coinciden
        self.selection_key = selection_key
        self.copy_blockers = tuple(copy_blockers)
        self.copy_status = copy_status
        self.meta_a = meta_a
        self.meta_b = meta_b
        self.temporal_state = temporal_state
        self.temporal_reason = temporal_reason
        self.warnings = tuple(warnings)
        self.relevant = bool(relevant)

    @property
    def has_owner(self) -> bool:
        return bool(self.owner)

    @property
    def has_destination(self) -> bool:
        return bool(self.destination)

    @property
    def owner_label(self) -> str:
        return self.owner or NO_OWNER_LABEL

    @property
    def destination_label(self) -> str:
        return self.destination or NO_DESTINATION_LABEL

    @property
    def exec_bit_changed(self) -> bool:
        """Whether the executable bit differs between both sides.

        This is a structural fact derived from file modes, not from the
        human-readable ``perm`` string.
        """
        if self.meta_a is None or self.meta_b is None:
            return False
        if not (self.meta_a.exists and self.meta_b.exists):
            return False
        return bool(
            (int(self.meta_a.mode or 0) & 0o111)
            != (int(self.meta_b.mode or 0) & 0o111)
        )

    @property
    def asterisk(self) -> bool:
        """Dev y árbol de trabajo sincronizados, con diferencia Git frente a HEAD.

        No implica «pendiente de commit»: el pendiente puede estar staged,
        unstaged o en ambos.
        """
        return self.axis_a == "identical" and self.axis_b == "tracked_modified"

    @property
    def perm_marker(self) -> bool:
        """Diferencia exclusiva de permisos Dev→repo (no toca axis_a ni color)."""
        return bool(self.perm)

    def line(self) -> str:
        m = markers(self)
        s = f"  {self.path}" + (f" [{m}]" if m else "")
        s += (
            f"\n    dueño={self.owner_label} destino={self.destination_label} "
            f"A={self.axis_a} B={display_axis_b(self.axis_b)}"
        )
        if self.git_change or self.git_stage:
            change = self.git_change or _git_text("sin detalle")
            stage = self.git_stage or _git_text("sin fase")
            s += f" git=[{change} · {stage}]"
        if self.perm:
            s += f" permisos_dev_repo={self.perm}"
        if self.exec_bit_changed:
            s += " bit_ejecutable_cambiado=1"
        if self.incidences:
            s += f" incidencias={','.join(self.incidences)}"
        if self.copy_blockers:
            from gipler.copy_policy import describe_blockers

            s += "\n    copia=" + "; ".join(describe_blockers(self.copy_blockers))
        for x in self.extra:
            s += f"\n    {x}"
        return s


def markers(row) -> str:
    """Marcadores ortogonales a los ejes (nunca alteran axis_a ni axis_b).

    `*`  → Dev y árbol de trabajo sincronizados con diferencia Git frente a HEAD.
    `⌀`  → diferencia exclusiva de permisos Dev→repo.
    """
    out = ""
    if getattr(row, "asterisk", False):
        out += "*"
    if getattr(row, "perm_marker", False):
        out += "⌀"
    return out


def state_detail(row) -> str:
    """Desglose para la columna de estado: Git (contenido · fase) y permisos.

    Devuelve "" cuando no hay nada que mostrar, de modo que la columna
    conserva exactamente `axis_b` en el caso normal.
    """
    parts: list[str] = []
    git_change = getattr(row, "git_change", "") or ""
    git_stage = getattr(row, "git_stage", "") or ""
    if git_change or git_stage:
        parts.append(git_change or _git_text("sin detalle"))
        parts.append(git_stage or _git_text("sin fase"))
    perm = getattr(row, "perm", "") or ""
    if perm:
        parts.append(f"⌀ {perm}")
        if getattr(row, "exec_bit_changed", False):
            parts.append(_git_text("permiso de ejecución modificado"))
    return " · ".join(parts)


def warnings_text(row) -> str:
    """Motivos visibles en la columna de advertencias."""
    blockers = getattr(row, "copy_blockers", ())
    if blockers:
        from gipler.copy_policy import describe_blockers

        return "; ".join(describe_blockers(blockers))
    return ",".join(row.incidences)


def tooltip_text(row) -> str:
    """Detalle completo para tooltips (GUI y TUI)."""
    m = markers(row)
    d = state_detail(row)
    out = (
        f"{row.path}\n{row.owner_label} -> {row.destination_label} | "
        f"A={row.axis_a} B={display_axis_b(row.axis_b)}"
    )
    if m:
        out += f"\nMarcador: {m}"
    if d:
        out += f"\nDetalle: {d}"
    if row.incidences:
        out += f"\nIncidencias: {','.join(row.incidences)}"
    blockers = getattr(row, "copy_blockers", ())
    if blockers:
        from gipler.copy_policy import describe_blockers

        out += "\nCopia: " + "; ".join(describe_blockers(blockers))
    return out


def _cli_text(source: str) -> str:
    try:
        from PySide6.QtCore import QCoreApplication
    except ImportError:
        return source
    return QCoreApplication.translate("Gipler.CLI", source)


def render_profile(
    profile_name: str,
    work_dir: str,
    source_names: dict[str, str],
    rows_by_source: dict[str, tuple[Row, ...]],
) -> str:
    """Render comparison results using configured source identities and labels."""
    out = [
        _cli_text("# Gipler — informe de análisis · %1").replace(
            "%1", profile_name
        ),
        _cli_text("Directorio de trabajo: %1").replace("%1", work_dir),
        _cli_text("Análisis de solo lectura; no se ejecutaron operaciones."),
        "",
    ]
    for source_id, name in source_names.items():
        rows = list(rows_by_source.get(source_id, ()))
        counts = {
            state: sum(row.axis_a == state for row in rows)
            for state in (
                "new_in_dev",
                "modified_in_dev",
                "identical",
                "missing_in_dev",
                "not_comparable",
            )
        }
        out.append(
            _cli_text("## %1 [%2] (%3 archivos)")
            .replace("%1", name)
            .replace("%2", source_id)
            .replace("%3", str(len(rows)))
        )
        out.append(
            _cli_text("Estados: %1").replace(
                "%1",
                ", ".join(f"{state}={count}" for state, count in counts.items()),
            )
        )
        out.extend(row.line() for row in rows)
        out.append("")
    return "\n".join(out).rstrip() + "\n"

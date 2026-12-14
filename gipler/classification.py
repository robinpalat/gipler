"""Proyecciones comunes de clasificación para Inicio y Diferencias.

Esta capa no escanea, compara ni decide copias. Sólo interpreta datos ya
producidos por ProfileAnalysis, comparator y copy_policy para que las vistas
compartan los mismos criterios.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .profile_analysis import ProfileAnalysis
from .report import Row
from .selection import selection_key_for


class HomeView(StrEnum):
    RELEVANT = "relevantes"
    MISSING_IN_MASTER = "faltantes_maestro"
    MISSING_IN_REFERENCE = "faltantes_referencia"
    EXCLUDED = "excluidos"
    INDETERMINATE = "indeterminados"
    WARNINGS = "advertencias"
    INCIDENCES = "incidencias"
    COPY_BLOCKED = "bloqueos_copia"
    ALL = "todo"


WARNING_GIT_STATES = frozenset({"tracked_modified"})
_PRESENT_IN_MASTER = frozenset(
    {"new_in_dev", "modified_in_dev", "identical", "not_comparable"}
)
_PRESENT_IN_REFERENCE = frozenset(
    {"modified_in_dev", "identical", "missing_in_dev", "not_comparable"}
)
_RELEVANT_DIFFERENCES = frozenset(
    {"new_in_dev", "missing_in_dev", "modified_in_dev"}
)
_GENERIC_ONLY_INCIDENCE = frozenset({"NOT_COMPARABLE"})
_DIRECTORY_KINDS = frozenset({"dir", "directory"})


@dataclass(frozen=True)
class ClassifiedFile:
    source_id: str
    path: str
    present_in_master: bool
    present_in_reference: bool
    comparison: str
    excluded: bool = False
    indeterminate: bool = False
    warnings: tuple[str, ...] = ()
    incidences: tuple[str, ...] = ()
    copy_blockers: tuple[str, ...] = ()
    copy_status: str = ""
    row: Row | None = None
    kind: str = ""
    relevant: bool = False

    def matches(self, view: HomeView | str) -> bool:
        view = HomeView(view)
        if view == HomeView.RELEVANT:
            return is_user_relevant(
                comparison=self.comparison,
                incidences=self.incidences,
                warnings=self.warnings,
                kind=self.kind,
                excluded=self.excluded,
            )
        if view == HomeView.MISSING_IN_MASTER:
            return self.present_in_reference and not self.present_in_master
        if view == HomeView.MISSING_IN_REFERENCE:
            return (
                self.present_in_master
                and not self.present_in_reference
                and not self.excluded
            )
        if view == HomeView.EXCLUDED:
            return self.excluded
        if view == HomeView.INDETERMINATE:
            return self.indeterminate
        if view == HomeView.WARNINGS:
            return bool(self.warnings) and not self.excluded
        if view == HomeView.INCIDENCES:
            return bool(self.incidences) and not self.excluded
        if view == HomeView.COPY_BLOCKED:
            return bool(self.copy_blockers) and not self.excluded
        if view == HomeView.ALL:
            return True
        return False


def _is_directory_kind(kind: str) -> bool:
    return str(kind or "").casefold() in _DIRECTORY_KINDS


def row_presence(row: Row | None) -> tuple[bool, bool]:
    """Presencia física derivada del estado de comparación o de RowMeta."""
    if row is None:
        return False, False
    if row.axis_a in _PRESENT_IN_MASTER or row.axis_a in _PRESENT_IN_REFERENCE:
        return (
            row.axis_a in _PRESENT_IN_MASTER,
            row.axis_a in _PRESENT_IN_REFERENCE,
        )
    return (
        bool(row.meta_a is not None and row.meta_a.exists),
        bool(row.meta_b is not None and row.meta_b.exists),
    )


def row_warning_codes(row: Row | None) -> tuple[str, ...]:
    """Advertencias actuales: Git y warnings propagados del read model."""
    if row is None:
        return ()
    codes = list(getattr(row, "warnings", ()) or ())
    if row.axis_b in WARNING_GIT_STATES and row.axis_b not in codes:
        codes.append(row.axis_b)
    return tuple(codes)


def row_incidence_codes(row: Row | None) -> tuple[str, ...]:
    if row is None:
        return ()
    return tuple(row.incidences)


def row_copy_blockers(
    row: Row | None,
    blocked_keys: set[tuple[str, str]] | None = None,
) -> tuple[str, ...]:
    if row is None:
        return ()
    blockers = list(row.copy_blockers)
    key = selection_key_for(row)
    if key is not None and key in (blocked_keys or set()):
        blockers.append("copy_report_blocked")
    return tuple(dict.fromkeys(blockers))


def is_user_relevant(
    *,
    comparison: str,
    incidences: tuple[str, ...] | list[str] = (),
    warnings: tuple[str, ...] | list[str] = (),
    kind: str = "",
    excluded: bool = False,
) -> bool:
    """User-facing relevance, independent of technical EntryView.relevant."""
    if excluded:
        return False
    if _is_directory_kind(kind) and not (
        warnings or _has_concrete_incidence(incidences)
    ):
        return False
    if comparison in _RELEVANT_DIFFERENCES:
        return True
    if comparison == "not_comparable":
        return bool(warnings or _has_concrete_incidence(incidences))
    return bool(warnings or _has_concrete_incidence(incidences))


def _has_concrete_incidence(
    incidences: tuple[str, ...] | list[str],
) -> bool:
    return bool(set(incidences) - _GENERIC_ONLY_INCIDENCE)


def _row_kind(row: Row | None) -> str:
    if row is None:
        return ""
    for meta in (
        getattr(row, "meta_a", None),
        getattr(row, "meta_b", None),
    ):
        if meta is None or not getattr(meta, "exists", False):
            continue
        kind = str(getattr(meta, "kind", "") or "").casefold()
        if kind:
            return kind
    return ""


def classify_row(
    row: Row,
    *,
    source_id: str | None = None,
    excluded: bool = False,
    indeterminate: bool = False,
    blocked_keys: set[tuple[str, str]] | None = None,
) -> ClassifiedFile:
    present_master, present_reference = row_presence(row)
    return ClassifiedFile(
        source_id=source_id or getattr(row, "destination", ""),
        path=row.path,
        present_in_master=present_master,
        present_in_reference=present_reference,
        comparison=row.axis_a,
        excluded=excluded,
        indeterminate=indeterminate,
        warnings=row_warning_codes(row),
        incidences=row_incidence_codes(row),
        copy_blockers=row_copy_blockers(row, blocked_keys),
        copy_status=getattr(row, "copy_status", ""),
        row=row,
        kind=_row_kind(row),
        relevant=bool(getattr(row, "relevant", False)),
    )


def build_home_classifications(
    analysis: ProfileAnalysis,
    source_id: str,
    *,
    blocked_keys: set[tuple[str, str]] | None = None,
) -> tuple[ClassifiedFile, ...]:
    """Proyecta el inventario maestro y las filas de una referencia.

    La fuente de existencia maestra es el inventario físico. Las filas
    aportan comparación, incidencias y sincronización de la referencia.
    """
    rows = tuple(analysis.rows_by_source.get(source_id, ()))
    row_by_path = {row.path: row for row in rows}
    master_entries = {
        entry.path: entry
        for entry in (*analysis.inventory.included, *analysis.inventory.excluded)
        if entry.kind != "directory"
    }
    excluded_paths = {
        entry.path for entry in analysis.inventory.excluded
    }
    excluded_paths.update(entry.path for entry in analysis.excluded_entries)
    indeterminate_paths = {entry.path for entry in analysis.indeterminate}
    paths = set(master_entries)
    paths.update(row_by_path)
    paths.update(excluded_paths)
    paths.update(indeterminate_paths)

    records: list[ClassifiedFile] = []
    for path in sorted(paths, key=lambda value: (value.casefold(), value)):
        row = row_by_path.get(path)
        present_master = path in master_entries
        present_reference = False
        comparison = "n/a"
        if row is not None:
            row_master, present_reference = row_presence(row)
            present_master = present_master or row_master
            comparison = row.axis_a
        elif path in excluded_paths:
            if not present_master:
                present_reference = True
        # Sin fila de comparación no se inventa un estado: la existencia y
        # la comparación son dimensiones independientes.
        records.append(
            ClassifiedFile(
                source_id=source_id,
                path=path,
                present_in_master=present_master,
                present_in_reference=present_reference,
                comparison=comparison,
                excluded=path in excluded_paths,
                indeterminate=path in indeterminate_paths,
                warnings=row_warning_codes(row),
                incidences=row_incidence_codes(row),
                copy_blockers=row_copy_blockers(row, blocked_keys),
                copy_status=getattr(row, "copy_status", "") if row else "",
                row=row,
                kind=(
                    str(getattr(master_entries.get(path), "kind", "") or "")
                    or _row_kind(row)
                ),
                relevant=bool(getattr(row, "relevant", False)),
            )
        )
    return tuple(records)


def view_counts(
    classifications: tuple[ClassifiedFile, ...] | list[ClassifiedFile],
) -> dict[HomeView, int]:
    """Cuenta cada vista con el mismo criterio usado por sus predicados."""
    return {
        view: sum(1 for item in classifications if item.matches(view))
        for view in HomeView
    }

"""Mapping helpers for the GUI's PSR comparison perspectives.

This module consumes only public read models. Historical perspectives are
observational and must never be used as an operation source.
"""
from __future__ import annotations

from gipler.report import Row, RowMeta

PERSPECTIVE_ACTUAL = "actual"
PERSPECTIVE_PSR_REFERENCE = "psr_reference"
PERSPECTIVE_PSR_MASTER = "psr_master"

PERSPECTIVE_LABELS = {
    PERSPECTIVE_ACTUAL: "Estado actual",
    PERSPECTIVE_PSR_REFERENCE: "Cambios desde la última aceptación",
    PERSPECTIVE_PSR_MASTER: "Master frente al estado aceptado",
}

PSR_AXIS_A_LABELS = {
    "todos": "Todos",
    "new_in_dev": "Añadido",
    "modified_in_dev": "Contenido diferente",
    "identical": "Sin cambios",
    "missing_in_dev": "Eliminado",
    "not_comparable": "No comparable",
    "diferencias": "Diferencias",
    "git": "Git",
    "formatos": "Formatos",
}

PSR_CATEGORY_TO_AXIS = {
    "UNCHANGED": "identical",
    "ADDED": "new_in_dev",
    "REMOVED": "missing_in_dev",
    "CONTENT_DIFFERENT": "modified_in_dev",
    "TYPE_DIFFERENT": "not_comparable",
    "NOT_COMPARABLE": "not_comparable",
}


def relation_for(view, perspective: str):
    if perspective == PERSPECTIVE_PSR_REFERENCE:
        return getattr(view, "psr_reference", None)
    if perspective == PERSPECTIVE_PSR_MASTER:
        return getattr(view, "psr_master", None)
    return None


def perspective_available(view, perspective: str) -> bool:
    relation = relation_for(view, perspective)
    return bool(relation is not None and relation.status == "AVAILABLE")


def rows_from_psr_relation(relation, reference_id: str) -> list[Row]:
    if relation is None:
        return []
    rows: list[Row] = []
    for entry in relation.entries:
        axis_a = PSR_CATEGORY_TO_AXIS.get(entry.category, "not_comparable")
        incidences = list(entry.evidence)
        if entry.category in ("TYPE_DIFFERENT", "NOT_COMPARABLE"):
            if entry.category not in incidences:
                incidences.append(entry.category)
        if entry.category == "TYPE_DIFFERENT" and "type_conflict" not in incidences:
            incidences.append("type_conflict")
        rows.append(Row(
            path=entry.relative_path,
            owner=reference_id,
            destination=reference_id,
            axis_a=axis_a,
            axis_b=entry.category,
            incidences=incidences,
            perm="PERMISSIONS" if entry.permissions_different else "",
            meta_a=RowMeta(
                exists=bool(entry.snapshot_kind),
                kind=entry.snapshot_kind,
            ),
            meta_b=RowMeta(
                exists=bool(entry.current_kind),
                kind=entry.current_kind,
            ),
            temporal_state=getattr(entry, "temporal_state", ""),
            temporal_reason=getattr(entry, "temporal_reason", ""),
        ))
    return rows


def perspective_context_text(view, perspective: str) -> str:
    relation = relation_for(view, perspective)
    if relation is None:
        return ""
    snapshot = _short(view.snapshot_id)
    revision = _short(view.workspace_revision)
    parts = [
        f"Snapshot: {snapshot or '—'}",
        f"rev: {revision or '—'}",
        f"estado: {relation.status}",
    ]
    if view.status == "MIXED":
        parts.append("MIXED")
        reference_status = _value(
            getattr(getattr(view, "psr_reference", None), "status", "")
        )
        master_status = _value(
            getattr(getattr(view, "psr_master", None), "status", "")
        )
        if reference_status or master_status:
            parts.append(
                f"ref: {reference_status or '—'} · master: {master_status or '—'}"
            )
    freshness = _value(getattr(view, "freshness", ""))
    validity = _value(getattr(view, "validity", ""))
    if freshness:
        parts.append(f"frescura: {freshness}")
    if validity:
        parts.append(f"validez: {validity}")
    causes = tuple(relation.causes or getattr(view, "causes", ()))
    if causes:
        parts.append("causa: " + "; ".join(causes))
    return " · ".join(parts)


def perspective_unavailable_message(view, perspective: str) -> str:
    label = PERSPECTIVE_LABELS.get(perspective, perspective)
    relation = relation_for(view, perspective)
    if relation is None:
        return f"La perspectiva «{label}» no está disponible."
    status = relation.status
    if status == "ROOT_IDENTITY_INCOMPATIBLE":
        return (
            "La raíz actual de Reference no coincide con la identidad del "
            "snapshot aceptado; se muestra la perspectiva Actual."
        )
    if status == "SNAPSHOT_UNAVAILABLE":
        return (
            "El snapshot activo no está disponible o no supera la verificación "
            "de integridad; se muestra la perspectiva Actual."
        )
    if status == "NO_ACCEPTED_PSR":
        return (
            "No hay un snapshot aceptado para esta Reference; se muestra la "
            "perspectiva Actual."
        )
    if status == "NOT_EVALUATED":
        causes = tuple(relation.causes or getattr(view, "causes", ()))
        suffix = f" Causa: {'; '.join(causes)}." if causes else ""
        return (
            f"La perspectiva «{label}» no pudo evaluarse en este análisis."
            f"{suffix} Se muestra la perspectiva Actual."
        )
    return f"La perspectiva «{label}» no está disponible; se muestra Actual."


def perspective_titles(perspective: str, reference_title: str) -> tuple[str, str]:
    if perspective == PERSPECTIVE_PSR_REFERENCE:
        return "Snapshot", reference_title
    if perspective == PERSPECTIVE_PSR_MASTER:
        return "Snapshot", "Maestro"
    return "Dev", reference_title


def _short(value: object, limit: int = 12) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _value(value: object) -> str:
    return str(getattr(value, "value", value) or "")

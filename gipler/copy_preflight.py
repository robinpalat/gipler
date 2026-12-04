"""Clasificación preventiva de operaciones de copia.

Reutiliza build_operations() y la política única de copy_policy. No
ejecuta escrituras ni crea un motor alternativo: agrupa el resultado real
del motor para el panel de Inicio y para la validación previa a ejecutar.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QCoreApplication

from .copy_engine import Op, build_operations
from .copy_policy import BLOCKING_INCIDENCES, describe_blocker, describe_blockers
from .selection import selection_key_for

GROUP_SAFE = "safe"
GROUP_PERMISSIONS = "permissions"
GROUP_ATTRIBUTES = "attributes"
GROUP_WARNINGS = "warnings"
GROUP_CONFLICTS = "conflicts"
GROUP_BLOCKED = "blocked"


def _copy_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Copy", source)

GROUP_DEFINITIONS = (
    (GROUP_SAFE, "Contenido seguro", "safe", "✓"),
    (GROUP_PERMISSIONS, "Solo cambios de permisos", "attention", "!"),
    (GROUP_ATTRIBUTES, "Cambios de atributos", "attention", "!"),
    (GROUP_WARNINGS, "Con advertencias", "attention", "!"),
    (GROUP_CONFLICTS, "Conflictos o sobrescrituras", "blocked", "×"),
    (GROUP_BLOCKED, "Bloqueadas o no elegibles", "blocked", "×"),
)

CONFLICT_BLOCKERS = frozenset(
    {
        "destino_con_modificacion_local",
        "destino_ignorado",
        "destino_untracked_no_sobrescribir",
        "presente_en_ambos_repos: resolucion_manual",
        "destino_cambio_desde_analisis",
        "destino_desaparecio",
        "destino_aparecio",
    }
)


@dataclass(frozen=True)
class CopyItem:
    key: tuple[str, str] | None
    path: str
    destination: str
    destination_name: str
    category: str
    status: str
    blockers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    note: str = ""

    @property
    def details(self) -> str:
        parts: list[str] = []
        if self.blockers:
            parts.extend(describe_blockers(self.blockers))
        if self.warnings:
            parts.append(
                _copy_text("Advertencias: %1").replace(
                    "%1", ", ".join(describe_blocker(code) for code in self.warnings)
                )
            )
        if self.note:
            parts.append(self.note)
        return " · ".join(parts)


@dataclass(frozen=True)
class CopyReport:
    groups: dict[str, tuple[CopyItem, ...]]
    safe_keys: frozenset[tuple[str, str]]
    executable_keys: frozenset[tuple[str, str]]
    warning_keys: frozenset[tuple[str, str]]
    permission_keys: frozenset[tuple[str, str]]
    attribute_keys: frozenset[tuple[str, str]]
    conflict_keys: frozenset[tuple[str, str]]
    blocked_keys: frozenset[tuple[str, str]]

    def selected_executable(self, selected_keys) -> int:
        return len(set(selected_keys) & self.executable_keys)


def _row_warnings(row) -> tuple[str, ...]:
    blocking = BLOCKING_INCIDENCES
    return tuple(
        dict.fromkeys(
            str(code)
            for code in getattr(row, "incidences", ())
            if str(code) not in blocking
        )
    )


def _has_content_change(row) -> bool:
    return getattr(row, "axis_a", "") in ("new_in_dev", "modified_in_dev")


def _permission_note(row, prefix: str) -> str:
    note = _copy_text(prefix) + str(row.perm)
    if getattr(row, "exec_bit_changed", False):
        note += " · " + _copy_text("permiso de ejecución modificado")
    return note


def analyze_copy(
    rows,
    selected_keys,
    dev: str,
    repos: dict[str, str],
    snapshot: dict,
    *,
    destination_names: dict[str, str] | None = None,
    operations: list[Op] | None = None,
) -> CopyReport:
    """Clasifica todas las filas copiables y no copiables de una instantánea."""
    names = dict(destination_names or {})
    candidates: dict[tuple[str, str], object] = {}
    unkeyed: dict[tuple[str, str], object] = {}
    for row in rows or ():
        if getattr(row, "axis_b", "") == "ignored":
            continue
        if "excluded" in getattr(row, "incidences", ()):
            continue
        key = selection_key_for(row)
        if key is None:
            fallback = (
                str(getattr(row, "destination", "") or ""),
                str(getattr(row, "path", "") or ""),
            )
            if fallback[0] and fallback[1] and (
                getattr(row, "axis_a", "")
                in ("new_in_dev", "modified_in_dev", "missing_in_dev", "not_comparable")
                or getattr(row, "perm", "")
            ):
                unkeyed.setdefault(fallback, row)
            continue
        candidates.setdefault(key, row)

    operations = (
        list(operations)
        if operations is not None
        else build_operations(
            list(candidates.values()),
            set(candidates),
            dev,
            repos,
            snapshot,
        )
    )
    op_by_key = {(op.destination, op.path): op for op in operations}

    grouped: dict[str, list[CopyItem]] = {
        group_id: [] for group_id, _title, _severity, _indicator in GROUP_DEFINITIONS
    }
    safe_keys: set[tuple[str, str]] = set()
    warning_keys: set[tuple[str, str]] = set()
    permission_keys: set[tuple[str, str]] = set()
    attribute_keys: set[tuple[str, str]] = set()
    conflict_keys: set[tuple[str, str]] = set()
    blocked_keys: set[tuple[str, str]] = set()

    for key, row in candidates.items():
        op = op_by_key.get(key)
        if op is None:
            continue
        destination_name = names.get(key[0], key[0])
        warnings = _row_warnings(row)
        note = ""
        if op.status == "identica":
            if getattr(row, "perm", ""):
                if getattr(row, "exec_bit_changed", False):
                    category = GROUP_ATTRIBUTES
                    attribute_keys.add(key)
                else:
                    category = GROUP_PERMISSIONS
                    permission_keys.add(key)
                note = _permission_note(
                    row, "Cambio exclusivo de permisos/atributos: "
                )
            else:
                continue
        elif op.status == "copiable":
            if warnings:
                category = GROUP_WARNINGS
                warning_keys.add(key)
            else:
                category = GROUP_SAFE
                safe_keys.add(key)
        else:
            blockers = tuple(getattr(op, "blockers", ()) or ())
            if set(blockers) & CONFLICT_BLOCKERS:
                category = GROUP_CONFLICTS
                conflict_keys.add(key)
            else:
                category = GROUP_BLOCKED
                blocked_keys.add(key)
            note = ""
        if getattr(row, "perm", "") and category == GROUP_SAFE:
            note = _permission_note(row, "Incluye cambio de permisos: ")
        grouped[category].append(
            CopyItem(
                key=key,
                path=key[1],
                destination=key[0],
                destination_name=destination_name,
                category=category,
                status=op.status,
                blockers=tuple(getattr(op, "blockers", ()) or ()),
                warnings=warnings,
                note=note,
            )
        )

    for (destination, path), row in unkeyed.items():
        blocker_codes = tuple(getattr(row, "copy_blockers", ()) or ())
        permission_only = bool(getattr(row, "perm", "")) and not _has_content_change(
            row
        )
        if permission_only:
            if getattr(row, "exec_bit_changed", False):
                category = GROUP_ATTRIBUTES
                attribute_keys.add((destination, path))
            else:
                category = GROUP_PERMISSIONS
                permission_keys.add((destination, path))
            note = _permission_note(
                row, "Cambio exclusivo de permisos/atributos: "
            )
        elif set(blocker_codes) & CONFLICT_BLOCKERS:
            category = GROUP_CONFLICTS
            conflict_keys.add((destination, path))
            note = ""
        elif getattr(row, "axis_a", "") == "missing_in_dev":
            category = GROUP_BLOCKED
            blocked_keys.add((destination, path))
            note = _copy_text("No existe en Dev; no se puede copiar en esta dirección.")
        elif getattr(row, "axis_a", "") == "not_comparable":
            category = GROUP_BLOCKED
            blocked_keys.add((destination, path))
            note = _copy_text("Sin huella comparable; requiere revisión.")
        else:
            category = GROUP_BLOCKED
            blocked_keys.add((destination, path))
            note = _copy_text("Sin una clave de destino única para copiar.")
        grouped[category].append(
            CopyItem(
                key=None,
                path=path,
                destination=destination,
                destination_name=names.get(destination, destination),
                category=category,
                status="no_elegible",
                blockers=blocker_codes,
                warnings=_row_warnings(row),
                note=note,
            )
        )

    groups = {
        group_id: tuple(
            sorted(items, key=lambda item: (item.path.casefold(), item.destination))
        )
        for group_id, items in grouped.items()
    }
    executable = safe_keys | warning_keys
    return CopyReport(
        groups=groups,
        safe_keys=frozenset(safe_keys),
        executable_keys=frozenset(executable),
        warning_keys=frozenset(warning_keys),
        permission_keys=frozenset(permission_keys),
        attribute_keys=frozenset(attribute_keys),
        conflict_keys=frozenset(conflict_keys),
        blocked_keys=frozenset(blocked_keys),
    )

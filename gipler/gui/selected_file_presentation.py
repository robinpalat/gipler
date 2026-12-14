from __future__ import annotations

import base64
import html
import os
from datetime import datetime

from PySide6.QtCore import QCoreApplication
from functools import lru_cache

from gipler.gui import icons
from gipler.gui.theme import PALETTES
from gipler.report import display_axis_b

_MARKER_PADDING_X = 8


def _home_text(source: str) -> str:
    return QCoreApplication.translate("Gipler.Home", source)

STATE_COLORS = {
    "oscuro": {
        "new": "#8FBF95",
        "modified": "#87A9C9",
        "warning": "#C9975F",
    },
    "claro": {
        "new": "#4F7F5B",
        "modified": "#4F6F8F",
        "warning": "#9A6528",
    },
}

_AXIS_STATES = {
    "identical": "Idéntico",
    "new_in_dev": "Nuevo",
    "modified_in_dev": "Modificado",
    "missing_in_dev": "Ausente",
    "not_comparable": "No comparable",
    "n/a": "No aplicable",
    "tracked_clean": "Sin cambios",
    "tracked_modified": "Modificado",
    "untracked": "Sin seguimiento",
    "ignored": "Ignorado",
    "ambiguous": "Pertenencia ambigua",
    "Conflicto": "Conflicto",
    "Nuevo sin preparar": "Sin seguimiento",
    "Ignorado": "Ignorado",
    "Preparado y modificado sin preparar": "Preparado y con cambios pendientes",
    "Nuevo preparado": "Nuevo preparado",
    "Eliminado preparado": "Eliminado preparado",
    "Renombrado preparado": "Renombrado preparado",
    "Preparado": "Preparado",
    "Eliminado sin preparar": "Eliminado sin preparar",
    "Modificado sin preparar": "Modificado sin preparar",
    "Tracked sin cambios": "Sin cambios",
}

_GIT_STATUS_OVERRIDES = {
    "UNTRACKED": "Sin seguimiento",
    "STAGED_AND_UNSTAGED": "Preparado y con cambios pendientes",
    "TRACKED_CLEAN": "Sin cambios",
}

_STATE_CATEGORIES = {
    "new_in_dev": "new",
    "modified_in_dev": "modified",
    "ambiguous": "warning",
    "CONFLICT": "warning",
}

_GIT_CHANGES = {
    "contenido": "Contenido modificado",
    "permisos": "Permisos modificados",
    "contenido+permisos": "Contenido y permisos modificados",
    "sin detalle": "Sin información adicional",
}

_GIT_STAGES = {
    "staged": "Preparado para confirmar",
    "unstaged": "Sin preparar",
    "staged+unstaged": "Preparado y con cambios pendientes",
    "sin fase": "Sin estado de preparación",
}

_INCIDENCES = {
    "shared_file": "Archivo compartido",
    "ambiguous": "Pertenencia ambigua",
    "symlink_escapes_allowed_dirs": "Enlace fuera de las carpetas permitidas",
    "exclusive_membership_conflict": "Conflicto de pertenencia",
    "invalid_destination_mapping": "Configuración de destino no válida",
    "conflicting_destination_mapping": "Destinos incompatibles",
    "excluded": "Excluido",
}

_KINDS = {
    "file": "Archivo",
    "symlink": "Enlace simbólico",
    "dir": "Carpeta",
}


def state_colors(theme: str) -> dict[str, str]:
    return STATE_COLORS.get(theme, STATE_COLORS["oscuro"])


def marker_colors(theme: str) -> dict[str, str]:
    palette = PALETTES.get(theme, PALETTES["oscuro"])
    return {"background": palette["panel2"], "text": palette["texto"]}


def _escape(value) -> str:
    return html.escape(str(value), quote=True)


def _label(text: str, color: str = "") -> str:
    style = f"color:{color}; font-weight:600;" if color else "font-weight:600;"
    return f'<span style="{style}">{_escape(_home_text(text))}:</span>'


@lru_cache(maxsize=8)
def _marker_padding(background: str) -> str:
    width = _MARKER_PADDING_X
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="11">'
        f'<rect width="{width}" height="11" fill="{background}"/></svg>'
    )
    payload = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return (
        f'<img src="data:image/svg+xml;base64,{payload}" '
        f'width="{width}" height="11" style="vertical-align:middle;">'
    )


def _directory_marker(name: str, colors: dict[str, str]) -> str:
    padding = _marker_padding(colors["background"])
    return (
        f'<span style="background-color:{colors["background"]}; '
        f'color:{colors["text"]}; font-weight:600; border-radius:0px; '
        f'padding:1px {_MARKER_PADDING_X}px; line-height:inherit;">'
        f"{padding}{_escape(name)}{padding}</span>"
    )


@lru_cache(maxsize=8)
def _file_icon(icon_color: str) -> str:
    svg = icons.svg_source("file-text", icon_color)
    payload = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return (
        f'<img src="data:image/svg+xml;base64,{payload}" '
        'width="13" height="13" style="vertical-align:middle;">'
    )


def _format_state(value) -> str:
    if value is None or value == "":
        return _home_text("No aplicable")
    text = str(value)
    if text in _AXIS_STATES:
        return _home_text(_AXIS_STATES[text])
    return _home_text(_GIT_STATUS_OVERRIDES.get(text, display_axis_b(text)))


def _state_html(value, colors: dict[str, str]) -> str:
    state = _format_state(value)
    category = _STATE_CATEGORIES.get(str(value or ""))
    color = ""
    if category == "new":
        color = colors["new"]
    elif category == "modified":
        color = colors["modified"]
    elif category == "warning":
        color = colors["warning"]
    if not color:
        return _escape(state)
    return (
        f'<span style="color:{color}; font-weight:600;">'
        f"{_escape(state)}</span>"
    )


def _format_size(value) -> str:
    try:
        size = int(str(value))
    except (TypeError, ValueError):
        return str(value)
    if size < 0:
        return str(value)
    units = ("B", "KB", "MB", "GB", "TB")
    number = float(size)
    unit = 0
    while number >= 1024 and unit < len(units) - 1:
        number /= 1024
        unit += 1
    if unit == 0:
        return f"{size} B"
    if number < 10:
        text = f"{number:.1f}".rstrip("0").rstrip(".").replace(".", ",")
    else:
        text = f"{number:.0f}"
    return f"{text} {units[unit]}"


def _format_permissions(value) -> str:
    if isinstance(value, int):
        return f"{value:03o}"
    text = str(value)
    return text[2:] if text.startswith("0o") else text


def _format_bool(value) -> str:
    if isinstance(value, bool):
        return _home_text("Sí") if value else _home_text("No")
    text = str(value).strip().lower()
    if text == "true":
        return _home_text("Sí")
    if text == "false":
        return _home_text("No")
    return str(value)


def _format_kind(value) -> str:
    text = str(value)
    return _home_text(_KINDS.get(text, text))


def _format_date(value) -> str:
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value)).strftime(
                "%d/%m/%Y %H:%M:%S"
            )
        except (OSError, OverflowError, ValueError):
            return str(value)
    text = str(value)
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text
    return parsed.strftime("%d/%m/%Y %H:%M:%S")


def _permission_detail(value, exec_bit_changed: bool = False) -> str:
    parts = [part.strip() for part in str(value).split(" · ") if part.strip()]
    modes = parts[0] if parts else str(value)
    modes = " ".join(modes.replace("→", " → ").split())
    rendered = [f"{_label('Permisos')} {_escape(modes)}"]
    if exec_bit_changed:
        rendered.append(_escape(_home_text("Cambió el permiso de ejecución.")))
    rendered.extend(_escape(extra) for extra in parts[1:])
    return " · ".join(rendered)


def _detail_line(row) -> str:
    rendered: list[str] = []
    change = str(getattr(row, "git_change", "") or "")
    stage = str(getattr(row, "git_stage", "") or "")
    if change or stage:
        rendered.append(
            _escape(_home_text(_GIT_CHANGES.get(change, change or "Sin información adicional")))
        )
        rendered.append(
            _escape(_home_text(_GIT_STAGES.get(stage, stage or "Sin estado de preparación")))
        )
    permission = str(getattr(row, "perm", "") or "")
    if permission:
        rendered.append(
            _permission_detail(
                permission, getattr(row, "exec_bit_changed", False)
            )
        )
    if not rendered:
        return ""
    return f"{_label('Detalle')} " + " · ".join(rendered)


def _incidence_text(value, destination_names: dict[str, str]) -> str:
    text = str(value)
    if text in _INCIDENCES:
        return _home_text(_INCIDENCES[text])
    prefixes = (
        ("invalid_destination_mapping:", "Configuración de destino no válida"),
        ("conflicting_destination_mapping:", "Destinos incompatibles"),
    )
    for prefix, label in prefixes:
        if text.startswith(prefix):
            target = text[len(prefix):]
            name = str(destination_names.get(target, "") or "").strip()
            label = _home_text(label)
            return f"{label} ({name})" if name else label
    return _home_text("Incidencia no reconocida: %1").replace("%1", text)


def _warnings_line(
    row,
    destination_names: dict[str, str],
    colors: dict[str, str],
) -> str:
    incidences = list(getattr(row, "incidences", ()) or ())
    if incidences:
        value = " · ".join(
            _incidence_text(incidence, destination_names)
            for incidence in incidences
        )
        return (
            f"{_label('Advertencias', colors['warning'])} "
            f"{_escape(value)}"
        )
    return f"{_label('Advertencias')} {_home_text('Ninguna')}"


def _restrictions_line(row, colors: dict[str, str]) -> str:
    blockers = tuple(getattr(row, "copy_blockers", ()) or ())
    if not blockers:
        return ""
    from gipler.copy_policy import describe_blockers

    values = []
    for code, message in zip(blockers, describe_blockers(blockers)):
        text = str(message)
        values.append(
            _home_text("Restricción no reconocida: %1").replace("%1", text)
            if text == str(code)
            else text
        )
    return (
        f"{_label('Restricciones de copia', colors['warning'])} "
        f"{_escape('; '.join(values))}"
    )


def _physical_lines(metadata: dict) -> list[str]:
    data = metadata or {}
    availability = str(data.get("availability") or "")
    if availability == "no_location":
        return [_home_text("Sin ubicación")]
    if availability == "no_destination":
        return [_home_text("Sin destino")]
    if not data.get("exists", False):
        return [_home_text("No existe")]

    first: list[str] = []
    if data.get("kind"):
        first.append(_escape(_format_kind(data["kind"])))
    if "size" in data:
        first.append(_escape(_format_size(data["size"])))
    if "mode" in data:
        first.append(
            f"{_label('Permisos')} {_escape(_format_permissions(data['mode']))}"
        )
    if "executable" in data:
        first.append(
            f"{_label('Ejecutable')} {_escape(_format_bool(data['executable']))}"
        )

    lines = [" · ".join(first)] if first else []
    second: list[str] = []
    if data.get("mtime"):
        second.append(
            f"{_label('Modificado')} {_escape(_format_date(data['mtime']))}"
        )
    if data.get("link_target"):
        second.append(
            f"{_label('Apunta a')} {_escape(data['link_target'])}"
        )
    if second:
        lines.append(" · ".join(second))
    if data.get("sha256"):
        lines.append(
            f"{_label('SHA-256')} {_escape(data['sha256'])}"
        )
    elif data.get("hash_state") == "unreadable":
        lines.append(f"{_label('SHA-256')} {_home_text('No se pudo leer')}")
    return lines


def _section_heading(title: str, primary: str, border: str) -> str:
    return (
        f'<div style="margin-top:10px; padding-bottom:3px; '
        f'border-bottom:1px solid {border};">'
        f'<span style="color:{primary}; font-size:11px; font-weight:600;">'
        f"{_escape(_home_text(title))}</span></div>"
    )


def _label_cell(label: str, secondary: str) -> str:
    return (
        f'<td valign="top" width="86" style="color:{secondary}; '
        f'padding:1px 8px 1px 0;">'
        f"{_escape(_home_text(label))}:</td>"
    )


def _location_table(
    dev_state: str,
    reference_state: str,
    dev_path: str,
    reference_path: str,
    dev_name: str,
    reference_name: str,
    owner: str,
    destination_name: str,
    show_destination: bool,
    primary: str,
    secondary: str,
) -> str:
    rows = [
        "<tr>"
        + _label_cell("Maestro", secondary)
        + f'<td valign="top" style="color:{primary}; padding:1px 0;">'
        f"{_escape(dev_name)} {dev_state}</td></tr>",
        "<tr>"
        + _label_cell("Ruta", secondary)
        + '<td valign="top" style="padding:0 0 3px 0; '
        f'font-family:monospace; color:{secondary};">'
        f"{_escape(dev_path or _home_text('(sin ubicación)'))}</td></tr>",
        "<tr>"
        + _label_cell("Referencia", secondary)
        + f'<td valign="top" style="color:{primary}; padding:1px 0;">'
        f"{_escape(reference_name)} {reference_state}</td></tr>",
        "<tr>"
        + _label_cell("Ruta", secondary)
        + '<td valign="top" style="padding:0 0 3px 0; '
        f'font-family:monospace; color:{secondary};">'
        f"{_escape(reference_path or _home_text('(sin destino)'))}</td></tr>",
        "<tr>"
        + _label_cell("Ámbito", secondary)
        + f'<td valign="top" style="color:{primary}; padding:1px 0;">'
        f"{_escape(owner or '—')}</td></tr>",
    ]
    if show_destination:
        rows.append(
            "<tr>"
            + _label_cell("Destino", secondary)
            + f'<td valign="top" style="color:{primary}; padding:1px 0;">'
            f"{_escape(destination_name)}</td></tr>"
        )
    return (
        '<table width="100%" cellspacing="0" cellpadding="0" '
        'style="margin-top:2px;">'
        + "".join(rows)
        + "</table>"
    )


def _availability(meta: dict) -> str:
    data = meta or {}
    availability = str(data.get("availability") or "")
    if availability == "no_location":
        return _home_text("Sin ubicación")
    if availability == "no_destination":
        return _home_text("Sin destino")
    return _home_text("Existe") if data.get("exists", False) else _home_text("No existe")


def _status_section(
    row,
    destination_names: dict[str, str],
    colors: dict[str, str],
    dev_meta: dict,
    repo_meta: dict,
    dev_name: str,
    reference_name: str,
) -> str:
    lines = [_warnings_line(row, destination_names, colors)]
    restrictions = _restrictions_line(row, colors)
    if restrictions:
        lines.append(restrictions)
    detail = _detail_line(row)
    if detail:
        lines.append(detail)
    lines.append(
        f"{_label('Disponibilidad')} "
        f"{_escape(dev_name)}: {_escape(_availability(dev_meta))} · "
        f"{_escape(reference_name)}: {_escape(_availability(repo_meta))}"
    )
    return "".join(
        f'<div style="padding:1px 0;">{line}</div>' for line in lines
    )


def _property_fields(meta: dict) -> tuple[str, str, str, str]:
    data = meta or {}
    if not data.get("exists", False):
        return ("", "", "", "")
    type_and_size: list[str] = []
    if data.get("kind"):
        type_and_size.append(_escape(_format_kind(data["kind"])))
    if "size" in data:
        type_and_size.append(_escape(_format_size(data["size"])))
    permissions: list[str] = []
    if "mode" in data:
        permissions.append(
            f"{_label('Permisos')} "
            f"{_escape(_format_permissions(data['mode']))}"
        )
    if "executable" in data:
        permissions.append(
            f"{_label('Ejecutable')} {_escape(_format_bool(data['executable']))}"
        )
    modified = ""
    if data.get("mtime"):
        modified = (
            f"{_label('Modificado')} {_escape(_format_date(data['mtime']))}"
        )
    link_target = ""
    if data.get("link_target"):
        link_target = (
            f"{_label('Apunta a')} {_escape(data['link_target'])}"
        )
    return (
        " · ".join(type_and_size),
        " · ".join(permissions),
        modified,
        link_target,
    )


def _properties_table(
    dev_meta: dict,
    repo_meta: dict,
    primary: str,
    secondary: str,
) -> str:
    left = _property_fields(dev_meta)
    right = _property_fields(repo_meta)
    if not any(left) and not any(right):
        return ""
    if not any(right):
        body = "".join(
            '<tr><td valign="top" '
            f'style="color:{primary}; padding:1px 0;">{value}</td></tr>'
            for value in left
            if value
        )
        return (
            '<table width="100%" cellspacing="0" cellpadding="0" '
            'style="margin-top:2px;">'
            + body
            + "</table>"
        )
    if not any(left):
        body = "".join(
            '<tr><td valign="top" '
            f'style="color:{primary}; padding:1px 0;">{value}</td></tr>'
            for value in right
            if value
        )
        return (
            '<table width="100%" cellspacing="0" cellpadding="0" '
            'style="margin-top:2px;">'
            + body
            + "</table>"
        )
    header = (
        "<tr>"
        f'<td style="color:{secondary}; font-size:10px; font-weight:700; '
        f'padding:1px 8px 1px 0;">{_escape(_home_text("Maestro"))}</td>'
        f'<td style="color:{secondary}; font-size:10px; font-weight:700; '
        f'padding:1px 0;">{_escape(_home_text("Referencia"))}</td>'
        "</tr>"
    )
    body = []
    for left_value, right_value in zip(left, right):
        if not left_value and not right_value:
            continue
        body.append(
            "<tr>"
            f'<td valign="top" style="color:{primary}; padding:1px 8px 1px 0;">'
            f"{left_value}</td>"
            f'<td valign="top" style="color:{primary}; padding:1px 0;">'
            f"{right_value}</td>"
            "</tr>"
        )
    return (
        '<table width="100%" cellspacing="0" cellpadding="0" '
        'style="margin-top:2px;">'
        + header
        + "".join(body)
        + "</table>"
    )


def _copy_link(value: str, accent: str) -> str:
    target = "copy-sha256:" + _escape(value)
    return (
        f'<a href="{target}" style="color:{accent}; '
        f'text-decoration:none;">{_escape(_home_text("Copiar"))}</a>'
    )


def _integrity_section(
    dev_meta: dict,
    repo_meta: dict,
    dev_name: str,
    reference_name: str,
    primary: str,
    accent: str,
    secondary: str,
) -> str:
    lines: list[str] = []
    for meta, name in ((dev_meta, dev_name), (repo_meta, reference_name)):
        data = meta or {}
        digest = str(data.get("sha256") or "")
        if digest:
            lines.append(
                f'<div style="padding:1px 0;">{_escape(name)} '
                f'{_label("SHA-256")} '
                f'<span style="font-family:monospace; font-size:8px; color:{primary};">'
                f"{_escape(digest)}</span> {_copy_link(digest, accent)}</div>"
            )
        elif data.get("hash_state") == "unreadable":
            lines.append(
                f'<div style="padding:1px 0;">{_escape(name)} '
                f'{_label("SHA-256")} '
                f'<span style="color:{secondary};">'
                f"{_escape(_home_text('No se pudo leer'))}</span></div>"
            )
    return "".join(lines)


def render_selected_file(
    row,
    dev_meta: dict,
    repo_meta: dict,
    *,
    dev_path: str,
    reference_path: str,
    dev_name: str,
    reference_name: str,
    destination_name: str,
    destination_names: dict[str, str] | None = None,
    theme: str = "oscuro",
    primary_color: str = "#E5EAF0",
    icon_color: str = "",
    marker: str = "",
) -> str:
    colors = state_colors(theme)
    palette = PALETTES.get(theme, PALETTES["oscuro"])
    border = palette["borde"]
    accent = palette["acento"]
    secondary = palette["texto2"]
    names = dict(destination_names or {})
    default_icon = "#8A9099" if theme == "oscuro" else "#6B7280"
    icon = _file_icon(icon_color or default_icon)
    path = str(getattr(row, "path", "") or "")
    file_name = os.path.basename(path.rstrip("/")) or path

    heading = (
        f'<div style="margin-bottom:2px; color:{primary_color}; '
        f'font-size:12px; font-weight:600;">'
        f"{icon} {_escape(file_name)}</div>"
    )
    route = (
        f'<div style="padding-bottom:2px;">'
        f"{_label('Ruta relativa')} {_escape(path)}"
    )
    if marker:
        route += f"  [{_escape(marker)}]"
    if reference_name != destination_name:
        route += f" · {_label('Destino')} {_escape(destination_name)}"
    route += "</div>"

    location = _section_heading("Ubicación", primary_color, border)
    location += _location_table(
        _state_html(getattr(row, "axis_a", None), colors),
        _state_html(getattr(row, "axis_b", None), colors),
        dev_path,
        reference_path,
        dev_name,
        reference_name,
        str(getattr(row, "owner", "") or ""),
        destination_name,
        reference_name != destination_name,
        primary_color,
        secondary,
    )

    status = _section_heading("Estado", primary_color, border)
    status += _status_section(
        row,
        names,
        colors,
        dev_meta,
        repo_meta,
        dev_name,
        reference_name,
    )

    properties = _properties_table(
        dev_meta, repo_meta, primary_color, secondary
    )
    if properties:
        properties = _section_heading("Propiedades", primary_color, border) + properties

    integrity = _integrity_section(
        dev_meta,
        repo_meta,
        dev_name,
        reference_name,
        primary_color,
        accent,
        secondary,
    )
    if integrity:
        integrity = _section_heading("Integridad", primary_color, border) + integrity

    return heading + route + location + status + properties + integrity

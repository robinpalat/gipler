"""Exclusiones de perfiles (formato TOML compartido).

Cada perfil almacena sus reglas en `exclusions.toml`. Este módulo provee la
serialización/lectura de bajo nivel y la comprobación de rutas. No define
rutas globales: el llamador proporciona la del perfil, de modo que las
exclusiones globales y las de perfil nunca se mezclan.

La serialización usa cadenas básicas TOML con escape correcto y la escritura
es atómica (temporal exclusivo + fsync + validación + replace + fsync del
directorio). Un archivo existente pero corrupto genera `PatternsError`; nunca
se interpreta silenciosamente como una lista vacía.
"""
from __future__ import annotations

import os
import re
import tempfile
import tomllib
from dataclasses import dataclass


SEMANTICS_LEGACY = 1
SEMANTICS_COMPONENTS = 2
DEFAULT_SEMANTICS = SEMANTICS_LEGACY
SUPPORTED_SEMANTICS = (SEMANTICS_LEGACY, SEMANTICS_COMPONENTS)


class PatternsError(ValueError):
    """Reglas de exclusión ilegibles, corruptas o no serializables."""


def _escape_string(value: str) -> str:
    """Serializa `value` como cadena básica TOML con escape correcto."""
    out = ['"']
    for char in value:
        code = ord(char)
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\b":
            out.append("\\b")
        elif char == "\t":
            out.append("\\t")
        elif char == "\n":
            out.append("\\n")
        elif char == "\f":
            out.append("\\f")
        elif char == "\r":
            out.append("\\r")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04X}")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def validate_semantics(semantics: object) -> int:
    if type(semantics) is not int or semantics not in SUPPORTED_SEMANTICS:
        raise PatternsError(
            f"versión de semántica de exclusiones inválida: {semantics!r}"
        )
    return semantics


def validate_pattern(
    pattern: object, *, semantics: int = DEFAULT_SEMANTICS
) -> str:
    """Valida un patrón sin normalizarlo ni recortar espacios."""
    semantics = validate_semantics(semantics)
    if not isinstance(pattern, str):
        raise PatternsError(f"patrón de exclusión no textual: {pattern!r}")
    if pattern == "":
        raise PatternsError("patrón de exclusión vacío")
    if "\x00" in pattern:
        raise PatternsError("patrón de exclusión contiene un carácter NUL")
    if semantics == SEMANTICS_COMPONENTS:
        if (
            pattern.startswith("/")
            or pattern.startswith("\\\\")
            or re.match(r"^[A-Za-z]:[\\/]", pattern)
        ):
            raise PatternsError(f"ruta absoluta no permitida: {pattern!r}")
        if "//" in pattern:
            raise PatternsError(f"barras repetidas no permitidas: {pattern!r}")
        normalized = pattern.rstrip("/")
        if not normalized:
            raise PatternsError(f"patrón de directorio vacío: {pattern!r}")
        parts = normalized.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise PatternsError(
                f"componentes . o .. no permitidos: {pattern!r}"
            )
    return pattern


def validate_patterns(
    patterns: object, *, semantics: int = DEFAULT_SEMANTICS
) -> list[str]:
    """Valida una colección de patrones y preserva sus valores literales."""
    semantics = validate_semantics(semantics)
    if not isinstance(patterns, list):
        raise PatternsError(
            "la colección de exclusiones debe ser una lista de cadenas"
        )
    return [validate_pattern(pattern, semantics=semantics) for pattern in patterns]


def _semantics_prefix(semantics: int) -> str:
    semantics = validate_semantics(semantics)
    return "" if semantics == SEMANTICS_LEGACY else f"semantics = {semantics}\n\n"


def dump_patterns(
    patterns: list[str], *, semantics: int = DEFAULT_SEMANTICS
) -> str:
    """Genera TOML válido para `[exclude].patterns` sin concatenación insegura."""
    validated = validate_patterns(patterns, semantics=semantics)
    lines = [_semantics_prefix(semantics) + "[exclude]", "patterns = ["]
    for pattern in validated:
        lines.append(f"  {_escape_string(pattern)},")
    lines.append("]")
    return "\n".join(lines) + "\n"


def load_exclusion_rules(path: str) -> tuple[list[str], int]:
    """Carga patrones y versión semántica. Ausencia de versión = legacy."""
    if not os.path.lexists(path):
        return [], DEFAULT_SEMANTICS
    try:
        with open(path, "rb") as file:
            data = tomllib.load(file)
    except tomllib.TOMLDecodeError as exc:
        raise PatternsError(f"TOML ilegible en {path}: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise PatternsError(f"no se pudo leer {path}: {exc}") from exc
    exclude = data.get("exclude")
    if not isinstance(exclude, dict) or not isinstance(exclude.get("patterns"), list):
        raise PatternsError(f"estructura [exclude].patterns inválida en {path}")
    raw_semantics = data.get("semantics", exclude.get("semantics", DEFAULT_SEMANTICS))
    try:
        semantics = validate_semantics(raw_semantics)
        patterns = validate_patterns(exclude["patterns"], semantics=semantics)
    except PatternsError as exc:
        raise PatternsError(f"{exc} en {path}") from exc
    return patterns, semantics


def _validate_patterns_text(
    text: str,
    path: str,
    expected: list[str],
    semantics: int = DEFAULT_SEMANTICS,
) -> None:
    """Comprueba que el texto generado vuelve a interpretarse igual."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise PatternsError(f"exclusiones TOML inválidas para {path}: {exc}") from exc
    exclude = data.get("exclude")
    if not isinstance(exclude, dict) or not isinstance(exclude.get("patterns"), list):
        raise PatternsError(f"estructura [exclude].patterns inválida en {path}")
    raw_semantics = data.get("semantics", exclude.get("semantics", DEFAULT_SEMANTICS))
    if raw_semantics != semantics:
        raise PatternsError(
            f"la semántica serializada no coincide con la esperada en {path}"
        )
    try:
        patterns = validate_patterns(exclude["patterns"], semantics=semantics)
    except PatternsError as exc:
        raise PatternsError(f"{exc} en {path}") from exc
    if patterns != expected:
        raise PatternsError(
            f"las exclusiones serializadas no coinciden con las esperadas en {path}"
        )


def _fsync_directory(directory: str) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def fsync_directory(directory: str) -> None:
    """Sincroniza los metadatos del directorio cuando sea posible."""
    _fsync_directory(directory)


def write_bytes_atomic(path: str, data: bytes) -> None:
    """Escritura atómica de bytes con fsync del archivo y del directorio."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        dir=directory, prefix=".tmp-", suffix=".toml"
    )
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        _fsync_directory(directory)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def write_atomic(path: str, text: str, *, validate=None) -> None:
    """Escritura atómica dentro del mismo directorio.

    1) temporal exclusivo, 2) escritura completa, 3) flush + fsync,
    4) validación opcional, 5) os.replace, 6) fsync del directorio.
    Si algo falla antes del reemplazo, el archivo anterior queda intacto.
    """
    if validate is not None:
        validate(text, path)
    write_bytes_atomic(path, text.encode("utf-8"))


def save_patterns(
    patterns: list[str], path: str, *, semantics: int | None = None
) -> None:
    """Serializa y persiste las reglas de forma atómica y validada.

    Si ``semantics`` es None, se conserva la versión del archivo existente y
    se usa legacy sólo cuando el archivo aún no existe. Para cambiar la
    semántica de forma deliberada debe pasarse explícitamente.
    """
    if semantics is None:
        if os.path.lexists(path):
            _existing_patterns, semantics = load_exclusion_rules(path)
        else:
            semantics = DEFAULT_SEMANTICS
    semantics = validate_semantics(semantics)
    text = dump_patterns(patterns, semantics=semantics)
    expected = list(patterns)
    write_atomic(
        path,
        text,
        validate=lambda candidate, target: _validate_patterns_text(
            candidate,
            target,
            expected,
            semantics=semantics,
        ),
    )


def load_patterns(path: str) -> list[str]:
    """Carga sólo los patrones por compatibilidad histórica.

    No conserva la semántica en el resultado. Para ciclos de lectura y
    escritura debe usarse ``load_exclusion_rules`` o pasar ``semantics`` a
    ``save_patterns``. Si se usa junto con ``save_patterns(path)`` sin
    semántica explícita, la versión del archivo existente se conserva.
    """
    return load_exclusion_rules(path)[0]


def add_pattern(pattern: str, path: str) -> list[str]:
    """Añade una regla. Si el archivo es corrupto, falla sin sobrescribirlo."""
    patterns, semantics = load_exclusion_rules(path)
    pattern = validate_pattern(pattern, semantics=semantics)
    if pattern not in patterns:
        patterns.append(pattern)
        save_patterns(patterns, path, semantics=semantics)
    return patterns


def remove_pattern(pattern: str, path: str) -> list[str]:
    """Retira una regla de exclusión (no toca ningún archivo del árbol)."""
    current, semantics = load_exclusion_rules(path)
    pattern = validate_pattern(pattern, semantics=semantics)
    patterns = [p for p in current if p != pattern]
    if patterns != current:
        save_patterns(patterns, path, semantics=semantics)
    return patterns


def is_excluded(
    path: str,
    patterns: list[str],
    *,
    semantics: int = DEFAULT_SEMANTICS,
) -> bool:
    """Coincidencia literal de rutas según la versión de semántica."""
    semantics = validate_semantics(semantics)
    if not patterns:
        return False
    if semantics == SEMANTICS_COMPONENTS:
        path_parts = path.split("/")
        for pattern in patterns:
            normalized = pattern.rstrip("/")
            if not normalized:
                continue
            if "/" in normalized:
                if path == normalized or path.startswith(normalized + "/"):
                    return True
            elif normalized in path_parts:
                return True
        return False
    for pat in patterns:
        if not pat:
            continue
        if pat.endswith("/"):
            if path == pat.rstrip("/") or path.startswith(pat):
                return True
        elif path == pat or path.endswith("/" + pat) or path.startswith(pat + "/"):
            return True
    return False


@dataclass(frozen=True)
class ExclusionMigrationPreview:
    newly_excluded: tuple[str, ...] = ()
    newly_included: tuple[str, ...] = ()
    invalid_patterns: tuple[tuple[str, str], ...] = ()
    ambiguous_patterns: tuple[str, ...] = ()

    @property
    def total_changes(self) -> int:
        return len(self.newly_excluded) + len(self.newly_included)


def preview_exclusion_migration(
    paths,
    patterns,
    *,
    current_semantics: int = SEMANTICS_LEGACY,
    target_semantics: int = SEMANTICS_COMPONENTS,
) -> ExclusionMigrationPreview:
    """Compara ambas semánticas sobre rutas explicitadas, sin escribir nada."""
    current_semantics = validate_semantics(current_semantics)
    target_semantics = validate_semantics(target_semantics)
    if not isinstance(patterns, list):
        raise PatternsError(
            "la colección de exclusiones debe ser una lista de cadenas"
        )
    current_patterns = validate_patterns(patterns, semantics=current_semantics)
    invalid: list[tuple[str, str]] = []
    target_patterns: list[str] = []
    for pattern in patterns:
        try:
            target_patterns.append(
                validate_pattern(pattern, semantics=target_semantics)
            )
        except PatternsError as exc:
            invalid.append((str(pattern), str(exc)))
    normalized_paths = sorted(
        {str(path) for path in paths if isinstance(path, str)}
    )
    newly_excluded: list[str] = []
    newly_included: list[str] = []
    ambiguous: set[str] = set()
    for path in normalized_paths:
        old_excluded = is_excluded(
            path, current_patterns, semantics=current_semantics
        )
        new_excluded = is_excluded(
            path, target_patterns, semantics=target_semantics
        )
        if old_excluded == new_excluded:
            continue
        if new_excluded:
            newly_excluded.append(path)
        else:
            newly_included.append(path)
        for pattern in patterns:
            if is_excluded(path, [pattern], semantics=current_semantics) != is_excluded(
                path, [pattern], semantics=target_semantics
            ):
                ambiguous.add(pattern)
    return ExclusionMigrationPreview(
        newly_excluded=tuple(newly_excluded),
        newly_included=tuple(newly_included),
        invalid_patterns=tuple(invalid),
        ambiguous_patterns=tuple(sorted(ambiguous)),
    )

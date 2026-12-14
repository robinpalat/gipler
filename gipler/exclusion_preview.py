"""Servicio de previsualización de migración de exclusiones (AUD-001 1B.3B).

El servicio es independiente de la GUI visual. Prepara un resultado estructurado
a partir del análisis existente y de ``preview_exclusion_migration``; nunca
migra, escribe configuración ni modifica el workspace.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import StrEnum

from .ignore import (
    SEMANTICS_COMPONENTS,
    ExclusionMigrationPreview,
    PatternsError,
    dump_patterns,
    preview_exclusion_migration,
    validate_patterns,
    validate_semantics,
)
from .profile import (
    MAX_SCHEMA,
    SCHEMA,
    Profile,
    ProfileConfigurationHashes,
    ProfileError,
    _validate_id,
    capture_profile_configuration_hashes,
    dump_profile,
    profiles_root,
)
from .profile_analysis import ProfileAnalysis, analyze_profile
from .workspace import WorkspaceEntry, WorkspaceInventory, scan_workspace


class PreviewValidity(StrEnum):
    VALID = "valid"
    EMPTY = "empty"
    STALE = "stale"
    CANCELLED = "cancelled"
    ERROR = "error"


class PreviewErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    PROFILE_INVALID = "profile_invalid"
    CONFIGURATION_ERROR = "configuration_error"
    WORKSPACE_MISSING = "workspace_missing"
    ANALYSIS_ERROR = "analysis_error"
    ALREADY_RUNNING = "already_running"


STALE_CONFIGURATION = "configuration_changed"
STALE_INVENTORY = "inventory_changed"
STALE_ACTIVE_PROFILE = "active_profile_changed"
STALE_PROFILE = "profile_changed"
STALE_PATTERNS = "patterns_changed"


@dataclass(frozen=True)
class PreviewTimings:
    inventory_seconds: float = 0.0
    analysis_seconds: float = 0.0
    paths_seconds: float = 0.0
    preview_seconds: float = 0.0
    verification_seconds: float = 0.0
    total_seconds: float = 0.0

    def as_dict(self) -> dict[str, float]:
        return {
            "inventory": self.inventory_seconds,
            "analysis": self.analysis_seconds,
            "paths": self.paths_seconds,
            "preview": self.preview_seconds,
            "verification": self.verification_seconds,
            "total": self.total_seconds,
        }


@dataclass(frozen=True)
class PreviewScope:
    kind: str
    source_id: str
    root: str
    available: bool
    path_count: int


@dataclass(frozen=True)
class ExclusionPreviewRequest:
    profile: Profile
    expected_hashes: ProfileConfigurationHashes | None = None
    current_semantics: int | None = None
    target_semantics: int = SEMANTICS_COMPONENTS
    root: str | None = None
    # Configuración propuesta en memoria; None usa profile.exclusions.
    proposed_patterns: tuple[str, ...] | None = None
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def profile_id(self) -> str:
        return self.profile.id


@dataclass(frozen=True)
class ExclusionPreviewResult:
    request_id: str
    profile_id: str
    profile_schema: int
    current_semantics: int
    target_semantics: int
    patterns: tuple[str, ...]
    paths: tuple[str, ...]
    preview: ExclusionMigrationPreview | None
    configuration_hashes: ProfileConfigurationHashes | None
    expected_hashes: ProfileConfigurationHashes | None
    inventory_fingerprint: str
    inventory_path_count: int
    scopes: tuple[PreviewScope, ...]
    duplicate_path_count: int
    warnings: tuple[str, ...]
    stale_reasons: tuple[str, ...]
    validity: PreviewValidity
    error_code: PreviewErrorCode | None = None
    error_message: str = ""
    timings: PreviewTimings = field(default_factory=PreviewTimings)
    started_at: str = ""
    finished_at: str = ""
    root: str | None = None
    original_patterns: tuple[str, ...] = ()

    @property
    def newly_excluded(self) -> tuple[str, ...]:
        return self.preview.newly_excluded if self.preview else ()

    @property
    def newly_included(self) -> tuple[str, ...]:
        return self.preview.newly_included if self.preview else ()

    @property
    def invalid_patterns(self) -> tuple[tuple[str, str], ...]:
        return self.preview.invalid_patterns if self.preview else ()

    @property
    def ambiguous_patterns(self) -> tuple[str, ...]:
        return self.preview.ambiguous_patterns if self.preview else ()

    @property
    def newly_excluded_count(self) -> int:
        return len(self.newly_excluded)

    @property
    def newly_included_count(self) -> int:
        return len(self.newly_included)

    @property
    def total_changes(self) -> int:
        return self.preview.total_changes if self.preview else 0

    @property
    def empty_inventory(self) -> bool:
        return self.validity == PreviewValidity.EMPTY

    @property
    def is_valid(self) -> bool:
        return (
            self.validity in (PreviewValidity.VALID, PreviewValidity.EMPTY)
            and self.error_code is None
            and not self.stale_reasons
        )

    @property
    def confirmable(self) -> bool:
        return self.is_valid and not self.invalid_patterns


@dataclass(frozen=True)
class ExclusionPreviewRevalidation:
    valid: bool
    stale_reasons: tuple[str, ...] = ()
    configuration_hashes: ProfileConfigurationHashes | None = None
    inventory_fingerprint: str = ""
    error_code: PreviewErrorCode | None = None
    error_message: str = ""


@dataclass(frozen=True)
class _ScopeSpec:
    kind: str
    source_id: str
    root: str

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.source_id or '-'}"


_ACTIVE_LOCK = threading.Lock()
_ACTIVE_PREVIEWS: set[tuple[str, str]] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalise_root(root: str) -> str:
    return os.path.abspath(os.path.expanduser(root))


def _progress(callback: Callable[[int, str], None] | None, value: int, text: str) -> None:
    if callback is None:
        return
    try:
        callback(max(0, min(100, value)), text)
    except Exception:
        pass


def _cancelled(callback: Callable[[], bool] | None) -> bool:
    if callback is None:
        return False
    try:
        return bool(callback())
    except Exception:
        return True


def _active_key(request: ExclusionPreviewRequest) -> tuple[str, str]:
    profile_id = getattr(request.profile, "id", "")
    return (
        os.path.abspath(profiles_root(request.root)),
        profile_id if isinstance(profile_id, str) else repr(profile_id),
    )


def _claim_preview(key: tuple[str, str]) -> bool:
    with _ACTIVE_LOCK:
        if key in _ACTIVE_PREVIEWS:
            return False
        _ACTIVE_PREVIEWS.add(key)
        return True


def _release_preview(key: tuple[str, str]) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE_PREVIEWS.discard(key)


def _scope_specs(profile: Profile) -> tuple[_ScopeSpec, ...]:
    scopes: list[_ScopeSpec] = [
        _ScopeSpec("workspace", "", _normalise_root(profile.work_dir))
    ]
    for source in profile.sources:
        if not source.enabled:
            continue
        if source.root.strip():
            scopes.append(
                _ScopeSpec(
                    "reference",
                    source.id,
                    _normalise_root(source.root),
                )
            )
        if source.is_destination and source.sync_destination.strip():
            scopes.append(
                _ScopeSpec(
                    "destination",
                    source.id,
                    _normalise_root(source.sync_destination),
                )
            )
    return tuple(scopes)


def _unique_roots(scopes: tuple[_ScopeSpec, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(scope.root for scope in scopes))


def _scan_root(
    root: str,
    patterns: list[str] | None = None,
    *,
    semantics: int = 1,
) -> WorkspaceInventory | None:
    if not os.path.isdir(root):
        return None
    try:
        return scan_workspace(root, patterns, semantics=semantics)
    except NotADirectoryError:
        return None


def _inventory_entries(inventory: WorkspaceInventory | None) -> tuple[WorkspaceEntry, ...]:
    if inventory is None:
        return ()
    return tuple(inventory.included) + tuple(inventory.excluded)


def _fingerprint(
    scopes: tuple[_ScopeSpec, ...],
    inventories: dict[str, WorkspaceInventory | None],
) -> tuple[str, int]:
    digest = hashlib.sha256()
    path_counts: Counter[str] = Counter()
    unique_roots = _unique_roots(scopes)
    for root in unique_roots:
        entries = sorted(
            _inventory_entries(inventories.get(root)),
            key=lambda entry: (entry.path.casefold(), entry.path),
        )
        path_counts.update(entry.path for entry in entries)
    for scope in scopes:
        inventory = inventories.get(scope.root)
        entries = sorted(
            _inventory_entries(inventory),
            key=lambda entry: (entry.path.casefold(), entry.path),
        )
        availability = b"1" if inventory is not None else b"0"
        digest.update(scope.kind.encode())
        digest.update(b"\0")
        digest.update(scope.source_id.encode())
        digest.update(b"\0")
        digest.update(scope.root.encode())
        digest.update(b"\0")
        digest.update(availability)
        digest.update(b"\0")
        for entry in entries:
            digest.update(entry.path.encode("utf-8", "surrogateescape"))
            digest.update(b"\0")
            digest.update(entry.kind.encode())
            digest.update(b"\0")
            digest.update(str(entry.size).encode())
            digest.update(b"\0")
            digest.update(str(entry.mode).encode())
            digest.update(b"\0")
            digest.update(entry.link_target.encode("utf-8", "surrogateescape"))
            digest.update(b"\n")
    duplicate_paths = sum(1 for count in path_counts.values() if count > 1)
    return digest.hexdigest(), duplicate_paths


def _scopes_with_inventory(
    scopes: tuple[_ScopeSpec, ...],
    inventories: dict[str, WorkspaceInventory | None],
) -> tuple[PreviewScope, ...]:
    return tuple(
        PreviewScope(
            kind=scope.kind,
            source_id=scope.source_id,
            root=scope.root,
            available=inventories.get(scope.root) is not None,
            path_count=len(_inventory_entries(inventories.get(scope.root))),
        )
        for scope in scopes
    )


def _analysis_paths(analysis: ProfileAnalysis) -> set[str]:
    paths = {
        entry.path
        for entry in analysis.inventory.included
    }
    paths.update(entry.path for entry in analysis.inventory.excluded)
    paths.update(entry.path for entry in analysis.entries)
    paths.update(entry.path for entry in analysis.excluded_entries)
    for entries in analysis.source_entries.values():
        paths.update(entry.path for entry in entries)
    return paths


def _preview_paths(
    inventories: dict[str, WorkspaceInventory | None],
    analysis: ProfileAnalysis,
) -> tuple[str, ...]:
    paths: set[str] = set()
    for inventory in inventories.values():
        paths.update(entry.path for entry in _inventory_entries(inventory))
    paths.update(_analysis_paths(analysis))
    return tuple(sorted(paths, key=lambda value: (value.casefold(), value)))


def _make_result(
    request: ExclusionPreviewRequest,
    *,
    validity: PreviewValidity,
    started_at: str,
    timings: PreviewTimings,
    profile_id: str | None = None,
    profile_schema: int | None = None,
    current_semantics: int | None = None,
    target_semantics: int | None = None,
    patterns: tuple[str, ...] | None = None,
    original_patterns: tuple[str, ...] | None = None,
    paths: tuple[str, ...] = (),
    preview: ExclusionMigrationPreview | None = None,
    configuration_hashes: ProfileConfigurationHashes | None = None,
    expected_hashes: ProfileConfigurationHashes | None = None,
    inventory_fingerprint: str = "",
    scopes: tuple[PreviewScope, ...] = (),
    duplicate_path_count: int = 0,
    warnings: tuple[str, ...] = (),
    stale_reasons: tuple[str, ...] = (),
    error_code: PreviewErrorCode | None = None,
    error_message: str = "",
) -> ExclusionPreviewResult:
    profile = request.profile
    current = (
        request.current_semantics
        if request.current_semantics is not None
        else getattr(profile, "exclusion_semantics", 0)
    )
    return ExclusionPreviewResult(
        request_id=request.request_id,
        profile_id=profile_id if profile_id is not None else getattr(profile, "id", ""),
        profile_schema=(
            profile_schema if profile_schema is not None
            else getattr(profile, "profile_schema", 0)
        ),
        current_semantics=(
            current_semantics if current_semantics is not None else current
        ),
        target_semantics=(
            target_semantics
            if target_semantics is not None
            else request.target_semantics
        ),
        patterns=(
            patterns if patterns is not None
            else tuple(getattr(profile, "exclusions", ()))
        ),
        paths=paths,
        preview=preview,
        configuration_hashes=configuration_hashes,
        expected_hashes=expected_hashes,
        inventory_fingerprint=inventory_fingerprint,
        inventory_path_count=len(paths),
        scopes=scopes,
        duplicate_path_count=duplicate_path_count,
        warnings=warnings,
        stale_reasons=stale_reasons,
        validity=validity,
        error_code=error_code,
        error_message=error_message,
        timings=timings,
        started_at=started_at,
        finished_at=_now(),
        root=request.root,
        original_patterns=(
            original_patterns
            if original_patterns is not None
            else tuple(getattr(profile, "exclusions", ()))
        ),
    )


def _timings(
    started: float,
    values: dict[str, float],
) -> PreviewTimings:
    values["total_seconds"] = time.perf_counter() - started
    return PreviewTimings(
        inventory_seconds=values.get("inventory", 0.0),
        analysis_seconds=values.get("analysis", 0.0),
        paths_seconds=values.get("paths", 0.0),
        preview_seconds=values.get("preview", 0.0),
        verification_seconds=values.get("verification", 0.0),
        total_seconds=values["total_seconds"],
    )


def _request_error(
    request: ExclusionPreviewRequest,
    started: float,
    started_at: str,
    values: dict[str, float],
    code: PreviewErrorCode,
    message: str,
    **kwargs,
) -> ExclusionPreviewResult:
    return _make_result(
        request,
        validity=PreviewValidity.ERROR,
        started_at=started_at,
        timings=_timings(started, values),
        error_code=code,
        error_message=message,
        **kwargs,
    )


def _cancelled_result(
    request: ExclusionPreviewRequest,
    started: float,
    started_at: str,
    values: dict[str, float],
    **kwargs,
) -> ExclusionPreviewResult:
    return _make_result(
        request,
        validity=PreviewValidity.CANCELLED,
        started_at=started_at,
        timings=_timings(started, values),
        warnings=("Previsualización cancelada; no se generó un resultado confirmable.",),
        **kwargs,
    )


def build_exclusion_preview(
    request: ExclusionPreviewRequest,
    *,
    cancel_requested: Callable[[], bool] | None = None,
    progress: Callable[[int, str], None] | None = None,
) -> ExclusionPreviewResult:
    """Prepara una previsualización sin escribir ni migrar nada."""
    started = time.perf_counter()
    started_at = _now()
    values: dict[str, float] = {}
    profile = request.profile
    if not isinstance(profile, Profile):
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.INVALID_REQUEST,
            "la solicitud no contiene un perfil válido",
        )
    try:
        _validate_id(profile.id)
    except ProfileError as exc:
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.PROFILE_INVALID,
            str(exc),
        )
    if not isinstance(profile.work_dir, str) or not profile.work_dir.strip():
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.PROFILE_INVALID,
            "el directorio de trabajo del perfil no es válido",
        )
    if not isinstance(profile.sources, list):
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.PROFILE_INVALID,
            "la colección de fuentes del perfil no es una lista",
        )
    if type(profile.profile_schema) is not int or not (
        SCHEMA <= profile.profile_schema <= MAX_SCHEMA
    ):
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.PROFILE_INVALID,
            f"schema de perfil inválido: {profile.profile_schema!r}",
        )
    try:
        current_semantics = validate_semantics(
            request.current_semantics
            if request.current_semantics is not None
            else profile.exclusion_semantics
        )
    except PatternsError as exc:
        return _request_error(
            request,
            started,
            started_at,
            values,
            (
                PreviewErrorCode.PROFILE_INVALID
                if request.current_semantics is None
                else PreviewErrorCode.INVALID_REQUEST
            ),
            str(exc),
        )
    try:
        target_semantics = validate_semantics(request.target_semantics)
    except PatternsError as exc:
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.INVALID_REQUEST,
            str(exc),
        )
    if current_semantics == 2 and profile.profile_schema != MAX_SCHEMA:
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.PROFILE_INVALID,
            "la semántica 2 requiere schema=2 en el perfil",
            current_semantics=current_semantics,
            target_semantics=target_semantics,
        )
    if not isinstance(profile.exclusions, list):
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.PROFILE_INVALID,
            "la colección de exclusiones del perfil no es una lista",
            current_semantics=current_semantics,
            target_semantics=target_semantics,
        )
    original_patterns = tuple(profile.exclusions)
    if request.proposed_patterns is None:
        patterns = original_patterns
    else:
        if not isinstance(request.proposed_patterns, (list, tuple)):
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.INVALID_REQUEST,
                "los patrones propuestos deben ser una lista de cadenas",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
            )
        patterns = tuple(request.proposed_patterns)
        try:
            validate_patterns(list(patterns), semantics=current_semantics)
        except PatternsError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.INVALID_REQUEST,
                f"configuración propuesta inválida: {exc}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
            )
    key = _active_key(request)
    if not _claim_preview(key):
        return _request_error(
            request,
            started,
            started_at,
            values,
            PreviewErrorCode.ALREADY_RUNNING,
            f"ya hay una previsualización en curso para el perfil {profile.id}",
        )
    try:
        if _cancelled(cancel_requested):
            return _cancelled_result(
                request,
                started,
                started_at,
                values,
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
            )
        _progress(progress, 5, "Leyendo configuración actual")
        try:
            configuration_hashes = capture_profile_configuration_hashes(
                profile.id,
                request.root,
                recover=False,
            )
        except ProfileError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.CONFIGURATION_ERROR,
                str(exc),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
            )
        expected_hashes = request.expected_hashes or configuration_hashes
        if expected_hashes != configuration_hashes:
            return _make_result(
                request,
                validity=PreviewValidity.STALE,
                started_at=started_at,
                timings=_timings(started, values),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                stale_reasons=(STALE_CONFIGURATION,),
                warnings=(
                    "La configuración cambió antes de la previsualización; "
                    "genere una nueva previsualización.",
                ),
            )
        if current_semantics != profile.exclusion_semantics:
            return _make_result(
                request,
                validity=PreviewValidity.STALE,
                started_at=started_at,
                timings=_timings(started, values),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                stale_reasons=(STALE_CONFIGURATION,),
                warnings=(
                    "La semántica solicitada no coincide con la configuración "
                    "actual; genere una nueva previsualización.",
                ),
            )
        try:
            request_profile_hash = hashlib.sha256(
                dump_profile(profile).encode("utf-8")
            ).hexdigest()
            request_exclusions_hash = hashlib.sha256(
                dump_patterns(
                    list(profile.exclusions),
                    semantics=current_semantics,
                ).encode("utf-8")
            ).hexdigest()
        except PatternsError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.PROFILE_INVALID,
                str(exc),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
            )
        except ProfileError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.PROFILE_INVALID,
                str(exc),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
            )
        if (
            request_profile_hash != configuration_hashes.profile_sha256
            or (
                configuration_hashes.exclusions_sha256 is None
                and bool(profile.exclusions)
            )
            or (
                configuration_hashes.exclusions_sha256 is not None
                and request_exclusions_hash
                != configuration_hashes.exclusions_sha256
            )
        ):
            return _make_result(
                request,
                validity=PreviewValidity.STALE,
                started_at=started_at,
                timings=_timings(started, values),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                stale_reasons=(STALE_CONFIGURATION,),
                warnings=(
                    "La configuración en memoria no coincide con la "
                    "configuración persistida; genere una nueva previsualización.",
                ),
            )
        preview_profile = replace(profile, exclusions=list(patterns))
        work_root = _normalise_root(preview_profile.work_dir)
        if not os.path.isdir(work_root):
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.WORKSPACE_MISSING,
                f"el workspace no existe o no es un directorio: {work_root}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
            )
        scopes = _scope_specs(preview_profile)
        unique_roots = _unique_roots(scopes)

        _progress(progress, 15, "Obteniendo inventario")
        inventory_started = time.perf_counter()
        inventories: dict[str, WorkspaceInventory | None] = {}
        try:
            for root in unique_roots:
                if root == work_root:
                    inventories[root] = _scan_root(
                        root,
                        list(patterns),
                        semantics=current_semantics,
                    )
                else:
                    inventories[root] = _scan_root(root)
        except PatternsError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.PROFILE_INVALID,
                f"exclusiones inválidas en el perfil {profile.id}: {exc}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
            )
        except OSError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.ANALYSIS_ERROR,
                f"no se pudo obtener el inventario: {exc}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
            )
        workspace_inventory = inventories.get(work_root)
        if workspace_inventory is None:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.WORKSPACE_MISSING,
                f"el workspace no existe o no es un directorio: {work_root}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
            )
        pre_fingerprint, duplicate_path_count = _fingerprint(scopes, inventories)
        preview_scopes = _scopes_with_inventory(scopes, inventories)
        values["inventory"] = time.perf_counter() - inventory_started
        if _cancelled(cancel_requested):
            return _cancelled_result(
                request,
                started,
                started_at,
                values,
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )

        _progress(progress, 35, "Analizando perfil")
        analysis_started = time.perf_counter()
        try:
            analysis = analyze_profile(
                preview_profile, inventory=workspace_inventory
            )
        except NotADirectoryError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.WORKSPACE_MISSING,
                f"el workspace no está disponible: {exc}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )
        except (PatternsError, ProfileError) as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.PROFILE_INVALID,
                str(exc),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )
        except Exception as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.ANALYSIS_ERROR,
                f"el análisis falló: {exc}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )
        values["analysis"] = time.perf_counter() - analysis_started
        if _cancelled(cancel_requested):
            return _cancelled_result(
                request,
                started,
                started_at,
                values,
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )

        _progress(progress, 60, "Construyendo rutas de previsualización")
        paths_started = time.perf_counter()
        paths = _preview_paths(inventories, analysis)
        values["paths"] = time.perf_counter() - paths_started
        if _cancelled(cancel_requested):
            return _cancelled_result(
                request,
                started,
                started_at,
                values,
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                paths=paths,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )

        _progress(progress, 70, "Ejecutando previsualización")
        preview_started = time.perf_counter()
        try:
            preview = preview_exclusion_migration(
                paths,
                list(patterns),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
            )
        except PatternsError as exc:
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.PROFILE_INVALID,
                str(exc),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                paths=paths,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )
        values["preview"] = time.perf_counter() - preview_started
        if _cancelled(cancel_requested):
            return _cancelled_result(
                request,
                started,
                started_at,
                values,
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                paths=paths,
                preview=preview,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )

        _progress(progress, 85, "Verificando vigencia")
        verification_started = time.perf_counter()
        stale_reasons: list[str] = []
        try:
            final_hashes = capture_profile_configuration_hashes(
                profile.id,
                request.root,
                recover=False,
            )
        except ProfileError as exc:
            values["verification"] = time.perf_counter() - verification_started
            return _make_result(
                request,
                validity=PreviewValidity.STALE,
                started_at=started_at,
                timings=_timings(started, values),
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                paths=paths,
                preview=preview,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
                stale_reasons=(STALE_CONFIGURATION,),
                warnings=(
                    "La configuración dejó de ser legible durante la "
                    f"previsualización: {exc}",
                ),
            )
        if final_hashes != configuration_hashes:
            stale_reasons.append(STALE_CONFIGURATION)
        try:
            post_inventories = {
                root: _scan_root(root)
                for root in unique_roots
            }
        except OSError as exc:
            values["verification"] = time.perf_counter() - verification_started
            return _request_error(
                request,
                started,
                started_at,
                values,
                PreviewErrorCode.ANALYSIS_ERROR,
                f"no se pudo verificar el inventario: {exc}",
                current_semantics=current_semantics,
                target_semantics=target_semantics,
                patterns=patterns,
                paths=paths,
                preview=preview,
                configuration_hashes=configuration_hashes,
                expected_hashes=expected_hashes,
                inventory_fingerprint=pre_fingerprint,
                scopes=preview_scopes,
                duplicate_path_count=duplicate_path_count,
            )
        post_fingerprint, _post_duplicates = _fingerprint(scopes, post_inventories)
        if post_fingerprint != pre_fingerprint:
            stale_reasons.append(STALE_INVENTORY)
        values["verification"] = time.perf_counter() - verification_started

        warnings: list[str] = []
        if duplicate_path_count:
            warnings.append(
                f"Rutas relativas duplicadas: {duplicate_path_count}; "
                "aparecen en más de un ámbito y la previsualización no "
                "distingue su procedencia."
            )
        missing_scopes = [
            scope for scope in preview_scopes if not scope.available
        ]
        for scope in missing_scopes:
            label = scope.source_id or scope.kind
            warnings.append(
                f"Ámbito no disponible ({label}): {scope.root}"
            )
        if preview.invalid_patterns:
            warnings.append(
                f"Patrones inválidos: {len(preview.invalid_patterns)}; "
                "no son válidos para la semántica objetivo."
            )
        if not paths:
            warnings.append(
                "El inventario no contiene rutas para evaluar; no hay "
                "cambios que mostrar."
            )
        if stale_reasons:
            warnings.append(
                "La configuración o el inventario cambió durante la "
                "previsualización; genere una nueva previsualización."
            )

        if stale_reasons:
            validity = PreviewValidity.STALE
        elif not paths:
            validity = PreviewValidity.EMPTY
        else:
            validity = PreviewValidity.VALID
        _progress(progress, 100, "Previsualización terminada")
        return _make_result(
            request,
            validity=validity,
            started_at=started_at,
            timings=_timings(started, values),
            current_semantics=current_semantics,
            target_semantics=target_semantics,
            patterns=patterns,
            paths=paths,
            preview=preview,
            configuration_hashes=configuration_hashes,
            expected_hashes=expected_hashes,
            inventory_fingerprint=pre_fingerprint,
            scopes=preview_scopes,
            duplicate_path_count=duplicate_path_count,
            warnings=tuple(warnings),
            stale_reasons=tuple(stale_reasons),
        )
    finally:
        _release_preview(key)


def revalidate_exclusion_preview(
    result: ExclusionPreviewResult,
    *,
    profile: Profile | None = None,
    active_profile_id: str | None = None,
    root: str | None = None,
    check_inventory: bool = True,
) -> ExclusionPreviewRevalidation:
    """Comprueba si un resultado sigue siendo confirmable en el estado actual."""
    reasons: list[str] = []
    if not result.confirmable:
        reasons.extend(result.stale_reasons)
        if result.error_code is not None:
            return ExclusionPreviewRevalidation(
                valid=False,
                stale_reasons=tuple(dict.fromkeys(reasons)),
                configuration_hashes=result.configuration_hashes,
                inventory_fingerprint=result.inventory_fingerprint,
                error_code=result.error_code,
                error_message=result.error_message,
            )
        if result.invalid_patterns:
            reasons.append("invalid_target_patterns")
        if not reasons:
            reasons.append("preview_not_confirmable")
    if (
        active_profile_id is not None
        and active_profile_id != result.profile_id
    ):
        reasons.append(STALE_ACTIVE_PROFILE)
    if profile is not None:
        if profile.id != result.profile_id:
            reasons.append(STALE_PROFILE)
        if profile.profile_schema != result.profile_schema:
            reasons.append(STALE_CONFIGURATION)
        if profile.exclusion_semantics != result.current_semantics:
            reasons.append(STALE_CONFIGURATION)
        if tuple(profile.exclusions) != result.original_patterns:
            reasons.append(STALE_PATTERNS)
    effective_root = result.root if root is None else root
    try:
        hashes = capture_profile_configuration_hashes(
            result.profile_id,
            effective_root,
            recover=False,
        )
    except ProfileError as exc:
        return ExclusionPreviewRevalidation(
            valid=False,
            stale_reasons=tuple(dict.fromkeys(reasons)),
            configuration_hashes=result.configuration_hashes,
            inventory_fingerprint=result.inventory_fingerprint,
            error_code=PreviewErrorCode.CONFIGURATION_ERROR,
            error_message=str(exc),
        )
    if result.configuration_hashes != hashes:
        reasons.append(STALE_CONFIGURATION)
    fingerprint = result.inventory_fingerprint
    if check_inventory and result.inventory_fingerprint:
        scopes = tuple(
            _ScopeSpec(scope.kind, scope.source_id, scope.root)
            for scope in result.scopes
        )
        unique_roots = _unique_roots(scopes)
        try:
            inventories = {
                scope_root: _scan_root(scope_root)
                for scope_root in unique_roots
            }
        except OSError as exc:
            return ExclusionPreviewRevalidation(
                valid=False,
                stale_reasons=tuple(dict.fromkeys(reasons)),
                configuration_hashes=hashes,
                inventory_fingerprint=fingerprint,
                error_code=PreviewErrorCode.ANALYSIS_ERROR,
                error_message=f"no se pudo verificar el inventario: {exc}",
            )
        fingerprint, _duplicates = _fingerprint(scopes, inventories)
        if fingerprint != result.inventory_fingerprint:
            reasons.append(STALE_INVENTORY)
    reasons = list(dict.fromkeys(reasons))
    return ExclusionPreviewRevalidation(
        valid=not reasons,
        stale_reasons=tuple(reasons),
        configuration_hashes=hashes,
        inventory_fingerprint=fingerprint,
    )

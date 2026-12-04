"""JSON canonical workspace repository with atomic writes and optimistic revisions."""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from contextlib import contextmanager
from typing import Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

from ...contracts.dto import (
    InitialScopeDTO,
    MembershipRuleDTO,
    ReferenceConfigDTO,
    WorkspaceConfigDTO,
)
from ...contracts.errors import (
    ConfigurationCorrupted,
    Conflict,
    NotFound,
    StaleRevision,
    ValidationError,
)
from ...contracts.results import RevisionResult

_SCHEMA_VERSION = 1
_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(root: str) -> threading.RLock:
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(root, threading.RLock())


class FileWorkspaceRepository:
    """Canonical JSON configuration store.

    The whole workspace configuration and its membership rules are one document
    with one revision. Writes use an exclusive process file lock and an
    in-process lock, then replace the document atomically.
    """

    def __init__(self, root_path: str) -> None:
        self.root_path = os.path.abspath(os.path.expanduser(root_path))
        os.makedirs(self.root_path, exist_ok=True)

    def load(self, workspace_id: str) -> WorkspaceConfigDTO:
        path = self._path(workspace_id)
        with self._lock():
            return self._read(path, workspace_id)

    def list_ids(self) -> tuple[str, ...]:
        with self._lock():
            try:
                names = os.listdir(self.root_path)
            except OSError as exc:
                raise ConfigurationCorrupted(
                    f"cannot list workspace configurations: {exc}"
                ) from exc
        workspace_ids = []
        for name in names:
            if name.startswith(".") or not name.endswith(".json"):
                continue
            workspace_id = name[:-5]
            if _ID_RE.fullmatch(workspace_id):
                workspace_ids.append(workspace_id)
        return tuple(sorted(workspace_ids))

    def delete(self, workspace_id: str, expected_revision: str) -> None:
        path = self._path(workspace_id)
        with self._lock():
            if not os.path.exists(path):
                raise NotFound(f"workspace not found: {workspace_id}")
            current = self._read(path, workspace_id)
            if current.revision_id != expected_revision:
                raise StaleRevision(
                    f"workspace revision changed: expected {expected_revision}, "
                    f"current {current.revision_id}"
                )
            try:
                os.unlink(path)
            except FileNotFoundError as exc:
                raise NotFound(
                    f"workspace not found: {workspace_id}"
                ) from exc
            self._fsync_directory(self.root_path)

    def save(
        self,
        config: WorkspaceConfigDTO,
        expected_revision: str | None = None,
    ) -> RevisionResult:
        workspace_id = self._validated_id(config.workspace_id, "workspace id")
        path = self._path(workspace_id)
        with self._lock():
            exists = os.path.exists(path)
            if expected_revision is None:
                if exists:
                    raise Conflict(f"workspace already exists: {workspace_id}")
            else:
                if not exists:
                    raise NotFound(f"workspace not found: {workspace_id}")
                current = self._read(path, workspace_id)
                if current.revision_id != expected_revision:
                    raise StaleRevision(
                        f"workspace revision changed: expected {expected_revision}, "
                        f"current {current.revision_id}"
                    )
            new_revision = f"rev-{uuid.uuid4().hex}"
            payload = self._serialize(config, new_revision)
            self._atomic_write(path, payload)
            return RevisionResult(workspace_id, new_revision)

    # -- document ------------------------------------------------------
    def _serialize(self, config: WorkspaceConfigDTO, revision_id: str) -> bytes:
        if config.schema_version != _SCHEMA_VERSION:
            raise ValidationError(f"unsupported schema version: {config.schema_version}")
        workspace_id = self._validated_id(config.workspace_id, "workspace id")
        if not config.name or not config.master_root:
            raise ValidationError("workspace name and master root are required")
        if not config.references:
            raise ValidationError("workspace must contain at least one reference")
        references = []
        known_ids = set()
        for item in config.references:
            ref_id = self._validated_id(item.reference_id, "reference id")
            if ref_id in known_ids:
                raise ValidationError(f"duplicate reference id: {ref_id}")
            known_ids.add(ref_id)
            if not item.name or not item.analysis_root:
                raise ValidationError(f"reference {ref_id} is incomplete")
            references.append({
                "reference_id": ref_id,
                "name": item.name,
                "analysis_root": item.analysis_root,
                "sync_destination": item.sync_destination,
                "enabled": bool(item.enabled),
                "capabilities": list(item.capabilities),
                "normalization": item.normalization,
                "status": item.status,
                "initial_scope": (
                    {
                        "state": item.initial_scope.state,
                        "snapshot_id": item.initial_scope.snapshot_id,
                        "manifest_digest": item.initial_scope.manifest_digest,
                        "root_path": item.initial_scope.root_path,
                        "root_device": int(item.initial_scope.root_device),
                        "root_inode": int(item.initial_scope.root_inode),
                        "excluded_master_paths": list(
                            item.initial_scope.excluded_master_paths
                        ),
                        "initialized_at": item.initial_scope.initialized_at,
                    }
                    if item.initial_scope is not None else None
                ),
            })
        indeterminados: list[dict] = []
        excluidos: list[dict] = []
        seen_rules: set[tuple[str, str, str]] = set()
        for rule in config.rules:
            if rule.reference_id not in known_ids:
                raise ValidationError(f"rule references unknown reference: {rule.reference_id}")
            if not isinstance(rule.relative_path, str) or not rule.relative_path:
                raise ValidationError("membership rule has no relative path")
            key = (rule.reference_id, rule.domain, rule.relative_path)
            if key in seen_rules:
                raise ValidationError(f"duplicate membership rule: {rule.relative_path}")
            seen_rules.add(key)
            entry = {
                "reference_id": rule.reference_id,
                "relative_path": rule.relative_path,
            }
            if rule.domain == "MASTER":
                indeterminados.append(entry)
            elif rule.domain == "REFERENCE":
                excluidos.append(entry)
            else:
                raise ValidationError(f"unknown membership domain: {rule.domain}")
        document = {
            "schema_version": _SCHEMA_VERSION,
            "workspace_id": workspace_id,
            "name": config.name,
            "master_root": config.master_root,
            "revision_id": revision_id,
            "normalization": config.normalization,
            "references": references,
            "membership_rules": {
                "indeterminados": indeterminados,
                "excluidos": excluidos,
            },
        }
        return (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")

    def _read(self, path: str, expected_workspace_id: str) -> WorkspaceConfigDTO:
        if not os.path.exists(path):
            raise NotFound(f"workspace not found: {expected_workspace_id}")
        try:
            with open(path, "r", encoding="utf-8") as file:
                document = json.load(file)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConfigurationCorrupted(f"cannot read workspace configuration: {path}") from exc
        return self._parse(document, expected_workspace_id)

    def _parse(self, document: object, expected_workspace_id: str) -> WorkspaceConfigDTO:
        if not isinstance(document, dict):
            raise ConfigurationCorrupted("workspace configuration must be a JSON object")
        if document.get("schema_version") != _SCHEMA_VERSION:
            raise ConfigurationCorrupted("unsupported or missing schema_version")
        workspace_id = self._validated_id(
            document.get("workspace_id"), "workspace id", corrupted=True
        )
        if workspace_id != expected_workspace_id:
            raise ConfigurationCorrupted(
                f"workspace id mismatch: expected {expected_workspace_id}, got {workspace_id}"
            )
        name = document.get("name")
        master_root = document.get("master_root")
        revision_id = document.get("revision_id")
        if not isinstance(name, str) or not name:
            raise ConfigurationCorrupted("workspace name is missing")
        if not isinstance(master_root, str) or not master_root:
            raise ConfigurationCorrupted("master_root is missing")
        if not isinstance(revision_id, str) or not revision_id:
            raise ConfigurationCorrupted("revision_id is missing")
        normalization = document.get("normalization", "nfc")
        if not isinstance(normalization, str) or not normalization:
            raise ConfigurationCorrupted("normalization is invalid")
        raw_references = document.get("references")
        if not isinstance(raw_references, list) or not raw_references:
            raise ConfigurationCorrupted("references must be a non-empty list")
        references: list[ReferenceConfigDTO] = []
        known_ids: set[str] = set()
        for raw in raw_references:
            if not isinstance(raw, dict):
                raise ConfigurationCorrupted("invalid reference entry")
            reference_id = self._validated_id(
                raw.get("reference_id"), "reference id", corrupted=True
            )
            ref_name = raw.get("name")
            analysis_root = raw.get("analysis_root")
            if not isinstance(ref_name, str) or not ref_name:
                raise ConfigurationCorrupted(f"reference {reference_id} has no name")
            if not isinstance(analysis_root, str) or not analysis_root:
                raise ConfigurationCorrupted(f"reference {reference_id} has no analysis root")
            if reference_id in known_ids:
                raise ConfigurationCorrupted(f"duplicate reference id: {reference_id}")
            known_ids.add(reference_id)
            capabilities = raw.get("capabilities", [])
            if not isinstance(capabilities, list) or any(not isinstance(v, str) for v in capabilities):
                raise ConfigurationCorrupted(f"invalid capabilities for {reference_id}")
            sync_destination = raw.get("sync_destination", "")
            if not isinstance(sync_destination, str):
                raise ConfigurationCorrupted(f"invalid sync_destination for {reference_id}")
            enabled = raw.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ConfigurationCorrupted(f"invalid enabled flag for {reference_id}")
            reference_normalization = raw.get("normalization", "nfc")
            if not isinstance(reference_normalization, str) or not reference_normalization:
                raise ConfigurationCorrupted(f"invalid normalization for {reference_id}")
            status = raw.get("status", "ACTIVE")
            if not isinstance(status, str) or not status:
                raise ConfigurationCorrupted(f"invalid status for {reference_id}")
            availability = raw.get("availability", "AVAILABLE")
            if not isinstance(availability, str) or not availability:
                raise ConfigurationCorrupted(f"invalid availability for {reference_id}")
            raw_scope = raw.get("initial_scope")
            initial_scope = None
            if raw_scope is not None:
                if not isinstance(raw_scope, dict):
                    raise ConfigurationCorrupted(
                        f"invalid initial_scope for {reference_id}"
                    )
                scope_paths = raw_scope.get("excluded_master_paths", [])
                if (
                    not isinstance(scope_paths, list)
                    or any(not isinstance(path, str) or not path for path in scope_paths)
                ):
                    raise ConfigurationCorrupted(
                        f"invalid initial_scope paths for {reference_id}"
                    )
                try:
                    root_device = int(raw_scope.get("root_device", 0))
                    root_inode = int(raw_scope.get("root_inode", 0))
                except (TypeError, ValueError) as exc:
                    raise ConfigurationCorrupted(
                        f"invalid initial_scope identity for {reference_id}"
                    ) from exc
                state = raw_scope.get("state", "PENDING")
                snapshot_id = raw_scope.get("snapshot_id", "")
                manifest_digest = raw_scope.get("manifest_digest", "")
                root_path = raw_scope.get("root_path", "")
                initialized_at = raw_scope.get("initialized_at", "")
                if not all(isinstance(value, str) for value in (
                    state, snapshot_id, manifest_digest, root_path, initialized_at,
                )):
                    raise ConfigurationCorrupted(
                        f"invalid initial_scope fields for {reference_id}"
                    )
                initial_scope = InitialScopeDTO(
                    state=state,
                    snapshot_id=snapshot_id,
                    manifest_digest=manifest_digest,
                    root_path=root_path,
                    root_device=root_device,
                    root_inode=root_inode,
                    excluded_master_paths=tuple(scope_paths),
                    initialized_at=initialized_at,
                )
            references.append(ReferenceConfigDTO(
                reference_id=reference_id,
                name=ref_name,
                analysis_root=analysis_root,
                sync_destination=sync_destination,
                enabled=enabled,
                capabilities=tuple(capabilities),
                normalization=reference_normalization,
                status=status,
                availability=availability,
                initial_scope=initial_scope,
            ))
        membership = document.get("membership_rules", {})
        if not isinstance(membership, dict):
            raise ConfigurationCorrupted("membership_rules must be an object")
        rules: list[MembershipRuleDTO] = []
        seen_rules: set[tuple[str, str, str]] = set()
        for domain, key in (("MASTER", "indeterminados"), ("REFERENCE", "excluidos")):
            values = membership.get(key, [])
            if not isinstance(values, list):
                raise ConfigurationCorrupted(f"membership_rules.{key} must be a list")
            for raw in values:
                if not isinstance(raw, dict):
                    raise ConfigurationCorrupted("invalid membership rule")
                reference_id = self._validated_id(
                    raw.get("reference_id"), "rule reference id", corrupted=True
                )
                if reference_id not in known_ids:
                    raise ConfigurationCorrupted(f"rule references unknown reference: {reference_id}")
                relative_path = raw.get("relative_path")
                if not isinstance(relative_path, str) or not relative_path:
                    raise ConfigurationCorrupted("membership rule has no relative path")
                rule_key = (reference_id, domain, relative_path)
                if rule_key in seen_rules:
                    raise ConfigurationCorrupted(f"duplicate membership rule: {relative_path}")
                seen_rules.add(rule_key)
                rules.append(MembershipRuleDTO(reference_id, domain, relative_path))
        return WorkspaceConfigDTO(
            schema_version=_SCHEMA_VERSION,
            workspace_id=workspace_id,
            name=name,
            master_root=master_root,
            references=tuple(references),
            rules=tuple(rules),
            revision_id=revision_id,
            normalization=normalization,
        )

    # -- atomic I/O ----------------------------------------------------
    def _atomic_write(self, path: str, payload: bytes) -> None:
        directory = os.path.dirname(path)
        self._cleanup_stale_temps(path)
        fd = -1
        temporary = ""
        try:
            fd, temporary = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.", suffix=".tmp")
            with os.fdopen(fd, "wb") as file:
                fd = -1
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
            temporary = ""
            self._fsync_directory(directory)
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def _cleanup_stale_temps(self, path: str) -> None:
        prefix = f".{os.path.basename(path)}."
        try:
            names = os.listdir(self.root_path)
        except OSError:
            return
        for name in names:
            if name.startswith(prefix) and name.endswith(".tmp"):
                try:
                    os.unlink(os.path.join(self.root_path, name))
                except OSError:
                    pass

    @staticmethod
    def _fsync_directory(directory: str) -> None:
        try:
            fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def _path(self, workspace_id: str) -> str:
        safe = self._validated_id(workspace_id, "workspace id")
        return os.path.join(self.root_path, f"{safe}.json")

    @staticmethod
    def _validated_id(value: object, label: str, *, corrupted: bool = False) -> str:
        text = value if isinstance(value, str) else ""
        if not text or not _ID_RE.fullmatch(text):
            if corrupted:
                raise ConfigurationCorrupted(f"invalid {label}: {value!r}")
            raise ValidationError(f"invalid {label}: {value!r}")
        return text

    @contextmanager
    def _lock(self) -> Iterator[None]:
        thread_lock = _thread_lock(self.root_path)
        thread_lock.acquire()
        lock_path = os.path.join(self.root_path, ".workspace.lock")
        fd = -1
        try:
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fd >= 0:
                try:
                    if fcntl is not None:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)
            thread_lock.release()

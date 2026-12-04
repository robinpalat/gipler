"""Authority service: acquisition, fencing, validation and release (B2).

Coordinates the canonical identity, the two-phase OS lock manager and the
durable Authority DB. The ``PlanAuthorityGuard`` connects the B2.1 predicate to
the existing pre-publication hook in ``FileOperationExecutor``.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import uuid
from dataclasses import dataclass
from typing import Callable

from ..contracts.errors import Blocked, Conflict, ValidationError
from .identity import FILE, SUBTREE, IdentityError, resolve_target
from .identity import ResourceIdentity
from .lock import (
    AuthorityLockManager,
    EXCLUSIVE,
    LockSpec,
    PHASE_ANCHOR,
    PHASE_OBJECT,
    SHARED,
)
from .runtime import process_start_ref
from .store import AuthorityStore


@dataclass(frozen=True, slots=True)
class ScopeRequest:
    identity: ResourceIdentity
    mode: str

    def __post_init__(self) -> None:
        if self.mode not in (SHARED, EXCLUSIVE):
            raise ValidationError(f"invalid lease mode: {self.mode}")


def _fingerprint(scopes: list[ScopeRequest]) -> str:
    payload = sorted(
        (scope.identity.identity_key, scope.mode) for scope in scopes
    )
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class Acquisition:
    """Handle for one RESERVED acquisition owning OS locks and leases."""

    def __init__(self, service: "AuthorityService", acquisition: dict,
                 lock_set, resource_ids: tuple[str, ...]) -> None:
        self._service = service
        self.acquisition_id = str(acquisition["acquisition_id"])
        self.request_key = str(acquisition["request_key"])
        self.resource_ids = resource_ids
        self._lock_set = lock_set
        self.execution_id = ""
        self._closed = False

    def validate(self, resource_id: str, mode: str = EXCLUSIVE) -> None:
        if not self.execution_id:
            raise Blocked("acquisition is not linked to an execution")
        self._service.store.validate(
            acquisition_id=self.acquisition_id,
            resource_id=resource_id,
            mode=mode,
            fencing_token=self._service.token_for(
                self.acquisition_id, resource_id
            ),
            execution_id=self.execution_id,
        )

    def bind_created_objects(self) -> None:
        """Bind newly created objects to their reserved resources.

        Called on a successful acquisition close. A resource reserved as an
        absent target is bound in place (same resource_id) once the object
        exists, preserving the anchor binding and fencing sequence.
        """
        for resource_id in self.resource_ids:
            try:
                resource = self._service.store.get_resource(resource_id)
            except Exception:
                continue
            if resource.get("object_id") is not None:
                continue
            path = resource.get("canonical_path")
            if not path or not os.path.exists(path):
                continue
            try:
                ident = resolve_target(path, resource["kind"])
                if ident.object_key is not None:
                    self.extend_locks([
                        LockSpec(ident.object_key, EXCLUSIVE, PHASE_OBJECT)
                    ])
                self._service.store.resolve_resource(ident)
            except Exception:
                continue

    def mark_effect(self) -> None:
        self._service.store.mark_effects_started(self.acquisition_id)

    def extend_locks(self, specs: list[LockSpec]) -> None:
        self._lock_set.extend(specs)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            try:
                acquisition = self._service.store.get_acquisition(
                    self.acquisition_id
                )
            except Exception:
                acquisition = None
            if acquisition is not None and acquisition["state"] != "RECOVERY_REQUIRED":
                try:
                    if acquisition["state"] == "ACTIVE":
                        self.bind_created_objects()
                    self._service.store.release(
                        self.acquisition_id, self._service.owner_id
                    )
                except Exception:
                    try:
                        self._service.store.mark_recovery(
                            self.acquisition_id, "release failed"
                        )
                    except Exception:
                        pass
        finally:
            self._lock_set.release()

    def abort(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._service.store.release(self.acquisition_id, self._service.owner_id)
        except Exception:
            try:
                self._service.store.mark_recovery(
                    self.acquisition_id, "aborted acquisition"
                )
            except Exception:
                pass
        finally:
            self._lock_set.release()

    def mark_recovery(self, reason: str) -> None:
        """Keep durable authority for recovery; release only OS locks.

        Used when the physical outcome or its terminal persistence is uncertain.
        The lease stays RECOVERY_REQUIRED so a later owner is fail-closed until
        a B3/operator reconciliation (no automatic takeover).
        """
        if self._closed:
            return
        self._closed = True
        try:
            try:
                self._service.store.mark_recovery(self.acquisition_id, reason)
            except Exception:
                pass
        finally:
            self._lock_set.release()


class AuthorityService:
    """High-level durable authority operations for one owner/process."""

    def __init__(
        self,
        store: AuthorityStore,
        lock_manager: AuthorityLockManager,
        *,
        owner_id: str | None = None,
        process_instance_id: str | None = None,
        process_id: int | None = None,
    ) -> None:
        self.store = store
        self.lock_manager = lock_manager
        instance = process_instance_id or f"authority-{os.getpid()}-{uuid.uuid4().hex}"
        self.owner_id = owner_id or store.register_owner(
            instance,
            process_id=(
                process_id if process_id is not None else os.getpid()
            ),
            host_id=socket.gethostname(),
            process_start_ref=process_start_ref(os.getpid()),
        )

    # -- acquisition ----------------------------------------------------
    def _lock_specs(self, scopes: list[ScopeRequest]) -> list[LockSpec]:
        specs: list[LockSpec] = []
        for scope in scopes:
            ident = scope.identity
            specs.append(LockSpec(ident.anchor_key, scope.mode, PHASE_ANCHOR))
            if ident.object_key is not None:
                specs.append(LockSpec(ident.object_key, scope.mode, PHASE_OBJECT))
        return specs

    def acquire(
        self,
        scopes: list[ScopeRequest],
        *,
        request_key: str | None = None,
        request_fingerprint: str | None = None,
    ) -> Acquisition:
        if not scopes:
            raise ValidationError("at least one scope is required")
        merged: dict[str, ScopeRequest] = {}
        for scope in scopes:
            key = scope.identity.identity_key
            existing = merged.get(key)
            if existing is None or scope.mode == EXCLUSIVE:
                merged[key] = scope
        ordered = list(merged.values())
        lock_set = self.lock_manager.acquire(self._lock_specs(ordered))
        try:
            resources = [
                self.store.resolve_resource(scope.identity) for scope in ordered
            ]
            acquisition = self.store.create_acquisition(
                owner_id=self.owner_id,
                request_key=request_key or f"request-{uuid.uuid4().hex}",
                request_fingerprint=request_fingerprint or _fingerprint(ordered),
                scopes=[
                    (resource, scope.mode)
                    for resource, scope in zip(resources, ordered)
                ],
            )
        except BaseException:
            lock_set.release()
            raise
        return Acquisition(
            self, acquisition,
            lock_set, tuple(str(item["resource_id"]) for item in resources),
        )

    # -- B1 coordination ------------------------------------------------
    def begin_build(self, acquisition: Acquisition) -> None:
        self.store.set_creation_state(acquisition.acquisition_id, "B_STARTED")

    def record_created(self, acquisition: Acquisition, execution_id: str) -> None:
        self.store.set_creation_state(acquisition.acquisition_id, "B_CREATED")
        acquisition.execution_id = execution_id

    def link(self, acquisition: Acquisition, execution_id: str) -> None:
        acquisition.execution_id = execution_id
        self.store.link_execution(acquisition.acquisition_id, execution_id)

    def token_for(self, acquisition_id: str, resource_id: str) -> int:
        return int(self.store.lease_for(acquisition_id, resource_id)["fencing_token"])

    def validate(
        self, acquisition: Acquisition, resource_id: str,
        mode: str = EXCLUSIVE,
    ) -> None:
        acquisition.validate(resource_id, mode)

    def release(self, acquisition: Acquisition) -> None:
        acquisition.close()


def scopes_for_plan(plan, source_root: str, destination_root: str) -> list[ScopeRequest]:
    """Build the authority scopes required by an authorized file plan."""
    scopes: dict[str, ScopeRequest] = {}
    for operation in getattr(plan, "operations", ()):
        state = getattr(operation, "authorization_state", "")
        if str(getattr(state, "value", state)) != "AUTHORIZED":
            continue
        relative = str(getattr(operation, "relative_path", "") or "")
        if not relative and hasattr(operation, "relative_path"):
            relative = str(getattr(operation.relative_path, "value", ""))
        if not relative:
            continue
        kind = getattr(operation, "kind", "")
        kind_value = str(getattr(kind, "value", kind))
        destination = os.path.join(destination_root, *relative.split("/"))
        try:
            dest_ident = resolve_target(destination, FILE)
        except IdentityError as exc:
            raise Blocked(str(exc)) from exc
        scopes[dest_ident.identity_key] = ScopeRequest(dest_ident, EXCLUSIVE)
        if kind_value == "DELETE":
            continue
        source = os.path.join(source_root, *relative.split("/"))
        try:
            src_ident = resolve_target(source, FILE)
        except IdentityError as exc:
            raise Blocked(str(exc)) from exc
        if src_ident.identity_key not in scopes:
            scopes[src_ident.identity_key] = ScopeRequest(src_ident, SHARED)
    return list(scopes.values())


def scopes_for_tree(tree) -> list[ScopeRequest]:
    """Build the durable scopes for one authorized tree operation.

    The destination root is reserved as an EXCLUSIVE SUBTREE, which covers all
    authorized directory and file effects. Authorized source files are reserved
    SHARED so a concurrent file operation cannot modify a source while the tree
    reads it, mirroring ``scopes_for_plan``. The approved conservative hardlink
    policy still applies: a hardlinked source on the same volume as the
    destination subtree is rejected rather than tracked heuristically.
    """
    auth = getattr(tree, "authorization", None)
    if auth is None:
        raise Blocked("tree is not authorized")
    relative = getattr(tree, "root_relative_path", "")
    relative = str(getattr(relative, "value", relative))
    destination_root = str(getattr(auth, "destination_root_path", ""))
    source_root = str(getattr(auth, "source_root_path", ""))
    if not destination_root or not relative:
        raise Blocked("tree destination scope is unavailable")
    root = os.path.join(destination_root, *relative.split("/"))
    try:
        identity = resolve_target(root, SUBTREE)
    except IdentityError as exc:
        raise Blocked(str(exc)) from exc
    scopes: dict[str, ScopeRequest] = {
        identity.identity_key: ScopeRequest(identity, EXCLUSIVE)
    }
    authorized_ids = {
        str(item) for item in getattr(
            auth, "authorized_file_operation_ids", ()
        )
    }
    authorized_paths = set(getattr(auth, "authorized_element_paths", ()))
    for operation in getattr(tree, "file_operations", ()):
        if str(getattr(operation, "operation_id", "")) not in authorized_ids:
            continue
        operation_relative = getattr(operation, "relative_path", "")
        operation_relative = str(
            getattr(operation_relative, "value", operation_relative)
        )
        if not operation_relative or (
            operation_relative not in authorized_paths
        ):
            continue
        kind = getattr(operation, "kind", "")
        kind_value = str(getattr(kind, "value", kind))
        if kind_value == "DELETE":
            continue
        if not source_root:
            raise Blocked("tree source scope is unavailable")
        source = os.path.join(
            source_root, *operation_relative.split("/")
        )
        try:
            source_identity = resolve_target(source, FILE)
        except IdentityError as exc:
            raise Blocked(str(exc)) from exc
        if source_identity.identity_key not in scopes:
            scopes[source_identity.identity_key] = ScopeRequest(
                source_identity, SHARED
            )
    return list(scopes.values())


class TreeAuthorityGuard:
    """Subtree guard for one tree execution under durable authority.

    The tree session acquires this before any physical effect, links it to the
    tree journal execution id, validates the root identity and every lease
    before each effect, and settles it (release or RECOVERY_REQUIRED) according
    to the confirmed outcome.
    """

    def __init__(
        self, service: "AuthorityService", acquisition: Acquisition,
        root_path: str,
    ) -> None:
        self.service = service
        self.acquisition = acquisition
        self.root_path = root_path
        self.execution_id = ""
        self._settled = False

    @classmethod
    def acquire(cls, service: "AuthorityService", tree) -> "TreeAuthorityGuard":
        auth = getattr(tree, "authorization", None)
        if auth is None:
            raise Blocked("tree is not authorized for durable authority")
        relative = getattr(tree, "root_relative_path", "")
        relative = str(getattr(relative, "value", relative))
        root_path = os.path.join(
            str(auth.destination_root_path), *relative.split("/")
        )
        tree_id = str(getattr(tree, "tree_id", ""))
        acquisition = service.acquire(
            scopes_for_tree(tree),
            request_key=f"tree:{tree_id}:{uuid.uuid4().hex}",
        )
        return cls(service, acquisition, root_path)

    @property
    def settled(self) -> bool:
        return self._settled

    def link(self, execution_id: str) -> None:
        if self.execution_id:
            return
        if not execution_id:
            raise Blocked("tree authority requires an execution id")
        self.service.begin_build(self.acquisition)
        self.service.record_created(self.acquisition, execution_id)
        self.service.link(self.acquisition, execution_id)
        self.execution_id = execution_id

    def validate(self) -> None:
        if not self.execution_id:
            self.link(f"tree-authority-{uuid.uuid4().hex}")
        # Record that physical effects are starting; recovery diagnostics must
        # not report a tree with effects as "effects_started=0".
        self.acquisition.mark_effect()
        try:
            self.acquisition.bind_created_objects()
        except Exception as exc:
            raise Blocked(f"tree authority binding failed: {exc}") from exc
        for resource_id in self.acquisition.resource_ids:
            resource = self.service.store.get_resource(resource_id)
            object_id = resource.get("object_id")
            path = resource.get("canonical_path")
            kind = resource.get("kind")
            if object_id is None:
                continue
            if not path or kind not in (FILE, SUBTREE):
                raise Blocked("tree authority resource is not a physical scope")
            try:
                current = resolve_target(path, kind)
            except IdentityError as exc:
                raise Blocked(
                    f"tree authority identity is unavailable: {exc}"
                ) from exc
            if current.object_id != object_id:
                raise Blocked(
                    "tree authority resource identity changed"
                )
        for resource_id in self.acquisition.resource_ids:
            lease = self.service.store.lease_for(
                self.acquisition.acquisition_id, resource_id
            )
            self.acquisition.validate(resource_id, lease["lease_mode"])

    def close(self, *, uncertain: bool, reason: str) -> None:
        if self._settled:
            return
        self._settled = True
        try:
            if uncertain:
                self.acquisition.mark_recovery(reason)
            else:
                self.acquisition.close()
        except Exception:
            # Release failures leave a durable lease that fails closed.
            pass


class AcquisitionGuard:
    """Validator for an already-acquired, already-linked acquisition.

    Used by the facade, which acquires authority *before* creating the B1
    journal row (OS-first / Authority-before-journal ordering).
    """

    def __init__(
        self, service: AuthorityService, acquisition: Acquisition,
        plan=None, destination_root: str = "",
    ) -> None:
        self.service = service
        self.acquisition = acquisition
        self._by_path: dict[str, str] = {}
        for resource_id in acquisition.resource_ids:
            resource = service.store.get_resource(resource_id)
            path = resource.get("canonical_path")
            if path:
                self._by_path[path] = resource_id
        self._operation_kind: dict[str, str] = {}
        if plan is not None and destination_root:
            for operation in getattr(plan, "operations", ()):
                relative = getattr(operation, "relative_path", "")
                relative = str(getattr(relative, "value", relative))
                if not relative:
                    continue
                kind = getattr(operation, "kind", "")
                path = os.path.realpath(os.path.join(
                    destination_root, *relative.split("/")
                ))
                self._operation_kind[path] = str(getattr(kind, "value", kind))
        self._retire_after_close: list[str] = []

    def validator_for(self, destination: str) -> Callable[[], None]:
        def _validate() -> None:
            path = os.path.realpath(os.path.abspath(destination))
            resource_id = self._by_path.get(path)
            if resource_id is None:
                try:
                    ident = resolve_target(path, FILE)
                except IdentityError as exc:
                    raise Blocked(str(exc)) from exc
                resource = (
                    self.service.store.find_by_anchor(ident.anchor_key)
                    if ident.object_key is None
                    else self.service.store.find_by_object(ident.object_key)
                )
                if resource is None:
                    raise Blocked("destination has no durable resource authority")
                resource_id = str(resource["resource_id"])
                self._by_path[path] = resource_id
            self.acquisition.mark_effect()
            self.acquisition.validate(resource_id, EXCLUSIVE)

        return _validate

    def _finalize(self) -> None:
        for resource_id in self.acquisition.resource_ids:
            try:
                resource = self.service.store.get_resource(resource_id)
            except Exception:
                continue
            path = resource.get("canonical_path")
            if not path:
                continue
            path = os.path.realpath(path)
            operation_kind = self._operation_kind.get(path, "")
            if os.path.exists(path):
                try:
                    current = resolve_target(
                        path, resource["kind"]
                    )
                except IdentityError:
                    continue
                if resource.get("object_id") is None:
                    if current.object_key is None:
                        continue
                    try:
                        self.acquisition.extend_locks([
                            LockSpec(current.object_key, EXCLUSIVE, PHASE_OBJECT)
                        ])
                        self.service.store.resolve_resource(current)
                    except Exception:
                        # Without the object lock / a clean bind we fail closed;
                        # the resource stays an absent reservation.
                        continue
                elif (
                    operation_kind == "REPLACE_MODIFIED"
                    and current.object_key is not None
                    and resource.get("object_id") != current.object_id
                ):
                    try:
                        self.acquisition.extend_locks([
                            LockSpec(current.object_key, EXCLUSIVE, PHASE_OBJECT)
                        ])
                    except Exception:
                        # Never rotate authority without the new object lock.
                        continue
                    try:
                        self.service.store.rotate_object(
                            resource_id, current,
                            self.acquisition.acquisition_id,
                        )
                    except Exception:
                        continue
            elif operation_kind == "DELETE":
                self._retire_after_close.append(resource_id)

    def close(self) -> None:
        try:
            self._finalize()
        finally:
            self.acquisition.close()
        for resource_id in self._retire_after_close:
            try:
                self.service.store.retire_resource(
                    resource_id, "deleted under durable authority"
                )
            except Exception:
                pass

    def abort(self) -> None:
        self.acquisition.abort()

    def mark_recovery(self, reason: str) -> None:
        self.acquisition.mark_recovery(reason)


class PlanAuthorityGuard:
    """Context manager gating one plan's effects behind durable authority.

    The guard acquires scopes before effects (from the JV/FILE plan), links the
    already-created B1 execution, and exposes ``validator_for(path)`` closures
    suitable for ``FileExecutionContext.authority_validator``.
    """

    def __init__(
        self,
        service: AuthorityService,
        plan,
        source_root: str,
        destination_root: str,
        execution_id: str,
        *,
        request_key: str | None = None,
    ) -> None:
        self.service = service
        self.plan = plan
        self.source_root = source_root
        self.destination_root = destination_root
        self.execution_id = execution_id
        self.request_key = request_key or f"request-{execution_id}"
        self.acquisition: Acquisition | None = None
        self._by_path: dict[str, str] = {}

    def _scopes(self) -> list[ScopeRequest]:
        scopes: dict[str, ScopeRequest] = {}
        for operation in getattr(self.plan, "operations", ()):
            if getattr(operation, "authorization_state", "") != "AUTHORIZED":
                continue
            relative = str(getattr(operation, "relative_path", "") or "")
            if not relative:
                continue
            dest = os.path.join(self.destination_root, *relative.split("/"))
            try:
                dest_ident = resolve_target(dest, FILE)
            except IdentityError as exc:
                raise Blocked(str(exc)) from exc
            scopes[dest_ident.identity_key] = ScopeRequest(dest_ident, EXCLUSIVE)
            src = os.path.join(self.source_root, *relative.split("/"))
            try:
                src_ident = resolve_target(src, FILE)
            except IdentityError as exc:
                raise Blocked(str(exc)) from exc
            if src_ident.identity_key not in scopes:
                scopes[src_ident.identity_key] = ScopeRequest(src_ident, SHARED)
        return list(scopes.values())

    def __enter__(self) -> "PlanAuthorityGuard":
        scopes = self._scopes()
        if not scopes:
            raise Blocked("plan has no authorizable scopes")
        acquisition = self.service.acquire(
            scopes, request_key=self.request_key
        )
        try:
            self.service.begin_build(acquisition)
            self.service.record_created(acquisition, self.execution_id)
            self.service.link(acquisition, self.execution_id)
        except BaseException:
            acquisition.abort()
            raise
        self.acquisition = acquisition
        for resource_id in acquisition.resource_ids:
            resource = self.service.store.get_resource(resource_id)
            path = resource.get("canonical_path")
            if path:
                self._by_path[path] = resource_id
        return self

    def validator_for(self, destination: str) -> Callable[[], None]:
        def _validate() -> None:
            if self.acquisition is None:
                raise Blocked("authority guard is not active")
            path = os.path.realpath(os.path.abspath(destination))
            resource_id = self._by_path.get(path)
            if resource_id is None:
                try:
                    ident = resolve_target(path, FILE)
                except IdentityError as exc:
                    raise Blocked(str(exc)) from exc
                resource = (
                    self.service.store.find_by_anchor(ident.anchor_key)
                    if ident.object_key is None
                    else self.service.store.find_by_object(ident.object_key)
                )
                if resource is None:
                    raise Blocked("destination has no durable resource authority")
                resource_id = str(resource["resource_id"])
                self._by_path[path] = resource_id
            self.acquisition.mark_effect()
            self.acquisition.validate(resource_id, EXCLUSIVE)

        return _validate

    def __exit__(self, exc_type, exc, traceback) -> None:
        if self.acquisition is not None:
            if exc_type is None:
                self.acquisition.close()
            else:
                self.acquisition.abort()
            self.acquisition = None

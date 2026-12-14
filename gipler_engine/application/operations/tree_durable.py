"""Durable tree execution identity and destination ownership coordination."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ...contracts.errors import Conflict, NotFound, StaleRevision
from ...contracts.tree_durable import (
    DurableTreeLockCategory,
    ProcessInstanceDTO,
    TreeDestinationLockDTO,
    TreeDestinationLockState,
    TreeExecutionDurableState,
    TreeExecutionFinalResultDTO,
    TreeExecutionIdentityDTO,
    TreeExecutionOpenDTO,
    TreeRecoveryState,
    normalize_destination_path,
)
from ...domain.operations.plan import PlanState
from ...domain.operations.tree import PlannedTreeOperation, TreeAuthorization
from .target_reservations import TargetReservationRegistry


@dataclass(frozen=True, slots=True)
class DurableTreeLockEntry:
    category: DurableTreeLockCategory
    lock: TreeDestinationLockDTO
    execution: TreeExecutionIdentityDTO | None = None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DurableTreeLockCatalog:
    entries: tuple[DurableTreeLockEntry, ...] = ()
    orphan_executions: tuple[TreeExecutionIdentityDTO, ...] = ()

    def by_category(
        self, category: DurableTreeLockCategory,
    ) -> tuple[DurableTreeLockEntry, ...]:
        return tuple(item for item in self.entries if item.category is category)

    @property
    def blocked_paths(self) -> tuple[str, ...]:
        return tuple(sorted({
            item.lock.normalized_path
            for item in self.entries
            if item.category is not DurableTreeLockCategory.RELEASED
        }))

    @property
    def active_current(self) -> tuple[DurableTreeLockEntry, ...]:
        return self.by_category(DurableTreeLockCategory.ACTIVE_CURRENT)

    @property
    def active_foreign(self) -> tuple[DurableTreeLockEntry, ...]:
        return self.by_category(DurableTreeLockCategory.ACTIVE_FOREIGN)

    @property
    def expired(self) -> tuple[DurableTreeLockEntry, ...]:
        return self.by_category(DurableTreeLockCategory.EXPIRED)

    @property
    def recovery_required(self) -> tuple[DurableTreeLockEntry, ...]:
        return self.by_category(DurableTreeLockCategory.RECOVERY_REQUIRED)

    @property
    def inconsistent(self) -> tuple[DurableTreeLockEntry, ...]:
        return self.by_category(DurableTreeLockCategory.INCONSISTENT)

    @property
    def inconsistent_executions(self) -> tuple[TreeExecutionIdentityDTO, ...]:
        return self.orphan_executions

    def install_blocked_reservations(
        self, registry: TargetReservationRegistry,
    ) -> tuple[str, ...]:
        """Install unowned non-executable blocks for every unreleased lock."""
        installed: list[str] = []
        for path in self.blocked_paths:
            if not registry.claim(path, None):
                raise Conflict(
                    f"destination is already reserved elsewhere: {path}"
                )
            installed.append(path)
        return tuple(installed)


class DurableTreeExecutionService:
    """Coordinate durable identity, OS lock and durable destination lock."""

    def __init__(
        self,
        journal,
        file_locker,
        *,
        instance_id: str | None = None,
        process_id: int | None = None,
    ) -> None:
        self.journal = journal
        self.file_locker = file_locker
        self.instance: ProcessInstanceDTO = journal.register_process_instance(
            instance_id=instance_id,
            process_id=os.getpid() if process_id is None else process_id,
        )
        self._authorities: dict[str, tuple[int, object]] = {}

    @property
    def instance_id(self) -> str:
        return self.instance.instance_id

    def open_execution(
        self,
        tree: PlannedTreeOperation,
        *,
        workspace_revision_id: str = "",
        source_device: int = 0,
        source_inode: int = 0,
        destination_device: int = 0,
        destination_inode: int = 0,
        execution_id: str | None = None,
    ) -> TreeExecutionOpenDTO:
        if tree.state is not PlanState.AUTHORIZED or tree.authorization is None:
            raise StaleRevision("tree is not authorized")
        auth = tree.authorization
        manifest = tree.canonical_manifest()
        manifest_digest = _json_digest(manifest)
        if manifest_digest != str(tree.manifest_digest).lower():
            raise StaleRevision(
                "canonical manifest digest does not match the authorized digest"
            )
        authorization = _authorization_snapshot(auth)
        normalized = normalize_destination_path(os.path.join(
            auth.destination_root_path,
            *tree.root_relative_path.value.split("/"),
        ))
        handle = self.file_locker.acquire(normalized)
        try:
            opened = self.journal.create_tree_execution(
                process_instance_id=self.instance.instance_id,
                workspace_id=str(tree.workspace_id),
                reference_id=str(tree.reference_id),
                workspace_revision_id=str(workspace_revision_id),
                analysis_id=str(tree.analysis_id),
                tree_id=tree.tree_id,
                manifest_digest=manifest_digest,
                authorization_id=auth.authorization_id,
                direction=tree.direction.value,
                root_relative_path=tree.root_relative_path.value,
                source_root_id=str(tree.source_root_id),
                source_root_path=tree.source_root_path,
                destination_root_id=str(tree.destination_root_id),
                destination_root_path=tree.destination_root_path,
                rules_revision_id=tree.rules_revision_id,
                master_capture_id=tree.master_capture_id,
                reference_capture_id=tree.reference_capture_id,
                manifest=manifest,
                authorization=authorization,
                normalized_destination_path=normalized,
                source_device=int(source_device),
                source_inode=int(source_inode),
                destination_device=int(destination_device),
                destination_inode=int(destination_inode),
                execution_id=execution_id,
            )
        except BaseException:
            handle.release()
            raise
        self._authorities[opened.identity.execution_id] = (
            opened.identity.fencing_token, handle
        )
        return opened

    def heartbeat(self, execution_id: str) -> TreeExecutionIdentityDTO:
        authority = self._authorities.get(execution_id)
        if authority is None:
            raise NotFound(
                f"execution is not owned by this process: {execution_id}"
            )
        fencing_token, _handle = authority
        return self.journal.renew_tree_execution(
            execution_id, self.instance.instance_id, fencing_token
        )

    def release(self, execution_id: str) -> TreeDestinationLockDTO:
        authority = self._authorities.get(execution_id)
        if authority is None:
            raise NotFound(
                f"execution is not owned by this process: {execution_id}"
            )
        fencing_token, handle = authority
        lock = self.journal.release_tree_destination_lock(
            execution_id, self.instance.instance_id, fencing_token
        )
        handle.release()
        del self._authorities[execution_id]
        return lock

    def validate(self, execution_id: str) -> TreeExecutionIdentityDTO:
        authority = self._authorities.get(execution_id)
        if authority is None:
            raise NotFound(
                f"execution is not owned by this process: {execution_id}"
            )
        fencing_token, _handle = authority
        return self.journal.validate_tree_execution_authority(
            execution_id, self.instance.instance_id, fencing_token
        )

    def persist_final_result(
        self,
        execution_id: str,
        *,
        state: str,
        verification_state: str,
        consistency_state: str,
        result: dict,
        authorized_count: int,
        confirmed_count: int,
        not_applied_count: int,
        failed_count: int,
        ambiguous_count: int,
        release_state: str = "HELD",
        reasons: tuple[str, ...] = (),
        uncertainties: tuple[str, ...] = (),
    ) -> TreeExecutionFinalResultDTO:
        authority = self._authorities.get(execution_id)
        if authority is None:
            raise NotFound(
                f"execution is not owned by this process: {execution_id}"
            )
        fencing_token, _handle = authority
        return self.journal.persist_tree_final_result(
            execution_id,
            self.instance.instance_id,
            fencing_token,
            state=state,
            verification_state=verification_state,
            consistency_state=consistency_state,
            result=result,
            authorized_count=authorized_count,
            confirmed_count=confirmed_count,
            not_applied_count=not_applied_count,
            failed_count=failed_count,
            ambiguous_count=ambiguous_count,
            release_state=release_state,
            reasons=reasons,
            uncertainties=uncertainties,
        )

    def mark_verifying(self, execution_id: str) -> TreeExecutionIdentityDTO:
        authority = self._authorities.get(execution_id)
        if authority is None:
            raise NotFound(
                f"execution is not owned by this process: {execution_id}"
            )
        fencing_token, _handle = authority
        return self.journal.mark_tree_execution_verifying(
            execution_id, self.instance.instance_id, fencing_token
        )

    def close(self) -> None:
        """Release only OS handles; durable locks remain for recovery."""
        for _fencing_token, handle in tuple(self._authorities.values()):
            handle.release()
        self._authorities.clear()

    def mark_expired_locks(
        self, timeout_seconds: float, *, now: str | None = None,
    ) -> tuple[TreeDestinationLockDTO, ...]:
        return self.journal.mark_expired_tree_locks(
            timeout_seconds, now=now
        )

    def catalog(
        self, *, timeout_seconds: float = 300.0, now: str | None = None,
    ) -> DurableTreeLockCatalog:
        current = _parse_time(now or _now())
        cutoff = current - timedelta(seconds=float(timeout_seconds))
        executions = {
            item.execution_id: item
            for item in self.journal.list_tree_executions()
        }
        entries: list[DurableTreeLockEntry] = []
        lock_rows = self.journal.list_tree_destination_locks()
        lock_execution_ids = {item.execution_id for item in lock_rows}
        orphan_executions = tuple(
            execution for execution_id, execution in executions.items()
            if execution_id not in lock_execution_ids
            and execution.state is not TreeExecutionDurableState.CLOSED
        )
        for lock in lock_rows:
            if lock.state is TreeDestinationLockState.RELEASED:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.RELEASED, lock
                ))
                continue
            execution = executions.get(lock.execution_id)
            if execution is None:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.INCONSISTENT,
                    lock,
                    reason="lock has no matching execution",
                ))
                continue
            if (
                execution.process_instance_id != lock.process_instance_id
                or execution.fencing_token != lock.fencing_token
            ):
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.INCONSISTENT,
                    lock,
                    execution,
                    "lock and execution ownership disagree",
                ))
                continue
            try:
                self.journal.get_tree_execution_manifest(execution.execution_id)
            except Exception as exc:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.INCONSISTENT,
                    lock,
                    execution,
                    f"manifest is unavailable or invalid: {type(exc).__name__}",
                ))
                continue
            if (
                lock.state is TreeDestinationLockState.RECOVERY_REQUIRED
                or execution.recovery_state is not TreeRecoveryState.NONE
                or execution.state
                is TreeExecutionDurableState.RECONCILIATION_REQUIRED
            ):
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.RECOVERY_REQUIRED,
                    lock,
                    execution,
                ))
                continue
            if lock.state is TreeDestinationLockState.RELEASE_PENDING:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.RECOVERY_REQUIRED,
                    lock,
                    execution,
                    "lock release was not confirmed",
                ))
                continue
            if execution.state in {
                TreeExecutionDurableState.VERIFYING,
                TreeExecutionDurableState.VERIFIED_PENDING_RELEASE,
            }:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.RECOVERY_REQUIRED,
                    lock,
                    execution,
                    "final verification or release is pending",
                ))
                continue
            if execution.state is not TreeExecutionDurableState.ACTIVE:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.INCONSISTENT,
                    lock,
                    execution,
                    "active lock belongs to a non-active execution",
                ))
                continue
            try:
                heartbeat = _parse_time(lock.heartbeat_at)
            except (TypeError, ValueError):
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.INCONSISTENT,
                    lock,
                    execution,
                    "lock heartbeat is invalid",
                ))
                continue
            if heartbeat <= cutoff:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.EXPIRED,
                    lock,
                    execution,
                ))
            elif execution.process_instance_id == self.instance.instance_id:
                if lock.execution_id in self._authorities:
                    entries.append(DurableTreeLockEntry(
                        DurableTreeLockCategory.ACTIVE_CURRENT,
                        lock,
                        execution,
                    ))
                else:
                    entries.append(DurableTreeLockEntry(
                        DurableTreeLockCategory.RECOVERY_REQUIRED,
                        lock,
                        execution,
                        "durable authority exists but the OS handle is not held",
                    ))
            else:
                entries.append(DurableTreeLockEntry(
                    DurableTreeLockCategory.ACTIVE_FOREIGN,
                    lock,
                    execution,
                ))
        return DurableTreeLockCatalog(tuple(entries), orphan_executions)


def _authorization_snapshot(auth: TreeAuthorization) -> dict:
    return {
        "authorization_id": auth.authorization_id,
        "tree_id": auth.tree_id,
        "manifest_digest": auth.manifest_digest,
        "workspace_id": str(auth.workspace_id),
        "reference_id": str(auth.reference_id),
        "analysis_id": str(auth.analysis_id),
        "direction": auth.direction.value,
        "root_relative_path": auth.root_relative_path.value,
        "source_root_id": str(auth.source_root_id),
        "destination_root_id": str(auth.destination_root_id),
        "source_root_path": auth.source_root_path,
        "destination_root_path": auth.destination_root_path,
        "master_capture_id": auth.master_capture_id,
        "reference_capture_id": auth.reference_capture_id,
        "rules_revision_id": auth.rules_revision_id,
        "authorized_element_paths": list(auth.authorized_element_paths),
        "authorized_file_operation_ids": [
            str(item) for item in auth.authorized_file_operation_ids
        ],
        "authorized_structural_directories": list(
            auth.authorized_structural_directories
        ),
        "authorized_empty_directories": list(
            auth.authorized_empty_directories
        ),
        "created_at": auth.created_at,
    }


def _json_digest(value: dict) -> str:
    payload = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)

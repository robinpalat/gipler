"""Store and service tests for the durable authority subsystem (B2)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    FILE,
    SHARED,
    SUBTREE,
    AuthorityLockManager,
    AuthorityService,
    AuthorityStore,
    ScopeRequest,
    resolve_target,
)
from gipler_engine.contracts.errors import Blocked, Conflict


def _ident(tmp_path: Path, name: str = "a.txt", kind: str = FILE):
    (tmp_path / "dir").mkdir(parents=True, exist_ok=True)
    path = tmp_path / "dir" / name
    if kind == FILE:
        path.write_text("x", encoding="utf-8")
    else:
        path.mkdir(exist_ok=True)
    return resolve_target(str(path), kind), str(path)


@pytest.fixture()
def service(tmp_path: Path):
    store = AuthorityStore(str(tmp_path / "authority.sqlite3"))
    locker = AuthorityLockManager(str(tmp_path / "locks"))
    svc = AuthorityService(
        store, locker, process_instance_id="proc-test", process_id=os.getpid()
    )
    yield svc
    store.close()


def _link(svc: AuthorityService, acq, execution_id: str = "exec-1"):
    svc.begin_build(acq)
    svc.record_created(acq, execution_id)
    svc.link(acq, execution_id)
    return execution_id


def test_schema_version(service: AuthorityService) -> None:
    assert service.store.schema_version == 1


def test_acquire_link_validate_release(service: AuthorityService, tmp_path: Path) -> None:
    ident, _ = _ident(tmp_path)
    acq = service.acquire([ScopeRequest(ident, EXCLUSIVE)], request_key="rk-1")
    execution_id = _link(service, acq)
    acq.mark_effect()
    acq.validate(acq.resource_ids[0], EXCLUSIVE)
    acquisition = service.store.get_acquisition(acq.acquisition_id)
    assert acquisition["state"] == "ACTIVE"
    assert acquisition["effects_started"] == 1
    acq.close()
    assert service.store.get_acquisition(acq.acquisition_id)["state"] == "RELEASED"
    # After a clean release the resource can be acquired again.
    again = service.acquire([ScopeRequest(ident, EXCLUSIVE)], request_key="rk-2")
    _link(service, again, "exec-2")
    again.close()


def test_shared_lease_cannot_authorize_write(service: AuthorityService, tmp_path: Path) -> None:
    ident, _ = _ident(tmp_path)
    acq = service.acquire([ScopeRequest(ident, SHARED)], request_key="rk-shared")
    _link(service, acq)
    with pytest.raises(Blocked):
        acq.validate(acq.resource_ids[0], EXCLUSIVE)
    acq.validate(acq.resource_ids[0], SHARED)
    acq.close()


def test_fencing_token_and_execution_mismatch(service: AuthorityService, tmp_path: Path) -> None:
    ident, _ = _ident(tmp_path)
    acq = service.acquire([ScopeRequest(ident, EXCLUSIVE)], request_key="rk-token")
    _link(service, acq, "exec-token")
    resource_id = acq.resource_ids[0]
    token = service.token_for(acq.acquisition_id, resource_id)
    with pytest.raises(Blocked):
        service.store.validate(
            acquisition_id=acq.acquisition_id, resource_id=resource_id,
            mode=EXCLUSIVE, fencing_token=token + 1, execution_id="exec-token",
        )
    with pytest.raises(Blocked):
        service.store.validate(
            acquisition_id=acq.acquisition_id, resource_id=resource_id,
            mode=EXCLUSIVE, fencing_token=token, execution_id="other-exec",
        )
    acq.close()


def test_request_key_idempotency(service: AuthorityService, tmp_path: Path) -> None:
    ident, _ = _ident(tmp_path)
    first = service.acquire([ScopeRequest(ident, EXCLUSIVE)], request_key="same")
    fingerprint = service.store.find_by_request_key("same")["request_fingerprint"]
    second = service.store.create_acquisition(
        owner_id=service.owner_id,
        request_key="same",
        request_fingerprint=fingerprint,
        scopes=[(
            service.store.get_resource(first.resource_ids[0]), EXCLUSIVE
        )],
    )
    assert second["acquisition_id"] == first.acquisition_id
    with pytest.raises(Conflict):
        service.store.create_acquisition(
            owner_id=service.owner_id, request_key="same",
            request_fingerprint="different",
            scopes=[(
                service.store.get_resource(first.resource_ids[0]), EXCLUSIVE
            )],
        )
    first.close()


def test_execution_id_is_one_to_one(service: AuthorityService, tmp_path: Path) -> None:
    ident_a, _ = _ident(tmp_path, "a.txt")
    ident_b, _ = _ident(tmp_path, "b.txt")
    first = service.acquire([ScopeRequest(ident_a, EXCLUSIVE)], request_key="rk-a")
    _link(service, first, "exec-shared")
    second = service.acquire([ScopeRequest(ident_b, EXCLUSIVE)], request_key="rk-b")
    service.begin_build(second)
    service.record_created(second, "exec-shared")
    with pytest.raises(Conflict):
        service.link(second, "exec-shared")
    second.abort()
    first.close()


def test_subtree_covers_descendant_conflict(service: AuthorityService, tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    file_path = root / "sub" / "a.txt"
    file_path.write_text("x", encoding="utf-8")
    root_id = resolve_target(str(root), SUBTREE)
    file_id = resolve_target(str(file_path), FILE)
    subtree = service.acquire([ScopeRequest(root_id, EXCLUSIVE)], request_key="rk-tree")
    _link(service, subtree)
    with pytest.raises(Conflict):
        service.acquire([ScopeRequest(file_id, EXCLUSIVE)], request_key="rk-file")
    # A sibling outside the subtree is independent.
    outside = resolve_target(str(_ident(tmp_path, "outside.txt")[1]), FILE)
    independent = service.acquire([ScopeRequest(outside, EXCLUSIVE)], request_key="rk-out")
    independent.close()
    subtree.close()


def test_absent_target_anchor_conflict(service: AuthorityService, tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()
    absent_path = str(tmp_path / "dir" / "new.txt")
    absent = resolve_target(absent_path, FILE)
    first = service.acquire([ScopeRequest(absent, EXCLUSIVE)], request_key="rk-abs-1")
    _link(service, first)
    with pytest.raises(Conflict):
        service.acquire([ScopeRequest(absent, EXCLUSIVE)], request_key="rk-abs-2")
    first.close()


def test_retire_requires_no_active_lease(service: AuthorityService, tmp_path: Path) -> None:
    ident, path = _ident(tmp_path)
    acq = service.acquire([ScopeRequest(ident, EXCLUSIVE)], request_key="rk-retire")
    _link(service, acq)
    with pytest.raises(Conflict):
        service.store.retire_resource(acq.resource_ids[0], "test")
    acq.close()
    service.store.retire_resource(acq.resource_ids[0], "test")
    resource = service.store.get_resource(acq.resource_ids[0])
    assert resource["retired_at"] is not None
    assert resource["object_id"] is None
    # A new resolution of the same path creates a new resource.
    new_ident = resolve_target(path, FILE)
    new_resource = service.store.resolve_resource(new_ident)
    assert new_resource["resource_id"] != acq.resource_ids[0]


def test_recovery_required_acquisition_cannot_be_relinked(
    service: AuthorityService, tmp_path: Path,
) -> None:
    ident, _path = _ident(tmp_path)
    acquisition = service.acquire(
        [ScopeRequest(ident, EXCLUSIVE)], request_key="relink"
    )
    service.begin_build(acquisition)
    service.record_created(acquisition, "exec-relink")
    acquisition.mark_recovery("uncertain")
    with pytest.raises(Blocked):
        service.link(acquisition, "exec-relink")
    assert service.store.get_acquisition(
        acquisition.acquisition_id
    )["state"] == "RECOVERY_REQUIRED"

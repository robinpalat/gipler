"""Phase I-0 skeleton tests: Identity package, port, wiring, boundaries."""
from __future__ import annotations

import inspect
from pathlib import Path

from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.ports.identity import (
    IdentityStore,
    IdentityStoreInfoDTO,
)
from gipler_engine.identity import IdentitySubsystem


def test_identity_package_exports_subsystem() -> None:
    assert IdentitySubsystem is not None
    sub = IdentitySubsystem()
    assert sub.active is True
    assert sub.has_store is False
    sub.close()
    assert sub.active is False


def test_identity_subsystem_has_no_store_or_services() -> None:
    sub = IdentitySubsystem()
    assert not hasattr(sub, "store")
    assert not hasattr(sub, "create_identity")
    assert not hasattr(sub, "service")
    assert not any(
        name.startswith(("create_", "confirm_", "propose_", "resolve_"))
        for name in dir(sub)
        if not name.startswith("_")
    )


def test_identity_subsystem_close_is_noop_without_io(tmp_path: Path) -> None:
    before = sorted(p.name for p in tmp_path.iterdir())
    sub = IdentitySubsystem()
    sub.close()
    sub.close()
    after = sorted(p.name for p in tmp_path.iterdir())
    assert before == after
    assert sub.active is False


def test_identity_store_port_declares_i1_operations() -> None:
    assert inspect.isclass(IdentityStore)
    assert getattr(IdentityStore, "_is_protocol", False) is True
    concrete = [
        name
        for name, member in inspect.getmembers(IdentityStore)
        if not name.startswith("_")
        and callable(member)
        and not inspect.isclass(member)
    ]
    # Phase I-1 adds the C-02/C-03 operations after the design decisions
    # were ratified (S9R).
    assert concrete == [
        "activate_namespace",
        "close",
        "get_identity",
        "store_info",
    ]


def test_identity_store_info_dto_is_minimal_immutable() -> None:
    info = IdentityStoreInfoDTO()
    assert info.store_instance_id == ""
    assert info.available is False
    try:
        info.available = True  # type: ignore[misc]
    except AttributeError:
        pass
    else:
        raise AssertionError("IdentityStoreInfoDTO must be frozen")


def test_build_engine_wires_identity_without_effects(tmp_path: Path) -> None:
    config = tmp_path / "config"
    evidence = tmp_path / "evidence.sqlite"
    container = build_engine(str(config), str(evidence))
    try:
        assert isinstance(container.identity, IdentitySubsystem)
        assert container.identity.active is True
        assert container.identity.has_store is False
        report = container.shutdown(timeout_seconds=5.0)
        assert report.clean is True
        assert container.identity.active is False
    finally:
        if container.state.name != "SHUTDOWN_COMPLETE":
            container.shutdown(timeout_seconds=5.0)


def test_build_engine_identity_is_optional_slot(tmp_path: Path) -> None:
    config = tmp_path / "config-slot"
    evidence = tmp_path / "evidence-slot.sqlite"
    container = build_engine(str(config), str(evidence))
    try:
        # Default wiring attaches the skeleton; field accepts None without
        # breaking lifecycle (sin identity path).
        container.identity = None
        report = container.shutdown(timeout_seconds=5.0)
        assert report.clean is True
    finally:
        if container.state.name != "SHUTDOWN_COMPLETE":
            container.shutdown(timeout_seconds=5.0)


def test_identity_sources_do_not_touch_disk() -> None:
    package_dir = Path(__file__).resolve().parents[1] / "gipler_engine" / "identity"
    sources = sorted(package_dir.rglob("*.py"))
    assert sources, "identity package must exist after I-0"
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for forbidden in (
            "sqlite3",
            "open(",
            "Path(",
            "os.remove",
            "subprocess",
            "PySide6",
            "gipler.",
        ):
            assert forbidden not in text, f"{path}: forbidden token {forbidden}"

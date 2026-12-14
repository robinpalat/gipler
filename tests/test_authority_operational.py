"""Operational configuration, persistence, diagnostics and interface signaling."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from gipler_engine.authority import (
    EXCLUSIVE,
    FILE,
    AuthorityLockManager,
    AuthorityService,
    AuthorityStore,
    ScopeRequest,
    resolve_target,
)
from gipler_engine.authority.config import (
    AUTHORITY_CONFIG_FILENAME,
    AUTHORITY_ENV_DATABASE,
    AuthorityConfigError,
    resolve_authority_config,
    write_authority_config,
)
from gipler_engine.authority.diagnostics import inspect_authority
from gipler_engine.contracts.errors import ConfigurationCorrupted


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _enabled_config(tmp_path: Path, database: str = "authority.sqlite3"):
    write_authority_config(
        str(tmp_path), enabled=True, database=database, environ={}
    )
    return resolve_authority_config(
        config_root=str(tmp_path), environ={}
    )


# -- configuration -----------------------------------------------------
def test_config_is_disabled_by_default(tmp_path: Path) -> None:
    config = resolve_authority_config(
        config_root=str(tmp_path), environ={}
    )
    assert config.enabled is False
    assert config.database_path == ""
    assert config.config_path == str(
        tmp_path / AUTHORITY_CONFIG_FILENAME
    )


def test_environment_and_config_must_agree(tmp_path: Path) -> None:
    _enabled_config(tmp_path)
    database = str(tmp_path / "authority.sqlite3")
    config = resolve_authority_config(
        config_root=str(tmp_path),
        environ={AUTHORITY_ENV_DATABASE: database},
    )
    assert config.enabled is True
    assert config.database_path == database
    assert config.lock_directory == str(tmp_path / "locks")
    with pytest.raises(AuthorityConfigError) as excinfo:
        resolve_authority_config(
            config_root=str(tmp_path),
            environ={
                AUTHORITY_ENV_DATABASE: str(tmp_path / "other.sqlite3")
            },
        )
    assert excinfo.value.code == "AUTHORITY_CONFIG_CONFLICT"


def test_disabled_config_with_environment_is_a_conflict(
    tmp_path: Path,
) -> None:
    write_authority_config(str(tmp_path), enabled=False, environ={})
    with pytest.raises(AuthorityConfigError) as excinfo:
        resolve_authority_config(
            config_root=str(tmp_path),
            environ={
                AUTHORITY_ENV_DATABASE: str(tmp_path / "authority.sqlite3")
            },
        )
    assert excinfo.value.code == "AUTHORITY_CONFIG_CONFLICT"


def test_relative_database_is_resolved_against_config_root(
    tmp_path: Path,
) -> None:
    write_authority_config(
        str(tmp_path), enabled=True, database="state/authority.sqlite3",
        environ={},
    )
    config = resolve_authority_config(
        config_root=str(tmp_path), environ={}
    )
    assert config.database_path == str(
        tmp_path / "state" / "authority.sqlite3"
    )
    assert config.lock_directory == str(tmp_path / "state" / "locks")


def test_invalid_configuration_fails_closed(tmp_path: Path) -> None:
    _write(tmp_path / AUTHORITY_CONFIG_FILENAME, "{not json")
    with pytest.raises(AuthorityConfigError) as excinfo:
        resolve_authority_config(config_root=str(tmp_path), environ={})
    assert excinfo.value.code == "AUTHORITY_CONFIG_INVALID"


def test_symbolic_link_database_is_rejected(tmp_path: Path) -> None:
    real = tmp_path / "real.sqlite3"
    real.write_text("", encoding="utf-8")
    link = tmp_path / "link.sqlite3"
    link.symlink_to(real)
    with pytest.raises(AuthorityConfigError) as excinfo:
        resolve_authority_config(
            config_root="",
            explicit_path=str(link),
            environ={},
        )
    assert excinfo.value.code == "AUTHORITY_CONFIG_INVALID"


def test_writer_preserves_database_when_disabling(tmp_path: Path) -> None:
    path = write_authority_config(
        str(tmp_path), enabled=True, database="authority.sqlite3",
        environ={},
    )
    database = tmp_path / "authority.sqlite3"
    AuthorityStore(str(database)).close()
    write_authority_config(str(tmp_path), enabled=False, environ={})
    assert Path(path).is_file()
    assert database.is_file()
    config = resolve_authority_config(
        config_root=str(tmp_path), environ={}
    )
    assert config.enabled is False


# -- persistence and integrity ----------------------------------------
def test_store_initializes_and_reopens(tmp_path: Path) -> None:
    path = str(tmp_path / "authority.sqlite3")
    first = AuthorityStore(path)
    assert first.schema_version == 1
    assert first.integrity_state == "ok"
    first.close()
    second = AuthorityStore(path)
    assert second.schema_version == 1
    assert second.verify_integrity() is True
    second.close()


def test_store_rejects_corrupt_database(tmp_path: Path) -> None:
    path = tmp_path / "authority.sqlite3"
    path.write_bytes(b"this is not a sqlite database")
    with pytest.raises(ConfigurationCorrupted):
        AuthorityStore(str(path))


def test_store_rejects_future_schema(tmp_path: Path) -> None:
    path = tmp_path / "authority.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE authority_meta (meta_id INTEGER PRIMARY KEY, "
            "schema_version INTEGER NOT NULL, namespace_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO authority_meta VALUES (1, 99, 'local', 'x', 'x')"
        )
        connection.commit()
    with pytest.raises(ConfigurationCorrupted) as excinfo:
        AuthorityStore(str(path))
    assert "schema version" in str(excinfo.value)


def test_store_rejects_incomplete_schema_without_repair(
    tmp_path: Path,
) -> None:
    path = tmp_path / "authority.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE authority_meta (meta_id INTEGER PRIMARY KEY, "
            "schema_version INTEGER NOT NULL, namespace_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO authority_meta VALUES (1, 1, 'local', 'x', 'x')"
        )
        connection.commit()
    with pytest.raises(ConfigurationCorrupted) as excinfo:
        AuthorityStore(str(path))
    assert "incomplete" in str(excinfo.value)
    with sqlite3.connect(path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert tables == {"authority_meta"}


def test_store_rejects_foreign_database_without_metadata(
    tmp_path: Path,
) -> None:
    path = tmp_path / "authority.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE acquisition (id TEXT)")
        connection.commit()
    with pytest.raises(ConfigurationCorrupted):
        AuthorityStore(str(path))


# -- diagnostics -------------------------------------------------------
def test_diagnostics_reports_disabled(tmp_path: Path) -> None:
    config = resolve_authority_config(
        config_root=str(tmp_path), environ={}
    )
    status = inspect_authority(config)
    assert status.enabled is False
    assert status.integrity == "disabled"
    assert status.blocking is False


def test_diagnostics_reports_uninitialized(tmp_path: Path) -> None:
    config = _enabled_config(tmp_path)
    status = inspect_authority(config)
    assert status.enabled is True
    assert status.integrity == "missing"
    assert status.blocking is False
    assert not Path(config.database_path).exists()


def test_diagnostics_reports_pending_recovery(tmp_path: Path) -> None:
    config = _enabled_config(tmp_path)
    store = AuthorityStore(config.database_path)
    service = AuthorityService(
        store,
        AuthorityLockManager(config.lock_directory),
        process_instance_id="diagnostics-owner",
    )
    target = tmp_path / "work" / "a.txt"
    _write(target, "x")
    acquisition = service.acquire(
        [ScopeRequest(resolve_target(str(target), FILE), EXCLUSIVE)],
        request_key="diagnostics-acquisition",
    )
    service.begin_build(acquisition)
    service.record_created(acquisition, "execution-diagnostics")
    service.link(acquisition, "execution-diagnostics")
    acquisition.mark_recovery("simulated uncertainty")
    try:
        status = inspect_authority(config, store=store)
        assert status.healthy is True
        assert status.acquisition_counts.get("RECOVERY_REQUIRED") == 1
        assert status.pending
        pending = status.pending[0]
        assert pending.state == "RECOVERY_REQUIRED"
        assert pending.recovery_reason == "simulated uncertainty"
        assert pending.owner_alive is True
        assert pending.leases[0].path == os.path.realpath(target)
        assert pending.leases[0].mode == "EXCLUSIVE"
    finally:
        store.close()
    # The read-only inspector sees the same durable state after close.
    read_only = inspect_authority(config)
    assert read_only.integrity == "ok"
    assert read_only.pending[0].state == "RECOVERY_REQUIRED"


def test_diagnostics_reports_corrupt_without_raising(tmp_path: Path) -> None:
    config = _enabled_config(tmp_path)
    Path(config.database_path).write_bytes(b"not sqlite")
    status = inspect_authority(config)
    assert status.integrity == "corrupted"
    assert status.blocking is True
    assert status.error


def test_diagnostics_reports_incompatible(tmp_path: Path) -> None:
    config = _enabled_config(tmp_path)
    with sqlite3.connect(config.database_path) as connection:
        connection.execute(
            "CREATE TABLE authority_meta (meta_id INTEGER PRIMARY KEY, "
            "schema_version INTEGER NOT NULL, namespace_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO authority_meta VALUES (1, 99, 'local', 'x', 'x')"
        )
        connection.commit()
    status = inspect_authority(config)
    assert status.integrity == "incompatible"
    assert status.schema_version == 99
    assert status.blocking is True


# -- legacy interface signaling ---------------------------------------
def test_legacy_guard_detects_persisted_activation(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler.copy_engine import (
        execute_operations,
        legacy_authority_block_reason,
        legacy_copy_blocked_by_authority,
    )

    monkeypatch.delenv(AUTHORITY_ENV_DATABASE, raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    assert legacy_authority_block_reason() == ""
    assert legacy_copy_blocked_by_authority() is False
    write_authority_config(
        str(tmp_path), enabled=True, database="authority.sqlite3",
        environ={},
    )
    assert legacy_copy_blocked_by_authority() is True
    assert "active" in legacy_authority_block_reason()
    results = execute_operations(
        [SimpleNamespace(status="copiable", path="a.txt", blockers=[])],
        authorized=True,
    )
    assert results[0]["status"] == "bloqueada"
    assert "authority" in results[0]["detail"]


def test_legacy_guard_blocks_invalid_configuration(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler.copy_engine import legacy_authority_block_reason

    monkeypatch.delenv(AUTHORITY_ENV_DATABASE, raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    _write(tmp_path / AUTHORITY_CONFIG_FILENAME, "{bad")
    reason = legacy_authority_block_reason()
    assert "invalid" in reason


# -- CLI ---------------------------------------------------------------
def _run_cli(args):
    import gipler.cli as cli

    output = io.StringIO()
    errors = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        code = cli.main(args)
    return code, output.getvalue(), errors.getvalue()


def test_cli_status_disabled(tmp_path: Path) -> None:
    code, output, _errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-status",
    ])
    assert code == 0
    assert "desactivada" in output.lower()


def test_cli_enable_status_and_disable(tmp_path: Path) -> None:
    code, output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-enable", "--database", "authority.sqlite3",
    ])
    assert code == 0, errors
    assert "activa" in output.lower()
    assert (tmp_path / AUTHORITY_CONFIG_FILENAME).is_file()
    assert not (tmp_path / "authority.sqlite3").exists()
    code, output, _errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-status",
    ])
    assert code == 0
    assert "aún no se ha inicializado" in output.lower() or (
        "no inicializada" in output.lower()
    )
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-disable",
    ])
    assert code == 0, errors
    code, output, _errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-status",
    ])
    assert code == 0
    assert "desactivada" in output.lower()


def test_cli_reports_contradictory_configuration(
    tmp_path: Path, monkeypatch,
) -> None:
    _enabled_config(tmp_path)
    monkeypatch.setenv(
        AUTHORITY_ENV_DATABASE, str(tmp_path / "other.sqlite3")
    )
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-status",
    ])
    assert code == 4
    assert "inválida" in errors.lower()


def test_cli_json_status_is_machine_readable(tmp_path: Path) -> None:
    _enabled_config(tmp_path)
    code, output, _errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-status", "--json",
    ])
    assert code == 0
    payload = json.loads(output)
    assert payload["enabled"] is True
    assert payload["integrity"] == "missing"
    assert payload["database_path"].endswith("authority.sqlite3")



# -- engine composition ------------------------------------------------
def test_build_engine_uses_persisted_configuration(tmp_path: Path) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    container = build_engine(
        str(config_root), str(tmp_path / "evidence.sqlite")
    )
    try:
        assert container.authority is not None
        assert container.authority_config.enabled is True
        assert container.authority_config.database_path == str(
            config_root / "authority.sqlite3"
        )
        assert Path(container.authority_config.database_path).is_file()
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_build_engine_rejects_contradictory_environment(
    tmp_path: Path, monkeypatch,
) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    monkeypatch.setenv(
        AUTHORITY_ENV_DATABASE, str(tmp_path / "other.sqlite3")
    )
    with pytest.raises(AuthorityConfigError):
        build_engine(
            str(config_root), str(tmp_path / "evidence.sqlite")
        )


def test_build_engine_fails_closed_on_corrupt_database(
    tmp_path: Path,
) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    config = _enabled_config(config_root)
    Path(config.database_path).write_bytes(b"not sqlite")
    with pytest.raises(ConfigurationCorrupted):
        build_engine(
            str(config_root), str(tmp_path / "evidence.sqlite")
        )


def test_two_engines_share_persisted_authority(tmp_path: Path) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    first = build_engine(
        str(config_root), str(tmp_path / "evidence-1.sqlite")
    )
    second = build_engine(
        str(config_root), str(tmp_path / "evidence-2.sqlite")
    )
    try:
        assert first.authority is not None
        assert second.authority is not None
        assert first.authority.store.database_path == (
            second.authority.store.database_path
        )
        assert first.authority.lock_manager.lock_directory == (
            second.authority.lock_manager.lock_directory
        )
    finally:
        first.shutdown(timeout_seconds=1.0)
        second.shutdown(timeout_seconds=1.0)


def test_new_authority_files_are_private(tmp_path: Path) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    container = build_engine(
        str(config_root), str(tmp_path / "evidence.sqlite")
    )
    try:
        for path in (
            config_root / AUTHORITY_CONFIG_FILENAME,
            Path(container.authority_config.database_path),
            Path(container.authority_config.lock_directory),
        ):
            mode = stat.S_IMODE(os.stat(path).st_mode)
            assert mode & 0o077 == 0, f"{path} has mode {oct(mode)}"
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_corrupt_database_is_never_replaced(tmp_path: Path) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    config = _enabled_config(config_root)
    database = Path(config.database_path)
    original = b"damaged authority bytes"
    database.write_bytes(original)
    with pytest.raises(ConfigurationCorrupted):
        build_engine(
            str(config_root), str(tmp_path / "evidence.sqlite")
        )
    assert database.read_bytes() == original


def test_cli_disable_refuses_while_authority_is_in_use(
    tmp_path: Path,
) -> None:
    config = _enabled_config(tmp_path)
    store = AuthorityStore(config.database_path)
    service = AuthorityService(
        store,
        AuthorityLockManager(config.lock_directory),
        process_instance_id="disable-guard-owner",
    )
    target = tmp_path / "work" / "a.txt"
    _write(target, "x")
    acquisition = service.acquire(
        [ScopeRequest(resolve_target(str(target), FILE), EXCLUSIVE)],
        request_key="disable-guard",
    )
    service.begin_build(acquisition)
    service.record_created(acquisition, "disable-guard-execution")
    service.link(acquisition, "disable-guard-execution")
    try:
        code, _output, errors = _run_cli([
            "--lang", "es", "--engine-config", str(tmp_path),
            "authority-disable",
        ])
        assert code == 4
        assert "pendientes" in errors.lower() or (
            "instancias" in errors.lower()
        )
        assert resolve_authority_config(
            config_root=str(tmp_path), environ={}
        ).enabled is True
    finally:
        acquisition.close()
        store.close()


def test_cli_enable_refuses_invalid_database_without_writing(
    tmp_path: Path,
) -> None:
    database = tmp_path / "corrupt.sqlite3"
    original = b"not sqlite"
    database.write_bytes(original)
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-enable", "--database", "corrupt.sqlite3",
    ])
    assert code == 4
    assert "no es válida" in errors.lower() or "verificar" in errors.lower()
    assert not (tmp_path / AUTHORITY_CONFIG_FILENAME).exists()
    assert database.read_bytes() == original


def test_two_engine_instances_share_exclusion(tmp_path: Path) -> None:
    from gipler_engine.composition.container import build_engine
    from gipler_engine.contracts.errors import Conflict

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    first = build_engine(
        str(config_root), str(tmp_path / "evidence-1.sqlite")
    )
    second = build_engine(
        str(config_root), str(tmp_path / "evidence-2.sqlite")
    )
    try:
        target = tmp_path / "work" / "a.txt"
        _write(target, "x")
        identity = resolve_target(str(target), FILE)
        acquisition = first.authority.acquire(
            [ScopeRequest(identity, EXCLUSIVE)],
            request_key="instance-one",
        )
        first.authority.begin_build(acquisition)
        first.authority.record_created(acquisition, "instance-one-exec")
        first.authority.link(acquisition, "instance-one-exec")
        try:
            with pytest.raises(Conflict):
                second.authority.acquire(
                    [ScopeRequest(identity, EXCLUSIVE)],
                    request_key="instance-two",
                )
        finally:
            acquisition.abort()
    finally:
        first.shutdown(timeout_seconds=1.0)
        second.shutdown(timeout_seconds=1.0)


def test_store_rejects_symbolic_link_database(tmp_path: Path) -> None:
    real = tmp_path / "real.sqlite3"
    real.write_text("", encoding="utf-8")
    link = tmp_path / "link.sqlite3"
    link.symlink_to(real)
    with pytest.raises(ConfigurationCorrupted):
        AuthorityStore(str(link))


def test_tui_notice_reflects_persisted_authority(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler.tui import _authority_notice_text

    monkeypatch.delenv(AUTHORITY_ENV_DATABASE, raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    assert _authority_notice_text() == ""
    write_authority_config(
        str(tmp_path), enabled=True, database="authority.sqlite3",
        environ={},
    )
    assert "Coordinación duradera activa" in _authority_notice_text()


def test_cli_status_reports_corruption_with_nonzero_exit(
    tmp_path: Path,
) -> None:
    config = _enabled_config(tmp_path)
    Path(config.database_path).write_bytes(b"not sqlite")
    code, output, _errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-status",
    ])
    assert code == 4
    assert "dañada" in output.lower() or "corrupt" in output.lower()


def test_store_rejects_older_schema_without_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "authority.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE authority_meta (meta_id INTEGER PRIMARY KEY, "
            "schema_version INTEGER NOT NULL, namespace_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO authority_meta VALUES (1, 0, 'local', 'x', 'x')"
        )
        connection.commit()
    with pytest.raises(ConfigurationCorrupted) as excinfo:
        AuthorityStore(str(path))
    assert "no automatic migration" in str(excinfo.value)


def test_gui_container_builder_uses_persisted_configuration(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler.gui.main_window import _build_engine_container
    from .helpers import make_profile

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(config_root),
    )
    profile, _work, _roots = make_profile(
        str(tmp_path),
        sources=[{"name": "Ref", "files": {}}],
    )
    container = _build_engine_container(profile)
    try:
        assert container is not None
        assert container.authority is not None
        assert container.authority_config.enabled is True
        assert container.authority_config.database_path == str(
            config_root / "authority.sqlite3"
        )
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=2.0)


def test_cli_disable_preserves_custom_database_for_reenable(
    tmp_path: Path,
) -> None:
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-enable", "--database", "state/custom.sqlite3",
    ])
    assert code == 0, errors
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-disable",
    ])
    assert code == 0, errors
    document = json.loads(
        (tmp_path / AUTHORITY_CONFIG_FILENAME).read_text(encoding="utf-8")
    )
    assert document["enabled"] is False
    assert document["database"].endswith(
        os.path.join("state", "custom.sqlite3")
    )
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-enable",
    ])
    assert code == 0, errors
    config = resolve_authority_config(
        config_root=str(tmp_path), environ={}
    )
    assert config.database_path == str(
        tmp_path / "state" / "custom.sqlite3"
    )


def test_cli_disable_refuses_invalid_configuration(
    tmp_path: Path,
) -> None:
    _write(tmp_path / AUTHORITY_CONFIG_FILENAME, "{bad")
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(tmp_path),
        "authority-disable",
    ])
    assert code == 4
    assert "inválida" in errors.lower()
    assert (tmp_path / AUTHORITY_CONFIG_FILENAME).read_text() == "{bad"


# -- runtime presence signal -------------------------------------------
def test_build_engine_writes_and_removes_runtime_marker(
    tmp_path: Path,
) -> None:
    import gipler_engine.authority.runtime as runtime

    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    container = build_engine(
        str(config_root), str(tmp_path / "evidence.sqlite")
    )
    directory = Path(runtime.runtime_directory(str(config_root)))
    try:
        assert container.authority_runtime is not None
        assert directory.is_dir()
        assert list(directory.glob("*.json"))
        assert runtime.runtime_authority_in_use(str(config_root)) is True
    finally:
        container.shutdown(timeout_seconds=1.0)
    assert not list(directory.glob("*.json"))
    assert runtime.runtime_authority_in_use(str(config_root)) is False


def test_runtime_marker_is_adopted_when_config_is_absent(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler_engine.authority.runtime import (
        register_runtime_instance,
    )

    monkeypatch.delenv(AUTHORITY_ENV_DATABASE, raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    database = tmp_path / "authority.sqlite3"
    AuthorityStore(str(database)).close()
    (tmp_path / "locks").mkdir()
    registration = register_runtime_instance(
        str(tmp_path),
        database_path=str(database),
        lock_directory=str(tmp_path / "locks"),
        instance_id="manual-runtime",
    )
    try:
        from gipler.copy_engine import legacy_authority_block_reason

        assert "authority is active" in legacy_authority_block_reason()
        config = resolve_authority_config(
            config_root=str(tmp_path), environ={}
        )
        assert config.enabled is True
        assert config.source == "runtime"
        assert config.database_path == str(database)
        status = inspect_authority(config)
        assert status.enabled is True
        assert any(
            instance.instance_id == "manual-runtime"
            for instance in status.runtime_instances
        )
    finally:
        registration.close()


def test_disabled_config_with_live_runtime_is_a_conflict(
    tmp_path: Path,
) -> None:
    write_authority_config(str(tmp_path), enabled=False, environ={})
    database = tmp_path / "authority.sqlite3"
    AuthorityStore(str(database)).close()
    (tmp_path / "locks").mkdir()
    from gipler_engine.authority.runtime import register_runtime_instance

    registration = register_runtime_instance(
        str(tmp_path),
        database_path=str(database),
        lock_directory=str(tmp_path / "locks"),
        instance_id="conflicting-runtime",
    )
    try:
        with pytest.raises(AuthorityConfigError) as excinfo:
            resolve_authority_config(
                config_root=str(tmp_path), environ={}
            )
        assert excinfo.value.code == "AUTHORITY_CONFIG_CONFLICT"
    finally:
        registration.close()


def test_dead_runtime_marker_is_ignored(tmp_path: Path) -> None:
    import json
    import socket
    import subprocess
    import sys

    from gipler_engine.authority.runtime import (
        active_runtime_instances,
        runtime_authority_in_use,
        runtime_directory,
    )

    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    directory = Path(runtime_directory(str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    marker = directory / "dead.json"
    marker.write_text(json.dumps({
        "schema": 1,
        "instance_id": "dead",
        "process_id": process.pid,
        "host": socket.gethostname(),
        "database": str(tmp_path / "authority.sqlite3"),
        "lock_directory": str(tmp_path / "locks"),
        "created_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")
    instances = active_runtime_instances(str(tmp_path))
    assert instances[0].alive is False
    assert runtime_authority_in_use(str(tmp_path)) is False


def test_invalid_runtime_marker_fails_closed(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler_engine.authority.runtime import runtime_directory

    monkeypatch.delenv(AUTHORITY_ENV_DATABASE, raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    directory = Path(runtime_directory(str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "broken.json").write_text("{bad", encoding="utf-8")
    from gipler.copy_engine import legacy_authority_block_reason

    assert "invalid" in legacy_authority_block_reason()
    with pytest.raises(AuthorityConfigError) as excinfo:
        resolve_authority_config(
            config_root=str(tmp_path), environ={}
        )
    assert excinfo.value.code == "AUTHORITY_RUNTIME_INVALID"


def test_cli_disable_refuses_active_runtime_marker(
    tmp_path: Path,
) -> None:
    from gipler_engine.authority.runtime import register_runtime_instance

    database = tmp_path / "authority.sqlite3"
    AuthorityStore(str(database)).close()
    (tmp_path / "locks").mkdir()
    registration = register_runtime_instance(
        str(tmp_path),
        database_path=str(database),
        lock_directory=str(tmp_path / "locks"),
        instance_id="cli-runtime",
    )
    try:
        code, _output, errors = _run_cli([
            "--lang", "es", "--engine-config", str(tmp_path),
            "authority-disable",
        ])
        assert code == 4
        assert "otra instancia" in errors.lower()
    finally:
        registration.close()


def _hold_authority_process(config_root, evidence, ready, stop) -> None:
    from gipler_engine.composition.container import build_engine

    container = build_engine(str(config_root), str(evidence))
    ready.set()
    stop.wait(30)
    container.shutdown(timeout_seconds=2.0)


def test_runtime_signal_crosses_processes(tmp_path: Path) -> None:
    import multiprocessing as mp

    from gipler_engine.authority.runtime import runtime_authority_in_use

    config_root = tmp_path / "engine-config"
    _enabled_config(config_root)
    methods = mp.get_all_start_methods()
    context = mp.get_context("fork" if "fork" in methods else "spawn")
    ready = context.Event()
    stop = context.Event()
    process = context.Process(target=_hold_authority_process, args=(
        str(config_root), str(tmp_path / "evidence-child.sqlite"), ready, stop,
    ))
    process.start()
    try:
        assert ready.wait(30)
        assert runtime_authority_in_use(str(config_root)) is True
    finally:
        stop.set()
        process.join(30)
    assert runtime_authority_in_use(str(config_root)) is False


def test_build_engine_joins_active_programmatic_authority(
    tmp_path: Path,
) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    config_root.mkdir()
    database = config_root / "authority.sqlite3"
    first = build_engine(
        str(config_root),
        str(tmp_path / "evidence-first.sqlite"),
        authority_path=str(database),
    )
    second = None
    try:
        second = build_engine(
            str(config_root),
            str(tmp_path / "evidence-second.sqlite"),
        )
        assert second.authority is not None
        assert second.authority_config.source == "runtime"
        assert second.authority_config.database_path == str(database)
        assert second.authority.store.database_path == first.authority.store.database_path
    finally:
        if second is not None:
            second.shutdown(timeout_seconds=1.0)
        first.shutdown(timeout_seconds=1.0)


def test_runtime_marker_with_reused_pid_is_dead(tmp_path: Path) -> None:
    import json

    from gipler_engine.authority.runtime import (
        active_runtime_instances,
        register_runtime_instance,
    )

    registration = register_runtime_instance(
        str(tmp_path),
        database_path=str(tmp_path / "authority.sqlite3"),
        lock_directory=str(tmp_path / "locks"),
        instance_id="reused",
    )
    try:
        path = Path(registration.marker_path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["process_id"] = os.getpid()
        payload["process_start_ref"] = "0"
        path.write_text(json.dumps(payload), encoding="utf-8")
        instances = active_runtime_instances(str(tmp_path))
        assert instances[0].alive is False
    finally:
        registration.close()


def test_runtime_marker_without_database_fails_closed(
    tmp_path: Path,
) -> None:
    import json
    import socket

    from gipler_engine.authority.runtime import runtime_directory

    directory = Path(runtime_directory(str(tmp_path)))
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "incomplete.json").write_text(json.dumps({
        "schema": 1,
        "instance_id": "incomplete",
        "process_id": os.getpid(),
        "host": socket.gethostname(),
        "database": "",
        "lock_directory": "",
        "created_at": "2026-01-01T00:00:00Z",
    }), encoding="utf-8")
    with pytest.raises(AuthorityConfigError) as excinfo:
        resolve_authority_config(config_root=str(tmp_path), environ={})
    assert excinfo.value.code == "AUTHORITY_CONFIG_INVALID"


def test_cli_disable_after_clean_engine_shutdown(tmp_path: Path) -> None:
    from gipler_engine.composition.container import build_engine

    config_root = tmp_path / "engine-config"
    config = _enabled_config(config_root)
    container = build_engine(
        str(config_root), str(tmp_path / "evidence.sqlite")
    )
    database = Path(container.authority_config.database_path)
    container.shutdown(timeout_seconds=1.0)
    assert database.is_file()
    code, _output, errors = _run_cli([
        "--lang", "es", "--engine-config", str(config_root),
        "authority-disable",
    ])
    assert code == 0, errors
    assert resolve_authority_config(
        config_root=str(config_root), environ={}
    ).enabled is False
    assert database.is_file()

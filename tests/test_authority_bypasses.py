"""Bypass-closure tests for legacy/TUI/Git/recovery routes (B2)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from gipler_engine.contracts.commands import ExecuteRecoveryAction
from gipler_engine.contracts.errors import Blocked
from gipler_engine.contracts.results import RecoveryExecutionState


def test_legacy_copy_blocked_when_authority_active(monkeypatch, tmp_path: Path) -> None:
    import gipler.copy_engine as copy_engine

    monkeypatch.setenv("GIPLER_AUTHORITY_DB", str(tmp_path / "authority.sqlite3"))

    def _must_not_execute(_op):
        raise AssertionError("legacy copy executed while authority is active")

    monkeypatch.setattr(copy_engine, "_execute_one", _must_not_execute)
    op = SimpleNamespace(status="copiable", path="new.txt", blockers=[])
    results = copy_engine.execute_operations([op], authorized=True)
    assert results[0]["status"] == "bloqueada"
    assert "authority" in results[0]["detail"]


def test_legacy_copy_runs_when_authority_inactive(
    monkeypatch, tmp_path: Path,
) -> None:
    import gipler.copy_engine as copy_engine
    import gipler.profile

    monkeypatch.delenv("GIPLER_AUTHORITY_DB", raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    assert copy_engine.legacy_copy_blocked_by_authority() is False
    monkeypatch.setattr(
        copy_engine, "_execute_one", lambda op: {"path": op.path, "status": "ok"}
    )
    op = SimpleNamespace(status="copiable", path="a.txt", blockers=[])
    results = copy_engine.execute_operations([op], authorized=True)
    assert results[0] == {"path": "a.txt", "status": "ok"}


def test_recovery_executor_still_validates_with_authority() -> None:
    from gipler_engine.application.operations.recovery_execution import (
        RecoveryActionExecutor,
    )

    executor = RecoveryActionExecutor(
        None, None, None, None, authority=object()
    )
    result = executor.execute(ExecuteRecoveryAction(
        plan=None, action_id="a", confirmation="a"
    ))
    assert result.state is RecoveryExecutionState.BLOCKED
    assert "plan" in result.message


def test_facade_recovery_delegates_with_authority() -> None:
    from gipler_engine.application.facade import EngineFacadeService

    facade = EngineFacadeService()
    facade.authority = object()
    seen: list[ExecuteRecoveryAction] = []

    def _execute(command):
        seen.append(command)
        return "delegated"

    facade.recovery_executor = SimpleNamespace(execute=_execute)
    command = ExecuteRecoveryAction(
        plan=None, action_id="a", confirmation="a"
    )
    assert facade.execute_recovery_action(command) == "delegated"
    assert seen == [command]


def test_gui_git_discard_routes_through_authority(
    tmp_path: Path, monkeypatch
) -> None:
    from PySide6.QtWidgets import QMessageBox

    from .helpers import make_profile_window

    monkeypatch.setattr(
        QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Ok
    )
    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
    )
    try:
        calls: list[dict] = []

        def _discard(path, effect, **kwargs):
            calls.append({"path": path, "effect": effect, **kwargs})
            return "ok"

        window.engine_facade = SimpleNamespace(
            authority=object(), discard_git_file=_discard
        )
        window._git_target = lambda row, side: (str(tmp_path), "file.txt")
        window._git_file_status = lambda root, relative: SimpleNamespace(
            conflict=False, untracked=False, ignored=False,
            staged=True, unstaged=False, status_label="M",
        )
        window.reanalyze = lambda: None
        window._discard_row(SimpleNamespace(), "home")
        assert len(calls) == 1
        assert calls[0]["path"] == str(tmp_path / "file.txt")
        assert callable(calls[0]["effect"])
        assert "Cambios descartados" in window.status.currentMessage()
    finally:
        patcher.stop()
        window.close()


def test_gui_direct_delete_stays_blocked_in_engine_mode(
    tmp_path: Path, monkeypatch,
) -> None:
    from .helpers import make_profile_window

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
    )
    try:
        window.engine_facade = SimpleNamespace(
            authority=object(), start_analysis=lambda *a, **k: None
        )

        def _must_not_resolve(_row, _side):
            raise AssertionError("direct delete reached in engine mode")

        window._delete_target = _must_not_resolve
        window._delete_row(SimpleNamespace(), "home")
        assert "modo motor" in window.status.currentMessage()
    finally:
        patcher.stop()
        window.close()


def test_gui_legacy_effects_blocked_by_persisted_authority(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from gipler_engine.authority.config import write_authority_config

    from .helpers import make_profile_window

    monkeypatch.delenv("GIPLER_AUTHORITY_DB", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    write_authority_config(
        str(tmp_path), enabled=True, database="authority.sqlite3",
        environ={},
    )
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
    )
    try:
        def _must_not_resolve(*_args, **_kwargs):
            raise AssertionError(
                "legacy physical effect reached while Authority is enabled"
            )

        window._delete_target = _must_not_resolve
        window._delete_row(SimpleNamespace(), "home")
        message = window.status.currentMessage().lower()
        assert "coordinación duradera" in message

        window._git_target = _must_not_resolve
        window._discard_row(SimpleNamespace(), "home")
        message = window.status.currentMessage().lower()
        assert "coordinación duradera" in message or "motor" in message
    finally:
        patcher.stop()
        window.close()

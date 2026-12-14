"""GUI diagnostics dialog for durable Authority (offscreen runtime check)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication([])

from gipler.gui.authority_dialog import AuthorityDiagnosticsDialog
from gipler_engine.authority.diagnostics import (
    AuthorityStatus,
    PendingAcquisition,
    PendingLease,
)


def test_dialog_explains_disabled(tmp_path: Path) -> None:
    disabled = AuthorityStatus(
        enabled=False, config_path=str(tmp_path / "authority.json")
    )
    dialog = AuthorityDiagnosticsDialog(lambda: disabled)
    try:
        assert "Desactivada" in dialog._headline.text()
        assert str(tmp_path / "authority.json") in (
            dialog._details_view.toPlainText()
        )
    finally:
        dialog.close()


def test_dialog_explains_pending_recovery(tmp_path: Path) -> None:
    pending = AuthorityStatus(
        enabled=True,
        source="config",
        database_path=str(tmp_path / "authority.sqlite3"),
        lock_directory=str(tmp_path / "locks"),
        schema_version=1,
        integrity="ok",
        pending=(
            PendingAcquisition(
                acquisition_id="acquisition-1",
                state="RECOVERY_REQUIRED",
                creation_state="LINKED",
                execution_id="execution-1",
                request_key="request-1",
                created_at="2026-01-01T00:00:00Z",
                effects_started=True,
                recovery_reason="resultado incierto",
                owner_id="owner-1",
                owner_process_id=os.getpid(),
                owner_host="",
                owner_alive=True,
                leases=(
                    PendingLease(
                        resource_id="resource-1",
                        path=str(tmp_path / "ref" / "a.txt"),
                        kind="FILE",
                        mode="EXCLUSIVE",
                        state="RECOVERY_REQUIRED",
                        fencing_token=1,
                    ),
                ),
            ),
        ),
    )
    dialog = AuthorityDiagnosticsDialog(lambda: pending)
    try:
        assert "pendiente" in dialog._headline.text().lower()
        details = dialog._details_view.toPlainText()
        assert "resultado incierto" in details
        assert str(tmp_path / "ref" / "a.txt") in details
    finally:
        dialog.close()


def test_dialog_reports_query_failure(tmp_path: Path) -> None:
    def failing():
        raise RuntimeError("database unavailable")

    dialog = AuthorityDiagnosticsDialog(failing)
    try:
        assert "No se pudo consultar" in dialog._headline.text()
        assert "database unavailable" in dialog._details_view.toPlainText()
    finally:
        dialog.close()


def test_gui_startup_is_fail_closed_when_authority_enabled(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    import gipler.gui.main_window as module
    import gipler_engine.authority.config as config_module

    failures: list[str] = []
    monkeypatch.setattr(
        config_module,
        "resolve_authority_config",
        lambda **kwargs: SimpleNamespace(enabled=True),
    )
    monkeypatch.setattr(module, "create_application", lambda: SimpleNamespace(
        exec=lambda: 0
    ))
    monkeypatch.setattr(
        module, "_startup_workspace", lambda: SimpleNamespace(id="profile")
    )
    monkeypatch.setattr(
        module, "_build_engine_container",
        lambda profile: (_ for _ in ()).throw(RuntimeError("corrupt database")),
    )
    monkeypatch.setattr(
        module, "_show_authority_startup_failure",
        lambda detail: failures.append(detail),
    )

    def _must_not_open(*args, **kwargs):
        raise AssertionError("legacy window opened while authority is enabled")

    monkeypatch.setattr(module, "GiplerWindow", _must_not_open)
    assert module.main() == 1
    assert failures and "corrupt database" in failures[0]


def test_gui_startup_keeps_legacy_fallback_when_authority_disabled(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    import gipler.gui.main_window as module
    import gipler_engine.authority.config as config_module

    monkeypatch.setattr(
        config_module,
        "resolve_authority_config",
        lambda **kwargs: SimpleNamespace(enabled=False),
    )
    monkeypatch.setattr(module, "create_application", lambda: SimpleNamespace(
        exec=lambda: 0
    ))
    monkeypatch.setattr(
        module, "_startup_workspace", lambda: SimpleNamespace(id="profile")
    )
    monkeypatch.setattr(
        module, "_build_engine_container",
        lambda profile: (_ for _ in ()).throw(RuntimeError("engine down")),
    )
    captured: dict = {}

    class FakeWindow:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def show(self):
            captured["shown"] = True

    monkeypatch.setattr(module, "GiplerWindow", FakeWindow)
    assert module.main() == 0
    assert captured["engine_container"] is None
    assert "engine down" in captured["engine_startup_error"]
    assert captured.get("shown") is True


def test_settings_menu_exposes_coordination_diagnostics(
    tmp_path: Path, monkeypatch,
) -> None:
    import gipler.profile
    from .helpers import make_profile_window

    monkeypatch.delenv("GIPLER_AUTHORITY_DB", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(
        gipler.profile, "engine_config_root",
        lambda override=None: str(tmp_path),
    )
    window, patcher = make_profile_window(
        str(tmp_path),
        [],
        sources=[{"id": "principal", "name": "Principal", "files": {}}],
    )
    try:
        menu = window._settings_menu()
        labels = [action.text() for action in menu.actions()]
        assert any("Coordinación duradera" in label for label in labels)

        opened: list = []

        class FakeDialog:
            def __init__(self, provider, parent=None):
                opened.append(provider())

            def exec(self):
                return 0

        monkeypatch.setattr(
            "gipler.gui.authority_dialog.AuthorityDiagnosticsDialog",
            FakeDialog,
        )
        window._show_authority_diagnostics()
        assert opened
        assert opened[0].enabled is False
    finally:
        patcher.stop()
        window.close()

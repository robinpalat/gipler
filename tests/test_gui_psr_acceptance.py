"""GUI tests for explicit PSR snapshot acceptance."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.psr_perspective import (
    PERSPECTIVE_ACTUAL,
    PERSPECTIVE_LABELS,
    PERSPECTIVE_PSR_MASTER,
    PERSPECTIVE_PSR_REFERENCE,
)
from gipler.gui.workspace_context import WorkspaceContextAdapter
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AcceptReferenceSnapshot,
    CreateWorkspace,
    ReferenceDraft,
)
from gipler_engine.contracts.errors import (
    Conflict,
    StaleRevision,
    ValidationError,
)
from gipler_engine.contracts.queries import ReferenceSnapshotQuery
from gipler_engine.contracts.results import SnapshotState

from .helpers import make_profile_window

app = QApplication.instance() or QApplication([])


def _window(tmp_path: Path):
    with patch(
        "gipler.profile.profiles_root",
        return_value=str(tmp_path / "profiles"),
    ):
        return make_profile_window(
            str(tmp_path),
            [],
            sources=[{
                "id": "principal",
                "name": "Principal",
                "files": {"a.txt": "alpha"},
                "git": False,
            }],
            work_files={"a.txt": "master"},
        )


def _container(tmp_path: Path, profile):
    container = build_engine(
        str(tmp_path / "engine-config"),
        str(tmp_path / "evidence.sqlite"),
        profile.id,
        str(tmp_path / "psr.sqlite"),
    )
    container.facade.executor = None
    source = profile.sources[0]
    WorkspaceContextAdapter(container.facade).create_workspace(
        CreateWorkspace(
            profile.name,
            profile.work_dir,
            ReferenceDraft(
                source.name,
                source.root,
                sync_destination=source.sync_destination,
                reference_id=source.id,
            ),
            workspace_id=profile.id,
        )
    )
    return container


def _wait_engine(window, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if window._engine_result is not None and not window._engine_busy:
            return window._engine_result
        QTest.qWait(20)
    raise AssertionError("engine analysis did not finish")


def _wait_until(predicate, timeout: float = 5.0, message: str = "timeout"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        QTest.qWait(20)
    raise AssertionError(message)


def _wait_acceptance_idle(window, timeout: float = 5.0):
    _wait_until(
        lambda: not window._snapshot_acceptance_in_progress
        and getattr(window, "_snapshot_acceptance_handle", None) is None
        and not window._snapshot_acceptance_timer.isActive(),
        timeout=timeout,
        message="snapshot acceptance did not finish",
    )


def _activate(tmp_path: Path):
    window, patcher = _window(tmp_path)
    container = _container(tmp_path, window.profile)
    window._activate_engine_container(container)
    _wait_engine(window)
    return window, patcher, container


def _close(window, patcher, container) -> None:
    _wait_acceptance_idle(window)
    if container is not None:
        container.facade.shutdown(timeout_seconds=1.0)
    patcher.stop()
    window.close()


def _state(container, window):
    reference_id = window.profile.sources[0].id
    return container.facade.get_reference_snapshot_state(
        ReferenceSnapshotQuery(window.profile.id, reference_id)
    )


def _accept_through_ui(window):
    results = []

    def capture_result(result):
        results.append(result)

    with patch.object(
        window, "_confirm_snapshot_acceptance", return_value=True
    ), patch.object(
        window,
        "_show_snapshot_acceptance_result",
        side_effect=capture_result,
    ):
        window.accept_snapshot_action.trigger()
        _wait_until(
            lambda: bool(results) or not window._snapshot_acceptance_in_progress,
            message="snapshot acceptance did not produce a result",
        )
        _wait_acceptance_idle(window)
    return results[0] if results else None


def test_action_is_hidden_without_engine_or_valid_reference(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path)
    try:
        assert window.psr_access_button.isHidden()
    finally:
        patcher.stop()
        window.close()

    window, patcher, container = _activate(tmp_path / "with-engine")
    try:
        assert not window.psr_access_button.isHidden()
        assert window.psr_access_button.isEnabled()
        assert "Principal" in window.psr_access_button.toolTip()
        assert (
            window.psr_access_button.parent()
            is window.dest_panel.header_action_host
        )
        assert (
            window.psr_access_button.objectName()
            == window.global_refresh_button.objectName()
        )
        assert (
            window.psr_access_button.iconSize()
            == window.global_refresh_button.iconSize()
        )
        assert (
            window.psr_access_button.size()
            == window.global_refresh_button.size()
        )
        window.set_destination("sin determinar")
        assert window.psr_access_button.isHidden()
    finally:
        _close(window, patcher, container)


def test_psr_access_is_contextual_and_toolbar_controls_are_hidden(
    tmp_path: Path,
) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        window.show()
        QTest.qWait(20)
        assert not window.psr_access_button.isHidden()
        assert window.psr_access_button.isEnabled()
        assert window.perspective_box.isHidden()
        assert window.accept_snapshot_button.isHidden()
        menu = window._build_psr_menu()
        labels = [action.text() for action in menu.actions() if action.text()]
        assert labels[:3] == [
            PERSPECTIVE_LABELS[PERSPECTIVE_ACTUAL],
            PERSPECTIVE_LABELS[PERSPECTIVE_PSR_REFERENCE],
            PERSPECTIVE_LABELS[PERSPECTIVE_PSR_MASTER],
        ]
        assert "Aceptar estado actual de Reference…" in labels
        assert "Inicializar ámbito de Reference…" in labels
        assert "Excluir directorio estructural…" not in labels
        assert "Excluir archivos y directorios ausentes del snapshot…" not in labels
        assert _state(container, window).state is SnapshotState.NO_ACCEPTED_PSR
        historical = next(
            action for action in menu.actions()
            if action.text() == PERSPECTIVE_LABELS[PERSPECTIVE_PSR_REFERENCE]
        )
        historical.trigger()
        QTest.qWait(20)
        assert window.perspective_box.currentData() == PERSPECTIVE_ACTUAL
        assert "No hay un snapshot aceptado" in window.status.currentMessage()
        assert _state(container, window).state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        _close(window, patcher, container)


def test_retired_reference_disables_acceptance(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        reference_id = window.profile.sources[0].id
        window._workspace_adapter.retire_reference(reference_id)
        window._update_accept_snapshot_button()
        assert window.psr_access_button.isHidden()
    finally:
        _close(window, patcher, container)


def test_cancel_does_not_accept_or_call_engine(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        with patch.object(
            window, "_confirm_snapshot_acceptance", return_value=False
        ), patch.object(
            container.facade,
            "start_reference_snapshot_acceptance",
        ) as accept:
            window.accept_snapshot_action.trigger()
        assert not accept.called
        assert _state(container, window).state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        _close(window, patcher, container)


def test_confirmed_acceptance_uses_public_api_and_updates_state(
    tmp_path: Path,
) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        reference_id = window.profile.sources[0].id
        selected = {(reference_id, "a.txt")}
        window.selection_ctrl.keys = selected
        rules_before = window._workspace_adapter.membership_rules(reference_id)

        result = _accept_through_ui(window)

        assert result is not None
        assert result.accepted is True
        state = _state(container, window)
        assert state.state is SnapshotState.ACCEPTED
        assert state.active is not None
        assert state.active.snapshot_id == result.snapshot.snapshot_id
        assert state.previous is None
        assert window.selection_ctrl.keys == selected
        assert window._workspace_adapter.membership_rules(reference_id) == rules_before
        assert "Snapshot PSR aceptado" in window.status.currentMessage()
        assert window.accept_snapshot_action.isEnabled()
    finally:
        _close(window, patcher, container)


def test_second_acceptance_rotates_active_and_previous(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        first = _accept_through_ui(window)
        assert first is not None
        (Path(window.profile.sources[0].root) / "a.txt").write_text(
            "beta", encoding="utf-8"
        )
        second = _accept_through_ui(window)

        assert second is not None and second.accepted is True
        state = _state(container, window)
        assert state.active is not None
        assert state.previous is not None
        assert state.active.snapshot_id == second.snapshot.snapshot_id
        assert state.previous.snapshot_id == first.snapshot.snapshot_id
        assert state.active.previous_snapshot_id == first.snapshot.snapshot_id
    finally:
        _close(window, patcher, container)


def test_idempotent_acceptance_does_not_rotate(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        first = _accept_through_ui(window)
        assert first is not None
        second = _accept_through_ui(window)

        assert second is not None
        assert second.accepted is False
        assert second.idempotent is True
        state = _state(container, window)
        assert state.active is not None
        assert state.active.snapshot_id == first.snapshot.snapshot_id
        assert state.previous is None
    finally:
        _close(window, patcher, container)


def test_duplicate_execution_is_prevented(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        window._snapshot_acceptance_in_progress = True
        with patch.object(
            window, "_confirm_snapshot_acceptance", return_value=True
        ), patch.object(
            container.facade, "start_reference_snapshot_acceptance"
        ) as accept:
            window._start_reference_snapshot_acceptance_ui()
        assert not accept.called
        assert "en curso" in window.status.currentMessage()
    finally:
        window._snapshot_acceptance_in_progress = False
        _close(window, patcher, container)


def test_acceptance_uses_async_handle_and_cancels_without_thread(
    tmp_path: Path,
) -> None:
    window, patcher, container = _activate(tmp_path)
    reference_id = window.profile.sources[0].id
    entered = threading.Event()
    release = threading.Event()
    original = container.psr_acceptance.accept

    def slow_accept(command, cancellation=None, on_commit_started=None):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test did not release the acceptance")
        return original(
            command,
            cancellation=cancellation,
            on_commit_started=on_commit_started,
        )

    try:
        window.show()
        QTest.qWait(20)
        with patch.object(
            window, "_confirm_snapshot_acceptance", return_value=True
        ), patch.object(
            container.psr_acceptance,
            "accept",
            side_effect=slow_accept,
        ):
            window.accept_snapshot_action.trigger()
            assert entered.wait(2)
            assert window._snapshot_acceptance_in_progress
            assert window._snapshot_acceptance_handle is not None
            assert window._snapshot_acceptance_state.value in {
                "QUEUED", "RUNNING"
            }
            assert not window.accept_snapshot_action.isEnabled()
            assert window.cancel_snapshot_action.isEnabled()
            assert window._engine_container is container

            ticks: list[bool] = []
            QTimer.singleShot(10, lambda: ticks.append(True))
            QTest.qWait(50)
            assert ticks

            window.set_destination("sin determinar")
            assert window._destination == reference_id
            assert "Espere" in window.status.currentMessage()

            assert window.close() is False
            assert window.isVisible()

            window.cancel_snapshot_action.trigger()
            _wait_until(
                lambda: window._snapshot_acceptance_state.value == "CANCELLING",
                message="acceptance did not enter CANCELLING",
            )
            release.set()
            _wait_acceptance_idle(window)

        assert window._snapshot_acceptance_handle is None
        assert window.accept_snapshot_action.isEnabled()
        assert not window.cancel_snapshot_action.isEnabled()
        assert "cancelada" in window.status.currentMessage().lower()
    finally:
        release.set()
        _wait_acceptance_idle(window)
        _close(window, patcher, container)


def test_cancel_after_commit_started_finishes_completed(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    original = container.psr_acceptance.accept

    def commit_then_wait(command, cancellation=None, on_commit_started=None):
        if on_commit_started is not None:
            on_commit_started()
        entered.set()
        if not release.wait(5):
            raise TimeoutError("test did not release the commit")
        return original(
            command,
            cancellation=cancellation,
            on_commit_started=on_commit_started,
        )

    results = []
    try:
        with patch.object(
            window, "_confirm_snapshot_acceptance", return_value=True
        ), patch.object(
            container.psr_acceptance,
            "accept",
            side_effect=commit_then_wait,
        ), patch.object(
            window,
            "_show_snapshot_acceptance_result",
            side_effect=lambda result: results.append(result),
        ):
            window.accept_snapshot_action.trigger()
            assert entered.wait(2)
            window.cancel_snapshot_action.trigger()
            assert "commit" in window.status.currentMessage().lower()
            release.set()
            _wait_until(lambda: bool(results))
            _wait_acceptance_idle(window)
        assert results and results[0].accepted is True
        assert window._snapshot_acceptance_state is None
    finally:
        release.set()
        _wait_acceptance_idle(window)
        _close(window, patcher, container)


def test_acceptance_errors_do_not_report_success(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        errors = []
        with patch.object(
            window, "_confirm_snapshot_acceptance", return_value=True
        ), patch.object(
            container.psr_acceptance,
            "accept",
            side_effect=ValidationError("capture is PARTIAL"),
        ), patch.object(
            window,
            "_show_snapshot_acceptance_error",
            side_effect=lambda *args: errors.append(args),
        ), patch.object(
            window,
            "_show_snapshot_acceptance_result",
        ) as success:
            window.accept_snapshot_action.trigger()
            _wait_until(lambda: bool(errors))

        assert success.called is False
        assert errors
        assert errors[0][0] == "Captura no aceptable"
        assert _state(container, window).state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        _close(window, patcher, container)


def test_stale_and_conflict_errors_have_specific_messages(tmp_path: Path) -> None:
    for error, title in (
        (StaleRevision("changed"), "Configuración modificada"),
        (Conflict("root changed"), "Snapshot no compatible"),
    ):
        window, patcher, container = _activate(tmp_path / title.replace(" ", "-"))
        try:
            errors = []
            with patch.object(
                window, "_confirm_snapshot_acceptance", return_value=True
            ), patch.object(
                container.psr_acceptance,
                "accept",
                side_effect=error,
            ), patch.object(
                window,
                "_show_snapshot_acceptance_error",
                side_effect=lambda *args: errors.append(args),
            ):
                window.accept_snapshot_action.trigger()
                _wait_until(lambda: bool(errors))
            assert errors and errors[0][0] == title
        finally:
            _close(window, patcher, container)


def test_old_analysis_snapshot_is_not_reused_after_acceptance(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path)
    container = _container(tmp_path, window.profile)
    try:
        reference_id = window.profile.sources[0].id
        first = container.facade.accept_reference_snapshot(
            AcceptReferenceSnapshot(window.profile.id, reference_id)
        )
        (Path(window.profile.sources[0].root) / "a.txt").write_text(
            "beta", encoding="utf-8"
        )
        window._activate_engine_container(container)
        _wait_engine(window)
        _select = window.perspective_box.findData(PERSPECTIVE_PSR_REFERENCE)
        window.perspective_box.setCurrentIndex(_select)
        assert window._engine_psr_view.snapshot_id == first.snapshot.snapshot_id
        old_result = window._engine_result
        old_analysis_id = old_result.analysis_id

        new = _accept_through_ui(window)

        assert new is not None and new.accepted is True
        assert window._engine_psr_requires_new_analysis is True
        assert window.perspective_box.currentData() == "actual"
        with patch.object(
            window._engine_controller,
            "start",
            side_effect=AssertionError("acceptance must not start analysis"),
        ):
            window.perspective_box.setCurrentIndex(_select)
        assert window.perspective_box.currentData() == "actual"
        assert "Actualice el análisis" in window.status.currentMessage()
        assert window._engine_result is old_result
        assert window._engine_result.analysis_id == old_analysis_id
    finally:
        _close(window, patcher, container)


def test_acceptance_is_never_automatic(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    try:
        assert _state(container, window).state is SnapshotState.NO_ACCEPTED_PSR
        assert window._engine_result is not None
        assert _state(container, window).state is SnapshotState.NO_ACCEPTED_PSR
    finally:
        _close(window, patcher, container)


def test_gui_production_does_not_use_legacy_acceptance_worker() -> None:
    root = Path(__file__).resolve().parents[1] / "gipler" / "gui"
    assert not (root / "workers" / "psr_acceptance_worker.py").exists()
    source = (root / "main_window.py").read_text(encoding="utf-8")
    assert ".accept_reference_snapshot(" not in source


def test_gui_acceptance_starts_through_async_facade(tmp_path: Path) -> None:
    window, patcher, container = _activate(tmp_path)
    original = container.facade.start_reference_snapshot_acceptance
    calls = []

    def spy(command):
        calls.append(command)
        return original(command)

    try:
        with patch.object(
            window, "_confirm_snapshot_acceptance", return_value=True
        ), patch.object(
            container.facade,
            "start_reference_snapshot_acceptance",
            side_effect=spy,
        ), patch.object(
            window, "_show_snapshot_acceptance_result"
        ):
            window.accept_snapshot_action.trigger()
            _wait_acceptance_idle(window)
        assert len(calls) == 1
    finally:
        _close(window, patcher, container)

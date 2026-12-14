"""B1.3: quick sync must never present an uncertain execution as success."""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gipler.gui.main_window import GiplerWindow
from gipler_engine.contracts.read_models import OperationResultView
from gipler_engine.contracts.results import ItemResultStatus

from .test_gui_psr_perspectives import _activate, _close

app = QApplication.instance() or QApplication([])


def _item(operation_id: str, state: str, published: bool = False) -> dict:
    return {
        "operation_id": operation_id,
        "state": state,
        "published": published,
        "relative_path": f"{operation_id}.txt",
    }


def _result(status, items):
    return OperationResultView(
        operation_id="op-1", results=tuple(items), status=status,
    )


def _window():
    shown: list[str] = []
    messages: list[str] = []
    window = SimpleNamespace(
        _quick_sync_active=True,
        _quick_sync_context={},
        _show_quick_sync_result=lambda text: shown.append(text),
        status=SimpleNamespace(showMessage=lambda text: messages.append(text)),
        _clear_engine_plan_indicators=lambda: None,
        _global_reanalyze=lambda: None,
    )
    return window, shown, messages


def _finish(window, result, message=""):
    assert GiplerWindow._finish_quick_sync(window, result, message) is True
    assert window._quick_sync_active is False


def _assert_no_success(text: str) -> None:
    lowered = text.casefold()
    assert "ejecución completada" not in lowered
    assert "operacion completada" not in lowered
    assert "operación completada" not in lowered


def test_unconfirmed_success_rows_are_not_presented_as_success() -> None:
    window, shown, messages = _window()
    result = _result(
        ItemResultStatus.UNCONFIRMED,
        [_item("a", "SUCCEEDED", published=True)],
    )
    _finish(window, result, "Persistencia incierta: terminal no persistido")
    _assert_no_success(shown[-1])
    assert "persistencia incierta" in shown[-1].casefold()
    assert "pendiente" in shown[-1].casefold()
    assert "resultado físico correcto" in shown[-1].casefold()
    _assert_no_success(messages[-1])


def test_unconfirmed_failed_row_is_not_presented_as_success() -> None:
    window, shown, _messages = _window()
    result = _result(
        ItemResultStatus.UNCONFIRMED,
        [_item("a", "FAILED_PREPARATION")],
    )
    _finish(window, result, "Persistencia incierta: terminal no persistido")
    _assert_no_success(shown[-1])
    assert "pendiente" in shown[-1].casefold()
    assert "fallida" in shown[-1].casefold()


def test_unconfirmed_multiple_rows_keeps_partial_information() -> None:
    window, shown, _messages = _window()
    result = _result(
        ItemResultStatus.UNCONFIRMED,
        [
            _item("a", "SUCCEEDED", published=True),
            _item("b", "CANCELLED"),
        ],
    )
    _finish(window, result, "Persistencia incierta: terminal no persistido")
    text = shown[-1].casefold()
    _assert_no_success(text)
    assert "1 con resultado físico correcto" in text
    assert "canceladas: 1" in text
    assert "no se declara completada" in text


def test_confirmed_success_keeps_success_message() -> None:
    window, shown, messages = _window()
    result = _result(
        ItemResultStatus.SUCCEEDED,
        [_item("a", "SUCCEEDED", published=True)],
    )
    _finish(window, result)
    assert "Ejecución completada" in shown[-1]
    assert "Ejecución completada" in messages[-1]


def test_confirmed_failure_and_cancellation_keep_their_messages() -> None:
    failure_window, failure_shown, _ = _window()
    failure = _result(
        ItemResultStatus.FAILED_PREPARATION,
        [_item("a", "FAILED_PREPARATION")],
    )
    _finish(failure_window, failure)
    assert "Ejecución fallida" in failure_shown[-1]
    assert "Ejecución completada" not in failure_shown[-1]

    cancel_window, cancel_shown, _ = _window()
    cancelled = _result(
        ItemResultStatus.SKIPPED,
        [_item("a", "CANCELLED")],
    )
    _finish(cancel_window, cancelled)
    assert "Ejecución cancelada" in cancel_shown[-1]
    assert "Ejecución completada" not in cancel_shown[-1]


def test_error_without_report_does_not_present_success() -> None:
    window, shown, messages = _window()
    _finish(
        window,
        None,
        "Persistencia incierta: execution failed before producing a report",
    )
    _assert_no_success(shown[-1])
    assert "persistencia incierta" in shown[-1].casefold()
    assert "failed before producing" in shown[-1].casefold()
    _assert_no_success(messages[-1])


def test_quick_sync_terminal_persistence_failure_never_shows_success() -> None:
    import tempfile

    with tempfile.TemporaryDirectory(prefix="b1-3-qs-") as td:
        window, patcher, container, _accepted = _activate(Path(td))
        try:
            shown: list[str] = []
            window._show_quick_sync_result = lambda text: shown.append(text)
            window._global_reanalyze = lambda: None
            window._confirm_quick_sync = lambda *args, **kwargs: True
            window.selection_ctrl.keys = {("principal", "master-only.txt")}
            window._sync_perspective_controls()
            with patch.object(
                container.evidence_store,
                "update_file_execution",
                side_effect=RuntimeError("simulated terminal persistence failure"),
            ):
                window._quick_sync_engine_operations()
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline and window._quick_sync_active:
                    QTest.qWait(20)
            assert window._quick_sync_active is False
            assert shown
            _assert_no_success(shown[-1])
            assert "pendiente" in shown[-1].casefold()
            status_text = window.status.currentMessage().casefold()
            assert "pendiente" in status_text
            assert "sincronizando" not in status_text
            records = container.evidence_store.list_file_executions()
            assert len(records) == 1
            assert records[0].state == "ACTIVE"
            assert records[0].terminal is False
        finally:
            _close(window, patcher, container)


def test_uncertain_message_is_not_overridden_by_late_success_rows() -> None:
    window, shown, messages = _window()
    late_result = _result(
        ItemResultStatus.SUCCEEDED,
        [_item("a", "SUCCEEDED", published=True)],
    )
    _finish(window, late_result, "Persistencia incierta: terminal pendiente")
    _assert_no_success(shown[-1])
    assert "persistencia incierta" in shown[-1].casefold()
    _assert_no_success(messages[-1])


def test_unconfirmed_result_cannot_be_forced_to_success_message() -> None:
    window, shown, _messages = _window()
    result = _result(
        ItemResultStatus.UNCONFIRMED,
        [_item("a", "SUCCEEDED", published=True)],
    )
    _finish(window, result, "Ejecución completada: 1 archivo publicado")
    _assert_no_success(shown[-1])
    assert "pendiente" in shown[-1].casefold()

"""H-11: diagnóstico de errores en la frontera de análisis."""
from __future__ import annotations

import logging
import time
from pathlib import Path
from unittest.mock import patch

from gipler_engine.contracts.commands import StartAnalysis
from gipler_engine.contracts.errors import ValidationError
from gipler_engine.contracts.results import TaskState

from tests.test_engine_operations_execution import _workspace_container

LOGGER = "gipler_engine.application.facade"


def _run_with_failure(container, view, reference_id, error):
    handle = container.facade.start_analysis(
        StartAnalysis(view.workspace_id, (reference_id,))
    )
    deadline = time.monotonic() + 5.0
    status = None
    while time.monotonic() < deadline:
        status = container.facade.get_analysis_status(handle.analysis_id)
        if status.state in {
            TaskState.COMPLETED, TaskState.PARTIAL,
            TaskState.FAILED, TaskState.CANCELLED,
        }:
            break
        time.sleep(0.01)
    return status


def test_unexpected_analysis_failure_is_logged_without_leaking(
    tmp_path: Path, caplog
) -> None:
    container, view, reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        def boom(*_args, **_kwargs):
            raise RuntimeError("secreto interno")

        with patch.object(container.facade.comparison, "compare", side_effect=boom):
            with caplog.at_level(logging.ERROR, logger=LOGGER):
                status = _run_with_failure(container, view, reference_id, boom)
        assert status.state is TaskState.FAILED
        assert status.message == "ANALYSIS_INTERNAL_ERROR"
        assert "secreto interno" not in status.message
        records = [record for record in caplog.records if record.name == LOGGER]
        assert records, "el logger no emitió ningún registro"
        assert records[-1].levelno == logging.ERROR
        assert records[-1].exc_info is not None
        assert "secreto interno" in caplog.text
    finally:
        container.shutdown(timeout_seconds=1.0)


def test_expected_engine_error_keeps_its_stable_code(
    tmp_path: Path, caplog
) -> None:
    container, view, reference_id, _master, _reference = _workspace_container(
        tmp_path, {"new.txt": "new"}, {},
    )
    try:
        def invalid(*_args, **_kwargs):
            raise ValidationError("captura inválida")

        with patch.object(container.facade.comparison, "compare", side_effect=invalid):
            with caplog.at_level(logging.ERROR, logger=LOGGER):
                status = _run_with_failure(container, view, reference_id, invalid)
        assert status.state is TaskState.FAILED
        assert status.message == "VALIDATION_ERROR: captura inválida"
        assert not [record for record in caplog.records if record.name == LOGGER]
    finally:
        container.shutdown(timeout_seconds=1.0)

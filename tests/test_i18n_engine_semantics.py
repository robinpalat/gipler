"""Phase 1B.2: engine states use semantic codes, not message text."""

from __future__ import annotations

import unittest

from gipler.gui.engine_analysis import (
    analysis_diagnostic_messages,
    rows_from_analysis_result,
)
from gipler.gui.engine_operations import execution_status_message
from gipler_engine.application.readmodels.assembler import _legacy_capture_code
from gipler_engine.contracts.read_models import (
    AnalysisResultView,
    EntryView,
    FindingView,
    OperationStatusView,
)
from gipler_engine.contracts.results import (
    Freshness,
    OperationState,
    TaskState,
    Validity,
)


def _status(
    code: str = "",
    *,
    message: str = "",
    recorded: bool = True,
    task_state: TaskState = TaskState.COMPLETED,
    operation_state: OperationState = OperationState.COMPLETED,
) -> OperationStatusView:
    return OperationStatusView(
        "operation-1",
        "plan-1",
        operation_state,
        task_state,
        progress=1.0,
        message=message,
        code=code,
        reconciliation_recorded=recorded,
    )


def _result_with_findings(*findings: FindingView) -> AnalysisResultView:
    entry = EntryView(
        reference_id="ref-1",
        relative_path="a.txt",
        kind="FILE",
        present_in_master=True,
        present_in_reference=True,
        comparison="IDENTICAL",
    )
    return AnalysisResultView(
        analysis_id="analysis-1",
        reference_id="ref-1",
        revision_id="rev-1",
        validity=Validity.COMPLETE,
        freshness=Freshness.CURRENT,
        entries=(entry,),
        findings=tuple(findings),
    )


def _row_for(result: AnalysisResultView):
    rows = rows_from_analysis_result(result, "ref-1")
    return next(row for row in rows if row.path == "a.txt")


class ExecutionStatusSemanticTests(unittest.TestCase):
    def test_same_code_ignores_explanatory_message(self):
        first = _status("PARTIAL", message="mensaje A")
        second = _status("PARTIAL", message="mensaje B")
        self.assertEqual(
            execution_status_message(first),
            execution_status_message(second),
        )

    def test_codes_preserve_distinct_conditions(self):
        failed = execution_status_message(_status("FAILED"))
        worker_failure = execution_status_message(_status("OPERATION_FAILED"))
        cancelled = execution_status_message(_status("CANCELLED"))
        cancellation = execution_status_message(_status("CANCELLATION_REQUESTED"))

        self.assertNotEqual(failed, worker_failure)
        self.assertIn("Fallo del motor", worker_failure)
        self.assertNotEqual(cancelled, cancellation)
        self.assertIn("Cancelación solicitada", cancellation)

    def test_reconciliation_recording_is_a_structural_flag(self):
        recorded = _status("RECONCILIATION_REQUIRED", recorded=True)
        unrecorded = _status("RECONCILIATION_REQUIRED", recorded=False)
        recorded_text = execution_status_message(recorded)
        unrecorded_text = execution_status_message(unrecorded)
        self.assertNotIn("reconciliación no registrada", recorded_text)
        self.assertIn("reconciliación no registrada", unrecorded_text)
        self.assertEqual(recorded.code, "RECONCILIATION_REQUIRED")
        self.assertEqual(unrecorded.code, "RECONCILIATION_REQUIRED")
        self.assertFalse(unrecorded.reconciliation_recorded)

    def test_legacy_status_without_code_is_adapted_explicitly(self):
        legacy_cancel = _status(message="cancellation requested")
        legacy_failure = _status(message="operation execution failed")
        legacy_durable = _status(
            message="RECONCILIATION_REQUIRED "
            "(reconciliation not durably recorded)"
        )
        self.assertIn("Cancelación solicitada", execution_status_message(legacy_cancel))
        self.assertIn("Fallo del motor", execution_status_message(legacy_failure))
        self.assertIn(
            "reconciliación no registrada",
            execution_status_message(legacy_durable),
        )


class FindingSemanticTests(unittest.TestCase):
    def test_positional_finding_view_constructor_remains_compatible(self):
        finding = FindingView("f1", "WARNING", "a.txt", "mensaje", ("CODE",))
        self.assertEqual(finding.evidence, ("CODE",))
        self.assertEqual(finding.code, "")
        self.assertEqual(finding.scope, "")

    def test_finding_identity_uses_code_not_message(self):
        first = _result_with_findings(FindingView(
            finding_id="f1",
            kind="WARNING",
            target="a.txt",
            message="mensaje A",
            code="READ_ERROR",
        ))
        second = _result_with_findings(FindingView(
            finding_id="f1",
            kind="WARNING",
            target="a.txt",
            message="mensaje B",
            code="READ_ERROR",
        ))
        self.assertEqual(_row_for(first).warnings, ("READ_ERROR",))
        self.assertEqual(_row_for(first).warnings, _row_for(second).warnings)

    def test_evidence_codes_are_kept_without_using_message(self):
        result = _result_with_findings(FindingView(
            finding_id="f1",
            kind="INCIDENCE",
            target="a.txt",
            message="un texto que no debe ser código",
            code="EVIDENCE_PARENT",
            evidence=("EVIDENCE_CHILD",),
        ))
        row = _row_for(result)
        self.assertIn("EVIDENCE_PARENT", row.incidences)
        self.assertIn("EVIDENCE_CHILD", row.incidences)
        self.assertNotIn("un texto que no debe ser código", row.incidences)

    def test_legacy_finding_without_code_has_defined_fallback(self):
        result = _result_with_findings(FindingView(
            finding_id="f1",
            kind="WARNING",
            target="a.txt",
            message="mensaje heredado sin código",
        ))
        self.assertEqual(_row_for(result).warnings, ("LEGACY_WARNING",))

    def test_capture_finding_keeps_message_and_evidence_but_is_global(self):
        message = "READ_ERROR:a.txt:source=/tmp/a:PermissionError:denied"
        result = _result_with_findings(FindingView(
            finding_id="analysis-1:capture:master:0",
            kind="INCIDENCE",
            target="master",
            message=message,
            evidence=(message,),
            code="READ_ERROR",
            scope="CAPTURE",
        ))
        finding = result.findings[0]
        self.assertEqual(finding.message, message)
        self.assertEqual(finding.evidence, (message,))
        self.assertEqual(finding.code, "READ_ERROR")
        self.assertEqual(analysis_diagnostic_messages(result), (message,))
        row = _row_for(result)
        self.assertNotIn(message, row.incidences)
        self.assertNotIn("READ_ERROR", row.incidences)

    def test_capture_diagnostics_are_deduplicated(self):
        message = "ROOT_NOT_FOUND:/tmp/root"
        result = _result_with_findings(
            FindingView(
                finding_id="analysis-1:capture:master:0",
                kind="INCIDENCE",
                target="master",
                message=message,
                evidence=(message,),
                code="ROOT_NOT_FOUND",
                scope="CAPTURE",
            ),
            FindingView(
                finding_id="analysis-1:capture:reference:0",
                kind="INCIDENCE",
                target="reference",
                message=message,
                evidence=(message,),
                code="ROOT_NOT_FOUND",
                scope="CAPTURE",
            ),
        )
        self.assertEqual(analysis_diagnostic_messages(result), (message,))

    def test_comparison_evidence_remains_structured(self):
        result = _result_with_findings(FindingView(
            finding_id="analysis-1:comparison:0",
            kind="INCIDENCE",
            target="a.txt",
            message="Type conflict prevents comparison",
            evidence=("TYPE_CONFLICT",),
            code="TYPE_CONFLICT",
            scope="ENTRY",
        ))
        row = _row_for(result)
        self.assertIn("TYPE_CONFLICT", row.incidences)

    def test_legacy_capture_code_uses_machine_prefix(self):
        self.assertEqual(
            _legacy_capture_code("ROOT_NOT_FOUND:/tmp/root:FileNotFoundError"),
            "ROOT_NOT_FOUND",
        )
        self.assertEqual(
            _legacy_capture_code("diagnóstico sin prefijo estable"),
            "LEGACY_CAPTURE_DIAGNOSTIC",
        )


if __name__ == "__main__":
    unittest.main()

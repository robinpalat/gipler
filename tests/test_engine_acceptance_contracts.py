"""Contract tests for asynchronous Reference Snapshot acceptance."""
from __future__ import annotations

import ast
import inspect
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

import gipler_engine.contracts as contracts
from gipler_engine.application.facade import EngineFacadeService
from gipler_engine.contracts.api import EngineFacade
from gipler_engine.contracts.handles import (
    AnalysisHandle,
    OperationHandle,
    ReferenceSnapshotAcceptanceHandle,
)
from gipler_engine.contracts.read_models import (
    ReferenceSnapshotAcceptanceResultView,
    ReferenceSnapshotAcceptanceStatusView,
    ReferenceSnapshotAcceptanceView,
    ReferenceSnapshotView,
)
from gipler_engine.contracts.results import AcceptanceState

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "gipler_engine" / "contracts"


def _snapshot_view() -> ReferenceSnapshotView:
    return ReferenceSnapshotView(
        snapshot_id="snapshot-1",
        workspace_id="workspace-1",
        reference_id="reference-1",
        sequence=1,
        accepted_at="2026-11-23T10:00:00+00:00",
        capture_id="capture-1",
        workspace_revision_id="revision-1",
        root_path="/tmp/reference",
        root_normalization="nfc",
        manifest_digest="a" * 64,
        entry_count=0,
    )


def _acceptance_view() -> ReferenceSnapshotAcceptanceView:
    return ReferenceSnapshotAcceptanceView(
        snapshot=_snapshot_view(),
        accepted=True,
        idempotent=False,
    )


def _handle() -> ReferenceSnapshotAcceptanceHandle:
    return ReferenceSnapshotAcceptanceHandle(
        acceptance_id="acceptance-1",
        workspace_id="workspace-1",
        reference_id="reference-1",
    )


def test_handle_is_immutable_and_requires_all_identities() -> None:
    handle = _handle()
    assert handle.acceptance_id == "acceptance-1"
    assert handle.workspace_id == "workspace-1"
    assert handle.reference_id == "reference-1"

    with pytest.raises(FrozenInstanceError):
        handle.acceptance_id = "other"  # type: ignore[misc]

    for field in ("acceptance_id", "workspace_id", "reference_id"):
        with pytest.raises(ValueError):
            ReferenceSnapshotAcceptanceHandle(
                acceptance_id="a" if field != "acceptance_id" else "",
                workspace_id="w" if field != "workspace_id" else "",
                reference_id="r" if field != "reference_id" else "",
            )


def test_acceptance_state_is_distinct_and_has_expected_values() -> None:
    assert {state.value for state in AcceptanceState} == {
        "QUEUED",
        "RUNNING",
        "CANCELLING",
        "COMPLETED",
        "FAILED",
        "CANCELLED",
    }
    assert "PARTIAL" not in AcceptanceState.__members__
    assert "RECONCILIATION_REQUIRED" not in AcceptanceState.__members__


def test_status_view_validation_and_immutability() -> None:
    status = ReferenceSnapshotAcceptanceStatusView(
        acceptance_id="acceptance-1",
        workspace_id="workspace-1",
        reference_id="reference-1",
        state=AcceptanceState.RUNNING,
        message="capturing",
        progress=0.5,
    )
    assert status.progress == 0.5

    with pytest.raises(FrozenInstanceError):
        status.state = AcceptanceState.COMPLETED  # type: ignore[misc]

    for progress in (-0.01, 1.01, True):
        with pytest.raises(ValueError):
            ReferenceSnapshotAcceptanceStatusView(
                acceptance_id="acceptance-1",
                workspace_id="workspace-1",
                reference_id="reference-1",
                state=AcceptanceState.RUNNING,
                progress=progress,
            )

    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceStatusView(
            acceptance_id="",
            workspace_id="workspace-1",
            reference_id="reference-1",
            state=AcceptanceState.QUEUED,
        )
    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceStatusView(
            acceptance_id="acceptance-1",
            workspace_id="workspace-1",
            reference_id="reference-1",
            state="RUNNING",  # type: ignore[arg-type]
        )


def test_result_view_terminal_invariants() -> None:
    completed = ReferenceSnapshotAcceptanceResultView(
        acceptance_id="acceptance-1",
        state=AcceptanceState.COMPLETED,
        acceptance=_acceptance_view(),
    )
    assert completed.acceptance is not None

    failed = ReferenceSnapshotAcceptanceResultView(
        acceptance_id="acceptance-1",
        state=AcceptanceState.FAILED,
        error_type="ValidationError",
        error_message="capture is PARTIAL",
    )
    assert failed.acceptance is None

    cancelled = ReferenceSnapshotAcceptanceResultView(
        acceptance_id="acceptance-1",
        state=AcceptanceState.CANCELLED,
    )
    assert cancelled.acceptance is None

    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceResultView(
            acceptance_id="acceptance-1",
            state=AcceptanceState.RUNNING,
        )
    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceResultView(
            acceptance_id="acceptance-1",
            state=AcceptanceState.COMPLETED,
        )
    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceResultView(
            acceptance_id="acceptance-1",
            state=AcceptanceState.COMPLETED,
            acceptance=_acceptance_view(),
            error_type="Unexpected",
        )
    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceResultView(
            acceptance_id="acceptance-1",
            state=AcceptanceState.FAILED,
        )
    with pytest.raises(ValueError):
        ReferenceSnapshotAcceptanceResultView(
            acceptance_id="acceptance-1",
            state=AcceptanceState.CANCELLED,
            acceptance=_acceptance_view(),
        )


def test_public_exports_and_existing_handle_compatibility() -> None:
    assert contracts.ReferenceSnapshotAcceptanceHandle is (
        ReferenceSnapshotAcceptanceHandle
    )
    assert contracts.AcceptanceState is AcceptanceState
    assert contracts.AnalysisHandle is AnalysisHandle
    assert contracts.OperationHandle is OperationHandle
    assert "release" not in dir(ReferenceSnapshotAcceptanceHandle)


def test_facade_protocol_and_service_signatures() -> None:
    expected = {
        "start_reference_snapshot_acceptance",
        "get_reference_snapshot_acceptance_status",
        "get_reference_snapshot_acceptance_result",
        "cancel_reference_snapshot_acceptance",
    }
    assert expected <= set(dir(EngineFacade))
    assert expected <= set(dir(EngineFacadeService))

    start = inspect.signature(EngineFacade.start_reference_snapshot_acceptance)
    assert list(start.parameters) == ["self", "command"]
    for name in (
        "get_reference_snapshot_acceptance_status",
        "get_reference_snapshot_acceptance_result",
        "cancel_reference_snapshot_acceptance",
    ):
        signature = inspect.signature(getattr(EngineFacade, name))
        assert list(signature.parameters) == ["self", "handle"]


def test_async_stubs_do_not_claim_implemented_lifecycle() -> None:
    facade = EngineFacadeService()
    handle = _handle()
    with pytest.raises(NotImplementedError):
        facade.start_reference_snapshot_acceptance(
            __import__(
                "gipler_engine.contracts.commands",
                fromlist=["AcceptReferenceSnapshot"],
            ).AcceptReferenceSnapshot("workspace-1", "reference-1")
        )
    with pytest.raises(NotImplementedError):
        facade.get_reference_snapshot_acceptance_status(handle)
    with pytest.raises(NotImplementedError):
        facade.get_reference_snapshot_acceptance_result(handle)
    with pytest.raises(NotImplementedError):
        facade.cancel_reference_snapshot_acceptance(handle)


def test_no_duplicate_acceptance_contract_classes() -> None:
    names = {
        "ReferenceSnapshotAcceptanceHandle",
        "AcceptanceState",
        "ReferenceSnapshotAcceptanceStatusView",
        "ReferenceSnapshotAcceptanceResultView",
    }
    found: dict[str, int] = {name: 0 for name in names}
    for path in CONTRACTS.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name in found:
                found[node.name] += 1
    assert found == {name: 1 for name in names}

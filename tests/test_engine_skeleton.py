"""Skeleton smoke tests for gipler_engine.

These tests are independent from the legacy gipler package.
"""
from __future__ import annotations

import importlib
import inspect
import pkgutil

import pytest

import gipler_engine
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.api import EngineFacade
from gipler_engine.domain.analysis.status import AnalysisValidity, Freshness
from gipler_engine.domain.comparison.policy import compare_entries
from gipler_engine.domain.comparison.results import ComparisonOutcome
from gipler_engine.domain.inventory.entries import EntryKind, InventoryEntry
from gipler_engine.domain.inventory.values import ContentFingerprint
from gipler_engine.domain.membership.evaluator import analysis_paths, focus_paths
from gipler_engine.domain.membership.rules import MembershipDomain, MembershipRule
from gipler_engine.domain.shared.errors import InvalidPath, InvalidWorkspace
from gipler_engine.domain.shared.ids import ReferenceId, RootId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.domain.workspace.entities import MasterRoot, Reference, Workspace
from gipler_engine.domain.workspace.values import ReferenceCapability


def test_all_engine_modules_import() -> None:
    modules = list(pkgutil.walk_packages(gipler_engine.__path__, gipler_engine.__name__ + "."))
    assert modules
    for module_info in modules:
        importlib.import_module(module_info.name)


def test_relative_path_normalizes_and_rejects_escape() -> None:
    assert RelativePath("./a//b/").value == "a/b"
    with pytest.raises(InvalidPath):
        RelativePath("../a")
    with pytest.raises(InvalidPath):
        RelativePath("/a")


def test_workspace_requires_reference_and_unique_ids() -> None:
    master = MasterRoot(RootId("root-1"), "/work")
    ref = Reference(ReferenceId("ref-1"), "Ref", "/refs/a",
                    capabilities=(ReferenceCapability.RECOGNIZER,))
    workspace = Workspace("ws-1", "WS", master, (ref,))
    assert workspace.references[0].reference_id == "ref-1"
    with pytest.raises(InvalidWorkspace):
        Workspace("ws-2", "WS", master, ())
    with pytest.raises(InvalidWorkspace):
        Workspace("ws-3", "WS", master, (ref, ref))


def test_membership_rules_are_relative_and_hierarchical() -> None:
    ref_id = ReferenceId("ref-1")
    rules = (
        MembershipRule(ref_id, MembershipDomain.MASTER, RelativePath("vendor")),
        MembershipRule(ref_id, MembershipDomain.REFERENCE, RelativePath("docs")),
    )
    master_paths = ["vendor/lib/x.js", "src/app.js", "docs/readme.md"]
    assert focus_paths(master_paths, rules) == {"src/app.js", "docs/readme.md"}
    assert analysis_paths(master_paths, rules) == {"src/app.js", "docs/readme.md"}


def test_comparison_and_relevance_basics() -> None:
    from gipler_engine.domain.relevance.policy import RelevancePolicy

    left = InventoryEntry(RootId("r"), RelativePath("a.txt"), EntryKind.FILE,
                          fingerprint=ContentFingerprint("sha256", "h1"))
    right = InventoryEntry(RootId("r2"), RelativePath("a.txt"), EntryKind.FILE,
                           fingerprint=ContentFingerprint("sha256", "h1"))
    result = compare_entries(left, right)
    assert result is not None
    assert result.outcome is ComparisonOutcome.IDENTICAL
    assert RelevancePolicy().is_relevant(result) is False
    left2 = InventoryEntry(RootId("r"), RelativePath("a.txt"), EntryKind.FILE,
                           fingerprint=ContentFingerprint("sha256", "h2"))
    result2 = compare_entries(left2, right)
    assert result2 is not None
    assert result2.outcome is ComparisonOutcome.CONTENT_DIFFERENT
    assert RelevancePolicy().is_relevant(result2) is True


def test_facade_protocol_and_composition_smoke() -> None:
    assert inspect.isclass(EngineFacade)
    expected = {
        "accept_reference_snapshot",
        "start_reference_snapshot_acceptance",
        "get_reference_snapshot_acceptance_status",
        "get_reference_snapshot_acceptance_result",
        "cancel_reference_snapshot_acceptance",
        "get_reference_snapshot_state",
        "get_reference_snapshot", "get_previous_reference_snapshot",
        "get_psr_comparison", "start_analysis", "get_analysis_status", "get_analysis_result",
        "cancel_analysis", "prepare_plan", "authorize_plan", "start_operation",
        "get_operation_status", "get_operation_result", "cancel_operation",
        "query_entries", "query_relevant", "get_comparison", "get_findings",
        "get_operation_preview", "get_operation_execution",
        "get_recovery_report", "shutdown",
    }
    container = build_engine("/tmp/gipler-engine-config", "/tmp/gipler-engine.sqlite")
    try:
        assert expected <= set(dir(container.facade))
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_enums_exist() -> None:
    assert AnalysisValidity.COMPLETE.value == "COMPLETE"
    assert Freshness.STALE.value == "STALE"


def test_infrastructure_stubs_expose_port_methods() -> None:
    from gipler_engine.contracts.ports.evidence import OperationEvidenceStore
    from gipler_engine.contracts.ports.execution import TaskExecutor
    from gipler_engine.contracts.ports.inventory import InventoryReader
    from gipler_engine.contracts.ports.persistence import WorkspaceRepository
    from gipler_engine.contracts.ports.publishing import SafePublisher
    from gipler_engine.contracts.ports.recovery import TemporaryArtifactManager
    from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader
    from gipler_engine.infrastructure.persistence.evidence_store import SqliteOperationEvidenceStore
    from gipler_engine.infrastructure.persistence.workspace_store import FileWorkspaceRepository
    from gipler_engine.infrastructure.publishing.safe_publisher import LocalSafePublisher
    from gipler_engine.infrastructure.publishing.temp_artifacts import LocalTemporaryArtifactManager
    from gipler_engine.infrastructure.runtime.task_executor import ThreadTaskExecutor

    checks = (
        (InventoryReader, LocalInventoryReader, "capture"),
        (WorkspaceRepository, FileWorkspaceRepository, "load"),
        (WorkspaceRepository, FileWorkspaceRepository, "save"),
        (SafePublisher, LocalSafePublisher, "publish"),
        (TemporaryArtifactManager, LocalTemporaryArtifactManager, "create_staging"),
        (TemporaryArtifactManager, LocalTemporaryArtifactManager, "list_residues"),
        (OperationEvidenceStore, SqliteOperationEvidenceStore, "begin_intent"),
        (OperationEvidenceStore, SqliteOperationEvidenceStore, "list_pending_reconciliation"),
        (TaskExecutor, ThreadTaskExecutor, "submit"),
        (TaskExecutor, ThreadTaskExecutor, "shutdown"),
    )
    for protocol, implementation, method in checks:
        assert method in dir(protocol)
        assert method in dir(implementation)

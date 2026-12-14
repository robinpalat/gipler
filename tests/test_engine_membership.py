"""Membership subsystem tests using isolated temporary workspaces and captures."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.structural_directories import (
    structural_directory_proposals,
)
from gipler_engine.application.analysis.membership import (
    EffectiveInventory,
    MembershipService,
)
from gipler_engine.application.workspace.service import WorkspaceService
from gipler_engine.composition.container import build_engine
from gipler_engine.contracts.commands import (
    AddReference,
    CreateWorkspace,
    ReferenceDraft,
    UpdateMembershipRules,
)
from gipler_engine.contracts.dto import CaptureRequest, MembershipRuleDTO
from gipler_engine.contracts.errors import (
    NotFound,
    StaleRevision,
    Unavailable,
    ValidationError,
)
from gipler_engine.domain.analysis.captures import (
    CaptureResult,
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.comparison.results import ComparisonOutcome
from gipler_engine.domain.inventory.entries import (
    EntryKind,
    InventoryEntry,
    ObservationState,
)
from gipler_engine.domain.inventory.values import ContentFingerprint, EntryMetadata
from gipler_engine.domain.membership.rules import MembershipDomain, MembershipRule
from gipler_engine.domain.shared.availability import RootAvailability
from gipler_engine.domain.shared.ids import ReferenceId, RevisionId, RootId
from gipler_engine.domain.shared.paths import RelativePath
from gipler_engine.infrastructure.filesystem.inventory_reader import LocalInventoryReader
from gipler_engine.infrastructure.persistence.rule_store import (
    FileMembershipRuleRepository,
)
from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)

ROOT = Path(__file__).resolve().parents[1]


def _entry(path: str, kind: EntryKind = EntryKind.FILE,
           observation: ObservationState = ObservationState.STABLE,
           fingerprint: str | None = None) -> InventoryEntry:
    content_hash = None
    if kind is EntryKind.FILE and observation is ObservationState.STABLE:
        content_hash = ContentFingerprint(
            "sha256", fingerprint or f"hash:{path}"
        )
    return InventoryEntry(
        root_id=RootId("master"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(size=len(path), mode=0o644, mtime=1.0),
        fingerprint=content_hash,
        observation=observation,
    )


def _entry_for_reference(capture: InventoryCapture, path: str) -> InventoryEntry:
    return InventoryEntry(
        root_id=capture.root_id,
        relative_path=RelativePath(path),
        kind=EntryKind.FILE,
        metadata=EntryMetadata(size=len(path), mode=0o644, mtime=1.0),
        fingerprint=ContentFingerprint("sha256", f"hash:{path}"),
    )


def _capture(
    entries: tuple[InventoryEntry, ...],
    root_id: str = "master",
    status: CaptureStatus = CaptureStatus.COMPLETE,
    availability: RootAvailability = RootAvailability.AVAILABLE,
    errors: tuple[str, ...] = (),
    revision: str = "rev-1",
    capture_id: str = "cap-1",
) -> InventoryCapture:
    result = CaptureResult(
        root_id=RootId(root_id),
        status=status,
        availability=availability,
        errors=errors,
        started_at="start",
        finished_at="end",
        capture_id=capture_id,
    )
    normalized_entries = tuple(
        InventoryEntry(
            root_id=RootId(root_id),
            relative_path=entry.relative_path,
            kind=entry.kind,
            exists=entry.exists,
            metadata=entry.metadata,
            fingerprint=entry.fingerprint,
            link_target=entry.link_target,
            observation=entry.observation,
        )
        for entry in entries
    )
    return InventoryCapture(
        root_id=RootId(root_id),
        revision_id=RevisionId(revision),
        result=result,
        entries=normalized_entries,
    )


def _rule(reference_id: str, domain: MembershipDomain, path: str) -> MembershipRule:
    return MembershipRule(
        ReferenceId(reference_id),
        domain,
        RelativePath(path),
    )


def _paths(entries: tuple[InventoryEntry, ...]) -> set[str]:
    return {entry.relative_path.value for entry in entries}


def _workspace(tmp_path: Path):
    repository = FileWorkspaceRepository(str(tmp_path / "config"))
    service = WorkspaceService(repository)
    view = service.create_workspace(CreateWorkspace(
        "Workspace",
        str(tmp_path / "master"),
        ReferenceDraft("A", str(tmp_path / "a")),
    ))
    view = service.add_reference(AddReference(
        view.workspace_id,
        view.revision_id,
        ReferenceDraft("B", str(tmp_path / "b")),
    ))
    rule_repository = FileMembershipRuleRepository(repository, view.workspace_id)
    return service, rule_repository, view


def test_master_and_reference_without_rules_keep_all_entries(tmp_path: Path) -> None:
    master = _capture((_entry("a.txt"), _entry("dir/b.txt")))
    reference = _capture((
        _entry_for_reference(_capture(()), "a.txt"),
        _entry_for_reference(_capture(()), "dir/b.txt"),
    ), root_id="reference")
    service = MembershipService(())
    effective = service.effective_inventory("A", master, reference, rules=())
    assert _paths(effective.master_entries) == {"a.txt", "dir/b.txt"}
    assert _paths(effective.reference_entries) == {"a.txt", "dir/b.txt"}
    assert effective.indeterminate_paths == ()
    assert effective.excluded_paths == ()
    assert effective.rules_revision_id == ""
    assert not hasattr(effective, "analysis_entries")
    assert effective.master_capture is master
    assert effective.reference_capture is reference


def test_i_r_file_and_directory_affect_master_scope_only(tmp_path: Path) -> None:
    master = _capture((
        _entry("a.txt"),
        _entry("vendor"),
        _entry("vendor/x.py"),
        _entry("vendor2/x.py"),
        _entry("my_vendor/x.py"),
        _entry("vendor-old/x.py"),
    ))
    reference = _capture((
        _entry_for_reference(_capture(()), "a.txt"),
        _entry_for_reference(_capture(()), "vendor/x.py"),
    ), root_id="reference")
    rules = (
        _rule("A", MembershipDomain.MASTER, "a.txt"),
        _rule("A", MembershipDomain.MASTER, "vendor"),
    )
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=rules
    )
    assert "a.txt" not in _paths(effective.master_entries)
    assert "vendor" not in _paths(effective.master_entries)
    assert "vendor/x.py" not in _paths(effective.master_entries)
    assert "vendor2/x.py" in _paths(effective.master_entries)
    assert "my_vendor/x.py" in _paths(effective.master_entries)
    assert "vendor-old/x.py" in _paths(effective.master_entries)
    assert _paths(effective.reference_entries) == {"a.txt", "vendor/x.py"}
    assert effective.indeterminate_paths == (
        RelativePath("a.txt"), RelativePath("vendor"),
    )


def test_e_r_file_and_directory_remove_paths_from_reference_side_only(tmp_path: Path) -> None:
    master = _capture((
        _entry("a.txt"),
        _entry("vendor"),
        _entry("vendor/x.py"),
        _entry("vendor2/x.py"),
    ))
    reference = _capture((
        _entry_for_reference(_capture(()), "a.txt"),
        _entry_for_reference(_capture(()), "vendor/x.py"),
        _entry_for_reference(_capture(()), "vendor2/x.py"),
    ), root_id="reference")
    rules = (
        _rule("A", MembershipDomain.REFERENCE, "a.txt"),
        _rule("A", MembershipDomain.REFERENCE, "vendor"),
    )
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=rules
    )
    assert "a.txt" in _paths(effective.master_entries)
    assert "vendor" in _paths(effective.master_entries)
    assert "vendor/x.py" in _paths(effective.master_entries)
    assert "vendor2/x.py" in _paths(effective.master_entries)
    assert "a.txt" not in _paths(effective.reference_entries)
    assert "vendor/x.py" not in _paths(effective.reference_entries)
    assert "vendor2/x.py" in _paths(effective.reference_entries)
    assert effective.excluded_paths == (
        RelativePath("a.txt"), RelativePath("vendor"),
    )


def test_e_r_reference_authority_removes_example_tree_from_reference_side_only(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("src/file.py"),
        _entry("test/unit.py"),
        _entry("tool/run.py"),
        _entry("README.md"),
    ))
    reference = _capture((
        _entry_for_reference(_capture(()), "src/file.py"),
        _entry_for_reference(_capture(()), "test/unit.py"),
        _entry_for_reference(_capture(()), "tool/run.py"),
        _entry_for_reference(_capture(()), "README.md"),
    ), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=(
            _rule("A", MembershipDomain.REFERENCE, "test"),
            _rule("A", MembershipDomain.REFERENCE, "tool"),
        )
    )
    master_paths = _paths(effective.master_entries)
    reference_paths = _paths(effective.reference_entries)
    assert master_paths == {"src/file.py", "test/unit.py", "tool/run.py", "README.md"}
    assert reference_paths == {"src/file.py", "README.md"}
    assert effective.excluded_paths == (
        RelativePath("test"), RelativePath("tool"),
    )
    assert effective.indeterminate_paths == ()


def test_e_r_does_not_modify_master_membership(tmp_path: Path) -> None:
    master = _capture((_entry("shared.txt"), _entry("master_only.txt")))
    reference = _capture((
        _entry_for_reference(_capture(()), "shared.txt"),
    ), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference,
        rules=(_rule("A", MembershipDomain.REFERENCE, "shared.txt"),),
    )
    assert _paths(effective.master_entries) == {"shared.txt", "master_only.txt"}
    assert _paths(effective.reference_entries) == set()
    assert effective.excluded_paths == (RelativePath("shared.txt"),)
    assert effective.indeterminate_paths == ()


def test_i_m_does_not_modify_reference_membership(tmp_path: Path) -> None:
    master = _capture((_entry("shared.txt"),))
    reference = _capture((
        _entry_for_reference(_capture(()), "shared.txt"),
        _entry_for_reference(_capture(()), "reference_only.txt"),
    ), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference,
        rules=(_rule("A", MembershipDomain.MASTER, "shared.txt"),),
    )
    assert _paths(effective.master_entries) == set()
    assert _paths(effective.reference_entries) == {
        "shared.txt", "reference_only.txt",
    }
    assert effective.indeterminate_paths == (RelativePath("shared.txt"),)
    assert effective.excluded_paths == ()


def test_directory_remains_structural_when_all_children_are_indeterminate(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/a.txt"),
        _entry("newdir/b.txt"),
    ))
    reference = _capture((), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=(
            _rule("A", MembershipDomain.MASTER, "newdir/a.txt"),
            _rule("A", MembershipDomain.MASTER, "newdir/b.txt"),
        )
    )
    assert _paths(effective.master_entries) == {"newdir"}
    comparisons = ComparisonService().compare_effective(effective)
    by_path = {item.relative_path.value: item for item in comparisons}
    assert by_path["newdir"].outcome is ComparisonOutcome.ONLY_MASTER
    assert "newdir/a.txt" not in by_path
    assert "newdir/b.txt" not in by_path


def test_directory_with_some_effective_children_remains_new_with_them(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/a.txt"),
        _entry("newdir/b.txt"),
    ))
    reference = _capture((), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=(
            _rule("A", MembershipDomain.MASTER, "newdir/a.txt"),
        )
    )
    assert _paths(effective.master_entries) == {"newdir", "newdir/b.txt"}
    by_path = {
        item.relative_path.value: item
        for item in ComparisonService().compare_effective(effective)
    }
    assert by_path["newdir"].outcome is ComparisonOutcome.ONLY_MASTER
    assert by_path["newdir/b.txt"].outcome is ComparisonOutcome.ONLY_MASTER
    assert "newdir/a.txt" not in by_path


def test_physically_empty_master_directory_remains_structural_new(
    tmp_path: Path,
) -> None:
    master = _capture((_entry("empty", EntryKind.DIRECTORY),))
    reference = _capture((), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=()
    )
    by_path = {
        item.relative_path.value: item
        for item in ComparisonService().compare_effective(effective)
    }
    assert by_path["empty"].outcome is ComparisonOutcome.ONLY_MASTER


def test_shared_directory_with_effective_new_child_keeps_directory_scope(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("shared", EntryKind.DIRECTORY),
        _entry("shared/new.txt"),
    ))
    reference = _capture((
        InventoryEntry(
            root_id=RootId("reference"),
            relative_path=RelativePath("shared"),
            kind=EntryKind.DIRECTORY,
            metadata=EntryMetadata(size=0, mode=0o755, mtime=1.0),
        ),
    ), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=()
    )
    by_path = {
        item.relative_path.value: item
        for item in ComparisonService().compare_effective(effective)
    }
    assert by_path["shared"].outcome is ComparisonOutcome.IDENTICAL
    assert by_path["shared/new.txt"].outcome is ComparisonOutcome.ONLY_MASTER


def test_structural_directory_proposal_requires_all_physical_files_outside_scope(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/a.sh"),
        _entry("newdir/b.sh"),
        _entry("other", EntryKind.DIRECTORY),
        _entry("other/keep.sh"),
    ))
    reference = _capture((), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=(
            _rule("A", MembershipDomain.MASTER, "newdir/a.sh"),
            _rule("A", MembershipDomain.MASTER, "newdir/b.sh"),
        )
    )
    proposals = structural_directory_proposals(effective)
    assert [item.relative_path for item in proposals] == ["newdir"]
    proposal = proposals[0]
    assert proposal.physical_file_count == 2
    assert proposal.effective_file_count == 0
    assert proposal.indeterminate_file_count == 2
    assert proposal.excluded_file_count == 0


def test_structural_directory_proposal_rejects_effective_descendants(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/excluded.sh"),
        _entry("newdir/effective.sh"),
        _entry("nested", EntryKind.DIRECTORY),
        _entry("nested/sub", EntryKind.DIRECTORY),
        _entry("nested/sub/excluded.sh"),
        _entry("nested/sub/effective.sh"),
    ))
    reference = _capture((), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=(
            _rule("A", MembershipDomain.MASTER, "newdir/excluded.sh"),
            _rule("A", MembershipDomain.MASTER, "nested/sub/excluded.sh"),
        )
    )
    assert structural_directory_proposals(effective) == ()


def test_structural_directory_proposal_skips_empty_and_referenced_directories(
    tmp_path: Path,
) -> None:
    master = _capture((
        _entry("empty", EntryKind.DIRECTORY),
        _entry("shared", EntryKind.DIRECTORY),
        _entry("shared/file.sh"),
    ))
    reference = _capture((
        InventoryEntry(
            root_id=RootId("reference"),
            relative_path=RelativePath("shared"),
            kind=EntryKind.DIRECTORY,
            metadata=EntryMetadata(size=0, mode=0o755, mtime=1.0),
        ),
    ), root_id="reference")
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=()
    )
    assert structural_directory_proposals(effective) == ()


def test_segment_boundaries_and_normalized_rules(tmp_path: Path) -> None:
    master = _capture((
        _entry("vendor"),
        _entry("vendor/file.py"),
        _entry("vendor/subdir/file.py"),
        _entry("vendor2/file.py"),
        _entry("my_vendor/file.py"),
        _entry("vendor-old/file.py"),
    ))
    reference = _capture((), root_id="reference")
    rules = (
        _rule("A", MembershipDomain.MASTER, "./vendor//"),
    )
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=rules
    )
    assert _paths(effective.master_entries) == {
        "vendor2/file.py", "my_vendor/file.py", "vendor-old/file.py",
    }
    assert effective.indeterminate_paths == (RelativePath("vendor"),)


def test_rules_are_independent_between_references_and_same_path_can_differ(tmp_path: Path) -> None:
    master = _capture((
        _entry("shared.txt"),
        _entry("only-a.txt"),
        _entry("only-b.txt"),
    ))
    reference_a = _capture((_entry_for_reference(_capture(()), "shared.txt"),), root_id="a")
    reference_b = _capture((_entry_for_reference(_capture(()), "shared.txt"),), root_id="b")
    rules = (
        _rule("A", MembershipDomain.MASTER, "shared.txt"),
        _rule("A", MembershipDomain.MASTER, "only-a.txt"),
        _rule("B", MembershipDomain.MASTER, "only-b.txt"),
    )
    service = MembershipService(())
    effective_a = service.effective_inventory("A", master, reference_a, rules=rules)
    effective_b = service.effective_inventory("B", master, reference_b, rules=rules)
    assert _paths(effective_a.master_entries) == {"only-b.txt"}
    assert _paths(effective_b.master_entries) == {"shared.txt", "only-a.txt"}
    assert "shared.txt" not in _paths(effective_a.master_entries)
    assert "shared.txt" in _paths(effective_b.master_entries)


def test_nested_rules_are_independent_in_domain_evaluation(tmp_path: Path) -> None:
    master = _capture((_entry("docs"), _entry("docs/special"), _entry("docs/other")))
    reference = _capture((), root_id="reference")
    service = MembershipService(())
    effective = service.effective_inventory("A", master, reference, rules=(
        _rule("A", MembershipDomain.MASTER, "docs"),
        _rule("A", MembershipDomain.MASTER, "docs/special"),
    ))
    assert "docs" not in _paths(effective.master_entries)
    assert "docs/special" not in _paths(effective.master_entries)
    assert "docs/other" not in _paths(effective.master_entries)


def test_persisted_rule_replacement_preserves_child_and_detects_stale_revision(tmp_path: Path) -> None:
    workspace_service, rule_repository, view = _workspace(tmp_path)
    membership = MembershipService(rule_repository, view.workspace_id)
    reference_id = view.references[0].reference_id
    first = workspace_service.update_membership_rules(UpdateMembershipRules(
        view.workspace_id,
        reference_id,
        view.revision_id,
        (("MASTER", "docs"), ("MASTER", "docs/special")),
    ))
    assert first.revision_id != view.revision_id
    rules = membership.rules_for(reference_id)
    assert {rule.relative_path.value for rule in rules} == {"docs", "docs/special"}

    second = workspace_service.update_membership_rules(UpdateMembershipRules(
        view.workspace_id,
        reference_id,
        first.revision_id,
        (("MASTER", "docs/special"),),
    ))
    assert second.revision_id != first.revision_id
    rules = membership.rules_for(reference_id)
    assert {rule.relative_path.value for rule in rules} == {"docs/special"}
    assert membership.indeterminate_paths(reference_id) == (RelativePath("docs/special"),)

    master = _capture((_entry("docs/other"), _entry("docs/special"), _entry("other")))
    reference = _capture((), root_id="reference")
    effective = membership.effective_inventory(reference_id, master, reference)
    assert _paths(effective.master_entries) == {"docs/other", "other"}
    assert effective.workspace_id == view.workspace_id
    assert effective.rules_revision_id == second.revision_id
    assert effective.indeterminate_paths == (RelativePath("docs/special"),)

    with pytest.raises(StaleRevision):
        workspace_service.update_membership_rules(UpdateMembershipRules(
            view.workspace_id,
            reference_id,
            first.revision_id,
            (),
        ))


def test_latent_rules_are_retained_without_creating_entries(tmp_path: Path) -> None:
    master = _capture((_entry("present.txt"),))
    reference = _capture((), root_id="reference")
    rules = (_rule("A", MembershipDomain.MASTER, "missing/path"),)
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=rules
    )
    assert _paths(effective.master_entries) == {"present.txt"}
    assert effective.indeterminate_paths == (RelativePath("missing/path"),)
    assert effective.indeterminate_paths[0].value == "missing/path"


def test_rename_does_not_transfer_rules(tmp_path: Path) -> None:
    master = _capture((_entry("new-name.txt"),))
    reference = _capture((), root_id="reference")
    rules = (_rule("A", MembershipDomain.MASTER, "old-name.txt"),)
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=rules
    )
    assert _paths(effective.master_entries) == {"new-name.txt"}
    assert effective.indeterminate_paths == (RelativePath("old-name.txt"),)


def test_original_captures_and_entry_data_remain_unchanged(tmp_path: Path) -> None:
    master_entries = (
        _entry("a.txt", fingerprint="hash-a"),
        _entry("vendor/file.py"),
        _entry("error.txt", observation=ObservationState.ERROR, fingerprint=None),
    )
    reference_entries = (_entry_for_reference(_capture(()), "a.txt"),)
    master = _capture(master_entries)
    reference = _capture(reference_entries, root_id="reference")
    before_master = master.entries
    before_reference = reference.entries
    before_master_result = master.result
    before_reference_result = reference.result
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=(
            _rule("A", MembershipDomain.MASTER, "vendor"),
            _rule("A", MembershipDomain.REFERENCE, "vendor"),
        )
    )
    assert master.entries == before_master
    assert reference.entries == before_reference
    assert master.result == before_master_result
    assert reference.result == before_reference_result
    assert master.capture_id == "cap-1"
    assert reference.capture_id == "cap-1"
    assert all(
        any(entry is original for original in before_master)
        for entry in effective.master_entries
    )
    assert effective.master_entries[0].fingerprint is not None
    assert effective.master_entries[0].metadata == master_entries[0].metadata


def test_real_physical_captures_are_filtered_without_mutation(tmp_path: Path) -> None:
    master_root = tmp_path / "master-root"
    reference_root = tmp_path / "reference-root"
    (master_root / "vendor").mkdir(parents=True)
    (master_root / "src").mkdir()
    (master_root / "vendor" / "x.py").write_text("x", encoding="utf-8")
    (master_root / "src" / "a.py").write_text("a", encoding="utf-8")
    (reference_root / "vendor").mkdir(parents=True)
    (reference_root / "src").mkdir()
    (reference_root / "vendor" / "x.py").write_text("x", encoding="utf-8")
    (reference_root / "src" / "a.py").write_text("a", encoding="utf-8")
    reader = LocalInventoryReader()
    from gipler_engine.application.analysis.capture import InventoryCaptureService
    master_capture = InventoryCaptureService(reader).capture(
        CaptureRequest("master", str(master_root), "rev-1")
    )
    reference_capture = InventoryCaptureService(reader).capture(
        CaptureRequest("reference", str(reference_root), "rev-1")
    )
    original_master = master_capture.entries
    original_reference = reference_capture.entries
    effective = MembershipService(()).effective_inventory(
        "A", master_capture, reference_capture,
        rules=(_rule("A", MembershipDomain.MASTER, "vendor"),),
    )
    assert _paths(effective.master_entries) == {"src", "src/a.py"}
    assert _paths(effective.reference_entries) == {"src", "src/a.py", "vendor", "vendor/x.py"}
    assert master_capture.entries == original_master
    assert reference_capture.entries == original_reference
    assert effective.master_entries[1].fingerprint is not None
    originals = {entry.relative_path.value: entry for entry in original_master}
    assert all(
        entry is originals[entry.relative_path.value]
        for entry in effective.master_entries
    )


def test_partial_and_invalid_captures_preserve_errors_and_do_not_become_valid(tmp_path: Path) -> None:
    master = _capture(
        (_entry("a.txt"),),
        status=CaptureStatus.PARTIAL,
        availability=RootAvailability.PARTIALLY_READABLE,
        errors=("READ_ERROR:a.txt",),
    )
    reference = _capture(
        (_entry_for_reference(_capture(()), "a.txt"),),
        root_id="reference",
        status=CaptureStatus.INVALID,
        availability=RootAvailability.INACCESSIBLE,
        errors=("ROOT_INACCESSIBLE:/reference",),
    )
    effective = MembershipService(()).effective_inventory(
        "A", master, reference, rules=()
    )
    assert effective.master_status is CaptureStatus.PARTIAL
    assert effective.reference_status is CaptureStatus.INVALID
    assert effective.validity is CaptureStatus.INVALID
    assert effective.valid is False
    assert effective.master_capture.result.errors == ("READ_ERROR:a.txt",)
    assert effective.reference_capture.result.errors == ("ROOT_INACCESSIBLE:/reference",)
    assert effective.reference_entries == ()


def test_multiple_references_are_processed_independently(tmp_path: Path) -> None:
    master = _capture((_entry("a.txt"), _entry("b.txt")))
    references = {
        "A": _capture((_entry_for_reference(_capture(()), "a.txt"),), root_id="a"),
        "B": _capture((_entry_for_reference(_capture(()), "b.txt"),), root_id="b"),
    }
    service = MembershipService((
        _rule("A", MembershipDomain.MASTER, "a.txt"),
        _rule("B", MembershipDomain.REFERENCE, "b.txt"),
    ))
    effective = service.effective_inventories(("A", "B"), master, references)
    assert len(effective) == 2
    assert _paths(effective[0].master_entries) == {"b.txt"}
    assert _paths(effective[1].master_entries) == {"a.txt", "b.txt"}
    assert _paths(effective[1].reference_entries) == set()


def test_rule_replacement_normalizes_and_lists_paths(tmp_path: Path) -> None:
    workspace_service, rule_repository, view = _workspace(tmp_path)
    membership = MembershipService(rule_repository, view.workspace_id)
    reference_id = view.references[0].reference_id
    result = workspace_service.update_membership_rules(UpdateMembershipRules(
        view.workspace_id,
        reference_id,
        view.revision_id,
        (("MASTER", "./vendor//lib"), ("REFERENCE", "docs")),
    ))
    rule_set = membership.rule_set(reference_id)
    assert rule_set.revision_id == result.revision_id
    assert {item.relative_path for item in rule_set.rules} == {"vendor/lib", "docs"}
    assert membership.indeterminate_paths(reference_id) == (
        RelativePath("vendor/lib"),
    )
    assert membership.excluded_paths(reference_id) == (RelativePath("docs"),)


def test_workspaces_are_isolated_and_cross_access_is_rejected(tmp_path: Path) -> None:
    workspace_one, repo_one, view_one = _workspace(tmp_path / "one")
    workspace_two, repo_two, view_two = _workspace(tmp_path / "two")
    ref_one = view_one.references[0].reference_id
    ref_two = view_two.references[0].reference_id
    service_one = MembershipService(repo_one, view_one.workspace_id)
    service_two = MembershipService(repo_two, view_two.workspace_id)

    workspace_one.update_membership_rules(UpdateMembershipRules(
        view_one.workspace_id, ref_one, view_one.revision_id,
        (("MASTER", "one.txt"),),
    ))
    workspace_two.update_membership_rules(UpdateMembershipRules(
        view_two.workspace_id, ref_two, view_two.revision_id,
        (("MASTER", "two.txt"),),
    ))

    assert [path.value for path in service_one.indeterminate_paths(ref_one)] == ["one.txt"]
    assert [path.value for path in service_two.indeterminate_paths(ref_two)] == ["two.txt"]
    with pytest.raises(NotFound):
        service_one.rules_for(ref_two)
    with pytest.raises(ValidationError):
        MembershipService(repo_one, view_two.workspace_id)


def test_rule_change_during_effective_calculation_is_rejected(tmp_path: Path) -> None:
    _, base_repository, view = _workspace(tmp_path)
    reference_id = view.references[0].reference_id
    base_repository.replace(
        reference_id,
        (MembershipRuleDTO(reference_id, "MASTER", "old.txt"),),
        view.revision_id,
    )

    class MutatingRepository:
        def __init__(self) -> None:
            self.workspace_id = base_repository.workspace_id
            self.calls = 0
            self.first_revision = ""

        def list(self, requested_reference_id: str):
            self.calls += 1
            if self.calls == 1:
                rule_set = base_repository.list(requested_reference_id)
                self.first_revision = rule_set.revision_id
                return rule_set
            if self.calls == 2:
                base_repository.replace(
                    requested_reference_id,
                    (MembershipRuleDTO(requested_reference_id, "MASTER", "new.txt"),),
                    self.first_revision,
                )
            return base_repository.list(requested_reference_id)

        def replace(self, requested_reference_id: str, rules, expected_revision=None):
            return base_repository.replace(requested_reference_id, rules, expected_revision)

    service = MembershipService(MutatingRepository(), view.workspace_id)
    master = _capture((_entry("old.txt"),))
    reference = _capture((), root_id="reference")
    with pytest.raises(StaleRevision):
        service.effective_inventory(reference_id, master, reference)


def test_membership_service_exposes_reads_without_direct_mutation(
    tmp_path: Path,
) -> None:
    _, rule_repository, view = _workspace(tmp_path)
    membership = MembershipService(rule_repository, view.workspace_id)
    assert hasattr(membership, "rules_for")
    assert hasattr(membership, "rule_set")
    assert not hasattr(membership, "replace_rules")
    assert not hasattr(MembershipService, "replace_rules")


def test_composition_wires_membership_service_for_a_workspace(tmp_path: Path) -> None:
    _, _, view = _workspace(tmp_path)
    container = build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
    )
    try:
        assert isinstance(container.membership, MembershipService)
        assert container.membership.workspace_id == view.workspace_id
        assert not hasattr(container, "rule_store")
        assert not hasattr(container.membership, "replace_rules")
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_canonical_membership_mutation_rejected_after_admissions_close(
    tmp_path: Path,
) -> None:
    _, _, view = _workspace(tmp_path)
    container = build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
    )
    try:
        container.sync_operations.close_admissions()
        with pytest.raises(Unavailable):
            container.facade.update_membership_rules(UpdateMembershipRules(
                view.workspace_id,
                view.references[0].reference_id,
                view.revision_id,
                (("MASTER", "late.txt"),),
            ))
    finally:
        container.shutdown(timeout_seconds=0.1)


def test_no_rule_write_surface_after_shutdown(tmp_path: Path) -> None:
    _, _, view = _workspace(tmp_path)
    container = build_engine(
        str(tmp_path / "config"), str(tmp_path / "evidence.sqlite"),
        view.workspace_id,
    )
    container.shutdown(timeout_seconds=1.0)
    assert not hasattr(container, "rule_store")
    assert not hasattr(container.membership, "replace_rules")
    with pytest.raises(Unavailable):
        container.facade.update_membership_rules(UpdateMembershipRules(
            view.workspace_id,
            view.references[0].reference_id,
            view.revision_id,
            (("MASTER", "after-shutdown.txt"),),
        ))


def test_production_packages_do_not_import_test_bootstrap_helper() -> None:
    for root in (ROOT / "gipler", ROOT / "gipler_engine"):
        for path in root.rglob("*.py"):
            imports = _imports(path)
            assert not any(
                name.endswith("profile_bridge")
                or name.endswith("engine_workspace_bootstrap")
                for name in imports
            ), path


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module)
    return found


def test_membership_architecture_boundaries() -> None:
    membership_files = [
        ROOT / "gipler_engine" / "application" / "analysis" / "membership.py",
        ROOT / "gipler_engine" / "domain" / "membership" / "rules.py",
        ROOT / "gipler_engine" / "domain" / "membership" / "evaluator.py",
    ]
    forbidden = {
        "gipler_engine.infrastructure",
        "gipler_engine.domain.comparison",
        "gipler_engine.domain.operations",
        "gipler_engine.domain.diagnosis",
        "gipler_engine.domain.relevance",
        "PySide6",
        "PyQt5",
        "PyQt6",
    }
    for path in membership_files:
        for imported in _imports(path):
            assert not imported.startswith("gipler."), f"{path}: legacy import {imported}"
            assert not any(imported == item or imported.startswith(item + ".")
                           for item in forbidden), f"{path}: forbidden import {imported}"

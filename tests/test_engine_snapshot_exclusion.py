"""A.9.3.6 hierarchical snapshot exclusion proposals."""
from __future__ import annotations

from types import SimpleNamespace

from gipler_engine.application.analysis.comparison import ComparisonService
from gipler_engine.application.analysis.membership import MembershipService
from gipler_engine.application.psr.exclusion import (
    build_snapshot_exclusion_proposal,
)
from gipler_engine.contracts.read_models import EntryView
from gipler_engine.domain.analysis.captures import (
    CaptureResult,
    CaptureStatus,
    InventoryCapture,
)
from gipler_engine.domain.inventory.entries import EntryKind, InventoryEntry
from gipler_engine.domain.inventory.values import ContentFingerprint, EntryMetadata
from gipler_engine.domain.membership.rules import MembershipDomain, MembershipRule
from gipler_engine.domain.shared.ids import ReferenceId, RevisionId, RootId
from gipler_engine.domain.shared.paths import RelativePath


def _entry(path: str, kind: EntryKind = EntryKind.FILE) -> InventoryEntry:
    fingerprint = None
    if kind is EntryKind.FILE:
        fingerprint = ContentFingerprint("sha256", f"hash:{path}")
    return InventoryEntry(
        root_id=RootId("master"),
        relative_path=RelativePath(path),
        kind=kind,
        metadata=EntryMetadata(size=len(path), mode=0o644, mtime=1.0),
        fingerprint=fingerprint,
    )


def _capture(entries, root_id: str = "master") -> InventoryCapture:
    result = CaptureResult(
        root_id=RootId(root_id),
        status=CaptureStatus.COMPLETE,
        started_at="start",
        finished_at="end",
        capture_id=f"cap-{root_id}",
    )
    return InventoryCapture(
        root_id=RootId(root_id),
        revision_id=RevisionId("rev-1"),
        result=result,
        entries=tuple(
            InventoryEntry(
                root_id=RootId(root_id),
                relative_path=entry.relative_path,
                kind=entry.kind,
                metadata=entry.metadata,
                fingerprint=entry.fingerprint,
                observation=entry.observation,
            )
            for entry in entries
        ),
    )


def _view(path: str, kind: str = "FILE", comparison: str = "ONLY_MASTER") -> EntryView:
    return EntryView(
        reference_id="A",
        relative_path=path,
        kind=kind,
        present_in_master=True,
        present_in_reference=comparison != "ONLY_MASTER",
        comparison=comparison,
        left_kind=kind,
    )


def _snapshot(*paths: str):
    return SimpleNamespace(
        snapshot_id="snap-1",
        root_path="/master",
        manifest_digest="digest-1",
        entries=tuple(
            SimpleNamespace(relative_path=path, kind="FILE")
            for path in paths
        ),
    )


def _proposal(
    master_entries,
    reference_entries=(),
    snapshot_paths=(),
    rules=(),
    entry_views=None,
):
    master = _capture(master_entries)
    reference = _capture(reference_entries, root_id="A")
    service = MembershipService(())
    effective = service.effective_inventory(
        "A", master, reference, rules=tuple(rules)
    )
    views = entry_views
    if views is None:
        # The proposal consumes the entries presented by the comparison layer
        # (as get_snapshot_exclusion_proposal does), not the raw capture.
        kinds = {
            entry.relative_path.value: entry.kind.value
            for entry in master.entries
        }
        views = tuple(
            _view(
                result.relative_path.value,
                kinds.get(result.relative_path.value, "FILE"),
                comparison=result.outcome.value,
            )
            for result in ComparisonService().compare_effective(effective)
        )
    proposal = build_snapshot_exclusion_proposal(
        effective,
        _snapshot(*snapshot_paths),
        views,
        service,
        rules=rules,
    )
    return proposal, effective, service


def test_files_and_nested_directories_are_proposed_together() -> None:
    proposal, effective, service = _proposal((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/sub", EntryKind.DIRECTORY),
        _entry("newdir/sub/a.sh"),
        _entry("newdir/sub/b.sh"),
        _entry("keep", EntryKind.DIRECTORY),
        _entry("keep/keep.sh"),
    ), snapshot_paths=("keep/keep.sh",))
    assert proposal.file_candidates == (
        "newdir/sub/a.sh", "newdir/sub/b.sh",
    )
    assert proposal.directory_candidates == ("newdir", "newdir/sub")
    newdir = proposal.nodes[0]
    assert newdir.relative_path == "newdir"
    assert newdir.is_candidate is True
    assert newdir.dependency_file_paths == (
        "newdir/sub/a.sh", "newdir/sub/b.sh",
    )
    assert newdir.children[0].is_candidate is True


def test_snapshot_directory_and_descendant_prevent_directory_proposal() -> None:
    proposal, effective, service = _proposal((
        _entry("present", EntryKind.DIRECTORY),
        _entry("present/file.txt"),
    ), snapshot_paths=("present/file.txt",))
    assert proposal.file_candidates == ()
    assert proposal.directory_candidates == ()


def test_absent_dir_with_snapshot_descendant_can_still_have_file_candidate() -> None:
    proposal, effective, service = _proposal((
        _entry("mixed", EntryKind.DIRECTORY),
        _entry("mixed/present.txt"),
        _entry("mixed/new.txt"),
    ), snapshot_paths=("mixed/present.txt",))
    assert proposal.file_candidates == ("mixed/new.txt",)
    assert proposal.directory_candidates == ()
    mixed = next(node for node in proposal.nodes if node.relative_path == "mixed")
    assert mixed.is_candidate is False
    assert mixed.children[0].relative_path == "mixed/new.txt"


def test_empty_and_effective_empty_child_directories_are_preserved() -> None:
    proposal, effective, service = _proposal((
        _entry("empty", EntryKind.DIRECTORY),
        _entry("outer", EntryKind.DIRECTORY),
        _entry("outer/a.txt"),
        _entry("outer/empty-child", EntryKind.DIRECTORY),
    ))
    assert proposal.file_candidates == ("outer/a.txt",)
    assert proposal.directory_candidates == ()
    assert "empty" not in {node.relative_path for node in proposal.nodes}


def test_existing_rules_and_latent_rules_are_reused_without_mutation() -> None:
    rules = (
        MembershipRule(ReferenceId("A"), MembershipDomain.MASTER, RelativePath("newdir/a.sh")),
        MembershipRule(ReferenceId("A"), MembershipDomain.MASTER, RelativePath("missing/path")),
    )
    proposal, effective, service = _proposal((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/a.sh"),
        _entry("newdir/b.sh"),
    ), rules=rules)
    assert proposal.file_candidates == ("newdir/b.sh",)
    assert proposal.directory_candidates == ("newdir",)
    assert ("MASTER", "missing/path") not in {
        ("MASTER", item) for item in proposal.file_candidates
    }


def test_e_r_excludes_physical_files_from_proposal() -> None:
    rules = (
        MembershipRule(ReferenceId("A"), MembershipDomain.REFERENCE, RelativePath("inside")),
    )
    proposal, effective, service = _proposal((
        _entry("inside", EntryKind.DIRECTORY),
        _entry("inside/a.txt"),
        _entry("outside", EntryKind.DIRECTORY),
        _entry("outside/b.txt"),
    ), rules=rules)
    assert proposal.file_candidates == ("outside/b.txt",)
    assert proposal.directory_candidates == ("outside",)
    # E_R stays exclusive to the reference inventory: the master entry is not
    # removed there, it is only absent from the presented comparison entries.
    assert "inside/a.txt" in {
        entry.relative_path.value for entry in effective.master_entries
    }


def test_symlink_is_not_traversed_or_proposed_as_file() -> None:
    proposal, effective, service = _proposal((
        _entry("link", EntryKind.SYMLINK),
        _entry("dir", EntryKind.DIRECTORY),
        _entry("dir/file.txt"),
    ), snapshot_paths=("dir/file.txt",))
    assert "link" not in proposal.file_candidates
    assert proposal.directory_candidates == ()


def test_segment_boundaries_are_respected() -> None:
    proposal, effective, service = _proposal((
        _entry("foo", EntryKind.DIRECTORY),
        _entry("foo/a.txt"),
        _entry("foobar", EntryKind.DIRECTORY),
        _entry("foobar/b.txt"),
    ), snapshot_paths=("foo/a.txt",))
    assert proposal.file_candidates == ("foobar/b.txt",)
    assert proposal.directory_candidates == ("foobar",)


def test_common_prefix_parent_is_not_treated_as_ancestor() -> None:
    proposal, effective, service = _proposal((
        _entry("foo", EntryKind.DIRECTORY),
        _entry("foo/a.txt"),
        _entry("foo/bar", EntryKind.DIRECTORY),
        _entry("foo/bar/b.txt"),
        _entry("foo/barbaz.txt"),
    ), snapshot_paths=("foo/a.txt", "foo/barbaz.txt"))
    assert proposal.file_candidates == ("foo/bar/b.txt",)
    assert proposal.directory_candidates == ("foo/bar",)
    assert "foo" not in proposal.directory_candidates


def test_file_present_in_snapshot_is_not_candidate_even_with_different_hash() -> None:
    proposal, _effective, _service = _proposal((
        _entry("same.txt"),
    ), snapshot_paths=("same.txt",))
    assert proposal.file_candidates == ()
    assert proposal.directory_candidates == ()


def test_non_only_master_file_keeps_directory_out_of_proposal() -> None:
    proposal, _effective, _service = _proposal((
        _entry("mixed", EntryKind.DIRECTORY),
        _entry("mixed/new.txt"),
        _entry("mixed/changed.txt"),
    ), reference_entries=(_entry("mixed/changed.txt"),), entry_views=(
        _view("mixed/new.txt"),
        _view("mixed/changed.txt", comparison="CONTENT_DIFFERENT"),
    ))
    assert proposal.file_candidates == ("mixed/new.txt",)
    assert proposal.directory_candidates == ()


def test_proposal_does_not_persist_hypothetical_rules() -> None:
    proposal, effective, service = _proposal((
        _entry("newdir", EntryKind.DIRECTORY),
        _entry("newdir/a.txt"),
    ))
    assert proposal.directory_candidates == ("newdir",)
    assert service.rules_for("A") == ()
    assert effective.indeterminate_paths == ()

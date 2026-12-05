"""Regression coverage for the retained internal structural proposal service."""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from .test_gui_psr_acceptance import _activate, _close, _wait_engine
from gipler.gui.structural_directory_dialog import StructuralDirectoryDialog


def _setup_structural(tmp_path: Path):
    window, patcher, container = _activate(tmp_path)
    master = Path(window.profile.work_dir)
    (master / "newdir").mkdir()
    (master / "newdir" / "a.sh").write_text("a", encoding="utf-8")
    (master / "newdir" / "b.sh").write_text("b", encoding="utf-8")
    (master / "keep").mkdir()
    (master / "keep" / "keep.sh").write_text("keep", encoding="utf-8")
    adapter = window._workspace_adapter
    adapter.add_membership_rule("principal", "MASTER", "newdir/a.sh")
    adapter.add_membership_rule("principal", "MASTER", "newdir/b.sh")
    window._start_engine_analysis()
    _wait_engine(window)
    return window, patcher, container, master


def test_structural_directory_service_remains_internal_and_snapshot_free(
    tmp_path: Path,
) -> None:
    window, patcher, container, _master = _setup_structural(tmp_path)
    try:
        proposals = container.facade.get_structural_directory_proposals(
            window._engine_result.analysis_id,
            window._engine_result.reference_id,
        )
        assert [item.relative_path for item in proposals] == ["newdir"]
        assert proposals[0].physical_file_count == 2
        assert proposals[0].effective_file_count == 0
        assert proposals[0].indeterminate_file_count == 2
        assert not hasattr(window, "exclude_structural_action")
    finally:
        _close(window, patcher, container)


def test_structural_directory_dialog_shows_exact_preview_and_single_selection() -> None:
    from gipler_engine.contracts.read_models import StructuralDirectoryProposalView
    proposal = StructuralDirectoryProposalView(
        relative_path="newdir",
        physical_file_count=3,
        effective_file_count=0,
        indeterminate_file_count=2,
        excluded_file_count=1,
        membership_rule_paths=("newdir/a.sh", "newdir/b.sh"),
    )
    dialog = StructuralDirectoryDialog("Reference", (proposal,))
    try:
        assert dialog.apply_button.isEnabled() is False
        dialog.list.setCurrentRow(0)
        assert dialog.selected_proposal() is proposal
        text = dialog.details.text()
        assert "Archivos físicos: 3" in text
        assert "Archivos efectivos: 0" in text
        assert "newdir/a.sh" in text
        assert dialog.apply_button.isEnabled() is True
    finally:
        dialog.close()

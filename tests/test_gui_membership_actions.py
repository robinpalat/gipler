"""GUI membership actions by entry origin.

Exclusive master entries offer ``Marcar como indeterminado`` (I_M) and never
``Excluir`` (E_R); reference entries keep ``Excluir``; shared entries offer
neither. Decisions persist in the workspace configuration.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from gipler_engine.infrastructure.persistence.workspace_store import (
    FileWorkspaceRepository,
)

from tests.test_gui_engine_main_flow import (
    _container,
    _proxy_index,
    _wait_engine,
    _window,
)

app = QApplication.instance() or QApplication([])


def _home_item(window, path: str):
    window.inicio_panel.view_selector.setCurrentIndex(
        window.inicio_panel.view_selector.findData("todo")
    )
    for index in range(window.inicio_panel.list.count()):
        item = window.inicio_panel.list.item(index)
        target = item.data(Qt.ItemDataRole.UserRole)
        if target is not None and getattr(target, "path", None) == path:
            return item
    raise AssertionError(f"home row not found: {path}")


def _home_menu(window, path: str):
    item = _home_item(window, path)
    menu = window.inicio_panel.context_menu_for(item)
    assert menu is not None
    return menu


def _action_texts(menu) -> set[str]:
    return {action.text() for action in menu.actions()}


def _trigger(menu, text: str) -> None:
    action = next(action for action in menu.actions() if action.text() == text)
    action.trigger()


def _rules(window, reference_id: str = "principal") -> set[tuple[str, str]]:
    return set(window._workspace_adapter.membership_rules(reference_id))


def _persisted_rules(window, tmp_path: Path) -> set[tuple[str, str]]:
    config = FileWorkspaceRepository(str(tmp_path / "engine-config")).load(
        window.profile.id
    )
    return {
        (rule.domain, rule.relative_path)
        for rule in config.rules
        if rule.reference_id == "principal"
    }


def test_master_only_file_offers_indeterminate_not_exclusion(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        (master / "only_master.txt").write_text("m", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        menu = _home_menu(window, "only_master.txt")
        texts = _action_texts(menu)
        assert "Marcar como indeterminado" in texts
        assert "Excluir" not in texts
        _trigger(menu, "Marcar como indeterminado")
        _wait_engine(window, "principal")

        rules = _rules(window)
        assert ("MASTER", "only_master.txt") in rules
        assert not any(domain == "REFERENCE" for domain, _ in rules)
        assert ("MASTER", "only_master.txt") in _persisted_rules(window, tmp_path)
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_master_only_directory_propagates_to_descendants(
    tmp_path: Path,
) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        (master / "newdir" / "nested").mkdir(parents=True)
        (master / "newdir" / "a.txt").write_text("a", encoding="utf-8")
        (master / "newdir" / "nested" / "b.txt").write_text("b", encoding="utf-8")
        (master / "keep.txt").write_text("k", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        menu = _home_menu(window, "newdir")
        texts = _action_texts(menu)
        assert "Marcar como indeterminado" in texts
        assert "Excluir" not in texts
        _trigger(menu, "Marcar como indeterminado")
        _wait_engine(window, "principal")

        rules = _rules(window)
        assert ("MASTER", "newdir") in rules
        assert not any(domain == "REFERENCE" for domain, _ in rules)
        remaining = {row.path for row in window.rows}
        assert not any(path.startswith("newdir") for path in remaining)
        assert "keep.txt" in remaining
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_reference_only_entries_keep_exclusion(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        reference = Path(window.profile.sources[0].root)
        (reference / "refdir").mkdir()
        (reference / "refdir" / "x.txt").write_text("x", encoding="utf-8")
        (reference / "only_ref.txt").write_text("r", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        for path in ("only_ref.txt", "refdir"):
            menu = _home_menu(window, path)
            texts = _action_texts(menu)
            assert "Excluir" in texts, path
            assert "Marcar como indeterminado" not in texts, path
            _trigger(menu, "Excluir")
            _wait_engine(window, "principal")

        rules = _rules(window)
        assert ("REFERENCE", "only_ref.txt") in rules
        assert ("REFERENCE", "refdir") in rules
        assert not any(domain == "MASTER" for domain, _ in rules)
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_shared_entry_offers_no_membership_action(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "shared.txt").write_text("master", encoding="utf-8")
        (reference / "shared.txt").write_text("reference", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        menu = _home_menu(window, "shared.txt")
        texts = _action_texts(menu)
        assert "Excluir" not in texts
        assert "Marcar como indeterminado" not in texts
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_panels_apply_the_same_origin_criteria(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    try:
        master = Path(window.profile.work_dir)
        reference = Path(window.profile.sources[0].root)
        (master / "master_only.txt").write_text("m", encoding="utf-8")
        (reference / "reference_only.txt").write_text("r", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        index = _proxy_index(window, window.dev_panel, "master_only.txt")
        assert index.isValid()
        menu = window.dev_panel._context_menu_for_index(index)
        texts = _action_texts(menu)
        assert "Marcar como indeterminado" in texts
        assert "Excluir" not in texts

        index = _proxy_index(window, window.dest_panel, "reference_only.txt")
        assert index.isValid()
        menu = window.dest_panel._context_menu_for_index(index)
        texts = _action_texts(menu)
        assert "Excluir" in texts
        assert "Marcar como indeterminado" not in texts
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()


def test_indeterminate_rule_survives_restart(tmp_path: Path) -> None:
    window, patcher = _window(tmp_path, [
        {"id": "principal", "name": "Principal", "files": {}},
    ])
    container = None
    workspace_id = None
    try:
        master = Path(window.profile.work_dir)
        (master / "restart_dir").mkdir()
        (master / "restart_dir" / "f.txt").write_text("f", encoding="utf-8")
        container = _container(tmp_path, window.profile)
        workspace_id = window.profile.id
        window._activate_engine_container(container)
        _wait_engine(window, "principal")

        menu = _home_menu(window, "restart_dir")
        _trigger(menu, "Marcar como indeterminado")
        _wait_engine(window, "principal")
    finally:
        if container is not None:
            container.shutdown(timeout_seconds=1.0)
        patcher.stop()
        window.close()

    from gipler_engine.composition.container import build_engine

    restarted = build_engine(
        str(tmp_path / "engine-config"),
        str(tmp_path / "evidence.sqlite"),
        workspace_id,
    )
    try:
        view = restarted.facade.open_workspace(
            __import__(
                "gipler_engine.contracts.commands", fromlist=["OpenWorkspace"]
            ).OpenWorkspace(workspace_id)
        )
        rules = {
            (rule.domain, rule.relative_path)
            for rule in view.rules
            if rule.reference_id == "principal"
        }
        assert ("MASTER", "restart_dir") in rules
        assert not any(domain == "REFERENCE" for domain, _ in rules)
    finally:
        restarted.shutdown(timeout_seconds=1.0)

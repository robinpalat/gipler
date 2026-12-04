"""Engine-first Reference mutation with an explicit legacy projection."""
from __future__ import annotations

import os

from gipler.profile import Profile, Source, save_profile
from gipler_engine.contracts.commands import (
    ReferenceChanges,
    ReferenceDraft,
)
from gipler_engine.contracts.dto import InitialScopeDTO
from gipler_engine.contracts.errors import NotFound


def reference_capabilities(source: Source) -> tuple[str, ...]:
    """Project profile flags to canonical engine Reference capabilities."""
    capabilities = []
    if source.acts_as_recognizer:
        capabilities.append("recognizer")
    if source.acts_as_destination:
        capabilities.append("destination")
    if source.sync_enabled:
        capabilities.append("sync")
    return tuple(capabilities)


def synchronize_reference_capabilities(adapter, profile: Profile) -> int:
    """Idempotently align existing References with current profile flags.

    Only capabilities are changed. Roots, sync destinations, names, enabled
    state and membership rules are preserved.
    """
    view = adapter.view or adapter.refresh()
    by_id = {item.reference_id: item for item in view.references}
    updated = 0
    for source in profile.sources:
        reference = by_id.get(source.id)
        if reference is None:
            continue
        desired = reference_capabilities(source)
        if tuple(reference.capabilities) == desired:
            continue
        view = adapter.update_reference(
            source.id,
            ReferenceChanges(capabilities=desired),
        )
        by_id = {item.reference_id: item for item in view.references}
        updated += 1
    return updated


class ReferenceProjectionError(RuntimeError):
    """The engine changed but the legacy projection could not be persisted."""

    def __init__(self, workspace_view, message: str) -> None:
        super().__init__(message)
        self.workspace_view = workspace_view


class ReferenceLifecycleController:
    """Apply Reference mutations to the engine first, then project to legacy."""

    def __init__(self, adapter, profile: Profile, save=None) -> None:
        self.adapter = adapter
        self.profile = profile
        self._save = save or save_profile

    @property
    def workspace_view(self):
        return self.adapter.view or self.adapter.refresh()

    def has_reference(self, reference_id: str) -> bool:
        return self.adapter.has_reference(reference_id)

    def add_source(self, source: Source) -> Source:
        self._validate_source(source)
        source.order = self.profile.next_source_order()
        self.adapter.add_reference(self._draft(source))
        try:
            self.profile.add_source(source)
        except Exception as exc:
            raise ReferenceProjectionError(
                self.adapter.view, f"legacy source could not be added: {exc}"
            ) from exc
        self._save_projection()
        return source

    def update_source(self, source: Source, updated: Source) -> Source:
        self._validate_source(updated)
        updated.id = source.id
        updated.order = source.order
        root_changed = (
            os.path.normcase(os.path.abspath(os.path.expanduser(source.root)))
            != os.path.normcase(os.path.abspath(os.path.expanduser(updated.root)))
        )
        changes = ReferenceChanges(
            name=updated.name,
            analysis_root=updated.root,
            sync_destination=self._absolute_sync_destination(updated),
            enabled=updated.enabled,
            capabilities=self._capabilities(updated),
            initial_scope=(
                InitialScopeDTO(state="PENDING") if root_changed else None
            ),
        )
        self.adapter.update_reference(source.id, changes)
        for index, current in enumerate(self.profile.sources):
            if current.id == source.id:
                self.profile.sources[index] = updated
                break
        else:
            raise ReferenceProjectionError(
                self.adapter.view,
                "legacy reference disappeared after the engine update",
            )
        self._save_projection()
        return updated

    def update_enabled(self, reference_id: str, enabled: bool) -> Source:
        source = self._source(reference_id)
        self.adapter.update_reference(
            reference_id,
            ReferenceChanges(enabled=bool(enabled)),
        )
        source.enabled = bool(enabled)
        self._save_projection()
        return source

    def remove_source(self, reference_id: str) -> None:
        self._source(reference_id)
        self.adapter.remove_reference(reference_id)
        self.profile.remove_source(reference_id)
        self._save_projection()

    def retire_reference(self, reference_id: str):
        self._source(reference_id)
        return self.adapter.retire_reference(reference_id)

    def restore_reference(self, reference_id: str):
        self._source(reference_id)
        return self.adapter.restore_reference(reference_id)

    def _source(self, reference_id: str) -> Source:
        source = self.profile.source(reference_id)
        if source is None:
            raise NotFound(f"legacy reference not found: {reference_id}")
        return source

    def _draft(self, source: Source) -> ReferenceDraft:
        return ReferenceDraft(
            name=source.name,
            analysis_root=source.root,
            sync_destination=self._absolute_sync_destination(source),
            capabilities=self._capabilities(source),
            enabled=source.enabled,
            reference_id=source.id,
            initial_scope=InitialScopeDTO(state="PENDING"),
        )

    @staticmethod
    def _capabilities(source: Source) -> tuple[str, ...]:
        return reference_capabilities(source)

    def _save_projection(self) -> None:
        try:
            self._save(self.profile)
        except Exception as exc:
            raise ReferenceProjectionError(
                self.adapter.view,
                f"engine updated but legacy profile save failed: {exc}",
            ) from exc

    @staticmethod
    def _validate_source(source: Source) -> None:
        if source.kind != "reference_directory":
            raise ValueError(
                "only directory references are managed by the engine"
            )
        root = source.root or ""
        if not root or not os.path.isdir(root):
            raise ValueError("Reference root is unavailable")
        try:
            with os.scandir(root):
                pass
        except OSError as exc:
            raise ValueError(f"Reference root is not readable: {exc}") from exc

    @staticmethod
    def _absolute_sync_destination(source: Source) -> str:
        value = source.sync_destination or ""
        if not value:
            return ""
        return (
            os.path.abspath(os.path.expanduser(value))
            if os.path.isabs(os.path.expanduser(value))
            else ""
        )

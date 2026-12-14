"""Read-only revalidation of a running tree session against its expectation."""
from __future__ import annotations

import os

from ...domain.operations.tree_revalidation import (
    TreeRevalidationResult,
    TreeRevalidationState,
)
from ...domain.operations.tree_session import TreeExecutionSessionStatus
from .tree_revalidation import TreeRevalidationService


class TreeSessionRevalidationService:
    """Revalidate one running session using its protected destination expectation."""

    def __init__(self, revalidation: TreeRevalidationService) -> None:
        self.revalidation = revalidation

    def revalidate(self, session, cancellation: object | None = None) -> TreeRevalidationResult:
        if session.status is not TreeExecutionSessionStatus.RUNNING:
            return self._blocked(
                session, "session is not running"
            )
        if not session.root_reserved:
            return self._blocked(
                session, "session root reservation is not active"
            )
        root_path = os.path.join(
            session.destination_root_path,
            *session.root_relative_path.value.split("/"),
        )
        if not self._owner_covers(session, root_path):
            return self._blocked(
                session, "session root reservation ownership is invalid"
            )
        expectation = session.expectation
        if not _expectation_matches_session(session, expectation):
            return self._blocked(
                session, "session expectation does not match its protected tree"
            )
        try:
            result = self.revalidation.revalidate(
                session.tree_id,
                source_root_path=session.source_root_path,
                destination_root_path=session.destination_root_path,
                workspace_id=session.workspace_id,
                reference_id=session.reference_id,
                analysis_id=session.analysis_id,
                master_capture_id=session.authorization.master_capture_id,
                reference_capture_id=session.authorization.reference_capture_id,
                rules_revision_id=session.authorization.rules_revision_id,
                direction=session.direction,
                expectation=expectation,
                cancellation=cancellation,
            )
        except Exception as exc:
            return self._blocked(
                session,
                f"session revalidation failed: {type(exc).__name__}: {exc}",
            )
        # The session may have been invalidated while the read-only capture ran.
        if (
            session.status is not TreeExecutionSessionStatus.RUNNING
            or not session.root_reserved
            or session.expectation is not expectation
            or not self._owner_covers(session, root_path)
        ):
            return self._blocked(
                session, "session changed during destination revalidation"
            )
        return result

    @staticmethod
    def _owner_covers(session, root_path: str) -> bool:
        checker = getattr(session, "owner_covers", None)
        if callable(checker):
            return bool(checker(root_path))
        registry = getattr(session, "_reservations", None)
        owner = getattr(session, "owner", None)
        if registry is None or owner is None:
            return False
        return bool(registry.owner_covers(root_path, owner))

    @staticmethod
    def _blocked(session, reason: str) -> TreeRevalidationResult:
        auth = session.authorization
        return TreeRevalidationResult(
            tree_id=session.tree_id,
            authorization_id=auth.authorization_id,
            manifest_digest=session.manifest_digest,
            state=TreeRevalidationState.BLOCKED,
            analysis_id=auth.analysis_id,
            reference_id=auth.reference_id,
            source_root_id=auth.source_root_id,
            destination_root_id=auth.destination_root_id,
            source_root_path=session.source_root_path,
            destination_root_path=session.destination_root_path,
            blockers=(reason,),
        )


def _expectation_matches_session(session, expectation) -> bool:
    auth = session.authorization
    return (
        expectation.tree_id == session.tree_id
        and expectation.manifest_digest == session.manifest_digest
        and expectation.authorization_id == auth.authorization_id
        and str(expectation.workspace_id) == session.workspace_id
        and str(expectation.reference_id) == session.reference_id
        and str(expectation.analysis_id) == str(auth.analysis_id)
        and expectation.direction is session.direction
        and expectation.root_relative_path == session.root_relative_path
        and expectation.source_root_path == session.source_root_path
        and expectation.destination_root_path == session.destination_root_path
    )

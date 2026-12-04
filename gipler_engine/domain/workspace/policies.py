from __future__ import annotations
from .entities import Workspace
from ..shared.errors import InvalidWorkspace

def validate_workspace(workspace: Workspace) -> None:
    if not workspace.references:
        raise InvalidWorkspace("workspace must contain at least one reference")

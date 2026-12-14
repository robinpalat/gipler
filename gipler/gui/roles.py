"""Stable presentation roles shared by the GUI.

These identifiers are intentionally independent from visible labels. A panel
keeps its role even when its title is translated or built from user data.
"""

from __future__ import annotations

MASTER = "master"
REFERENCE = "reference"

SIDE_MASTER = MASTER
SIDE_REFERENCE = REFERENCE

VALID_ROLES = frozenset((MASTER, REFERENCE))

# Absence of an active reference. It is an internal value, never a label.
NO_REFERENCE = ""

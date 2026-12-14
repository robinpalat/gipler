from __future__ import annotations
from ..presentation_adapters.gui.adapter import GuiAdapter
from .container import build_engine

def build_gui() -> GuiAdapter:
    """Builds the new GUI adapter only; it does not import the legacy gipler package."""
    return GuiAdapter(build_engine().facade)

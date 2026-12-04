from __future__ import annotations

class GuiReadModelMapper:
    """Maps contract read models to GUI-specific view structures."""
    def map_entry(self, entry: object) -> object:
        raise NotImplementedError

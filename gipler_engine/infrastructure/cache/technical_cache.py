from __future__ import annotations

class InMemoryTechnicalCache:
    """Optional, discardable technical cache. Not baseline and not injected by default."""
    def __init__(self) -> None:
        self._values: dict[str, object] = {}

    def get(self, key: str) -> object | None:
        return self._values.get(key)

    def put(self, key: str, value: object, ttl_seconds: int) -> None:
        self._values[key] = value

    def invalidate(self, root_id: str) -> None:
        for key in tuple(self._values):
            if key.startswith(root_id + ":"):
                self._values.pop(key, None)

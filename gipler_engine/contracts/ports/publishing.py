from __future__ import annotations
from typing import Protocol
from ..dto import PublishRequest, PublishResultDTO

class SafePublisher(Protocol):
    def publish(self, request: PublishRequest) -> PublishResultDTO: ...
    def cleanup_artifact(
        self,
        destination_path: str,
        artifact_name: str,
        expected_identity: dict | None = None,
        expected_hash: str = "",
    ) -> tuple[bool, str]: ...

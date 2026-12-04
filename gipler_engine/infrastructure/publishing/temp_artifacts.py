from __future__ import annotations

class LocalTemporaryArtifactManager:
    """TemporaryArtifactManager implementation skeleton."""
    def create_staging(self, root_path: str, relative_path: str) -> str:
        raise NotImplementedError

    def preserve_previous(self, target_path: str) -> str:
        raise NotImplementedError

    def list_residues(self, root_paths: tuple[str, ...]) -> tuple[str, ...]:
        raise NotImplementedError

    def inspect(self, artifact_path: str) -> str:
        raise NotImplementedError

    def cleanup(self, artifact_path: str) -> bool:
        raise NotImplementedError

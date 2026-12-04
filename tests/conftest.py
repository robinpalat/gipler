"""Shared test isolation for installation-level configuration."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_engine_config(monkeypatch, tmp_path):
    """Keep legacy/GUI tests independent from the developer's real Authority.

    Tests that exercise Authority explicitly pass their own config root or set
    the environment after this fixture runs, so their behavior is unchanged.
    """
    import gipler.profile

    config_root = tmp_path / "isolated-engine-config"
    monkeypatch.setattr(
        gipler.profile,
        "engine_config_root",
        lambda override=None: str(config_root),
    )
    monkeypatch.delenv("GIPLER_AUTHORITY_DB", raising=False)
    yield config_root

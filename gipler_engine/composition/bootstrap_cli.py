from __future__ import annotations
from ..presentation_adapters.cli.adapter import CliAdapter
from .container import build_engine

def build_cli() -> CliAdapter:
    return CliAdapter(build_engine().facade)

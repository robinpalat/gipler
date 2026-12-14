from __future__ import annotations
from collections.abc import Iterable
from ..shared.paths import RelativePath, normalize_relative_path
from .rules import MembershipDomain, MembershipRule

def covers_path(rule_path: str, path: str) -> bool:
    normalized_rule = normalize_relative_path(rule_path)
    normalized = normalize_relative_path(path)
    return normalized == normalized_rule or normalized.startswith(normalized_rule + "/")


def covers(rule: MembershipRule, path: str) -> bool:
    return covers_path(rule.relative_path.value, path)

def _covered(paths: Iterable[str], rules: Iterable[MembershipRule],
             domain: MembershipDomain) -> set[str]:
    rules = tuple(rule for rule in rules if rule.domain == domain)
    return {path for path in paths if not any(covers(rule, path) for rule in rules)}

def focus_paths(master_paths: Iterable[str], rules: Iterable[MembershipRule]) -> set[str]:
    return _covered(master_paths, rules, MembershipDomain.MASTER)

def analysis_paths(master_paths: Iterable[str], rules: Iterable[MembershipRule]) -> set[str]:
    # Master membership depends on I_M only; E_R never removes Master paths.
    return focus_paths(master_paths, rules)

def comparison_domain(master_paths: Iterable[str], rules: Iterable[MembershipRule]) -> set[str]:
    return analysis_paths(master_paths, rules)

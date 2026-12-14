"""Engine-first membership operations and explicit legacy mapping assessment."""
from __future__ import annotations

from dataclasses import dataclass

from gipler.profile import Profile


INDETERMINATE_DOMAIN = "MASTER"
EXCLUSION_DOMAIN = "REFERENCE"


@dataclass(frozen=True, slots=True)
class LegacyMembershipAssessment:
    """Verified result of evaluating legacy membership for migration.

    The current engine has no positive assignment list, no global exclusion
    set and no persistent derived-indeterminate list, so these legacy concepts
    are not mapped automatically.
    """

    indeterminate_rules: tuple[str, ...] = ()
    exclusion_rules: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()


def assess_legacy_membership(profile: Profile,
                             reference_id: str) -> LegacyMembershipAssessment:
    unsupported: list[str] = []
    if profile.assignments:
        unsupported.append(
            "legacy positive assignments have no engine equivalent"
        )
    if profile.exclusions:
        unsupported.append(
            "legacy exclusions are workspace-global, not per-reference E_R rules"
        )
    unsupported.append(
        "legacy indeterminate entries are derived analysis state, not persistent I_R rules"
    )
    return LegacyMembershipAssessment(unsupported=tuple(unsupported))


class MembershipController:
    """Apply I_R/E_R mutations for one active Reference through the facade."""

    def __init__(self, adapter, reference_id: str) -> None:
        self.adapter = adapter
        self.reference_id = reference_id

    def rules(self) -> tuple[tuple[str, str], ...]:
        return self.adapter.membership_rules(self.reference_id)

    def indeterminate_paths(self) -> tuple[str, ...]:
        return tuple(
            path for domain, path in self.rules()
            if domain == INDETERMINATE_DOMAIN
        )

    def exclusion_paths(self) -> tuple[str, ...]:
        return tuple(
            path for domain, path in self.rules()
            if domain == EXCLUSION_DOMAIN
        )

    def add_indeterminate(self, relative_path: str):
        return self._add(INDETERMINATE_DOMAIN, relative_path)

    def remove_indeterminate(self, relative_path: str):
        return self._remove(INDETERMINATE_DOMAIN, relative_path)

    def add_exclusion(self, relative_path: str):
        return self._add(EXCLUSION_DOMAIN, relative_path)

    def remove_exclusion(self, relative_path: str):
        return self._remove(EXCLUSION_DOMAIN, relative_path)

    def _add(self, domain: str, relative_path: str):
        path = self._normalize(relative_path)
        return self.adapter.add_membership_rule(
            self.reference_id, domain, path
        )

    def _remove(self, domain: str, relative_path: str):
        path = self._normalize(relative_path)
        return self.adapter.remove_membership_rule(
            self.reference_id, domain, path
        )

    @staticmethod
    def _normalize(relative_path: str) -> str:
        path = (relative_path or "").strip().replace("\\", "/")
        if not path or path.startswith("/") or ".." in path.split("/"):
            raise ValueError("membership path must be a safe relative path")
        return path

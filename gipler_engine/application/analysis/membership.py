"""Membership application service: rules and effective inventories."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ...contracts.dto import MembershipRuleDTO, RuleSetDTO
from ...contracts.errors import NotFound, StaleRevision, ValidationError
from ...contracts.ports.persistence import MembershipRuleRepository
from ...domain.analysis.captures import CaptureStatus, InventoryCapture
from ...domain.inventory.entries import InventoryEntry
from ...domain.membership.evaluator import covers
from ...domain.membership.rules import MembershipDomain, MembershipRule
from ...domain.shared.errors import InvalidMembershipRule
from ...domain.shared.ids import ReferenceId, WorkspaceId
from ...domain.shared.paths import RelativePath


@dataclass(frozen=True, slots=True)
class EffectiveInventory:
    """Derived inventories for one reference; source captures stay untouched."""

    workspace_id: WorkspaceId
    reference_id: ReferenceId
    master_capture: InventoryCapture
    reference_capture: InventoryCapture
    master_entries: tuple[InventoryEntry, ...] = ()
    reference_entries: tuple[InventoryEntry, ...] = ()
    indeterminate_paths: tuple[RelativePath, ...] = ()
    excluded_paths: tuple[RelativePath, ...] = ()
    rules_revision_id: str = ""

    @property
    def master_status(self) -> CaptureStatus:
        return self.master_capture.result.status

    @property
    def reference_status(self) -> CaptureStatus:
        return self.reference_capture.result.status

    @property
    def validity(self) -> CaptureStatus:
        if (
            self.master_status is CaptureStatus.INVALID
            or self.reference_status is CaptureStatus.INVALID
        ):
            return CaptureStatus.INVALID
        if (
            self.master_status is CaptureStatus.PARTIAL
            or self.reference_status is CaptureStatus.PARTIAL
        ):
            return CaptureStatus.PARTIAL
        return CaptureStatus.COMPLETE

    @property
    def valid(self) -> bool:
        return self.validity is not CaptureStatus.INVALID


RuleLike = MembershipRule | MembershipRuleDTO | tuple[str, str]


class MembershipService:
    """Applies persisted I_R/E_R rules to physical captures.

    The service never mutates captures. It returns filtered, derived entries that
    reference the same InventoryEntry objects and keeps latent rules available.
    """

    def __init__(
        self,
        rules: MembershipRuleRepository | Iterable[MembershipRule | MembershipRuleDTO] = (),
        workspace_id: str = "",
    ) -> None:
        self.workspace_id = str(workspace_id)
        if hasattr(rules, "list") and hasattr(rules, "replace"):
            repository_workspace = getattr(rules, "workspace_id", None)
            if not self.workspace_id:
                raise ValidationError(
                    "workspace_id is required for repository-backed membership"
                )
            if repository_workspace is not None and str(repository_workspace) != self.workspace_id:
                raise ValidationError(
                    "membership repository is bound to another workspace"
                )
            self._repository = rules  # type: ignore[assignment]
            self._static_rules: tuple[MembershipRule, ...] | None = None
        else:
            self._repository = None
            self._static_rules = tuple(
                item if isinstance(item, MembershipRule) else self._rule_from_dto(item)
                for item in rules
            )

    # -- rules ---------------------------------------------------------
    def rules_for(self, reference_id: str) -> tuple[MembershipRule, ...]:
        rule_set = self._load_rule_set(reference_id)
        return tuple(self._rule_from_dto(item) for item in rule_set.rules)

    def get_rules(self, reference_id: str) -> tuple[MembershipRule, ...]:
        return self.rules_for(reference_id)

    def rule_set(self, reference_id: str) -> RuleSetDTO:
        return self._load_rule_set(reference_id)

    def indeterminate_paths(self, reference_id: str) -> tuple[RelativePath, ...]:
        return tuple(
            rule.relative_path
            for rule in self.rules_for(reference_id)
            if rule.domain is MembershipDomain.MASTER
        )

    def excluded_paths(self, reference_id: str) -> tuple[RelativePath, ...]:
        return tuple(
            rule.relative_path
            for rule in self.rules_for(reference_id)
            if rule.domain is MembershipDomain.REFERENCE
        )

    # -- effective inventories ----------------------------------------
    def effective_inventory(
        self,
        reference_id: str,
        master_capture: InventoryCapture,
        reference_capture: InventoryCapture,
        rules: Iterable[RuleLike] | None = None,
    ) -> EffectiveInventory:
        if rules is None:
            rule_set = self._load_rule_set(reference_id)
            domain_rules = tuple(self._rule_from_dto(item) for item in rule_set.rules)
            rules_revision_id = rule_set.revision_id
        else:
            domain_rules = tuple(
                self._coerce_rule(reference_id, item, enforce_reference=False)
                for item in rules
            )
            rules_revision_id = ""
        domain_rules = tuple(
            rule for rule in domain_rules
            if str(rule.reference_id) == str(reference_id)
        )

        master_entries = self._filter_entries(
            master_capture, domain_rules, MembershipDomain.MASTER
        )
        # E_R is authored by the Reference and defines its interest scope.
        # It therefore removes the corresponding paths from Master as well.
        master_entries = self._filter_entry_tuple(
            master_entries, domain_rules, MembershipDomain.REFERENCE
        )
        reference_entries = self._filter_entries(
            reference_capture, domain_rules, MembershipDomain.REFERENCE
        )
        indeterminate = tuple(
            rule.relative_path for rule in domain_rules
            if rule.domain is MembershipDomain.MASTER
        )
        excluded = tuple(
            rule.relative_path for rule in domain_rules
            if rule.domain is MembershipDomain.REFERENCE
        )
        result = EffectiveInventory(
            workspace_id=WorkspaceId(self.workspace_id),
            reference_id=ReferenceId(reference_id),
            master_capture=master_capture,
            reference_capture=reference_capture,
            master_entries=master_entries,
            reference_entries=reference_entries,
            indeterminate_paths=indeterminate,
            excluded_paths=excluded,
            rules_revision_id=rules_revision_id,
        )
        if rules is None:
            after = self._load_rule_set(reference_id)
            if (
                after.revision_id != rule_set.revision_id
                or after.rules != rule_set.rules
            ):
                raise StaleRevision(
                    "membership rules changed during effective inventory calculation"
                )
        return result

    def effective_inventories(
        self,
        reference_ids: Iterable[str],
        master_capture: InventoryCapture,
        reference_captures: Mapping[str, InventoryCapture],
    ) -> tuple[EffectiveInventory, ...]:
        results: list[EffectiveInventory] = []
        for reference_id in reference_ids:
            capture = reference_captures.get(reference_id)
            if capture is None:
                raise NotFound(f"reference capture not found: {reference_id}")
            results.append(self.effective_inventory(
                reference_id, master_capture, capture
            ))
        return tuple(results)

    # -- internals -----------------------------------------------------
    def _load_rule_set(self, reference_id: str) -> RuleSetDTO:
        if self._repository is not None:
            rule_set = self._repository.list(reference_id)
            filtered = tuple(
                rule for rule in rule_set.rules
                if str(rule.reference_id) == str(reference_id)
            )
            if len(filtered) == len(rule_set.rules):
                return rule_set
            return RuleSetDTO(reference_id, filtered, rule_set.revision_id)
        rules = tuple(
            rule for rule in (self._static_rules or ())
            if str(rule.reference_id) == str(reference_id)
        )
        return RuleSetDTO(
            reference_id=reference_id,
            rules=tuple(self._rule_to_dto(rule) for rule in rules),
        )

    @staticmethod
    def _filter_entries(
        capture: InventoryCapture,
        rules: tuple[MembershipRule, ...],
        domain: MembershipDomain,
    ) -> tuple[InventoryEntry, ...]:
        if capture.result.status is CaptureStatus.INVALID:
            return ()
        return MembershipService._filter_entry_tuple(capture.entries, rules, domain)

    @staticmethod
    def _filter_entry_tuple(
        entries: Iterable[InventoryEntry],
        rules: tuple[MembershipRule, ...],
        domain: MembershipDomain,
    ) -> tuple[InventoryEntry, ...]:
        active = tuple(rule for rule in rules if rule.domain is domain)
        if not active:
            return tuple(entries)
        return tuple(
            entry for entry in entries
            if not any(covers(rule, entry.relative_path.value) for rule in active)
        )

    @staticmethod
    def _rule_from_dto(dto: MembershipRuleDTO) -> MembershipRule:
        try:
            return MembershipRule(
                ReferenceId(dto.reference_id),
                MembershipDomain(dto.domain),
                RelativePath(dto.relative_path),
            )
        except (ValueError, InvalidMembershipRule) as exc:
            raise ValidationError(str(exc)) from exc

    @staticmethod
    def _rule_to_dto(rule: MembershipRule) -> MembershipRuleDTO:
        return MembershipRuleDTO(
            reference_id=str(rule.reference_id),
            domain=rule.domain.value,
            relative_path=rule.relative_path.value,
        )

    @classmethod
    def _coerce_rule(cls, reference_id: str, item: RuleLike,
                     enforce_reference: bool = True) -> MembershipRule:
        if isinstance(item, MembershipRule):
            if (
                enforce_reference
                and reference_id
                and str(item.reference_id) != str(reference_id)
            ):
                raise ValidationError("rule belongs to another reference")
            return item
        if isinstance(item, MembershipRuleDTO):
            if (
                enforce_reference
                and reference_id
                and str(item.reference_id) != str(reference_id)
            ):
                raise ValidationError("rule belongs to another reference")
            return cls._rule_from_dto(item)
        if isinstance(item, tuple) and len(item) == 2:
            try:
                return MembershipRule(
                    ReferenceId(reference_id),
                    MembershipDomain(item[0]),
                    RelativePath(item[1]),
                )
            except (ValueError, InvalidMembershipRule) as exc:
                raise ValidationError(str(exc)) from exc
        raise ValidationError(f"invalid membership rule: {item!r}")

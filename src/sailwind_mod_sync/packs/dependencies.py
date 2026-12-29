"""Which mods a pack still needs when a mod is added.

Required mods come from the hard BepInDependency attributes of the downloaded DLLs, plus the short rule list
below for mods that need another mod without declaring it.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from itertools import chain

from sailwind_mod_sync.models import version_key


@dataclass(frozen=True)
class Rule:
    """``mod`` needs ``needs``; with ``required`` False, ``mod`` only does nothing without it."""

    mod: str
    needs: str
    required: bool = True


MOD_SAVE_BACKUPS = "com.raddude.modsavebackups"

# Requirements the mods don't declare, found by reading their source (2026-10 and 2026-11 audits).
# Rules match GUIDs ignoring case. Edit or remove a rule when its mod starts declaring the dependency or drops it.
RULES: tuple[Rule, ...] = (
    Rule("com.johng.goodtiming", MOD_SAVE_BACKUPS),  # calls ModSave.Save/Load directly
    Rule("com.johng.physicstuning", MOD_SAVE_BACKUPS),  # calls ModSave.Save/Load directly
    Rule("com.zorkinian.virtualcrew", MOD_SAVE_BACKUPS),  # saves crew data through ModSave
    Rule("com.TheOriginOfAllEvil.S_Topsail1", "com.nandbrew.shipyardexpansion"),  # The Gaff Pack adds SailScaler
    Rule("com.sailwind.removefirstofficerrequirement", "com.zorkinian.virtualcrew"),  # does nothing without it
    Rule("oldchroniandinghy", "pr0skynesis.dinghies"),  # quits without the Dinghies types
    Rule("com.nandbrew.ChronianMugFix", "com.Aquilartz.OldChronian", required=False),  # does nothing without it
    Rule("com.skeptic043.sailwind.helmvr", "raicuparta.uuvr-legacy"),  # VR controls need UUVR's headset camera
)


@dataclass(frozen=True)
class Requirement:
    guid: str
    minimum_version: str = ""
    owner: str = ""


@dataclass(frozen=True)
class Provider:
    """A pinned mod that provides a GUID, at the version its DLL declares."""

    pin_guid: str
    enabled: bool
    version: str


@dataclass(frozen=True)
class Release:
    repo: str
    raw: str
    size: int = 0


@dataclass(frozen=True)
class DuplicatePlugin:
    name: str
    owner: str
    standalone_version: str
    bundled_version: str
    standalone_hash: str
    bundled_hash: str


APPLY = "apply"


@dataclass
class DependencyPlan:
    """What adding ``mod`` needs: catalog mods to download, pinned mods to enable or update, and missing mods."""

    mod: str
    download: list[str] = field(default_factory=list)
    enable: list[str] = field(default_factory=list)
    update: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    disable: dict[str, DuplicatePlugin] = field(default_factory=dict)
    departing: str = ""
    roots: dict[str, str] = field(default_factory=dict)
    reasons: dict[str, list[Requirement]] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    cached: dict[str, str] = field(default_factory=dict)
    fetch: dict[str, Release] = field(default_factory=dict)
    versions: dict[str, str] = field(default_factory=dict)
    deferred: dict[str, str] = field(default_factory=dict)
    visited: list[str] = field(default_factory=list)
    # Findings about mods these changes don't touch. Unlike problems, they don't block the changes.
    notes: list[str] = field(default_factory=list, compare=False)

    def __bool__(self) -> bool:
        return bool(self.disable or self.download or self.enable or self.update or self.missing or self.problems
                    or self.notes)

    def changed_mods(self) -> set[str]:
        return {*self.disable, *self.download, *self.enable, *self.update}

    def roots_needing(self, targets: Iterable[str]) -> set[str]:
        """Return the reviewed mods that need any of ``targets``, directly or through other mods."""
        found: set[str] = set()
        pending = list(targets)
        while pending:
            guid = pending.pop()
            if guid in found:
                continue
            found.add(guid)
            pending.extend(reason.owner for reason in self.reasons.get(guid, ()))
            if guid in self.disable:
                pending.append(self.disable[guid].owner)
        return found & self.roots.keys()

    def choices(self) -> frozenset[tuple[str, ...]]:
        """Return everything the player is asked to accept, to recognize a plan they already answered.

        Accepting a plan with downloads only allows those downloads, so it is no answer to changing the pack.
        """
        return frozenset(chain(
            () if self.fetch else ((APPLY,),),
            (("disable", guid) for guid in self.disable),
            (("enable", guid) for guid in self.enable),
            (("cached", guid, key) for guid, key in self.cached.items()),
            (("fetch", guid, release.raw) for guid, release in self.fetch.items()),
            (("missing", guid) for guid in self.missing),
            (("problem", problem) for problem in self.problems),
        ))


def rule_requirements(guids: Iterable[str], *, removal: bool = False) -> list[Requirement]:
    """Return what the rules say any of ``guids`` requires; with ``removal``, also what they're pointless without."""
    wanted = {guid.casefold() for guid in guids}
    return [Requirement(rule.needs) for rule in RULES
            if (rule.required or removal) and rule.mod.casefold() in wanted]


def dependents_of(target: str, needs: dict[str, list[set[str]]]) -> list[str]:
    """Return the pins that need ``target``, directly or through other pins, in order.

    ``needs`` maps each pin GUID to the pins that provide what it requires.
    """
    gone = {target}
    found: list[str] = []
    changed = True
    while changed:
        changed = False
        for pin, requirements in needs.items():
            if pin not in gone and any(owners <= gone for owners in requirements):
                gone.add(pin)
                found.append(pin)
                changed = True
    return found


def plan_dependencies(
    mod: str,
    roots: list[Requirement],
    providers: dict[str, Provider],
    requirements_of: Callable[[str], list[Requirement]],
    catalog_guid: Callable[[str], str | None],
) -> DependencyPlan:
    """Plan what ``mod`` and, recursively, the mods it pulls in still need.

    ``providers`` maps case-folded GUIDs to the pins that provide them. ``catalog_guid`` returns the catalog GUID
    to download for a GUID, or None when the catalog doesn't have it. ``requirements_of`` returns what a catalog
    GUID is known to need before it is downloaded. Downloads are listed dependencies first.
    """
    plan = DependencyPlan(mod)
    # Traverse each package once but keep every incoming edge, including stricter
    # requirements encountered after the package was first visited.
    pending = [(item.owner or mod, item) for item in roots]
    expanded = {owner.casefold() for owner, _ in pending}
    edges: dict[str, list[str]] = {}
    for owner, requirement in pending:
        key = requirement.guid.casefold()
        provider = providers.get(key)
        target = provider.pin_guid if provider else catalog_guid(requirement.guid)
        reasons = plan.reasons.setdefault(target or requirement.guid, [])
        reason = Requirement(requirement.guid, requirement.minimum_version, owner)
        if reason not in reasons:
            reasons.append(reason)
        if not target:
            if requirement.guid not in plan.missing:
                plan.missing.append(requirement.guid)
            continue
        if provider:
            if not provider.enabled and target not in plan.enable:
                plan.enable.append(target)
            if (requirement.minimum_version and target not in plan.update
                    and version_key(provider.version) < version_key(requirement.minimum_version)):
                plan.update.append(target)
        elif target not in plan.download:
            plan.download.append(target)
        if target not in plan.visited:
            plan.visited.append(target)
        if target != owner:
            edges.setdefault(owner, []).append(target)
        if target.casefold() not in expanded:
            expanded.add(target.casefold())
            pending.extend((target, item) for item in requirements_of(target))

    # Postorder keeps shared requirements ahead of all consumers.
    ordered: list[str] = []
    active: set[str] = set()
    done: set[str] = set()
    for root in edges:
        stack = [(root, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                active.remove(node)
                done.add(node)
                ordered.append(node)
            elif node in active:
                plan.problems.append(f"Circular dependency involving {node}")
            elif node not in done:
                active.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in edges.get(node, []))
    plan.visited = [guid for guid in reversed(ordered) if guid in plan.visited]
    plan.download = [guid for guid in ordered if guid in plan.download]
    return plan

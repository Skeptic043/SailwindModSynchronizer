"""Resolve one proposed pack using local plugin declarations. Never download or change a pin here."""
from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.game.plugin_metadata import PluginMetadata, folder_plugins
from sailwind_mod_sync.library.hashing import sha256_file
from sailwind_mod_sync.library.store import source_matches
from sailwind_mod_sync.library.special_mods import known_repo_for, tied_guids
from sailwind_mod_sync.models import update_target, version_id, version_key, version_parts
from sailwind_mod_sync.packs.plugins import bundled, providers_for
from sailwind_mod_sync.packs.dependencies import (
    DependencyPlan, DuplicatePlugin, Provider, Release, Requirement, plan_dependencies, rule_requirements,
)

if TYPE_CHECKING:
    from sailwind_mod_sync.manager import Manager


def requirements(guid: str, plugins: list[PluginMetadata]) -> list[Requirement]:
    # Keep internal edges too. A bundled provider must meet the declared minimum.
    return [Requirement(d.guid, d.minimum_version, guid) for p in plugins for d in p.dependencies if d.hard] + [
        Requirement(r.guid, owner=guid) for r in rule_requirements([guid, *(p.guid for p in plugins)])
    ]


def unmatched_problem(guid: str) -> str:
    return f"{guid}: the saved plugin folders do not match the package"


def satisfies(plugins: list[PluginMetadata], reasons: list[Requirement]) -> bool:
    return all(any(p.guid.casefold() == r.guid.casefold() and
                   (not r.minimum_version or version_key(p.version) >= version_key(r.minimum_version))
                   for p in plugins) for r in reasons)


def lost_requirements(installed, projected, changed: set[str]) -> list[Requirement]:
    """Only revisit consumers whose previously satisfied requirements lose a provider."""
    old = [p for g in changed for p in installed.get(g, [])]
    if not old:
        return []
    new = [p for items in projected.values() for p in items]
    return [r for g, items in installed.items() if g not in changed
            for r in requirements(g, items) if satisfies(old, [r]) and not satisfies(new, [r])]


class Resolution:
    def __init__(self, manager: Manager, pack_id: str, roots: dict[str, str], departing: str = ""):
        self.manager = manager
        self.library = manager.library
        self.pack = manager.packs.get(pack_id)
        self.roots = roots
        self.pins = {p.guid: p for p in self.pack.mods}
        inventory = manager.plugin_inventory(self.pack)
        self.plugins = inventory.plugins.copy()
        self.installed = {g: items for g, items in self.plugins.items() if self.pins[g].enabled}
        self.departing = departing
        if departing:
            self.plugins.pop(departing, None)
        for guid, key in roots.items():
            if key:
                self.plugins[guid] = manager._artifact_plugins(guid, key)
            else:
                self.plugins.setdefault(guid, [])
        self.proposed = {g for g, key in roots.items()
                         if g not in self.pins or (key and key != self.library.pinned_key(self.pins[g]))}
        self.selected: dict[str, str] = {}
        self._folders: dict[str, list[str]] | None = None
        self._aliases: dict[str, set[str]] = defaultdict(set)

    def library_packages(self, wanted: str) -> set[str]:
        # Walk metadata directories only on a miss. Avoid list_mods' recursive size calculation.
        if self._folders is None:
            path = self.library.paths.library_mods
            self._folders = {d.name: [v.name for v in d.iterdir() if v.is_dir()]
                             for d in path.iterdir() if d.is_dir() and d.name != self.departing} if path.exists() else {}
        direct = {g for g in self._folders if g.casefold() == wanted.casefold()}
        if direct:
            return direct
        if not self._aliases:
            for guid, keys in self._folders.items():
                for key in keys:
                    for plugin in self.manager._artifact_plugins(guid, key):
                        self._aliases[plugin.guid.casefold()].add(guid)
        return self._aliases[wanted.casefold()] - self.proposed

    def catalog(self, guid: str) -> str | None:
        target = self.manager._catalog_guid(guid)
        if target and target != self.departing:
            return target
        choices = self.library_packages(guid)
        return next(iter(choices)) if len(choices) == 1 else None

    def candidate(self, guid: str, plan: DependencyPlan) -> str | None:
        pin = self.pins.get(guid)
        reasons = plan.reasons[guid]
        if guid in self.proposed or any(r.owner == guid and not satisfies(self.plugins.get(guid, []), [r])
                                        for r in reasons):
            need = ", ".join(f"{r.guid} >= {r.minimum_version}" for r in reasons if r.minimum_version)
            plan.problems.append(f"{guid} includes an incompatible plugin ({need or guid})")
            return None
        entry = find_entry(self.manager.catalog, guid, pin.repo if pin else "")
        allow_pre = self.manager.config.prerelease_updates
        repo = pin.repo if pin and pin.repo else entry.repo if entry else ""
        if self._folders is None:
            self.library_packages(guid)
        candidates = []
        for key in self._folders.get(guid, []):
            meta = self.library.read_mod_meta(guid, key)
            if not meta or not source_matches(meta, repo):
                continue
            parts = version_parts(meta.version_raw or meta.version)
            if parts and parts.prerelease and not allow_pre:
                continue
            if pin and version_key(meta.version) < version_key(pin.version):
                continue
            if satisfies(self.manager._artifact_plugins(guid, key), reasons):
                candidates.append((version_key(meta.version), key, meta.version))
        if candidates:
            newest, key, version = max(candidates)
            if sum(v == newest for v, _, _ in candidates) > 1:
                plan.problems.append(f"{guid} has multiple sources for {version}. Choose one in the Library.")
                return None
            return key
        raw = update_target(entry, pin.version, prereleases=allow_pre) if pin else (
            (entry.prerelease_raw if allow_pre else "") or entry.latest_raw or entry.latest_version if entry else "")
        if not entry:
            repo = known_repo_for(guid) if not pin else ""
        if not repo or (pin and not raw):
            plan.problems.append(f"No compatible update available for {guid}")
            return None
        if raw:
            key = self.library.artifact_key(guid, version_id(raw) or raw, repo)
            if self.library.read_mod_meta(guid, key) and self.library.mod_extracted(guid, key).is_dir():
                plan.problems.append(f"{guid} {raw} does not provide the required plugin and version")
                return None
        size = getattr(entry, "download_size", 0) if entry and raw == entry.latest_raw else 0
        plan.fetch[guid] = Release(repo, raw or "", size)
        return None

    def _verified_digest(self, guid: str, declaration: PluginMetadata) -> str:
        if not declaration.dll:
            return ""
        digest = sha256_file(declaration.dll)
        if guid in self.installed and guid not in self.proposed and guid not in self.selected:
            root = self.manager.packs.plugins_dir(self.pack.id)
            live = [p for name in self.pins[guid].plugin_folders for p in folder_plugins(root / name)]
            if sorted(p.guid.casefold() for p in live) != sorted(p.guid.casefold() for p in self.plugins[guid]):
                return ""
            matches = [p for p in live if p == declaration]
            if len(matches) != 1 or sha256_file(matches[0].dll) != digest:
                return ""
        return digest

    def _standalone(self, key: str, copies: list[Provider]) -> Provider | None:
        """A single declaration under an alias is not a bundle."""
        if len(copies) != 2:
            return None
        for single, owner in (copies, copies[::-1]):
            guid = single.pin_guid
            if len(self.plugins[guid]) != 1:
                continue
            pin = self.pins.get(guid)
            entry = find_entry(self.manager.catalog, guid, pin.repo if pin else "")
            if guid.casefold() != key and not (entry and any(g.casefold() == key for g in entry.guids)):
                continue
            parent = owner.pin_guid
            pin = self.pins.get(parent)
            entry = find_entry(self.manager.catalog, parent, pin.repo if pin else "")
            children = bundled(parent, self.plugins[parent], entry)
            if any(p.guid.casefold() == key for p in children):
                return single
        return None

    def _offer_standalone(self, key, copies, active, single, plan) -> bool:
        if not single:
            return False
        guid = single.pin_guid
        other = next(p for p in copies if p is not single)
        owner = other.pin_guid
        if (guid not in self.installed or guid in self.proposed or guid in self.selected
                or tied_guids(guid) or owner not in active
                or not version_parts(single.version) or not version_parts(other.version)):
            return False
        plugin = next(p for p in self.plugins[owner] if p.guid.casefold() == key)
        needs = [r for g in active if g != guid for r in requirements(g, self.plugins[g])
                 if r.guid.casefold() == key]
        if not satisfies([plugin], needs) or version_key(other.version) < version_key(single.version):
            return False
        try:
            first = self._verified_digest(guid, self.plugins[guid][0])
            second = self._verified_digest(owner, plugin)
        except OSError:
            return False
        if not first or not second:
            return False
        if version_key(other.version) == version_key(single.version) and first != second:
            return False
        plan.disable[guid] = DuplicatePlugin(plugin.name or guid, owner, single.version, other.version, first, second)
        return True

    def _duplicate(self, key: str, copies: list[Provider], single: Provider | None) -> str:
        """Explain which pack rows supply the plugin and how to keep just one copy."""
        packages = list(dict.fromkeys(p.pin_guid for p in copies))
        proposed = self.proposed | self.selected.keys()
        names = {}
        rows = []
        for guid in packages:
            pin = self.pins.get(guid)
            names[guid] = self.manager.mod_display_name(
                guid, plugin_folders=pin.plugin_folders if pin else [], repo=pin.repo if pin else "",
                library_entries=[], packs=[self.pack],
            ) or guid
            versions = ", ".join(p.version or "unknown" for p in copies if p.pin_guid == guid)
            label = names[guid]
            if label.casefold() != guid.casefold():
                label += f" ({guid})"
            state = "proposed" if guid in proposed else "enabled" if pin.enabled else "disabled"
            rows.append(f"• {label} supplies {versions} ({state})")
        plugin = next((p.name for g in packages for p in self.plugins[g] if p.guid.casefold() == key), "")
        title = f"{plugin} ({key})" if plugin else key
        standalone = single.pin_guid if single else None
        if len(packages) == 1:
            advice = (f"The same package includes multiple copies. Choose a different release of {names[packages[0]]} "
                      "that includes only one copy.")
        elif proposed.intersection(packages):
            advice = ("Choose a different release of the proposed mod without the duplicate plugin. "
                      "If the other mod is already enabled, you can uncheck it on the Pack tab and retry.")
        elif not all(p.enabled for p in copies):
            advice = ("On the Pack tab, enable only one of these mods. If another is already enabled, "
                      "leave the second one off or use a version without the bundled plugin.")
        elif standalone and len(copies) == 2 and len({p.version for p in copies}) == 1 and copies[0].version:
            bundle = next(g for g in packages if g != standalone)
            advice = (f"{names[bundle]} reports the same version, but the files may differ. To keep its copy, "
                      "on the Pack tab uncheck the "
                      f"standalone {names[standalone]} and keep {names[bundle]} enabled.")
        else:
            advice = ("On the Pack tab, uncheck all but one of these mods. If you need both mods, "
                      "choose a version that omits the bundled plugin.")
        return "\n".join([f"{title} appears more than once.", *rows, advice])

    def solve(self, name: str) -> DependencyPlan:
        # Rebuild the graph when a cached replacement changes the plugins or edges it supplies.
        states = set()
        original = self.plugins.copy()
        while True:
            state = tuple(sorted(self.selected.items()))
            if state in states:
                return DependencyPlan(name, problems=["No consistent combination of cached versions"])
            states.add(state)
            enabled = set(self.roots) | set(self.selected) | set(self.installed)
            providers = providers_for(self.plugins, enabled)
            for guid, plugins in self.plugins.items():
                if not plugins and tied_guids(guid) and guid in self.pins and self.manager._downloaded_key(self.pins[guid]):
                    providers[guid.casefold()].append(Provider(guid, guid in enabled, ""))
            unique = {}
            duplicates = {}
            for key, items in providers.items():
                active = [item for item in items if item.enabled] or items
                if len(active) > 1:
                    duplicates[key] = active
                unique[key] = active[0]
            roots = [r for g in self.roots for r in requirements(g, self.plugins[g])]
            changed_pins = (self.proposed | set(self.selected) | {self.departing}) & self.installed.keys()
            lost = lost_requirements(self.installed, {g: self.plugins[g] for g in enabled if g in self.plugins
                                                       and g not in self.selected}, changed_pins)
            plan = plan_dependencies(name, roots + lost, unique,
                                     lambda g: requirements(g, self.plugins.get(g, [])), self.catalog)
            plan.roots = self.roots
            plan.departing = self.departing
            obsolete = self.selected.keys() - set(plan.visited) - self.roots.keys()
            if obsolete:
                for guid in obsolete:
                    self.selected.pop(guid)
                    if guid in original:
                        self.plugins[guid] = original[guid]
                    else:
                        self.plugins.pop(guid)
                continue
            changed = False
            for guid in dict.fromkeys(plan.download + plan.update):
                key = self.candidate(guid, plan)
                if key and self.selected.get(guid) != key:
                    self.selected[guid] = key
                    self.plugins[guid] = self.manager._artifact_plugins(guid, key)
                    changed = True
            if not changed:
                break

        touched = set(self.roots) | set(plan.visited)
        active = (enabled | set(plan.enable)) - {self.departing}
        for key, items in providers.items():
            projected = [p for p in items if p.enabled or p.pin_guid in plan.enable]
            conflicts = duplicates.get(key, projected)
            if len(conflicts) > 1 and any(item.pin_guid in touched for item in conflicts):
                single = self._standalone(key, conflicts)
                if not self._offer_standalone(key, conflicts, active, single, plan):
                    plan.problems.append(self._duplicate(key, conflicts, single))
        for guid in plan.missing:
            choices = self.library_packages(guid)
            if len(choices) > 1:
                plan.problems.append(f"Choose a provider for {guid} in the Library: " + ", ".join(sorted(choices)))
        plan.cached = {g: k for g, k in self.selected.items() if g in touched}
        plan.download = [g for g in plan.download if g in plan.fetch]
        plan.update = [g for g in plan.update if g in plan.fetch]
        for guid, key in plan.cached.items():
            (plan.update if guid in self.pins else plan.download).append(guid)
            plan.versions[guid] = self.library.read_mod_meta(guid, key).version
        for guid, release in plan.fetch.items():
            plan.versions[guid] = release.raw
        for guid, version in plan.versions.items():
            pin = self.pins.get(guid)
            if pin:
                if pin.deferral(version):
                    plan.deferred[guid] = pin.deferral(version)
                plan.versions[guid] = f"{pin.version} → {version}"
                if not pin.enabled and guid not in plan.enable:
                    plan.enable.append(guid)
        active.difference_update(plan.disable)
        for reason in lost:
            if reason.guid in plan.missing:
                plan.problems.append(f"Changing this package would leave {reason.owner} without {reason.guid}")
        for guid in active:
            for plugin in self.plugins[guid]:
                for other in plugin.incompatibilities:
                    for provider in providers[other.casefold()]:
                        if provider.pin_guid in active and (guid in touched or provider.pin_guid in touched):
                            plan.problems.append(f"{plugin.guid} is incompatible with {other}")
        for guid in sorted(plan.changed_mods() & self.pins.keys()):
            # Changing the mod would clear whatever is in those folders now.
            pin = self.pins[guid]
            plugins_dir = self.manager.packs.plugins_dir(self.pack.id)
            if any((plugins_dir / name).exists() for name in pin.plugin_folders) and self.manager.unmatched_package(pin):
                plan.problems.append(unmatched_problem(guid))
        return plan

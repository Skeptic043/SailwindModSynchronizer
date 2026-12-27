"""Resolve one proposed pack using local plugin declarations. Never download or change a pin here."""
from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from sailwind_mod_sync.catalog.mvc import find_entry
from sailwind_mod_sync.game.plugin_metadata import PluginMetadata
from sailwind_mod_sync.library.store import source_matches
from sailwind_mod_sync.library.special_mods import known_repo_for, tied_guids
from sailwind_mod_sync.models import update_target, version_id, version_key, version_parts
from sailwind_mod_sync.packs.dependencies import (
    DependencyPlan, Provider, Release, Requirement, plan_dependencies, rule_requirements,
)

if TYPE_CHECKING:
    from sailwind_mod_sync.manager import Manager


def requirements(guid: str, plugins: list[PluginMetadata]) -> list[Requirement]:
    # Keep internal edges too. A bundled provider must meet the declared minimum.
    return [Requirement(d.guid, d.minimum_version, guid) for p in plugins for d in p.dependencies if d.hard] + [
        Requirement(r.guid, owner=guid) for r in rule_requirements([guid, *(p.guid for p in plugins)])
    ]


def satisfies(plugins: list[PluginMetadata], reasons: list[Requirement]) -> bool:
    return all(any(p.guid.casefold() == r.guid.casefold() and
                   (not r.minimum_version or version_key(p.version) >= version_key(r.minimum_version))
                   for p in plugins) for r in reasons)


class Resolution:
    def __init__(self, manager: Manager, pack_id: str, roots: dict[str, str]):
        self.manager = manager
        self.library = manager.library
        self.pack = manager.packs.get(pack_id)
        self.roots = roots
        self.pins = {p.guid: p for p in self.pack.mods}
        self.plugins = {}
        for pin in self.pack.mods:
            key = roots.get(pin.guid) or manager._downloaded_key(pin)
            plugins = manager._artifact_plugins(pin.guid, key)
            if not key and pin.enabled:
                plugins = [p for folder in pin.plugin_folders
                           for p in manager._installed_plugins(manager.packs.plugins_dir(pack_id) / folder)]
            self.plugins[pin.guid] = plugins
        for guid, key in roots.items():
            if guid not in self.plugins:
                self.plugins[guid] = manager._artifact_plugins(guid, key)
        self.installed = {guid: (manager._artifact_plugins(guid, manager._downloaded_key(pin))
                                 if roots.get(guid) and roots[guid] != self.library.pinned_key(pin)
                                 else self.plugins[guid])
                          for guid, pin in self.pins.items() if pin.enabled}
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
                             for d in path.iterdir() if d.is_dir()} if path.exists() else {}
        direct = {g for g in self._folders if g.casefold() == wanted.casefold()}
        if direct:
            return direct
        if not self._aliases:
            for guid, keys in self._folders.items():
                for key in keys:
                    for plugin in self.manager._artifact_plugins(guid, key):
                        self._aliases[plugin.guid.casefold()].add(guid)
        return self._aliases[wanted.casefold()]

    def catalog(self, guid: str) -> str | None:
        target = self.manager._catalog_guid(guid)
        if target:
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

    def _duplicate(self, key: str, copies: list[Provider]) -> str:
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
        standalone = next((g for g in packages if g.casefold() == key and len(self.plugins[g]) == 1), None)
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
            advice = (f"{names[bundle]} already includes this version. On the Pack tab, uncheck the "
                      f"standalone {names[standalone]} and keep {names[bundle]} enabled.")
        else:
            advice = ("On the Pack tab, uncheck all but one of these mods. If you need both mods, "
                      "choose a version that omits the bundled plugin.")
        return "\n".join([f"{title} appears more than once.", *rows, advice])

    def solve(self, name: str) -> DependencyPlan:
        # Rebuild the graph when a cached replacement changes the plugins or edges it supplies.
        states = set()
        while True:
            state = tuple(sorted(self.selected.items()))
            if state in states:
                return DependencyPlan(name, problems=["No consistent combination of cached versions"])
            states.add(state)
            providers = defaultdict(list)
            for guid, plugins in self.plugins.items():
                enabled = guid in self.roots or guid in self.selected or self.pins[guid].enabled
                if not plugins and tied_guids(guid) and guid in self.pins and self.manager._downloaded_key(self.pins[guid]):
                    providers[guid.casefold()].append(Provider(guid, enabled, ""))
                for plugin in plugins:
                    providers[plugin.guid.casefold()].append(Provider(guid, enabled, plugin.version))
            unique = {}
            duplicates = {}
            for key, items in providers.items():
                active = [item for item in items if item.enabled] or items
                if len(active) > 1:
                    duplicates[key] = active
                unique[key] = active[0]
            roots = [r for g in self.roots for r in requirements(g, self.plugins[g])]
            plan = plan_dependencies(name, roots, unique,
                                     lambda g: requirements(g, self.plugins.get(g, [])), self.catalog)
            plan.roots = self.roots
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
        for key, items in providers.items():
            projected = [p for p in items if p.enabled or p.pin_guid in plan.enable]
            conflicts = duplicates.get(key, projected)
            if len(conflicts) > 1 and any(item.pin_guid in touched for item in conflicts):
                plan.problems.append(self._duplicate(key, conflicts))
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
        active = {g for g, p in self.pins.items() if p.enabled} | set(plan.enable) | set(self.roots) | set(plan.cached)
        # Replacing a package can remove a bundled API used by an unrelated enabled mod.
        replaced = (self.proposed | set(plan.cached)) & self.installed.keys()
        if replaced:
            old = [plugin for g in replaced for plugin in self.installed[g]]
            new = [plugin for g in active for plugin in self.plugins[g]]
            for guid, plugins in self.installed.items():
                if guid in replaced:
                    continue
                for reason in requirements(guid, plugins):
                    if satisfies(old, [reason]) and not satisfies(new, [reason]):
                        plan.problems.append(f"Changing this version would leave {guid} without {reason.guid}")
        for guid in active:
            for plugin in self.plugins[guid]:
                for other in plugin.incompatibilities:
                    for provider in providers[other.casefold()]:
                        if provider.pin_guid in active and (guid in touched or provider.pin_guid in touched):
                            plan.problems.append(f"{plugin.guid} is incompatible with {other}")
        return plan

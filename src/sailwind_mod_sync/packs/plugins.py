"""Plugin declarations for one pack. A package is the unit of installation."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from sailwind_mod_sync.game.plugin_metadata import PluginMetadata
from sailwind_mod_sync.models import CatalogEntry, ModPack
from sailwind_mod_sync.packs.dependencies import Provider


def bundled(guid: str, plugins: list[PluginMetadata], entry: CatalogEntry | None) -> list[PluginMetadata]:
    """A package's own plugin may declare a different catalog alias than the pin."""
    if len(plugins) < 2:
        return []
    parent = guid.casefold()
    declared = {p.guid.casefold() for p in plugins}
    if parent not in declared and entry:
        aliases = {g.casefold() for g in [entry.primary_guid, *entry.guids]} & declared
        if len(aliases) == 1:
            parent = aliases.pop()
    return [p for p in plugins if p.guid.casefold() != parent]


def providers_for(plugins: dict[str, list[PluginMetadata]], enabled: set[str]) -> dict[str, list[Provider]]:
    providers = defaultdict(list)
    for guid, declarations in plugins.items():
        for p in declarations:
            providers[p.guid.casefold()].append(Provider(guid, guid in enabled, p.version))
    return providers


@dataclass
class PluginInventory:
    pack: ModPack
    plugins: dict[str, list[PluginMetadata]]
    included: dict[str, list[PluginMetadata]]

    def providers(self) -> dict[str, list[Provider]]:
        return providers_for(self.plugins, {p.guid for p in self.pack.mods if p.enabled})

    def owners(self) -> dict[str, str]:
        # Settings can be edited for disabled mods. Prefer a live provider when both exist.
        result = {pin.guid.casefold(): pin.guid for pin in self.pack.mods}
        for key, copies in self.providers().items():
            result[key] = max(copies, key=lambda p: (p.enabled, p.pin_guid.casefold() == key)).pin_guid
        return result

    def children(self) -> dict[str, list[PluginMetadata]]:
        return self.included

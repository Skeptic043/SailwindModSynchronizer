"""Exercise catalog entries against the layouts of their public release assets.

Fixtures contain filenames only, captured from the named release tags. They do
not redistribute or execute third-party binaries and require no network access.
"""

import io
import json
import zipfile
from pathlib import Path

import pytest

from sailwind_mod_sync.catalog.mvc import merge_catalog
from sailwind_mod_sync.http_util import HttpError
from sailwind_mod_sync.library.download import ensure_mod_artifact
from sailwind_mod_sync.library.store import LibraryStore
from sailwind_mod_sync.paths import AppPaths


# Each source is https://github.com/{repo}/releases/tag/{release tag}.
# GUIDs were verified from BepInPlugin attributes in those released DLLs.
RELEASE_LAYOUTS = [
    (
        "alesparise/FFLParaw-Sailwind-Mod",
        "pr0skynesis.paraw",
        "v0.0.0-beta.4",
        "Paraw.zip",
        (
            "Paraw/FFLParaw.dll",
            "Paraw/FFLParawScripts.dll",
            "Paraw/paraw",
            "Paraw/shipyardlib",
            "Paraw/ShipyardLib.dll",
        ),
    ),
    (
        "airenelias/SailwindMods",
        "com.airenelias.freehandcharting",
        "1.0.1",
        "FreehandCharting-1.0.1.zip",
        (
            "BepInEx/plugins/FreehandCharting/FreehandCharting.dll",
            "BepInEx/plugins/FreehandCharting/FreehandCharting.assets",
        ),
    ),
    (
        "AugSphere/BetterDrag",
        "com.AugSphere.BetterDrag",
        "v1.4.0",
        "BetterDrag-1.4.0.zip",
        (
            "BetterDrag-1.4.0/BetterDrag/BetterDrag.dll",
        ),
    ),
    (
        "bryon82/SailwindBetterNPCBoats",
        "com.raddude.betternpcboats",
        "v0.3.1",
        "BetterNPCBoats-0.3.1.zip",
        (
            "BetterNPCBoats/BetterNPCBoats.dll",
        ),
    ),
    (
        "DiamondMiner99/sailwind-handoverhand",
        "com.diamondminer99.handoverhand",
        "v0.1.2",
        "SailwindHandOverHand-v0.1.2.zip",
        (
            "BepInEx/plugins/SailwindHandOverHand/SailwindHandOverHand.dll",
        ),
    ),
    (
        "DiamondMiner99/sailwind-playermodel",
        "com.diamondminer99.playermodel",
        "v0.2.5",
        "SailwindPlayerModel-v0.2.5.zip",
        (
            "BepInEx/plugins/SailwindPlayerModel/SailwindPlayerModel.dll",
        ),
    ),
    (
        "DiamondMiner99/sailwind-threesheets",
        "com.diamondminer99.threesheets",
        "v0.2.2",
        "ThreeSheets-v0.2.2.zip",
        (
            "BepInEx/plugins/ThreeSheets/ThreeSheets.dll",
        ),
    ),
    (
        "Dixiecapt/Sailwind-InstrumentDisplay-MOD",
        "com.dixiecapt.sailwind.marinershud",
        "Instrument-Display_v3.0.2",
        "InstrumentDisplay_3.0.2.zip",
        (
            "manifest.json",
            "icon.png",
            "README.md",
            "InstrumentDisplay.dll",
            "Guide.html",
            "discord_post.md",
            "InstrumentDisplayPlugin.cs",
        ),
    ),
    (
        "DogEggz01/MoreDreams",
        "DogEggz.MoreDreams",
        "1.0.0",
        "MoreDreams-1.0.0.zip",
        (
            "MoreDreams/MoreDreams.dll",
        ),
    ),
    (
        "DogEggz01/Propeller",
        "DogEggz.JetPump",
        "1.2.4",
        "Propeller-1.2.4.zip",
        (
            "Propeller/Propeller.dll",
            "Propeller/assets/dogeggz.jetpump.assets",
        ),
    ),
    (
        "DogEggz01/TobaccoPotAndCigar",
        "DogEggz.Cigar",
        "1.2.8",
        "TobaccoPotAndCigar-1.2.8.zip",
        (
            "TobaccoPotAndCigar/TobaccoPotAndCigar.dll",
            "TobaccoPotAndCigar/assets/dogeggz.cigar.assets",
        ),
    ),
    (
        "foxyv/DizzyFirewoodBundle",
        "com.dizzy.sailwind.firewoodbundle",
        "v0.15.9",
        "Dizzy.FirewoodBundle-0.15.9.zip",
        (
            "Dizzy.FirewoodBundle/Dizzy.FirewoodBundle.Core.dll",
            "Dizzy.FirewoodBundle/Dizzy.FirewoodBundle.dll",
            "Dizzy.FirewoodBundle/LICENSE",
        ),
    ),
    (
        "JohnGilb/SailwindVirtualCrew",
        "com.zorkinian.virtualcrew",
        "0.3.2",
        "SailwindVirtualCrew.zip",
        (
            "SailwindVirtualCrew/SailwindVirtualCrew.Core.dll",
            "SailwindVirtualCrew/SailwindVirtualCrew.dll",
            "SailwindVirtualCrew/LICENSE.txt",
            "SailwindVirtualCrew/Lines/barks.txt",
            "SailwindVirtualCrew/Lines/chat.txt",
            "SailwindVirtualCrew/Lines/navigator.txt",
            "SailwindVirtualCrew/Lines/reactions.txt",
        ),
    ),
    (
        "KeeviDev/SailwindDeftHands",
        "com.keevi.defthands",
        "v2.0.0",
        "DeftHands-2.0.0.zip",
        (
            "DeftHands/DeftHands.dll",
            "DeftHands/DeftHands.xml",
        ),
    ),
    (
        "Kemylar/KemyNavigationTools",
        "com.larsonlogistics.sailwind.navsuite",
        "v1.2.2",
        "KemyNavigationToolsv1.2.2.zip",
        (
            "KemyNavigationTools/Inclinometer.dll",
            "KemyNavigationTools/navigation_suite_assets",
        ),
    ),
    (
        "NANDbrew/BorderExpander",
        "com.nandbrew.borderexpander",
        "v0.6.3",
        "com.nandbrew.borderexpander-0.6.3.zip",
        (
            "BorderExpander/BorderExpander.dll",
        ),
    ),
    (
        "NANDbrew/scrambled-seas",
        "com.nandbrew.scrambledseas",
        "v7.3.2",
        "ScrambledSeas_732.zip",
        (
            "ScrambledSeas.dll",
            "scrambledseas.assets",
            "scrambledseas.assets.manifest",
        ),
    ),
    (
        "NANDbrew/ShipShape",
        "com.nandbrew.shipshape",
        "v1.5.0",
        "com.nandbrew.shipshape-1.5.0.zip",
        (
            "ShipShape/ShipShape.dll",
        ),
    ),
    (
        "Skeptic043/Chartroom-at-Sea",
        "com.skeptic043.sailwind.chartroomatsea",
        "v0.4.8",
        "ChartroomAtSea-0.4.8.zip",
        (
            "BepInEx/plugins/ChartroomAtSea/ChartroomAtSea.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "THIRD-PARTY-NOTICES.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/Sailwind-Drop-Safety",
        "com.skeptic043.sailwind.dropsafety",
        "v1.1.1",
        "DropSafety-1.1.1.zip",
        (
            "BepInEx/plugins/DropSafety/DropSafety.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/Sailwind-Fast-Forward",
        "local.sailwind.fastforward",
        "v1.3.1",
        "SailwindFastForward-1.3.1.zip",
        (
            "BepInEx/plugins/SailwindFastForward/SailwindFastForward.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/sailwind-new-beginnings",
        "com.skeptic043.sailwind.newbeginnings",
        "v1.10.0",
        "NewBeginnings-1.10.0.zip",
        (
            "BOAT_AUTHORS.md",
            "BepInEx/plugins/NewBeginnings/NewBeginnings.dll",
            "CHANGELOG.md",
            "LICENSE",
            "PORT_AUTHORS.md",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/Sailwind-Radio",
        "local.sailwind.radio",
        "v1.7.3",
        "SailwindRadio-1.7.3.zip",
        (
            "ASSET_LICENSES.md",
            "BepInEx/plugins/SailwindRadio/NLayer.dll",
            "BepInEx/plugins/SailwindRadio/SailwindRadio.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "THIRD_PARTY_NOTICES.md",
            "icon.png",
            "licenses/CC-BY-NC-4.0.txt",
            "licenses/NLayer.txt",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/SailwindReceiptAlert",
        "skeptic043.sailwind.receiptalert",
        "v1.1.1",
        "SailwindReceiptAlert-1.1.1.zip",
        (
            "BepInEx/plugins/SailwindReceiptAlert/SailwindReceiptAlert.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "sum-rock/MoreSailwindSails",
        "com.august.moresailwindsails",
        "v0.4.3",
        "com.august.moresailwindsails-0.4.3.zip",
        (
            "MoreSailwindSails/MoreSailwindSails.dll",
        ),
    ),
    (
        "DogEggz01/EconomyOverhaul",
        "DogEggz.EconomyOverhaul",
        "1.2.4",
        "EconomyOverhaul-1.2.4.zip",
        (
            "EconomyOverhaul/EconomyOverhaul.dll",
        ),
    ),
    (
        "NANDbrew/HeadBonker",
        "com.nandbrew.headbonker",
        "v0.0.3",
        "HeadBonker.zip",
        (
            "HeadBonker/bonk.wav",
            "HeadBonker/HeadBonker.dll",
        ),
    ),
    (
        "DogEggz01/Hercules-Throw",
        "com.DogEggz.HerculesThrow",
        "0.2.0",
        "HerculesThrow-0.2.0.zip",
        (
            "HerculesThrow/HerculesThrow.dll",
        ),
    ),
    (
        "ExocetC3i/Sailwind_WaterIntakeModifier",
        "com.Exocet.WaterIntakePatch",
        "1.0.0",
        "WaterIntakePatch.zip",
        (
            "WaterIntakePatch/WaterIntakePatch.dll",
        ),
    ),
    (
        "JohnGilb/SailwindPhysicsTuning",
        "com.johng.physicstuning",
        "1.0.0",
        "PhysicsTuning.dll",
        (
            "PhysicsTuning.dll",
        ),
    ),
    (
        "Kemylar/SailwindWaterPushRestored",
        "com.kemylar.sailwind.waterpushrestored",
        "v1.0.2",
        "SailwindWaterPushRestored.dll",
        (
            "SailwindWaterPushRestored.dll",
        ),
    ),
    (
        "GilanRanger/GreatLakesSailwind",
        "com.greatlakes.navigation",
        "0.3.0",
        "GreatLakes-0.3.0.zip",
        (
            "CHANGELOG.md",
            "Companion/map.html",
            "Companion/README.txt",
            "icon.png",
            "LICENSE",
            "manifest.json",
            "plugins/GreatLakes/ATTRIBUTION.md",
            "plugins/GreatLakes/coastline.bin",
            "plugins/GreatLakes/fetch.bin",
            "plugins/GreatLakes/GreatLakes.Celestial.dll",
            "plugins/GreatLakes/GreatLakes.Charts.dll",
            "plugins/GreatLakes/GreatLakes.Coast.dll",
            "plugins/GreatLakes/GreatLakes.Layout.dll",
            "plugins/GreatLakes/GreatLakes.Nav.dll",
            "plugins/GreatLakes/GreatLakes.Plugin.dll",
            "plugins/GreatLakes/GreatLakes.Weather.dll",
            "plugins/GreatLakes/hyg-filtered.bin",
            "plugins/GreatLakes/hyg-LICENSE.txt",
            "plugins/GreatLakes/map_alankh.png",
            "plugins/GreatLakes/map_emerald.png",
            "plugins/GreatLakes/map_georef.txt",
            "plugins/GreatLakes/map_medi.png",
            "plugins/GreatLakes/map_ocean.png",
            "plugins/GreatLakes/port_names.txt",
            "plugins/GreatLakes/ports.bin",
            "plugins/GreatLakes/regions.txt",
            "plugins/GreatLakes/stars-named.json",
            "plugins/GreatLakes/watercolors.txt",
            "plugins/GreatLakes/windzones.txt",
            "README.md",
        ),
    ),
    (
        "Skeptic043/ship-shuffle",
        "com.skeptic043.sailwind.shipshuffle",
        "v1.0.4",
        "ShipShuffle-1.0.4.zip",
        (
            "BepInEx/plugins/ShipShuffle/ShipShuffle.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "DiamondMiner99/sailwind-rigbalance",
        "com.sailwindrigbalance.mod",
        "v0.19.1",
        "SailwindRigBalance-v0.19.1.zip",
        (
            "BepInEx/plugins/SailwindRigBalance/SailwindRigBalance.dll",
        ),
    ),
    (
        "winterspices/AgeOfExploration",
        "com.winter.ageofexploration",
        "v0.3.1",
        "AgeOfExploration.zip",
        (
            "AgeOfExploration/exploration",
            "AgeOfExploration/exploration.dll",
            "AgeOfExploration/exploration.manifest",
            "AgeOfExploration/explorationbridge.dll",
            "AgeOfExploration/explorationscenery",
            "AgeOfExploration/explorationscenery.manifest",
        ),
    ),
    (
        "KeeviDev/SailwindKeeviFixes",
        "com.keevi.fixes",
        "v1.2.0",
        "KeeviFixes-1.2.0.zip",
        (
            "KeeviFixes/KeeviFixes.dll",
        ),
    ),
    (
        "TheOriginOfAllEvil/The-Gaff-Pack",
        "com.TheOriginOfAllEvil.S_Topsail1",
        "v0.4.0",
        "Crystal.Isles.Sail.Pack.0.4.0.zip",
        (
            "Crystal Isles Sail Pack/s_jackyard_gaff_136",
            "Crystal Isles Sail Pack/s_jackyard_gaff_136.manifest",
            "Crystal Isles Sail Pack/S_Jackyard1_Patcher.dll",
            "Crystal Isles Sail Pack/s_topsail_gaff_135",
            "Crystal Isles Sail Pack/s_topsail_gaff_135.manifest",
            "Crystal Isles Sail Pack/S_Topsail1_Patcher.dll",
        ),
    ),
    (
        "DogEggz01/WindTotem",
        "DogEggz.WindTotem",
        "1.0.6",
        "WindTotem-1.0.6.zip",
        (
            "WindTotem/WindTotem.dll",
            "WindTotem/windtotem_assets",
        ),
    ),
    (
        "g1llez/sailwind-islandtime",
        "gillez.islandtime",
        "v1.0.0",
        "IslandTime_v1.0.0.zip",
        (
            "IslandTime/IslandTime.dll",
            "IslandTime/README.txt",
        ),
    ),
    (
        "DogEggz01/PlayerheightandWeight",
        "DogEggz.PlayerHeightandWeight",
        "1.0.1",
        "PlayerHeightandWeight-1.0.1.zip",
        (
            "PlayerHeightandWeight/PlayerHeightandWeight.dll",
        ),
    ),
    (
        "BryanP-JP19/SailwindSeaLifeMod",
        "com.yourname.sailwind.sealifeplugin",
        "0.1.20",
        "SeaLifeMod-0.1.20.zip",
        (
            "SeaLifeMod/SeaLifeMod",
            "SeaLifeMod/SeaLifeMod.dll",
            "SeaLifeMod/SeaLifeMod.manifest",
            "SeaLifeMod/assets",
            "SeaLifeMod/assets.manifest",
        ),
    ),
    (
        "ExocetC3i/Sailwind_PushToToggleInputs",
        "com.sailwind.movementwinchtoggles",
        "v1.0.1",
        "Sailwind_PushToToggleInputs.zip",
        (
            "Sailwind_PushToToggleInputs/PushToToggleInputs.dll",
        ),
    ),
    (
        "AppSailwindMods/SailwindModdingHelper",
        "com.app24.sailwindmoddinghelper",
        "2.1.1",
        "SailwindModdingHelper.zip",
        (
            "README.md",
            "icon.png",
            "manifest.json",
            "plugins/Newtonsoft.Json.dll",
            "plugins/SailwindModdingHelper.dll",
            "plugins/alcohols.json",
            "plugins/regions/AlAnkh.json",
            "plugins/regions/Emerald.json",
            "plugins/regions/Medi.json",
            "plugins/regions/PlayableArea.json",
        ),
    ),
    (
        "JohnGilb/SailwindFixes",
        "com.user.zorkfixes",
        "1.0.0",
        "ZorkFixes.dll",
        (
            "ZorkFixes.dll",
        ),
    ),
    (
        "ExocetC3i/VirtualCrew_CaptainSetsWatches",
        "com.sailwind.removefirstofficerrequirement",
        "v1.0.4",
        "RemoveFirstOfficerRequirement.zip",
        (
            "RemoveFirstOfficerRequirement/RemoveFirstOfficerRequirement.dll",
        ),
    ),
    (
        "foxyv/DizzyClothesline",
        "com.dizzy.sailwind.clothesline",
        "v0.3.22",
        "Dizzy.Clothesline-0.3.22.zip",
        (
            "Dizzy.Clothesline/Dizzy.Clothesline.dll",
            "Dizzy.Clothesline/LICENSE",
        ),
    ),
    (
        "FluffyJesus/Hanging-Hammocks",
        "fluffyjesus.sailwind.hanginghammock",
        "1.2.1",
        "HangingHammock.zip",
        (
            "HangingHammock/HangingHammock.dll",
        ),
    ),
    (
        "FluffyJesus/Gloriana-Dinghy",
        "oldchroniandinghy",
        "1.0",
        "OldChronianDinghy.zip",
        (
            "OldChronianDinghy/OldChronianDinghy.dll",
        ),
    ),
    (
        "NANDbrew/ChronianMugFix",
        "com.nandbrew.ChronianMugFix",
        "v0.0.1",
        "ChronianMugFix.dll",
        (
            "ChronianMugFix.dll",
        ),
    ),
    (
        "DogEggz01/Tentandplank",
        "DogEggz.TentandPlank",
        "1.0.1",
        "TentandPlank-1.0.1.zip",
        (
            "TentandPlank/TentandPlank.dll",
        ),
    ),
    (
        "DogEggz01/BetterTradeBook",
        "DogEggz.BetterTradeBook",
        "1.0.1",
        "BetterTradeBook-1.0.1.zip",
        (
            "BetterTradeBook/BetterTradeBook.dll",
        ),
    ),
    (
        "Dixiecapt/Dangerous-Waters",
        "com.roy.dangerouswaters",
        "0.1.3",
        "DangerousWaters-0.1.3.zip",
        (
            "DangerousWaters/DangerousWaters.dll",
            "DangerousWaters/CaelanorHatchFix.dll",
            "DangerousWaters/CaelanorMastPlatforms.dll",
            "DangerousWaters/dwpirates",
            "DangerousWaters/dwpirates.manifest",
            "DangerousWaters/Sounds/cannon_1.wav",
        ),
    ),
    (
        "Dixiecapt/Oasis-Trading-Company",
        "com.dixiecapt.sailwind.oasishousefix",
        "Oasis_Trading_Company_1.4.8",
        "OasisTradingCompanyEstates-1.4.8-thunderstore.zip",
        (
            "OasisHouseFix.dll",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "FluffyJesus/Topsail-Crossyards",
        "fluffyjesus.sailwind.topsailyards",
        "1.0.7",
        "TopsailCrossyards.zip",
        (
            "TopsailYards/TopsailYards.deps.json",
            "TopsailYards/TopsailYards.dll",
            "TopsailYards/TopsailYards.pdb",
        ),
    ),
    (
        "FluffyJesus/Studding-Sails",
        "fluffyjesus.sailwind.studdingsails",
        "1.4.1",
        "StuddingSails.zip",
        (
            "StuddingSails/StuddingSails.dll",
        ),
    ),
    (
        "NANDbrew/TalkativeNPCs",
        "com.nandbrew.npctalker",
        "v1.0.0",
        "TalkativeNPCs.zip",
        (
            "TalkativeNPCs/MeanieBridge.dll",
            "TalkativeNPCs/npctalker.assets",
            "TalkativeNPCs/npctalker.manifest",
            "TalkativeNPCs/TalkativeNPCs.dll",
        ),
    ),
    (
        "Skeptic043/sailwind-alarm-clock",
        "com.skeptic043.sailwind.alarmclock",
        "v0.3.0",
        "AlarmClock-0.3.0.zip",
        (
            "BepInEx/plugins/AlarmClock/AlarmClock.dll",
            "BepInEx/plugins/AlarmClock/sounds/SOURCES.md",
            "BepInEx/plugins/AlarmClock/sounds/bright-clock-loop.wav",
            "BepInEx/plugins/AlarmClock/sounds/bright-clock-tail.wav",
            "BepInEx/plugins/AlarmClock/sounds/warm-clock-loop.wav",
            "BepInEx/plugins/AlarmClock/sounds/warm-clock-tail.wav",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "NANDbrew/DynamicSailCenter",
        "com.nandbrew.DynamicSailCenter",
        "v0.0.2",
        "DynamicSailCenter.dll",
        (
            "DynamicSailCenter.dll",
        ),
    ),
    (
        "NANDbrew/DockClippingPatch",
        "com.nandbrew.dockclippingpatch",
        "v0.0.1",
        "DockClippingPatch.dll",
        (
            "DockClippingPatch.dll",
        ),
    ),
    (
        "Dixiecapt/Better-Stoves",
        "com.dixiecapt.sailwind.betterstoves",
        "v1.0.20",
        "BetterStoves-1.0.20-thunderstore.zip",
        (
            "BetterStoves.dll",
            "Better_Stoves_Catalogue.html",
            "Better_Stoves_Catalogue.pdf",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "THIRD_PARTY.md",
            "cabinstove",
            "galleyrange",
            "hearthstoves",
            "icon.png",
            "manifest.json",
            "tinystove",
        ),
    ),
    (
        "FluffyJesus/HatchTarp",
        "yourname.hatchtarp",
        "1.0.0",
        "HatchTarp.zip",
        (
            "HatchTarp/HatchTarp.dll",
        ),
    ),
    (
        "KeeviDev/SailwindPerformanceTweaks",
        "com.keevi.performancetweaks",
        "v1.1.0",
        "PerformanceTweaks-1.1.0.zip",
        (
            "PerformanceTweaks/PerformanceTweaks.dll",
        ),
    ),
    (
        "Viking-D-Mike/MusicMod",
        "com.vikingdmike.musicmod",
        "v1.3.0",
        "MusicMod-1.3.0.zip",
        (
            "CHANGELOG.md",
            "LaudMod.dll",
            "README.md",
            "icon.png",
            "laud_bundle",
            "manifest.json",
        ),
    ),
    (
        "DogEggz01/ShipwrightTransportation",
        "DogEggz.ShipwrightTransport",
        "0.2.2",
        "ShipwrightAndTransport-0.2.2.zip",
        (
            "ShipwrightAndTransport/ShipwrightAndTransport.dll",
            "ShipwrightAndTransport/assets/dogeggz.shipwrighttransport.assets",
        ),
    ),
    (
        "Skeptic043/Sailwind-Easy-Sweeper",
        "com.skeptic043.sailwind.easysweeper",
        "v0.1.3",
        "EasySweeper-0.1.3.zip",
        (
            "BepInEx/plugins/EasySweeper/EasySweeper.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/sailwind-custom-paintings",
        "com.skeptic043.sailwind.custompaintings",
        "v0.2.4",
        "CustomPaintings-0.2.4.zip",
        (
            "BepInEx/plugins/CustomPaintings/CustomPaintings.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Dixiecapt/FurstMate",
        "com.roy.furstmate",
        "v0.9.8-beta",
        "FurstMate-0.9.8-thunderstore.zip",
        (
            "FurstMate.dll",
            "FurstMate_Manual.pdf",
            "README.md",
            "furstbird",
            "furstcat",
            "furstmate",
            "icon.png",
            "manifest.json",
            "Sounds/attack.wav",
            "Sounds/bark.wav",
            "Sounds/barking.wav",
            "Sounds/bird_alarm.wav",
            "Sounds/bird_beat1.wav",
        ),
    ),
    (
        "FluffyJesus/Sail-Damage",
        "kap.saildamage",
        "1.0.6",
        "SailDamage.zip",
        (
            "SailDamage/SailDamage.dll",
            "SailDamage/ship-bell.wav",
        ),
    ),
    (
        "DiamondMiner99/sailwind-hideui",
        "com.diamondminer99.hideui",
        "v0.1.1",
        "SailwindHideUI-v0.1.1.zip",
        (
            "BepInEx/plugins/SailwindHideUI/SailwindHideUI.dll",
        ),
    ),
    # Regnion's paint releases carry no version number; the tag is the version.
    # One file per folder of the published layout; Custom Ship Paints keeps nested ship and paint folders.
    (
        "Regnion/Custom-Ship-Paints",
        "local.customshippaint",
        "textures",
        "CustomShipPaint.zip",
        (
            "CustomShipPaint/Baghlah/Common/dhow large_hull_exterior_paint_Albedo.png",
            "CustomShipPaint/Baghlah/Ebony/dhow large_hull_exterior_paint_Albedo.png",
            "CustomShipPaint/Baghlah/Ivory/dhow large_hull_exterior_paint_Albedo.png",
            "CustomShipPaint/Baghlah/Walnut/dhow large_hull_exterior_paint_Albedo.png",
            "CustomShipPaint/Baghlah/ship.txt",
            "CustomShipPaint/Brig/Continental/medi medium paint Diffuse Color.png",
            "CustomShipPaint/Brig/Grayscale/medi medium paint Diffuse Color.png",
            "CustomShipPaint/Brig/Hansa/medi medium paint Diffuse Color @hull_extra_004.png",
            "CustomShipPaint/Brig/ship.txt",
            "CustomShipPaint/Cog/Grayscale/medi small paint Diffuse Color @SE_parts_cog.png",
            "CustomShipPaint/Cog/Hansa/medi small paint Diffuse Color @SE_parts_cog.png",
            "CustomShipPaint/Cog/Navy Oak/medi small paint Diffuse Color @SE_parts_cog.png",
            "CustomShipPaint/Cog/ship.txt",
            "CustomShipPaint/CustomShipPaint.dll",
            "CustomShipPaint/README.txt",
        ),
    ),
    (
        "Regnion/Custom-Aelasyl-Paints",
        "local.customaelasylpaint",
        "textures",
        "CustomAelasylPaint.zip",
        (
            "CustomAelasylPaint/CustomAelasylPaint.dll",
            "CustomAelasylPaint/Interceptor/CAE_extras2.png",
            "CustomAelasylPaint/Interceptor/decals/0_TRIM__arch_braid.obj",
            "CustomAelasylPaint/Interceptor/decals/cot/cot.obj",
            "CustomAelasylPaint/Interceptor/decals/doors/closet_pantry_p_knob0.obj",
            "CustomAelasylPaint/README.txt",
        ),
    ),
    (
        "KaelKacz/sail-master",
        "SailMaster",
        "1.2",
        "SailMaster-1.2.zip",
        (
            "SailMaster/Newtonsoft.Json.dll",
            "SailMaster/SailMaster.dll",
        ),
    ),
    (
        "FluffyJesus/Sail-Customization",
        "fluffyjesus.sailwind.sailemblems",
        "1.2.2",
        "SailEmblems.zip",
        (
            "SailEmblems/SailEmblems.dll",
        ),
    ),
    (
        "Viking-D-Mike/SailorsKeepsakes",
        "com.vikingdmike.adornosmod",
        "v1.2.0",
        "SailorsKeepsakes-1.2.0.zip",
        (
            "CHANGELOG.md",
            "README.md",
            "icon.png",
            "manifest.json",
            "plugins/AdornosMod.dll",
            "plugins/Shields/Kite/README.txt",
            "plugins/Shields/Kite/black_saltire.png",
            "plugins/Shields/Kite/chevrons.png",
            "plugins/Shields/Kite/halves.png",
            "plugins/Shields/Kite/lozenges.png",
        ),
    ),
    (
        "Skeptic043/sailwind-voyage-recorder",
        "com.skeptic043.sailwind.voyagerecorder",
        "v0.4.9",
        "VoyageRecorder-0.4.9.zip",
        (
            "BepInEx/plugins/VoyageRecorder/VoyageRecorder.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "TheOriginOfAllEvil/Shroud-Small-Standalone",
        "com.TheOriginOfAllEvil.riverSloop",
        "1.4.0",
        "Shattered.Seas.Small_v1.4.0.zip",
        (
            "Shattered Seas Small/ShatteredSeas_ScriptHandler.dll",
            "Shattered Seas Small/shroud small",
            "Shattered Seas Small/shroud small.manifest",
            "Shattered Seas Small/ShroudSmallPatcher.dll",
        ),
    ),
    (
        "Dixiecapt/Vittles",
        "com.dixiecapt.sailwind.vittles",
        "v1.0.78-beta",
        "Vittles-1.0.78-thunderstore.zip",
        (
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "THIRD_PARTY.md",
            "Vittles.dll",
            "Vittling_Book.pdf",
            "icon.png",
            "manifest.json",
            "vittles",
        ),
    ),
    (
        "Dixiecapt/BaseCamp",
        "com.dixiecapt.sailwind.basecamp",
        "v0.1.4-beta",
        "BaseCamp-0.1.4-thunderstore.zip",
        (
            "Base Camp - Guide.pdf",
            "BaseCamp.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "NANDbrew/ThrowableRopes",
        "com.nandbrew.throwableropes",
        "v0.1.0",
        "com.nandbrew.throwableropes-0.1.0.zip",
        (
            "ThrowableRopes/ThrowableRopes.dll",
        ),
    ),
    (
        "Dixiecapt/Merchant-Landholdings",
        "com.dixiecapt.sailwind.farming",
        "v0.37.12-beta",
        "MerchantLandholdings-0.37.12-thunderstore.zip",
        (
            "CHANGELOG.md",
            "LICENSE",
            "Merchant Landholdings - Land Planner Manual.pdf",
            "Merchant Landholdings - Real Estate Catalogue.pdf",
            "README.md",
            "SailwindFarming.dll",
            "aestraabbey",
            "cliffcut",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "Dixiecapt/Tamarack-Island",
        "com.dixiecapt.sailwind.martellotower",
        "v0.22.21-beta",
        "TamarackIslandAndDalkeyReef-0.22.21-thunderstore.zip",
        (
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "Tamarack Island & Dalkey Reef - The Tamarack Book.pdf",
            "TamarackIsland.dll",
            "icon.png",
            "manifest.json",
            "martellotower",
            "dalkey/CREDITS.txt",
            "dalkey/dalkey_calm.bin",
            "dalkey/dalkey_detail.png",
            "dalkey/dalkey_ground.bin",
            "dalkey/dalkey_ground.png",
        ),
    ),
    (
        "FluffyJesus/San_Juan",
        "sanjuan.ship",
        "1.1.1",
        "SanJuanShip.zip",
        (
            "SanJuanShip/SanJuanShip.dll",
            "SanJuanShip/sanjuan",
        ),
    ),
    (
        "Viking-D-Mike/MessageInABottle",
        "vikingdmike.treasurehunt",
        "v1.0.0",
        "MessageInABottle-1.0.0.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "icon.png",
            "plugins/TesoroMod.dll",
            "plugins/tesoro_bundle",
            "plugins/botella_rota.wav",
        ),
    ),
    (
        "Viking-D-Mike/ThrowingHooks",
        "vikingdmike.grapplinghook",
        "v1.0.5",
        "VDMThrowingHooks-1.0.5.zip",
        (
            "CHANGELOG.md",
            "GarfioMod.dll",
            "README.md",
            "garfio_bundle",
            "icon.png",
            "manifest.json",
        ),
    ),
    (
        "FluffyJesus/Terra_Incognita",
        "com.terraincognita",
        "0.1.2",
        "TerraIncognita.zip",
        (
            "TerraIncognita/TerraIncognita.dll",
            "TerraIncognita/terra_incognita",
        ),
    ),
    (
        "Skeptic043/Sailwind-HelmVR",
        "com.skeptic043.sailwind.helmvr",
        "v0.11.2",
        "HelmVR-0.11.2.zip",
        (
            "BepInEx/plugins/HelmVR/HelmVR.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "manifest.json",
        ),
    ),
    (
        "FluffyJesus/Breathing-lateens",
        "com.breathinglateens.sailwind",
        "1.0.2",
        "BreathingLateens.zip",
        (
            "BreathingLateens/BreathingLateens.dll",
        ),
    ),
    # Representative files per top-level subtree of the 597-file release ZIP.
    (
        "Regnion/Swan-class_Sloop-of-War",
        "com.swan.ship",
        "1.1.1",
        "Swan_Release_1.1.1.zip",
        (
            "Swan/Swan.dll",
            "Swan/FEATURES.md",
            "Swan/LICENSE.txt",
            "Swan/README.md",
            "Swan/SECOND_BOAT.md",
            "Swan/Sounds/swan_bell.wav",
        ),
    ),
    (
        "siskyn/Sailwind_SmartLanterns",
        "com.couladin.SmartLanterns",
        "0.0.4",
        "Smart_Lanterns.rar",
        (
            "Smart_Lanterns/Smart_Lanterns.dll",
        ),
    ),
    (
        "Viking-D-Mike/BooksAndPaints",
        "vikingdmike.booksandpaints",
        "v1.1.0",
        "BooksAndPaints-1.1.0.zip",
        (
            "plugins/BibliotecaMod.dll",
            "plugins/pintura_bundle",
        ),
    ),
    (
        "Dixiecapt/Gallus-Refit",
        "com.dixiecapt.sailwind.gallusholdfix",
        "v1.6.4",
        "GallusRefit-1.6.4-thunderstore.zip",
        (
            "GallusHoldFix.dll",
            "GallusRefitSupportPatch.dll",
            "GallusTextures/band_elm.png",
            "OldChronianReadable/gallus",
            "OldChronianReadable/gallus.manifest",
        ),
    ),
    (
        "Skeptic043/Sailwind-Mod-Profiler",
        "com.skeptic043.sailwind.modprofiler",
        "v0.2.8",
        "SailwindModProfiler-0.2.8.zip",
        ("BepInEx/plugins/SailwindModProfiler/SailwindModProfiler.dll",),
    ),
    (
        "FluffyJesus/Realistic-Skies",
        "com.kingcam16.realisticskies",
        "2.3.0F-5.1",
        "RealisticSkies.zip",
        (
            "RealisticSkies/RealisticSkies.dll",
            "RealisticSkies/realisticskies",
            "RealisticSkies/realisticskies.manifest",
            "RealisticSkies/realisticskies_assets",
        ),
    ),
    (
        "UnpaidNPC-SD/cape-mercy",
        "hu.lampoilisland.hordo",
        "v0.8.1",
        "CapeMercy-0.8.1.zip",
        (
            "LampOilIsland/LampOilIsland.dll",
            "LampOilIsland/CapeMercy/cm_ground.bin",
            "LampOilIsland/CapeMercy/cm_chart.png",
            "LampOilIsland/CREDITS.md",
        ),
    ),
    (
        "Dixiecapt/The-Starling",
        "dixiecapt.dispatchcutter",
        "v0.18.0-beta",
        "TheStarling-0.18.0-thunderstore.zip",
        (
            "DispatchCutter.dll",
            "dispatch",
            "rowboat",
            "CREDITS.txt",
        ),
    ),
    (
        "kygj42-alt/CoffeeInBottleMod",
        "com.sailwind.coffeeinbottle",
        "coffee1.0.0",
        "CoffeeInBottleMod.zip",
        ("CoffeeInBottleMod.dll",),
    ),
    (
        "DiamondMiner99/sailwind-blueprints",
        "com.diamondminer99.shipblueprints",
        "v0.1.1",
        "ShipBlueprints-v0.1.1.zip",
        ("BepInEx/plugins/ShipBlueprints/ShipBlueprints.dll",),
    ),
    (
        "JohnGilb/SailwindBlackBox",
        "com.johngilb.blackbox",
        "0.1.0",
        "BlackBox.zip",
        (
            "BlackBox/BlackBox.dll",
            "BlackBox/LICENSE.txt",
            "BlackBox/README.md",
        ),
    ),
    (
        "JohnGilb/SailwindPerformance",
        "com.johngilb.sailwindperformance",
        "1.3.1",
        "SailwindPerformance.zip",
        (
            "SailwindPerformance/LICENSE.txt",
            "SailwindPerformance/SailwindPerformance.dll",
        ),
    ),
    (
        "Skeptic043/Sailwind-Lowland-Craft",
        "com.skeptic043.sailwind.lowlandcraft",
        "v0.4.1",
        "LowlandCraft-0.4.1.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "LICENSES.md",
            "icon.png",
            "BepInEx/plugins/LowlandCraft/LowlandCraft.dll",
            "BepInEx/plugins/LowlandCraft/bundles/lemsteraak",
            "BepInEx/plugins/LowlandCraft/bundles/yacht",
        ),
    ),
    (
        "OatmealBowl/Steamwind",
        "net.steampacket.steamwind",
        "v0.6.1",
        "Steamwind-0.6.1.zip",
        (
            "BepInEx/plugins/Steamwind/LICENSE.md",
            "BepInEx/plugins/Steamwind/Steamwind.dll",
            "BepInEx/plugins/Steamwind/THIRD-PARTY-NOTICES.md",
        ),
    ),
    (
        "OatmealBowl/Puffin",
        "net.steampacket.puffin",
        "v0.6.2.1",
        "Puffin-0.6.2.1.zip",
        (
            "BepInEx/plugins/Puffin/LICENSE.md",
            "BepInEx/plugins/Puffin/Puffin.dll",
            "BepInEx/plugins/Puffin/SoundCredits.md",
            "BepInEx/plugins/Puffin/THIRD-PARTY-NOTICES.md",
        ),
    ),
    (
        "aladinkinach/Sailwind-Woodcutting-Mod",
        "local.aladin.sailwind.woodcutting",
        "v0.2.3",
        "SailwindWoodcutting.dll",
        ("SailwindWoodcutting.dll",),
    ),
    (
        "pander33/SailwindCoop",
        "com.sailwind.coop",
        "v0.20.2",
        "SailwindCoop-0.20.2.zip",
        (
            "BepInEx/patchers/SailwindCoop/SailwindCoop.Patcher.dll",
            "BepInEx/plugins/SailwindCoop/Facepunch.Steamworks.Win64.dll",
            "BepInEx/plugins/SailwindCoop/LiteNetLib.dll",
            "BepInEx/plugins/SailwindCoop/SailwindCoop.dll",
            "BepInEx/plugins/SailwindCoop/steam_api64.dll",
            "BepInEx/plugins/SailwindCoop/native/sailwind_opus.dll",
            "BepInEx/plugins/SailwindCoop/native/sailwind_rnnoise.dll",
            "BepInEx/plugins/SailwindCoop/sounds/landho.wav",
        ),
    ),
]

RELEASE_TAG_OVERRIDES = {
    # These releases put the parseable version in the name and use non-versioned tags.
    "BryanP-JP19/SailwindSeaLifeMod": "release",
    "Regnion/Swan-class_Sloop-of-War": "ship",
}

FIXED_PLUGIN_FOLDERS = {
    "winterspices/AgeOfExploration": "AgeOfExploration",
    "TheOriginOfAllEvil/The-Gaff-Pack": "Crystal Isles Sail Pack",
    "Dixiecapt/Better-Stoves": "BetterStoves",
}

RUNTIME_LAYOUT_FOLDERS = {
    "Dixiecapt/The-Starling": "DispatchCutter",
    "kygj42-alt/CoffeeInBottleMod": "CoffeeInBottleMod",
    "Viking-D-Mike/BooksAndPaints": "BibliotecaMod",
    "Dixiecapt/Gallus-Refit": "GallusRefitSupportPatch",
    "Viking-D-Mike/MusicMod": "LaudMod",
    "DogEggz01/ShipwrightTransportation": "ShipwrightAndTransport",
    "Dixiecapt/FurstMate": "FurstMate",
    "FluffyJesus/Sail-Damage": "SailDamage",
    "DiamondMiner99/sailwind-hideui": "SailwindHideUI",
    "Regnion/Custom-Ship-Paints": "CustomShipPaint",
    "Regnion/Custom-Aelasyl-Paints": "CustomAelasylPaint",
    "KaelKacz/sail-master": "SailMaster",
    "FluffyJesus/Sail-Customization": "SailEmblems",
    "Viking-D-Mike/SailorsKeepsakes": "AdornosMod",
    "Skeptic043/sailwind-voyage-recorder": "VoyageRecorder",
    "Viking-D-Mike/ThrowingHooks": "GarfioMod",
    "FluffyJesus/Terra_Incognita": "TerraIncognita",
    "Skeptic043/Sailwind-HelmVR": "HelmVR",
    "Regnion/Swan-class_Sloop-of-War": "Swan",
    "Skeptic043/Sailwind-Lowland-Craft": "LowlandCraft",
    "pander33/SailwindCoop": "SailwindCoop",
}


def _catalog_data():
    root = Path(__file__).resolve().parents[1] / "catalog"
    return (
        json.loads((root / "ModList.json").read_text(encoding="utf-8")),
        json.loads((root / "release_versions.json").read_text(encoding="utf-8")),
    )


def test_supplemental_catalog_has_unique_matching_release_entries():
    mods, versions = _catalog_data()
    # A fork may keep its original's GUID, so each source is a GUID and repository pair.
    mod_sources = [(item["guid"], item["repo"]) for item in mods]
    version_sources = [(item["guid"], item["repo"]) for item in versions]
    assert len(mod_sources) == len(set(mod_sources))
    assert len(version_sources) == len(set(version_sources))
    assert set(mod_sources) == set(version_sources)


def test_unavailable_or_obsolete_mods_are_not_listed():
    mods, versions = _catalog_data()
    removed = {"archie.Logbook", "DogEggz.Moorlinefix", "com.dizzy.sailwind.calendar"}
    assert removed.isdisjoint(item["guid"] for item in mods)
    assert removed.isdisjoint(item["guid"] for item in versions)


@pytest.mark.parametrize(
    "repo,guid,version_raw,asset_name,files",
    RELEASE_LAYOUTS,
    ids=[row[0] for row in RELEASE_LAYOUTS],
)
def test_catalog_release_resolves_and_preserves_plugin_payload(
    tmp_path, monkeypatch, repo, guid, version_raw, asset_name, files
):
    entries = merge_catalog(*_catalog_data())
    matching = [entry for entry in entries if guid in entry.guids and entry.repo == f"https://github.com/{repo}"]
    assert len(matching) == 1
    entry = matching[0]
    assert entry.latest_raw == version_raw
    assert entry.available

    payload = b"fixture plugin or asset contents"
    if asset_name.lower().endswith((".7z", ".rar")):
        # The fixture is a zip under the archive's name; unpacking real .7z and .rar files is
        # covered in test_archive_import.py. Here the download must still go through the repack.
        import shutil

        from sailwind_mod_sync.library import download as download_module

        repacked: list[str] = []

        def fake_repack(archive, dest_zip):
            repacked.append(archive.name)
            shutil.copyfile(archive, dest_zip)
            return dest_zip

        monkeypatch.setattr(download_module, "repack_as_zip", fake_repack)
    if asset_name.lower().endswith((".zip", ".7z", ".rar")):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name in files:
                archive.writestr(name, payload)
        archive_bytes = buffer.getvalue()
    else:
        archive_bytes = payload
    release_tag = RELEASE_TAG_OVERRIDES.get(repo, version_raw)
    asset_url = f"https://github.com/{repo}/releases/download/{release_tag}/{asset_name}"
    release_payload = {
        "tag_name": release_tag,
        "name": version_raw,
        "html_url": f"https://github.com/{repo}/releases/tag/{release_tag}",
        "assets": [{"name": asset_name, "browser_download_url": asset_url}],
    }

    if repo == "Dixiecapt/Gallus-Refit":
        # The manual ZIP splits the two plugins across folders. Offer it first to test selection.
        manual_url = asset_url.replace("-thunderstore.zip", ".zip")
        release_payload["assets"].insert(0, {"name": "GallusRefit-1.6.4.zip", "browser_download_url": manual_url})

    class ReleaseHttp:
        token = ""

        def get_json(self, url, extra_headers=None, etag=None):
            # Includes nonstandard and prerelease tags, which must be preserved.
            if repo in RELEASE_TAG_OVERRIDES:
                if "/releases/tags/" in url:
                    raise HttpError("HTTP 404", status_code=404)
                assert url == f"https://api.github.com/repos/{repo}/releases?per_page=50"
                return [release_payload], None, False
            assert url == f"https://api.github.com/repos/{repo}/releases/tags/{release_tag}"
            return release_payload, None, False

        def download(self, url, dest, progress=None):
            assert url == asset_url
            dest.write_bytes(archive_bytes)

    store = LibraryStore(AppPaths(tmp_path))
    meta = ensure_mod_artifact(
        store,
        ReleaseHttp(),
        guid=entry.primary_guid,
        repo=entry.repo,
        version=entry.latest_version,
        version_raw=entry.latest_raw,
        plugin_folders=entry.plugin_folders,
    )
    assert meta.plugin_folders == entry.plugin_folders
    assert meta.version_raw == version_raw
    if asset_name.lower().endswith((".7z", ".rar")):
        assert repacked == [asset_name]
    extracted = store.mod_extracted(meta.guid, meta.version)
    extracted_names = {path.name for path in extracted.rglob("*") if path.is_file()}
    # All runtime binaries and asset files must survive folder filtering.
    for name in files:
        if name.startswith("BepInEx/patchers/"):
            patchers = store.mod_patchers(meta.guid, meta.version)
            assert list(patchers.rglob(Path(name).name))
            continue
        runtime_file = (
            name.lower().endswith(".dll")
            or ("/" in name and not name.startswith(("docs/", "licenses/", "Companion/")))
            or (repo == "Viking-D-Mike/MusicMod" and name == "laud_bundle")
            or (repo == "FluffyJesus/Terra_Incognita" and name == "terra_incognita")
            or (
                repo == "Dixiecapt/FurstMate"
                and name in {"furstbird", "furstcat", "furstmate"}
            )
            or (
                repo == "Dixiecapt/Better-Stoves"
                and name in {"tinystove", "cabinstove", "galleyrange", "hearthstoves"}
            )
        )
        if runtime_file:
            assert Path(name).name in extracted_names
            if repo == "GilanRanger/GreatLakesSailwind":
                # The suite loads its data beside the DLLs in the same folder.
                dlls = list(extracted.rglob("GreatLakes.Plugin.dll"))
                assert len(dlls) == 1
                assert (dlls[0].parent / Path(name).name).is_file()
            if repo in FIXED_PLUGIN_FOLDERS:
                # These load bundles from a fixed BepInEx/plugins/<folder> path.
                folder = FIXED_PLUGIN_FOLDERS[repo]
                assert entry.plugin_folders == [folder]
                assert (extracted / folder / Path(name).name).is_file()
            if repo in RUNTIME_LAYOUT_FOLDERS:
                folder = RUNTIME_LAYOUT_FOLDERS[repo]
                relative = Path(name)
                if relative.parts[:2] == ("BepInEx", "plugins"):
                    relative = Path(*relative.parts[2:])
                elif relative.parts[:1] == ("plugins",):
                    relative = Path(*relative.parts[1:])
                if not relative.parts or relative.parts[0] != folder:
                    relative = Path(folder) / relative
                assert entry.plugin_folders == [folder]
                assert (extracted / relative).is_file()



def test_great_lakes_is_a_single_bundle():
    entries = merge_catalog(*_catalog_data())
    matching = [entry for entry in entries if entry.repo.endswith("/GreatLakesSailwind")]
    assert len(matching) == 1
    entry = matching[0]
    assert entry.name == "Great Lakes"
    assert entry.primary_guid == "com.greatlakes.navigation"
    assert entry.plugin_folders == ["GreatLakes"]


def test_rig_balance_resolves_current_guid_once():
    entries = merge_catalog(*_catalog_data())
    matching = [entry for entry in entries if entry.repo.endswith("/sailwind-rigbalance")]
    assert len(matching) == 1
    assert matching[0].guids == ["com.sailwindrigbalance.mod"]
    assert matching[0].latest_raw == "v0.19.1"

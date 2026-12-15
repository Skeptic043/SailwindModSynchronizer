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
        "v0.1.0",
        "SailwindHandOverHand-v0.1.0.zip",
        (
            "BepInEx/plugins/SailwindHandOverHand/SailwindHandOverHand.dll",
        ),
    ),
    (
        "DiamondMiner99/sailwind-playermodel",
        "com.diamondminer99.playermodel",
        "v0.1.5",
        "SailwindPlayerModel-v0.1.5.zip",
        (
            "BepInEx/plugins/SailwindPlayerModel/SailwindPlayerModel.dll",
        ),
    ),
    (
        "DiamondMiner99/sailwind-threesheets",
        "com.diamondminer99.threesheets",
        "v0.2.1",
        "ThreeSheets-v0.2.1.zip",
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
        "1.2.1",
        "Propeller-1.2.1.zip",
        (
            "Propeller/assets/dogeggz.jetpump.assets",
            "Propeller/Propeller.dll",
        ),
    ),
    (
        "DogEggz01/TobaccoPotAndCigar",
        "DogEggz.Cigar",
        "1.2.3",
        "TobaccoPotAndCigar-1.2.3.zip",
        (
            "TobaccoPotAndCigar/TobaccoPotAndCigar.dll",
            "TobaccoPotAndCigar/assets/dogeggz.cigar.assets",
        ),
    ),
    (
        "foxyv/DizzyFirewoodBundle",
        "com.dizzy.sailwind.firewoodbundle",
        "v0.12.0",
        "Dizzy.FirewoodBundle-0.12.0.zip",
        (
            "Dizzy.FirewoodBundle/Dizzy.FirewoodBundle.dll",
            "Dizzy.FirewoodBundle/LICENSE",
        ),
    ),
    (
        "JohnGilb/SailwindVirtualCrew",
        "com.zorkinian.virtualcrew",
        "0.2.2",
        "SailwindVirtualCrew.zip",
        (
            "SailwindVirtualCrew/SailwindVirtualCrew.dll",
            "SailwindVirtualCrew/Sounds/fourbells.wav",
            "SailwindVirtualCrew/Sounds/shipbell.wav",
        ),
    ),
    (
        "KeeviDev/SailwindDeftHands",
        "com.keevi.defthands",
        "v1.2.1",
        "DeftHands-1.2.1.zip",
        (
            "DeftHands/DeftHands.dll",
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
        "v0.5.0",
        "BorderExpander.dll",
        (
            "BorderExpander.dll",
        ),
    ),
    (
        "NANDbrew/scrambled-seas",
        "com.nandbrew.scrambledseas",
        "v7.1.9",
        "ScrambledSeas.zip",
        (
            "ScrambledSeas/scrambledseas.assets",
            "ScrambledSeas/scrambledseas.assets.manifest",
            "ScrambledSeas/ScrambledSeas.dll",
        ),
    ),
    (
        "NANDbrew/ShipShape",
        "com.nandbrew.shipshape",
        "v1.4.0",
        "com.nandbrew.shipshape-1.4.0.zip",
        (
            "ShipShape/ShipShape.dll",
        ),
    ),
    (
        "Skeptic043/Chartroom-at-Sea",
        "com.skeptic043.sailwind.chartroomatsea",
        "v0.3.6",
        "ChartroomAtSea-0.3.6.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "THIRD-PARTY-NOTICES.md",
            "icon.png",
            "BepInEx/plugins/ChartroomAtSea/ChartroomAtSea.dll",
        ),
    ),
    (
        "Skeptic043/Sailwind-Drop-Safety",
        "com.skeptic043.sailwind.dropsafety",
        "v1.1.0",
        "Sailwind_Drop_Safety-1.1.0.zip",
        (
            "manifest.json",
            "README.md",
            "LICENSE",
            "icon.png",
            "BepInEx/plugins/DropSafety/DropSafety.dll",
            "CHANGELOG.md",
        ),
    ),
    (
        "Skeptic043/Sailwind-Fast-Forward",
        "local.sailwind.fastforward",
        "v1.2.1",
        "Sailwind_Fast_Forward-1.2.1.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "icon.png",
            "docs/BUILDING.md",
            "plugins/SailwindFastForward/SailwindFastForward.dll",
        ),
    ),
    (
        "Skeptic043/sailwind-new-beginnings",
        "com.skeptic043.sailwind.newbeginnings",
        "v1.5.1",
        "NewBeginnings-1.5.1.zip",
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
        "v1.2.2",
        "SailwindRadio-1.2.2.zip",
        (
            "BepInEx/plugins/SailwindRadio/NLayer.dll",
            "BepInEx/plugins/SailwindRadio/SailwindRadio.dll",
            "CHANGELOG.md",
            "LICENSE",
            "README.md",
            "THIRD_PARTY_NOTICES.md",
            "icon.png",
            "licenses/NLayer.txt",
            "manifest.json",
        ),
    ),
    (
        "Skeptic043/SailwindReceiptAlert",
        "skeptic043.sailwind.receiptalert",
        "v1.1.0",
        "Sailwind_Receipt_Alert-1.1.0.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "icon.png",
            "plugins/SailwindReceiptAlert/SailwindReceiptAlert.dll",
        ),
    ),
    (
        "sum-rock/MoreSailwindSails",
        "com.august.moresailwindsails",
        "v0.3.0",
        "com.august.moresailwindsails-0.3.0.zip",
        (
            "MoreSailwindSails/MoreSailwindSails.dll",
        ),
    ),
    (
        "DogEggz01/EconomyOverhaul",
        "DogEggz.EconomyOverhaul",
        "0.10.1",
        "EconomyOverhaul-0.10.1.zip",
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
        "v1.0.0",
        "ShipShuffle-1.0.0.zip",
        (
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "manifest.json",
            "icon.png",
            "BepInEx/plugins/ShipShuffle/ShipShuffle.dll",
        ),
    ),
    (
        "DiamondMiner99/sailwind-rigbalance",
        "com.sailwindrigbalance.mod",
        "v0.16.1",
        "SailwindRigBalance-v0.16.1.zip",
        (
            "BepInEx/plugins/SailwindRigBalance/SailwindRigBalance.dll",
        ),
    ),
    (
        "winterspices/AgeOfExploration",
        "com.winter.ageofexploration",
        "v0.2.3",
        "AgeOfExploration.zip",
        (
            "AgeOfExploration/exploration",
            "AgeOfExploration/exploration.dll",
            "AgeOfExploration/exploration.manifest",
        ),
    ),
    (
        "KeeviDev/SailwindKeeviFixes",
        "com.keevi.fixes",
        "v1.0.2",
        "KeeviFixes-1.0.2.zip",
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
        "1.0.0",
        "PlayerHeightandWeight-1.0.0.zip",
        (
            "PlayerHeightandWeight/PlayerHeightandWeight.dll",
        ),
    ),
    (
        "BryanP-JP19/SailwindSeaLifeMod",
        "com.yourname.sailwind.sealifeplugin",
        "0.0.1",
        "SeaLifeMod.zip",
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
        "v0.2.0",
        "Dizzy.Clothesline-0.2.0.zip",
        (
            "Dizzy.Clothesline/Dizzy.Clothesline.dll",
            "Dizzy.Clothesline/LICENSE",
        ),
    ),
    (
        "FluffyJesus/Hanging-Hammocks",
        "fluffyjesus.sailwind.hanginghammock",
        "1.1",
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
        "1.0.0",
        "BetterTradeBook-1.0.0.zip",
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
        "Oasis_Trading_Company_1.4.6",
        "OasisTradingCompanyEstates-1.4.6.zip",
        (
            "OasisHouseFix/OasisHouseFix.dll",
        ),
    ),
    (
        "FluffyJesus/Topsail-Crossyards",
        "fluffyjesus.sailwind.topsailyards",
        "1.0",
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
        "1.0.0",
        "StuddingSails.zip",
        (
            "StuddingSails/StuddingSails.deps.json",
            "StuddingSails/StuddingSails.dll",
            "StuddingSails/StuddingSails.pdb",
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
        "v0.2.0",
        "AlarmClock-0.2.0.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "icon.png",
            "BepInEx/plugins/AlarmClock/AlarmClock.dll",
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
        "v1.0.0",
        "BetterStoves-1.0.0-thunderstore.zip",
        (
            "BetterStoves.dll",
            "Better_Stoves_Catalogue.html",
            "Better_Stoves_Catalogue.pdf",
            "cabinstove",
            "galleyrange",
            "hearthstoves",
            "icon.png",
            "manifest.json",
            "README.md",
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
        "v1.0.0",
        "PerformanceTweaks-1.0.0.zip",
        (
            "PerformanceTweaks/PerformanceTweaks.dll",
        ),
    ),
    (
        "Viking-D-Mike/MusicMod",
        "com.vikingdmike.musicmod",
        "v1.1.1",
        "MusicMod-1.1.1.zip",
        (
            "LaudMod.dll",
            "laud_bundle",
        ),
    ),
    (
        "DogEggz01/ShipwrightTransportation",
        "DogEggz.ShipwrightTransport",
        "0.1.3",
        "ShipwrightAndTransport-0.1.3.zip",
        (
            "ShipwrightAndTransport/ShipwrightAndTransport.dll",
            "ShipwrightAndTransport/assets/dogeggz.shipwrighttransport.assets",
        ),
    ),
    (
        "Skeptic043/Sailwind-Easy-Sweeper",
        "com.skeptic043.sailwind.easysweeper",
        "v0.1.0",
        "EasySweeper-0.1.0.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "icon.png",
            "BepInEx/plugins/EasySweeper/EasySweeper.dll",
        ),
    ),
    (
        "Skeptic043/sailwind-custom-paintings",
        "com.skeptic043.sailwind.custompaintings",
        "v0.1.7",
        "CustomPaintings-0.1.7.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "icon.png",
            "BepInEx/plugins/CustomPaintings/CustomPaintings.dll",
        ),
    ),
    (
        "Dixiecapt/FurstMate",
        "com.roy.furstmate",
        "v0.9.6-beta1",
        "FurstMate-0.9.6-thunderstore.zip",
        (
            "FurstMate.dll",
            "furstbird",
            "furstcat",
            "furstmate",
            "Sounds/attack.wav",
            "Sounds/bark.wav",
            "Sounds/barking.wav",
            "Sounds/bird_alarm.wav",
            "Sounds/bird_beat1.wav",
            "Sounds/bird_beat2.wav",
            "Sounds/bird_beat3.wav",
            "Sounds/bird_beat4.wav",
            "Sounds/bird_beat5.wav",
            "Sounds/bird_beat6.wav",
            "Sounds/bird_beat7.wav",
            "Sounds/bird_brown.wav",
            "Sounds/bird_call.wav",
            "Sounds/cat_meow1.wav",
            "Sounds/cat_meow2.wav",
            "Sounds/cat_meow3.wav",
            "Sounds/cat_meow4.wav",
            "Sounds/cat_meow5.wav",
            "Sounds/cat_meow6.wav",
            "Sounds/cat_meow7.wav",
            "Sounds/cat_meow8.wav",
            "Sounds/cat_play.wav",
            "Sounds/cat_purr_soft.wav",
            "Sounds/cat_purr.wav",
            "Sounds/growl.wav",
            "Sounds/howl_long.wav",
            "Sounds/howl.wav",
            "Sounds/pant.wav",
            "Sounds/puppy_bark.wav",
            "Sounds/puppy_growl.wav",
            "Sounds/puppy_snarl.wav",
            "Sounds/puppy_whine.wav",
            "Sounds/puppy_whine2.wav",
            "Sounds/puppy_whine3.wav",
            "Sounds/puppy_whine4.wav",
            "Sounds/snarl_hard.wav",
            "Sounds/snarl.wav",
            "Sounds/whine.wav",
            "Sounds/yelps.wav",
        ),
    ),
    (
        "FluffyJesus/Sail-Damage",
        "kap.saildamage",
        "1.0.5",
        "SailDamage-1.0.5.zip",
        (
            "BepInEx/plugins/SailDamage/SailDamage.dll",
            "BepInEx/plugins/SailDamage/ship-bell.wav",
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
        "1.2.1",
        "SailEmblems-1.2.1.zip",
        (
            "BepInEx/plugins/SailEmblems/SailEmblems.dll",
        ),
    ),
    (
        "Viking-D-Mike/SailorsKeepsakes",
        "com.vikingdmike.adornosmod",
        "v1.0.0",
        "SailorsKeepsakes-1.0.0.zip",
        (
            "plugins/AdornosMod.dll",
            "plugins/Shields/README.txt",
            "plugins/Shields/Kite/README.txt",
            "plugins/Shields/Kite/black_saltire.png",
            "plugins/Shields/Kite/chevrons.png",
            "plugins/Shields/Kite/halves.png",
            "plugins/Shields/Kite/lozenges.png",
            "plugins/Shields/Kite/norman_cross.png",
            "plugins/Shields/Kite/ring.png",
            "plugins/Shields/Knight/README.txt",
            "plugins/Shields/Knight/bars.png",
            "plugins/Shields/Knight/bend.png",
            "plugins/Shields/Knight/chevron.png",
            "plugins/Shields/Knight/per_pale.png",
            "plugins/Shields/Knight/quartered.png",
            "plugins/Shields/Knight/red_cross.png",
            "plugins/Shields/Round/README.txt",
            "plugins/Shields/Round/cross.png",
            "plugins/Shields/Round/diagonals.png",
            "plugins/Shields/Round/half_sun.png",
            "plugins/Shields/Round/plain_wood.png",
            "plugins/Shields/Round/quarters.png",
            "plugins/Shields/Round/rays.png",
            "plugins/Shields/Round/red_white.png",
            "plugins/Shields/Round/rings.png",
            "plugins/Shields/Round/saltire.png",
            "plugins/Shields/Round/spiral.png",
            "plugins/Shields/Round/three_colors.png",
            "plugins/Shields/Round/whirl.png",
            "plugins/Shields/_Templates/template_kite.png",
            "plugins/Shields/_Templates/template_knight.png",
        ),
    ),
    (
        "Skeptic043/sailwind-voyage-recorder",
        "com.skeptic043.sailwind.voyagerecorder",
        "v0.1.8",
        "VoyageRecorder-0.1.8.zip",
        (
            "manifest.json",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "BepInEx/plugins/VoyageRecorder/VoyageRecorder.dll",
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
        "v1.0.64",
        "Vittles-1.0.64-thunderstore.zip",
        (
            "manifest.json",
            "icon.png",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "THIRD_PARTY.md",
            "Vittling_Book.pdf",
            "Vittles.dll",
            "vittles",
        ),
    ),
    (
        "Dixiecapt/BaseCamp",
        "com.dixiecapt.sailwind.basecamp",
        "v0.1.3-beta",
        "BaseCamp-0.1.3-thunderstore.zip",
        (
            "manifest.json",
            "icon.png",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "Base Camp - Guide.pdf",
            "BaseCamp.dll",
        ),
    ),
    (
        "NANDbrew/ThrowableRopes",
        "com.nandbrew.throwableropes",
        "v0.0.1",
        "ThrowableRopes.dll",
        (
            "ThrowableRopes.dll",
        ),
    ),
    (
        "Dixiecapt/Merchant-Landholdings",
        "com.dixiecapt.sailwind.farming",
        "v0.37.8-beta",
        "MerchantLandholdings-0.37.8-thunderstore.zip",
        (
            "manifest.json",
            "icon.png",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "Merchant Landholdings - Land Planner Manual.pdf",
            "Merchant Landholdings - Real Estate Catalogue.pdf",
            "SailwindFarming.dll",
            "aestraabbey",
            "cliffcut",
        ),
    ),
    (
        "Dixiecapt/Tamarack-Island",
        "com.dixiecapt.sailwind.martellotower",
        "v0.22.11-beta",
        "TamarackIslandAndDalkeyReef-0.22.11-thunderstore.zip",
        (
            "manifest.json",
            "icon.png",
            "README.md",
            "CHANGELOG.md",
            "LICENSE",
            "Tamarack Island & Dalkey Reef - The Tamarack Book.pdf",
            "TamarackIsland.dll",
            "martellotower",
            "dalkey/CREDITS.txt",
            "dalkey/dalkey_calm.bin",
            "dalkey/dalkey_detail.png",
            "dalkey/dalkey_ground.bin",
            "dalkey/dalkey_ground.png",
            "dalkey/dalkey_info.txt",
            "dalkey/dalkey_larch.txt",
            "dalkey/dalkey_larch_masks.png",
            "dalkey/dalkey_reef.txt",
            "dalkey/dalkey_reef_tide.bin",
            "dalkey/dalkey_rocks.txt",
            "dalkey/dalkey_rocks_south.txt",
            "dalkey/dalkey_splat.png",
            "dalkey/dalkey_splat2.png",
            "dalkey/dalkey_splat_south.png",
            "dalkey/dalkey_splat_south2.png",
            "dalkey/dalkey_splat_west.png",
        ),
    ),
    (
        "FluffyJesus/San_Juan",
        "sanjuan.ship",
        "1.0.0",
        "SanJuanShip.zip",
        (
            "SanJuanShip/SanJuanShip.dll",
            "SanJuanShip/sanjuan",
            "SanJuanShip/SanJuanShip.deps.json",
            "SanJuanShip/SanJuanShip.pdb",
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
        "v1.0.0",
        "VDMThrowingHooks-1.0.0.zip",
        (
            "README.md",
            "CHANGELOG.md",
            "manifest.json",
            "icon.png",
            "GarfioMod.dll",
            "garfio_bundle",
        ),
    ),
    (
        "FluffyJesus/Terra_Incognita",
        "com.terraincognita",
        "0.1.0",
        "TerraIncognita.zip",
        (
            "terra_incognita",
            "TerraIncognita.dll",
        ),
    ),
    (
        "Skeptic043/Sailwind-HelmVR",
        "com.skeptic043.sailwind.helmvr",
        "v0.10.4",
        "HelmVR-0.10.4.zip",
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
        "1.0.1",
        "BreathingLateens.zip",
        (
            "BreathingLateens/BreathingLateens.dll",
        ),
    ),
    # Representative files per top-level subtree of the 597-file release ZIP.
    (
        "Regnion/Swan-class_Sloop-of-War",
        "com.swan.ship",
        "1.0.0",
        "Swan_Release_1.0.zip",
        (
            "Swan/Swan.dll",
            "Swan/Sounds/swan_bell.wav",
            "Swan/Textures/swan_atlas.png",
            "Swan/Textures/Flags/README.txt",
            "Swan/bundles/jollyboat",
            "Swan/bundles/jollyboat_data.txt",
            "Swan/parts/index.json",
            "Swan/parts/toggles.json",
            "Swan/parts/hull_core/info.txt",
            "Swan/README.md",
            "Swan/SWAN_FEATURES.md",
            "Swan/LICENSE.txt",
            "Swan/Flags_README.txt",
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
}


def _catalog_data():
    root = Path(__file__).resolve().parents[1] / "catalog"
    return (
        json.loads((root / "ModList.json").read_text(encoding="utf-8")),
        json.loads((root / "release_versions.json").read_text(encoding="utf-8")),
    )


def test_supplemental_catalog_has_unique_matching_release_entries():
    mods, versions = _catalog_data()
    mod_guids = [item["guid"] for item in mods]
    version_guids = [item["guid"] for item in versions]
    assert len(mod_guids) == len(set(mod_guids))
    assert len(version_guids) == len(set(version_guids))
    assert set(mod_guids) == set(version_guids)
    repos = {item["guid"]: item["repo"] for item in mods}
    assert all(item["repo"] == repos[item["guid"]] for item in versions)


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
    tmp_path, repo, guid, version_raw, asset_name, files
):
    entries = merge_catalog(*_catalog_data())
    matching = [entry for entry in entries if guid in entry.guids]
    assert len(matching) == 1
    entry = matching[0]
    assert entry.repo == f"https://github.com/{repo}"
    assert entry.latest_raw == version_raw
    assert entry.available

    payload = b"fixture plugin or asset contents"
    if asset_name.lower().endswith(".zip"):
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
    extracted = store.mod_extracted(meta.guid, meta.version)
    extracted_names = {path.name for path in extracted.rglob("*") if path.is_file()}
    # All runtime binaries and asset files must survive folder filtering.
    for name in files:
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
    assert matching[0].latest_raw == "v0.16.1"

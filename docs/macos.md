# Sailwind Mod Synchronizer on a Mac

Sailwind only has a Windows version, so on a Mac it runs in [CrossOver](https://www.codeweavers.com/crossover). Sailwind Mod Synchronizer runs as a normal Mac app. It finds Sailwind in your CrossOver bottle, installs ModPacks and starts the game through the bottle's Steam.

## What you need

- macOS 14 or newer.
- CrossOver in your `Applications` folder.
- Steam and Sailwind installed in a CrossOver bottle, with Sailwind started once.

## Install

1. Download the ZIP for your Mac: `macos-apple-silicon` for M1 and newer, or `macos-intel`.
2. Double-click it to unpack, then drag `SailwindModSynchronizer` into your `Applications` folder and open it.
3. The app isn't signed with an Apple developer account, so macOS will say it can't check it. Click `Done`.
4. Open `System Settings` > `Privacy & Security`, scroll to the message about SailwindModSynchronizer, click `Open Anyway`, then confirm.

## Getting mods to load

BepInEx needs the `winhttp` library set to `native, builtin` in Sailwind's bottle. If the setting is missing when you press `Play`, the app offers to add it. Click `Add setting` and it's done. It only affects Sailwind, and `Settings` > `Advanced` > `Remove CrossOver setting` undoes it.

If you already added `winhttp` in the bottle's Wine Configuration, there's nothing to do.

## Where things are

| What | Where |
|---|---|
| App data (packs, downloads, settings, logs) | `~/Library/Application Support/SailwindModSynchronizer` |
| Bottles | `~/Library/Application Support/CrossOver/Bottles`, or the folder set in CrossOver |
| Sailwind's saves | `drive_c/users/<name>/AppData/LocalLow/Raw Lion Workshop/Sailwind` inside the bottle |

## Troubleshooting

- **Sailwind wasn't found:** set the Sailwind folder in `Settings`. It's usually `drive_c/Program Files (x86)/Steam/steamapps/common/Sailwind` inside the bottle.
- **Mods don't load:** open `Tools` > `Open Latest Log`. If BepInEx ran, it lists the mods it loaded.
- **Asking for help:** `File` > `Export Logs…` saves the useful logs in a ZIP, without Steam IDs, Steam names or your home folder.

## Not on Mac yet

- The app tells you about new versions but doesn't install them. Download the new version and replace the app.
- To start the app when you sign in, add it in `System Settings` > `General` > `Login Items`.

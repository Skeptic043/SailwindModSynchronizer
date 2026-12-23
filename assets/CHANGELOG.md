# Change Log

## 0.11.1rc11 (Test build)

- `Copy to packs…` only picks the settings a search finds, even right after you type it
- Changing a setting back to its saved value no longer leaves it marked as unsaved
- Saving a settings file that is linked between packs keeps the link
- Mod Sync tells you when unsaved settings are dropped because their mod was removed
- Fluffy's Realistic Skies is now in the catalog

## 0.11.1rc10 (Test build)

- Mods and their sections in `Config` can be collapsed by clicking their titles, or all at once with `Collapse all`
- Titles in `Config` no longer lose their colors when the window isn't selected
- Saving or discarding changes no longer jumps back to the top of the list
- The window for copying settings is taller, with the packs below the settings

## 0.11.1rc9 (Test build)

- `Config` only shows settings for mods in the pack, not ones left behind by mods you removed
- Each mod in `Config` has its own title with its sections underneath, and the title stays in view as you scroll
- `Changed only` is now called `Different from default`
- The window for copying settings shows packs and changes in separate columns

## 0.11.1rc8 (Test build)

### New

- `Config` tab for changing the mod settings in a pack without starting the game
- Search the settings of every mod in the pack, or show only the ones you changed with `Changed only`
- `Copy to packs…` copies settings to your other packs. Right-click a setting to copy just that one
- Right-click a mod in a pack and choose `Edit config` to open its settings

## 0.11.1rc7 (Test build)

- Automatic mod update checks work without a GitHub token again. They were often skipped when the shared release list was a few hours old
- `Automatically check for mod updates` can be turned on or off without a token

## 0.11.1rc6 (Private Mac test build)

- Runs on Macs with Sailwind installed through Steam in CrossOver, and can turn on the CrossOver setting that loads mods. See the Mac guide

## 0.11.1rc5 (Private test build)

- Exported packs no longer include the versions you skipped or the mods you paused, so the people you share a pack with still get updates.
- A skipped or paused mod that isn't downloaded yet now shows Download instead of a greyed-out Update.
- Saying No to updating a skipped or paused dependency during Update all is no longer listed as a failed update.
- Gallus Refit installs from its Thunderstore ZIP, so its plugins and hull files stay together.

## 0.11.1rc4 (Private test build)

- Last updated now shows dates as YYYY/MM/DD. Click the heading to sort by release date.
- The catalog uses a softer tint for mods in your pack.

## 0.11.1rc3 (Private test build)

- Hover over a mod name or installed version in your pack to see its history. The Last changed column has been removed.
- In the catalog, Last updated shows when the listed release was published. A dash means the date is unavailable.
- Pack and Repository now have separate columns. Right-click a heading to hide the browser buttons.
- Skipping a release disables Update until you stop skipping it or a newer release becomes available.

## 0.11.1rc2 (Private test build)

- Last changed no longer covers the other headings when you open a pack with an older column layout. You can drag it like the other headings. Update and Remove now sit under Actions.
- Pausing updates disables Update until you resume.
- Hover over a mod name or installed version to see its dates. Mods added before tracking began show “Not recorded” for the date added.

## 0.11.1rc1 (Private test build)

- Right-click a mod in your pack to skip one version or pause updates until you resume them. Update all respects your choice in each pack.
- Hover over the installed version to see when you added the mod and last changed versions. To sort by date, right-click a column heading and turn on Last changed. Older packs may have unknown dates.
- Mods already in your pack stand out more in the catalog.
- Add GitHub repo now keeps the plugin folder separate from the display name. This fixes cases where installing one mod from a ZIP also installed another.

## 0.11.0 (2026-12-14)

- **Import Mod DLL/ZIP** also takes `.7z` and `.rar` files, and mods released on GitHub only as `.7z` or `.rar` can be installed and updated. RAR needs `bsdtar`, which Windows 10 (1803 and later), Windows 11 and SteamOS include; if it's missing, the app links to a help page.
- Checking for mod updates is much faster: the app reads a shared release index, rebuilt every 2 hours, instead of asking GitHub about each mod. With a GitHub token, a full check asks GitHub about all mods at once.
- The app starts faster with a large library.
- **Export ModPack** can save a plain-text list of a pack's mods.
- Packages that declare the same plugin twice, such as Age of Exploration, import correctly.
- The catalog now lists 160 mods, adding Chartroom at Sea, Freehand Charting, More Dreams, Swan and Smart Lanterns, and 82 mods now point to their latest release, including Better Ports 1.1.2.

## 0.10.0 (2026-12-05)

- **Install Modpack to Basegame**: pin one pack so starting Sailwind from Steam loads it. Use the blue **Install to Basegame** button or a pack's right-click menu. **Launch Vanilla** becomes **Launch Installed Pack**, and **Play** names the selected pack. On Linux, Sailwind needs the launch option `WINEDLLOVERRIDES="winhttp=n,b" %command%`.
- A **README panel** beside the Pack and Catalog tabs shows the selected mod's README. **Expand** shows it in place of the tabs. On small screens such as the Steam Deck, it opens expanded instead of widening the window.
- The app can close to the system tray, including while Sailwind is running, and can start when you sign in, optionally in the tray.
- New **File** and **View** menus. Settings are grouped into **General**, **Updates** and **Advanced** tabs.
- Pack and Catalog columns can be hidden, moved and resized, and you can sort by more than one column.
- A setting lets **Update all** update every pack, not just the selected one.
- The catalog now lists 155 mods, adding Sailwind Hand Over Hand and Breathing Lateens.

## 0.9.0 (2026-11-29)

- Adding a mod offers the mods it requires. Turned-off requirements come back on, and missing ones are downloaded when you agree. Removing, disabling or enabling a mod warns about the mods that depend on it.
- **Mod Details** shows the dependencies a mod declares.
- Co-op's bundled Player Model is installed as its own mod, so it can be updated separately.
- VR packs work with UUVR and HelmVR, which are added and removed together. BepInEx patchers are reset with the pack.
- GitHub prereleases are shown, and can optionally be offered as mod updates.
- The catalog now lists 153 mods, up from 140, including Throwing Hooks, Terra Incognita, HelmVR, Vittles, Base Camp, Throwable Ropes, Merchant Landholdings, San Juan, Message in a Bottle, Voyage Recorder and Sailor's Keepsakes. Shattered Seas Small now comes from its standalone repository. Dizzy Calendar is gone.

## 0.8.0 (2026-11-10)

- Mod versions keep their full text, such as `2.3.0F-4.1` or `0.9.6-beta1`, so two builds with the same numbers are downloaded and kept separately, and a beta no longer counts as its final release. Downloads you already have are still found.
- **Associate** no longer renames a mod that declares its own GUID, and refuses to merge it into a mod already in a pack. Press Enter in the dialog to skip a file.
- When a mod's folder in a pack's plugins already exists and no mod owns it, the app asks before moving it to `replaced-folders`. Before, it stopped with an error.
- **Scan updates** is now **Check for mod updates**. The catalog filters have clear buttons, and the catalog's right-click menu has **Show Details**.
- Importing a zip with loose plugin DLLs names the folder after the plugin instead of `extracted`, and the log lists any files left out.
- The catalog now lists 140 mods, up from 135, including Easy Sweeper, Custom Paintings, FurstMate, Sail Damage, Hide UI, Custom Ship Paints and Custom Aelasyl Paints. Mooring Line Fix and Archie's Logbook are gone: the game now includes the mooring fix.

## 0.7.2 (2026-11-03)

- Importing a zip with a plugin DLL at its root now keeps the folders that sit beside it, such as textures and asset bundles, inside that plugin's folder. Before, they were dropped.
- The catalog now lists 135 mods, up from 125, including Studding Sails, Talkative NPCs, Alarm Clock, Better Stoves, Hatch Tarp, Performance Tweaks, MusicMod, and Shipwright and Transport.

## 0.7.1 (2026-10-19)

- A package that ships companion plugins in the same folder, such as Dangerous Waters, imports as the mod named by that folder. The companion DLLs stay with it so they still load.
- Mods the shared catalog leaves unnamed take their name from this app's catalog when it lists the same mod, or from the plugin name in a downloaded copy.
- The catalog now lists 125 mods, up from 60, including Dangerous Waters, Oasis Trading Company Estates, and Topsail Crossyards. Sailwind Console tracks the BepInEx 1.1.1 release.

## 0.7.0 (2026-10-13)

- **Play** no longer resets files inside a mod's plugin folder. Files you edit, such as Better Drag's ship overrides, and files mods create, such as Scrambled Seas' saves and map exports or sounds you add to Virtual Crew, are kept. Mod DLLs always follow the pack's version.
- Updating or changing a mod's version keeps your edited files too. When the new version changes a JSON file you also edited, its new entries are added alongside your edits. If you and the mod changed the same thing, the app asks which to keep, and keeps yours if you close the question.
- Disabling a mod keeps the files you edited, ready for when you enable it again. Removing it from the pack still deletes its folders.
- **Export** of a zipped bundle with configs now works while Sailwind is running. Before, it could fail with "Access is denied" and leave a mod's folder incomplete until the next **Play**.

## 0.6.1 (2026-10-06)

- On Linux, buttons that open a web page, such as **Settings → GitHub token → Create…**, now show an error when no browser could be opened, instead of doing nothing. The message includes the link so you can copy it into your browser.

## 0.6.0 (2026-10-06)

- **Linux and Steam Deck support.** Download the `linux-x86_64.tar.gz` and see the Linux guide in the project's `docs/linux.md`. The app finds Steam and Sailwind on Linux (including SD cards and Flatpak Steam), launches ModPacks through Proton, and backs up the saves Proton keeps.
- On Linux, **Play** checks that Sailwind's Steam launch options let mods load, and shows exactly what to paste if not. You can instead let the app set it in Sailwind's Proton files, after it explains what changes; undo it in **Settings → Proton**.
- **Help → Check for updates** works on Linux too. In Steam Deck Game Mode the app closes to update; start it again from your library, and it opens as soon as the update is done.
- A **Filter** box on the Pack tab finds mods by name or GUID. **Update all**'s tooltip says how many outdated mods the filter is hiding.
- **Tools** has **Open Config Folder**, **Open Latest Log** and **Export Logs…**. Exported logs leave out your Steam ID, Steam name and user folder, so they're safe to share.
- Mods are identified from the plugin name, GUID and version declared inside their DLL, instead of guessed from file names. A file or folder that declares more than one plugin is reported instead of imported as one mod.
- Replacing a mod with another version, or re-importing a file, keeps the installed mod and its cached download intact if anything goes wrong, and profiles that need recovery can't be changed until they're repaired.
- Error messages stay visible in the status bar after a failed task or update check, instead of being replaced straight away.

## 0.5.0 (2026-10-05)

- The catalog refreshes in the background once a day, at startup and while the app stays open. Turn it off in **Settings** with **Refresh the catalog once a day**.
- When a mod is published from more than one repository, such as an original and a fork, the **Catalog** shows a row for each, with a new **Source** column. **Switch source** moves the selected pack to another one, and different packs can use different sources of the same mod.
- **Add GitHub repo** accepts a fork of a mod that is already in the catalog.
- **Update all** on the Pack tab updates every mod that has a newer version.
- **Tools → Clear cache…** deletes downloaded catalogs, mods, BepInEx packs and app updates. Packs, settings, your own catalog entries and backups are kept, and mods imported from files are kept unless you choose to delete them too.
- Mods that are not downloaded yet show a **Download** button, and the **Latest** column always shows the newest version instead of **Missing**.
- Mods on the Pack tab are sorted by name by default.
- The once-a-day check for app updates no longer waits for a restart; if the app stays open longer than a day, it checks again.
- Repositories you added yourself are no longer dropped from the catalog after **Scan updates** when ModVersionChecker lists the same mod. Sources your packs still use are added back on the first start.
- Versions found by **Scan updates** are kept after a restart, so mods like StickyFix no longer show as **Unavailable** until the next scan.
- The warning before **Play** lists only mods that can't be downloaded; other missing mods download while the pack starts.
- Hiding a catalog row hides only that source of the mod.
- Linking a mod to a repository in one pack no longer changes it in your other packs.
- After **Play** downloads a pack's missing mods, the Pack tab shows them as downloaded right away.
- A small spinner at the bottom right of the window shows while the app checks for mod updates or refreshes the catalog in the background.

## 0.4.2 (2026-10-05)

- New **Help → Change log** shows what changed in each version, even without an internet connection.
- Switching between ModPacks no longer freezes the window for a few seconds.
- Quick tasks, like updating a mod to a version you already downloaded, no longer flash the **Working** dialog. It only appears when a task takes longer than a quarter second.

## 0.4.1 (2026-10-05)

- Removed the duplicate **Launch vanilla** menu bar item. The **Launch Vanilla** button under the ModPack list still starts Sailwind without mods.

## 0.4.0 (2026-10-05)

- **Export** now asks what to make before you pick a file: a full offline pack, mods only, or a recipe.
- A **full offline pack** includes BepInEx, every mod, and your mod settings, so friends can import it without downloading anything from GitHub or Thunderstore.
- While a bundle is being written, the status bar shows each file as it is added, so long exports don't look frozen.

## 0.3.9 (2026-10-04)

- **Check All** and **Uncheck All** on the Catalog, with toggles that stay responsive while they run.
- **Tools → Open Plugins Folder** opens the selected ModPack's BepInEx plugins folder.
- 21 more catalog mods, including Dizzy Firewood Bundle.

## 0.3.8 (2026-09-16)

- The launch splash shows a bobbing sailboat instead of a BepInEx log that never had time to fill.
- The splash icon uses the high-resolution image, so it stays sharp.
- **Help → Test splash screen** previews the splash without launching the game.
- The project is now MIT-licensed.

## 0.3.7 (2026-09-16)

- **Play** starts Sailwind through Steam. After the splash closes, focus stays on the game instead of jumping back to the manager.
- The window remembers its size, position, and panel layout.
- The status bar tells you when catalog updates are available, and update scans can run in the background.
- Importing a zip lets you pick which plugins folder to use, and newly added catalog mods are selected automatically.

## 0.3.6 (2026-09-16)

- GitHub release zips download correctly when a personal access token is set. Large downloads no longer fail around 50 MB.
- If a GitHub download comes through incomplete, the app shows the release page and how to use **Import Mod DLL/ZIP** instead.
- The extra catalog now includes Co-Op, Calendar, and other GitHub mods that aren't in ModVersionChecker. Use **Refresh catalog** to see them.

## 0.3.5 (2026-09-15)

- Mods are identified more reliably when their zips include extra DLLs or a generic plugins folder.
- You can hide catalog mods you don't want to see, and right-click menus were added to Catalog and ModPack rows.
- The app and its bundled DLLs are code-signed.

## 0.3.4 (2026-09-15)

- First code-signed build of the app and its bundled DLLs.

## 0.3.3 (2026-09-14)

- Confirms the auto-update fix from 0.3.2. If you're on 0.3.2, **Help → Check for updates** installs this.
- If you're still on 0.3.0 or 0.3.1, extract the 0.3.3 zip over your current folder once; those versions can't install it by themselves.

## 0.3.2 (2026-09-14)

- Fixed auto-update hanging on a console window that waited until you pressed Ctrl+C. Updates now wait and copy files from a hidden script.
- 0.3.0 and 0.3.1 can't install this update by themselves, so extract the zip over your current folder once. Later updates apply normally.

## 0.3.1 (2026-09-14)

- Catalog updates and downloads work for mods whose release tag has no version number (like `Release`); the version is read from the release name instead. Thanks @IhorSikaliuk.

## 0.3.0 (2026-09-13)

- **Copy** and **Paste** share a ModPack recipe on the clipboard, as Discord-friendly JSON or a compact code.
- This project's own mod list is merged in after ModVersionChecker, so extra mods like Dizzy Calendar show up without **Add GitHub repo**.
- Importing a pack adds any unknown mods to your custom catalog.
- The Catalog can hide mods already in the selected pack, and tints rows that are in it.

## 0.2.0 (2026-09-12)

- The Catalog lists one item per plugin, even when a GitHub repo ships several mods, and installing one only takes that plugin from the zip.
- The main window has Pack and Catalog tabs, and cached downloads moved to **Download Management**.
- **Play** keeps the splash up until the Sailwind window appears.
- The **Backup** menu can zip and restore your Sailwind saves. Restoring takes a snapshot of your current saves first.
- **Duplicate** no longer fails when a pack's BepInEx log is in use.

## 0.1.0 (2026-09-11)

- First public Windows release.
- Isolated ModPacks launched through Doorstop, so the Steam Sailwind folder stays vanilla.
- Catalog from ModVersionChecker, plus your own GitHub repos.
- Local download library, per-pack version picking, and BepInEx backup and restore.
- Auto-update from GitHub releases through **Help → Check for updates**.

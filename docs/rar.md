# Installing mods packed as .rar

A few Sailwind mods, such as Smart Lanterns, are only released as `.rar` files. Sailwind Mod Synchronizer opens them with **bsdtar**, a small program that comes with most systems. If yours doesn't have it, the app says so and the mod isn't installed.

`.zip`, `.dll` and `.7z` mods don't need bsdtar.

## Check whether you have it

- **Windows 10 (version 1803 or later) and Windows 11:** you have it, as `C:\Windows\System32\tar.exe`. Nothing to do.
- **Steam Deck (SteamOS):** you have it. Nothing to do.
- **Other Linux:** open a terminal and run `bsdtar --version`. If it prints a version, you have it.

## Install bsdtar on Linux

Use your distribution's package manager:

| Distribution | Command |
|---|---|
| Ubuntu, Debian, Linux Mint, Pop!_OS | `sudo apt install libarchive-tools` |
| Fedora | `sudo dnf install bsdtar` |
| Arch, Manjaro, EndeavourOS | `sudo pacman -S libarchive` |
| openSUSE | `sudo zypper install bsdtar` |

Then try installing the mod again. You don't need to restart the app.

## Older Windows

Windows 10 releases from before April 2018 (version 1803) don't include `tar.exe`. Updating Windows adds it. If you can't update, use the workaround below.

## Workaround: re-pack the mod as a .zip

This works everywhere and needs nothing extra in the app.

1. Download the mod's `.rar` file from its release page.
2. Extract it with any archive tool, such as [7-Zip](https://www.7-zip.org/) on Windows or your file manager on Linux.
3. Put the extracted files in a `.zip`, keeping the same folders. On Windows, select them, right-click and choose **Compress to ZIP file** (Windows 11) or **Send to → Compressed (zipped) folder** (Windows 10).
4. In Sailwind Mod Synchronizer, click **Import Mod DLL/ZIP** on the Pack tab and choose the `.zip`.

A mod imported this way isn't linked to its GitHub page, so the app won't offer updates for it. Once bsdtar is installed, install the mod from the catalog to get updates.

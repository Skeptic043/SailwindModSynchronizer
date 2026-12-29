"""Turn .7z and .rar mod packages into .zip files, so they import like any other zip.

7z archives are read with py7zr. RAR has no pure-Python decoder, so RAR archives are unpacked by
bsdtar (libarchive): Windows 10 and later include it as tar.exe, and SteamOS and most Linux systems
have it as bsdtar.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from sailwind_mod_sync.constants import RAR_HELP_URL
from sailwind_mod_sync.library.extract import ExtractError

REPACKED_SUFFIXES = (".7z", ".rar")
IMPORTABLE_SUFFIXES = (".dll", ".zip", *REPACKED_SUFFIXES)
# Mods with large asset bundles reach a few hundred MB; this only stops runaway archives.
MAX_UNPACKED_BYTES = 4 * 1024**3
MAX_ENTRIES = 50_000
TOOL_TIMEOUT_SECONDS = 600

class RarToolMissing(ExtractError):
    """bsdtar, needed to open .rar files, isn't installed. The message links to the help page."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"{name} is a .rar file, and opening it needs bsdtar, which wasn't found on this computer.\n\n"
            f"How to install it, or re-pack the mod as a .zip instead:\n{RAR_HELP_URL}"
        )


_CONVERT_HINT = "Extract it and zip its contents, then import the .zip."


def needs_repack(path: Path) -> bool:
    return path.suffix.lower() in REPACKED_SUFFIXES


def repack_as_zip(archive: Path, dest_zip: Path) -> Path:
    """Unpack ``archive`` (.7z or .rar) and write its files to ``dest_zip``; return ``dest_zip``."""
    suffix = archive.suffix.lower()
    if suffix not in REPACKED_SUFFIXES:
        raise ValueError(f"Not a .7z or .rar file: {archive.name}")
    with tempfile.TemporaryDirectory(prefix="sms-unpack-") as tmp:
        root = Path(tmp)
        if suffix == ".7z":
            _unpack_7z(archive, root)
        else:
            _unpack_rar(archive, root)
        _zip_tree(root, dest_zip, archive.name)
    return dest_zip


def _check_names(archive_name: str, names: list[str]) -> None:
    if len(names) > MAX_ENTRIES:
        raise ExtractError(f"{archive_name} holds {len(names)} files, more than a mod package should.")
    for raw in names:
        name = raw.replace("\\", "/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in PurePosixPath(name).parts:
            raise ExtractError(f"{archive_name} has a file outside its own folder: {raw}")


def _check_size(archive_name: str, total: int) -> None:
    if total > MAX_UNPACKED_BYTES:
        raise ExtractError(f"{archive_name} unpacks to {total / 1024**3:.1f} GB, more than a mod package should.")


def _unpack_7z(archive: Path, root: Path) -> None:
    import py7zr
    from py7zr.exceptions import ArchiveError, Bad7zFile, PasswordRequired, UnsupportedCompressionMethodError

    try:
        with py7zr.SevenZipFile(archive, mode="r") as seven:
            if seven.needs_password():
                raise ExtractError(f"{archive.name} is password protected. {_CONVERT_HINT}")
            entries = seven.list()
            _check_names(archive.name, [entry.filename for entry in entries])
            if any(entry.is_symlink for entry in entries):
                raise ExtractError(f"{archive.name} contains links, which mod packages don't use.")
            _check_size(archive.name, sum(entry.uncompressed or 0 for entry in entries))
            seven.extractall(path=root)
    except ExtractError:
        raise
    except PasswordRequired as exc:
        raise ExtractError(f"{archive.name} is password protected. {_CONVERT_HINT}") from exc
    except UnsupportedCompressionMethodError as exc:
        raise ExtractError(f"{archive.name} uses a 7z compression method this app can't read. {_CONVERT_HINT}") from exc
    except (Bad7zFile, ArchiveError, EOFError, OSError) as exc:
        raise ExtractError(f"Could not read {archive.name} as a 7z archive: {exc}") from exc


def find_bsdtar() -> Path | None:
    """bsdtar (libarchive), which reads RAR: Windows' built-in tar.exe, or bsdtar on Linux and macOS."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        system_root = os.environ.get("SystemRoot") or r"C:\Windows"
        candidates.append(Path(system_root) / "System32" / "tar.exe")
    found = shutil.which("bsdtar")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _child_env() -> dict[str, str]:
    """The environment for bsdtar, with the user's library path rather than a frozen build's."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False) and sys.platform == "linux":
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = original
    if sys.platform != "win32":
        env["LC_ALL"] = "C.UTF-8"  # file names come back as UTF-8
    return env


def _run_bsdtar(tool: Path, args: list[str], archive: Path) -> str:
    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        result = subprocess.run(
            [str(tool), *args], capture_output=True, timeout=TOOL_TIMEOUT_SECONDS, env=_child_env(), **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExtractError(f"Unpacking {archive.name} took too long.") from exc
    except OSError as exc:
        raise ExtractError(f"Could not run {tool.name} to unpack {archive.name}: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
        detail = message[-1] if message else f"exit code {result.returncode}"
        raise ExtractError(f"Could not unpack {archive.name}: {detail}")
    return result.stdout.decode("utf-8", errors="replace")


_VERBOSE_RE = re.compile(r"^(\S)\S*\s+\d+\s+\S+\s+\S+\s+(\d+)\s")


def _unpack_rar(archive: Path, root: Path) -> None:
    tool = find_bsdtar()
    if tool is None:
        raise RarToolMissing(archive.name)
    # The archive path goes after -f, so a name starting with "-" isn't read as an option.
    names = [line for line in _run_bsdtar(tool, ["-tf", str(archive)], archive).splitlines() if line]
    _check_names(archive.name, names)
    total = 0
    for line in _run_bsdtar(tool, ["-tvf", str(archive)], archive).splitlines():
        match = _VERBOSE_RE.match(line)
        if not match:
            continue
        if match.group(1) in ("l", "h"):
            raise ExtractError(f"{archive.name} contains links, which mod packages don't use.")
        total += int(match.group(2))
    _check_size(archive.name, total)
    # bsdtar refuses absolute paths, ".." and writing through links unless told otherwise (-P).
    _run_bsdtar(tool, ["-xf", str(archive), "-C", str(root)], archive)


def _zip_tree(root: Path, dest_zip: Path, archive_name: str) -> None:
    files = [path for path in sorted(root.rglob("*")) if path.is_file() and not path.is_symlink()]
    if not files:
        raise ExtractError(f"{archive_name} has no files.")
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    # Ship mods unpack to about 500 MB. Level 1 zips them in a quarter of the default's time, about 20% larger.
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=1) as out:
        for path in files:
            out.write(path, path.relative_to(root).as_posix())

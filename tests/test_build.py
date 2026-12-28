from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest


def _load_build():
    path = Path(__file__).resolve().parents[1] / "scripts" / "build.py"
    spec = importlib.util.spec_from_file_location("sailwind_mod_sync_build", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_default_build_is_incremental() -> None:
    build = _load_build()
    args = build.parse_args([])
    assert args.release is False
    freeze = build.pyinstaller_args(windowed=True, clean=False)
    assert "--clean" not in freeze
    assert "--noupx" in freeze
    assert "--noconfirm" in freeze


def test_release_build_cleans_cache() -> None:
    build = _load_build()
    args = build.parse_args(["--release", "--skip-shortcut"])
    assert args.release is True
    freeze = build.pyinstaller_args(windowed=True, clean=True)
    assert "--clean" in freeze
    assert "--noupx" in freeze
    assert freeze.count("--clean") == 1


@pytest.mark.skipif(os.name != "nt", reason="Authenticode signing is Windows-only")
def test_release_implies_sign() -> None:
    build = _load_build()
    args = build.parse_args(["--release", "--skip-shortcut"])
    assert args.sign is True
    skipped = build.parse_args(["--release", "--skip-sign"])
    assert skipped.sign is False
    incremental = build.parse_args([])
    assert incremental.sign is False
    explicit = build.parse_args(["--sign"])
    assert explicit.sign is True


def test_sign_and_skip_sign_conflict() -> None:
    build = _load_build()
    try:
        build.parse_args(["--sign", "--skip-sign"])
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("expected parse_args to reject --sign with --skip-sign")


def test_load_signing_metadata(tmp_path: Path) -> None:
    build = _load_build()
    path = tmp_path / "metadata.json"
    try:
        build.load_signing_metadata(path)
        raise AssertionError("expected missing metadata to fail")
    except SystemExit:
        pass
    path.write_text('{"Endpoint": "https://eus.codesigning.azure.net"}', encoding="utf-8")
    try:
        build.load_signing_metadata(path)
        raise AssertionError("expected incomplete metadata to fail")
    except SystemExit:
        pass
    path.write_text(
        '{"Endpoint": "https://eus.codesigning.azure.net",'
        '"CodeSigningAccountName": "acct",'
        '"CertificateProfileName": "prof"}',
        encoding="utf-8",
    )
    data = build.load_signing_metadata(path)
    assert data["CodeSigningAccountName"] == "acct"


def test_kit_version_and_signtool_discovery(tmp_path: Path, monkeypatch) -> None:
    build = _load_build()
    assert build.kit_version_tuple("10.0.26100.0") == (10, 0, 26100)
    assert build.kit_version_tuple("bin") is None
    kits = tmp_path / "Windows Kits" / "10" / "bin"
    old = kits / "10.0.20348.0" / "x64"
    old.mkdir(parents=True)
    (old / "signtool.exe").write_bytes(b"MZ")
    newest = kits / "10.0.26100.0" / "x64"
    newest.mkdir(parents=True)
    (newest / "signtool.exe").write_bytes(b"MZ")
    mid = kits / "10.0.22621.0" / "x64"
    mid.mkdir(parents=True)
    (mid / "signtool.exe").write_bytes(b"MZ")
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    monkeypatch.delenv("SMS_SIGNTOOL", raising=False)
    found = build.find_signtool()
    assert found == newest / "signtool.exe"


def test_binaries_to_sign(tmp_path: Path) -> None:
    build = _load_build()
    exe = tmp_path / "SailwindModSynchronizer.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "python3.dll").write_bytes(b"MZ")
    (tmp_path / "readme.txt").write_text("no", encoding="utf-8")
    nested = tmp_path / "PySide6"
    nested.mkdir()
    (nested / "Qt6Core.dll").write_bytes(b"MZ")
    names = {path.name for path in build.binaries_to_sign(tmp_path)}
    assert names == {"SailwindModSynchronizer.exe", "python3.dll", "Qt6Core.dll"}


def test_sign_files_batches(tmp_path: Path, monkeypatch) -> None:
    build = _load_build()
    calls: list[list[str]] = []

    def fake_call(cmd, *args, **kwargs):
        calls.append(list(cmd))
        return 0

    monkeypatch.setattr(build.subprocess, "check_call", fake_call)
    files = [tmp_path / f"f{i}.dll" for i in range(20)]
    for path in files:
        path.write_bytes(b"MZ")
    signtool = tmp_path / "signtool.exe"
    dlib = tmp_path / "Azure.CodeSigning.Dlib.dll"
    metadata = tmp_path / "metadata.json"
    build.sign_files(signtool, dlib, metadata, files)
    assert len(calls) == 2
    assert calls[0][0] == str(signtool)
    assert "/dlib" in calls[0]
    assert str(dlib) in calls[0]
    assert str(metadata) in calls[0]
    assert str(files[0]) in calls[0]
    assert str(files[-1]) in calls[1]


@pytest.mark.skipif(os.name != "nt", reason="OneDrive read-only flags are a Windows build concern")
def test_clear_readonly_makes_files_and_folders_writable(tmp_path: Path) -> None:
    import os
    import stat

    build = _load_build()
    folder = tmp_path / "dist" / "plugins"
    folder.mkdir(parents=True)
    dll = folder / "qico.dll"
    dll.write_bytes(b"MZ")
    for path in (dll, folder):
        os.chmod(path, stat.S_IREAD)
    assert build.clear_readonly(tmp_path / "dist", tmp_path / "missing") == 2
    assert os.access(dll, os.W_OK)
    dll.unlink()
    folder.rmdir()


def test_exe_in_use_is_false_for_missing_or_idle_exe(tmp_path: Path) -> None:
    build = _load_build()
    exe = tmp_path / "App.exe"
    assert not build.exe_in_use(exe)
    exe.write_bytes(b"MZ")
    assert not build.exe_in_use(exe)


def test_linux_extras_and_archive(tmp_path: Path) -> None:
    import tarfile

    build = _load_build()
    dist = tmp_path / "SailwindModSynchronizer"
    dist.mkdir()
    (dist / "SailwindModSynchronizer").write_bytes(b"\x7fELF")
    written = build.write_linux_extras(dist)
    names = {path.name for path in written}
    assert names == {"sailwind-mod-sync", "install-desktop-entry.sh", "icon.png"}
    launcher = (dist / "sailwind-mod-sync").read_bytes()
    assert launcher.startswith(b"#!/bin/sh\n") and b"\r\n" not in launcher
    assert b"unset LD_LIBRARY_PATH LD_PRELOAD" in launcher
    assert b'exec "$here/SailwindModSynchronizer"' in launcher
    desktop = (dist / "install-desktop-entry.sh").read_text(encoding="utf-8")
    assert "Exec=\"$here/sailwind-mod-sync\"" in desktop and "Icon=$here/icon.png" in desktop

    archive = build.tar_dist(dist, tmp_path / "out" / "SailwindModSynchronizer-9.9.9-linux-x86_64.tar.gz")
    with tarfile.open(archive) as tar:
        members = {member.name: member for member in tar.getmembers()}
    assert "SailwindModSynchronizer/sailwind-mod-sync" in members
    assert "SailwindModSynchronizer/SailwindModSynchronizer" in members
    if os.name != "nt":
        assert members["SailwindModSynchronizer/sailwind-mod-sync"].mode & 0o111
        assert members["SailwindModSynchronizer/install-desktop-entry.sh"].mode & 0o111


@pytest.mark.skipif(os.name == "nt", reason="Signing is skipped only on Linux builds")
def test_linux_release_does_not_sign() -> None:
    build = _load_build()
    args = build.parse_args(["--release"])
    assert args.release and not args.sign


def test_exe_running_processes_matches_the_exact_path(tmp_path: Path, monkeypatch) -> None:
    import subprocess as subprocess_module

    build = _load_build()
    exe = tmp_path / "dist" / "App.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"MZ")
    other = tmp_path / "elsewhere" / "App.exe"
    listing = f"111\t{str(exe.resolve()).upper()}\n222\t{other}\nnot-a-pid\t{exe}\n"
    monkeypatch.setattr(
        build.subprocess, "run",
        lambda *args, **kwargs: subprocess_module.CompletedProcess(args, 0, stdout=listing, stderr=""),
    )
    assert build.exe_running_processes(exe) == [111]

    def broken(*args, **kwargs):
        raise OSError("no powershell")

    monkeypatch.setattr(build.subprocess, "run", broken)
    assert build.exe_running_processes(exe) == []


def _launcher_dir(tmp_path: Path) -> tuple[Path, Path]:
    build = _load_build()
    app = tmp_path / "SailwindModSynchronizer"
    app.mkdir()
    marker = tmp_path / "started"
    binary = app / "SailwindModSynchronizer"
    binary.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    binary.chmod(0o755)
    build.write_linux_extras(app)
    return app, marker


@pytest.mark.skipif(os.name == "nt", reason="Runs the Linux launcher")
def test_launcher_waits_for_a_running_update(tmp_path: Path) -> None:
    import subprocess
    import time

    app, marker = _launcher_dir(tmp_path)
    updater = subprocess.Popen(["sleep", "3"])
    lock = app / ".update-in-progress"
    lock.write_text(f"{updater.pid}\n", encoding="utf-8")
    launcher = subprocess.Popen([str(app / "sailwind-mod-sync")])
    time.sleep(1.5)
    assert not marker.exists()  # still waiting for the update
    updater.wait(10)
    lock.unlink()  # what the apply script does when the copy is done
    assert launcher.wait(10) == 0
    assert marker.exists()


@pytest.mark.skipif(os.name == "nt", reason="Runs the Linux launcher")
def test_launcher_ignores_a_stale_update_lock(tmp_path: Path) -> None:
    import subprocess
    import time

    app, marker = _launcher_dir(tmp_path)
    finished = subprocess.Popen(["true"])
    finished.wait(5)
    lock = app / ".update-in-progress"
    lock.write_text(f"{finished.pid}\n", encoding="utf-8")
    started = time.monotonic()
    assert subprocess.run([str(app / "sailwind-mod-sync")], timeout=20).returncode == 0
    assert time.monotonic() - started < 5
    assert marker.exists() and not lock.exists()


@pytest.mark.skipif(os.name == "nt", reason="Runs the Linux launcher")
def test_launcher_starts_right_away_without_a_lock(tmp_path: Path) -> None:
    import subprocess

    app, marker = _launcher_dir(tmp_path)
    assert subprocess.run([str(app / "sailwind-mod-sync")], timeout=20).returncode == 0
    assert marker.exists()


def test_launcher_wait_block_is_parsed_before_it_runs() -> None:
    # The update may replace the launcher while it waits; the wait and the re-exec must be
    # inside one if-block so the shell has read them all before running any of it.
    script = _load_build().LINUX_LAUNCHER_SCRIPT
    block = script[script.index("if [ -f"):script.index("\nfi\n") + 4]
    assert "while" in block and 'exec "$here/sailwind-mod-sync"' in block


def test_check_runtime_deps_fails_without_py7zr(monkeypatch) -> None:
    import builtins

    build = _load_build()
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "py7zr":
            raise ImportError("No module named 'py7zr'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(SystemExit, match="py7zr"):
        build._check_runtime_deps()

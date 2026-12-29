from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path


def _wait_for_readers(action: Callable[[], object]) -> None:
    """Run ``action``, trying again for up to a second while something is reading the files it needs.

    Windows refuses to move, replace or delete a file while it is open, or a folder with an open file in it.
    """
    deadline = time.monotonic() + 1
    while True:
        try:
            action()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
        time.sleep(0.02)


def replace_path(source: Path, target: Path) -> None:
    """Move ``source`` over ``target``, waiting briefly for anything reading either of them."""
    _wait_for_readers(lambda: source.replace(target))


def remove_folder(folder: Path) -> None:
    """Delete ``folder``, waiting briefly for anything reading a file in it."""
    _wait_for_readers(lambda: shutil.rmtree(folder))


def atomic_write_json(path: Path, payload: object) -> None:
    """Replace ``path`` with ``payload`` as indented JSON; readers see either the old or the new file, never a part."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        replace_path(Path(tmp_name), path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data``; a failure leaves the old file whole and no temporary file behind."""
    fd, tmp_name = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        replace_path(Path(tmp_name), path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

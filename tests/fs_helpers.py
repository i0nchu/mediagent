"""Real filesystem links for tests, including unprivileged Windows hosts."""

import os
from pathlib import Path


def link_directory(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314:
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def link_file(link: Path, target: Path) -> None:
    """Use a junction on the file's empty parent if file symlinks require privileges."""

    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target)
    except OSError as exc:
        if os.name != "nt" or exc.winerror != 1314 or link.name != target.name:
            raise
        link.parent.rmdir()
        link_directory(link.parent, target.parent)

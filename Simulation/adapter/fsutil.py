"""Hard-link helpers for shared assets.

IMPORTANT: Files that have been hard-linked are SHARED between the source and
the destination. Any program that received a hard-linked path MUST NOT
modify the file in-place (i.e. must not open it with 'w', 'r+', 'a', or use
numpy memmap in 'r+' mode). To replace a hard-linked file, write a new file
and use os.replace() to atomically swap it in. This is the only safe pattern
for files that may be hard-linked.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path


def link_or_copy(src: str | Path, dst: str | Path) -> str:
    """Hard-link src to dst; fall back to copy2 on OSError (e.g. cross-device).

    Returns 'link' or 'copy'.
    Raises FileExistsError if dst already exists.
    Creates dst parent directories as needed.
    """
    src = Path(src)
    dst = Path(dst)
    if dst.exists():
        raise FileExistsError(f"Destination already exists: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
        return "link"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def link_tree(src_dir: str | Path, dst_dir: str | Path) -> dict[str, int]:
    """Recursively hard-link (or copy) src_dir to dst_dir.

    dst_dir must not exist; raises FileExistsError otherwise.
    Directory structure is recreated; each file is processed with link_or_copy.
    Returns {'link': n, 'copy': m} counts.
    """
    src_dir = Path(src_dir)
    dst_dir = Path(dst_dir)
    if dst_dir.exists():
        raise FileExistsError(f"Destination directory already exists: {dst_dir}")
    counts: dict[str, int] = {"link": 0, "copy": 0}
    for dirpath, dirnames, filenames in os.walk(src_dir):
        dirpath = Path(dirpath)
        rel = dirpath.relative_to(src_dir)
        target_dir = dst_dir / rel
        target_dir.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            src_file = dirpath / filename
            dst_file = target_dir / filename
            result = link_or_copy(src_file, dst_file)
            counts[result] += 1
    return counts

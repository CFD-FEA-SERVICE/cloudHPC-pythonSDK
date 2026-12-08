"""tar.gz of a case folder, with the folder *content* at the archive root
(same layout as ``tar -cf upload.tar.gz *`` in cloudHPCexec)."""

import fnmatch
import os
import tarfile
from typing import Iterable, Iterator, Optional, Sequence, Tuple

DEFAULT_EXCLUDE: Tuple[str, ...] = (".git", ".svn", "__pycache__", "*.pyc", "*.part",
                                    ".DS_Store", "Thumbs.db")


def _excluded(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(name, p) for p in patterns)


def iter_files(src_dir: str, exclude: Sequence[str]) -> Iterator[Tuple[str, str]]:
    """Yield (path, arcname) for every file and empty folder under src_dir."""
    src_dir = os.path.abspath(src_dir)
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = sorted(d for d in dirs if not _excluded(d, exclude))
        rel_root = os.path.relpath(root, src_dir)
        if rel_root != "." and not files and not dirs:
            yield root, rel_root.replace(os.sep, "/")
        for f in sorted(files):
            if _excluded(f, exclude):
                continue
            path = os.path.join(root, f)
            arc = f if rel_root == "." else f"{rel_root}/{f}".replace(os.sep, "/")
            yield path, arc


def make_archive(src_dir: str, dest: str, exclude: Optional[Sequence[str]] = None,
                 compresslevel: int = 6) -> str:
    """Write dest (tar.gz) with the content of src_dir and return dest."""
    if not os.path.isdir(src_dir):
        raise NotADirectoryError(src_dir)
    patterns = tuple(DEFAULT_EXCLUDE if exclude is None else exclude)
    dest_abs = os.path.abspath(dest)
    with tarfile.open(dest, "w:gz", compresslevel=compresslevel) as tar:
        for path, arc in iter_files(src_dir, patterns):
            if os.path.abspath(path) == dest_abs:
                continue
            tar.add(path, arcname=arc, recursive=False)
    return dest

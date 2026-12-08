"""Storage folder names accepted by cloudHPC (one rule for upload and launch).

Applied only to folders the SDK creates or launches on (upload targets,
launch folder/mesh, desktops). Paths of files already in the storage (download,
read_text, exists, delete, list) are never checked, so they stay reachable
whatever their name.
"""

# Characters cloudHPC rejects in folder names (same list as the MCP), plus
# any whitespace character.
INVALID_CHARS = set(",()'$~\"#*?")


def check_folder(folder: str) -> str:
    """Normalised folder (no leading/trailing '/'); ValueError if cloudHPC would
    reject it."""
    folder = (folder or "").strip().strip("/")
    if not folder:
        raise ValueError("Storage folder name is empty")
    parts = folder.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Folder '{folder}': empty, '.' or '..' path components "
                         "are not allowed")
    bad = sorted({c for c in folder if c in INVALID_CHARS or c.isspace()})
    if bad:
        raise ValueError(f"Folder name '{folder}' contains characters cloudHPC rejects: "
                         + " ".join(repr(c) for c in bad))
    return folder

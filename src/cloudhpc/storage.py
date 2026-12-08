"""Storage: upload, browse, read, download and delete files — always by PATH.

Storage ids are never exposed: today's API still needs them for some calls
(view-url, delete-bulk, folder listing), so the private helpers below resolve
paths to ids. When the path-based endpoints are online (e.g.
/storage/view-url-path) only those helpers change, not the public methods.

Storage files are deleted automatically after 60 days.
"""

import os
import posixpath
import shutil
import tempfile
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Union

from . import errors
from ._archive import make_archive
from ._http import OCTET, ProgressCallback, Transport
from ._names import check_folder
from .models import StorageItem

UPLOAD_NAME = "upload.tar.gz"
MAX_PAGES = 50                    # safety cap on every paged listing
TEXT_LIMIT = 256 * 1024           # read_text() default byte limit
DELETE_BATCH = 1                  # delete-bulk fails today with more than one id
RESULT_EXTENSIONS = (".tar.gz", ".rmed", ".frd")
NOT_RESULTS = ("upload.tar.gz",)
NOT_RESULT_PREFIXES = ("CloudHPC-massive-files",)
DIR_TYPES = ("dir", "folder", "directory")   # "type" of a folder in view-by-path

PathRef = Union[str, StorageItem]  # storage path; a StorageItem stands for its path


def _folder_arg(folder: Optional[str]) -> str:
    """Lenient normalisation for folders that already exist (list): no name rule."""
    folder = (folder or "").strip().strip("/")
    if not folder:
        raise ValueError("Storage folder name is empty (use list() for the root)")
    return folder


def _path(path: PathRef) -> str:
    """Storage path of a file or folder: a string, or a StorageItem (its path
    is used, never its id)."""
    if isinstance(path, StorageItem):
        path = path.path
    if not isinstance(path, str):
        raise TypeError("Pass the storage path (e.g. 'RUN/FDS.tar.gz'), "
                        f"not {type(path).__name__}")
    path = path.strip().strip("/")
    if not path:
        raise ValueError("Storage path is empty")
    return path


class Storage:
    def __init__(self, transport: Transport):
        self._t = transport

    # ------------------------------------------------------------------ upload
    @staticmethod
    def _target(folder: str, filename: str):
        """Check an upload target. The folder, and any sub-folders inside
        filename (e.g. ``_push/system/controlDict``), follow the cloudHPC
        folder-name rule. The file name itself (last component) may contain
        spaces or brackets: only empty, '.', '..', backslashes and control
        characters are rejected."""
        folder = check_folder(folder)
        filename = (filename or "").strip().strip("/")
        if not filename:
            raise ValueError("filename is empty")
        subdir, _, name = filename.rpartition("/")
        if subdir:
            check_folder(f"{folder}/{subdir}")   # sub-folders: same rule as folders
        if name in (".", "..") or "\\" in name or any(ord(c) < 32 for c in name):
            raise ValueError(f"File name '{name}' is not allowed")
        return folder, filename

    def upload_url(self, folder: str, filename: str, *, content_type: str = OCTET) -> str:
        """Signed upload URL for ``folder/filename`` (filename may contain
        sub-folders, e.g. ``_push/system/controlDict``). The PUT must use the
        same Content-Type."""
        folder, filename = self._target(folder, filename)
        reply = self._t.request("POST", "/storage/upload-url", {
            "dirname": folder, "filename": filename, "contentType": content_type,
        }, idempotent=True)
        url = reply.get("url") if isinstance(reply, dict) else None
        if not url:
            raise errors.CloudHPCError("storage/upload-url did not return an upload URL",
                                       path="/storage/upload-url", payload=reply)
        return url

    def upload_file(self, local_path: str, folder: str, filename: Optional[str] = None, *,
                    content_type: str = OCTET, progress: Optional[ProgressCallback] = None,
                    refresh: bool = True) -> str:
        """Upload one local file to ``folder/filename`` and return that storage path."""
        folder, filename = self._target(folder, filename or os.path.basename(local_path))
        url = self.upload_url(folder, filename, content_type=content_type)
        self._t.put_file(url, local_path, content_type, progress)
        if refresh:
            self.refresh()
        return f"{folder}/{filename}"

    def upload_bytes(self, data: Union[bytes, str], folder: str, filename: str, *,
                     content_type: str = OCTET, refresh: bool = True) -> str:
        """Upload small in-memory content (e.g. a live-update file)."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        folder, filename = self._target(folder, filename)
        url = self.upload_url(folder, filename, content_type=content_type)
        self._t.put_bytes(url, data, content_type)
        if refresh:
            self.refresh()
        return f"{folder}/{filename}"

    def upload_folder(self, local_dir: str, folder: Optional[str] = None, *,
                      archive_name: str = UPLOAD_NAME, exclude: Optional[Sequence[str]] = None,
                      progress: Optional[ProgressCallback] = None) -> str:
        """Compress the content of local_dir and upload it as ``folder/upload.tar.gz``
        (extracted when the job starts). folder defaults to the name of local_dir,
        as in cloudHPCexec. Returns the storage folder."""
        # checked before compressing, so a bad name fails at once
        folder = check_folder(folder or os.path.basename(os.path.abspath(local_dir)))
        tmpdir = tempfile.mkdtemp(prefix="cloudhpc-")
        try:
            archive = make_archive(local_dir, os.path.join(tmpdir, archive_name), exclude)
            self.upload_file(archive, folder, archive_name, progress=progress)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        return folder

    def refresh(self) -> None:
        """Refresh the server-side storage index cache (after uploads/deletions)."""
        try:
            self._t.request("DELETE", "/user/delete-cache")
        except errors.CloudHPCError:
            pass  # only a cache: never fail an operation because of it

    # ------------------------------------------------- private: path -> id
    def _item_id(self, path: str) -> int:
        """Id of a file/folder from its path (POST /storage/view-by-path)."""
        try:
            reply = self._t.request("POST", "/storage/view-by-path", {"path": path},
                                    idempotent=True)
        except errors.NotFoundError:
            reply = None
        fid = reply.get("id") if isinstance(reply, dict) else None
        if fid in (None, ""):
            raise errors.NotFoundError(
                f"'{path}' not found in the storage (files are deleted after 60 days)")
        return int(fid)

    def _pages(self, path_fmt: str) -> Iterator[StorageItem]:
        """Walk a paged listing: stop at an empty page, at a page with only items
        already seen (the API may return the same page again) or at MAX_PAGES."""
        seen = set()
        for page in range(1, MAX_PAGES + 1):
            items = self._t.request("GET", path_fmt.format(page=page)) or []
            new = [StorageItem.from_api(it) for it in items if isinstance(it, dict)]
            new = [it for it in new if (it.get("id"), it.name) not in seen]
            if not new:
                return
            seen.update((it.get("id"), it.name) for it in new)
            yield from new

    def _children(self, folder_id: Optional[int]) -> List[StorageItem]:
        if folder_id is None:
            return list(self._pages("/storage/index/name/asc/{page}"))
        return list(self._pages(f"/storage/index/name/asc/parent_id/{int(folder_id)}/{{page}}"))

    def _walk(self, folder: str) -> Optional[int]:
        fid: Optional[int] = None
        for part in folder.split("/"):
            match = next((it for it in self._children(fid)
                          if it.is_dir and it.basename == part), None)
            if match is None or match.get("id") in (None, ""):
                return None
            fid = int(match.get("id"))
        return fid

    def _folder_id(self, folder: str) -> int:
        """Folder id from its path: view-by-path (one call); if that misses, walk
        the tree from the root, refreshing the server index cache once.

        view-by-path reads the same cached index, so a folder created moments ago
        can be missing there: the walk + refresh() fallback still finds it. A path
        that points to a file is never taken as a folder."""
        try:
            reply = self._t.request("POST", "/storage/view-by-path", {"path": folder},
                                    idempotent=True)
        except (errors.AuthError, errors.RateLimitError, errors.BlockedError,
                errors.NetworkError):
            raise              # the walk would fail the same way: don't waste calls
        except errors.CloudHPCError:
            reply = None       # not found, generic error, 5xx...: fall back to the walk
        if (isinstance(reply, dict) and reply.get("id") not in (None, "")
                and str(reply.get("type", "dir")).lower() in DIR_TYPES):
            return int(reply["id"])
        fid = self._walk(folder)
        if fid is None:
            self.refresh()
            fid = self._walk(folder)
        if fid is None:
            raise errors.NotFoundError(
                f"Folder '{folder}' not found (files are deleted after 60 days)")
        return fid

    # ----------------------------------------------------------------- listing
    def list(self, folder: Optional[str] = None) -> List[StorageItem]:
        """Files and folders at the storage root, or inside ``folder``, by name."""
        if folder is None:
            return self._children(None)
        return self._children(self._folder_id(_folder_arg(folder)))

    def exists(self, path: PathRef) -> bool:
        try:
            self._item_id(_path(path))
            return True
        except errors.NotFoundError:
            return False

    def results(self, folder: str) -> List[StorageItem]:
        """Result files of a simulation folder (``*.tar.gz``, ``*.rmed``, ``*.frd``),
        largest first. Leaves out the uploaded case and ``CloudHPC-massive-files-*``
        (it only bundles many files for deletion: use the solver archive)."""
        out = []
        for it in self.list(folder):
            name = it.basename
            if it.is_dir or not name.endswith(RESULT_EXTENSIONS) or name in NOT_RESULTS:
                continue
            if name.startswith(NOT_RESULT_PREFIXES):
                continue
            out.append(it)
        return sorted(out, key=lambda i: -(i.size or 0))

    # ---------------------------------------------------------------- download
    def download_url(self, path: PathRef, *, wait: float = 20, poll: float = 2) -> str:
        """Temporary download link of a file, given its storage path. The link
        may be missing at first: retry every ``poll`` s up to ``wait`` s."""
        path = _path(path)
        fid = self._item_id(path)          # until /storage/view-url-path is online
        # a bounded number of view-url calls: wait/poll + 1
        tries = max(1, int(wait // max(poll, 0.1)) + 1)
        for i in range(tries):
            reply = self._t.request("GET", f"/storage/view-url/{fid}")
            url = reply.get("mediaLink") if isinstance(reply, dict) else None
            if url:
                return url
            if i < tries - 1:
                self._t._sleep(poll)
        raise errors.CloudHPCError(f"Download link of '{path}' not ready after "
                                   f"{wait:.0f} s, try again in a minute",
                                   path="/storage/view-url", payload=reply)

    def download(self, path: PathRef, dest: str = ".", *,
                 progress: Optional[ProgressCallback] = None, wait: float = 20) -> str:
        """Download a file given its storage path (e.g. ``RUN/FDS.tar.gz``).
        dest may be a folder (the storage file name is kept) or a file path.
        ``wait``: seconds to wait for the download link (see download_url).
        Returns the local path."""
        path = _path(path)
        if os.path.isdir(dest):
            dest = os.path.join(dest, posixpath.basename(path))
        url = self.download_url(path, wait=wait)
        return self._t.get_file(url, dest, progress)

    def read_text(self, path: PathRef, *, max_bytes: int = TEXT_LIMIT,
                  encoding: str = "utf-8") -> str:
        """Content of a small text file (e.g. system/controlDict). Raises
        TransferError above max_bytes."""
        url = self.download_url(path, wait=6)
        return self._t.get_bytes(url, max_bytes).decode(encoding, errors="replace")

    # ------------------------------------------------------------------ delete
    def delete(self, paths: Union[PathRef, Iterable[PathRef]]) -> List[str]:
        """Delete one or more files/folders (a folder with all its content), by path.

        All paths are resolved first, so if one does not exist nothing is deleted
        (NotFoundError). Then every path is tried, one request each: if some fail,
        PartialDeleteError lists ``deleted`` and ``failed`` ({path: message}), so
        only the failed ones need a retry. A wrong API key stops at once
        (AuthError). Deletion is asynchronous on the platform and takes a few
        minutes. Returns the deleted paths."""
        if isinstance(paths, (str, StorageItem)):
            paths = [paths]
        clean = [_path(p) for p in paths]
        ids = [self._item_id(p) for p in clean]   # a missing path deletes nothing
        deleted: List[str] = []
        failed: Dict[str, str] = {}
        try:
            for i in range(0, len(ids), DELETE_BATCH):
                chunk = list(zip(clean[i:i + DELETE_BATCH], ids[i:i + DELETE_BATCH]))
                try:
                    self._t.request("DELETE", "/storage/delete-bulk",
                                    {"bulk_ids": [fid for _, fid in chunk]}, idempotent=False)
                    deleted.extend(p for p, _ in chunk)
                except errors.AuthError:
                    raise                          # a wrong key fails every request: stop
                except errors.CloudHPCError as e:
                    failed.update({p: str(e) for p, _ in chunk})
        finally:
            self.refresh()
        if failed:
            raise errors.PartialDeleteError(
                f"{len(failed)} of {len(clean)} item(s) not deleted: {', '.join(failed)}",
                deleted=deleted, failed=failed)
        return deleted

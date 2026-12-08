# Changelog

## Unreleased
- README: `pip install cloudhpc` (published on PyPI); GitHub install kept for unreleased changes.

## 0.1.0
- Catalogue: vCPU, RAM types, scripts, `catalog()`, `check_key()` (view-ram).
- Simulations: launch (mesh, regular, optional validation), get (short/full view),
  list (newest first, filters, limit), stop (soft/hard, active check), sync, wait
  (full view at the end), resume (same settings), remote desktop start/link.
- Storage by path only (no public ids): upload file/bytes/folder, upload URL,
  list, exists, results, download URL, download, read_text, delete (delete-bulk,
  one id per request).
- Rate limit from `x-ratelimit-*` headers with local block; per-endpoint call
  counter and `on_request` hook.
- Pluggable HTTP `sender` for tests; `AsyncClient` for asyncio.
- Typed errors; `Unauthorized.` rewritten to a readable message.
- Standard library only, Python 3.8+.
- `from_env=False` skips only the API key: the server URL is always read from
  `CLOUDHPC_API_URL` / `CLOUDHPC_BASEURL` when `base_url` is not given.
- `storage.delete()` tries every path and raises `PartialDeleteError`
  (`deleted`, `failed`) when some fail; an `AuthError` still stops at once.
- One folder-name rule (`_names.check_folder`) for upload targets, launch
  folder/mesh and desktops; existing storage paths are never checked.
- Repository: https://github.com/CFD-FEA-SERVICE/cloudHPC-pythonSDK (MIT).
- CI: Python 3.8–3.14 installed with uv (any runner image), fail-fast off, build check.
- Folder paths (`list(folder)`, `results(folder)`) are resolved with one
  `view-by-path` call instead of listing the root; the walk from the root stays
  as a fallback (with a cache refresh). On a real account: 0.4 s instead of 36 s.
- `simulations.stop(..., verify=True)` checks after the signal that the run is
  stopping/stopped (bounded number of polls), next to `check` (before).
- README: install from GitHub until the package is published on PyPI.
- `storage.download(..., wait=)` passes the link wait time to `download_url()`.
- Upload file names may contain spaces and brackets: the folder-name rule applies to the folder and to sub-folders inside filename only; '.', '..', '\' and control characters are rejected in the file name.
- Folder lookup falls back to the tree walk on any API error from view-by-path (not only "not found"), except auth, rate-limit, firewall and network errors.

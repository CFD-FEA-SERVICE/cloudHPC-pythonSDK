# Changelog

## 0.1.0 — unreleased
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

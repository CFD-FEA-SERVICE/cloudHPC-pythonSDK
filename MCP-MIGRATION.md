# Replacing `cloudhpc_mcp/client.py` with the SDK

Mapping from the MCP reference ("cloudHPC API v2: the calls made by the MCP
server") to the SDK. Section numbers refer to that document.

## Answers to §8

| §8 need | SDK |
|---|---|
| 1. Async | `cloudhpc.aio.AsyncClient`: same methods, awaitable (worker thread per call). |
| 2. Injectable transport | `Client(sender=...)`: `sender(method, url, headers, data, timeout) -> HTTPResponse`. Covers API calls and signed-URL transfers. |
| 3. One exception class | `CloudHPCError` (subclasses `AuthError`, `RateLimitError`, `NotFoundError`, ...). `Unauthorized.` → "The API key is invalid or not enabled for this endpoint". |
| 4. Rate-limit state | `client.rate_limit` (`hourly_limit/used/remaining`, `daily_*`); local block while the limit is reached in the current hour (`local_rate_limit=True`). |
| 5. Per-endpoint counter | `client.calls_by_endpoint`, `client.calls`, `on_request(method, endpoint, status, seconds)` hook. |
| 6. Quirks | all inside the SDK: page dedupe + 50-page cap, folder walk + cache refresh/retry, `mediaLink` retry, delete-bulk one id per request, cache refresh after uploads/deletions. |
| 7. Streaming | `storage.upload_file` (Content-Length, 8 MB blocks), `download` via `.part`, `read_text(max_bytes=256 KB)`, `upload_bytes`. |
| 8. Constants | `Status`, `ACTIVE_STATUSES`, `FINAL_STATUSES`, `OCTET`, `DESKTOP_SCRIPTS`. |
| 9. Base URL / key | `CLOUDHPC_API_URL` is always read (also with `from_env=False`); in remote mode use `Client(user_key, from_env=False)` — one per request, no global state. Key variable: `CLOUDHPC_API_KEY`. |

## Tool → SDK calls

| MCP tool | SDK |
|---|---|
| list_machine_options / suggest_resources | `cpu_options()`, `ram_options()` |
| list_solvers | `scripts()` |
| launch_simulation | `simulations.launch(..., validate=True)` (summary + confirmation stay in the MCP); folder rule from `cloudhpc._names.check_folder` / `INVALID_CHARS` |
| get_simulation | `simulations.get(id, full=include_log)` |
| wait_for_simulation | `simulations.wait(id, poll, timeout)` (returns the full view) |
| list_simulations | `simulations.list(status=, active=, limit=, max_pages=3)` |
| stop_simulation | `simulations.stop(id, soft=, check=False)` (status already read); `verify=True` to confirm it is stopping |
| sync_simulation | `simulations.sync(id)` |
| resume_simulation | FDS `.restart` check with `storage.list(folder)`, then `simulations.resume(id)` |
| start_desktop / open_remote_desktop | `simulations.start_desktop(...)` / `simulations.desktop_url(id)` |
| get_upload_link | `storage.upload_url(folder, filename)` |
| upload_folder | `storage.upload_folder(local_dir, folder)` (pre-flight checks stay in the MCP) |
| list_storage / list_results | `storage.list(path)` (root: `list(None)`) / `storage.results(folder)` |
| get_download_link / download_results | `storage.download_url(path)` / `storage.download(path, dest)` |
| delete_storage | `storage.delete([paths])`; on `PartialDeleteError` report `e.deleted` / `e.failed` |
| live_settings | `storage.list`, `storage.read_text(path)` |
| update_running_simulation | `storage.upload_bytes(text, folder, "_push/<rel>")`, then `simulations.sync(id)` |
| api_usage | `rate_limit.as_dict()`, `calls_by_endpoint` |

## What stays in the MCP

Catalogue cache with the service key (`CLOUDHPC_CATALOG_APIKEY`, TTL), launch
summaries and confirmations, solver guides, diagnosis of output/logs, FDS
progress parsing, live-update diffs, OAuth. The OAuth metadata links should
point to https://docs.cloudhpc.cloud/MCP/ now that the MCP repository is private.

## Differences to check when switching

- The MCP list for a folder reads `parent_id/{id}` pages by name; the SDK does
  the same (`/storage/index/name/asc/parent_id/{id}/{page}`).
- Errors with text "... not found" become `NotFoundError`; "A technical problem
  has occurred" (also returned for another user's simulation id) stays a
  plain `CloudHPCError`.
- `wait()` makes one extra call at the end for the full view; pass `full=False`
  to skip it.

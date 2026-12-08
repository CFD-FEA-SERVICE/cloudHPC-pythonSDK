# cloudhpc — Python SDK for cloudHPC

Python client for the [cloudHPC](https://cloudhpc.cloud) API v2: upload a case,
launch and monitor simulations, download the results.

- **Standard library only.** No `requests`, no third-party packages: it works
  inside FreeCAD, Blender, QGIS, ParaView and any embedded Python (3.8+).
- **Storage by path.** Files and folders are always addressed by their storage
  path (`folder/sub/file`); storage ids are never exposed.
- **Safe retries.** Rate limits (HTTP 429) are retried with backoff, honouring
  `Retry-After`. Server and network errors are retried only for calls that are
  safe to repeat: a simulation is never launched twice.
- **Rate-limit aware.** Reads the `x-ratelimit-*` headers; when the hourly limit
  is reached it fails locally instead of calling the API.
- **Typed errors**, all derived from `CloudHPCError`.
- **Streaming transfers** straight between disk and the signed storage URLs
  (8 MB blocks, progress callbacks); the API key is never sent to the storage.
- **Sync and async.** `cloudhpc.Client`, and `cloudhpc.aio.AsyncClient` for asyncio.
- **Pluggable HTTP layer** (`sender=`) to mock the API in tests.

## Install

```bash
pip install cloudhpc
```

To try changes not yet released, install from GitHub:

```bash
pip install git+https://github.com/CFD-FEA-SERVICE/cloudHPC-pythonSDK
# a specific tag, branch or commit:
pip install "git+https://github.com/CFD-FEA-SERVICE/cloudHPC-pythonSDK@<ref>"
```

It has no dependencies, so inside an embedded Python (FreeCAD, Blender, ...) you
can also copy the `src/cloudhpc` folder next to your code.

Source: https://github.com/CFD-FEA-SERVICE/cloudHPC-pythonSDK

## Quick start

```python
from cloudhpc import Client, Status

c = Client()   # API key from CLOUDHPC_API_KEY or ~/.cfscloudhpc/apikey

sim_id = c.submit("./my_case", cpu=16, ram="highcpu", script="fds6.9.1")
sim = c.simulations.wait(sim_id, on_update=lambda s: print(s.status_name))

print(sim.output)            # wait() returns the full view: output and logs
if sim.status == Status.COMPLETED:
    for item in c.storage.results(sim.folder):
        c.storage.download(item, ".")
```

`submit()` does what `cloudHPCexec` does: it compresses the content of the folder
into `upload.tar.gz`, uploads it to a storage folder with the same name (it is
extracted when the job starts) and launches the run. Runs use spot instances
unless you pass `regular=True`.

## Configuration

| Setting | Argument | Environment | Default |
|---|---|---|---|
| API key | `api_key=` | `CLOUDHPC_API_KEY` | first line of `~/.cfscloudhpc/apikey` |
| Server | `base_url=` | `CLOUDHPC_API_URL` or `CLOUDHPC_BASEURL` | `https://cloud.cfdfeaservice.it` |
| Read the API key from the environment / apikey file | `from_env=` | | `True` |
| CA bundle | `ca_file=` | `CLOUDHPC_CA_BUNDLE` | system store |
| App name in User-Agent | `app=` | | `cloudhpc-python/<version>` |
| HTTP layer | `sender=` | | urllib |
| Hook after each API call | `on_request=` | | none |

The base URL can be given with or without `/api/v2`. The server URL is not a
secret: it is always taken from `base_url=` or, if that is missing, from the
environment. `from_env` controls only the API key (`CLOUDHPC_API_KEY` and the
apikey file). **A server acting for many users** (e.g. the MCP in remote mode)
must pass `from_env=False` and each user's key: then a request without a key
fails with `AuthError` and never falls back to the server's own key.

Rate limits: 100 calls/hour on free accounts, 500 on full accounts. `wait()`
polls every 60 s by default (never below 15 s).

## API

```python
# catalogue
c.cpu_options()        # [1, 2, 4, ...]
c.ram_options()        # ["highcpu", "standard", "highmem", "highcore", "hypercore", ...]
c.scripts()            # ["fds6.9.1", "openFoam-v2406", ...]  (solver ids for launch)
c.catalog()            # the three above
c.check_key()          # True, or raises AuthError (one call to view-ram)

# storage — always by path
c.storage.upload_folder("./case", "projects/case_01")       # -> "projects/case_01"
c.storage.upload_file("mesh.cgns", "projects/case_01")
c.storage.upload_bytes("endTime 100;", "case_01", "_push/system/controlDict")
c.storage.upload_url("case_01", "big.h5")  # signed URL for an external PUT (curl)
c.storage.list()                           # root
c.storage.list("projects/case_01")         # content, by name (StorageItem)
c.storage.exists("projects/case_01/FDS.tar.gz")
c.storage.results("projects/case_01")      # result files, largest first
c.storage.download_url("projects/case_01/FDS.tar.gz")
c.storage.download("projects/case_01/FDS.tar.gz", "./results")   # wait=20 s for the link
c.storage.read_text("case_01/system/controlDict")   # small files, 256 KB limit
c.storage.delete(["projects/case_01", "old/run"])   # asynchronous on the platform
# -> ["projects/case_01", "old/run"]; if some fail, PartialDeleteError:
#    e.deleted (accepted) and e.failed {path: message} (retry only these)

# simulations
sid = c.simulations.launch(cpu=32, ram="highcore", script="openFoam-v2406",
                           folder="projects/case_01", mesh=None, regular=False,
                           validate=True)
c.simulations.get(sid)                # short view
c.simulations.get(sid, full=True)     # + output and logs
c.simulations.list(active=True, limit=10)   # newest first
c.simulations.stop(sid)               # soft (SIGTSTP); soft=False -> hard (SIGINT)
c.simulations.stop(sid, check=False, verify=True)
#   check:  status read *before* (skip it when you already know the run is active)
#   verify: status polled *after* until stopping/stopped (verify_timeout=60, verify_poll=5)
c.simulations.sync(sid)               # upload partial results / apply _push/
c.simulations.wait(sid, poll=60, timeout=None)
c.simulations.resume(sid)             # same script, cpu, ram, folder, mesh, instance

# remote desktop (billed until stopped)
did = c.simulations.start_desktop(cpu=8, ram="highmem", folder="projects/case_01")
c.simulations.desktop_url(did)        # vnc link once RUNNING
c.simulations.stop(did)

# accounting
c.calls                  # API calls made by this client
c.calls_by_endpoint      # {"GET /simulation/view-short/{n}": 12, ...}
c.rate_limit.as_dict()   # hourly_limit, hourly_used, hourly_remaining, ...

# anything not wrapped yet
c.request("GET", "/simulation/view-cpu")
```

`Simulation` fields: `id`, `status` (`Status` enum), `status_name`, `is_active`,
`is_finished`, `folder`, `script`, `cpu`, `ram`, `regular`, `mesh`, `submitted`,
`ended`, `cpu_hours`, `cost` (euro), `output`, `logs` (full view), `vnc_url`
(only while running); `raw` keeps the whole reply.

`StorageItem` fields: `path`, `basename`, `dirname`, `is_dir`, `size`, `created`, `raw`.

### Folder names

One rule for every folder the SDK creates or launches on (upload targets, the
folder and any sub-folders of an upload's filename (the file name itself may
contain spaces and brackets), `launch(folder, mesh)`, `start_desktop`):
no empty, `.` or `..` components, no whitespace and none of `, ( ) ' $ ~ " # * ?`.
A `ValueError` is raised before any call, so a case is never uploaded to a folder
that cannot be launched. Paths of files already in the storage (download,
read_text, exists, list, delete) are not checked: they stay reachable whatever
their name. The list is `cloudhpc._names.INVALID_CHARS`.

### Errors

All derive from `CloudHPCError`: `AuthError` (invalid key, `Unauthorized.`),
`RateLimitError`, `NotFoundError`, `ServerError` (5xx: nothing started or
billed), `BlockedError` (firewall), `NetworkError`, `TransferError` (signed-URL
upload/download), `PartialDeleteError` (`deleted`, `failed`), `WaitTimeout`.
Invalid arguments (folder names, cpu/ram/script with `validate=True`) raise
`ValueError` before any call.

A `COMPLETED` run means the machine finished, not that the solver succeeded:
check `output`/`logs` or the solver log in the results. Storage files are
deleted automatically after 60 days.

### Async

```python
from cloudhpc.aio import AsyncClient

c = AsyncClient(user_key, from_env=False)
sims = await c.simulations.list(active=True)
await c.storage.download("RUN/FDS.tar.gz", "/tmp")
```

Same methods, awaitable; each call runs the sync client in a worker thread.

### Mocking the HTTP layer

```python
from cloudhpc import Client, HTTPResponse

def sender(method, url, headers, data, timeout):
    if url.endswith("/simulation/view-cpu"):
        return HTTPResponse(200, {"x-ratelimit-hourly-used": "1"}, b'{"response": [2, 4]}')
    return HTTPResponse(404, {}, b'{"errors": ["not found"]}')

c = Client("test-key", sender=sender, from_env=False)
```

The sender receives API calls and signed-URL transfers alike; `data` is `None`,
`bytes` or a file-like object (streamed uploads). It returns an `HTTPResponse`
whose body may be `bytes` or a file-like object; network failures are raised as
`OSError`.

## Platform quirks handled inside the SDK

- paged listings stop at an empty page, at a page with only items already seen
  (the API may repeat a page) or after 50 pages;
- a folder path is resolved with one `view-by-path` call (a path to a file is
  never taken as a folder); only if that misses, the tree is walked from the root,
  and since the storage index is cached on the server, on "not found" the cache is
  refreshed once and the walk retried;
- `view-url` is retried until `mediaLink` appears;
- `delete-bulk` is sent with one id per request (more ids fail today);
- the storage cache is refreshed after uploads and deletions.

## Tests

```bash
python -m unittest discover -s tests -v
```

The unit tests run against an in-process fake of the API (no network, no key).
`tests/test_staging.py` runs the same flows against a real server and is
skipped unless `CLOUDHPC_STAGING_API_KEY` is set; see the top of that file
for the opt-in levels (read-only, storage, launch).

## API coverage

| SDK call | API v2 endpoint(s) |
|---|---|
| `cpu_options()` / `ram_options()` / `scripts()` | `GET /simulation/view-cpu` / `view-ram` / `view-scripts` |
| `simulations.launch()`, `resume()`, `start_desktop()` | `POST /simulation/add` |
| `simulations.get()` | `GET /simulation/view-short/{id}`, `GET /simulation/view/{id}` (full) |
| `simulations.list()` | `GET /simulation/index-short/id/desc/{page}` |
| `simulations.stop()` | `PUT /simulation/stop/{id}` |
| `simulations.sync()` | `PUT /simulation/sync/{id}` |
| `storage.upload_*()` | `POST /storage/upload-url` + PUT signed URL + `DELETE /user/delete-cache` |
| `storage.list()` / `results()` | `POST /storage/view-by-path` (folder) + `GET /storage/index/name/asc/parent_id/{id}/{page}`; root: `GET /storage/index/name/asc/{page}` |
| `storage.download*()` / `read_text()` / `exists()` | `POST /storage/view-by-path` + `GET /storage/view-url/{id}` |
| `storage.delete()` | `POST /storage/view-by-path` + `DELETE /storage/delete-bulk` |

Ids in the storage rows are resolved internally from paths; when path-based
endpoints are available only the SDK internals change.

## License

MIT — © CFD FEA SERVICE SRL

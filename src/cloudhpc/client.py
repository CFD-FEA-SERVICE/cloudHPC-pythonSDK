"""Entry point of the SDK: ``Client``."""

import os
from typing import Any, Dict, List, Optional, Tuple

from ._http import ProgressCallback, RateLimit, RequestHook, Sender, Transport
from ._version import __version__
from .simulations import Simulations
from .storage import Storage

DEFAULT_BASE_URL = "https://cloud.cfdfeaservice.it"
APIKEY_FILE = os.path.join("~", ".cfscloudhpc", "apikey")  # same file as cloudHPCexec


def _normalize_base_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url.endswith("/api/v2"):
        url = url[: -len("/api/v2")]
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def read_api_key_file(path: str = APIKEY_FILE) -> Optional[str]:
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as f:
            return f.readline().strip() or None
    except OSError:
        return None


class Client:
    """cloudHPC API v2 client. Cheap to build and with no global state, so a
    server can create one per request with each user's key.

    API key: ``api_key``; if it is None and ``from_env`` is true, the
    ``CLOUDHPC_API_KEY`` variable, then ``~/.cfscloudhpc/apikey``. ``from_env``
    controls only the API key (the env var and the apikey file). A server acting
    for many users must pass ``from_env=False``, so a request without a key never
    falls back to the server's own key.

    Server: ``base_url``, else ``CLOUDHPC_API_URL`` or ``CLOUDHPC_BASEURL`` (always
    read, whatever ``from_env``), else production. With or without ``/api/v2``.

    ``sender`` replaces the HTTP layer (tests, mocks); ``on_request(method,
    endpoint, status, seconds)`` is called after every API call.

    Example::

        from cloudhpc import Client
        c = Client()
        sim_id = c.submit("my_case", cpu=16, ram="highcpu", script="FDS-6.10.1")
        sim = c.simulations.wait(sim_id)
        for f in c.storage.results(sim.folder):
            c.storage.download(f, ".")
    """

    def __init__(self, api_key: Optional[str] = None, *, base_url: Optional[str] = None,
                 from_env: bool = True, app: Optional[str] = None, timeout: float = 60,
                 transfer_timeout: float = 3600, max_retries: int = 3,
                 ca_file: Optional[str] = None, sender: Optional[Sender] = None,
                 on_request: Optional[RequestHook] = None, local_rate_limit: bool = True):
        key = api_key
        if key is None and from_env:
            key = os.environ.get("CLOUDHPC_API_KEY") or read_api_key_file()
        # The server URL is not a secret: always read it from the environment
        # unless base_url is given (from_env only concerns the API key).
        url = base_url or os.environ.get("CLOUDHPC_API_URL") or os.environ.get("CLOUDHPC_BASEURL")
        url = _normalize_base_url(url or DEFAULT_BASE_URL)
        ua = f"cloudhpc-python/{__version__}"
        if app:  # e.g. "cloudHPC-FreeCAD/1.2", shown in the server logs
            ua = f"{app} {ua}"
        self._t = Transport((key or "").strip(), url, timeout=timeout,
                            transfer_timeout=transfer_timeout, max_retries=max_retries,
                            ca_file=ca_file, user_agent=ua, sender=sender,
                            on_request=on_request, local_rate_limit=local_rate_limit)
        self.simulations = Simulations(self._t, catalog=self.catalog)
        self.storage = Storage(self._t)

    @property
    def base_url(self) -> str:
        return self._t.base_url

    # -------------------------------------------------------------- accounting
    @property
    def calls(self) -> int:
        """API calls made by this client (retries included, transfers excluded)."""
        return self._t.usage.total

    @property
    def calls_by_endpoint(self) -> Dict[str, int]:
        """E.g. {'GET /simulation/view-short/{n}': 12, ...}."""
        return dict(self._t.usage.by_endpoint)

    @property
    def rate_limit(self) -> RateLimit:
        """Last ``x-ratelimit-*`` values seen. When a non-zero limit is reached
        the client fails locally (RateLimitError) until the next hour."""
        return self._t.rate_limit

    # ----------------------------------------------------------------- catalog
    def cpu_options(self) -> List[int]:
        """vCPU counts the account can choose."""
        return [int(v) for v in self._t.request("GET", "/simulation/view-cpu") or []]

    def ram_options(self) -> List[str]:
        """RAM / machine types (highcpu, standard, highmem, highcore, hypercore, ...)."""
        return [str(v) for v in self._t.request("GET", "/simulation/view-ram") or []]

    def scripts(self) -> List[str]:
        """Run scripts (the solver identifiers used at launch) for this account."""
        return [str(v) for v in self._t.request("GET", "/simulation/view-scripts") or []]

    def catalog(self) -> Tuple[List[int], List[str], List[str]]:
        """(cpu_options, ram_options, scripts) — 3 calls."""
        return self.cpu_options(), self.ram_options(), self.scripts()

    def check_key(self) -> bool:
        """True if the API key works (raises AuthError otherwise). One call to
        ``view-ram``, as the MCP OAuth sign-in."""
        self.ram_options()
        return True

    # ------------------------------------------------------------- shortcuts
    def submit(self, local_dir: str, *, cpu: int, ram: str, script: str,
               folder: Optional[str] = None, regular: bool = False,
               progress: Optional[ProgressCallback] = None) -> int:
        """Upload a local case folder and launch it (what ``cloudHPCexec`` does).
        Returns the simulation id. This costs money."""
        folder = self.storage.upload_folder(local_dir, folder, progress=progress)
        return self.simulations.launch(cpu=cpu, ram=ram, script=script, folder=folder,
                                       regular=regular)

    def simulation_page(self, sim_id: int) -> str:
        """Web page of a simulation on the platform."""
        return f"{self.base_url}/en/simulation/view/{int(sim_id)}"

    def request(self, method: str, path: str, body: Any = None, *,
                idempotent: Optional[bool] = None) -> Any:
        """Raw API v2 call (``path`` without ``/api/v2``), for endpoints the SDK
        does not wrap yet. Returns the ``response`` field of the reply."""
        if not path.startswith("/"):
            path = "/" + path
        return self._t.request(method, path, body, idempotent=idempotent)

    def __repr__(self) -> str:
        return f"<cloudhpc.Client {self.base_url}>"

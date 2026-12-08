"""HTTP layer: standard library only (urllib), so the SDK runs inside FreeCAD,
Blender, QGIS and any other embedded Python without extra packages.

Every request goes through a *sender*: a function
``sender(method, url, headers, data, timeout) -> HTTPResponse``. The default
one uses urllib; tests (and the MCP test-suite) can pass their own to mock the
API and the signed storage URLs without a network.
"""

import datetime
import json
import os
import random
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable, Dict, Mapping, Optional, Union

from . import errors
from ._version import __version__

CHUNK = 8 * 1024 * 1024          # transfer block size (as the MCP)
OCTET = "application/octet-stream"
ProgressCallback = Callable[[int, int], None]
RequestHook = Callable[[str, str, int, float], None]   # method, endpoint, status, seconds

# 429 is retried for every method (the server refused the call, nothing
# happened); 502/503/504 and network errors only for idempotent calls, so a
# launch is never sent twice.
_RETRY_SERVER = (502, 503, 504)


# --------------------------------------------------------------------- sender
class HTTPResponse:
    """What a sender returns. ``body`` is read with ``read(n)``; ``close()`` frees it."""

    def __init__(self, status: int, headers: Optional[Mapping[str, str]] = None,
                 body: Union[bytes, BinaryIO, None] = None):
        self.status = int(status)
        self.headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        if body is None or isinstance(body, (bytes, bytearray)):
            import io
            body = io.BytesIO(bytes(body or b""))
        self._body = body

    def header(self, name: str) -> Optional[str]:
        return self.headers.get(name.lower())

    def read(self, n: int = -1) -> bytes:
        return self._body.read() if n is None or n < 0 else self._body.read(n)

    def close(self) -> None:
        close = getattr(self._body, "close", None)
        if close:
            close()


Sender = Callable[[str, str, Dict[str, str], Any, float], HTTPResponse]


def make_ssl_context(ca_file: Optional[str] = None) -> ssl.SSLContext:
    """TLS context. Order: explicit ca_file, CLOUDHPC_CA_BUNDLE, system store,
    then certifi if it happens to be installed (it is never required)."""
    ca = ca_file or os.environ.get("CLOUDHPC_CA_BUNDLE")
    if ca:
        return ssl.create_default_context(cafile=ca)
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and not _has_system_store():
        try:  # some embedded Pythons (FreeCAD on macOS) have no CA store
            import certifi  # type: ignore
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass
    return ctx


def _has_system_store() -> bool:
    paths = ssl.get_default_verify_paths()
    return bool((paths.cafile and os.path.exists(paths.cafile)) or
                (paths.capath and os.path.isdir(paths.capath) and os.listdir(paths.capath)))


def urllib_sender(ssl_context: Optional[ssl.SSLContext] = None) -> Sender:
    """Default sender. Raises OSError (urllib.error.URLError) on network failures."""
    ctx = ssl_context or make_ssl_context()

    def send(method, url, headers, data, timeout):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            r = urllib.request.urlopen(req, timeout=timeout, context=ctx)
            return HTTPResponse(r.status, dict(r.headers.items()), r)
        except urllib.error.HTTPError as e:
            return HTTPResponse(e.code, dict(e.headers.items()) if e.headers else {}, e)

    return send


def _network_error(exc: Exception, url: str) -> errors.CloudHPCError:
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in str(exc):
        return errors.NetworkError(
            f"TLS certificate check failed for {url}: this Python has no usable CA "
            "certificates. Set CLOUDHPC_CA_BUNDLE (or pass ca_file=) to a CA bundle file.")
    return errors.NetworkError(f"Cannot reach {url}: {reason}")


class _ProgressReader:
    """File wrapper that streams in chunks and reports progress."""

    def __init__(self, fobj, size: int, callback: Optional[ProgressCallback]):
        self.fobj = fobj
        self.size = size
        self.done = 0
        self.callback = callback

    def read(self, n: int = -1) -> bytes:
        data = self.fobj.read(CHUNK if n is None or n < 0 else min(n, CHUNK))
        self.done += len(data)
        if self.callback and self.size:
            self.callback(self.done, self.size)
        return data

    def __len__(self) -> int:
        return self.size


# ----------------------------------------------------------------- rate limit
def _hour_key(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y%m%d%H")


@dataclass
class RateLimit:
    """Last values of the ``x-ratelimit-*`` reply headers (None = not seen).
    A limit of 0 means unlimited."""

    hourly_limit: Optional[int] = None
    hourly_used: Optional[int] = None
    daily_limit: Optional[int] = None
    daily_used: Optional[int] = None
    updated: Optional[float] = None   # time.time() of the last reading

    @property
    def hourly_remaining(self) -> Optional[int]:
        if not self.hourly_limit or self.hourly_used is None:
            return None
        return max(0, self.hourly_limit - self.hourly_used)

    def exhausted(self, now: Optional[float] = None) -> Optional[str]:
        """'hourly'/'daily' if a non-zero limit is reached, else None. A reading
        from a previous clock hour (or day) no longer blocks."""
        if self.updated is None:
            return None
        now = time.time() if now is None else now
        if (self.hourly_limit and self.hourly_used is not None and
                self.hourly_used >= self.hourly_limit and
                _hour_key(now) == _hour_key(self.updated)):
            return "hourly"
        if (self.daily_limit and self.daily_used is not None and
                self.daily_used >= self.daily_limit and
                _hour_key(now)[:8] == _hour_key(self.updated)[:8]):
            return "daily"
        return None

    def as_dict(self) -> Dict[str, Any]:
        return {"hourly_limit": self.hourly_limit, "hourly_used": self.hourly_used,
                "daily_limit": self.daily_limit, "daily_used": self.daily_used,
                "hourly_remaining": self.hourly_remaining, "updated": self.updated}


def _int_header(resp: HTTPResponse, name: str) -> Optional[int]:
    v = resp.header(name)
    try:
        return int(float(v)) if v not in (None, "") else None
    except ValueError:
        return None


_NUM = re.compile(r"(?<=/)\d+(?=/|$)")


def endpoint_name(method: str, path: str) -> str:
    """'GET /simulation/view-short/123' -> 'GET /simulation/view-short/{n}'."""
    return f"{method} {_NUM.sub('{n}', path)}"


# ------------------------------------------------------------------ transport
@dataclass
class Usage:
    total: int = 0
    by_endpoint: Dict[str, int] = field(default_factory=dict)


class Transport:
    """Performs the API calls and the storage transfers. Cheap to build, no
    global state: one per client (the MCP builds one per request)."""

    def __init__(self, api_key: str, base_url: str, *, timeout: float = 60,
                 transfer_timeout: float = 3600, max_retries: int = 3,
                 backoff: float = 2.0, max_backoff: float = 60.0,
                 ca_file: Optional[str] = None, user_agent: Optional[str] = None,
                 sender: Optional[Sender] = None, on_request: Optional[RequestHook] = None,
                 local_rate_limit: bool = True,
                 sleep: Callable[[float], None] = time.sleep):
        self.api_key = api_key
        self.base_url = base_url
        self.api = base_url + "/api/v2"
        self.timeout = timeout
        self.transfer_timeout = transfer_timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff = backoff
        self.max_backoff = max_backoff
        self.send = sender or urllib_sender(make_ssl_context(ca_file))
        # cloud.cfdfeaservice.it is behind Cloudflare, which rejects the default
        # "Python-urllib/x.y" user agent (error 1010): always send our own.
        self.user_agent = user_agent or f"cloudhpc-python/{__version__}"
        self.on_request = on_request
        self.local_rate_limit = local_rate_limit
        self.rate_limit = RateLimit()
        self.usage = Usage()
        self._lock = threading.Lock()   # counters may be shared by threads (async client)
        self._sleep = sleep

    # ------------------------------------------------------------------ helpers
    def _delay(self, attempt: int, retry_after: Optional[float]) -> float:
        if retry_after is not None:
            return min(max(retry_after, 0.0), self.max_backoff)
        base = min(self.backoff * (2 ** attempt), self.max_backoff)
        return base * (0.75 + random.random() / 2)  # +/-25% jitter

    @staticmethod
    def _retry_after(resp: Optional[HTTPResponse]) -> Optional[float]:
        value = resp.header("retry-after") if resp is not None else None
        try:
            return float(value) if value is not None else None
        except ValueError:
            return None

    def _record(self, method: str, path: str, resp: Optional[HTTPResponse], t0: float) -> None:
        name = endpoint_name(method, path)
        with self._lock:
            self.usage.total += 1
            self.usage.by_endpoint[name] = self.usage.by_endpoint.get(name, 0) + 1
            if resp is not None:
                rl = self.rate_limit
                seen = False
                for attr, hdr in (("hourly_limit", "x-ratelimit-hourly-limit"),
                                  ("hourly_used", "x-ratelimit-hourly-used"),
                                  ("daily_limit", "x-ratelimit-daily-limit"),
                                  ("daily_used", "x-ratelimit-daily-used")):
                    v = _int_header(resp, hdr)
                    if v is not None:
                        setattr(rl, attr, v)
                        seen = True
                if seen:
                    rl.updated = time.time()
        if self.on_request:
            try:
                self.on_request(method, name.split(" ", 1)[1],
                                resp.status if resp is not None else 0, time.time() - t0)
            except Exception:  # a broken hook must never break a call
                pass

    # --------------------------------------------------------------- API calls
    def request(self, method: str, path: str, body: Any = None, *,
                idempotent: Optional[bool] = None) -> Any:
        """Call ``/api/v2{path}`` and return the ``response`` field of the reply."""
        method = method.upper()
        if idempotent is None:
            idempotent = method != "POST"
        if not self.api_key:
            raise errors.AuthError(
                "No API key: pass api_key=, set CLOUDHPC_API_KEY or write it in "
                "~/.cfscloudhpc/apikey", path=path)
        if self.local_rate_limit:
            which = self.rate_limit.exhausted()
            if which:
                rl = self.rate_limit
                lim = rl.hourly_limit if which == "hourly" else rl.daily_limit
                raise errors.RateLimitError(
                    f"API rate limit reached ({lim} calls per "
                    f"{'hour' if which == 'hourly' else 'day'}); call not sent. "
                    "Try again later.", path=path)
        data = None
        headers = {"X-API-Key": self.api_key, "Accept": "application/json",
                   "User-Agent": self.user_agent}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        attempt = 0
        while True:
            t0 = time.time()
            try:
                resp = self.send(method, self.api + path, dict(headers), data, self.timeout)
                try:
                    raw = resp.read()
                finally:
                    resp.close()
            except (urllib.error.URLError, OSError) as e:
                self._record(method, path, None, t0)
                if idempotent and attempt < self.max_retries:
                    self._sleep(self._delay(attempt, None))
                    attempt += 1
                    continue
                raise _network_error(e, self.api + path) from e
            self._record(method, path, resp, t0)

            code = resp.status
            retryable = code == 429 or (idempotent and code in _RETRY_SERVER)
            if retryable and attempt < self.max_retries:
                self._sleep(self._delay(attempt, self._retry_after(resp)))
                attempt += 1
                continue
            return self._parse(code, raw, resp, path)

    def _parse(self, code: int, raw: bytes, resp: HTTPResponse, path: str) -> Any:
        try:
            reply = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            reply = None

        if code == 429:
            raise errors.RateLimitError(
                "API rate limit reached (100 calls/hour on free accounts, 500 on full "
                "accounts). Try again later.", retry_after=self._retry_after(resp),
                status=code, path=path, payload=reply)
        if isinstance(reply, dict) and "cloudflare" in str(reply.get("type", "")).lower():
            raise errors.BlockedError(
                f"Request blocked by the cloudHPC firewall ({reply.get('title', code)})",
                status=code, path=path, payload=reply)
        if reply is None:
            if code >= 500:
                raise self._server_error(code, path, None)
            raise errors.CloudHPCError(f"HTTP {code} with non-JSON reply on {path}",
                                       status=code, path=path)

        message = None
        if isinstance(reply, dict) and reply.get("errors"):
            err = reply["errors"]
            message = str(err[0] if isinstance(err, list) and err else err)

        if message is not None:
            low = message.lower()
            if low.startswith("unauthorized") or "api key" in low or "apikey" in low:
                raise errors.AuthError(
                    "The API key is invalid or not enabled for this endpoint"
                    + ("" if low.startswith("unauthorized") else f" ({message})"),
                    status=code, path=path, payload=reply)
            if "not found" in low or "not exist" in low or code == 404:
                raise errors.NotFoundError(message, status=code, path=path, payload=reply)
            raise errors.CloudHPCError(message, status=code, path=path, payload=reply)
        if code in (401, 403):
            raise errors.AuthError("The API key is invalid or not enabled for this endpoint",
                                   status=code, path=path, payload=reply)
        if code == 404:
            raise errors.NotFoundError(f"Not found: {path}", status=code, path=path,
                                       payload=reply)
        if code >= 500:
            raise self._server_error(code, path, reply)
        if code >= 400:
            raise errors.CloudHPCError(f"HTTP {code} on {path}", status=code, path=path,
                                       payload=reply)
        if not isinstance(reply, dict) or "response" not in reply:
            raise errors.CloudHPCError(f"Unexpected reply format on {path}", status=code,
                                       path=path, payload=reply)
        return reply["response"]

    @staticmethod
    def _server_error(code: int, path: str, payload: Any) -> errors.ServerError:
        return errors.ServerError(
            f"cloudHPC server error (HTTP {code} on {path}). Nothing was started or "
            "billed. Try again in a few minutes; if it persists, write to "
            "support@cloudhpc.cloud.", status=code, path=path, payload=payload)

    # --------------------------------------------------------------- transfers
    # Signed storage URLs: no API key, not counted in the rate limit.
    def _transfer(self, method: str, url: str, headers: Dict[str, str], data_factory,
                  what: str) -> HTTPResponse:
        attempt = 0
        while True:
            data = data_factory() if data_factory else None
            try:
                resp = self.send(method, url, dict(headers, **{"User-Agent": self.user_agent}),
                                 data, self.transfer_timeout)
            except (urllib.error.URLError, OSError) as e:
                if attempt < self.max_retries:
                    self._sleep(self._delay(attempt, None))
                    attempt += 1
                    continue
                raise errors.TransferError(f"{what} failed: {_network_error(e, url)}") from e
            if resp.status in (429,) + _RETRY_SERVER and attempt < self.max_retries:
                resp.close()
                self._sleep(self._delay(attempt, self._retry_after(resp)))
                attempt += 1
                continue
            if resp.status >= 300:
                detail = resp.read(200)
                resp.close()
                raise errors.TransferError(f"{what} failed: HTTP {resp.status} {detail!r}",
                                           status=resp.status)
            return resp

    def put_file(self, url: str, local_path: str, content_type: str = OCTET,
                 progress: Optional[ProgressCallback] = None) -> None:
        """PUT a local file to a signed URL, streamed from disk with Content-Length.
        The Content-Type must match the one given to upload-url."""
        size = os.path.getsize(local_path)
        files = []

        def body():
            for f in files:
                f.close()
            f = open(local_path, "rb")
            files.append(f)
            return _ProgressReader(f, size, progress)

        try:
            resp = self._transfer("PUT", url, {"Content-Type": content_type,
                                               "Content-Length": str(size)}, body, "Upload")
            resp.close()
        finally:
            for f in files:
                f.close()

    def put_bytes(self, url: str, data: bytes, content_type: str = OCTET) -> None:
        resp = self._transfer("PUT", url, {"Content-Type": content_type,
                                           "Content-Length": str(len(data))},
                              lambda: data, "Upload")
        resp.close()

    def get_file(self, url: str, dest: str,
                 progress: Optional[ProgressCallback] = None) -> str:
        """Download url to dest through a ``.part`` file (no partial files left)."""
        tmp = dest + ".part"
        attempt = 0
        while True:
            resp = self._transfer("GET", url, {}, None, "Download")
            try:
                size = int(resp.header("content-length") or 0)
                done = 0
                with open(tmp, "wb") as f:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, size)
                if size and done != size:
                    raise OSError(f"incomplete download ({done} of {size} bytes)")
                os.replace(tmp, dest)
                return dest
            except OSError as e:
                _remove(tmp)
                if attempt < self.max_retries:
                    self._sleep(self._delay(attempt, None))
                    attempt += 1
                    continue
                raise errors.TransferError(f"Download failed: {e}") from e
            finally:
                resp.close()

    def get_bytes(self, url: str, max_bytes: int) -> bytes:
        """Read a small file; TransferError if it is larger than max_bytes."""
        resp = self._transfer("GET", url, {}, None, "Download")
        try:
            data = resp.read(max_bytes + 1)
        finally:
            resp.close()
        if len(data) > max_bytes:
            raise errors.TransferError(f"File larger than {max_bytes} bytes: not read")
        return data


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass

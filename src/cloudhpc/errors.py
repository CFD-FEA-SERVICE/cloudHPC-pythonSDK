"""Exceptions raised by the cloudHPC SDK.

Every error derives from :class:`CloudHPCError`, so ``except CloudHPCError``
catches them all. The subclasses let callers react to specific cases
(wrong API key, rate limit, missing file, ...).
"""

from typing import Any, Iterable, Mapping, Optional


class CloudHPCError(Exception):
    """Base class for every SDK error.

    Attributes:
        status: HTTP status code, when the error comes from an HTTP reply.
        path: API path of the failed call (e.g. ``/simulation/add``).
        payload: decoded JSON reply, when available.
    """

    def __init__(self, message: str, *, status: Optional[int] = None,
                 path: Optional[str] = None, payload: Any = None):
        super().__init__(message)
        self.status = status
        self.path = path
        self.payload = payload


# Name used by the FreeCAD add-on and the old clients: keep it as an alias.
APIError = CloudHPCError


class AuthError(CloudHPCError):
    """API key missing, not valid, or API access not enabled for the account."""


class NotFoundError(CloudHPCError):
    """Simulation, file or folder not found (storage files are deleted after 60 days)."""


class RateLimitError(CloudHPCError):
    """Too many API calls (100/hour on free accounts, 500/hour on full accounts).

    Attributes:
        retry_after: seconds suggested by the server before retrying, if given.
    """

    def __init__(self, message: str, *, retry_after: Optional[float] = None, **kw: Any):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class ServerError(CloudHPCError):
    """cloudHPC server error (HTTP 5xx). Nothing was started or billed."""


class BlockedError(CloudHPCError):
    """Request blocked by the cloudHPC firewall (Cloudflare)."""


class NetworkError(CloudHPCError):
    """The server could not be reached (DNS, timeout, TLS, proxy, ...)."""


class TransferError(CloudHPCError):
    """Upload to or download from the storage failed."""


class PartialDeleteError(CloudHPCError):
    """Some storage objects were deleted and others were not.

    Attributes:
        deleted: paths whose delete request was accepted.
        failed: {path: error message} for the others (retry only these).
    """

    def __init__(self, message: str, *, deleted: Iterable[str],
                 failed: Mapping[str, str], **kw: Any):
        super().__init__(message, **kw)
        self.deleted = list(deleted)
        self.failed = dict(failed)


class WaitTimeout(CloudHPCError):
    """``Simulations.wait()`` reached its timeout before the run ended."""

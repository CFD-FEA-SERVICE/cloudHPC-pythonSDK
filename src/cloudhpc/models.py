"""Light data classes over the API replies. Each keeps the full reply in
``raw``, so fields the SDK does not wrap yet are still reachable."""

import enum
import posixpath
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

OCTET = "application/octet-stream"   # content type of every storage upload


class Status(enum.IntEnum):
    COMPLETED = 10
    PENDING = 20
    RUNNING = 30
    STOPPING = 40
    STOPPED = 50
    ERROR = 60


ACTIVE_STATUSES = (Status.PENDING, Status.RUNNING, Status.STOPPING)
FINAL_STATUSES = (Status.COMPLETED, Status.STOPPED, Status.ERROR)

DESKTOP_SCRIPTS = {"linux": "ubuntu-static", "windows": "windows-static"}


def _int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _str(value: Any) -> Optional[str]:
    return str(value) if value not in (None, "") else None


@dataclass
class Simulation:
    """A simulation as returned by ``view-short``, ``view`` and ``index-short``.
    ``logs`` and ``output`` are only filled by the full view (``get(id, full=True)``)."""

    id: Optional[int]
    status_code: Optional[int]
    folder: Optional[str]
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Any, sim_id: Optional[int] = None) -> "Simulation":
        data = data if isinstance(data, dict) else {}
        sid = _int(data.get("id"))
        return cls(id=sid if sid is not None else sim_id,
                   status_code=_int(data.get("status")),
                   folder=data.get("folder"),
                   raw=data)

    # ---- status
    @property
    def status(self) -> Optional[Status]:
        try:
            return Status(self.status_code)
        except ValueError:
            return None

    @property
    def status_name(self) -> str:
        st = self.status
        return st.name.capitalize() if st is not None else f"Unknown ({self.status_code})"

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @property
    def is_finished(self) -> bool:
        return self.status in FINAL_STATUSES

    # ---- launch settings
    @property
    def script(self) -> Optional[str]:
        return _str(self.raw.get("script"))

    @property
    def cpu(self) -> Optional[int]:
        return _int(self.raw.get("cpu"))

    @property
    def ram(self) -> Optional[str]:
        return _str(self.raw.get("ram"))

    @property
    def regular(self) -> bool:
        """True for a regular (non-spot) instance (``nopre`` = 1)."""
        return _int(self.raw.get("nopre")) == 1

    @property
    def mesh(self) -> Optional[str]:
        return _str(self.raw.get("mesh"))

    # ---- times and cost
    @property
    def submitted(self) -> Optional[str]:
        """``YYYY-MM-DD HH:MM:SS`` (``idate``)."""
        return _str(self.raw.get("idate"))

    @property
    def ended(self) -> Optional[str]:
        return _str(self.raw.get("edate"))

    @property
    def cpu_hours(self) -> Optional[float]:
        return _float(self.raw.get("cpu_hrs"))

    @property
    def cost(self) -> Optional[float]:
        """Cost in euro, when known."""
        return _float(self.raw.get("cost"))

    # ---- texts and links
    @property
    def logs(self) -> Optional[str]:
        return self.raw.get("logs") if isinstance(self.raw.get("logs"), str) else None

    @property
    def output(self) -> Optional[str]:
        return self.raw.get("output") if isinstance(self.raw.get("output"), str) else None

    @property
    def vnc_url(self) -> Optional[str]:
        """Browser remote-desktop link, only while the run is RUNNING."""
        if self.status != Status.RUNNING:
            return None
        return _str(self.raw.get("vnc_url"))

    @property
    def ip_address(self) -> Optional[str]:
        return _str(self.raw.get("ip_address"))

    def get(self, key: str, default: Any = None) -> Any:
        return self.raw.get(key, default)


@dataclass
class StorageItem:
    """A file or folder of the cloudHPC storage, identified by its path."""

    name: str
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_api(cls, data: Any) -> "StorageItem":
        data = data if isinstance(data, dict) else {}
        return cls(name=str(data.get("name") or ""), raw=data)

    @property
    def path(self) -> str:
        """Storage path (``folder/sub/file``), the value the storage methods take."""
        return self.name.strip("/")

    @property
    def is_dir(self) -> bool:
        t = str(self.raw.get("type") or "").lower()
        if t in ("dir", "folder", "directory", "file"):
            return t != "file"
        return self.name.endswith("/")

    @property
    def basename(self) -> str:
        return self.raw.get("basename") or posixpath.basename(self.path)

    @property
    def dirname(self) -> str:
        d = self.raw.get("dirname")
        return d.strip("/") if isinstance(d, str) else posixpath.dirname(self.path)

    @property
    def size(self) -> Optional[int]:
        """Bytes for files, None for folders."""
        return _int(self.raw.get("size"))

    @property
    def created(self) -> Optional[str]:
        """ISO-8601 creation time (files only)."""
        return _str(self.raw.get("timeCreated"))

    def get(self, key: str, default: Any = None) -> Any:
        return self.raw.get(key, default)

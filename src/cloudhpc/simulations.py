"""Simulations: launch, status, list, stop, sync, wait, resume, remote desktops."""

import time
from typing import Any, Callable, Iterator, List, Optional

from . import errors
from ._http import Transport
from ._names import check_folder
from .models import DESKTOP_SCRIPTS, Simulation, Status

__all__ = ["Simulations", "check_folder"]  # check_folder kept for old imports


class Simulations:
    def __init__(self, transport: Transport, catalog: Optional[Callable[[], Any]] = None):
        self._t = transport
        self._catalog = catalog   # returns (cpus, rams, scripts); set by Client

    # ------------------------------------------------------------------ launch
    def launch(self, *, cpu: int, ram: str, script: str, folder: str,
               mesh: Optional[str] = None, regular: bool = False,
               validate: bool = False) -> int:
        """Start ``script`` on ``cpu`` vCPU of type ``ram`` on the storage folder
        ``folder`` (optional ``mesh`` folder). regular=True asks for a regular
        (non-preemptible) instance; default spot. validate=True checks cpu, ram
        and script against the catalogue first (3 extra calls).

        This costs money. It is never retried automatically on a server error,
        so a run is never started twice. Returns the simulation id."""
        folder = check_folder(folder)
        if validate:
            self.validate(cpu=cpu, ram=ram, script=script)
        body = {"cpu": int(cpu), "ram": str(ram), "script": str(script), "folder": folder}
        if mesh:
            body["mesh"] = check_folder(mesh)
        if regular:
            body["nopre"] = 1
        reply = self._t.request("POST", "/simulation/add", body)
        if isinstance(reply, dict):
            reply = reply.get("id")
        try:
            return int(reply)
        except (TypeError, ValueError):
            raise errors.CloudHPCError(f"simulation/add returned no id: {reply!r}",
                                       path="/simulation/add", payload=reply) from None

    def validate(self, *, cpu: int, ram: str, script: str) -> None:
        """ValueError if cpu, ram or script are not offered to this account."""
        if self._catalog is None:
            return
        cpus, rams, scripts = self._catalog()
        bad = []
        if int(cpu) not in cpus:
            bad.append(f"cpu {cpu} not in {cpus}")
        if ram not in rams:
            bad.append(f"ram '{ram}' not in {rams}")
        if script not in scripts:
            bad.append(f"script '{script}' not available")
        if bad:
            raise ValueError("; ".join(bad))

    # ------------------------------------------------------------------- query
    def get(self, sim_id: int, *, full: bool = False) -> Simulation:
        """One simulation. full=True also returns ``output`` and ``logs``
        (``/simulation/view``); the default short view is lighter."""
        kind = "view" if full else "view-short"
        reply = self._t.request("GET", f"/simulation/{kind}/{int(sim_id)}")
        return Simulation.from_api(reply, sim_id=int(sim_id))

    def iter(self, *, max_pages: int = 3) -> Iterator[Simulation]:
        """The account's simulations, newest first (paged, de-duplicated)."""
        seen = set()
        for page in range(1, max(1, max_pages) + 1):
            items = self._t.request("GET", f"/simulation/index-short/id/desc/{page}") or []
            new = [Simulation.from_api(it) for it in items if isinstance(it, dict)]
            new = [s for s in new if s.id not in seen]
            if not new:
                return
            seen.update(s.id for s in new)
            yield from new

    def list(self, *, status: Optional[Status] = None, active: bool = False,
             limit: Optional[int] = None, max_pages: int = 3) -> List[Simulation]:
        """Simulations, newest first; optionally one status, only active ones
        (pending, running, stopping) and at most ``limit``."""
        out = []
        for s in self.iter(max_pages=max_pages):
            if status is not None and s.status_code != int(status):
                continue
            if active and not s.is_active:
                continue
            out.append(s)
            if limit is not None and len(out) >= limit:
                break
        return out

    # ----------------------------------------------------------------- control
    def stop(self, sim_id: int, *, soft: bool = True, check: bool = True,
             verify: bool = False, verify_timeout: float = 60,
             verify_poll: float = 5) -> bool:
        """Soft stop (SIGTSTP: the solver stops cleanly, results saved) or hard
        stop (SIGINT: immediate). Remote desktops are stopped the same way.

        check=True verifies *before* that the run is active (one extra call);
        pass check=False when the status is already known (e.g. a GUI panel).
        verify=True verifies *after* that the platform took the signal: it polls
        the status every ``verify_poll`` s until it is no longer pending/running
        (stopping, stopped, completed or error), and raises CloudHPCError if that
        does not happen within ``verify_timeout`` s. Each poll is one API call."""
        if check:
            sim = self.get(sim_id)
            if not sim.is_active:
                raise errors.CloudHPCError(
                    f"Simulation {sim_id} is {sim.status_name}: nothing to stop")
        self._t.request("PUT", f"/simulation/stop/{int(sim_id)}",
                        {"signal": "SIGTSTP" if soft else "SIGINT"})
        if verify:
            self._verify_stopping(sim_id, verify_timeout, max(1.0, float(verify_poll)))
        return True

    def _verify_stopping(self, sim_id: int, timeout: float, poll: float) -> Simulation:
        # a bounded number of checks (not a clock): a stalled stop can never use
        # more than timeout/poll + 1 calls of the rate limit
        checks = max(1, int(timeout // poll) + 1)
        for i in range(checks):
            sim = self.get(sim_id)
            if sim.status not in (Status.PENDING, Status.RUNNING):
                return sim
            if i < checks - 1:
                self._t._sleep(poll)
        raise errors.CloudHPCError(
            f"Stop sent, but simulation {sim_id} is still {sim.status_name} after "
            f"{timeout:.0f} s: check it on the platform", payload=sim.raw)

    def sync(self, sim_id: int) -> bool:
        """Ask the running machine to upload its current files to the storage
        (partial results). It also applies the files waiting in ``_push/``.
        Asynchronous: the files appear after a few minutes."""
        self._t.request("PUT", f"/simulation/sync/{int(sim_id)}")
        return True

    def wait(self, sim_id: int, *, poll: float = 60, timeout: Optional[float] = None,
             on_update: Optional[Callable[[Simulation], None]] = None,
             full: bool = True) -> Simulation:
        """Poll until the run is completed, stopped or in error. With full=True
        (default) one last call returns it with ``output`` and ``logs``.

        Each poll is one API call: 60 s = 60 calls/hour, within the 100/hour of
        free accounts; poll is never below 15 s. COMPLETED means the machine
        finished, not that the solver succeeded: check output/logs."""
        poll = max(15.0, float(poll))
        t0 = time.monotonic()
        last = None
        while True:
            sim = self.get(sim_id)
            if on_update and sim.status_code != last:
                on_update(sim)
            last = sim.status_code
            if sim.is_finished:
                return self.get(sim_id, full=True) if full else sim
            if timeout is not None and time.monotonic() - t0 + poll > timeout:
                raise errors.WaitTimeout(
                    f"Simulation {sim_id} still {sim.status_name} after {timeout:.0f} s",
                    payload=sim.raw)
            self._t._sleep(poll)

    def resume(self, sim_id: int) -> int:
        """Resume a stopped run: a new launch with the same script, cpu, ram,
        folder, mesh and instance type. Tested on the platform for FDS and
        OpenFOAM only (FDS also needs the ``*.restart`` files in the folder).
        This costs money. Returns the new simulation id."""
        sim = self.get(sim_id)
        if sim.is_active:
            raise errors.CloudHPCError(f"Simulation {sim_id} is still {sim.status_name}")
        missing = [n for n in ("script", "cpu", "ram", "folder") if not getattr(sim, n)]
        if missing:
            raise errors.CloudHPCError(
                f"Simulation {sim_id}: the API did not return {', '.join(missing)}")
        return self.launch(cpu=sim.cpu, ram=sim.ram, script=sim.script,  # type: ignore[arg-type]
                           folder=sim.folder, mesh=sim.mesh, regular=sim.regular)  # type: ignore[arg-type]

    # ----------------------------------------------------------- remote desktop
    def start_desktop(self, *, cpu: int, ram: str, folder: str,
                      windows: bool = False) -> int:
        """Start a remote desktop for post-processing (spot instance) on the
        storage folder. Billed until stopped with ``stop()``: always stop it.
        Windows adds a licence cost. Returns the id; the link is
        ``get(id).vnc_url`` once it is RUNNING."""
        script = DESKTOP_SCRIPTS["windows" if windows else "linux"]
        return self.launch(cpu=cpu, ram=ram, script=script, folder=folder)

    def desktop_url(self, sim_id: int) -> Optional[str]:
        """Remote-desktop link of a running job, None if not running yet."""
        return self.get(sim_id).vnc_url

"""Upload a case folder, run it on cloudHPC, download the result archives.

    export CLOUDHPC_API_KEY=...      # or ~/.cfscloudhpc/apikey
    python submit_case.py ./my_fds_case FDS-6.10.1 16 highcpu
"""
import sys

from cloudhpc import Client, Status


def main(case_dir, script, cpu, ram):
    c = Client(app="submit_case-example")
    sid = c.submit(case_dir, cpu=int(cpu), ram=ram, script=script,
                   progress=lambda done, size: print(f"\rupload {done * 100 // size}%", end=""))
    print(f"\nlaunched {sid}: {c.simulation_page(sid)}")
    sim = c.simulations.wait(sid, on_update=lambda s: print("status:", s.status_name))
    if sim.status != Status.COMPLETED:
        sys.exit(f"run ended as {sim.status_name}")
    for item in c.storage.results(sim.folder):
        print("downloading", item.basename)
        c.storage.download(item, ".")


if __name__ == "__main__":
    main(*sys.argv[1:5])

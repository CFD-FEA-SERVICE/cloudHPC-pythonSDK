"""End-to-end tests against a real cloudHPC server (staging by default).

Skipped unless CLOUDHPC_STAGING_API_KEY is set. Three levels, each opt-in:

    CLOUDHPC_STAGING_API_KEY=...            read-only: key, options, listings
    CLOUDHPC_STAGING_WRITE=1                + upload / download / delete a small folder
    CLOUDHPC_STAGING_LAUNCH=1               + launch a 1-second FDS run (costs a little)

Optional: CLOUDHPC_STAGING_BASEURL (default testcloud.cfdfeaservice.it),
CLOUDHPC_STAGING_SCRIPT (default: first FDS script offered).

    python -m unittest tests.test_staging -v
"""

import os
import sys
import tarfile
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from cloudhpc import Client, Status  # noqa: E402

KEY = os.environ.get("CLOUDHPC_STAGING_API_KEY")
BASE = os.environ.get("CLOUDHPC_STAGING_BASEURL", "testcloud.cfdfeaservice.it")
WRITE = os.environ.get("CLOUDHPC_STAGING_WRITE") == "1"
LAUNCH = os.environ.get("CLOUDHPC_STAGING_LAUNCH") == "1"

TINY_FDS = """&HEAD CHID='sdktest', TITLE='cloudhpc-python SDK smoke test' /
&MESH IJK=10,10,10, XB=0.0,1.0,0.0,1.0,0.0,1.0 /
&TIME T_END=1.0 /
&SURF ID='FIRE', HRRPUA=500.0 /
&VENT XB=0.4,0.6,0.4,0.6,0.0,0.0, SURF_ID='FIRE' /
&VENT MB='ZMAX', SURF_ID='OPEN' /
&TAIL /
"""


@unittest.skipUnless(KEY, "CLOUDHPC_STAGING_API_KEY not set")
class Staging(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Client(KEY, base_url=BASE, app="sdk-staging-test", from_env=False)
        cls.folder = f"sdk-test-{int(time.time())}"

    def test_1_read_only(self):
        self.assertTrue(self.c.check_key())
        self.assertTrue(self.c.cpu_options())
        self.assertTrue(self.c.ram_options())
        self.assertTrue(self.c.scripts())
        self.c.storage.list()
        self.c.simulations.list(max_pages=1)
        print(f"\n  {self.c.calls} API calls on {self.c.base_url}")

    @unittest.skipUnless(WRITE, "CLOUDHPC_STAGING_WRITE=1 not set")
    def test_2_storage_round_trip(self):
        tmp = tempfile.mkdtemp()
        case = os.path.join(tmp, "case")
        os.makedirs(case)
        with open(os.path.join(case, "sdktest.fds"), "w") as f:
            f.write(TINY_FDS)
        folder = self.c.storage.upload_folder(case, self.folder)
        names = [i.basename for i in self.c.storage.list(folder)]
        self.assertIn("upload.tar.gz", names)
        path = self.c.storage.download(f"{folder}/upload.tar.gz", tmp)
        with tarfile.open(path) as t:
            self.assertIn("sdktest.fds", t.getnames())
        if not LAUNCH:
            self.c.storage.delete(folder)

    @unittest.skipUnless(WRITE and LAUNCH, "CLOUDHPC_STAGING_WRITE=1 and _LAUNCH=1 not set")
    def test_3_launch_wait_results(self):
        script = os.environ.get("CLOUDHPC_STAGING_SCRIPT") or next(
            s for s in self.c.scripts() if s.lower().startswith("fds"))
        sid = self.c.simulations.launch(cpu=2, ram="highcpu", script=script,
                                        folder=self.folder)
        sim = self.c.simulations.wait(sid, poll=30, timeout=3600,
                                      on_update=lambda s: print(f"\n  {sid}: {s.status_name}"))
        self.assertEqual(sim.status, Status.COMPLETED)
        results = self.c.storage.results(self.folder)
        self.assertTrue(results, "no result archive found")
        self.c.storage.download(results[0], tempfile.mkdtemp())
        self.c.storage.delete(self.folder)


if __name__ == "__main__":
    unittest.main(verbosity=2)

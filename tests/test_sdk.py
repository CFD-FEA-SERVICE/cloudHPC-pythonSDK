"""Functional tests against an in-process fake of the cloudHPC API.
Standard library only: ``python -m unittest discover -s tests``."""

import asyncio
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

import cloudhpc  # noqa: E402
from cloudhpc import (AuthError, BlockedError, Client, CloudHPCError,  # noqa: E402
                      HTTPResponse, NotFoundError, PartialDeleteError, RateLimitError,
                      ServerError, Status, TransferError, WaitTimeout)
from cloudhpc._archive import make_archive  # noqa: E402
from cloudhpc.aio import AsyncClient  # noqa: E402
from mock_server import GOOD_KEY, MockServer  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.srv = MockServer().__enter__()
        self.addCleanup(self.srv.__exit__)
        self.sleeps = []
        self.c = self.client()
        self.tmp = tempfile.mkdtemp()

    def client(self, key=GOOD_KEY, **kw):
        kw.setdefault("from_env", False)
        c = Client(key, base_url=self.srv.url, **kw)
        c._t._sleep = self.sleeps.append  # no real waiting in tests
        return c

    def make_case(self, name="case_A"):
        d = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(d, "system"))
        os.makedirs(os.path.join(d, "empty_dir"))
        os.makedirs(os.path.join(d, "__pycache__"))
        with open(os.path.join(d, "system", "controlDict"), "w") as f:
            f.write("application simpleFoam;\n")
        with open(os.path.join(d, "Allrun"), "w") as f:
            f.write("#!/bin/bash\n")
        with open(os.path.join(d, "__pycache__", "x.pyc"), "wb") as f:
            f.write(b"junk")
        return d

    def api_calls(self):
        return [(m, p) for m, p, _, _ in self.srv.state.log if p.startswith("/api/v2")]


# --------------------------------------------------------------------- config
class TestConfig(Base):
    def setUp(self):
        super().setUp()
        old = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(old)))
        for k in ("CLOUDHPC_API_KEY", "CLOUDHPC_API_URL", "CLOUDHPC_BASEURL"):
            os.environ.pop(k, None)
        os.environ["HOME"] = tempfile.mkdtemp()

    def test_key_sources(self):
        home = os.environ["HOME"]
        os.makedirs(os.path.join(home, ".cfscloudhpc"))
        with open(os.path.join(home, ".cfscloudhpc", "apikey"), "w") as f:
            f.write(GOOD_KEY + "\nsecond line ignored\n")
        self.assertTrue(Client(base_url=self.srv.url).check_key())       # from file
        os.environ["CLOUDHPC_API_KEY"] = "ENV-KEY"
        self.assertEqual(Client(base_url=self.srv.url)._t.api_key, "ENV-KEY")
        self.assertEqual(Client("ARG", base_url=self.srv.url)._t.api_key, "ARG")

    def test_server_mode_never_uses_server_key(self):
        os.environ["CLOUDHPC_API_KEY"] = GOOD_KEY      # the server's own key
        with self.assertRaises(AuthError):
            Client(None, base_url=self.srv.url, from_env=False).cpu_options()
        with self.assertRaises(AuthError):
            Client("", base_url=self.srv.url).cpu_options()  # explicit empty key
        self.assertEqual(self.srv.state.log, [])  # nothing sent

    def test_from_env_false_skips_only_the_key(self):
        env = {"CLOUDHPC_API_URL": self.srv.url + "/api/v2", "CLOUDHPC_API_KEY": GOOD_KEY}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(Client("K", from_env=False).base_url, self.srv.url)
            c = Client(None, from_env=False)
            self.assertEqual(c.base_url, self.srv.url)
            with self.assertRaises(AuthError):
                c.cpu_options()
            self.assertEqual(self.srv.state.log, [])           # no call made
            self.assertEqual(Client().base_url, self.srv.url)  # from_env=True: same URL
            self.assertEqual(Client()._t.api_key, GOOD_KEY)

    def test_base_url_forms(self):
        for raw in ("cloud.example.org", "https://cloud.example.org/",
                    "https://cloud.example.org/api/v2"):
            self.assertEqual(Client("k", base_url=raw).base_url, "https://cloud.example.org")
        os.environ["CLOUDHPC_BASEURL"] = "testcloud.cfdfeaservice.it"
        self.assertEqual(Client("k").base_url, "https://testcloud.cfdfeaservice.it")
        os.environ["CLOUDHPC_API_URL"] = "https://cloud.cfdfeaservice.it/api/v2"
        self.assertEqual(Client("k").base_url, cloudhpc.DEFAULT_BASE_URL)

    def test_user_agent_and_headers(self):
        c = self.client(app="cloudHPC-FreeCAD/1.2")
        c.cpu_options()
        _, _, headers, _ = self.srv.state.log[-1]
        self.assertEqual(headers["x-api-key"], GOOD_KEY)
        self.assertEqual(headers["accept"], "application/json")
        self.assertTrue(headers["user-agent"].startswith("cloudHPC-FreeCAD/1.2 cloudhpc-python/"))


# ------------------------------------------------------- catalogue and errors
class TestCatalogAndErrors(Base):
    def test_options(self):
        self.assertEqual(self.c.cpu_options()[-1], 48)
        self.assertIn("highcore", self.c.ram_options())
        self.assertIn("fds6.9.1", self.c.scripts())
        self.assertEqual(self.c.calls, 3)

    def test_check_key_uses_view_ram(self):
        self.c.check_key()
        self.assertEqual(self.api_calls(), [("GET", "/api/v2/simulation/view-ram")])

    def test_unauthorized_rewritten(self):
        with self.assertRaises(AuthError) as cm:
            self.client("WRONG").check_key()
        self.assertEqual(str(cm.exception),
                         "The API key is invalid or not enabled for this endpoint")
        self.assertIsInstance(cm.exception, cloudhpc.APIError)  # FreeCAD alias

    def test_errors_with_http_200(self):
        self.srv.state.faults.append((r"view-cpu", 200, {"errors": ["Something odd"]}, {}))
        with self.assertRaises(CloudHPCError) as cm:
            self.c.cpu_options()
        self.assertEqual(str(cm.exception), "Something odd")

    def test_reply_without_response(self):
        self.srv.state.faults.append((r"view-cpu", 200, {"data": 1}, {}))
        with self.assertRaisesRegex(CloudHPCError, "Unexpected reply format"):
            self.c.cpu_options()

    def test_rate_limit_retried_then_ok(self):
        f = self.srv.state.faults
        f.append((r"view-cpu", 429, {"errors": ["Too many requests"]}, {"Retry-After": "7"}))
        f.append((r"view-cpu", 429, {"errors": ["Too many requests"]}, {}))
        self.assertEqual(self.c.cpu_options()[0], 1)
        self.assertEqual(self.c.calls, 3)
        self.assertEqual(self.sleeps[0], 7.0)  # Retry-After honoured

    def test_rate_limit_exhausted(self):
        for _ in range(4):
            self.srv.state.faults.append((r"view-ram", 429, {"errors": ["slow down"]},
                                          {"Retry-After": "30"}))
        with self.assertRaises(RateLimitError) as cm:
            self.c.ram_options()
        self.assertEqual(cm.exception.retry_after, 30.0)
        self.assertEqual(len(self.sleeps), 3)

    def test_rate_limit_headers_and_local_block(self):
        st = self.srv.state
        st.hourly_limit, st.hourly_used = 100, 97
        self.c.cpu_options()
        rl = self.c.rate_limit
        self.assertEqual((rl.hourly_limit, rl.hourly_used, rl.hourly_remaining), (100, 98, 2))
        self.c.cpu_options()
        self.c.cpu_options()                  # used = 100 = limit
        sent = len(st.log)
        with self.assertRaisesRegex(RateLimitError, "call not sent"):
            self.c.scripts()
        self.assertEqual(len(st.log), sent)   # blocked locally
        rl.updated = time.time() - 3700       # next hour: no longer blocks
        st.hourly_used = 0
        self.assertTrue(self.c.scripts())

    def test_unlimited_never_blocks(self):
        st = self.srv.state
        st.hourly_limit, st.hourly_used = 0, 10_000
        self.c.cpu_options()
        self.c.cpu_options()
        self.assertIsNone(self.c.rate_limit.exhausted())

    def test_counter_and_hook(self):
        seen = []
        c = self.client(on_request=lambda m, e, s, t: seen.append((m, e, s)))
        sid = c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="A")
        c.simulations.get(sid)
        c.simulations.get(sid)
        self.assertEqual(c.calls_by_endpoint, {"POST /simulation/add": 1,
                                               "GET /simulation/view-short/{n}": 2})
        self.assertEqual(seen[-1], ("GET", "/simulation/view-short/{n}", 200))

    def test_server_error_retried_for_get(self):
        self.srv.state.faults.append((r"view-scripts", 503, b"<html>down</html>", {}))
        self.assertTrue(self.c.scripts())

    def test_server_error_not_retried_for_launch(self):
        self.srv.state.faults.append((r"simulation/add", 503, b"<html>down</html>", {}))
        with self.assertRaises(ServerError) as cm:
            self.c.simulations.launch(cpu=4, ram="highcpu", script="fds6.9.1", folder="X")
        self.assertIn("Nothing was started", str(cm.exception))
        self.assertEqual(len(self.srv.state.sims), 0)
        adds = [x for x in self.api_calls() if x[1].endswith("/simulation/add")]
        self.assertEqual(len(adds), 1)  # never sent twice

    def test_cloudflare_block(self):
        self.srv.state.faults.append(
            (r"view-cpu", 403, {"type": "https://developers.cloudflare.com/1010",
                                "title": "Error 1010: Access denied"}, {}))
        with self.assertRaises(BlockedError):
            self.c.cpu_options()

    def test_network_error(self):
        c = Client(GOOD_KEY, base_url="http://127.0.0.1:9", max_retries=1, from_env=False)
        c._t._sleep = self.sleeps.append
        with self.assertRaises(cloudhpc.NetworkError):
            c.cpu_options()
        self.assertEqual(len(self.sleeps), 1)

    def test_raw_request(self):
        self.assertEqual(self.c.request("GET", "simulation/view-cpu")[-1], 48)
        with self.assertRaises(NotFoundError):
            self.c.request("GET", "/does/not/exist")


# --------------------------------------------------------- injectable sender
class TestSender(unittest.TestCase):
    """No server at all: the HTTP layer is replaced, as the MCP tests do."""

    def test_fake_sender(self):
        sent = []

        def sender(method, url, headers, data, timeout):
            sent.append((method, url, headers.get("X-API-Key"), data))
            if url.endswith("/simulation/view-cpu"):
                return HTTPResponse(200, {"X-RateLimit-Hourly-Limit": "100",
                                          "X-RateLimit-Hourly-Used": "5"},
                                    json.dumps({"response": [2, 4]}).encode())
            if url.endswith("/simulation/add"):
                assert json.loads(data) == {"cpu": 4, "ram": "highcpu",
                                            "script": "fds6.9.1", "folder": "F"}
                return HTTPResponse(200, {}, b'{"response": 77}')
            if url == "https://signed.example/dl":
                return HTTPResponse(200, {"Content-Length": "3"}, io.BytesIO(b"abc"))
            return HTTPResponse(200, {}, b'{"errors": ["Unauthorized."]}')

        c = Client("K", base_url="https://x.example", sender=sender, from_env=False)
        self.assertEqual(c.cpu_options(), [2, 4])
        self.assertEqual(c.rate_limit.hourly_used, 5)
        self.assertEqual(c.simulations.launch(cpu=4, ram="highcpu", script="fds6.9.1",
                                              folder="F"), 77)
        with self.assertRaises(AuthError):
            c.scripts()
        dest = os.path.join(tempfile.mkdtemp(), "f")
        c._t.get_file("https://signed.example/dl", dest)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"abc")
        self.assertEqual(sent[0][:3], ("GET", "https://x.example/api/v2/simulation/view-cpu", "K"))
        self.assertIsNone(sent[-1][2])  # no API key to the storage


# -------------------------------------------------------------------- storage
class TestStorage(Base):
    def test_archive_layout(self):
        case = self.make_case()
        out = make_archive(case, os.path.join(self.tmp, "u.tar.gz"))
        with tarfile.open(out) as t:
            self.assertEqual(sorted(t.getnames()), ["Allrun", "empty_dir", "system/controlDict"])

    def test_archive_inside_case_not_included(self):
        case = self.make_case()
        out = make_archive(case, os.path.join(case, "upload.tar.gz"))
        with tarfile.open(out) as t:
            self.assertNotIn("upload.tar.gz", t.getnames())

    def test_upload_folder_and_download(self):
        case = self.make_case("case_B")
        seen = []
        folder = self.c.storage.upload_folder(case, progress=lambda d, s: seen.append((d, s)))
        self.assertEqual(folder, "case_B")
        self.assertTrue(seen and seen[-1][0] == seen[-1][1])
        self.assertEqual(self.srv.state.cache_refreshes, 1)
        put = [h for m, p, h, _ in self.srv.state.log if m == "PUT" and p.startswith("/signed/")]
        self.assertEqual(len(put), 1)
        self.assertNotIn("x-api-key", put[0])          # no key to the storage
        self.assertEqual(put[0]["content-type"], cloudhpc.OCTET)
        items = self.c.storage.list("case_B")
        self.assertEqual([(i.basename, i.is_dir, i.dirname) for i in items],
                         [("upload.tar.gz", False, "case_B")])
        self.assertTrue(items[0].created)
        path = self.c.storage.download("case_B/upload.tar.gz", self.tmp)
        with tarfile.open(path) as t:
            self.assertIn("system/controlDict", t.getnames())
        self.assertFalse(os.path.exists(path + ".part"))

    def test_upload_into_subfolder_and_bytes(self):
        remote = self.c.storage.upload_bytes("endTime 100;\n", "/RUN/",
                                             "_push/system/controlDict")
        self.assertEqual(remote, "RUN/_push/system/controlDict")
        self.assertEqual(self.c.storage.read_text(remote), "endTime 100;\n")
        self.assertEqual([(i.path, i.is_dir) for i in self.c.storage.list("RUN/_push")],
                         [("RUN/_push/system", True)])

    def test_read_text_limit(self):
        self.srv.state.add_file("RUN/big.log", b"x" * 2000)
        with self.assertRaises(TransferError):
            self.c.storage.read_text("RUN/big.log", max_bytes=1000)

    def test_folder_name_checks(self):
        with self.assertRaises(ValueError):
            self.c.storage.upload_file(__file__, "bad name")
        with self.assertRaises(ValueError):
            self.c.storage.upload_file(__file__, "  / ")
        # sub-folders inside filename follow the folder rule
        for bad in ("../x", "a/../../b", "x#y/file", "sub dir/file", "a/..", "a\\b", "a\x01b"):
            with self.assertRaises(ValueError, msg=bad):
                self.c.storage.upload_bytes("x", "RUN", bad)
        # the file name itself may contain spaces and brackets
        for ok in ("_push/system/controlDict", "geometry (v2).stl", "my case.fds",
                   "RESU/run1/control_file"):
            self.assertEqual(self.c.storage.upload_bytes("x", "RUN", ok), f"RUN/{ok}")

    def test_same_folder_rule_for_upload_and_launch(self):
        case = self.make_case("src_case")
        accepted = ["case_01", "proj/run-2", "a.b"]
        rejected = ["case 1", "case(1)", "a/../b", "x#y", ""]
        for name in accepted + rejected:
            # "" would mean "default folder" / "no mesh": pass blanks to test the rule
            results = []
            for action in (
                    lambda n=name: self.c.storage.upload_folder(case, n or " "),
                    lambda n=name: self.c.simulations.launch(cpu=2, ram="highcpu",
                                                             script="fds6.9.1", folder=n),
                    lambda n=name: self.c.simulations.launch(cpu=2, ram="highcpu",
                                                             script="fds6.9.1", folder="ok",
                                                             mesh=n or " / "),
                    lambda n=name: self.c.simulations.start_desktop(cpu=2, ram="highcpu",
                                                                    folder=n)):
                try:
                    action()
                    results.append(True)
                except ValueError:
                    results.append(False)
            self.assertEqual(results, [name in accepted] * 4, name)

    def test_existing_odd_names_stay_reachable(self):
        self.srv.state.add_file("odd name(1)/file.tar.gz", b"data")
        out = self.c.storage.download("odd name(1)/file.tar.gz", self.tmp)
        self.assertTrue(out.endswith("file.tar.gz"))
        self.assertEqual([i.basename for i in self.c.storage.list("odd name(1)")],
                         ["file.tar.gz"])
        self.assertTrue(self.c.storage.exists("odd name(1)/file.tar.gz"))
        self.assertEqual(self.c.storage.read_text("odd name(1)/file.tar.gz"), "data")
        self.assertEqual(self.c.storage.delete("odd name(1)"), ["odd name(1)"])

    def test_root_listing_paged_and_deduplicated(self):
        st = self.srv.state
        for n in ("E", "A", "C", "B", "D"):
            st.add_file(f"{n}/upload.tar.gz", b"x")
        self.assertEqual([i.name for i in self.c.storage.list()], ["A", "B", "C", "D", "E"])
        st.items.clear()
        st.add_file("ONLY/f", b"x")   # API returns page 1 again: must stop, not loop
        self.assertEqual(len(self.c.storage.list()), 1)
        self.assertLess(len(self.api_calls()), 10)

    def test_nested_folder_walk(self):
        st = self.srv.state
        st.add_file("projects/fire_01/in.fds", b"&HEAD /")
        st.add_file("projects/fire_02/in.fds", b"&HEAD /")
        st.add_file("fire_01/other", b"x")   # same basename elsewhere: ignored
        items = self.c.storage.list("projects/fire_01")
        self.assertEqual([i.path for i in items], ["projects/fire_01/in.fds"])
        with self.assertRaisesRegex(NotFoundError, "Folder 'projects/nope' not found"):
            self.c.storage.list("projects/nope")

    def test_folder_resolved_with_view_by_path(self):
        st = self.srv.state
        for n in range(6):                       # a root with several pages
            st.add_file(f"other{n}/x", b"")
        st.add_file("blog-freecad-addon/cfd-duct-mesh/FDS.tar.gz", b"r")
        st.log.clear()
        res = self.c.storage.results("blog-freecad-addon/cfd-duct-mesh")
        self.assertEqual([r.basename for r in res], ["FDS.tar.gz"])
        calls = self.api_calls()
        self.assertEqual(calls[0], ("POST", "/api/v2/storage/view-by-path"))
        self.assertFalse(any(p.startswith("/api/v2/storage/index/name/asc/")
                             and "parent_id" not in p for _, p in calls))   # no root walk
        # view-by-path + the folder pages (1 full + the end-of-listing page)
        self.assertEqual(len(calls), 1 + 2)

    def test_folder_lookup_falls_back_on_generic_error(self):
        st = self.srv.state
        st.add_file("other/x", b"")
        st.add_file("SIM/out/FDS.tar.gz", b"r")
        st.faults.append((r"view-by-path", 200, {"errors": [
            "A technical problem has occurred, try again later."]}, {}))
        st.log.clear()
        self.assertEqual([i.basename for i in self.c.storage.list("SIM/out")], ["FDS.tar.gz"])
        root = [p for _, p in self.api_calls()
                if re.fullmatch(r"/api/v2/storage/index/name/asc/\d+", p)]
        self.assertTrue(root)                    # the walk from the root ran

    def test_folder_lookup_auth_error_does_not_walk(self):
        self.srv.state.add_file("SIM/out/FDS.tar.gz", b"r")
        self.srv.state.log.clear()
        with self.assertRaises(AuthError):
            self.client("WRONG").storage.list("SIM/out")
        self.assertFalse([p for _, p in self.api_calls() if "/storage/index/" in p])

    def test_file_path_is_not_a_folder(self):
        self.srv.state.add_file("RUN/FDS.tar.gz", b"r")
        with self.assertRaisesRegex(NotFoundError, "Folder 'RUN/FDS.tar.gz' not found"):
            self.c.storage.list("RUN/FDS.tar.gz")

    def test_stale_index_refresh_and_retry(self):
        st = self.srv.state
        st.cache_on_upload = True              # new items invisible until delete-cache
        st.add_file("NEW/FDS.tar.gz", b"r")    # view-by-path misses too: walk + refresh
        self.assertEqual([i.basename for i in self.c.storage.list("NEW")], ["FDS.tar.gz"])
        self.assertEqual(st.cache_refreshes, 1)
        calls = [p for _, p in self.api_calls()]
        self.assertEqual(calls[0], "/api/v2/storage/view-by-path")

    def test_no_storage_ids_in_public_api(self):
        self.srv.state.add_file("R/a", b"1")
        item = self.c.storage.list("R")[0]
        self.assertFalse(hasattr(item, "id"))
        for name in ("file_id", "folder_id"):
            self.assertFalse(hasattr(self.c.storage, name))
        with self.assertRaises(TypeError):
            self.c.storage.download(123, self.tmp)

    def test_results_filter(self):
        st = self.srv.state
        st.add_file("RUN/upload.tar.gz", b"u" * 10)
        st.add_file("RUN/FDS.tar.gz", b"r" * 500)
        st.add_file("RUN/logs.tar.gz", b"l" * 50)
        st.add_file("RUN/beam.rmed", b"m" * 80)
        st.add_file("RUN/CloudHPC-massive-files-1.tar.gz", b"m" * 900)
        st.add_file("RUN/case.fds", b"f" * 5)
        st.add_file("RUN/sub.tar.gz/x", b"")   # a folder with an archive-like name
        res = self.c.storage.results("RUN")
        self.assertEqual([r.basename for r in res], ["FDS.tar.gz", "beam.rmed", "logs.tar.gz"])
        self.assertEqual(res[0].size, 500)
        out = self.c.storage.download(res[0], self.tmp)   # StorageItem -> its path
        self.assertTrue(out.endswith("FDS.tar.gz"))

    def test_download_url_waits_for_link(self):
        st = self.srv.state
        st.add_file("R/FDS.tar.gz", b"data")
        st.media_link_delay = 2
        self.assertIn("/dl/", self.c.storage.download_url("R/FDS.tar.gz"))
        self.assertEqual(self.sleeps, [2, 2])

    def test_download_passes_wait(self):
        st = self.srv.state
        st.add_file("R/FDS.tar.gz", b"data")
        st.media_link_delay = 3                 # link ready only at the 4th view-url
        with self.assertRaisesRegex(CloudHPCError, "not ready"):
            self.c.storage.download("R/FDS.tar.gz", self.tmp, wait=4)   # 2 retries
        st.media_link_delay = 3
        self.sleeps.clear()
        out = self.c.storage.download("R/FDS.tar.gz", self.tmp, wait=60)
        self.assertTrue(out.endswith("FDS.tar.gz"))
        self.assertEqual(self.sleeps, [2, 2, 2])

    def test_download_missing(self):
        with self.assertRaisesRegex(NotFoundError, "deleted after 60 days"):
            self.c.storage.download("R/nothing.csv", self.tmp)
        self.assertFalse(self.c.storage.exists("R/nothing.csv"))

    def test_upload_put_failure(self):
        src = os.path.join(self.tmp, "f.txt")
        with open(src, "w") as f:
            f.write("x")
        self.srv.state.faults.append((r"^/signed/", 400, b"bad", {}))
        with self.assertRaises(TransferError):
            self.c.storage.upload_file(src, "F")

    def test_delete_one_id_per_request(self):
        st = self.srv.state
        st.add_file("DEL/a", b"1")
        st.add_file("DEL/sub/b", b"2")
        st.add_file("OLD/x", b"2")
        st.add_file("KEEP/c", b"3")
        self.assertEqual(self.c.storage.delete(["/DEL/", "OLD/x"]), ["DEL", "OLD/x"])
        self.assertEqual(sorted(i["name"] for i in st.items.values()),
                         ["KEEP", "KEEP/c", "OLD"])
        bulk = [json.loads(b) for m, p, _, b in st.log if p.endswith("/delete-bulk")]
        self.assertEqual(bulk, [{"bulk_ids": [bulk[0]["bulk_ids"][0]]},
                                {"bulk_ids": [bulk[1]["bulk_ids"][0]]}])
        self.assertTrue(st.cache_refreshes >= 1)

    def test_delete_partial(self):
        st = self.srv.state
        st.add_file("P1/a", b"1")
        bad = st.add_file("P2/b", b"2")
        st.add_file("P3/c", b"3")
        st.fail_delete_ids.add(bad["id"])
        refreshes = st.cache_refreshes
        with self.assertRaises(PartialDeleteError) as cm:
            self.c.storage.delete(["P1/a", "P2/b", "P3/c"])
        e = cm.exception
        self.assertEqual(e.deleted, ["P1/a", "P3/c"])
        self.assertEqual(list(e.failed), ["P2/b"])
        self.assertIn("technical problem", e.failed["P2/b"])
        self.assertIn("1 of 3 item(s) not deleted: P2/b", str(e))
        self.assertIsInstance(e, CloudHPCError)
        bulk = [b for m, p, _, b in st.log if p.endswith("/delete-bulk")]
        self.assertEqual(len(bulk), 3)
        self.assertEqual(st.cache_refreshes, refreshes + 1)
        self.assertIn("P2/b", [i["name"] for i in st.items.values()])

    def test_delete_wrong_key_stops(self):
        st = self.srv.state
        st.add_file("Q/a", b"1")
        st.add_file("Q/b", b"2")
        st.faults.append((r"delete-bulk", 200, {"errors": ["Unauthorized."]}, {}))
        with self.assertRaises(AuthError):
            self.c.storage.delete(["Q/a", "Q/b"])
        self.assertEqual(len([p for m, p, _, b in st.log if p.endswith("/delete-bulk")]), 1)

    def test_delete_missing_deletes_nothing(self):
        st = self.srv.state
        st.add_file("A/x", b"1")
        with self.assertRaises(NotFoundError):
            self.c.storage.delete(["A/x", "A/missing"])
        self.assertIn("A/x", [i["name"] for i in st.items.values()])


# ---------------------------------------------------------------- simulations
class TestSimulations(Base):
    def test_submit_wait_full_view(self):
        case = self.make_case("fire_case")
        sid = self.c.submit(case, cpu=16, ram="highcpu", script="fds6.9.1")
        rec = self.srv.state.sims[sid]
        self.assertEqual((rec["cpu"], rec["ram"], rec["folder"], rec["nopre"]),
                         (16, "highcpu", "fire_case", 0))
        updates = []
        sim = self.c.simulations.wait(sid, poll=1, on_update=lambda s: updates.append(s.status))
        self.assertEqual(sim.status, Status.COMPLETED)
        self.assertEqual(updates, [Status.RUNNING, Status.COMPLETED])
        self.assertTrue(all(s == 15.0 for s in self.sleeps))  # poll floor
        self.assertEqual(sim.output, "FDS completed successfully")   # full view at the end
        self.assertEqual((sim.cpu_hours, sim.cost, sim.script, sim.cpu), (1.5, 0.18,
                                                                         "fds6.9.1", 16))
        self.assertTrue(sim.submitted and sim.ended)
        self.assertIsNone(sim.vnc_url)          # only while running
        self.assertEqual(self.api_calls()[-1][1], f"/api/v2/simulation/view/{sid}")

    def test_launch_options_and_validation(self):
        sid = self.c.simulations.launch(cpu=8, ram="highcore", script="openFoam-v2406",
                                        folder="/CASE/", mesh="MESH", regular=True)
        rec = self.srv.state.sims[sid]
        self.assertEqual((rec["nopre"], rec["folder"], rec["mesh"]), (1, "CASE", "MESH"))
        with self.assertRaisesRegex(ValueError, "cpu 3"):
            self.c.simulations.launch(cpu=3, ram="highcpu", script="fds6.9.1", folder="A",
                                      validate=True)
        with self.assertRaisesRegex(ValueError, "rejects"):
            self.c.simulations.launch(cpu=2, ram="highcpu", script="x", folder="a#b")
        self.srv.state.faults.append(
            (r"simulation/add", 200, {"errors": ["Not enough credit"]}, {}))
        with self.assertRaisesRegex(CloudHPCError, "Not enough credit"):
            self.c.simulations.launch(cpu=2, ram="highcpu", script="x", folder="A")

    def test_stop_soft_hard_and_check(self):
        a = self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="A")
        b = self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="B")
        self.assertTrue(self.c.simulations.stop(a))
        self.c.simulations.stop(b, soft=False)
        self.assertEqual(self.srv.state.sims[a]["_signal"], "SIGTSTP")
        self.assertEqual(self.srv.state.sims[b]["_signal"], "SIGINT")
        self.srv.state.sims[a]["status"] = 50
        with self.assertRaisesRegex(CloudHPCError, "nothing to stop"):
            self.c.simulations.stop(a)

    def test_stop_verify(self):
        a = self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="V")
        self.srv.state.log.clear()
        self.assertTrue(self.c.simulations.stop(a, check=False, verify=True))
        calls = self.api_calls()
        self.assertEqual(calls[0], ("PUT", f"/api/v2/simulation/stop/{a}"))
        self.assertEqual(calls[1], ("GET", f"/api/v2/simulation/view-short/{a}"))
        self.assertEqual(len(calls), 2)          # stop + one status check
        b = self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="W")
        self.srv.state.sims[b]["_ignore_stop"] = True
        with self.assertRaisesRegex(CloudHPCError, "Stop sent, but"):
            self.c.simulations.stop(b, soft=False, check=False, verify=True,
                                    verify_timeout=20, verify_poll=5)
        self.assertEqual(self.srv.state.sims[b]["_signal"], "SIGINT")
        polls = [p for _, p in self.api_calls() if p.endswith(f"/view-short/{b}")]
        self.assertEqual(len(polls), 5)          # 20 s / 5 s + 1 checks, then error

    def test_sync(self):
        sid = self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="S")
        self.assertTrue(self.c.simulations.sync(sid))
        self.assertEqual(self.srv.state.sims[sid]["_synced"], 1)

    def test_list_newest_first_and_filters(self):
        ids = [self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1",
                                         folder=f"F{i}") for i in range(5)]
        self.c.simulations.get(ids[0])  # -> running
        self.assertEqual([s.id for s in self.c.simulations.list()], ids[::-1])
        self.assertEqual([s.id for s in self.c.simulations.list(status=Status.RUNNING)],
                         [ids[0]])
        self.assertEqual(len(self.c.simulations.list(active=True, limit=2)), 2)
        self.assertEqual(len(self.c.simulations.list(max_pages=1)), 2)

    def test_wait_timeout_and_unknown_id(self):
        sid = self.c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="T")
        with self.assertRaises(WaitTimeout):
            self.c.simulations.wait(sid, poll=15, timeout=10)
        with self.assertRaisesRegex(CloudHPCError, "technical problem"):
            self.c.simulations.get(999999)  # what the API answers for unknown ids

    def test_resume_copies_settings(self):
        sid = self.c.simulations.launch(cpu=4, ram="hypercore", script="openFoam-v2406",
                                        folder="RES", mesh="M", regular=True)
        self.srv.state.sims[sid]["status"] = 50
        new = self.c.simulations.resume(sid)
        rec = self.srv.state.sims[new]
        self.assertEqual((rec["cpu"], rec["ram"], rec["script"], rec["folder"], rec["mesh"],
                          rec["nopre"]), (4, "hypercore", "openFoam-v2406", "RES", "M", 1))
        self.srv.state.sims[new]["status"] = 30
        with self.assertRaisesRegex(CloudHPCError, "still Running"):
            self.c.simulations.resume(new)

    def test_desktop(self):
        did = self.c.simulations.start_desktop(cpu=8, ram="highmem", folder="POST",
                                               windows=True)
        rec = self.srv.state.sims[did]
        self.assertEqual((rec["script"], rec["nopre"]), ("windows-static", 0))
        self.assertEqual(self.c.simulations.desktop_url(did), "https://vnc.example/x")

    def test_status_parsing(self):
        s = cloudhpc.Simulation.from_api({"id": "7", "status": "99", "folder": "F",
                                          "cost": "", "nopre": "1"})
        self.assertEqual((s.id, s.status, s.status_name), (7, None, "Unknown (99)"))
        self.assertFalse(s.is_active or s.is_finished)
        self.assertIsNone(s.cost)
        self.assertTrue(s.regular)


# ---------------------------------------------------------------------- async
class TestAsync(Base):
    def test_async_client(self):
        async def main():
            c = AsyncClient(GOOD_KEY, base_url=self.srv.url, from_env=False)
            c.sync._t._sleep = self.sleeps.append
            cpus, sid = await asyncio.gather(
                c.cpu_options(),
                c.simulations.launch(cpu=2, ram="highcpu", script="fds6.9.1", folder="Z"))
            sim = await c.simulations.get(sid)
            await c.storage.upload_bytes("x", "Z", "a.txt")
            names = [i.basename for i in await c.storage.list("Z")]
            return cpus, sim, names, c.calls
        cpus, sim, names, calls = asyncio.run(main())
        self.assertEqual(cpus[0], 1)
        self.assertEqual(sim.folder, "Z")
        self.assertEqual(names, ["a.txt"])
        self.assertGreaterEqual(calls, 5)


if __name__ == "__main__":
    unittest.main()

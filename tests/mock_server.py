"""In-process fake of the cloudHPC API v2 + signed-URL storage, for the tests.

Shapes follow the MCP reference ("cloudHPC API v2: the calls made by the MCP
server"): ``{"response": ...}`` / ``{"errors": [...]}``, x-ratelimit headers,
simulation and storage objects, delete-bulk failing with more than one id,
a server-side storage index cache. Faults can be injected per path.
"""

import datetime
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GOOD_KEY = "GOOD-KEY"


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.next_id = 100
        self.items = {}            # id -> {"id","name","parent","is_dir","data","created"}
        self.uncached = set()      # ids hidden from the index until delete-cache
        self.cache_on_upload = False
        self.sims = {}             # id -> simulation dict
        self.pending_uploads = {}  # token -> (path, content type)
        self.faults = []           # (regex, status, body, headers), consumed in order
        self.log = []              # (method, path, headers lower-case, body bytes)
        self.cache_refreshes = 0
        self.repeat_pages = True   # emulate API returning page 1 for every page
        self.media_link_delay = 0  # view-url replies without mediaLink first
        self.hourly_limit = 500
        self.hourly_used = 0
        self.page_size = 2
        self.fail_delete_ids = set()  # delete-bulk answers HTTP 500 for these ids

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def ensure_dir(self, path):
        parent = None
        parts = [p for p in path.split("/") if p]
        for i in range(len(parts)):
            name = "/".join(parts[:i + 1])
            found = next((it for it in self.items.values()
                          if it["is_dir"] and it["name"] == name), None)
            if not found:
                found = {"id": self.new_id(), "name": name, "parent": parent,
                         "is_dir": True, "data": b"", "created": None}
                self.items[found["id"]] = found
                if self.cache_on_upload:
                    self.uncached.add(found["id"])
            parent = found["id"]
        return parent

    def add_file(self, path, data):
        folder, _, _ = path.rpartition("/")
        parent = self.ensure_dir(folder) if folder else None
        for it in list(self.items.values()):
            if it["name"] == path:
                del self.items[it["id"]]
        it = {"id": self.new_id(), "name": path, "parent": parent, "is_dir": False,
              "data": data, "created": _now().isoformat()}
        self.items[it["id"]] = it
        if self.cache_on_upload:
            self.uncached.add(it["id"])
        return it

    def public(self, it):
        return {"id": it["id"], "name": it["name"],
                "basename": it["name"].rsplit("/", 1)[-1],
                "dirname": it["name"].rpartition("/")[0],
                "type": "dir" if it["is_dir"] else "file",
                "size": "" if it["is_dir"] else len(it["data"]),
                **({"timeCreated": it["created"]} if it["created"] else {})}

    def new_sim(self, body):
        sid = self.new_id()
        self.sims[sid] = {
            "id": sid, "user_id": 4, "cpu": int(body["cpu"]), "ram": body["ram"],
            "nopre": int(body.get("nopre", 0)), "folder": body["folder"],
            "mesh": body.get("mesh", ""), "script": body["script"], "clean": 0,
            "idate": _now().strftime("%Y-%m-%d %H:%M:%S"), "edate": "", "cpu_hrs": "",
            "cost": "", "status": 20, "logs": "", "images": [],
            "vnc_url": "https://vnc.example/x", "output": "", "_polls": 0, "_final": 10}
        return sid


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    state: State = None  # set by MockServer
    port = 0

    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, raw=None, headers=None, ctype="application/json"):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _api(self, code, obj):
        st = self.state
        self._send(code, obj, headers={"x-ratelimit-hourly-limit": str(st.hourly_limit),
                                       "x-ratelimit-hourly-used": str(st.hourly_used)})

    def _ok(self, response):
        self._api(200, {"response": response})

    def _err(self, code, msg):
        self._api(code, {"errors": [msg]})

    def _fault(self):
        st = self.state
        with st.lock:
            for i, (rx, code, body, headers) in enumerate(st.faults):
                if re.search(rx, self.path):
                    del st.faults[i]
                    return code, body, headers
        return None

    def _handle(self, method):
        st = self.state
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        st.log.append((method, self.path, {k.lower(): v for k, v in self.headers.items()},
                       body))
        fault = self._fault()
        if fault:
            code, fbody, headers = fault
            if isinstance(fbody, bytes):
                return self._send(code, raw=fbody, headers=headers, ctype="text/html")
            return self._send(code, fbody, headers=headers)

        p = self.path
        # ---- signed storage URLs (no API key) ----
        if p.startswith("/signed/") and method == "PUT":
            entry = st.pending_uploads.pop(p[len("/signed/"):], None)
            if entry is None or self.headers.get("Content-Type") != entry[1]:
                return self._send(403, raw=b"SignatureDoesNotMatch", ctype="text/plain")
            st.add_file(entry[0], body)
            return self._send(200, raw=b"", ctype="text/plain")
        if p.startswith("/dl/") and method == "GET":
            it = st.items.get(int(p[4:]))
            if not it:
                return self._send(404, raw=b"no", ctype="text/plain")
            return self._send(200, raw=it["data"], ctype="application/octet-stream")

        if not p.startswith("/api/v2/"):
            return self._err(404, "not found " + p)
        st.hourly_used += 1
        if self.headers.get("X-API-Key") != GOOD_KEY:
            return self._err(403, "Unauthorized.")
        p = p[len("/api/v2"):]
        data = json.loads(body) if body else None

        # ---- catalogue
        if method == "GET" and p == "/simulation/view-cpu":
            return self._ok([1, 2, 4, 8, 16, 32, 48])
        if method == "GET" and p == "/simulation/view-ram":
            return self._ok(["highcpu", "standard", "highmem", "highcore", "hypercore"])
        if method == "GET" and p == "/simulation/view-scripts":
            return self._ok(["fds6.9.1", "openFoam-v2406", "ubuntu-static", "windows-static"])

        # ---- storage
        if method == "POST" and p == "/storage/upload-url":
            token = f"t{st.new_id()}"
            st.pending_uploads[token] = (f"{data['dirname']}/{data['filename']}",
                                         data["contentType"])
            return self._ok({"url": f"http://127.0.0.1:{self.port}/signed/{token}"})
        if method == "DELETE" and p == "/user/delete-cache":
            st.cache_refreshes += 1
            st.uncached.clear()
            return self._ok(True)
        if method == "POST" and p == "/storage/view-by-path":
            path = data["path"]
            it = next((i for i in st.items.values()
                       if i["name"] == path and i["id"] not in st.uncached), None)
            if not it:
                return self._err(200, f"{path} not found")
            return self._ok(st.public(it))
        m = re.fullmatch(r"/storage/index/name/asc/(?:parent_id/(\d+)/)?(\d+)", p)
        if method == "GET" and m:
            parent = int(m.group(1)) if m.group(1) else None
            items = [i for i in st.items.values()
                     if i["parent"] == parent and i["id"] not in st.uncached]
            return self._page(items, int(m.group(2)), key=lambda i: i["name"])
        m = re.fullmatch(r"/storage/view-url/(\d+)", p)
        if method == "GET" and m:
            if st.media_link_delay > 0:
                st.media_link_delay -= 1
                return self._ok({"mediaLink": ""})
            return self._ok({"mediaLink": f"http://127.0.0.1:{self.port}/dl/{m.group(1)}"})
        if method == "DELETE" and p == "/storage/delete-bulk":
            ids = data.get("bulk_ids") or []
            if len(ids) > 1:
                return self._send(522, raw=b"<html>timeout</html>", ctype="text/html")
            if any(int(fid) in st.fail_delete_ids for fid in ids):
                return self._err(500, "A technical problem has occurred, try again later.")
            for fid in ids:
                todo = [int(fid)]
                while todo:
                    cur = todo.pop()
                    todo += [i["id"] for i in st.items.values() if i["parent"] == cur]
                    st.items.pop(cur, None)
            return self._ok(True)

        # ---- simulations
        if method == "POST" and p == "/simulation/add":
            for k in ("cpu", "ram", "script", "folder"):
                if k not in data:
                    return self._err(400, f"Missing {k}")
            return self._ok(st.new_sim(data))
        m = re.fullmatch(r"/simulation/(view-short|view)/(\d+)", p)
        if method == "GET" and m:
            s = st.sims.get(int(m.group(2)))
            if not s:
                return self._err(200, "A technical problem has occurred, try again later.")
            if m.group(1) == "view-short" and not s.get("_ignore_stop"):
                # advance: 20 -> 30 -> ... -> final
                s["_polls"] += 1
                if s["status"] == 20:
                    s["status"] = 30
                elif s["status"] == 30 and s["_polls"] >= 3:
                    s["status"] = s["_final"]
                    s["edate"] = _now().strftime("%Y-%m-%d %H:%M:%S")
                    s["cpu_hrs"], s["cost"] = "1.5", "0.18"
                    s["output"], s["logs"] = "FDS completed successfully", "log text"
            out = {k: v for k, v in s.items() if not k.startswith("_")}
            if m.group(1) == "view-short":
                out.pop("output")
                out["logs"] = ""
            return self._ok(out)
        m = re.fullmatch(r"/simulation/index-short/id/desc/(\d+)", p)
        if method == "GET" and m:
            sims = [{k: v for k, v in s.items() if not k.startswith("_") and k != "output"}
                    for s in st.sims.values()]
            return self._page(sims, int(m.group(1)), key=lambda s: -s["id"], public=False)
        m = re.fullmatch(r"/simulation/(stop|sync)/(\d+)", p)
        if method == "PUT" and m:
            s = st.sims.get(int(m.group(2)))
            if not s:
                return self._err(200, "A technical problem has occurred, try again later.")
            if m.group(1) == "sync":
                s["_synced"] = s.get("_synced", 0) + 1
                return self._ok(True)
            if data.get("signal") not in ("SIGINT", "SIGTSTP"):
                return self._err(400, "bad signal")
            s["_signal"] = data["signal"]
            if not s.get("_ignore_stop"):
                s["status"], s["_final"] = 40, 50
            return self._ok(True)
        return self._err(404, f"no route {method} {p}")

    def _page(self, items, page, key, public=True):
        size = self.state.page_size
        items = sorted(items, key=key)
        if self.state.repeat_pages and page > 1 and len(items) <= size:
            chunk = items[:size]  # buggy API: same first page again
        else:
            chunk = items[(page - 1) * size: page * size]
        return self._ok([self.state.public(i) for i in chunk] if public else chunk)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")


class MockServer:
    def __init__(self):
        self.state = State()
        handler = type("H", (Handler,), {"state": self.state})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        handler.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{handler.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       kwargs={"poll_interval": 0.05}, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

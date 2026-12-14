"""Hologram Mode, Python side: the /holo/ file route, user models, the command queue, the three tools and their
registry wiring. No network, no camera, no real browser: the real handler runs on an ephemeral port."""
import http.client
import json
import os
import re
import socket
import struct
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import config
from tools import hologram_tools, registry
from ui import server

BUILTIN = ["sphere", "cube", "earth", "skeleton", "robot"]


class Serving(unittest.TestCase):
    """A server whose holo folder and workspace are temp folders: tmp/holo, tmp/work/models, tmp/outside."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.holo, self.work, self.outside = self.tmp / "holo", self.tmp / "work", self.tmp / "outside"
        self.models = self.work / "models"
        for folder in (self.holo / "vendor" / "mp", self.models, self.outside):
            folder.mkdir(parents=True)
        for patcher in (patch.object(server, "HOLO_ROOT", self.holo), patch.object(config, "WORKSPACE", self.work)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = server.State()
        self.start()

    def start(self, pin=None, remote=False):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = self.httpd.server_port
        with patch.object(server, "PORT", self.port):
            self.httpd.RequestHandlerClass = server.make_handler(MagicMock(), self.state, lambda: "", MagicMock(), pin)
        threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        if remote:  # pretend the request comes from another device on the network
            patcher = patch.object(server, "_is_local", return_value=False)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get(self, path, method="GET", headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, headers={"Host": host or f"127.0.0.1:{self.port}", **(headers or {})})
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res.status, body, res

    def api(self, path, **kw):
        return self.get(path, headers={"X-Jarvis-Token": server.TOKEN, **kw.pop("headers", {})}, **kw)

    def make(self, path: Path, data=b"x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class StaticRoute(Serving):
    def test_serves_each_allowed_type_with_its_mime_type(self):
        wanted = {
            "holo.js": "text/javascript", "scene.mjs": "text/javascript", "holo.css": "text/css", "data.json": "application/json",
            "vendor/mp/hand.task": "application/octet-stream", "vendor/mp/vision.wasm": "application/wasm",
            "vendor/robot.glb": "model/gltf-binary",
        }
        for name, kind in wanted.items():
            self.make(self.holo / name, name.encode())
            code, body, res = self.get(f"/holo/{name}")
            self.assertEqual((code, body, res.getheader("Content-Type")), (200, name.encode(), kind), name)
            self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(res.getheader("Content-Length"), str(len(name)))

    def test_needs_no_token_but_a_query_string_is_ignored(self):
        self.make(self.holo / "holo.js", b"one")
        self.assertEqual(self.get("/holo/holo.js?v=3")[:2], (200, b"one"))

    def test_our_modules_revalidate_and_vendor_is_cached_for_long(self):
        self.make(self.holo / "holo.js")
        self.make(self.holo / "vendor" / "three.js")
        self.assertEqual(self.get("/holo/holo.js")[2].getheader("Cache-Control"), "no-cache")
        self.assertEqual(self.get("/holo/vendor/three.js")[2].getheader("Cache-Control"), "public, max-age=31536000, immutable")

    def test_etag_gives_304_and_changes_with_the_file(self):
        path = self.make(self.holo / "holo.js", b"one")
        etag = self.get("/holo/holo.js")[2].getheader("ETag")
        code, body, res = self.get("/holo/holo.js", headers={"If-None-Match": etag})
        self.assertEqual((code, body), (304, b""))
        self.assertEqual(res.getheader("ETag"), etag)
        path.write_bytes(b"two!")
        self.assertEqual(self.get("/holo/holo.js", headers={"If-None-Match": etag})[:2], (200, b"two!"))
        etag = self.get("/holo/holo.js")[2].getheader("ETag")
        self.assertEqual(self.get("/holo/holo.js", headers={"If-None-Match": '"nope", ' + etag})[0], 304)  # one of several

    def test_head_sends_headers_only(self):
        self.make(self.holo / "holo.js", b"hello")
        code, body, res = self.get("/holo/holo.js", method="HEAD")
        self.assertEqual((code, body, res.getheader("Content-Length"), res.getheader("Content-Type")), (200, b"", "5", "text/javascript"))
        self.assertEqual(self.get("/holo/..%2foutside%2fsecret.js", method="HEAD")[:2], (404, b""))
        self.assertEqual(self.get("/", method="HEAD")[0], 404)

    def test_big_files_are_streamed_whole(self):
        data = os.urandom(3_000_017)  # not a multiple of the chunk size
        self.make(self.holo / "vendor" / "mp" / "big.wasm", data)
        with patch.object(server, "CHUNK", 4096):
            code, body, res = self.get("/holo/vendor/mp/big.wasm")
        self.assertEqual(code, 200)
        self.assertEqual(res.getheader("Content-Length"), str(len(data)))
        self.assertEqual(body, data)

    def test_a_closed_connection_mid_download_raises_nothing(self):
        self.make(self.holo / "vendor" / "big.wasm", os.urandom(8_000_000))
        handler, finished, errored = self.httpd.RequestHandlerClass, threading.Event(), threading.Event()
        real_finish = handler.finish
        self.httpd.handle_error = lambda *a: errored.set()

        def finish(h):
            try:
                real_finish(h)
            finally:
                finished.set()

        with patch.object(handler, "finish", finish):
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
                sock.sendall(f"GET /holo/vendor/big.wasm HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode())
                sock.recv(1024)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # close with a reset
            self.assertTrue(finished.wait(5))
        self.assertFalse(errored.wait(0.3))

    def test_everything_else_is_refused(self):
        self.make(self.outside / "secret.js", b"secret")
        self.make(self.holo / "holo.js")
        self.make(self.holo / "secret.txt")
        self.make(self.holo / "x.py")
        self.make(self.holo / "x.html")
        self.make(self.holo / "x.js.map")
        self.make(self.holo / "noext")
        self.make(self.holo / ".hidden.js")
        self.make(self.holo / "vendor" / ".hidden.js")
        (self.holo / "dir.js").mkdir()
        os.symlink(self.outside / "secret.js", self.holo / "link.js")  # file symlink out of the folder
        os.symlink(self.holo / "holo.js", self.holo / "inner_link.js")  # even a harmless one is not followed
        os.symlink(self.outside, self.holo / "linkdir")  # folder symlink out of the folder
        refused = [
            "../outside/secret.js", "%2e%2e/outside/secret.js", "%2E%2E%2Foutside%2Fsecret.js", "..%2foutside%2fsecret.js",
            "vendor/../holo.js", "vendor/%2e%2e/%2e%2e/outside/secret.js", "./holo.js", "%2e/holo.js", "..",
            "/etc/passwd", "%2Fetc%2Fpasswd", "/holo.js", f"{self.holo}/holo.js".lstrip("/"),
            "..%5Coutside%5Csecret.js", "..\\outside\\secret.js", "vendor\\..\\holo.js", "holo.js%5C",
            "%00", "holo.js%00", "holo.js%00.css", "holo.js/", "holo.js%0a", "holo.js%20",
            "link.js", "inner_link.js", "linkdir/secret.js", "linkdir",
            "vendor", "vendor/", "dir.js", "dir.js/", "",
            ".hidden.js", "%2ehidden.js", "vendor/.hidden.js",
            "secret.txt", "x.py", "x.html", "x.js.map", "noext", "missing.js", "user", "user/",
        ]
        for path in refused:
            for method in ("GET", "HEAD"):
                code, body, _ = self.get("/holo/" + path, method=method)
                self.assertEqual(code, 404, f"{method} /holo/{path}")
                self.assertNotIn(b"secret", body)
        self.assertEqual(self.get("/holo/holo.js")[0], 200)  # the same server still serves the good file
        self.assertEqual(self.get("/holo")[0], 404)

    def test_wrong_host_is_refused(self):
        self.make(self.holo / "holo.js")
        self.assertEqual(self.get("/holo/holo.js", host="evil.example:80")[0], 403)
        self.assertEqual(self.get("/holo/holo.js", host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.get("/holo/holo.js", host="127.0.0.1:9")[0], 403)

    def test_without_a_pin_other_devices_get_nothing(self):
        self.make(self.holo / "holo.js")
        self.start(pin=None, remote=True)
        self.assertEqual(self.get("/holo/holo.js", host=f"192.168.9.195:{self.port}")[0], 403)

    def test_with_a_pin_the_session_cookie_is_needed(self):
        self.make(self.holo / "holo.js", b"js")
        self.make(self.models / "mine.glb", b"glb")
        self.start(pin="123456", remote=True)
        lan = f"192.168.9.195:{self.port}"
        for path in ("/holo/holo.js", "/holo/user/mine.glb"):
            self.assertEqual(self.get(path, host=lan)[0], 403, path)
            self.assertEqual(self.get(path, host=lan, headers={"Cookie": "jarvis_session=guess"})[0], 403, path)
        self.assertEqual(self.get("/api/holo/models", host=lan, headers={"X-Jarvis-Token": server.TOKEN})[0], 403)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/login", body="pin=123456", headers={"Host": lan, "Content-Type": "application/x-www-form-urlencoded"})
        cookie = conn.getresponse().getheader("Set-Cookie").split(";")[0]
        headers = {"Cookie": cookie}
        self.assertEqual(self.get("/holo/holo.js", host=lan, headers=headers)[:2], (200, b"js"))
        self.assertEqual(self.get("/holo/user/mine.glb", host=lan, headers=headers)[:2], (200, b"glb"))
        self.assertEqual(self.get("/holo/..%2foutside", host=lan, headers=headers)[0], 404)  # signed in is not a free pass
        self.assertEqual(self.get("/api/holo/models", host=lan, headers={**headers, "X-Jarvis-Token": server.TOKEN})[0], 200)


class UserModels(Serving):
    def test_serves_a_valid_model_from_the_workspace(self):
        self.make(self.models / "My_model-2.glb", b"glTF-bytes")
        code, body, res = self.get("/holo/user/My_model-2.glb")
        self.assertEqual((code, body, res.getheader("Content-Type")), (200, b"glTF-bytes", "model/gltf-binary"))
        self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.getheader("Cache-Control"), "no-cache")
        self.assertEqual(self.get("/holo/user/My_model-2.glb", method="HEAD")[:2], (200, b""))

    def test_bad_names_and_non_files_are_refused(self):
        self.make(self.outside / "secret.glb", b"secret")
        self.make(self.models / "a.b.glb")
        self.make(self.models / "sub" / "x.glb")
        self.make(self.models / "x.GLB")
        self.make(self.models / "x.gltf")
        self.make(self.models / "ok.glb")
        self.make(self.holo / "user" / "x.glb")  # the holo folder has no say over /holo/user/
        (self.models / "dir.glb").mkdir()
        os.symlink(self.outside / "secret.glb", self.models / "link.glb")
        for name in ("a.b.glb", "a%20b.glb", "ok.glb%0A", "ok.glb%00", "..%2fx.glb", "sub%2fx.glb", "sub/x.glb", "x.GLB", "x.gltf",
                     "x", ".glb", "%2e%2e.glb", ("a" * 61) + ".glb", "dir.glb", "link.glb", "missing.glb", "ok.glb/", "", "x.glb"):
            code, body, _ = self.get("/holo/user/" + name)
            self.assertEqual(code, 404, name)
            self.assertNotIn(b"secret", body)
        self.assertEqual(self.get("/holo/user/" + "a" * 60 + ".glb")[0], 404)  # longest valid name, just not there
        self.assertEqual(self.get("/holo/user/ok.glb")[0], 200)

    def test_size_limit(self):
        self.make(self.models / "fits.glb", b"1234567890")
        self.make(self.models / "big.glb", b"12345678901")
        with patch.object(hologram_tools, "MAX_MODEL_BYTES", 10):
            self.assertEqual(self.get("/holo/user/fits.glb")[0], 200)
            self.assertEqual(self.get("/holo/user/big.glb")[0], 404)
        self.assertEqual(self.get("/holo/user/big.glb")[0], 200)

    def test_workspace_is_read_at_request_time(self):
        self.assertEqual(self.get("/holo/user/late.glb")[0], 404)
        self.make(self.models / "late.glb", b"hi")
        self.assertEqual(self.get("/holo/user/late.glb")[:2], (200, b"hi"))
        with tempfile.TemporaryDirectory() as other, patch.object(config, "WORKSPACE", Path(other)):
            self.assertEqual(self.get("/holo/user/late.glb")[0], 404)  # no models folder there at all

    def test_user_models_never_come_through_the_plain_route(self):
        self.make(self.models / "mine.glb")
        self.assertEqual(self.get("/holo/mine.glb")[0], 404)
        self.assertEqual(self.get("/holo/models/mine.glb")[0], 404)


class ModelsEndpoint(Serving):
    def test_needs_token_sign_in_and_host(self):
        self.assertEqual(self.get("/api/holo/models")[0], 403)
        self.assertEqual(self.get("/api/holo/models", headers={"X-Jarvis-Token": "wrong"})[0], 403)
        self.assertEqual(self.api("/api/holo/models", host="evil.example:80")[0], 403)
        self.assertEqual(self.api("/api/holo/models")[0], 200)
        self.assertEqual(self.api("/api/holo/models?x=1")[0], 200)

    def test_shape_with_no_user_models(self):
        self.models.rmdir()  # no models folder at all
        code, body, res = self.api("/api/holo/models")
        self.assertEqual((code, res.getheader("Content-Type")), (200, "application/json"))
        self.assertEqual(json.loads(body), {
            "builtin": [{"id": name, "label": name.title()} for name in BUILTIN],
            "user": [],
        })
        self.assertEqual(json.loads(body)["builtin"][2], {"id": "earth", "label": "Earth"})

    def test_lists_only_valid_models(self):
        for name in ("zeta.glb", "alpha.glb", "My-Model_1.glb"):
            self.make(self.models / name)
        for name in ("bad name.glb", "a.b.glb", "x.GLB", "x.gltf", "notes.txt", "big.glb"):
            self.make(self.models / name, b"x" * (11 if name == "big.glb" else 1))
        (self.models / "dir.glb").mkdir()
        os.symlink(self.outside, self.models / "linkdir.glb")
        self.make(self.outside / "real.glb")
        os.symlink(self.outside / "real.glb", self.models / "link.glb")
        with patch.object(hologram_tools, "MAX_MODEL_BYTES", 10):
            user = json.loads(self.api("/api/holo/models")[1])["user"]
        self.assertEqual(user, [
            {"id": "user:My-Model_1", "label": "My-Model_1", "url": "/holo/user/My-Model_1.glb"},
            {"id": "user:alpha", "label": "alpha", "url": "/holo/user/alpha.glb"},
            {"id": "user:zeta", "label": "zeta", "url": "/holo/user/zeta.glb"},
        ])
        for model in user:  # every listed url really is served
            self.assertEqual(self.get(model["url"])[0], 200)

    def test_user_list_is_capped(self):
        for i in range(60):
            self.make(self.models / f"m{i:02}.glb", b"")
        user = json.loads(self.api("/api/holo/models")[1])["user"]
        self.assertEqual([m["label"] for m in user], [f"m{i:02}" for i in range(50)])


class CommandQueue(Serving):
    def poll(self):
        code, body, _ = self.api("/api/state")
        self.assertEqual(code, 200)
        return json.loads(body)

    def test_push_then_the_page_poll_takes_everything(self):
        first, second = {"cmd": "mode", "on": True}, {"cmd": "show", "model": "earth"}
        self.state.push_holo(first)
        self.state.push_holo(second)
        self.assertEqual(self.poll()["holo"], [first, second])  # in order
        self.assertEqual(self.poll()["holo"], [])  # drained: nothing runs twice
        self.assertEqual(self.state.holo, [])

    def test_push_says_whether_a_page_polled_recently(self):
        self.assertFalse(self.state.push_holo({"cmd": "mode", "on": True}))  # nobody has polled yet
        self.poll()
        self.assertTrue(self.state.push_holo({"cmd": "mode", "on": False}))
        self.state.last_poll -= server.HOLO_LIVE_SECONDS + 1  # the page went quiet
        self.assertFalse(self.state.push_holo({"cmd": "adjust", "action": "reset"}))
        self.poll()
        self.assertTrue(self.state.push_holo({"cmd": "adjust", "action": "reset"}))

    def test_a_stale_command_is_dropped_so_the_camera_never_starts_by_surprise(self):
        self.state.push_holo({"cmd": "mode", "on": True})  # said while the screen was closed
        self.state.holo_at = [t - server.HOLO_EXPIRE_SECONDS - 1 for t in self.state.holo_at]  # ...and nobody came for a while
        self.state.push_holo({"cmd": "adjust", "action": "reset"})  # a fresh one
        self.assertEqual(self.poll()["holo"], [{"cmd": "adjust", "action": "reset"}])
        self.assertEqual((self.state.holo, self.state.holo_at), ([], []))

    def test_queue_is_capped_keeping_the_newest(self):
        for i in range(server.MAX_HOLO + 10):
            self.state.push_holo({"cmd": "adjust", "action": "rotate", "n": i})
        holo = self.poll()["holo"]
        self.assertEqual([c["n"] for c in holo], list(range(10, server.MAX_HOLO + 10)))
        self.assertEqual(server.MAX_HOLO, 50)

    def test_pushes_from_several_threads_are_not_lost(self):
        threads = [threading.Thread(target=lambda t=t: [self.state.push_holo({"t": t, "i": i}) for i in range(10)]) for t in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(len(self.poll()["holo"]), 40)

    def test_unauthenticated_poll_neither_drains_nor_marks_a_page_open(self):
        self.state.push_holo({"cmd": "mode", "on": True})
        self.assertEqual(self.get("/api/state")[0], 403)
        self.assertEqual(self.get("/api/state", headers={"X-Jarvis-Token": "wrong"})[0], 403)
        self.assertEqual(self.api("/api/state", host="evil.example:80")[0], 403)
        self.assertEqual(self.state.holo, [{"cmd": "mode", "on": True}])
        self.assertEqual(self.state.last_poll, float("-inf"))

    def test_existing_state_keys_are_unchanged(self):
        self.state.events = ["log line"]
        self.assertEqual(self.poll(), {"events": ["log line"], "question": None, "holo": []})
        self.state.question = "Send it?"
        reply = self.poll()
        self.assertEqual((reply["events"], reply["question"]), (["log line"], "Send it?"))

    def test_tool_to_page_end_to_end(self):
        hologram_tools.use(self.state.push_holo)
        self.addCleanup(hologram_tools.use, None)
        self.poll()  # the page is open
        self.assertIn("requested", registry.call("hologram_show", '{"model": "earth"}'))
        self.assertIn("requested", registry.call("hologram_adjust", '{"action": "zoom_in"}'))
        self.assertIn("requested", registry.call("hologram_mode", '{"action": "off"}'))
        self.assertEqual(self.poll()["holo"], [
            {"cmd": "show", "model": "earth"}, {"cmd": "adjust", "action": "zoom_in"}, {"cmd": "mode", "on": False},
        ])
        self.state.last_poll -= server.HOLO_LIVE_SECONDS + 1
        self.assertEqual(registry.call("hologram_mode", '{"action": "on"}'), hologram_tools.NOT_OPEN)


class Tools(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.reached = True
        hologram_tools.use(lambda command: self.sent.append(command) or self.reached)
        self.addCleanup(hologram_tools.use, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.models = self.work / "models"
        self.models.mkdir()
        patcher = patch.object(config, "WORKSPACE", self.work)
        patcher.start()
        self.addCleanup(patcher.stop)

    def model(self, name):
        (self.models / f"{name}.glb").write_bytes(b"x")

    def test_mode(self):
        on, off = hologram_tools.hologram_mode("on"), hologram_tools.hologram_mode("off")
        self.assertEqual(self.sent, [{"cmd": "mode", "on": True}, {"cmd": "mode", "on": False}])
        self.assertIn("requested", on)
        self.assertIn("camera permission", on)
        for text in (on, off):  # asked, not done
            self.assertNotIn("now active", text.lower())
            self.assertNotIn("is on", text.lower())
        self.assertEqual(hologram_tools.hologram_mode(" ON "), on)

    def test_mode_rejects_anything_else_without_sending(self):
        for bad in ("maybe", "", "true", "on; rm -rf /", None, 5, ["on"]):
            self.assertIn("'on' or 'off'", hologram_tools.hologram_mode(bad))
        self.assertEqual(self.sent, [])

    def test_show_each_builtin_model(self):
        for name in BUILTIN:
            self.assertIn("requested", hologram_tools.hologram_show(name))
        self.assertEqual(self.sent, [{"cmd": "show", "model": name} for name in BUILTIN])

    def test_show_aliases_in_any_case(self):
        wanted = {
            "globe": "earth", "World": "earth", "PLANET": "earth", "Earth": "earth",
            "skull": "skeleton", "bones": "skeleton", "HUMAN": "skeleton", "anatomy": "skeleton", "Skeleton": "skeleton",
            "robot": "robot", "droid": "robot", "ball": "sphere", "orb": "sphere", "Sphere": "sphere", "box": "cube", " cube ": "cube",
        }
        for alias, model in wanted.items():
            self.sent.clear()
            self.assertIn("requested", hologram_tools.hologram_show(alias), alias)
            self.assertEqual(self.sent, [{"cmd": "show", "model": model}], alias)

    def test_show_user_models(self):
        for name in ("my_car", "Robot2", "robot", "globe"):
            self.model(name)
        for asked, model_id in (
            ("my_car", "user:my_car"), ("MY_CAR", "user:my_car"), ("Robot2", "user:Robot2"), ("user:my_car", "user:my_car"),
            ("robot", "robot"),  # a built-in name stays the built-in...
            ("user:robot", "user:robot"),  # ...unless the user model is asked for explicitly
            ("globe", "user:globe"),  # the user's own file beats a nickname
        ):
            self.sent.clear()
            self.assertIn("requested", hologram_tools.hologram_show(asked), asked)
            self.assertEqual(self.sent, [{"cmd": "show", "model": model_id}], asked)
        self.assertIn("my_car", hologram_tools.hologram_show("my_car"))

    def test_show_unknown_model_lists_what_exists(self):
        self.model("my_car")
        for bad in ("dragon", "", "../../etc/passwd", "user:../x", "user:dragon", "my car", "x" * 500, None, 7):
            text = hologram_tools.hologram_show(bad)
            self.assertIn("sphere, cube, earth, skeleton, robot, my_car", text)
            self.assertLess(len(text), 300)
        self.assertEqual(self.sent, [])

    def test_a_model_added_later_is_found_without_restart(self):
        self.assertIn("don't have", hologram_tools.hologram_show("late"))
        self.model("late")
        self.assertIn("requested", hologram_tools.hologram_show("late"))
        self.assertEqual(self.sent, [{"cmd": "show", "model": "user:late"}])

    def test_adjust_every_action(self):
        actions = ["rotate", "stop_rotating", "zoom_in", "zoom_out", "reset", "move_left", "move_right", "move_up", "move_down", "center"]
        self.assertEqual(list(hologram_tools.ADJUST_ACTIONS), actions)
        for action in actions:
            self.assertIn("requested", hologram_tools.hologram_adjust(action))
        self.assertEqual(self.sent, [{"cmd": "adjust", "action": a} for a in actions])
        self.sent.clear()
        self.assertIn("requested", hologram_tools.hologram_adjust("ZOOM_IN"))
        self.assertEqual(self.sent, [{"cmd": "adjust", "action": "zoom_in"}])

    def test_adjust_rejects_anything_else_without_sending(self):
        for bad in ("spin", "", "zoom in", "zoom_in; reboot", "ROTATE;", None, 3):
            self.assertIn("rotate", hologram_tools.hologram_adjust(bad))
        self.assertEqual(self.sent, [])

    def test_no_sink_means_cli_use(self):
        hologram_tools.use(None)
        expected = "Hologram mode lives on the Jarvis browser screen. Start it with: python -m ui.server"
        for text in (hologram_tools.hologram_mode("on"), hologram_tools.hologram_show("earth"), hologram_tools.hologram_adjust("rotate")):
            self.assertEqual(text, expected)

    def test_no_page_open(self):
        self.reached = False
        expected = "The Jarvis screen isn't open in a browser, so I can't show the hologram. Open it with: python -m ui.server"
        for text in (hologram_tools.hologram_mode("on"), hologram_tools.hologram_show("earth"), hologram_tools.hologram_adjust("rotate")):
            self.assertEqual(text, expected)

    def test_a_broken_sink_never_raises(self):
        def broken(command):
            raise RuntimeError("boom")

        hologram_tools.use(broken)
        for text in (hologram_tools.hologram_mode("on"), hologram_tools.hologram_show("earth"), hologram_tools.hologram_adjust("rotate")):
            self.assertIn("boom", text)
            self.assertNotIn("requested", text)

    def test_model_ids_and_choices(self):
        self.assertEqual(list(hologram_tools.MODEL_IDS), BUILTIN)
        self.assertEqual(hologram_tools.model_choices(), BUILTIN)
        for name in ("zeta", "alpha", "robot"):  # "robot" would duplicate a built-in id
            self.model(name)
        (self.models / "bad name.glb").write_bytes(b"x")
        (self.models / "notes.txt").write_bytes(b"x")
        self.assertEqual(hologram_tools.model_choices(), [*BUILTIN, "alpha", "zeta"])  # read at call time
        self.assertEqual(len(set(hologram_tools.model_choices())), len(hologram_tools.model_choices()))

    def test_user_models_skips_links_folders_and_oversize_and_is_capped(self):
        with tempfile.TemporaryDirectory() as other:
            (Path(other) / "real.glb").write_bytes(b"x")
            os.symlink(Path(other) / "real.glb", self.models / "link.glb")
            (self.models / "dir.glb").mkdir()
            (self.models / "big.glb").write_bytes(b"x" * 11)
            self.model("fits")
            with patch.object(hologram_tools, "MAX_MODEL_BYTES", 10):
                self.assertEqual(hologram_tools.user_models(), ["fits"])
        for i in range(60):
            self.model(f"m{i:02}")
        self.assertEqual(len(hologram_tools.user_models()), hologram_tools.MAX_USER_MODELS)
        with patch.object(config, "WORKSPACE", self.work / "nowhere"):
            self.assertEqual(hologram_tools.user_models(), [])


class RegistryWiring(unittest.TestCase):
    NAMES = ("hologram_mode", "hologram_show", "hologram_adjust")

    def setUp(self):
        self.sent = []
        hologram_tools.use(lambda command: self.sent.append(command) or True)
        self.addCleanup(hologram_tools.use, None)

    def spec(self, name):
        return next(s for s in registry.SPECS if s["function"]["name"] == name)["function"]

    def test_the_three_tools_are_registered_and_offered(self):
        offered = {s["function"]["name"] for s in registry.SPECS}
        for name in self.NAMES:
            self.assertIn(name, registry.REGISTRY)
            self.assertIn(name, offered)
            self.assertTrue(self.spec(name)["description"])

    def test_enums_are_exact(self):
        mode, show, adjust = (self.spec(n)["parameters"] for n in self.NAMES)
        self.assertEqual(mode["properties"], {"action": {"type": "string", "enum": ["on", "off"]}})
        self.assertEqual(adjust["properties"], {"action": {"type": "string", "enum": list(hologram_tools.ADJUST_ACTIONS)}})
        self.assertEqual(show["properties"]["model"]["type"], "string")
        self.assertEqual(show["properties"]["model"]["enum"][:5], BUILTIN)  # canonical ids only, no aliases
        for alias in hologram_tools.ALIASES:
            self.assertNotIn(alias, show["properties"]["model"]["enum"])
        for parameters, arg in ((mode, "action"), (show, "model"), (adjust, "action")):
            self.assertEqual((parameters["required"], parameters["additionalProperties"]), ([arg], False))

    def test_valid_calls_go_through(self):
        self.assertIn("requested", registry.call("hologram_mode", '{"action": "on"}'))
        self.assertIn("requested", registry.call("hologram_show", '{"model": "skeleton"}'))
        self.assertIn("requested", registry.call("hologram_adjust", '{"action": "reset"}'))
        self.assertEqual(self.sent, [{"cmd": "mode", "on": True}, {"cmd": "show", "model": "skeleton"}, {"cmd": "adjust", "action": "reset"}])

    def test_wrong_arguments_never_reach_the_tool(self):
        bad_calls = [
            ("hologram_mode", "{}"), ("hologram_mode", '{"action": true}'), ("hologram_mode", '{"action": 1}'),
            ("hologram_mode", '{"action": null}'), ("hologram_mode", '{"action": ["on"]}'),
            ("hologram_mode", '{"action": "on", "cmd": "show"}'), ("hologram_mode", '["on"]'), ("hologram_mode", "not json"),
            ("hologram_show", '{"model": 5}'), ("hologram_show", '{"name": "earth"}'), ("hologram_show", '{"model": "earth", "url": "x"}'),
            ("hologram_adjust", '{"action": {"cmd": "mode"}}'), ("hologram_adjust", '{"action": "rotate", "cmd": "mode"}'),
        ]
        for name, arguments in bad_calls:
            self.assertTrue(registry.call(name, arguments).startswith("Error"), (name, arguments))
        self.assertEqual(self.sent, [])

    def test_values_outside_the_enum_are_refused_by_the_tool_itself(self):
        self.assertIn("'on' or 'off'", registry.call("hologram_mode", '{"action": "sideways"}'))
        self.assertIn("don't have", registry.call("hologram_show", '{"model": "dragon"}'))
        self.assertIn("Unknown hologram adjustment", registry.call("hologram_adjust", '{"action": "explode"}'))
        self.assertEqual(self.sent, [])

    def test_the_ai_is_told_how_to_use_them(self):
        import agent
        for name in self.NAMES:
            self.assertIn(name, agent.SYSTEM_PROMPT)
        self.assertIn("requested", agent.SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()


class PageSafety(Serving):
    def test_the_page_may_only_talk_to_this_server(self):
        code, _, res = self.get("/")
        self.assertEqual(code, 200)
        policy = res.getheader("Content-Security-Policy")
        self.assertIn("connect-src 'self'", policy)  # a hostile model or script can't send anything out
        self.assertNotIn("http", policy)

    def test_the_page_loads_the_hologram_once_and_puts_the_approval_dialog_on_top(self):
        text = (Path(server.__file__).with_name("index.html")).read_text()
        self.assertIn("holoLoading ??=", text)  # one load however many commands arrive during it (two loads = two cameras)
        modal = re.search(r"\.modal \{[^}]*z-index: (\d+)", text)
        overlay = re.search(r"#holo \{[^}]*z-index: (\d+)", (Path(server.__file__).parent / "holo" / "holo.css").read_text())
        self.assertGreater(int(modal[1]), int(overlay[1]))  # the human must be able to SEE what they are asked to approve

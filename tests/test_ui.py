"""HUD server checks: token and Host rules, chat, and human confirmation. Fake brain and voice."""
import http.client
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from tools import confirm
from ui import server


class Hud(unittest.TestCase):
    def setUp(self):
        self.jarvis = MagicMock()
        self.jarvis.handle.return_value = "VS Code requested."
        self.state = server.State()
        self.speak = MagicMock()
        self.heard = "Jarvis, open vs code"
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
        port = self.httpd.server_port
        with patch.object(server, "PORT", port):  # the Host check allows 127.0.0.1:<PORT>
            self.httpd.RequestHandlerClass = server.make_handler(self.jarvis.handle, self.state, lambda: self.heard, self.speak)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{port}"

    def req(self, path, body=None, token=server.TOKEN, host=None):
        r = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode())
        r.add_header("Content-Type", "application/json")
        if token:
            r.add_header("X-Jarvis-Token", token)
        if host:
            r.add_header("Host", host)
        try:
            with urllib.request.urlopen(r, timeout=5) as res:
                return res.status, res.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_page_carries_token(self):
        code, body = self.req("/", token=None)
        self.assertEqual(code, 200)
        self.assertIn(server.TOKEN.encode(), body)

    def test_api_needs_token_and_right_host(self):
        self.assertEqual(self.req("/api/chat", {"text": "hi"}, token=None)[0], 403)
        self.assertEqual(self.req("/api/chat", {"text": "hi"}, token="wrong")[0], 403)
        self.assertEqual(self.req("/", token=None, host="evil.example:80")[0], 403)
        self.jarvis.handle.assert_not_called()

    def test_chat_listen_speak(self):
        code, body = self.req("/api/chat", {"text": "  open vs code "})
        self.assertEqual((code, json.loads(body)), (200, {"reply": "VS Code requested."}))
        self.jarvis.handle.assert_called_once_with("open vs code")
        listen = lambda follow_up=False: json.loads(self.req("/api/listen", {"follow_up": follow_up})[1])
        with patch.object(server.config, "WAKE_WORD", "jarvis"):
            self.assertEqual(listen()["command"], "open vs code")
            self.heard = "play some music"  # no wake word: heard, but not a command
            self.assertIsNone(listen()["command"])
            self.assertEqual(listen(follow_up=True)["command"], "play some music")  # right after a reply
            self.heard = "Jarvis"
            self.assertEqual(listen()["command"], "")  # wake word alone: page waits for the command
            self.assertEqual(listen(follow_up=True)["command"], "")  # ...in the follow-up window too
            self.heard = "Jarvis, volume up"
            self.assertEqual(listen(follow_up=True)["command"], "volume up")  # wake word is stripped either way
            self.heard = ""
            self.assertIsNone(listen(follow_up=True)["command"])
        self.req("/api/speak", {"text": "hello"})
        self.speak.assert_called_once_with("hello")
        self.assertEqual(self.req("/api/chat", {"text": ""})[0], 400)
        self.assertEqual(self.req("/api/chat", {"text": 5})[0], 400)

    def test_confirmation_comes_from_the_page(self):
        confirm.set_asker(self.state.ask)
        self.addCleanup(confirm.set_asker, None)
        result = []
        t = threading.Thread(target=lambda: result.append(confirm.ask("Send email to manager?")))
        t.start()
        for _ in range(100):
            if json.loads(self.req("/api/state")[1])["question"]:
                break
            threading.Event().wait(0.02)
        self.assertEqual(json.loads(self.req("/api/state")[1])["question"], "Send email to manager?")
        self.req("/api/confirm", {"yes": True})
        t.join(5)
        self.assertEqual(result, [True])
        self.assertIsNone(json.loads(self.req("/api/state")[1])["question"])

    def test_confirmation_times_out_as_no(self):
        with patch.object(server, "CONFIRM_SECONDS", 0.05):
            self.assertFalse(self.state.ask("Delete?"))
            self.assertFalse(self.state.ask("Delete?", voice=lambda q: None))  # unclear speech, no click

    def test_spoken_answer_decides(self):
        self.assertTrue(self.state.ask("Send?", voice=lambda q: True))
        self.assertFalse(self.state.ask("Send?", voice=lambda q: False))
        self.assertIsNone(self.state.question)

    def test_first_tap_counts_even_while_listening_for_speech(self):
        def taps_then_silence(q):  # the human taps AUTHORIZE, then a stray DENY, while Jarvis listens
            self.req("/api/confirm", {"yes": True})
            self.req("/api/confirm", {"yes": False})
            return None  # heard nothing
        self.assertTrue(self.state.ask("Open amazon?", voice=taps_then_silence))



class BrainThread(unittest.TestCase):
    def test_real_memory_works_from_request_threads(self):
        import agent
        from memory.database import Memory
        from tests.test_phase2 import fake_client, llm_reply

        handle = server.single_thread_brain(lambda: agent.Jarvis(fake_client(llm_reply("one"), llm_reply("two")), Memory(":memory:")))
        replies = []
        for text in ("a", "b"):  # a fresh thread per request, like ThreadingHTTPServer
            t = threading.Thread(target=lambda: replies.append(handle(text)))
            t.start()
            t.join(5)
        self.assertEqual(replies, ["one", "two"])




class Lan(unittest.TestCase):
    """--lan: another device (faked by patching _is_local) needs the PIN; domain-name Hosts stay refused."""

    def start(self, pin):
        self.jarvis = MagicMock(return_value="ok")
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = httpd.server_port
        with patch.object(server, "PORT", self.port):
            httpd.RequestHandlerClass = server.make_handler(self.jarvis, server.State(), lambda: "", MagicMock(), pin)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        remote = patch.object(server, "_is_local", return_value=False)
        remote.start()
        self.addCleanup(remote.stop)

    def req(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers={"Host": host or f"192.168.9.195:{self.port}", **(headers or {})})
        res = conn.getresponse()
        return res.status, res.read(), res

    def login(self, pin):
        return self.req("POST", "/login", f"pin={pin}", {"Content-Type": "application/x-www-form-urlencoded"})

    def test_without_lan_other_devices_are_refused(self):
        self.start(pin=None)
        self.assertEqual(self.req("GET", "/")[0], 403)
        self.assertEqual(self.login("anything")[0], 401)

    def test_pin_unlocks_and_token_alone_is_not_enough(self):
        self.start(pin="123456")
        code, body, _ = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b'name="pin"', body)
        self.assertNotIn(server.TOKEN.encode(), body)  # login page never leaks the API token
        api = {"X-Jarvis-Token": server.TOKEN, "Content-Type": "application/json"}
        self.assertEqual(self.req("POST", "/api/chat", '{"text": "hi"}', api)[0], 403)  # no cookie
        self.assertEqual(self.login("000000")[0], 401)
        code, _, res = self.login("123456")
        self.assertEqual(code, 303)
        self.assertIn("HttpOnly", res.getheader("Set-Cookie"))
        cookie = res.getheader("Set-Cookie").split(";")[0]
        self.assertIn(server.TOKEN.encode(), self.req("GET", "/", headers={"Cookie": cookie})[1])
        self.assertEqual(self.req("POST", "/api/chat", '{"text": "hi"}', {**api, "Cookie": cookie})[0], 200)
        self.jarvis.assert_called_once_with("hi")
        self.assertNotIn(server.TOKEN.encode(), self.req("GET", "/", headers={"Cookie": "jarvis_session=guess"})[1])

    def test_wrong_pins_lock_out(self):
        self.start(pin="123456")
        for _ in range(server.MAX_PIN_TRIES):
            self.assertEqual(self.login("999999")[0], 401)
        self.assertEqual(self.login("123456")[0], 429)  # even the right PIN waits out the lock

    def test_ip_hosts_ok_domain_names_refused(self):
        self.start(pin="123456")
        self.assertEqual(self.req("GET", "/", host=f"192.168.9.195:{self.port}")[0], 200)
        self.assertEqual(self.req("GET", "/", host=f"[::1]:{self.port}")[0], 200)
        self.assertEqual(self.req("GET", "/", host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.req("GET", "/", host="192.168.9.195:9999")[0], 403)


if __name__ == "__main__":
    unittest.main()

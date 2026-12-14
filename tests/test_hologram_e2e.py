"""Hologram Mode end to end, in a real Chrome with a FAKE webcam that plays a photo (no real camera needed).

Real MediaPipe hand tracking, real Three.js (software GL), the real control-screen server. Photos: tests/holo/assets.
Skipped when Playwright, Google Chrome or ffmpeg is missing.
"""
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import config
from tools import confirm, hologram_tools
from ui import server

try:
    from playwright.sync_api import sync_playwright
    READY = bool(shutil.which("google-chrome") and shutil.which("ffmpeg"))
except ImportError:
    READY = False

ASSETS = Path(__file__).parent / "holo" / "assets"
GL = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
COUNT_STOPS = "window.__stops = 0; const stop = MediaStreamTrack.prototype.stop; MediaStreamTrack.prototype.stop = function () { window.__stops++; return stop.call(this); };"
LIVE_TRACKS = ("window.__streams = []; if (navigator.mediaDevices) { const g = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);"
               " navigator.mediaDevices.getUserMedia = (c) => g(c).then((s) => { window.__streams.push(s); return s; }); }"
               " Object.defineProperty(window, '__live', { get: () => window.__streams.flatMap((s) => s.getTracks()).filter((t) => t.readyState === 'live').length });")
COUNT_CAMERA = ("window.__camera = 0; if (navigator.mediaDevices) { const gum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);"
                " navigator.mediaDevices.getUserMedia = (c) => { window.__camera++; return gum(c); }; }")


def fail_camera(name):
    return ("navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('test', '%s'));" % name)


@unittest.skipUnless(READY, "needs Playwright, Google Chrome and ffmpeg")
class HologramE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.clips = {}
        for name, picture, flip in (("hands", "right_hands.jpg", ""), ("fist", "fist.jpg", ""), ("thumbup", "thumb_up.jpg", ""),
                                    ("thumbdown", "thumb_up.jpg", "hflip,vflip,")):  # upside down = thumb pointing down
            clip = cls.tmp / f"{name}.y4m"  # y4m: Chrome decodes it reliably (some mjpeg encodings come out green)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-loop", "1", "-i", str(ASSETS / picture), "-t", "1", "-r", "10",
                            "-vf", f"{flip}scale=640:480:force_original_aspect_ratio=decrease,pad=640:480:(ow-iw)/2:(oh-ih)/2:color=white,format=yuv420p",
                            "-f", "yuv4mpegpipe", str(clip)], check=True)
            cls.clips[name] = clip
        blank = cls.tmp / "blank.y4m"  # a camera that sees no hands: the zoom test injects its own gestures
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=640x480:r=10", "-t", "1",
                        "-pix_fmt", "yuv420p", "-f", "yuv4mpegpipe", str(blank)], check=True)
        cls.clips["blank"] = blank
        cls.state = server.State()
        cls.jarvis = MagicMock()
        cls.jarvis.handle.return_value = "Done."
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), None)
        cls.port = cls.httpd.server_port
        with patch.object(server, "PORT", cls.port):
            cls.httpd.RequestHandlerClass = server.make_handler(cls.jarvis.handle, cls.state, lambda: "", MagicMock())
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.playwright = sync_playwright().start()

    @classmethod
    def tearDownClass(cls):
        cls.playwright.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.state.holo.clear()
        hologram_tools.use(self.state.push_holo)
        self.addCleanup(hologram_tools.use, None)
        self.addCleanup(confirm.set_asker, None)

    def browser(self, clip=None, scripts=()):
        args = list(GL) + ["--use-fake-ui-for-media-stream"]
        if clip:
            args += ["--use-fake-device-for-media-stream", f"--use-file-for-fake-video-capture={self.clips[clip]}"]
        browser = self.playwright.chromium.launch(channel="chrome", headless=True, args=args)
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        self.requests = []
        page.on("request", lambda r: self.requests.append(r.url))
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        for script in (COUNT_STOPS, COUNT_CAMERA, LIVE_TRACKS, *scripts):
            page.add_init_script(script)
        page.goto(f"http://127.0.0.1:{self.port}/")
        return page

    def holo(self, page):
        return page.evaluate("window.__holo ? window.__holo.state() : null")

    def wait(self, page, expr, seconds=90):
        # slow software rendering makes a camera frame take about a second here, so waits are generous
        page.wait_for_function(f"window.__holo && ({expr})", timeout=seconds * 1000)

    def test_jarvis_starts_normally_and_never_touches_the_camera(self):
        page = self.browser("hands")
        time.sleep(1.5)
        self.assertEqual(page.evaluate("window.__camera"), 0)
        self.assertFalse([u for u in self.requests if "/holo/" in u])  # nothing hologram-related was even downloaded
        self.assertEqual(page.locator("#holo").count(), 0)
        self.assertEqual(self.errors, [])

    def test_two_open_hands_are_tracked_and_the_hologram_floats_above_them(self):
        page = self.browser("hands")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().camera === 'on'")
        self.wait(page, "window.__holo.state().hands === 2")
        state = self.holo(page)
        self.assertEqual(state["gesture"], "TWO-HAND ZOOM")
        self.wait(page, "window.__holo.state().sceneModel && window.__holo.state().sceneModel.visible")
        page.screenshot(path=str(self.tmp / "two_hands.png"))
        self.assertEqual(self.errors, [])
        self.assertEqual(page.evaluate("document.querySelector('#holo [data-s=hands]').textContent"), "2")

    def test_a_held_fist_hides_the_hologram_then_exits_and_releases_the_camera(self):
        page = self.browser("fist")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().hands === 1")
        self.wait(page, "window.__holo.state().gesture === 'FIST'")
        self.wait(page, "window.__holo.state().shown === false")       # a fist held 0.7 s hides it
        self.assertTrue(self.holo(page)["open"])
        self.wait(page, "window.__holo.state().open === false")        # keeping the fist closed returns to normal Jarvis
        self.assertEqual(page.locator("#holo").count(), 0)
        self.assertGreaterEqual(page.evaluate("window.__stops"), 1)        # the camera track was stopped
        self.assertEqual(self.errors, [])

    def test_exit_button_and_escape_release_the_camera(self):
        page = self.browser("hands")
        for how in ("button", "escape"):
            page.click("#holo-btn")
            self.wait(page, "window.__holo.state().camera === 'on'")
            before = page.evaluate("window.__stops")
            if how == "button":
                page.click("#holo [data-exit]")
            else:
                page.keyboard.press("Escape")
            self.wait(page, "window.__holo.state().open === false", 10)
            self.assertGreater(page.evaluate("window.__stops"), before, how)
            self.assertEqual(page.locator("#holo").count(), 0, how)

    def test_jarvis_tools_drive_the_hologram_through_the_server(self):
        page = self.browser("hands")
        self.assertIn("requested", hologram_tools.hologram_mode("on").lower())
        self.wait(page, "window.__holo.state().camera === 'on'")
        self.wait(page, "window.__holo.state().sceneModel !== null")
        hologram_tools.hologram_show("earth")
        self.wait(page, "window.__holo.state().model === 'earth'")
        hologram_tools.hologram_show("skeleton")
        self.wait(page, "window.__holo.state().model === 'skeleton'")
        hologram_tools.hologram_adjust("zoom_in")
        self.wait(page, "Math.abs(window.__holo.state().userScale - 1.25) < 0.01")
        hologram_tools.hologram_adjust("zoom_out")
        self.wait(page, "Math.abs(window.__holo.state().userScale - 1) < 0.01")
        hologram_tools.hologram_adjust("rotate")
        self.wait(page, "window.__holo.state().autoRotate === true")
        hologram_tools.hologram_adjust("reset")
        self.wait(page, "window.__holo.state().autoRotate === false")
        hologram_tools.hologram_mode("off")
        self.wait(page, "window.__holo.state().open === false", 10)
        self.assertEqual(self.errors, [])

    def test_zoom_works_by_voice_wheel_keys_and_two_hands(self):
        page = self.browser("blank")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().sceneModel && window.__holo.state().sceneModel.model === 'sphere' && window.__holo.state().loading === ''")
        hand = {"events": [], "hands": 1, "grab": None, "zoom": None, "primary": {
            "palm": {"x": 0.5, "y": 0.62}, "size": 0.25, "roll": 0, "pose": "open", "pinch": False,
            "fingers": [True] * 5, "pinchPoint": {"x": 0.5, "y": 0.6}, "stale": False}}   # a normal-sized hand, steady in view
        feed = """([frame, first]) => { clearInterval(window.__feed); const f = JSON.parse(JSON.stringify(frame));
                  if (first) f.events = [{type: 'two_hand_start'}];
                  window.__feed = setInterval(() => { window.__holo._frame(JSON.parse(JSON.stringify(f))); f.events = []; }, 100); }"""
        page.evaluate(feed, [hand, False])

        def until(expr, arg=None):
            page.wait_for_function(f"(arg) => window.__holo && ({expr})", arg=arg, timeout=90000)  # a frame takes ~1 s here

        def now():
            return page.evaluate("(({zoom, obj}) => [zoom, obj.size])(window.__holo.state())")

        until("window.__holo.state().zoom === 100 && window.__holo.state().obj.size > 0.3")
        base = now()[1]
        previous = base
        for _ in range(3):                           # voice: "zoom in" three times keeps growing (it used to hit a size cap)
            hologram_tools.hologram_adjust("zoom_in")
            until("window.__holo.state().obj.size > arg * 1.08", previous)
            previous = now()[1]
        big = previous
        self.assertGreater(big, base * 1.4)
        for _ in range(3):
            hologram_tools.hologram_adjust("zoom_out")
        until("window.__holo.state().zoom === 100 && window.__holo.state().obj.size < arg * 0.75", big)
        page.mouse.move(640, 360)
        page.mouse.wheel(0, -300)                    # mouse wheel up zooms in
        until("window.__holo.state().zoom > 100")
        page.keyboard.press("0")                     # 0 resets
        until("window.__holo.state().zoom === 100")
        page.keyboard.press("+")
        page.keyboard.press("+")
        until("window.__holo.state().zoom > 140")
        for _ in range(3):
            page.keyboard.press("-")
        until("window.__holo.state().zoom < 100")
        page.keyboard.press("0")
        until("window.__holo.state().zoom === 100")
        two = {**hand, "hands": 2}                   # two hands: spreading apart zooms in, closing zooms out
        for index, (ratio, check) in enumerate(((1.0, "zoom === 100"), (2.0, "zoom >= 190"), (0.5, "zoom <= 55"))):
            two["zoom"] = {"ratio": ratio, "distance": 0.5 * ratio}
            page.evaluate(feed, [two, index == 0])   # only the first frame announces the two hands; later ones just move
            until(f"window.__holo.state().{check}")
        self.assertEqual(self.errors, [])

    def test_real_thumbs_up_zooms_in_and_thumbs_down_zooms_out_with_one_hand(self):
        for clip, label, check in (("thumbup", "THUMB UP", "zoom >= 150"), ("thumbdown", "THUMB DOWN", "zoom <= 60")):
            with self.subTest(clip):
                page = self.browser(clip)
                page.click("#holo-btn")
                self.wait(page, "window.__holo.state().hands === 1")
                self.wait(page, f"window.__holo.state().gesture.startsWith('{label}')")
                self.wait(page, f"window.__holo.state().{check}")   # keeps zooming for as long as the thumb stays up or down
                self.assertEqual(self.errors, [])

    def test_the_status_bar_shows_tracking_speed_and_zoom(self):
        page = self.browser("hands")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().fps > 0")
        text = page.inner_text("#holo .holo-status")
        self.assertIn("ZOOM", text)
        self.assertIn("FPS", text)

    def test_two_commands_before_the_first_load_make_one_hologram_and_one_camera(self):
        # found by the security review: both commands arrive in one poll, before holo.js has loaded
        page = self.browser("hands")
        hologram_tools.hologram_mode("on")
        hologram_tools.hologram_show("earth")
        self.wait(page, "window.__holo.state().camera === 'on' && window.__holo.state().model === 'earth'")
        self.assertEqual(page.locator("#holo").count(), 1)
        self.assertEqual(page.evaluate("window.__camera"), 1)
        page.click("#holo [data-exit]")
        self.wait(page, "window.__holo.state().open === false", 10)
        self.assertEqual(page.locator("#holo").count(), 0)
        self.assertEqual(page.evaluate("window.__live"), 0)  # no camera track left running

    def test_retry_reopens_in_place_and_does_not_open_a_new_tab(self):
        deny_once = ("{ const gum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices); let first = true;"
                     " navigator.mediaDevices.getUserMedia = (c) => first ? (first = false, Promise.reject(new DOMException('test', 'NotAllowedError'))) : gum(c); }")
        page = self.browser("hands", [deny_once])
        page.click("#holo-btn")
        page.wait_for_selector("#holo [data-retry]", state="visible", timeout=20000)
        page.click("#holo [data-retry]")
        self.wait(page, "window.__holo.state().camera === 'on'")
        self.assertEqual(len(page.context.pages), 1)  # RETRY used to call window.open() and leave a blank tab
        self.assertEqual(page.locator("#holo").count(), 1)

    def test_closing_while_the_camera_is_still_starting_leaves_nothing_running(self):
        slow = ("{ const gum = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);"
                " navigator.mediaDevices.getUserMedia = (c) => new Promise((r) => setTimeout(r, 1500)).then(() => gum(c)); }")
        page = self.browser("hands", [slow])
        page.click("#holo-btn")
        page.wait_for_selector("#holo", timeout=20000)
        page.keyboard.press("Escape")            # closed before the camera answered
        time.sleep(4)                            # the late camera arrives and must be thrown away
        self.assertEqual(page.evaluate("window.__live"), 0)
        self.assertEqual(page.locator("#holo").count(), 0)
        page.click("#holo-btn")                  # and a fresh start still works
        self.wait(page, "window.__holo.state().camera === 'on'")
        self.assertEqual(page.evaluate("window.__live"), 1)

    def test_the_approval_dialog_is_visible_and_clickable_above_the_hologram(self):
        page = self.browser("hands")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().camera === 'on'")
        with self.state.lock:                    # as if a tool were asking the human for approval right now
            self.state.question, self.state.answer = "Send this email to manager?", None
            self.state.answered.clear()
        page.wait_for_selector("#q-yes", state="visible", timeout=30000)
        box = page.locator("#q-yes").bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        top = page.evaluate("([x, y]) => document.elementFromPoint(x, y).id", [x, y])
        self.assertEqual(top, "q-yes")           # nothing (not the video, not the hologram) covers the button
        page.mouse.click(x, y)                   # a real click where a human would click
        time.sleep(2)
        with self.state.lock:
            self.assertTrue(self.state.answered.is_set() and self.state.answer is True)
            self.state.question = None

    def test_show_while_off_opens_the_hologram_with_that_model(self):
        page = self.browser("hands")
        hologram_tools.hologram_show("robot")
        self.wait(page, "window.__holo.state().model === 'robot'")
        self.assertTrue(self.holo(page)["open"])

    def test_camera_problems_are_explained_and_jarvis_keeps_working(self):
        cases = {"NotAllowedError": "permission", "NotFoundError": "No webcam", "NotReadableError": "busy"}
        for name, words in cases.items():
            with self.subTest(name):
                page = self.browser(None, [fail_camera(name)])
                page.click("#holo-btn")
                page.wait_for_selector("#holo [data-message-text]", state="visible", timeout=15000)
                self.assertIn(words, page.inner_text("#holo [data-message-text]"))
                self.assertEqual(self.holo(page)["camera"], "error")
                page.click("#holo [data-exit]")
                self.wait(page, "window.__holo.state().open === false", 10)
                # the normal screen still works afterwards
                self.assertTrue(page.evaluate("document.getElementById('mic') !== null"))
                self.assertEqual(self.errors, [])

    def test_a_bad_model_file_is_refused_and_a_good_one_is_shown(self):
        page = self.browser("hands")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().sceneModel !== null")
        page.wait_for_selector("#holo [data-models] button.load", timeout=20000)
        bad = self.tmp / "junk.glb"
        bad.write_bytes(b"this is not a model")
        page.set_input_files("#holo input[data-file]", str(bad))
        page.wait_for_function("document.querySelector('#holo [data-notice]').textContent.includes('refused')", timeout=15000)
        good = self.tmp / "My Robot.glb"
        shutil.copy(config.ROOT / "ui" / "holo" / "vendor" / "models" / "robot.glb", good)
        page.set_input_files("#holo input[data-file]", str(good))
        self.wait(page, "window.__holo.state().model === 'My Robot'", 30)

    def test_diagnostic_overlay_draws_real_landmarks_mirrored_onto_the_screen(self):
        page = self.browser("hands")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().hands === 2")
        page.keyboard.press("d")
        self.wait(page, "window.__holo.state().diagInfo && window.__holo.state().diagInfo.hands.length === 2")
        self.assertTrue(page.is_visible("#holo .holo-diag") and page.is_visible("#holo .holo-diag-text"))
        info = self.holo(page)["diagInfo"]
        # Independent check of the mirror + cover crop: a 640x480 camera on a 1280x720 screen is scaled x2 to
        # 1280x960 and cropped 120 px top and bottom; the screen shows it mirrored.
        for hand in info["hands"]:
            self.assertGreater(hand["score"], 0.5)
            self.assertIn(hand["label"], ("Left", "Right"))
            self.assertAlmostEqual(hand["wristScreen"]["x"], 1 - hand["wrist"]["x"], places=6)
            self.assertAlmostEqual(hand["wristScreen"]["y"], (hand["wrist"]["y"] * 960 - 120) / 720, places=6)
        palm, obj = info["palmScreen"], info["object"]
        self.assertLess(abs(obj["x"] - palm["x"]), 0.05)       # anchored over the palm...
        self.assertLess(obj["y"], palm["y"])                    # ...and floating above it
        text = page.inner_text("#holo .holo-diag-text")
        for words in ("FPS", "conf", "palm img", "-> screen", "quat"):
            self.assertIn(words, text)
        page.screenshot(path=str(self.tmp / "diagnostic.png"))
        if shutil.os.environ.get("HOLO_SHOT"):
            shutil.copy(self.tmp / "diagnostic.png", shutil.os.environ["HOLO_SHOT"])
        page.keyboard.press("d")
        self.assertFalse(page.is_visible("#holo .holo-diag-text"))
        self.assertEqual(self.errors, [])

    def test_grab_rotates_about_screen_axes_and_position_is_not_double_eased(self):
        page = self.browser("blank")
        page.click("#holo-btn")
        self.wait(page, "window.__holo.state().stats.frames > 0")   # hand tracking loaded and the frame loop running
        got = page.evaluate("""async () => {
          const { rotateOnScreen } = await import('/holo/pose.js');
          const h = window.__holo, palm = { x: 0.3, y: 0.6 };
          const primary = { palm, size: 0.25, roll: 0, pose: 'pinch', fingers: [1,1,1,1,1], pinch: true, pinchPoint: palm, stale: false };
          h._frame({ events: [{ type: 'pinch_start' }], hands: 1, primary, grab: { dx: 0, dy: 0, droll: 0 }, zoom: null });
          const q0 = h.state().obj.q;
          h._frame({ events: [], hands: 1, primary, grab: { dx: 0.05, dy: -0.04, droll: 0.3 }, zoom: null });
          const q1 = h.state().obj.q, want = rotateOnScreen(q0, -0.05 * 6, -0.04 * 6, 0.3);
          await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
          const s = h.state();
          return { err: Math.max(...q1.map((v, i) => Math.abs(v - want[i]))), grabbed: s.grabbed, x: s.obj.x, palmX: 1 - palm.x };
        }""")
        self.assertLess(got["err"], 1e-12)       # the grab went through the screen-axis rotation, roll un-negated
        self.assertAlmostEqual(got["x"], got["palmX"], places=9)   # one tick later the object IS at the palm (no extra ease)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()

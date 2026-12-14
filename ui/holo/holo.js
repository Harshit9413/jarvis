// Hand-Controlled Hologram: the controller. Loaded lazily by the control screen the first time Hologram Mode is turned on,
// so Jarvis starts normally and the camera is never touched until asked.
//
//   webcam --> MediaPipe Hand Landmarker (in this browser, local) --> gestures.js --> this file --> scene.js (Three.js)
//
// Nothing here is sent anywhere: video frames never leave the page. Jarvis's AI can only send the NAMED commands handled
// in command() below; it never supplies code.
import { createTracker } from "/holo/gestures.js";
import { createScene } from "/holo/scene.js";
import { coverMap, rotateOnScreen } from "/holo/pose.js";
import { FilesetResolver, HandLandmarker } from "/holo/vendor/mediapipe/vision_bundle.mjs";

const MAX_GLB_BYTES = 30 * 1024 * 1024;
const SCALE_MIN = 0.35, SCALE_MAX = 3.5;
const BASE_SIZE = 1.2;     // the object starts about 1.2 hand-sizes across, leaving room to zoom in
const ROT_GAIN = 6;        // radians of rotation per full-width hand movement while pinching
const THUMB_DWELL_MS = 300;    // a thumb pose must be held this long (gesture time) before it starts zooming
const THUMB_RATE = 0.8;        // zoom speed while a thumb is up or down: e^0.8 = about 2.2x per second
const HIDDEN_EXIT_MS = 30000;  // a tab that stays hidden this long leaves hologram mode, so the camera isn't left running
const EXIT_FIST_MS = 2500;  // a fist held this long (gesture time) leaves hologram mode; 0.7 s of it only hides the hologram
const NUDGE = 0.08;        // "move left/right/up/down": a fraction of the screen
const ADJUST = new Set(["rotate", "stop_rotating", "zoom_in", "zoom_out", "reset", "move_left", "move_right", "move_up", "move_down", "center"]);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const START_Q = rotateOnScreen(rotateOnScreen([0, 0, 0, 1], 0, 0.2, 0), 0.6, 0, 0);   // turned a little toward the viewer

const HELP = [
  ["OPEN PALM", "show the hologram above your palm"],
  ["MOVE HAND", "the hologram follows your palm"],
  ["PINCH", "thumb + index: grab it, then move to rotate"],
  ["THUMB UP / DOWN", "one hand: fist with the thumb up zooms in, thumb down zooms out"],
  ["TWO HANDS", "show both palms, then spread apart to zoom in, bring closer to zoom out"],
  ["MOUSE WHEEL or + / -", "zoom without hands (0 resets)"],
  ["FIST (hold)", "hide it; keep holding a few seconds to exit"],
  ["VOICE", "“Jarvis, show Earth”, “rotate the model”, “zoom in”, “reset”, “close hologram mode”"],
  ["D", "diagnostic overlay: landmarks, coordinates, confidence, FPS, object transform"],
];
// MediaPipe's 21-landmark hand skeleton: thumb, index, middle, ring, pinky, palm
const BONES = [[0, 1], [1, 2], [2, 3], [3, 4], [0, 5], [5, 6], [6, 7], [7, 8], [9, 10], [10, 11], [11, 12],
  [13, 14], [14, 15], [15, 16], [0, 17], [17, 18], [18, 19], [19, 20], [5, 9], [9, 13], [13, 17]];
const f3 = (v) => (Number.isFinite(v) ? v.toFixed(3) : "--");

export function describeCameraError(error) {
  const name = error && error.name;
  if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia)
    return "The browser only allows the camera on this computer's own address. Open Jarvis at http://127.0.0.1:8765 (not a network address).";
  if (name === "NotAllowedError" || name === "SecurityError")
    return "Camera permission was denied. Click the camera icon in the address bar, allow it, then press RETRY.";
  if (name === "NotFoundError" || name === "OverconstrainedError")
    return "No webcam found. Connect one, then press RETRY.";
  if (name === "NotReadableError" || name === "AbortError")
    return "The camera is busy or blocked (another app may be using it). Close that app, then press RETRY.";
  return `The camera could not start (${(error && error.message) || name || "unknown error"}).`;
}

export function createHologramApp({ api, log = (text) => console.warn(text) } = {}) {
  let root = null, video = null, canvas = null, ui = {};
  let stream = null, landmarker = null, tracker = null, scene = null, raf = 0, observers = [], listeners = [];
  let gestureClock = 0, lastDetectAt = 0, lastRender = 0, fistFor = 0, thumbFor = 0, thumbDir = 0;
  let isOpen = false, session = 0, lastTick = 0, lastVideoTime = -1, detectFailures = 0, trackerAspect = 0;
  let pendingModel = null, userModels = [], hiddenTimer = 0, noticeTimer = 0;
  const s = { camera: "off", hands: 0, fps: 0, zoom: 100, gesture: "NONE", model: "sphere", modelId: "sphere", shown: true, grabbed: false, error: "", loading: "" };
  const obj = { x: 0.5, y: 0.42, size: 0.3, q: START_Q };   // what is drawn (scene.js eases between frames)
  const goal = { x: 0.5, y: 0.42, size: 0.3 };                                   // where it wants to be
  const state_events = [];
  const stats = { frames: 0, misses: 0, detectMs: 0, fps: 0 };   // how fast and how steady the hand tracking is
  let userScale = 1, baseScale = 1, offX = 0, offY = 0, autoRotate = false, anchor = null, handVisible = false;
  let diagOn = /[?&]holodebug=1\b/.test(location.search), diagInfo = null;

  // ---------- page ----------
  function build() {
    if (!document.querySelector('link[data-holo-css]')) {
      const link = Object.assign(document.createElement("link"), { rel: "stylesheet", href: "/holo/holo.css" });
      link.dataset.holoCss = "1";
      document.head.append(link);
    }
    root = document.createElement("div");
    root.id = "holo";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-label", "Hand-controlled hologram");
    root.innerHTML = `
      <video playsinline muted></video>
      <div class="holo-tint"></div>
      <canvas></canvas>
      <canvas class="holo-diag" data-diag hidden></canvas>
      <pre class="holo-diag-text" data-diag-text hidden></pre>
      <div class="holo-frame"></div>
      <div class="holo-top">
        <div class="holo-status" aria-live="polite">
          <span>CAMERA <b data-s="camera">OFF</b></span><span>HAND TRACKING <b data-s="hands">0</b></span>
          <span>GESTURE <b data-s="gesture">NONE</b></span><span>ZOOM <b data-s="zoom">100%</b></span><span>TRACKING <b data-s="fps">--</b></span><span>MODEL <b data-s="model">SPHERE</b></span>
          <span>JARVIS <b data-s="jarvis">ONLINE</b></span>
        </div>
        <button type="button" data-exit title="Leave hologram mode (Esc)">EXIT HOLOGRAM</button>
      </div>
      <div class="holo-message" data-message hidden>
        <p data-message-text></p>
        <div><button type="button" data-retry>RETRY</button><button type="button" data-exit>EXIT</button></div>
      </div>
      <div class="holo-hint" data-hint>Show your open palm to the camera</div>
      <div class="holo-help"><h3>CONTROLS</h3>${HELP.map(([k, v]) => `<div><b>${k}</b> ${v}</div>`).join("")}</div>
      <div class="holo-notice" data-notice role="status"></div>
      <div class="holo-caption" data-caption></div>
      <div class="holo-models" data-models></div>
      <input type="file" accept=".glb,model/gltf-binary" hidden data-file>`;
    document.body.append(root);
    video = root.querySelector("video");
    canvas = root.querySelector("canvas");
    for (const el of root.querySelectorAll("[data-s]")) ui[el.dataset.s] = el;
    for (const key of ["message", "message-text", "hint", "caption", "notice", "models", "file", "diag", "diag-text"]) ui[key] = root.querySelector(`[data-${key}]`);
    for (const el of root.querySelectorAll("[data-exit]")) el.onclick = close;
    root.querySelector("[data-retry]").onclick = () => { close(); open_(); };
    ui.file.onchange = async () => {
      const file = ui.file.files[0];
      ui.file.value = "";
      if (file) await loadFile(file);
    };
    on(window, "keydown", (e) => { if (e.key === "Escape" && isOpen) close(); });
    on(window, "resize", resize);
    on(root, "wheel", (e) => { e.preventDefault(); setZoom(userScale * Math.exp(-e.deltaY / 400)); }, { passive: false });
    on(window, "keydown", (e) => {   // + / - / 0 zoom without hands
      if (!isOpen || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "+" || e.key === "=") setZoom(userScale * 1.25);
      else if (e.key === "-" || e.key === "_") setZoom(userScale / 1.25);
      else if (e.key === "0") setZoom(1);
      else if (e.key === "d" || e.key === "D") setDiag(!diagOn);
    });
    setDiag(diagOn);
    on(document, "visibilitychange", () => {
      lastVideoTime = -1;
      clearTimeout(hiddenTimer);
      if (document.hidden) hiddenTimer = setTimeout(() => { if (isOpen && document.hidden) close(); }, HIDDEN_EXIT_MS);
    });
    mirrorPage();
  }

  // a message about models or the 3D scene: its own line, kept for 8 seconds (the caption below is rewritten by the voice loop)
  function notify(text) {
    if (!ui.notice) return;
    ui.notice.textContent = text;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { if (ui.notice) ui.notice.textContent = ""; }, 8000);
  }

  function on(target, type, fn, options) {
    target.addEventListener(type, fn, options);
    listeners.push(() => target.removeEventListener(type, fn, options));
  }

  // the existing voice loop keeps running underneath: show what it heard and what Jarvis said
  function mirrorPage() {
    const watch = (id, fn) => {
      const el = document.getElementById(id);
      if (!el) return;
      const obs = new MutationObserver(fn);
      obs.observe(el, { childList: true, characterData: true, subtree: true });
      observers.push(obs);
      fn();
    };
    watch("heard", () => { ui.caption.textContent = document.getElementById("heard").textContent; });
    watch("status", () => { ui.jarvis.textContent = document.getElementById("status").textContent; });
    watch("chat", () => {
      const last = [...document.querySelectorAll("#chat .msg.jarvis .body")].pop();
      if (last && last.textContent) ui.caption.textContent = `JARVIS: ${last.textContent}`;
    });
  }

  let painted = "";
  function paint() {
    if (!root) return;
    const key = JSON.stringify([s, handVisible]);   // tick() calls this every frame: only touch the page when something changed
    if (key === painted) return;
    painted = key;
    ui.camera.textContent = s.camera.toUpperCase();
    ui.hands.textContent = s.camera === "on" ? String(s.hands) : "0";
    ui.gesture.textContent = s.gesture;
    ui.zoom.textContent = `${s.zoom}%`;
    ui.fps.textContent = s.fps ? `${s.fps} FPS` : "--";
    ui.model.textContent = (s.loading ? `${s.loading}…` : s.model).toUpperCase();
    root.dataset.camera = s.camera;
    root.dataset.hands = String(s.hands);
    ui.hint.hidden = !(s.camera === "on" && !s.error && !s.loading && (!handVisible || !s.shown));
    ui.hint.textContent = !s.shown ? "Hidden. Show your open palm to bring it back" : "Show your open palm to the camera";
    ui.message.hidden = !s.error;
    ui["message-text"].textContent = s.error;
  }

  function releaseCamera() {
    stop(stream);
    stream = null;
    if (video) { video.pause(); video.srcObject = null; }
  }

  function fail(text) {   // the overlay stays up to explain, but the camera is off
    s.error = text;
    s.camera = "error";
    releaseCamera();
    paint();
  }

  // ---------- models ----------
  async function refreshModels() {
    ui.models.replaceChildren();
    const chip = (id, label) => {
      const b = Object.assign(document.createElement("button"), { type: "button", textContent: label });
      b.dataset.id = id;
      b.classList.toggle("on", id === s.modelId);
      b.onclick = () => selectModel(id);
      ui.models.append(b);
    };
    for (const m of scene.models) chip(m.id, m.label);
    try {
      userModels = api ? (await api("/api/holo/models")).user || [] : [];
    } catch { userModels = []; }
    for (const m of userModels) chip(m.id, m.label);
    const load = Object.assign(document.createElement("button"), { type: "button", textContent: "LOAD .GLB…", className: "load" });
    load.onclick = () => ui.file.click();
    ui.models.append(load);
  }

  function markModel() {
    for (const b of ui.models.querySelectorAll("button[data-id]")) b.classList.toggle("on", b.dataset.id === s.modelId);
  }

  // model changes run one after another, in the order asked: "show Earth" must never be overwritten by an older request
  let modelQueue = Promise.resolve();
  function selectModel(id) {
    if (!scene) { pendingModel = id; return Promise.resolve(); }
    modelQueue = modelQueue.then(() => loadModel(id));
    return modelQueue;
  }

  async function loadModel(id) {
    const mine = session;
    s.loading = "loading model"; paint();
    try {
      const known = userModels.find((m) => m.id === id);
      if (known) {
        const res = await fetch(known.url, { credentials: "same-origin" });
        if (!res.ok) throw new Error(`could not load ${known.label} (HTTP ${res.status})`);
        const bytes = await res.arrayBuffer();
        if (bytes.byteLength > MAX_GLB_BYTES) throw new Error("that model file is too large (30 MB at most)");
        if (mine !== session) return;
        id = await scene.loadGLB(bytes, known.label);
      } else {
        await scene.setModel(id);
      }
      if (mine !== session) return;
      s.model = id.replace(/^user:/, ""); s.modelId = id;
      markModel();
      notify(`Model: ${s.model}`);
    } catch (e) {
      if (mine === session) notify(`Could not show that model: ${e.message || e}`);
    } finally {
      if (mine === session) { s.loading = landmarker ? "" : "loading hand tracking"; paint(); }   // hand tracking may still be loading
    }
  }

  async function loadFile(file) {
    if (!/\.glb$/i.test(file.name)) { notify("Only .glb files can be loaded."); return; }
    if (file.size > MAX_GLB_BYTES) { notify("That file is too large (30 MB at most)."); return; }
    const mine = session;
    s.loading = "validating model"; paint();
    try {
      const label = file.name.replace(/\.glb$/i, "").replace(/[^\w -]/g, "").slice(0, 40) || "model";
      const id = await scene.loadGLB(await file.arrayBuffer(), label);   // validated inside; never uploaded anywhere
      if (mine !== session) return;
      s.model = id.replace(/^user:/, ""); s.modelId = id;
      const b = Object.assign(document.createElement("button"), { type: "button", textContent: label });
      b.dataset.id = id;
      b.onclick = () => selectModel(id);
      ui.models.insertBefore(b, ui.models.querySelector(".load"));
      markModel();
    } catch (e) {
      if (mine === session) notify(`That model was refused: ${e.message || e}`);
    } finally {
      if (mine === session) { s.loading = ""; paint(); }
    }
  }

  // ---------- camera + tracking ----------
  async function loadLandmarker() {
    const files = await FilesetResolver.forVisionTasks("/holo/vendor/mediapipe/wasm");
    const options = (delegate) => ({
      baseOptions: { modelAssetPath: "/holo/vendor/hand_landmarker.task", delegate },
      runningMode: "VIDEO", numHands: 2,
      minHandDetectionConfidence: 0.5, minHandPresenceConfidence: 0.5, minTrackingConfidence: 0.5,
    });
    try { return await HandLandmarker.createFromOptions(files, options("GPU")); }
    catch { return HandLandmarker.createFromOptions(files, options("CPU")); }   // no usable GPU: slower but works
  }

  async function open_() {
    if (isOpen) return;
    isOpen = true;
    const mine = ++session;
    s.error = ""; s.camera = "starting"; s.hands = 0; s.fps = 0; s.zoom = 100; userScale = baseScale = 1; s.gesture = "NONE"; s.shown = true; s.grabbed = false; s.loading = "";
    modelQueue = Promise.resolve(); autoRotate = false; offX = offY = 0; Object.assign(obj, { x: 0.5, y: 0.42, size: 0.3, q: START_Q });
    Object.assign(goal, { x: 0.5, y: 0.42, size: 0.3 }); s.model = s.modelId = "sphere"; handVisible = false; detectFailures = 0; gestureClock = 0; lastDetectAt = 0; lastRender = 0; fistFor = 0; thumbFor = 0; thumbDir = 0; lastVideoTime = -1; trackerAspect = 0;
    build();
    root.classList.add("show");
    paint();
    try {
      if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error("insecure");
      const media = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false });
      if (mine !== session) return stop(media);   // closed (or reopened) while the camera was starting: don't keep it
      stream = media;
      video.srcObject = stream;
      await video.play();
      if (mine !== session) return;
      s.camera = "on"; paint();
    } catch (e) {
      if (mine === session) fail(describeCameraError(e));
      return;
    }
    try {
      scene = await createScene({ canvas, onError: (e) => { if (mine === session) notify(`3D problem: ${e.message || e}`); } });
      if (mine !== session) { scene.dispose(); scene = null; return; }
      resize();
      await refreshModels();
      const first = pendingModel || "sphere";   // the glowing sphere unless Jarvis was asked to show something specific
      pendingModel = null;
      selectModel(first);
      s.loading = "loading hand tracking"; paint();
      const model = await loadLandmarker();
      if (mine !== session) { model.close(); return; }
      landmarker = model;
      s.loading = ""; paint();
    } catch (e) {
      if (mine === session) fail(`Hologram could not start: ${e.message || e}`);
      return;
    }
    lastTick = performance.now();
    raf = requestAnimationFrame(tick);
  }
  const stop = (media) => media && media.getTracks().forEach((t) => t.stop());

  function close() {
    if (!isOpen) return;
    isOpen = false;
    session++;
    clearTimeout(hiddenTimer);
    clearTimeout(noticeTimer);
    pendingModel = null;
    cancelAnimationFrame(raf);
    raf = 0;
    stop(stream); stream = null;
    if (video) { video.pause(); video.srcObject = null; }
    try { landmarker && landmarker.close(); } catch { /* already closed */ }
    landmarker = null; tracker = null;
    try { scene && scene.dispose(); } catch { /* already disposed */ }
    scene = null;
    for (const undo of listeners) undo();
    for (const obs of observers) obs.disconnect();
    listeners = []; observers = [];
    root && root.remove();
    root = video = canvas = null; ui = {};
    s.camera = "off"; s.hands = 0; s.gesture = "NONE"; s.error = ""; s.loading = "";
  }

  function resize() {
    if (!root || !scene) return;
    scene.resize(root.clientWidth, root.clientHeight, window.devicePixelRatio || 1);
  }

  // ---------- gestures -> object ----------
  function onEvent(event) {
    (state_events.push(event.type), state_events.length > 40 && state_events.shift());   // the last few, for the tests
    if (event.type === "open_palm_start") s.shown = true;
    else if (event.type === "fist_hold") s.shown = false;
    else if (event.type === "pinch_start") s.grabbed = true;
    else if (event.type === "pinch_end") s.grabbed = false;
    else if (event.type === "two_hand_start" || event.type === "two_hand_end") baseScale = userScale;
  }

  function handleFrame(frame, step = 0, realDt = step) {
    for (const event of frame.events) { onEvent(event); if (!isOpen) return; }
    s.hands = frame.hands;
    const p = frame.primary;
    fistFor = p && p.pose === "fist" ? fistFor + step : 0;
    if (fistFor >= EXIT_FIST_MS) return close();   // still holding the fist: back to normal Jarvis
    handVisible = Boolean(p);
    if (!p) s.grabbed = false;
    const thumb = p ? (p.pose === "thumb_up" ? 1 : p.pose === "thumb_down" ? -1 : 0) : 0;   // one-hand zoom
    thumbFor = thumb && thumb === thumbDir ? thumbFor + step : 0;
    thumbDir = thumb;
    if (thumb && thumbFor >= THUMB_DWELL_MS) setZoom(userScale * Math.exp(thumb * THUMB_RATE * Math.min(400, realDt) / 1000));
    if (frame.zoom) { userScale = clamp(baseScale * frame.zoom.ratio, SCALE_MIN, SCALE_MAX); s.zoom = Math.round(userScale * 100); }
    if (p && frame.grab) {   // about the SCREEN axes; mirrored: image-right is screen-left, an image-clockwise twist is screen-counter-clockwise
      obj.q = rotateOnScreen(obj.q, -frame.grab.dx * ROT_GAIN, frame.grab.dy * ROT_GAIN, frame.grab.droll);
    }
    s.gesture = frame.zoom ? "TWO-HAND ZOOM" : !p ? "NONE" : thumb > 0 ? "THUMB UP · ZOOM IN" : thumb < 0 ? "THUMB DOWN · ZOOM OUT" : p.pinch ? "PINCH · GRAB" : p.pose === "open" ? "OPEN PALM" : p.pose === "fist" ? "FIST" : "HAND";
    if (p) {
      const m = coverMap(root.clientWidth, root.clientHeight, video.videoWidth || 16, video.videoHeight || 9), palm = m.point(p.palm.x, p.palm.y), hand = m.length(p.size);
      goal.size = clamp(hand * BASE_SIZE * userScale, 0.08, 0.94);   // never bigger than the screen height
      const half = goal.size / 2, halfX = half * root.clientHeight / root.clientWidth;   // size is a fraction of the HEIGHT
      goal.x = clamp(palm.x + offX, halfX + 0.02, 0.98 - halfX);   // keep the whole object on screen, even near an edge
      goal.y = clamp(palm.y - hand * 1.15 - goal.size * 0.15 + offY, half + 0.03, 0.97 - half);   // floats above the palm
      anchor = { x: palm.x, y: palm.y, size: hand };
    }
  }

  // ---------- diagnostic overlay (D key, or ?holodebug=1) ----------
  function setDiag(on) {
    diagOn = on;
    if (!root) return;
    ui.diag.hidden = ui["diag-text"].hidden = !on;
    if (!on) diagInfo = null;
  }

  // Raw landmarks go through the same coverMap as the hologram, so a skeleton that sits on the hand in the video
  // proves the mirror + crop mapping. Cyan ring = smoothed primary palm (the anchor), amber dot = pinch point.
  function drawDiag(result, frame) {
    const cw = root.clientWidth, ch = root.clientHeight, dpr = window.devicePixelRatio || 1, c = ui.diag;
    if (c.width !== Math.round(cw * dpr) || c.height !== Math.round(ch * dpr)) { c.width = Math.round(cw * dpr); c.height = Math.round(ch * dpr); }
    const g = c.getContext("2d"), m = coverMap(cw, ch, video.videoWidth || 16, video.videoHeight || 9);
    const px = (pt) => [pt.x * cw, pt.y * ch];
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, cw, ch);
    g.lineWidth = 2; g.font = "12px monospace";
    const hands = (result.landmarks || []).map((lm, i) => {
      const pts = lm.map((l) => px(m.point(l.x, l.y)));
      g.strokeStyle = "rgba(93,255,176,.8)"; g.beginPath();
      for (const [a, b] of BONES) { g.moveTo(...pts[a]); g.lineTo(...pts[b]); }
      g.stroke();
      g.fillStyle = "#fff";
      for (const [x, y] of pts) g.fillRect(x - 2, y - 2, 4, 4);
      const cat = ((result.handedness || result.handednesses || [])[i] || [])[0] || {};
      const label = `${cat.categoryName || "?"} ${f3(cat.score)}`;
      g.fillText(label, pts[0][0] + 6, pts[0][1] + 16);
      return { label: cat.categoryName || null, score: cat.score ?? null, wrist: { x: lm[0].x, y: lm[0].y, z: lm[0].z }, wristScreen: m.point(lm[0].x, lm[0].y) };
    });
    const p = frame.primary;
    let palmScreen = null;
    if (p) {
      palmScreen = m.point(p.palm.x, p.palm.y);
      const [x, y] = px(palmScreen), r = m.length(p.size) * ch * 0.5;
      g.strokeStyle = p.stale ? "rgba(255,181,71,.9)" : "#4fd8ff"; g.beginPath(); g.arc(x, y, r, 0, Math.PI * 2); g.stroke();
      g.fillStyle = "#ffb547"; const [qx, qy] = px(m.point(p.pinchPoint.x, p.pinchPoint.y)); g.fillRect(qx - 4, qy - 4, 8, 8);
    }
    const [ox, oy] = [obj.x * cw, obj.y * ch], half = obj.size * ch / 2;
    g.strokeStyle = "rgba(255,93,108,.8)"; g.strokeRect(ox - half, oy - half, half * 2, half * 2);
    diagInfo = { hands, palmScreen, primary: p ? { palm: p.palm, size: p.size, roll: p.roll, pose: p.pose, pinch: p.pinch, stale: p.stale } : null, object: { ...obj } };
    ui["diag-text"].textContent = [
      `FPS ${s.fps}  detect ${stats.detectMs.toFixed(1)} ms  frames ${stats.frames}  misses ${stats.misses}  video ${video.videoWidth}x${video.videoHeight}`,
      `hands ${frame.hands}  gesture ${s.gesture}  grabbed ${s.grabbed}  shown ${s.shown}  events ${frame.events.map((e) => e.type).join(",") || "-"}`,
      ...hands.map((h, i) => `hand ${i}: ${h.label} conf ${f3(h.score)}  wrist img (${f3(h.wrist.x)}, ${f3(h.wrist.y)}, z ${f3(h.wrist.z)}) -> screen (${f3(h.wristScreen.x)}, ${f3(h.wristScreen.y)})`),
      p ? `primary: pose ${p.pose} pinch ${p.pinch} stale ${p.stale}  palm img (${f3(p.palm.x)}, ${f3(p.palm.y)}) -> screen (${f3(palmScreen.x)}, ${f3(palmScreen.y)})  size ${f3(p.size)}  roll ${(p.roll * 180 / Math.PI).toFixed(1)}°`
        : "primary: none",
      frame.zoom ? `two-hand zoom ratio ${f3(frame.zoom.ratio)}  distance ${f3(frame.zoom.distance)}` : "two-hand zoom: off",
      `object: screen (${f3(obj.x)}, ${f3(obj.y)})  size ${f3(obj.size)}  zoom ${s.zoom}%  quat [${obj.q.map(f3).join(", ")}]`,
    ].join("\n");
  }

  function tick(now) {
    raf = requestAnimationFrame(tick);
    const dt = Math.max(0, Math.min(0.1, (now - lastTick) / 1000));   // never negative: the first animation frame can predate lastTick
    lastTick = now;
    if (landmarker && video.readyState >= 2 && video.currentTime !== lastVideoTime) {
      lastVideoTime = video.currentTime;
      const aspect = video.videoWidth / video.videoHeight;
      if (!tracker || Math.abs(aspect - trackerAspect) > 0.01) { tracker = createTracker({ aspect }); trackerAspect = aspect; }
      try {
        // The gesture logic counts time in FRAME steps (at most 100 ms each), not wall-clock: on a slow computer
        // (say 3 frames a second) a hand is not "lost" between two frames and a fist can still be held.
        const gap = lastDetectAt ? now - lastDetectAt : 0;
        const step = Math.min(100, gap || 33);
        gestureClock += step;
        if (gap) { stats.fps += (1000 / gap - stats.fps) * 0.2; s.fps = Math.round(stats.fps); }
        lastDetectAt = now;
        const began = performance.now();
        const result = landmarker.detectForVideo(video, now);
        stats.frames++;
        stats.detectMs += (performance.now() - began - stats.detectMs) * 0.1;   // smoothed inference time
        if (!(result.landmarks || []).length) stats.misses++;
        detectFailures = 0;
        const frame = tracker.update((result.landmarks || []).map((landmarks) => ({ landmarks })), gestureClock);
        handleFrame(frame, step, gap || step);
        if (!isOpen) return;
        if (diagOn) drawDiag(result, frame);
      } catch (e) {
        if (++detectFailures === 10) { fail(`Hand tracking stopped (${e.message || e}). Press RETRY.`); return; }
      }
    }
    Object.assign(obj, goal);   // no easing here: the One Euro filter smooths and scene.js eases; a second stage only adds lag
    if (!s.grabbed) obj.q = rotateOnScreen(obj.q, dt * (autoRotate ? 1.4 : 0.25), 0, 0);
    const visible = s.shown && handVisible && !s.error;
    scene.setPose({
      object: { x: obj.x, y: obj.y, size: obj.size, q: obj.q },
      anchor: visible ? anchor : null, grabbed: s.grabbed, visible,
    });
    if (stats.detectMs < 40 || now - lastRender > 33) { lastRender = now; scene.render(now / 1000); }   // slow tracking: draw less often
    paint();
  }

  // ---------- commands from Jarvis's AI (fixed names only) ----------
  function setZoom(value) {
    userScale = baseScale = clamp(value, SCALE_MIN, SCALE_MAX);
    s.zoom = Math.round(userScale * 100);
  }

  function adjust(action) {
    if (!ADJUST.has(action)) return;
    if (action === "rotate") autoRotate = true;
    else if (action === "stop_rotating") autoRotate = false;
    else if (action === "zoom_in") setZoom(userScale * 1.25);
    else if (action === "zoom_out") setZoom(userScale / 1.25);
    else if (action === "move_left") offX -= NUDGE;
    else if (action === "move_right") offX += NUDGE;
    else if (action === "move_up") offY -= NUDGE;
    else if (action === "move_down") offY += NUDGE;
    else if (action === "center") offX = offY = 0;
    else if (action === "reset") { setZoom(1); offX = offY = 0; autoRotate = false; obj.q = START_Q; }
  }

  function command(cmd) {
    if (!cmd || typeof cmd !== "object") return;
    if (cmd.cmd === "mode") { cmd.on === true ? open_() : cmd.on === false && close(); }
    else if (cmd.cmd === "show" && typeof cmd.model === "string") {
      if (!isOpen) { pendingModel = cmd.model; open_(); } else selectModel(cmd.model);
    } else if (cmd.cmd === "adjust" && typeof cmd.action === "string") {
      if (isOpen) adjust(cmd.action); else log("Hologram mode is off. Say “activate hologram mode” first.");
    }
  }

  const app = {
    open: open_, close, command,
    toggle: () => (isOpen ? close() : open_()),
    isOpen: () => isOpen,
    // a snapshot for the self-check and the tests
    state: () => ({ open: isOpen, ...s, events: [...state_events], stats: { ...stats }, userScale, autoRotate, offX, offY, obj: { ...obj }, diag: diagOn, diagInfo, sceneModel: scene && scene.state ? scene.state() : null }),
    _frame: (frame) => handleFrame(frame),   // lets tests drive the object with synthetic gestures
  };
  window.__holo = app;
  return app;
}

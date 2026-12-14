// Hand-gesture logic for Hologram Mode: MediaPipe landmarks -> stable, de-jittered gestures.
// Plain ES module: no imports, no DOM, no timers. Time comes in as an argument (nowMs), so it runs
// unchanged in Node (tests) and the browser. All state lives in the tracker object.
//
//   const tracker = createTracker({ aspect: video.videoWidth / video.videoHeight });
//   const frame = tracker.update(result.landmarks.map(landmarks => ({ landmarks })), performance.now());
//
// Geometry: every distance is measured in "height units" (x * aspect, y), so a physical gesture
// classifies the same at 16:9 and 4:3. Landmarks are NOT mirrored; roll is clockwise-positive.

const TAU = Math.PI * 2;
const HYST = {                       // [enter, exit]; enter is stricter than exit
  finger: [0.25, 0.10],              // (tip-wrist) - (pip-wrist), / hand size: extended when above
  thumb: [0.12, 0.04],               // (tip-pinkyMCP) - (ip-pinkyMCP), / hand size: extended when above
  fist: [0.95, 1.15],                // farthest fingertip from palm centre, / size: tight when below
  curl3: [0.70, 0.90],               // same for middle/ring/pinky: "others curled" (blocks a pinch)
  pinch: [0.28, 0.42],               // |tip4 - tip8| / size: pinched when below
  thumbDir: [0.40, 0.22],            // how far the thumb tip is above (up) or below (down) its base joint, / size
};
const T = { openMs: 200, fistMs: 700, fistCooldownMs: 1500, flipMs: 80, pinchCooldownMs: 150, maxGapMs: 1000 };
const wrapPi = a => { a = (a + Math.PI) % TAU; return (a < 0 ? a + TAU : a) - Math.PI; };  // [-pi, pi)
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const above = (on, v, [enter, exit]) => (on ? v > exit : v > enter);   // hysteresis, high = on
const below = (on, v, [enter, exit]) => (on ? v < exit : v < enter);   // hysteresis, low = on

// ---- One Euro filter (Casiez et al.). `scale` converts the value to ~"percent of frame" so that
// beta (speed -> cutoff) means the same for positions, sizes and angles. `angular` unwraps at +-pi.
const alpha = (fc, dt) => 1 / (1 + 1 / (TAU * fc * dt));
function makeFilter(scale, angular = false) { return { scale, angular, t: null, x: 0, raw: 0, dx: 0 }; }
function smooth(f, v, t, cfg) {
  if (f.t === null || t - f.t > T.maxGapMs) { f.x = f.raw = v; f.dx = 0; f.t = t; return f.x; }
  const dt = (t - f.t) / 1000;
  if (!(dt > 0)) return f.x;                                   // same / backwards timestamp: hold
  if (f.angular) v = f.raw + wrapPi(v - f.raw);                // continue through +-pi without a jump
  f.dx += alpha(cfg.dCutoff, dt) * ((v - f.raw) / dt - f.dx);
  f.x += alpha(cfg.minCutoff + cfg.beta * Math.abs(f.dx) * f.scale, dt) * (v - f.x);
  f.raw = v; f.t = t;
  return f.x;
}

// ---- per-frame measurements from one hand's 21 landmarks; null if the hand is unusable ----
function measure(hand, aspect) {
  try {
    const lm = Array.isArray(hand) ? hand : hand && hand.landmarks;
    if (!Array.isArray(lm) || lm.length !== 21) return null;
    const p = [];
    for (const l of lm) {
      if (!l || !Number.isFinite(l.x) || !Number.isFinite(l.y)) return null;   // strict: no string coercion
      p.push({ x: l.x * aspect, y: l.y });
    }
    const d = (a, b) => Math.hypot(p[a].x - p[b].x, p[a].y - p[b].y);
    // Tilting the palm away shortens wrist->middle-MCP on screen; turning it sideways narrows index->pinky MCP.
    // Real hands measure length/width 1.22-1.28, so x1.2 leaves a flat palm at its length and a tilted one stable.
    const size = Math.max(d(0, 9), 1.2 * d(5, 17));
    if (!(size > 1e-4)) return null;
    const palm = { x: 0, y: 0 };
    for (const i of [0, 5, 9, 13, 17]) { palm.x += p[i].x / 5; palm.y += p[i].y / 5; }
    const toPalm = i => Math.hypot(p[i].x - palm.x, p[i].y - palm.y) / size;
    return {
      palm, size,
      roll: Math.atan2(p[9].x - p[0].x, p[0].y - p[9].y),         // 0 = fingers up, clockwise +
      ext: [(d(4, 17) - d(3, 17)) / size, ...[6, 10, 14, 18].map(i => (d(i + 2, 0) - d(i, 0)) / size)],
      tips: [8, 12, 16, 20].map(toPalm),
      thumbUp: (p[2].y - p[4].y) / size,                          // > 0: thumb tip above its base joint (y grows downward)
      ratio: d(4, 8) / size,
      pinchPt: { x: (p[4].x + p[8].x) / 2, y: (p[4].y + p[8].y) / 2 },
    };
  } catch { return null; }
}

/**
 * Options: aspect (video width/height), lossMs (how long a vanished hand stays counted, stale),
 * handoverMs (a stale primary yields to a live second hand after this long), minCutoff/beta/dCutoff
 * (One Euro smoothing; lower minCutoff = smoother but laggier, higher beta = less lag when moving fast).
 */
export function createTracker(opts) {
  const o = opts || {};
  const aspect = o.aspect > 0 && Number.isFinite(o.aspect) ? o.aspect : 16 / 9;
  const lossMs = Number.isFinite(o.lossMs) ? o.lossMs : 200;
  const handoverMs = Number.isFinite(o.handoverMs) ? o.handoverMs : 400;
  const cfg = {
    minCutoff: Number.isFinite(o.minCutoff) ? o.minCutoff : 1.2,
    beta: Number.isFinite(o.beta) ? o.beta : 0.02,
    dCutoff: Number.isFinite(o.dCutoff) ? o.dCutoff : 1,
  };
  const DEG = 180 / Math.PI;

  let tracks, primary, t, twoHand, zoomF, zoomRef, grabPrev, lastFist;

  function reset() {
    tracks = []; primary = null; t = null; twoHand = false; zoomF = null; zoomRef = null;
    grabPrev = null; lastFist = -Infinity;
  }
  reset();

  const newTrack = (m) => ({
    raw: m.palm, lastSeen: t, out: null,
    f: { x: makeFilter(100), y: makeFilter(100), size: makeFilter(100), roll: makeFilter(DEG, true),
      px: makeFilter(100), py: makeFilter(100) },
    ext: [false, false, false, false, false], fist: false, curl3: false, thumbUp: false, thumbDown: false,
    pinch: false, lastFlip: -Infinity, lastEnd: -Infinity,
    openSince: null, openFired: false, fistSince: null, fistFired: false, rollU: 0,
  });

  function update(hands, nowMs) {
    const events = [];
    const emit = type => events.push({ type, t });
    t = Number.isFinite(nowMs) ? Math.max(nowMs, t === null ? nowMs : t) : (t === null ? 0 : t);

    // A new primary starts clean: no inherited pinch (it re-pinches normally), fresh hold timers.
    function setPrimary(next) {
      if (primary && primary.pinch) emit('pinch_end');
      primary = next; grabPrev = null;
      if (next) {
        if (next.pinch) { next.pinch = false; next.lastEnd = next.lastFlip = t; }
        next.openSince = next.fistSince = null; next.openFired = next.fistFired = false;
      }
    }

    // 1. drop hands gone for longer than lossMs (before matching, so a late return is a fresh hand)
    const gone = tracks.filter(k => t - k.lastSeen > lossMs);
    if (gone.length) {
      tracks = tracks.filter(k => !gone.includes(k));
      if (primary && gone.includes(primary)) setPrimary(null);
      if (!tracks.length) emit('hands_lost');
    }

    // 2. valid detections; match each to the nearest known palm (greedy, so array order is irrelevant)
    const dets = [];
    if (Array.isArray(hands)) for (const h of hands) { const m = measure(h, aspect); if (m) dets.push(m); }
    const pairs = [];
    tracks.forEach((k, i) => dets.forEach((m, j) =>
      pairs.push([Math.hypot(k.raw.x - m.palm.x, k.raw.y - m.palm.y), i, j])));
    pairs.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
    const seen = new Map(), usedDet = new Set();
    for (const [, i, j] of pairs) {
      if (!seen.has(tracks[i]) && !usedDet.has(j)) { seen.set(tracks[i], dets[j]); usedDet.add(j); }
    }
    // unmatched detections claim free slots (max 2 hands: tracked hands win, then array order)
    dets.forEach((m, j) => {
      if (!usedDet.has(j) && tracks.length < 2) { const k = newTrack(m); tracks.push(k); seen.set(k, m); }
    });
    for (const [k] of seen) k.lastSeen = t;

    // 3. primary: keep the same hand while visible; hand over to a live hand once it is gone
    const live = tracks.filter(k => k.lastSeen === t);
    if (!primary) { if (tracks.length) setPrimary(live[0] || tracks[0]); }
    else if (primary.lastSeen !== t && t - primary.lastSeen >= handoverMs && live.length) setPrimary(live[0]);

    // 4. update every live hand (smoothing + hysteresis); only the primary emits events
    for (const [k, m] of seen) {
      const isP = k === primary, F = k.f;
      k.raw = m.palm;
      const px = smooth(F.x, m.palm.x, t, cfg), py = smooth(F.y, m.palm.y, t, cfg);
      const size = smooth(F.size, m.size, t, cfg);
      k.rollU = smooth(F.roll, m.roll, t, cfg);
      const ppx = smooth(F.px, m.pinchPt.x, t, cfg), ppy = smooth(F.py, m.pinchPt.y, t, cfg);

      k.ext = m.ext.map((v, i) => above(k.ext[i], v, i ? HYST.finger : HYST.thumb));
      k.fist = below(k.fist, Math.max(...m.tips), HYST.fist);
      k.curl3 = below(k.curl3, Math.max(m.tips[1], m.tips[2], m.tips[3]), HYST.curl3);
      k.thumbUp = above(k.thumbUp, m.thumbUp, HYST.thumbDir);
      k.thumbDown = above(k.thumbDown, -m.thumbUp, HYST.thumbDir);

      // pinch: hysteresis on the ratio, then debounce (80 ms between flips, 150 ms cooldown after an end)
      const want = !k.curl3 && below(k.pinch, m.ratio, HYST.pinch);
      if (want !== k.pinch && t - k.lastFlip >= T.flipMs && (!want || t - k.lastEnd >= T.pinchCooldownMs)) {
        k.pinch = want; k.lastFlip = t;
        if (!want) k.lastEnd = t;
        if (isP) emit(want ? 'pinch_start' : 'pinch_end');
      }

      const nExt = k.ext.filter(Boolean).length, nFingers = nExt - (k.ext[0] ? 1 : 0);
      const pose = k.pinch && !k.curl3 ? 'pinch'
        : nFingers <= 1 && k.fist && k.ext[0] && k.thumbUp ? 'thumb_up'        // fingers curled, thumb pointing up
        : nFingers <= 1 && k.fist && k.ext[0] && k.thumbDown ? 'thumb_down'    // ...or pointing down
        : nFingers <= 1 && k.fist && !k.ext[0] ? 'fist'   // a thumb sticking out sideways is not a fist
        : nExt >= 4 && !k.pinch ? 'open' : 'other';

      if (pose === 'open') {
        if (k.openSince === null) k.openSince = t;
        if (!k.openFired && t - k.openSince >= T.openMs) { k.openFired = true; if (isP) emit('open_palm_start'); }
      } else { k.openSince = null; k.openFired = false; }
      if (pose === 'fist') {
        if (k.fistSince === null) k.fistSince = t;
        if (!k.fistFired && t - k.fistSince >= T.fistMs) {
          k.fistFired = true;                                  // one try per hold, even if suppressed
          if (isP && t - lastFist >= T.fistCooldownMs) { lastFist = t; emit('fist_hold'); }
        }
      } else { k.fistSince = null; k.fistFired = false; }

      k.out = {
        palm: { x: px / aspect, y: py }, size, roll: wrapPi(k.rollU), pose, fingers: k.ext.slice(),
        pinch: k.pinch, pinchPoint: { x: ppx / aspect, y: ppy }, stale: false,
      };
    }

    // 5. two-hand mode counts stale hands too, so a one-frame dropout does not reset the zoom
    const two = tracks.length === 2;
    if (two && !twoHand) { emit('two_hand_start'); zoomF = makeFilter(100); zoomRef = null; }
    if (!two && twoHand) emit('two_hand_end');
    twoHand = two;
    let zoom = null;
    if (two) {
      const d = smooth(zoomF, Math.hypot(tracks[0].raw.x - tracks[1].raw.x, tracks[0].raw.y - tracks[1].raw.y), t, cfg);
      if (zoomRef === null) zoomRef = Math.max(d, 1e-3);
      zoom = { ratio: clamp(d / zoomRef, 0.2, 5), distance: d };
    }

    // 6. frame
    let p = null, grab = null;
    if (primary && primary.out) {
      const q = primary.out, live1 = primary.lastSeen === t;
      p = { ...q, palm: { ...q.palm }, fingers: q.fingers.slice(), pinchPoint: { ...q.pinchPoint }, stale: !live1 };
      if (live1 && p.pinch) {   // movement of the smoothed palm / roll since the previous pinching frame
        const cur = { x: p.palm.x, y: p.palm.y, roll: primary.rollU };
        grab = grabPrev ? { dx: cur.x - grabPrev.x, dy: cur.y - grabPrev.y, droll: cur.roll - grabPrev.roll }
          : { dx: 0, dy: 0, droll: 0 };
        grabPrev = cur;
      } else grabPrev = null;
    } else grabPrev = null;
    return { hands: tracks.length, primary: p, grab, zoom, events };
  }

  return { update, reset };
}

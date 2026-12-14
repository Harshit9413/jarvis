// Run: cd /home/harshit-jangid/jarvis && node --test tests/holo/gestures.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { createTracker } from '../../ui/holo/gestures.js';

const ASPECT = 16 / 9;
const DT = 33;                       // ~30 fps

// ---------------------------------------------------------------- synthetic hands
// Local template: physical units, +x right, +y UP, wrist-to-middle-MCP = 1, fingers pointing up.
// Rows are [MCP, PIP, DIP, TIP]; "fist" rows are the curled version (tips folded onto the palm).
const FINGERS = [
  { open: [[-0.30, 0.95], [-0.33, 1.40], [-0.35, 1.70], [-0.36, 1.95]], fist: [[-0.30, 0.95], [-0.30, 1.25], [-0.28, 1.05], [-0.22, 0.78]] },
  { open: [[0.00, 1.00], [0.00, 1.50], [0.00, 1.85], [0.00, 2.10]], fist: [[0.00, 1.00], [0.00, 1.30], [0.00, 1.10], [0.02, 0.78]] },
  { open: [[0.28, 0.95], [0.30, 1.42], [0.31, 1.72], [0.32, 1.95]], fist: [[0.28, 0.95], [0.30, 1.25], [0.29, 1.05], [0.27, 0.78]] },
  { open: [[0.52, 0.85], [0.58, 1.20], [0.61, 1.42], [0.63, 1.62]], fist: [[0.52, 0.85], [0.55, 1.05], [0.50, 0.90], [0.44, 0.78]] },
];
const THUMB = {
  open: [[-0.35, 0.25], [-0.62, 0.52], [-0.85, 0.78], [-1.05, 1.00]],
  fist: [[-0.35, 0.25], [-0.50, 0.45], [-0.28, 0.68], [-0.05, 0.84]],   // tucked across the palm, tip beside the index tip
};
const lerp = (a, b, c) => [a[0] + (b[0] - a[0]) * c, a[1] + (b[1] - a[1]) * c];

/**
 * Believable 21-landmark hand in NORMALISED image coords (un-mirrored, y down).
 * center = palm centre, size = wrist->middle-MCP in HEIGHT units, roll = clockwise radians,
 * thumbIndexGap = distance between tips 4 and 8 in hand-size units (pose 'pinch', default 0.05),
 * curl = optional [index, middle, ring, pinky] 0..1 override, aspect = video width/height.
 */
function makeHand({ pose = 'open', center = [0.5, 0.5], size = 0.2, roll = 0, thumbIndexGap, curl, aspect = ASPECT } = {}) {
  const c = curl || (pose === 'fist' ? [1, 1, 1, 1] : [0, 0, 0, 0]);
  const L = new Array(21);
  L[0] = [0, 0];
  THUMB[pose === 'fist' ? 'fist' : 'open'].forEach((p, j) => { L[1 + j] = p; });
  FINGERS.forEach((f, i) => f.open.forEach((p, j) => { L[5 + 4 * i + j] = lerp(p, f.fist[j], c[i]); }));
  if (pose === 'pinch' || thumbIndexGap !== undefined) {           // thumb tip and index tip meet at P
    const g = thumbIndexGap ?? 0.05, P = [-0.62, 1.62];
    L[3] = [-0.80, 1.20]; L[4] = [P[0] - g / 2, P[1]];
    L[6] = [-0.34, 1.40]; L[7] = [-0.48, 1.58]; L[8] = [P[0] + g / 2, P[1]];
  }
  const pc = [0, 5, 9, 13, 17].reduce((a, i) => [a[0] + L[i][0] / 5, a[1] + L[i][1] / 5], [0, 0]);
  const cs = Math.cos(roll), sn = Math.sin(roll);
  return {
    landmarks: L.map(([lx, ly]) => {
      const x = lx - pc[0], y = ly - pc[1];
      return { x: center[0] + size * (x * cs + y * sn) / aspect, y: center[1] + size * (x * sn - y * cs), z: 0 };
    }),
  };
}

// ---------------------------------------------------------------- drivers
const seg = (ms) => Math.max(1, Math.round(ms / DT));
/** play(tracker, [[ms, hands | (i, ms) => hands], ...], t0) -> every frame, each tagged with its time `t`. */
function play(tr, segments, t0 = 0) {
  const frames = [];
  let t = t0;
  for (const [ms, hands] of segments) {
    const n = seg(ms);
    for (let i = 0; i < n; i++, t += DT) {
      frames.push(Object.assign(tr.update(typeof hands === 'function' ? hands(i, i * DT) : hands, t), { t }));
    }
  }
  return frames;
}
const endOf = (frames) => frames.at(-1).t + DT;
const evs = (frames, type) => frames.flatMap((f) => f.events).filter((e) => e.type === type);
const last = (frames) => frames.at(-1);
const near = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg ?? ''} expected ${a} ~ ${b} (tol ${tol})`);
function rng(seed) {                  // deterministic noise in [-1, 1)
  let s = seed >>> 0;
  return () => { s = (s + 0x6d2b79f5) >>> 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t ^= t + Math.imul(t ^ (t >>> 7), 61 | t); return (((t ^ (t >>> 14)) >>> 0) / 4294967296) * 2 - 1; };
}
const variance = (a) => { const m = a.reduce((x, y) => x + y, 0) / a.length; return a.reduce((x, y) => x + (y - m) ** 2, 0) / a.length; };
const twoHands = (d, y = 0.5, size = 0.12) => [   // palm centres d HEIGHT units apart, centred horizontally
  makeHand({ center: [0.5 - d / 2 / ASPECT, y], size }),
  makeHand({ center: [0.5 + d / 2 / ASPECT, y], size }),
];
const pinchGap = (g) => [makeHand({ pose: 'pinch', thumbIndexGap: g })];

// ---------------------------------------------------------------- classification
test('open hand: pose open, all fingers extended, not pinching', () => {
  const f = last(play(createTracker(), [[500, [makeHand()]]]));
  assert.equal(f.hands, 1);
  assert.equal(f.primary.pose, 'open');
  assert.deepEqual(f.primary.fingers, [true, true, true, true, true]);
  assert.equal(f.primary.pinch, false);
  assert.equal(f.primary.stale, false);
  assert.equal(f.grab, null);
  assert.equal(f.zoom, null);
});

test('open hand: palm, size and roll are reported in the documented units', () => {
  const f = last(play(createTracker(), [[500, [makeHand({ center: [0.4, 0.6], size: 0.25 })]]]));
  near(f.primary.palm.x, 0.4, 1e-6); near(f.primary.palm.y, 0.6, 1e-6);
  near(f.primary.size, 0.25, 1e-6);   // height units, aspect corrected
  near(f.primary.roll, 0, 1e-6);
});

test('fist: pose fist, fingers folded, thumb tucked', () => {
  const f = last(play(createTracker(), [[500, [makeHand({ pose: 'fist' })]]]));
  assert.equal(f.primary.pose, 'fist');
  assert.deepEqual(f.primary.fingers, [false, false, false, false, false]);
  assert.equal(f.primary.pinch, false);
});

test('pinch: pose pinch, pinch true, pinchPoint is the midpoint of the tips', () => {
  const hand = makeHand({ pose: 'pinch', center: [0.45, 0.55] });
  const f = last(play(createTracker(), [[500, [hand]]]));
  assert.equal(f.primary.pose, 'pinch');
  assert.equal(f.primary.pinch, true);
  const lm = hand.landmarks;
  near(f.primary.pinchPoint.x, (lm[4].x + lm[8].x) / 2, 1e-6);
  near(f.primary.pinchPoint.y, (lm[4].y + lm[8].y) / 2, 1e-6);
});

test('pointing (index only) and a peace sign are "other", never fist or open', () => {
  for (const curl of [[0, 1, 1, 1], [0, 0, 1, 1]]) {
    const frames = play(createTracker(), [[1000, [makeHand({ pose: 'fist', curl })]]]);
    assert.equal(last(frames).primary.pose, 'other');
    assert.equal(evs(frames, 'fist_hold').length, 0);
    assert.equal(evs(frames, 'open_palm_start').length, 0);
  }
});

test('a fist whose thumb tip touches the index tip is NOT a pinch', () => {
  const hand = makeHand({ pose: 'fist' });
  const lm = hand.landmarks;   // premise: raw thumb-index ratio is below the pinch threshold
  const sizeH = Math.hypot((lm[0].x - lm[9].x) * ASPECT, lm[0].y - lm[9].y);
  assert.ok(Math.hypot((lm[4].x - lm[8].x) * ASPECT, lm[4].y - lm[8].y) / sizeH < 0.28);
  const frames = play(createTracker(), [[600, [hand]]]);
  assert.equal(last(frames).primary.pinch, false);
  assert.equal(evs(frames, 'pinch_start').length, 0);
});

test('pinch with relaxed (half-curled) other fingers still pinches; tightly curled others do not', () => {
  const relaxed = last(play(createTracker(), [[500, [makeHand({ pose: 'pinch', curl: [0.35, 0.35, 0.35, 0.35] })]]]));
  assert.equal(relaxed.primary.pinch, true);
  assert.equal(relaxed.primary.pose, 'pinch');
  const tight = last(play(createTracker(), [[500, [makeHand({ pose: 'pinch', curl: [1, 1, 1, 1] })]]]));
  assert.equal(tight.primary.pinch, false);
});

test('fingers: roll and position do not change classification', () => {
  for (const roll of [-2.5, -1, 0.8, 2.2, Math.PI]) {
    const open = last(play(createTracker(), [[400, [makeHand({ roll, center: [0.3, 0.7] })]]]));
    const fist = last(play(createTracker(), [[400, [makeHand({ roll, pose: 'fist', center: [0.7, 0.3] })]]]));
    assert.equal(open.primary.pose, 'open', `open @ roll ${roll}`);
    assert.equal(fist.primary.pose, 'fist', `fist @ roll ${roll}`);
  }
});

// ---------------------------------------------------------------- hysteresis / debounce / holds
test('hysteresis: jitter across the pinch START threshold (0.28) pinches once and stays pinched', () => {
  const frames = play(createTracker(), [[300, [makeHand()]], [1000, (i) => pinchGap(i % 2 ? 0.35 : 0.2)]]);
  assert.equal(evs(frames, 'pinch_start').length, 1);
  assert.equal(evs(frames, 'pinch_end').length, 0);
  assert.equal(last(frames).primary.pinch, true);
});

test('hysteresis: jitter between start and end thresholds never starts a pinch', () => {
  const frames = play(createTracker(), [[300, [makeHand()]], [1000, (i) => pinchGap(i % 2 ? 0.40 : 0.30)]]);
  assert.equal(evs(frames, 'pinch_start').length, 0);
  assert.equal(last(frames).primary.pinch, false);
});

test('hysteresis: a held pinch survives jitter below the END threshold (0.42), ends once above it', () => {
  const tr = createTracker();
  const held = play(tr, [[300, pinchGap(0.05)], [1000, (i) => pinchGap(i % 2 ? 0.40 : 0.30)]]);
  assert.equal(evs(held, 'pinch_start').length, 1);
  assert.equal(evs(held, 'pinch_end').length, 0);
  const rel = play(tr, [[1000, (i) => pinchGap(i % 2 ? 0.50 : 0.44)]], endOf(held));
  assert.equal(evs(rel, 'pinch_end').length, 1);
  assert.equal(last(rel).primary.pinch, false);
});

test('finger hysteresis: a finger hovering between the enter/exit margins keeps its state', () => {
  // index curl 0.30 -> r~0.19 and 0.38 -> r~0.12: both between exit (0.10) and enter (0.25)
  const jitter = (i) => [makeHand({ pose: 'fist', curl: [i % 2 ? 0.38 : 0.30, 0, 0, 0] })];
  const stayOn = last(play(createTracker(), [[300, [makeHand()]], [800, jitter]]));
  assert.equal(stayOn.primary.fingers[1], true);
  const stayOff = last(play(createTracker(), [[300, [makeHand({ pose: 'fist', curl: [1, 0, 0, 0] })]], [800, jitter]]));
  assert.equal(stayOff.primary.fingers[1], false);
});

test('debounce: rapid pinch toggling yields few events, honouring 80 ms flip and 150 ms cooldown', () => {
  const frames = play(createTracker(), [[1500, (i) => pinchGap(i % 2 ? 0.8 : 0.05)]]);   // flips EVERY frame
  const seq = frames.flatMap((f) => f.events).filter((e) => e.type.startsWith('pinch_'));
  assert.ok(seq.length >= 4 && seq.length <= 20, `got ${seq.length} events for ${frames.length} raw flips`);
  for (let i = 1; i < seq.length; i++) {
    assert.notEqual(seq[i].type, seq[i - 1].type, 'events strictly alternate');
    const gap = seq[i].t - seq[i - 1].t;
    if (seq[i].type === 'pinch_end') assert.ok(gap >= 80, `start->end ${gap}`);
    else assert.ok(gap >= 150, `end->start ${gap}`);
  }
});

test('open_palm_start fires once, only after the palm is held 200 ms; re-arms after leaving open', () => {
  const tr = createTracker();
  const short = play(tr, [[150, [makeHand()]], [300, [makeHand({ pose: 'fist' })]]]);
  assert.equal(evs(short, 'open_palm_start').length, 0);
  const held = play(tr, [[1000, [makeHand()]]], endOf(short));
  const ev = evs(held, 'open_palm_start');
  assert.equal(ev.length, 1);
  assert.ok(ev[0].t - held[0].t >= 200 && ev[0].t - held[0].t < 200 + 2 * DT);
  const again = play(tr, [[300, [makeHand({ pose: 'fist' })]], [500, [makeHand()]]], endOf(held));
  assert.equal(evs(again, 'open_palm_start').length, 1);
});

test('fist_hold needs a 700 ms hold and fires once per hold', () => {
  const tr = createTracker();
  const early = play(tr, [[650, [makeHand({ pose: 'fist' })]]]);
  assert.equal(evs(early, 'fist_hold').length, 0);
  const rest = play(tr, [[2000, [makeHand({ pose: 'fist' })]]], endOf(early));
  const ev = evs(rest, 'fist_hold');
  assert.equal(ev.length, 1);
  assert.ok(ev[0].t >= 700);
});

test('fist_hold: a hold broken by a non-fist frame restarts the 700 ms clock', () => {
  const frames = play(createTracker(), [[500, [makeHand({ pose: 'fist' })]], [DT, [makeHand()]], [500, [makeHand({ pose: 'fist' })]]]);
  assert.equal(evs(frames, 'fist_hold').length, 0);
});

test('fist_hold does not re-trigger within 1500 ms, but does after', () => {
  const fist = [makeHand({ pose: 'fist' })], open = [makeHand()];
  const frames = play(createTracker(), [
    [900, fist],     // first trigger at ~700
    [200, open],
    [2000, fist],    // second hold completes ~900 ms after the first trigger: suppressed, and not fired late
    [300, open],
    [1000, fist],    // > 1500 ms since the first trigger: fires
  ]);
  const ev = evs(frames, 'fist_hold');
  assert.equal(ev.length, 2);
  assert.ok(ev[1].t - ev[0].t >= 1500);
});

// ---------------------------------------------------------------- smoothing
test('smoothing: One Euro filter cuts injected jitter (palm, size, roll, pinch point)', () => {
  const noise = rng(7);
  const raw = [];
  const frames = play(createTracker(), [[4000, () => {
    const dx = noise() * 0.01, dy = noise() * 0.01;
    raw.push({ dx, dy });
    return [makeHand({ pose: 'pinch', center: [0.5 + dx, 0.5 + dy], size: 0.2 * (1 + noise() * 0.08), roll: noise() * 0.1 })];
  }]]);
  const f = frames.slice(15);
  const r = raw.slice(15);
  const vIn = variance(r.map((v) => v.dx)), vOut = variance(f.map((x) => x.primary.palm.x));
  assert.ok(vOut < vIn * 0.4, `palm.x var ${vOut} vs input ${vIn}`);
  assert.ok(variance(f.map((x) => x.primary.palm.y)) < variance(r.map((v) => v.dy)) * 0.4, 'palm.y');
  assert.ok(variance(f.map((x) => x.primary.pinchPoint.x)) < vIn * 0.6, 'pinchPoint.x');
  // size / roll have no raw record: compare against a noise-free run's spread (zero) with a loose cap
  assert.ok(Math.sqrt(variance(f.map((x) => x.primary.size))) < 0.2 * 0.08 * 0.577 * 0.6, 'size');
  assert.ok(Math.sqrt(variance(f.map((x) => x.primary.roll))) < 0.1 * 0.577 * 0.6, 'roll');
});

test('smoothing: a real move is followed quickly (no sluggish lag)', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [makeHand({ center: [0.3, 0.5] })]]]);
  const b = play(tr, [[600, [makeHand({ center: [0.6, 0.5] })]]], endOf(a));
  near(last(b).primary.palm.x, 0.6, 0.015);
  assert.ok(b[0].primary.palm.x > 0.3 && b[0].primary.palm.x < 0.6, 'first frame already moves but does not teleport');
});

test('time guards: repeated, backwards and NaN timestamps and huge gaps never break the output', () => {
  const tr = createTracker();
  const h = [makeHand({ center: [0.4, 0.4] })];
  tr.update(h, 1000);
  for (const t of [1000, 900, NaN, undefined, Infinity, 1033]) {
    const f = tr.update([makeHand({ center: [0.41, 0.4] })], t);
    assert.ok(Number.isFinite(f.primary.palm.x) && Number.isFinite(f.primary.roll), `t=${t}`);
  }
  const f = tr.update(h, 60000);   // a minute later: previous hand long gone, treated as a fresh hand
  assert.equal(f.hands, 1);
  near(f.primary.palm.x, 0.4, 1e-6);
});

// ---------------------------------------------------------------- hand loss
test('hand loss: stale for lossMs, then hands 0 and exactly one hands_lost', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [makeHand({ center: [0.4, 0.5] })]]]);
  const b = play(tr, [[1000, []]], endOf(a));
  const lostAt = b.find((f) => f.hands === 0);
  assert.ok(lostAt, 'eventually drops');
  const staleFrames = b.filter((f) => f.hands === 1);
  assert.ok(staleFrames.length >= 5, 'stays counted for a while');
  for (const f of staleFrames) {
    assert.equal(f.primary.stale, true);
    near(f.primary.palm.x, 0.4, 1e-6);
    assert.equal(f.grab, null);
  }
  const dropT = lostAt.t - a.at(-1).t;
  assert.ok(dropT > 200 && dropT <= 200 + DT, `dropped ${dropT} ms after last sight`);
  assert.equal(lostAt.primary, null);
  assert.equal(evs(b, 'hands_lost').length, 1);
  assert.equal(b.filter((f) => f.hands === 0).every((f) => f.primary === null && f.zoom === null && f.grab === null), true);
});

test('hand loss: lossMs option is honoured', () => {
  const tr = createTracker({ lossMs: 600 });
  const a = play(tr, [[300, [makeHand()]]]);
  const b = play(tr, [[500, []]], endOf(a));
  assert.equal(last(b).hands, 1);
  assert.equal(last(b).primary.stale, true);
  assert.equal(last(play(tr, [[300, []]], endOf(b))).hands, 0);
});

test('hand loss: no hands at all emits nothing', () => {
  const frames = play(createTracker(), [[1000, []]]);
  assert.equal(frames.flatMap((f) => f.events).length, 0);
});

test('hand returning within lossMs is the same hand: not stale, no events, no reset', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [makeHand({ center: [0.4, 0.5] })]]]);
  const gap = play(tr, [[100, []]], endOf(a));
  const back = play(tr, [[500, [makeHand({ center: [0.45, 0.5] })]]], endOf(gap));
  assert.equal(back[0].primary.stale, false);
  assert.equal(back[0].hands, 1);
  assert.ok(back[0].primary.palm.x < 0.45 && back[0].primary.palm.x >= 0.4, 'smoothing continues from the old position');
  assert.equal(back.concat(gap).flatMap((f) => f.events).length, 0);
});

test('hand returning after loss is a fresh hand at its own position', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [makeHand({ center: [0.2, 0.5] })]]]);
  const gap = play(tr, [[500, []]], endOf(a));
  const back = play(tr, [[300, [makeHand({ center: [0.8, 0.3] })]]], endOf(gap));
  assert.equal(evs(gap, 'hands_lost').length, 1);
  assert.equal(back[0].hands, 1);
  near(back[0].primary.palm.x, 0.8, 1e-6); near(back[0].primary.palm.y, 0.3, 1e-6);
  assert.equal(back.flatMap((f) => f.events).filter((e) => e.type === 'hands_lost').length, 0);
});

test('a pinching hand that is lost ends the pinch once, right before hands_lost', () => {
  const tr = createTracker();
  const a = play(tr, [[500, pinchGap(0.05)]]);
  const b = play(tr, [[600, []]], endOf(a));
  for (const f of b.filter((x) => x.hands === 1)) { assert.equal(f.primary.pinch, true); assert.equal(f.grab, null); }
  const flat = b.flatMap((f) => f.events);
  assert.deepEqual(flat.map((e) => e.type), ['pinch_end', 'hands_lost']);
});

// ---------------------------------------------------------------- two hands: identity
const A = (extra = {}) => makeHand({ center: [0.3, 0.5], ...extra });
const B = (extra = {}) => makeHand({ center: [0.7, 0.5], ...extra });

test('primary hand is the first hand, and it stays the same hand when the array order swaps every frame', () => {
  const frames = play(createTracker(), [[1500, (i) => (i % 2 ? [B(), A()] : [A(), B()])]]);
  for (const f of frames) { assert.equal(f.hands, 2); near(f.primary.palm.x, 0.3, 1e-6); }
  assert.equal(evs(frames, 'two_hand_start').length, 1);
  assert.equal(evs(frames, 'two_hand_end').length, 0);
});

test('swapped order is tracked while the hands move', () => {
  const frames = play(createTracker(), [[2000, (i) => {
    const a = A({ center: [0.3 + 0.002 * i, 0.5] }), b = B({ center: [0.7 - 0.002 * i, 0.4] });
    return i % 3 ? [b, a] : [a, b];
  }]]);
  const f = last(frames);
  assert.ok(f.primary.palm.x < 0.5 && f.primary.palm.y > 0.45, 'still the left/low hand');
});

test('a second hand appearing mid-pinch never steals primary and does not end the pinch', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [A({ pose: 'pinch' })]]]);
  const b = play(tr, [[1000, [B(), A({ pose: 'pinch' })]]], endOf(a));   // newcomer listed FIRST
  for (const f of b) {
    near(f.primary.palm.x, 0.3, 1e-6);
    assert.equal(f.primary.pinch, true);
    assert.notEqual(f.grab, null);
  }
  assert.equal(b.flatMap((f) => f.events).filter((e) => e.type === 'pinch_end').length, 0);
  assert.equal(evs(b, 'two_hand_start').length, 1);
});

test('primary vanishing: handover to the other hand after the grace period with exactly one pinch_end', () => {
  const tr = createTracker();
  const a = play(tr, [[600, [A({ pose: 'pinch' }), B()]]]);
  const b = play(tr, [[1500, [B()]]], endOf(a));
  const flat = a.concat(b).flatMap((f) => f.events);
  assert.equal(flat.filter((e) => e.type === 'pinch_end').length, 1);
  assert.equal(flat.filter((e) => e.type === 'pinch_start').length, 1);
  assert.equal(b[0].primary.stale, true, 'brief grace: still the lost hand');
  assert.equal(b[0].primary.pinch, true);
  const handed = b.find((f) => !f.primary.stale);
  assert.ok(handed && handed.t - a.at(-1).t < 300, 'handed over once the lost hand has been gone for lossMs (200 ms)');
  near(handed.primary.palm.x, 0.7, 1e-6);
  assert.equal(handed.primary.pinch, false);
  assert.equal(handed.grab, null);
  assert.equal(last(b).hands, 1);
  assert.equal(evs(b, 'two_hand_end').length, 1);
  assert.equal(evs(b, 'hands_lost').length, 0);
});

test('a one-frame dropout of the primary while a second hand is visible changes nothing', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [A({ pose: 'pinch' }), B()]]]);
  const drop = play(tr, [[DT, [B()]]], endOf(a));
  const back = play(tr, [[500, [A({ pose: 'pinch' }), B()]]], endOf(drop));
  const all = a.concat(drop, back);
  near(last(all).primary.palm.x, 0.3, 1e-6);
  assert.equal(last(all).primary.pinch, true);
  assert.equal(all.flatMap((f) => f.events).filter((e) => e.type === 'pinch_end' || e.type === 'two_hand_end').length, 0);
});

test('events fire for the primary only: the secondary hand holding a fist triggers nothing', () => {
  const frames = play(createTracker(), [[2000, [A(), B({ pose: 'fist' })]]]);
  assert.equal(evs(frames, 'fist_hold').length, 0);
  assert.equal(evs(frames, 'open_palm_start').length, 1);
});

// ---------------------------------------------------------------- zoom
test('zoom: null with one hand, non-null with two; two_hand_start/end are edge triggered', () => {
  const tr = createTracker();
  const a = play(tr, [[300, [A()]]]);
  const b = play(tr, [[500, twoHands(0.4)]], endOf(a));
  const c = play(tr, [[600, [A()]]], endOf(b));
  assert.ok(a.every((f) => f.zoom === null));
  assert.ok(b.every((f) => f.zoom !== null));
  assert.equal(evs(b, 'two_hand_start').length, 1);
  assert.equal(b[0].events.some((e) => e.type === 'two_hand_start'), true);
  assert.equal(evs(c, 'two_hand_end').length, 1);
  assert.ok(c.at(-1).zoom === null);
  near(b[0].zoom.ratio, 1, 1e-9);
});

test('zoom: ratio ~2 when hands move twice as far apart, ~0.5 when closer; distance in height units', () => {
  const tr = createTracker();
  const a = play(tr, [[500, twoHands(0.4)]]);
  near(last(a).zoom.distance, 0.4, 1e-6); near(last(a).zoom.ratio, 1, 1e-6);
  const b = play(tr, [[1500, twoHands(0.8)]], endOf(a));
  near(last(b).zoom.ratio, 2, 0.04); near(last(b).zoom.distance, 0.8, 0.02);
  const c = play(tr, [[1500, twoHands(0.2)]], endOf(b));
  near(last(c).zoom.ratio, 0.5, 0.02);
  assert.ok(b.every((f) => f.zoom.ratio >= 1 - 1e-9), 'ratio rises monotonically toward 2, never dips');
});

test('zoom: ratio is clamped to 0.2 .. 5', () => {
  const tr = createTracker();
  const a = play(tr, [[500, twoHands(0.1)]]);
  const up = play(tr, [[3000, twoHands(0.8)]], endOf(a));            // x8 -> clamp 5
  assert.equal(last(up).zoom.ratio, 5);
  assert.ok(up.every((f) => f.zoom.ratio <= 5));
  const tr2 = createTracker();
  const b = play(tr2, [[500, twoHands(0.5)]]);
  const down = play(tr2, [[3000, twoHands(0.05)]], endOf(b));        // x0.1 -> clamp 0.2
  assert.equal(last(down).zoom.ratio, 0.2);
  assert.ok(down.every((f) => f.zoom.ratio >= 0.2));
});

test('zoom: the reference resets at each new two_hand_start', () => {
  const tr = createTracker();
  const a = play(tr, [[500, twoHands(0.4)], [1500, twoHands(0.8)]]);
  near(last(a).zoom.ratio, 2, 0.04);
  const gap = play(tr, [[700, [A()]]], endOf(a));                    // one hand: two_hand_end
  assert.equal(evs(gap, 'two_hand_end').length, 1);
  const b = play(tr, [[500, twoHands(0.3)]], endOf(gap));
  assert.equal(evs(b, 'two_hand_start').length, 1);
  near(b[0].zoom.ratio, 1, 1e-9);
  near(last(b).zoom.ratio, 1, 0.01);
  const c = play(tr, [[1500, twoHands(0.6)]], endOf(b));
  near(last(c).zoom.ratio, 2, 0.04);
});

// ---------------------------------------------------------------- grab
test('grab: null unless pinching; zero on the first pinch frame; null the moment the pinch ends', () => {
  const tr = createTracker();
  const open = play(tr, [[500, (i) => [makeHand({ center: [0.3 + 0.005 * i, 0.5] })]]]);
  assert.ok(open.every((f) => f.grab === null));
  const pin = play(tr, [[800, (i) => [makeHand({ pose: 'pinch', center: [0.5 + 0.005 * i, 0.5] })]]], endOf(open));
  assert.deepEqual(pin[0].grab, { dx: 0, dy: 0, droll: 0 });
  assert.equal(pin[0].events.some((e) => e.type === 'pinch_start'), true);
  const rel = play(tr, [[800, [makeHand({ center: [0.7, 0.5] })]]], endOf(pin));
  const endFrame = rel.find((f) => f.events.some((e) => e.type === 'pinch_end'));
  assert.ok(endFrame);
  assert.equal(endFrame.grab, null);
  assert.equal(endFrame.primary.pinch, false);
  assert.ok(rel.every((f) => f.grab === null));
});

test('grab: moving the hand right on the image gives dx > 0 (left < 0); down gives dy > 0', () => {
  const run = (dx, dy) => play(createTracker(), [[1000, (i) =>
    [makeHand({ pose: 'pinch', center: [0.5 + dx * i, 0.5 + dy * i] })]]]).slice(1);
  const right = run(0.004, 0), left = run(-0.004, 0), down = run(0, 0.004), up = run(0, -0.004);
  assert.ok(right.every((f) => f.grab.dx > 0 && Math.abs(f.grab.dy) < 1e-9 && Math.abs(f.grab.droll) < 1e-9));
  assert.ok(left.every((f) => f.grab.dx < 0));
  assert.ok(down.every((f) => f.grab.dy > 0 && Math.abs(f.grab.dx) < 1e-9));
  assert.ok(up.every((f) => f.grab.dy < 0));
});

test('grab: deltas sum to the (smoothed) distance travelled', () => {
  const frames = play(createTracker(), [[500, (i) => [makeHand({ pose: 'pinch', center: [0.3 + 0.005 * i, 0.5] })]], [600, [makeHand({ pose: 'pinch', center: [0.3 + 0.005 * (seg(500) - 1), 0.5] })]]]);
  const total = frames.reduce((s, f) => s + f.grab.dx, 0);
  near(total, 0.005 * (seg(500) - 1), 0.002);
});

test('grab: clockwise rotation gives droll > 0, counter-clockwise < 0', () => {
  const run = (rate) => play(createTracker(), [[1000, (i) => [makeHand({ pose: 'pinch', roll: rate * i })]]]).slice(1);
  assert.ok(run(0.03).every((f) => f.grab.droll > 0));
  assert.ok(run(-0.03).every((f) => f.grab.droll < 0));
});

test('grab: no jump when a stale pinching hand returns', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [makeHand({ pose: 'pinch', center: [0.3, 0.5] })]]]);
  const gap = play(tr, [[100, []]], endOf(a));
  const back = play(tr, [[300, [makeHand({ pose: 'pinch', center: [0.5, 0.5] })]]], endOf(gap));
  assert.deepEqual(back[0].grab, { dx: 0, dy: 0, droll: 0 });
  assert.equal(back[0].primary.pinch, true);
});

// ---------------------------------------------------------------- roll
test('roll: fingers up = 0, pointing right = +pi/2 (clockwise), left = -pi/2, down = +-pi', () => {
  const r = (roll) => last(play(createTracker(), [[300, [makeHand({ roll })]]])).primary.roll;
  near(r(0), 0, 1e-6); near(r(Math.PI / 2), Math.PI / 2, 1e-6); near(r(-Math.PI / 2), -Math.PI / 2, 1e-6);
  near(Math.abs(r(Math.PI)), Math.PI, 1e-6);
  // independent of makeHand: wrist at (0.3, 0.5), middle MCP 0.1 to its RIGHT on a square image
  const lm = Array.from({ length: 21 }, () => ({ x: 0.3, y: 0.5, z: 0 }));
  lm[9] = { x: 0.4, y: 0.5, z: 0 };
  near(last(play(createTracker({ aspect: 1 }), [[300, [{ landmarks: lm }]]])).primary.roll, Math.PI / 2, 1e-9);
});

test('roll: wraps across +-pi without jumping through zero', () => {
  const deg = Math.PI / 180;
  const frames = play(createTracker(), [[1400, (i) => [makeHand({ roll: (170 + 0.5 * i) * deg })]], [800, [makeHand({ roll: 190 * deg })]]]);
  const rolls = frames.map((f) => f.primary.roll);
  assert.ok(rolls.every((v) => v >= -Math.PI && v <= Math.PI));
  let worst = 0;
  for (let i = 1; i < rolls.length; i++) { const d = Math.abs(rolls[i] - rolls[i - 1]); worst = Math.max(worst, d > Math.PI ? 2 * Math.PI - d : d); }
  assert.ok(worst < 0.03, `max per-frame change ${worst}`);
  assert.ok(rolls.every((v) => Math.abs(v) > 2.5), 'never swings through the middle');
  near(rolls.at(-1), -170 * deg, 0.02);
});

test('roll: noise straddling +-pi stays near +-pi (no averaging toward 0)', () => {
  const frames = play(createTracker(), [[1500, (i) => [makeHand({ roll: Math.PI + (i % 2 ? 0.08 : -0.08) })]]]);
  assert.ok(frames.slice(5).every((f) => Math.abs(f.primary.roll) > 3.0));
});

// ---------------------------------------------------------------- aspect ratio
test('aspect: the same physical gesture classifies the same at 16:9 and 4:3', () => {
  const at = (aspect, hand) => last(play(createTracker({ aspect }), [[500, [hand(aspect)]]])).primary;
  const cases = {
    open: (a) => makeHand({ aspect: a, roll: 1.2 }),
    fist: (a) => makeHand({ aspect: a, pose: 'fist', roll: 1.2 }),
    // fingers pointing sideways: the tip gap lies along x, where an uncorrected x would be 1.78x too big
    pinchHorizontal: (a) => makeHand({ aspect: a, pose: 'pinch', thumbIndexGap: 0.2, roll: Math.PI / 2 }),
    notPinch: (a) => makeHand({ aspect: a, pose: 'pinch', thumbIndexGap: 0.5, roll: Math.PI / 2 }),
  };
  for (const [name, hand] of Object.entries(cases)) {
    const wide = at(16 / 9, hand), std = at(4 / 3, hand);
    assert.equal(wide.pose, std.pose, name);
    assert.equal(wide.pinch, std.pinch, name);
    near(wide.size, std.size, 1e-6, `${name} size`);
    near(wide.roll, std.roll, 1e-6, `${name} roll`);
  }
  assert.equal(at(16 / 9, cases.pinchHorizontal).pinch, true);
  assert.equal(at(16 / 9, cases.notPinch).pinch, false);
});

test('aspect: zoom distance is in height units at any aspect', () => {
  for (const aspect of [16 / 9, 4 / 3, 1]) {
    const hands = [makeHand({ aspect, center: [0.5 - 0.1 / aspect, 0.5] }), makeHand({ aspect, center: [0.5 + 0.1 / aspect, 0.5] })];
    near(last(play(createTracker({ aspect }), [[400, hands]])).zoom.distance, 0.2, 1e-6);
  }
});

// ---------------------------------------------------------------- garbage in
const finiteFrame = (f) => {
  assert.ok(f && Number.isInteger(f.hands) && Array.isArray(f.events));
  if (f.primary) for (const v of [f.primary.palm.x, f.primary.palm.y, f.primary.size, f.primary.roll]) assert.ok(Number.isFinite(v));
};

test('garbage: null / undefined / non-array hands are treated as "no hands" and never throw', () => {
  const tr = createTracker();
  for (const bad of [null, undefined, 5, 'hands', {}, { landmarks: [] }, NaN, true]) finiteFrame(tr.update(bad, 100));
  assert.equal(tr.update(null, 200).hands, 0);
  assert.doesNotThrow(() => createTracker(null));
  assert.doesNotThrow(() => createTracker({ aspect: NaN, lossMs: 'x' }));
});

test('garbage: bad hands are ignored: NaN, Infinity, wrong length, missing/null landmarks, strings', () => {
  const good = makeHand();
  const withNaN = makeHand(); withNaN.landmarks[7].x = NaN;
  const withInf = makeHand(); withInf.landmarks[3].y = Infinity;
  const withNull = makeHand(); withNull.landmarks[12] = null;
  const withStr = makeHand(); withStr.landmarks[5].x = '0.5';
  const short = { landmarks: good.landmarks.slice(0, 20) };
  const long = { landmarks: [...good.landmarks, { x: 0.5, y: 0.5, z: 0 }] };
  const bads = [withNaN, withInf, withNull, withStr, short, long, {}, { landmarks: null }, null, undefined, 42, 'x', [], { landmarks: {} },
    makeHand({ size: 0 })];
  const tr = createTracker();
  bads.forEach((bad, i) => { const f = tr.update([bad], i * DT); finiteFrame(f); assert.equal(f.hands, 0, `bad #${i}`); });
  assert.equal(tr.update([withNaN, good], 1000).hands, 1);
});

test('garbage mid-stream: the hand is treated as missing (stale, previous state kept), then lost', () => {
  const tr = createTracker();
  const a = play(tr, [[500, [makeHand({ center: [0.4, 0.5] })]]]);
  const bad = makeHand(); bad.landmarks[0].x = NaN;
  const b = play(tr, [[100, [bad]]], endOf(a));
  for (const f of b) { assert.equal(f.hands, 1); assert.equal(f.primary.stale, true); near(f.primary.palm.x, 0.4, 1e-6); }
  const c = play(tr, [[500, [bad]]], endOf(b));
  assert.equal(last(c).hands, 0);
  assert.equal(evs(c, 'hands_lost').length, 1);
});

test('garbage: one bad hand next to a good one still yields the good hand', () => {
  const bad = makeHand(); bad.landmarks[9].y = NaN;
  const f = last(play(createTracker(), [[500, [bad, A()]]]));
  assert.equal(f.hands, 1);
  near(f.primary.palm.x, 0.3, 1e-6);
});

test('3 hands: tracked hands keep their slots; new ones fill free slots in array order (max 2)', () => {
  const C = () => makeHand({ center: [0.5, 0.2] });
  const first = last(play(createTracker(), [[400, [A(), B(), C()]]]));
  assert.equal(first.hands, 2);
  near(first.primary.palm.x, 0.3, 1e-6);                            // first two in array order: A and B
  near(first.zoom.distance, 0.4 * ASPECT, 1e-6);
  const tr = createTracker();                                       // already tracking A and B
  const warm = play(tr, [[400, [A(), B()]]]);
  const f = last(play(tr, [[400, [C(), B(), A()]]], endOf(warm)));  // third hand listed first
  assert.equal(f.hands, 2);
  near(f.primary.palm.x, 0.3, 1e-6);
  near(f.zoom.distance, 0.4 * ASPECT, 1e-6);
});

test('landmarks given directly as an array (no {landmarks} wrapper) are accepted too', () => {
  const f = last(play(createTracker(), [[300, [makeHand().landmarks]]]));
  assert.equal(f.hands, 1);
  assert.equal(f.primary.pose, 'open');
});

// ---------------------------------------------------------------- purity
test('deterministic: same inputs give identical frames; reset() returns to a clean slate', () => {
  const script = [[600, [A(), B()]], [500, [A({ pose: 'pinch' })]], [300, []], [800, [makeHand({ pose: 'fist' })]]];
  const x = play(createTracker(), script), y = play(createTracker(), script);
  assert.deepEqual(x, y);
  const tr = createTracker();
  play(tr, script);
  tr.reset();
  assert.equal(tr.update([], 0).hands, 0);
  assert.deepEqual(play(tr, script), x);
});

test('trackers are independent (no shared global state) and frames are fresh objects', () => {
  const t1 = createTracker(), t2 = createTracker();
  const f1 = t1.update([makeHand({ center: [0.2, 0.2] })], 0);
  const f2 = t2.update([makeHand({ center: [0.8, 0.8] })], 0);
  near(f1.primary.palm.x, 0.2, 1e-9); near(f2.primary.palm.x, 0.8, 1e-9);
  f1.primary.palm.x = 99;                                            // caller mutation must not leak back in
  near(t1.update([makeHand({ center: [0.2, 0.2] })], 33).primary.palm.x, 0.2, 1e-9);
});

test('speed: 2000 two-hand frames run in well under a second', () => {
  const tr = createTracker();
  const t0 = performance.now();
  for (let i = 0; i < 2000; i++) tr.update(twoHands(0.4 + 0.1 * Math.sin(i / 10)), i * DT);
  assert.ok(performance.now() - t0 < 500);
});

// ---------------------------------------------------------------- tilted palms (foreshortening)
/** Tilt a hand: squash its landmarks toward the palm centre along the finger axis (palm tipped away) or across it (turned sideways). */
function tilt(hand, deg, across = false, aspect = ASPECT) {
  const L = hand.landmarks, c = Math.cos(deg * Math.PI / 180);
  const cx = [0, 5, 9, 13, 17].reduce((a, i) => a + L[i].x / 5, 0), cy = [0, 5, 9, 13, 17].reduce((a, i) => a + L[i].y / 5, 0);
  return { landmarks: L.map((p) => across ? { ...p, x: cx + (p.x - cx) * c } : { ...p, y: cy + (p.y - cy) * c }) };
}

test('tilted palm: hand size stays within 6% when the palm tips away up to 45 degrees or turns sideways 45 degrees', () => {
  const flat = createTracker({ aspect: ASPECT }).update([makeHand({ size: 0.2 })], 0).primary.size;
  for (const [deg, across] of [[30, false], [45, false], [30, true], [45, true]]) {
    const s = createTracker({ aspect: ASPECT }).update([tilt(makeHand({ size: 0.2 }), deg, across)], 0).primary.size;
    assert.ok(Math.abs(s / flat - 1) < 0.06, `${deg} deg ${across ? 'sideways' : 'away'}: size ${(s / flat).toFixed(3)} of flat`);
  }
});

test('tilted palm: a held pinch survives tipping the hand 45 degrees away (no spurious release)', () => {
  const tr = createTracker({ aspect: ASPECT });
  const held = makeHand({ pose: 'pinch', thumbIndexGap: 0.33 });   // a loose but held pinch: under the 0.42 release ratio
  const fr = play(tr, [[300, [makeHand({ pose: 'pinch', thumbIndexGap: 0.2 })]], [300, [held]], [600, (i) => [tilt(held, Math.min(45, i * 5))]]]);
  assert.ok(fr.at(-1).primary.pinch);
  assert.equal(fr.flatMap((f) => f.events).filter((e) => e.type === 'pinch_end').length, 0);
});

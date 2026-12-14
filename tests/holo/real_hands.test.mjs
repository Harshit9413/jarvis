// Gesture rules against REAL MediaPipe landmarks (tests/holo/assets/real_hands.json: the model run on public hand photos).
// Run: cd /home/harshit-jangid/jarvis && node --test tests/holo/real_hands.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createTracker } from '../../ui/holo/gestures.js';

const REAL = JSON.parse(readFileSync(new URL('./assets/real_hands.json', import.meta.url), 'utf8'));

/** Hold one pose for `ms` (same landmarks every frame, ~30 fps) and return the last frame plus every event. */
function hold(name, { ms = 1500, mirror = false, hands = null } = {}) {
  const { aspect, hands: found } = REAL[name];
  const tracker = createTracker({ aspect });
  const used = (hands ?? found).map((h) => ({ landmarks: mirror ? h.map((p) => ({ ...p, x: 1 - p.x })) : h }));
  const events = [];
  let frame;
  for (let t = 1000; t < 1000 + ms; t += 33) {
    frame = tracker.update(used, t);
    events.push(...frame.events.map((e) => e.type));
  }
  return { frame, events };
}

test('a real fist is a fist and a held fist fires fist_hold', () => {
  const { frame, events } = hold('fist');
  assert.equal(frame.primary.pose, 'fist');
  assert.ok(events.includes('fist_hold'));
});

test('a real thumbs-up is thumb_up, and not a fist', () => {
  const { frame, events } = hold('thumb_up');
  assert.equal(frame.primary.pose, 'thumb_up');
  assert.ok(!events.includes('fist_hold'));
});

test('a real thumbs-down (the same photo turned upside down) is thumb_down', () => {
  assert.equal(hold('thumb_down').frame.primary.pose, 'thumb_down');
});

test('thumbs poses do not depend on which hand it is (mirrored image)', () => {
  assert.equal(hold('thumb_up', { mirror: true }).frame.primary.pose, 'thumb_up');
  assert.equal(hold('thumb_down', { mirror: true }).frame.primary.pose, 'thumb_down');
});

test('real pointing and victory hands are neither a fist nor a thumb pose', () => {
  assert.equal(hold('pointing_up').frame.primary.pose, 'other');
  assert.equal(hold('victory').frame.primary.pose, 'other');
});

test('two real open hands: open palm, two-hand mode, all five fingers out', () => {
  const { frame, events } = hold('right_hands');
  assert.equal(frame.hands, 2);
  assert.equal(frame.primary.pose, 'open');
  assert.deepEqual(frame.primary.fingers, [true, true, true, true, true]);
  assert.ok(events.includes('two_hand_start') && events.includes('open_palm_start'));
  assert.ok(Math.abs(frame.zoom.ratio - 1) < 0.01);  // nothing moved: the zoom stays at 1
});

test('real two-hand zoom: moving the real hands apart gives a ratio above 1, closer gives below 1', () => {
  const [a, b] = REAL.right_hands.hands;
  const shift = (hand, dx) => hand.map((p) => ({ ...p, x: p.x + dx }));
  const centre = (hand) => hand.reduce((sum, p) => sum + p.x, 0) / hand.length;
  const away = centre(a) > centre(b) ? 1 : -1;   // which way moves hand a away from hand b
  const tracker = createTracker({ aspect: REAL.right_hands.aspect });
  const play = (dx, ms) => {
    let frame;
    for (let i = 0; i < ms / 33; i++) frame = tracker.update([{ landmarks: shift(a, away * dx) }, { landmarks: shift(b, -away * dx) }], (play.t += 33));
    return frame;
  };
  play.t = 1000;
  play(0, 400);
  assert.ok(play(0.12, 1500).zoom.ratio > 1.15, 'hands moved apart');
  assert.ok(play(-0.06, 2500).zoom.ratio < 0.9, 'hands moved together');
});

test('the thumb poses are reached only from a curled hand: an open hand with the thumb up is just open', () => {
  const { frame } = hold('right_hands', { hands: [REAL.right_hands.hands[1]] });
  assert.notEqual(frame.primary.pose, 'thumb_up');
  assert.notEqual(frame.primary.pose, 'thumb_down');
});

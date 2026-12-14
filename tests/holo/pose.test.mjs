// Run: cd /home/harshit-jangid/jarvis && node --test tests/holo/pose.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { coverMap, rotateOnScreen } from '../../ui/holo/pose.js';

const near = (a, b, eps = 1e-9, msg) => assert.ok(Math.abs(a - b) < eps, msg || `${a} != ${b}`);
// rotate vector v by unit quaternion q (same convention as THREE.Vector3.applyQuaternion)
function apply([qx, qy, qz, qw], [x, y, z]) {
  const tx = 2 * (qy * z - qz * y), ty = 2 * (qz * x - qx * z), tz = 2 * (qx * y - qy * x);
  return [x + qw * tx + qy * tz - qz * ty, y + qw * ty + qz * tx - qx * tz, z + qw * tz + qx * ty - qy * tx];
}
const I = [0, 0, 0, 1];

test('coverMap: same aspect, the image is mirrored left-right and not flipped vertically', () => {
  const m = coverMap(1280, 720, 1280, 720);
  assert.deepEqual(m.point(0.25, 0.3), { x: 0.75, y: 0.3 });
  near(m.length(0.2), 0.2);
});

test('coverMap: a 4:3 camera on a 16:9 screen is cropped top and bottom; the centre stays the centre', () => {
  const m = coverMap(1600, 900, 640, 480);              // video scaled to 1600x1200, 150 px cut top and bottom
  const c = m.point(0.5, 0.5);
  near(c.x, 0.5); near(c.y, 0.5);
  near(m.point(0.5, 0.125).y, 0);                        // 150 px of 1200 is the crop: lands on the screen's top edge
  near(m.length(0.3), 0.3 * 1200 / 900);                 // lengths grow with the crop
  near(m.point(0, 0.5).x, 1);                            // image left edge -> screen right edge
});

test('coverMap: a 16:9 camera on a portrait screen is cropped left and right', () => {
  const m = coverMap(900, 1600, 1280, 720);             // video scaled to 2844.4x1600
  near(m.point(0.5, 0.5).x, 0.5);
  near(m.point(0.5 + 450 / 2844.444, 0.5).x, 0, 1e-3);   // that far right of centre on the image is the screen's left edge
});

test('rotateOnScreen: "up" turns the front toward screen-right; "right" tips it down; "view" is counter-clockwise', () => {
  const front = [0, 0, 1], top = [0, 1, 0];
  assert.ok(apply(rotateOnScreen(I, 0.3, 0, 0), front)[0] > 0.29);
  assert.ok(apply(rotateOnScreen(I, 0, 0.3, 0), front)[1] < -0.29);
  assert.ok(apply(rotateOnScreen(I, 0, 0, 0.3), top)[0] < -0.29);   // top swings left = counter-clockwise
});

test('rotateOnScreen: after a 90 degree turn, a vertical drag still tips the visible face up/down (Euler YXZ did not)', () => {
  const q = rotateOnScreen(I, Math.PI / 2, 0, 0);
  const visible = [-1, 0, 0];                            // local -x now faces the viewer
  near(apply(q, visible)[2], 1, 1e-9);
  const tipped = apply(rotateOnScreen(q, 0, 0.3, 0), visible);
  near(tipped[1], -Math.sin(0.3), 1e-9, 'face moved down by the drag');
  near(tipped[0], 0, 1e-9, 'and did not roll sideways');
});

test('rotateOnScreen: a twist rotates about the view axis whatever the current orientation', () => {
  const q = rotateOnScreen(rotateOnScreen(I, 1.1, 0, 0), 0, 0.7, 0);
  const p = apply(q, [0.3, 0.5, 0.2]);
  const r = apply(rotateOnScreen(q, 0, 0, 0.4), [0.3, 0.5, 0.2]);
  near(r[2], p[2], 1e-9, 'depth unchanged');
  near(Math.atan2(r[1], r[0]) - Math.atan2(p[1], p[0]), 0.4, 1e-9);
});

test('mirrored roll: an image-clockwise twist (droll > 0) turns the object the way the user sees the hand turn', () => {
  // holo.js passes droll straight through as "view". The screen shows the image mirrored, so an image-clockwise
  // twist looks counter-clockwise to the user, and the object must follow it counter-clockwise: top moves left.
  const droll = 0.3;
  assert.ok(apply(rotateOnScreen(I, 0, 0, droll), [0, 1, 0])[0] < 0);
});

test('rotateOnScreen: 100000 small steps stay a unit quaternion', () => {
  let q = I;
  for (let i = 0; i < 100000; i++) q = rotateOnScreen(q, 0.004, 0.003, -0.002);
  near(Math.hypot(...q), 1, 1e-12);
});

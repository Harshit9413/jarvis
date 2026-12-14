// Pure math for Hologram Mode: camera image -> screen mapping and screen-space rotation. No DOM, no Three.js,
// so it runs unchanged in Node (tests/holo/pose.test.mjs) and the browser.

/**
 * The video is shown `object-fit: cover` and mirrored (CSS scaleX(-1)). Maps MediaPipe's normalised, UN-mirrored
 * image coordinates to normalised screen coordinates (0..1, y down) of a cw x ch box, and lengths in "height units"
 * (image-height fractions) to fractions of the screen height.
 */
export function coverMap(cw, ch, vw, vh) {
  const k = Math.max(cw / vw, ch / vh), dw = vw * k, dh = vh * k;
  return {
    point: (nx, ny) => ({ x: ((1 - nx) * dw - (dw - cw) / 2) / cw, y: (ny * dh - (dh - ch) / 2) / ch }),
    length: (h) => (h * dh) / ch,
  };
}

const mul = ([ax, ay, az, aw], [bx, by, bz, bw]) => [
  aw * bx + ax * bw + ay * bz - az * by,
  aw * by - ax * bz + ay * bw + az * bx,
  aw * bz + ax * by - ay * bx + az * bw,
  aw * bw - ax * bx - ay * by - az * bz,
];
const axis = (x, y, z, a) => { const s = Math.sin(a / 2); return [x * s, y * s, z * s, Math.cos(a / 2)]; };

/**
 * Turn quaternion q ([x, y, z, w], Three.js order) about the SCREEN's axes, whatever its current orientation:
 * `up` about screen-up (turns the front toward the right), `right` about screen-right (tips the front down),
 * `view` about the axis toward the viewer (counter-clockwise on screen). Euler angles can't do this: once an object
 * is yawed 90 degrees, adding "pitch" rolls it instead of tipping it.
 */
export function rotateOnScreen(q, up, right, view) {
  let r = mul(axis(0, 0, 1, view), mul(axis(1, 0, 0, right), mul(axis(0, 1, 0, up), q)));
  const n = Math.hypot(...r) || 1;   // renormalise: thousands of small steps must not drift
  return r.map((v) => v / n);
}

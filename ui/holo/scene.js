// Hologram scene: a transparent Three.js canvas drawn over the camera video.
// Everything is additive light (nothing opaque), so the real hand stays visible underneath.
// API: see createScene() at the bottom. Units: models are normalised to a sphere of radius 1.
import * as THREE from 'three';
import { GLTFLoader } from '/holo/vendor/three/examples/jsm/loaders/GLTFLoader.js';
import { mergeGeometries } from '/holo/vendor/three/examples/jsm/utils/BufferGeometryUtils.js';
import { validateGLB } from './glb.js';
import { decodeLand, LAND_W, LAND_H } from './land.js';

const MODELS = [
  { id: 'sphere', label: 'Sphere' }, { id: 'cube', label: 'Cube' }, { id: 'earth', label: 'Earth' },
  { id: 'skeleton', label: 'Skeleton' }, { id: 'robot', label: 'Robot' },
];
const ROBOT_URL = '/holo/vendor/models/robot.glb';
const MAX_TRIANGLES = 1_500_000;
const MAX_USER_MODELS = 4;
const TAU = Math.PI * 2;
const FOV = 30, CAM_Z = 10;
const HALF_H = CAM_Z * Math.tan((FOV / 2) * Math.PI / 180); // world half-height of the z=0 plane

// ------------------------------------------------------------------ shaders
// All materials share one set of uniforms (time, flicker, fade, grab...), so per-frame work is a few scalar writes.
const COMMON_FS = /* glsl */`
uniform vec3 uColor; uniform vec3 uHot;
uniform float uTime, uFlicker, uOpacity, uGrab, uScan;
uniform vec2 uSweep;
float holoScan() { return 0.8 + 0.2 * sin(gl_FragCoord.y * uScan - uTime * 5.0); }
float holoBand() {
  float sw = (gl_FragCoord.y - uSweep.x) / uSweep.y;
  float d = (fract(uTime * 0.28) * 2.8 - 1.4 - sw) * 5.0;
  return exp(-d * d);
}
float holoGain() { return uFlicker * uOpacity * (1.0 + uGrab * 0.45); }
vec4 holoOut(vec3 c, float a) { return vec4(c * a, min(a, 0.85)); } // additive; alpha channel stays low
`;

// Fresnel-glow surface. Includes the skinning/morph chunks so it also works for the animated robot.
const SURF_VS = /* glsl */`
varying vec3 vN; varying vec3 vV;
#include <common>
#include <morphtarget_pars_vertex>
#include <skinning_pars_vertex>
void main() {
  #include <beginnormal_vertex>
  #include <morphinstance_vertex>
  #include <morphnormal_vertex>
  #include <skinbase_vertex>
  #include <skinnormal_vertex>
  #include <defaultnormal_vertex>
  #include <begin_vertex>
  #include <morphtarget_vertex>
  #include <skinning_vertex>
  #include <project_vertex>
  vN = transformedNormal;
  vV = -mvPosition.xyz;
}`;
const SURF_FS = COMMON_FS + /* glsl */`
uniform float uBase, uRim, uPow, uCore;
varying vec3 vN; varying vec3 vV;
void main() {
  vec3 n = normalize(vN);
  if (!gl_FrontFacing) n = -n;
  float ndv = clamp(dot(n, normalize(vV)), 0.0, 1.0);
  float fres = pow(1.0 - ndv, uPow);
  float band = holoBand();
  float a = (uBase + uRim * fres + uCore * ndv * ndv + band * 0.2) * holoScan() * holoGain();
  gl_FragColor = holoOut(mix(uColor, uHot, clamp(fres * 0.7 + band * 0.6 + uGrab * 0.25, 0.0, 1.0)), a);
}`;

// Plain lines. RADIAL: dim the far side of a sphere-like object so it reads as 3D.
const LINE_VS = /* glsl */`
varying float vF;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * mv;
  #ifdef RADIAL
    vF = dot(normalize(normalMatrix * position), normalize(-mv.xyz));
  #else
    vF = 1.0;
  #endif
}`;
const LINE_FS = COMMON_FS + /* glsl */`
uniform float uAlpha;
varying float vF;
void main() {
  float f = 1.0;
  #ifdef RADIAL
    f = 0.25 + 0.75 * smoothstep(-0.25, 0.5, vF);
  #endif
  float band = holoBand();
  float a = uAlpha * f * holoScan() * (1.0 + band * 1.0) * holoGain();
  gl_FragColor = holoOut(mix(uColor, uHot, clamp(band * 0.6 + uGrab * 0.3, 0.0, 1.0)), a);
}`;

// Round soft points. Positions come from the vertex shader so animation costs no CPU.
// MODE 0: dots on a sphere (earth land), 1: dust orbiting the object, 2: stream from palm to object.
const PTS_VS = /* glsl */`
attribute vec4 aSeed;
uniform float uTime, uPx, uDot;
uniform vec3 uA; uniform vec3 uB; uniform float uSpread, uAmt;
varying float vF; varying float vA;
void main() {
  vec3 p = position;
  float size = uDot;
  vF = 1.0; vA = 1.0;
  #if MODE == 1
    float dir = aSeed.w > 0.5 ? 1.0 : -1.0;
    float ang = aSeed.x * 6.2832 + uTime * (0.10 + 0.22 * aSeed.y) * dir;
    float h = fract(aSeed.z + uTime * (0.025 + 0.03 * aSeed.y));
    float yy = mix(-1.25, 1.25, h);
    float rad = (1.0 + 0.45 * aSeed.y) * sqrt(max(0.0, 1.0 - yy * yy / 1.7));
    p = vec3(cos(ang) * rad, yy, sin(ang) * rad);
    size = uDot * (0.5 + aSeed.y * aSeed.y * 1.5);
    vA = sin(h * 3.14159);
  #elif MODE == 2
    float u = fract(aSeed.x + uTime * (0.18 + 0.22 * aSeed.y));
    p = mix(uA, uB, u);
    vec2 d = uB.xy - uA.xy;
    vec2 nrm = normalize(vec2(-d.y, d.x) + vec2(1e-5));
    float w = (aSeed.z * 2.0 - 1.0) * uSpread * (0.25 + 0.75 * u);
    w += sin(u * 9.0 + aSeed.w * 6.28 + uTime * 2.0) * 0.12 * uSpread;
    p.xy += nrm * w;
    p.z += (aSeed.w - 0.5) * uSpread * 0.5;
    size = uDot * (0.6 + aSeed.y);
    vA = sin(u * 3.14159) * uAmt;
  #endif
  vec4 mv = modelViewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = clamp(size * uPx, 1.6, 64.0);
  #if MODE == 0
    vF = dot(normalize(normalMatrix * p), normalize(-mv.xyz));
  #endif
}`;
const PTS_FS = COMMON_FS + /* glsl */`
uniform float uAlpha;
varying float vF; varying float vA;
void main() {
  float r = length(gl_PointCoord - 0.5) * 2.0;
  float soft = smoothstep(1.0, 0.3, r);
  #if MODE == 0
    float f = 0.28 + 0.72 * smoothstep(-0.15, 0.55, vF);
  #else
    float f = 1.0;
  #endif
  float band = holoBand();
  float a = soft * f * vA * uAlpha * (1.0 + band * 1.2) * holoGain();
  gl_FragColor = holoOut(mix(uColor, uHot, clamp(0.3 * f + band * 0.5, 0.0, 1.0)), a);
}`;

// Flat quads: MODE 0 soft disc, 1 beam (palm at uv.y=0), 2 solid (rings).
const GLOW_VS = /* glsl */`
varying vec2 vUv;
void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;
const GLOW_FS = COMMON_FS + /* glsl */`
uniform float uAlpha, uLen;
varying vec2 vUv;
void main() {
  #if MODE == 0
    float r = length(vUv - 0.5) * 2.0;
    float a = exp(-r * r * 3.5);
  #elif MODE == 1
    float ax = abs(vUv.x * 2.0 - 1.0);
    float a = pow(1.0 - ax, 1.6) * pow(1.0 - vUv.y, 1.25);
    a *= 0.75 + 0.25 * sin(vUv.y * uLen * 30.0 - uTime * 6.0);
  #else
    float a = 1.0;
  #endif
  a *= uAlpha * holoGain();
  gl_FragColor = holoOut(mix(uColor, uHot, 0.3 + 0.4 * clamp(a, 0.0, 1.0)), a);
}`;

function makeUniforms() {
  return {
    uTime: { value: 0 }, uFlicker: { value: 1 }, uOpacity: { value: 0 }, uGrab: { value: 0 },
    uScan: { value: 2 }, uSweep: { value: new THREE.Vector2(0, 100) },
    uPx: { value: 100 },  // device px per model unit (object scale)
    uPxW: { value: 100 }, // device px per world unit
    uColor: { value: new THREE.Vector3(0.0, 0.8, 1.0) },
    uHot: { value: new THREE.Vector3(0.7, 0.96, 1.0) },
  };
}

// Materials are cached for the scene's lifetime and disposed once in scene.dispose().
function makeMaterials(U) {
  const cache = new Map();
  const additive = {
    transparent: true, depthWrite: false, depthTest: false, blending: THREE.CustomBlending,
    blendEquation: THREE.AddEquation, blendSrc: THREE.OneFactor, blendDst: THREE.OneFactor,
    blendSrcAlpha: THREE.OneFactor, blendDstAlpha: THREE.OneFactor,
  };
  const get = (kind, o, make) => {
    const key = kind + JSON.stringify(o);
    let m = cache.get(key);
    if (!m) { m = make(); cache.set(key, m); }
    return m;
  };
  const mk = (vs, fs, uniforms, extra) => new THREE.ShaderMaterial({
    ...additive, vertexShader: vs, fragmentShader: fs, uniforms: { ...U, ...uniforms }, ...extra,
  });
  const v = (value) => ({ value });
  return {
    // o: { base, rim, pow, core, wire, side }
    surf: (o) => get('s', o, () => mk(SURF_VS, SURF_FS,
      { uBase: v(o.base ?? 0), uRim: v(o.rim ?? 1), uPow: v(o.pow ?? 2.5), uCore: v(o.core ?? 0) },
      { wireframe: !!o.wire, side: THREE.DoubleSide })),
    // o: { alpha, radial }
    line: (o) => get('l', o, () => mk(LINE_VS, LINE_FS, { uAlpha: v(o.alpha ?? 0.5) },
      o.radial ? { defines: { RADIAL: 1 } } : {})),
    // o: { mode 0|1|2, alpha, dot (size, in units), unit: 'uPx'|'uPxW' }
    pts: (o) => get('p', o, () => mk(PTS_VS, PTS_FS,
      { uAlpha: v(o.alpha ?? 1), uDot: v(o.dot ?? 0.02), uPx: o.unit === 'uPxW' ? U.uPxW : U.uPx,
        uA: v(new THREE.Vector3()), uB: v(new THREE.Vector3()), uSpread: v(0.1), uAmt: v(1) },
      { defines: { MODE: o.mode ?? 0 } })),
    glow: (o) => get('g', o, () => mk(GLOW_VS, GLOW_FS, { uAlpha: v(o.alpha ?? 1), uLen: v(1) },
      { defines: { MODE: o.mode ?? 0 }, side: THREE.DoubleSide })),
    dispose() { cache.forEach((m) => m.dispose()); cache.clear(); },
  };
}

// ------------------------------------------------------------------ geometry helpers
const _v = new THREE.Vector3(), _c = new THREE.Vector3(), _box = new THREE.Box3();

function segmentsGeo(pos) {
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  return g;
}

// Circle of `n` segments in the plane spanned by unit axes (ux, uy), as line-segment pairs.
function circlePositions(out, r, n, ax = 0, ay = 1, cx = 0, cy = 0, cz = 0) {
  for (let i = 0; i < n; i++) {
    for (const t of [i, i + 1]) {
      const a = (t / n) * TAU, c = Math.cos(a) * r, s = Math.sin(a) * r;
      const p = [cx, cy, cz]; p[ax] += c; p[ay] += s;
      out.push(p[0], p[1], p[2]);
    }
  }
}

function countTris(root) {
  let n = 0;
  root.traverse((o) => {
    if (!o.isMesh || o.userData.wire) return;
    const g = o.geometry;
    n += (g.index ? g.index.count : g.attributes.position.count) / 3;
  });
  return Math.floor(n);
}

function disposeTree(root) {
  root.traverse((o) => {
    if (o.geometry) o.geometry.dispose();
    if (o.skeleton) o.skeleton.dispose();
  });
}

function disposeMaterial(m) {
  for (const k in m) if (m[k] && m[k].isTexture) m[k].dispose();
  m.dispose();
}

// Scale/centre `content` so every vertex lies within a sphere of radius 1 around the origin.
function fitUnit(content) {
  const wrap = new THREE.Group();
  wrap.add(content);
  wrap.updateMatrixWorld(true);
  const each = (fn) => content.traverse((o) => {
    if (!o.isMesh) return;
    const n = o.geometry.attributes.position.count;
    for (let i = 0; i < n; i++) { o.getVertexPosition(i, _v); fn(_v.applyMatrix4(o.matrixWorld)); }
  });
  _box.makeEmpty();
  each((p) => _box.expandByPoint(p));
  if (_box.isEmpty()) return wrap;
  _box.getCenter(_c);
  let r2 = 1e-12;
  each((p) => { r2 = Math.max(r2, p.distanceToSquared(_c)); });
  const s = 1 / Math.sqrt(r2);
  content.scale.setScalar(s);
  content.position.copy(_c).multiplyScalar(-s);
  return wrap;
}

// ------------------------------------------------------------------ built-in models
// Each builder returns { group, tris, update?(t, dt), dispose?() }.
function buildSphere(M) {
  const g = new THREE.Group(), pos = [];
  const R = 0.96;
  for (let lat = -75; lat <= 75; lat += 15) {
    const phi = lat * Math.PI / 180;
    circlePositions(pos, R * Math.cos(phi), 64, 0, 2, 0, R * Math.sin(phi), 0);
  }
  for (let i = 0; i < 12; i++) { // meridians: full circles through the poles, rotated about Y
    const c = [];
    circlePositions(c, R, 64, 0, 1);
    const m = new THREE.Matrix4().makeRotationY((i / 12) * Math.PI);
    for (let k = 0; k < c.length; k += 3) { _v.set(c[k], c[k + 1], c[k + 2]).applyMatrix4(m); pos.push(_v.x, _v.y, _v.z); }
  }
  const wire = new THREE.LineSegments(segmentsGeo(pos), M.line({ alpha: 0.55, radial: true }));
  const body = new THREE.Mesh(new THREE.SphereGeometry(R, 32, 20), M.surf({ base: 0.02, rim: 0.5, pow: 2.6 }));
  const core = new THREE.Mesh(new THREE.SphereGeometry(0.42, 20, 14), M.surf({ base: 0, rim: 0.1, pow: 1.5, core: 0.55 }));
  const orbit = [];
  circlePositions(orbit, 1.0, 96, 0, 2);
  const ring = new THREE.LineSegments(segmentsGeo(orbit), M.line({ alpha: 0.5 }));
  ring.rotation.x = 0.35;
  const spin = new THREE.Group();
  spin.add(wire, body);
  g.add(spin, core, ring);
  return {
    group: g, tris: countTris(g),
    update(t) { spin.rotation.y = t * 0.3; ring.rotation.z = t * 0.4; core.scale.setScalar(1 + 0.04 * Math.sin(t * 2.2)); },
  };
}

function buildCube(M) {
  const g = new THREE.Group();
  const h = 0.56; // corner distance = h * sqrt(3) < 1
  const outer = new THREE.Group();
  const box = new THREE.BoxGeometry(2 * h, 2 * h, 2 * h);
  outer.add(
    new THREE.LineSegments(new THREE.EdgesGeometry(box), M.line({ alpha: 0.85, radial: true })),
    new THREE.Mesh(box, M.surf({ base: 0.02, rim: 0.45, pow: 2 })));
  const mid = new THREE.Group();
  const ico = new THREE.IcosahedronGeometry(0.66, 0);
  mid.add(
    new THREE.LineSegments(new THREE.EdgesGeometry(ico), M.line({ alpha: 0.7, radial: true })),
    new THREE.Mesh(ico, M.surf({ base: 0.015, rim: 0.4, pow: 1.8 })));
  const inner = new THREE.Group();
  const small = new THREE.BoxGeometry(0.34, 0.34, 0.34);
  inner.add(
    new THREE.LineSegments(new THREE.EdgesGeometry(small), M.line({ alpha: 0.9, radial: true })),
    new THREE.Mesh(small, M.surf({ base: 0.03, rim: 0.5, pow: 1.6 })));
  const core = new THREE.Mesh(new THREE.SphereGeometry(0.14, 12, 8), M.surf({ base: 0, rim: 0, core: 1.0 }));
  g.add(outer, mid, inner, core);
  return {
    group: g, tris: countTris(g),
    update(t) {
      outer.rotation.set(t * 0.22, t * 0.31, 0);
      mid.rotation.set(-t * 0.45, t * 0.3, t * 0.2);
      inner.rotation.set(t * 0.7, -t * 0.55, 0);
      core.scale.setScalar(1 + 0.12 * Math.sin(t * 2.6));
    },
  };
}

function buildEarth(M) {
  const g = new THREE.Group(), spin = new THREE.Group();
  const R = 0.93;
  // Land dots: Fibonacci sphere sampled against the 1-degree land mask.
  const land = decodeLand(), N = 14000, pts = [], seeds = [];
  const golden = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < N; i++) {
    const y = 1 - (2 * (i + 0.5)) / N, rr = Math.sqrt(1 - y * y), a = i * golden;
    const x = Math.cos(a) * rr, z = Math.sin(a) * rr;
    const lon = Math.atan2(x, z), lat = Math.asin(y); // lon 0 faces +z, east toward +x
    const px = Math.min(LAND_W - 1, Math.floor(((lon + Math.PI) / TAU) * LAND_W));
    const py = Math.min(LAND_H - 1, Math.floor(((Math.PI / 2 - lat) / Math.PI) * LAND_H));
    if (land[py * LAND_W + px]) { pts.push(x * R, y * R, z * R); seeds.push(0, 0, 0, 0); }
  }
  const dots = new THREE.BufferGeometry();
  dots.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3));
  dots.setAttribute('aSeed', new THREE.Float32BufferAttribute(seeds, 4));
  const land3d = new THREE.Points(dots, M.pts({ mode: 0, alpha: 1, dot: 0.026 }));
  land3d.frustumCulled = false;

  const grat = [];
  for (let lat = -60; lat <= 60; lat += 30) {
    const phi = lat * Math.PI / 180;
    circlePositions(grat, R * 1.003 * Math.cos(phi), 72, 0, 2, 0, R * 1.003 * Math.sin(phi), 0);
  }
  for (let i = 0; i < 12; i++) {
    const c = [], m = new THREE.Matrix4().makeRotationY((i / 12) * Math.PI);
    circlePositions(c, R * 1.003, 72, 0, 1);
    for (let k = 0; k < c.length; k += 3) { _v.set(c[k], c[k + 1], c[k + 2]).applyMatrix4(m); grat.push(_v.x, _v.y, _v.z); }
  }
  const graticule = new THREE.LineSegments(segmentsGeo(grat), M.line({ alpha: 0.2, radial: true }));
  const body = new THREE.Mesh(new THREE.SphereGeometry(R, 40, 24), M.surf({ base: 0.02, rim: 0.5, pow: 2.6 }));
  const air = new THREE.Mesh(new THREE.SphereGeometry(0.995, 40, 24), M.surf({ base: 0, rim: 1.0, pow: 5 }));
  const ringPos = [];
  circlePositions(ringPos, 1.0, 120, 0, 2);
  const ring = new THREE.LineSegments(segmentsGeo(ringPos), M.line({ alpha: 0.45 }));
  ring.rotation.set(0.4, 0, -0.41); // axial-tilt style orbit ring
  spin.add(land3d, graticule);
  g.add(spin, body, air, ring);
  spin.rotation.z = -0.2;
  return { group: g, tris: countTris(g), update(t) { spin.rotation.y = t * 0.15; } };
}

// ---- procedural human skeleton (metres, feet at y=0, facing +z), merged into one geometry
function buildSkeletonGeometry() {
  const parts = [];
  const V = (x, y, z) => new THREE.Vector3(x, y, z);
  const UP = V(0, 1, 0);
  const q = new THREE.Quaternion(), m4 = new THREE.Matrix4(), one = V(1, 1, 1);
  const add = (geo, matrix) => {
    geo.applyMatrix4(matrix);
    geo.deleteAttribute('uv');
    parts.push(geo.index ? geo.toNonIndexed() : geo);
  };
  const lerp = (a, b, t) => a + (b - a) * t;
  const table = (tab, y) => { // piecewise-linear lookup, table sorted by descending y
    if (y >= tab[0][0]) return tab[0][1];
    for (let i = 0; i < tab.length - 1; i++) {
      if (y >= tab[i + 1][0]) return lerp(tab[i][1], tab[i + 1][1], (tab[i][0] - y) / (tab[i][0] - tab[i + 1][0]));
    }
    return tab[tab.length - 1][1];
  };
  const ell = (c, rx, ry, rz, quat = q.identity(), seg = 8) =>
    add(new THREE.SphereGeometry(1, seg, Math.ceil(seg * 0.65)), m4.compose(c, quat, V(rx, ry, rz)));
  const knob = (c, r, sx = 1, sy = 1, sz = 1) => ell(c, r * sx, r * sy, r * sz);
  const orient = (a, b) => q.clone().setFromUnitVectors(UP, V().subVectors(b, a).normalize());
  // tapered shaft from a (radius r0) to b (radius r1), optional end knobs
  const bone = (a, b, r0, r1 = r0, k0 = 0, k1 = 0, seg = 6) => {
    const len = a.distanceTo(b);
    add(new THREE.CylinderGeometry(r1, r0, len, seg, 1, true),
      m4.compose(V().addVectors(a, b).multiplyScalar(0.5), orient(a, b), one));
    if (k0) knob(a, k0);
    if (k1) knob(b, k1);
  };
  const plate = (a, b, wx, tz) => // flat box from a to b (sternum)
    add(new THREE.BoxGeometry(wx, a.distanceTo(b), tz),
      m4.compose(V().addVectors(a, b).multiplyScalar(0.5), orient(a, b), one));
  const tube = (pts, r, segs = 12) =>
    add(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts), segs, r, 4, false), m4.identity());
  const tri = (a, b, c, t) => { // thin triangular prism
    const n = V().crossVectors(V().subVectors(b, a), V().subVectors(c, a)).normalize().multiplyScalar(t / 2);
    const top = [a, b, c].map((p) => p.clone().add(n)), bot = [a, b, c].map((p) => p.clone().sub(n));
    const f = [top[0], top[1], top[2], bot[0], bot[2], bot[1]];
    for (let i = 0; i < 3; i++) { const j = (i + 1) % 3; f.push(top[i], bot[i], bot[j], top[i], bot[j], top[j]); }
    const geo = new THREE.BufferGeometry().setFromPoints(f);
    geo.computeVertexNormals();
    parts.push(geo);
  };
  const both = (fn) => { fn(1); fn(-1); };

  // --- spine: 7 cervical, 12 thoracic, 5 lumbar vertebrae along an S-curve
  const zTab = [[1.55, -.03], [1.49, -.045], [1.43, -.05], [1.35, -.075], [1.25, -.085], [1.15, -.07],
    [1.07, -.045], [0.99, -.025], [0.915, -.035], [0.89, -.045], [0.78, -.085]];
  const zAt = (y) => table(zTab, y);
  const yThor = [];
  const verts = [];
  for (let i = 0; i < 7; i++) verts.push({ y: lerp(1.545, 1.43, i / 6), r: lerp(.012, .017, i / 6), h: .016, sp: [.028, .012], tp: .025 });
  for (let i = 0; i < 12; i++) { const y = lerp(1.415, 1.105, i / 11); yThor.push(y); verts.push({ y, r: lerp(.017, .026, i / 11), h: lerp(.019, .024, i / 11), sp: [.036, .03], tp: .035 }); }
  for (let i = 0; i < 5; i++) verts.push({ y: lerp(1.07, 0.915, i / 4), r: lerp(.028, .031, i / 4), h: .026, sp: [.03, .006], tp: .045 });
  for (const v of verts) {
    const z = zAt(v.y), dz = (zAt(v.y + .01) - zAt(v.y - .01)) / .02;
    const axis = V(0, 1, dz).normalize(), c = V(0, v.y, z);
    add(new THREE.CylinderGeometry(v.r * .9, v.r, v.h, 7, 1),
      m4.compose(c, q.clone().setFromUnitVectors(UP, axis), one));
    bone(V(0, v.y, z - v.r * .8), V(0, v.y - v.sp[1], z - v.r - v.sp[0]), .005, .003, 0, .004, 4);
    both((s) => bone(V(s * v.r * .7, v.y, z - v.r * .3), V(s * (v.r + v.tp), v.y + .003, z - v.r * .7), .0045, .0035, 0, .004, 4));
  }

  // --- ribcage: 12 pairs, ellipse arcs from the spine; true ribs end on the sternum, false/floating ones stop short
  const szTab = [[1.405, .035], [1.37, .05], [1.30, .078], [1.22, .102], [1.15, .112], [1.11, .108]];
  const A = [.065, .085, .10, .115, .13, .14, .148, .15, .145, .135, .12, .10];
  const XF = [.024, .024, .024, .024, .024, .024, .024, .06, .085, .105, -1, -1];
  for (let i = 0; i < 12; i++) {
    const y0 = yThor[i], z0 = zAt(y0) - .012, a = A[i];
    const drop = i < 7 ? .045 + .01 * i : [.11, .115, .12, .1, .08][i - 7];
    let phiMax, b;
    if (XF[i] > 0) {
      phiMax = Math.PI - Math.asin(XF[i] / a);
      b = (table(szTab, y0 - drop) - (i < 7 ? 0 : .0125 * (i - 6)) - z0) / (1 - Math.cos(phiMax));
    } else { phiMax = i === 10 ? 1.5 : 1.3; b = .055 - .01 * (i - 10); }
    const phi0 = Math.asin(Math.min(1, .03 / a)), pts = [];
    for (let k = 0; k <= 12; k++) {
      const u = k / 12, phi = lerp(phi0, phiMax, u);
      pts.push(V(a * Math.sin(phi), y0 - drop * Math.pow(u, 1.3), z0 + b * (1 - Math.cos(phi))));
    }
    both((s) => tube(pts.map((p) => V(s * p.x, p.y, p.z)), .0075, 14));
  }
  plate(V(0, 1.405, .036), V(0, 1.355, .056), .055, .012);       // manubrium
  plate(V(0, 1.355, .056), V(0, 1.15, .112), .038, .011);        // sternal body
  bone(V(0, 1.15, .112), V(0, 1.11, .106), .012, .003);          // xiphoid

  // --- shoulder girdle
  both((s) => {
    const S = (x, y, z) => V(s * x, y, z);
    tube([S(.015, 1.395, .045), S(.09, 1.415, .055), S(.15, 1.42, .04), S(.195, 1.41, -.005)], .0075, 10);
    knob(S(.195, 1.41, -.005), .011);
    tri(S(.04, 1.385, -.105), S(.175, 1.375, -.035), S(.075, 1.2, -.105), .006); // scapula blade
    bone(S(.045, 1.345, -.105), S(.19, 1.415, -.02), .006, .005, .005, .008);     // scapular spine
    // arm: humerus, radius + ulna, hand
    const sh = S(.19, 1.38, -.01), el = S(.225, 1.075, -.01), wr = S(.245, .82, .03);
    knob(sh, .024);
    bone(sh, el, .0125, .011, 0, .017);
    bone(el.clone().add(V(0, -.012, .014)), wr.clone().add(V(0, 0, .013)), .008, .0085, 0, .015);  // radius
    bone(el.clone().add(V(0, 0, -.012)), wr.clone().add(V(0, 0, -.009)), .0085, .006, .017, .008);        // ulna
    for (let r = 0; r < 2; r++) for (let c = 0; c < 4; c++) knob(wr.clone().add(V(0, -.012 - r * .012, -.018 + c * .012)), .0085); // carpals
    const fingers = [ // z offset, metacarpal length, phalanx lengths
      [.021, .066, [.040, .024, .020]], [.007, .069, [.044, .027, .021]],
      [-.008, .064, [.041, .025, .020]], [-.022, .058, [.032, .018, .017]]];
    for (const [dz, ml, ph] of fingers) {
      let p = wr.clone().add(V(0, -.03, dz * .7));
      let k = p.clone().add(V(0, -ml, dz * .5));
      bone(p, k, .0058, .0062, 0, .0072);
      let ang = .12;
      for (const L of ph) {
        const nxt = k.clone().add(V(-s * Math.sin(ang) * L, -Math.cos(ang) * L, 0));
        bone(k, nxt, .0055, .0045, 0, .0052);
        k = nxt; ang += .3;
      }
    }
    let t0 = wr.clone().add(V(-s * .004, -.02, .02));
    for (const [dx, dy, dz, r] of [[-.012, -.04, .018, .0075], [-.012, -.022, .012, .0065], [-.012, -.018, .008, .0055]]) {
      const nxt = t0.clone().add(V(s * dx, dy, dz));
      bone(t0, nxt, r, r * .85, 0, r * 1.1);
      t0 = nxt;
    }
  });

  // --- pelvis
  both((s) => {
    const S = (x, y, z) => V(s * x, y, z);
    const sacroIliac = S(.04, .95, -.06), asis = S(.14, 1.02, .075);
    const u = V().subVectors(asis, sacroIliac).setY(0).normalize();
    const nrm = V(u.z, 0, -u.x), basis = new THREE.Matrix4().makeBasis(nrm, UP, u);
    ell(V().addVectors(sacroIliac, asis).multiplyScalar(.5).setY(.99), .012, .065, .085, new THREE.Quaternion().setFromRotationMatrix(basis));
    knob(asis, .012);
    tube([S(.045, .985, -.075), S(.1, 1.05, -.05), S(.15, 1.05, .01), asis, S(.12, .97, .07)], .006, 10); // iliac crest
    const ac = S(.08, .9, 0);
    ell(ac, .006, .03, .03, new THREE.Quaternion().setFromAxisAngle(UP, s * -.2)); // acetabulum
    tube([ac, S(.05, .875, .04), S(.012, .86, .066)], .0085, 6);                  // pubis
    tube([ac, S(.07, .845, -.025), S(.06, .82, -.045), S(.04, .83, .0), S(.015, .845, .045), S(.012, .86, .066)], .007, 12); // ischium + obturator loop
    // leg
    const hd = S(.075, .885, .005), gt = S(.125, .862, -.008), kn = S(.065, .49, .008);
    knob(hd, .025);
    bone(hd, S(.115, .855, 0), .011, .013);
    knob(gt, .019, 1, 1.3, 1);
    bone(S(.115, .855, 0), kn, .0165, .015, 0, .0);
    knob(kn.clone().add(V(s * .012, -.012, 0)), .023, 1.2, .9, 1.1);
    knob(kn.clone().add(V(-s * .012, -.012, 0)), .023, 1.2, .9, 1.1);
    knob(S(.065, .488, .045), .02, 1, 1.15, .6);                                 // patella
    const tp = S(.062, .462, .008), an = S(.058, .075, 0);
    knob(tp, .026, 1.4, .55, 1.2);
    bone(tp, an, .0145, .012, 0, .014);                                          // tibia
    bone(S(.092, .44, -.005), S(.082, .08, -.005), .0075, .0065, .011, .012);    // fibula
    // foot
    knob(S(.063, .062, -.002), .02);                                             // talus
    ell(S(.065, .032, -.04), .02, .022, .038);                                   // calcaneus
    for (let k = 0; k < 3; k++) knob(S(.052 + k * .014, .03, .05), .011, 1, .8, 1);
    for (let k = 0; k < 5; k++) {
      const x = [.036, .048, .06, .072, .084][k], toe = [.03, .02, .0185, .0165, .0145][k];
      const m0 = S(x, .026, .06), m1 = S(x + (k - 2) * .0035, .017, .135);
      bone(m0, m1, .0075, .0065, 0, .0075);
      const p1 = S(x + (k - 2) * .005, .013, .135 + toe);
      bone(m1, p1, .0058, .0048, 0, .0052);
      bone(p1, S(x + (k - 2) * .0055, .01, .135 + toe + toe * .7), .0048, .0035, 0, .0045);
    }
  });
  // sacrum + coccyx
  add(new THREE.CylinderGeometry(.045, .014, .125, 6, 1), m4.compose(V(0, .835, -.066), q.clone().setFromAxisAngle(V(1, 0, 0), -.45), V(1, 1, .45)));
  for (let k = 0; k < 4; k++) knob(V(0, .765 - k * .014, -.095 + k * .01), .009 - k * .001);

  // --- skull: cranium, face, cheekbones, eye sockets, nose, teeth, mandible
  ell(V(0, 1.635, -.005), .077, .092, .098, q.identity(), 14);   // cranium
  ell(V(0, 1.578, .058), .048, .05, .04);
  both((s) => {
    tube([V(s * .062, 1.595, .075), V(s * .078, 1.598, .035), V(s * .082, 1.594, -.005)], .0055, 6);
    knob(V(s * .056, 1.595, .082), .013);
    add(new THREE.TorusGeometry(.0185, .0042, 5, 14), m4.compose(V(s * .032, 1.612, .099), q.identity(), one));
    ell(V(s * .08, 1.585, -.01), .008, .016, .012);                               // ear / mastoid
  });
  bone(V(0, 1.614, .1), V(-.013, 1.577, .1), .003, .003);
  bone(V(0, 1.614, .1), V(.013, 1.577, .1), .003, .003);
  bone(V(-.013, 1.577, .1), V(.013, 1.577, .1), .003, .003);
  for (let k = 0; k < 10; k++) {                                                  // teeth, upper and lower arch
    const th = ((k - 4.5) / 4.5) * 1.15, x = .034 * Math.sin(th), z = .09 - .024 * (1 - Math.cos(th));
    for (const y of [1.553, 1.538]) {
      add(new THREE.BoxGeometry(.0072, .0105, .0055), m4.compose(V(x, y, z), q.clone().setFromAxisAngle(UP, -th), one));
    }
  }
  const jaw = [[-.065, 1.6, -.012], [-.062, 1.555, -.008], [-.057, 1.525, 0], [-.045, 1.512, .045], [-.02, 1.505, .078], [0, 1.502, .088]];
  const jawPts = jaw.map((p) => V(...p));
  tube(jawPts.concat(jaw.slice(0, -1).reverse().map(([x, y, z]) => V(-x, y, z))), .0078, 24);
  both((s) => ell(V(s * .063, 1.555, -.005), .004, .03, .018));
  knob(V(0, 1.5, .088), .011, 1.5, .8, .8);
  bone(V(0, 1.545, -.03), V(0, 1.52, -.03), .016, .016); // atlas/axis bridge below the skull

  const merged = mergeGeometries(parts, false);
  parts.forEach((p) => p.dispose());
  return merged;
}

function buildSkeleton(M) {
  const geo = buildSkeletonGeometry();
  const fill = new THREE.Mesh(geo, M.surf({ base: 0.06, rim: 0.9, pow: 1.8 }));
  const wire = new THREE.Mesh(geo, M.surf({ base: 0.1, rim: 0.35, pow: 1.5, wire: true }));
  wire.userData.wire = true;
  const content = new THREE.Group();
  content.add(fill, wire);
  fill.frustumCulled = wire.frustumCulled = false;
  const group = fitUnit(content);
  return { group, tris: countTris(group), dispose: () => disposeTree(group) };
}

// ---- GLB (robot + user models)
const loader = new GLTFLoader();
// Hologram skin ignores textures, so never decode them (saves time and blocks decompression bombs).
loader.register(() => ({ name: 'HoloNoTextures', loadTexture: () => Promise.resolve(null) }));
// The built-in WebP/AVIF texture plugins are registered first and would win: put ours first so no texture is ever decoded.
loader.pluginCallbacks.unshift(loader.pluginCallbacks.pop());

const cleanError = (e) => String((e && e.message) || e).replace(/^THREE\.\w+:\s*/, '').slice(0, 160);

async function buildGLB(M, buf) {
  const { json } = validateGLB(buf); // throws a readable Error
  let gltf;
  try { gltf = await loader.parseAsync(buf, ''); } catch (e) { throw new Error('Could not read model: ' + cleanError(e)); }
  const root = gltf.scene || (gltf.scenes && gltf.scenes[0]);
  const fail = (msg) => { if (root) disposeTree(root); throw new Error(msg); };
  if (!root) fail('Model has no scene');

  const meshes = [], junk = [];
  root.traverse((o) => {
    if (o.isMesh) meshes.push(o); else if (o.isLine || o.isPoints || o.isLight || o.isCamera) junk.push(o);
  });
  junk.forEach((o) => { if (o.geometry) o.geometry.dispose(); o.removeFromParent(); });
  if (!meshes.length) fail('Model contains no meshes');
  const tris = countTris(root);
  if (tris > MAX_TRIANGLES) fail(`Model is too detailed (${tris.toLocaleString('en-US')} triangles, limit ${MAX_TRIANGLES.toLocaleString('en-US')})`);

  const skin = M.surf({ base: 0.07, rim: 0.9, pow: 2.2 });
  const wireMat = M.surf({ base: 0.09, rim: 0.3, pow: 1.5, wire: true });
  for (const mesh of meshes) {
    (Array.isArray(mesh.material) ? mesh.material : [mesh.material]).forEach(disposeMaterial);
    mesh.material = skin;
    mesh.frustumCulled = false;
    if (!mesh.geometry.attributes.normal) mesh.geometry.computeVertexNormals();
    const w = mesh.clone(false); // shares geometry + skeleton, so it animates with the original
    w.name = '';
    w.material = wireMat;
    w.userData.wire = true;
    if (mesh.morphTargetInfluences) w.morphTargetInfluences = mesh.morphTargetInfluences;
    mesh.parent.add(w);
  }

  let mixer = null;
  if (gltf.animations.length) {
    mixer = new THREE.AnimationMixer(root);
    mixer.clipAction(THREE.AnimationClip.findByName(gltf.animations, 'Idle') || gltf.animations[0]).play();
    mixer.update(0);
  }
  const group = fitUnit(root);
  return {
    group, tris, json,
    update: (t, dt) => { if (mixer) mixer.update(dt); },
    dispose() { if (mixer) { mixer.stopAllAction(); mixer.uncacheRoot(root); } disposeTree(group); },
  };
}

// ------------------------------------------------------------------ projector, beam, particles
function buildProjector(M) {
  const g = new THREE.Group(), mats = [];
  const flat = new THREE.Group(); // lies on the palm: tilted so it reads as an ellipse
  flat.rotation.x = -1.17;
  // each part's base alpha is remembered so render() can fade the whole projector with one factor
  const part = (obj, a) => { obj.material.userData.a0 = a; mats.push(obj.material); obj.frustumCulled = false; return obj; };
  const glowMesh = (geo, mode, a) => part(new THREE.Mesh(geo, M.glow({ mode, alpha: a })), a);
  const disc = glowMesh(new THREE.PlaneGeometry(3.2, 3.2), 0, 0.5);
  const ring1 = glowMesh(new THREE.RingGeometry(0.96, 1.0, 96), 2, 0.9);
  const ring2 = glowMesh(new THREE.RingGeometry(1.34, 1.355, 96), 2, 0.4);
  const ringCore = glowMesh(new THREE.RingGeometry(0.3, 0.315, 64), 2, 0.5);
  const tickPos = [];
  for (let i = 0; i < 72; i++) {
    const a = (i / 72) * TAU, c = Math.cos(a), s = Math.sin(a), r1 = i % 6 === 0 ? 1.14 : 1.08;
    tickPos.push(c * 1.03, s * 1.03, 0, c * r1, s * r1, 0);
  }
  const ticks = part(new THREE.LineSegments(segmentsGeo(tickPos), M.line({ alpha: 0.9 })), 0.9);
  const dashPos = [];
  for (let i = 0; i < 24; i++) {
    const a0 = (i / 24) * TAU, a1 = a0 + TAU / 24 * 0.55;
    for (const [x, y] of [[a0, 0], [a1, 0]]) dashPos.push(Math.cos(x) * 0.62, Math.sin(x) * 0.62, 0);
  }
  const dash = part(new THREE.LineSegments(segmentsGeo(dashPos), M.line({ alpha: 0.7 })), 0.7);
  flat.add(disc, ring1, ring2, ringCore, ticks, dash);
  g.add(flat);
  return { group: g, ticks, dash, mats };
}

function buildBeam(M) {
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute([-.25, 0, 0, .25, 0, 0, -.5, 1, 0, .5, 1, 0], 3));
  geo.setAttribute('uv', new THREE.Float32BufferAttribute([0, 0, 1, 0, 0, 1, 1, 1], 2));
  geo.setIndex([0, 1, 2, 2, 1, 3]);
  const mat = M.glow({ mode: 1, alpha: 0.6 });
  mat.userData.a0 = 0.6;
  const mesh = new THREE.Mesh(geo, mat);
  mesh.frustumCulled = false;
  return mesh;
}

function particleGeo(n, seedFn) {
  const g = new THREE.BufferGeometry(), s = new Float32Array(n * 4);
  for (let i = 0; i < s.length; i++) s[i] = seedFn(i);
  g.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(n * 3), 3));
  g.setAttribute('aSeed', new THREE.Float32BufferAttribute(s, 4));
  return g;
}

// Lock-on reticle shown while pinched: four arcs with inward notches, drawn around the unit sphere.
function buildReticle(M) {
  const pos = [];
  for (let i = 0; i < 4; i++) {
    const a0 = i * Math.PI / 2 + 0.3, n = 10;
    for (let k = 0; k < n; k++) {
      const u0 = a0 + (k / n) * 0.9, u1 = a0 + ((k + 1) / n) * 0.9;
      pos.push(Math.cos(u0), Math.sin(u0), 0, Math.cos(u1), Math.sin(u1), 0);
    }
    const mid = a0 + 0.45;
    pos.push(Math.cos(mid), Math.sin(mid), 0, Math.cos(mid) * 0.9, Math.sin(mid) * 0.9, 0);
  }
  const mesh = new THREE.LineSegments(segmentsGeo(pos), M.line({ alpha: 1, reticle: 1 }));
  mesh.frustumCulled = false;
  return mesh;
}

// ------------------------------------------------------------------ the scene
export async function createScene({ canvas, onError }) {
  let renderer;
  try {
    // MSAA only on low-DPI screens: at dpr >= 2 it costs a lot of fill rate for little visible gain.
    const antialias = (window.devicePixelRatio || 1) < 1.75;
    renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias, premultipliedAlpha: true, powerPreference: 'high-performance' });
  } catch (e) {
    throw new Error('WebGL is not available (or this canvas belonged to a closed scene; use a fresh canvas): ' + cleanError(e));
  }
  if (renderer.getContext().isContextLost()) {
    renderer.dispose();
    throw new Error('WebGL context is lost (use a fresh canvas)');
  }
  renderer.setClearColor(0x000000, 0);

  const U = makeUniforms(), M = makeMaterials(U);
  const world = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(FOV, 1, 0.1, 100);
  camera.position.set(0, 0, CAM_Z);

  // objPos: position + uniform scale (no rotation); rot: user rotation; holder: current model
  const objPos = new THREE.Group(), rot = new THREE.Group(), holder = new THREE.Group();
  rot.add(holder);
  const tgtQ = new THREE.Quaternion();   // wanted orientation; rot.quaternion slerps toward it
  const reticle = buildReticle(M);
  const dust = new THREE.Points(particleGeo(90, () => Math.random()), M.pts({ mode: 1, alpha: 0.9, dot: 0.02 }));
  dust.frustumCulled = false;
  objPos.add(rot, dust, reticle);
  const projector = buildProjector(M), beam = buildBeam(M);
  const stream = new THREE.Points(particleGeo(70, () => Math.random()), M.pts({ mode: 2, alpha: 1, dot: 0.02, unit: 'uPxW' }));
  stream.frustumCulled = false;
  const streamU = stream.material.uniforms;
  world.add(projector.group, beam, stream, objPos);

  // --- state (scalars only: render() allocates nothing)
  const cur = { x: 0.5, y: 0.5, size: 0.3, ax: 0.5, ay: 0.7, asize: 0.2, anchor: 0, grab: 0, vis: 0 };
  const tgt = { x: 0.5, y: 0.5, size: 0.3, ax: 0.5, ay: 0.7, asize: 0.2, anchor: 0, grab: 0, vis: 0 };
  let W = 640, H = 480, pr = 1, halfW = HALF_H * (W / H);
  let lastT = -1, disposed = false, lost = false, errored = false, cleared = false, seq = 0;
  let model = null, modelId = null, modelTris = 0, poseVisible = false;
  const userBufs = new Map();
  let robotBuf = null;

  const onLost = (e) => {
    e.preventDefault();
    lost = true;
    if (!errored) { errored = true; if (onError) onError(new Error('WebGL context lost')); }
  };
  const onRestored = () => { lost = false; };
  canvas.addEventListener('webglcontextlost', onLost);
  canvas.addEventListener('webglcontextrestored', onRestored);

  const alive = () => { if (disposed) throw new Error('Hologram scene was closed'); };

  function resize(w, h, dpr) {
    if (disposed) return;
    W = Math.max(1, Math.floor(w)); H = Math.max(1, Math.floor(h));
    pr = Math.min(dpr || 1, 2);
    renderer.setPixelRatio(pr);
    renderer.setSize(W, H, false);
    camera.aspect = W / H;
    camera.updateProjectionMatrix();
    halfW = HALF_H * camera.aspect;
    U.uScan.value = TAU / (3.2 * pr);
  }
  resize(canvas.clientWidth || 640, canvas.clientHeight || 480, window.devicePixelRatio || 1);

  // Build the new model first so a failed load keeps the old one on screen.
  async function show(id, make) {
    alive();
    const mine = ++seq;
    const next = await make();
    if (!next.dispose) next.dispose = () => disposeTree(next.group);
    if (disposed || mine !== seq) { next.dispose(); alive(); return; }
    if (model) { holder.remove(model.group); model.dispose(); }
    model = next; modelId = id; modelTris = next.tris;
    holder.add(next.group);
    if (next.update) next.update(lastT < 0 ? 0 : lastT, 0);
  }

  const builders = {
    sphere: () => buildSphere(M),
    cube: () => buildCube(M),
    earth: () => buildEarth(M),
    skeleton: () => buildSkeleton(M),
    robot: async () => {
      if (!robotBuf) {
        let res;
        try { res = await fetch(ROBOT_URL); } catch { throw new Error('Could not load the robot model'); }
        if (!res.ok) throw new Error(`Could not load the robot model (HTTP ${res.status})`);
        robotBuf = await res.arrayBuffer();
      }
      return buildGLB(M, robotBuf);
    },
  };

  const clampNum = (v, lo, hi, keep) => (Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : keep);
  const ease = (a, b, k) => a + (b - a) * k;

  const scene = {
    models: MODELS.map((m) => ({ ...m })),

    async setModel(id) {
      alive();
      if (typeof id === 'string' && Object.hasOwn(builders, id)) return show(id, builders[id]);
      const buf = userBufs.get(id);
      if (!buf) throw new Error(`Unknown model: ${String(id).slice(0, 60)}`);
      return show(id, () => buildGLB(M, buf));
    },

    async loadGLB(arrayBuffer, label) {
      alive();
      const built = await buildGLB(M, arrayBuffer); // validates first; throws a readable Error
      const name = String(label || 'model').replace(/[\u0000-\u001f]/g, '').trim().slice(0, 60) || 'model';
      const id = 'user:' + name;
      userBufs.delete(id);
      userBufs.set(id, arrayBuffer);
      while (userBufs.size > MAX_USER_MODELS) userBufs.delete(userBufs.keys().next().value);
      await show(id, () => built);
      return id;
    },

    setPose(p) {
      if (disposed || !p) return;
      // Inputs are untrusted numbers: anything non-finite is ignored and everything is clamped, so a bad
      // pose can never push geometry to absurd sizes or positions.
      const o = p.object;
      if (o) {
        tgt.x = clampNum(o.x, -0.5, 1.5, tgt.x); tgt.y = clampNum(o.y, -0.5, 1.5, tgt.y);
        tgt.size = clampNum(o.size, 0.02, 2, tgt.size);
        const q = o.q;   // [x, y, z, w]
        if (Array.isArray(q) && q.length === 4 && q.every(Number.isFinite) && Math.hypot(...q) > 1e-6) tgtQ.fromArray(q).normalize();
      }
      const a = p.anchor;
      if (a) {
        tgt.ax = clampNum(a.x, -0.5, 1.5, tgt.ax); tgt.ay = clampNum(a.y, -0.5, 1.5, tgt.ay);
        tgt.asize = clampNum(a.size, 0.01, 1.5, tgt.asize);
        if (cur.anchor < 0.01) { cur.ax = tgt.ax; cur.ay = tgt.ay; cur.asize = tgt.asize; }
        tgt.anchor = 1;
      } else tgt.anchor = 0;
      tgt.grab = p.grabbed ? 1 : 0;
      tgt.vis = p.visible ? 1 : 0;
      if (p.visible && !poseVisible && cur.vis < 0.02) { // fading in from nothing: don't fly in from a stale spot
        cur.x = tgt.x; cur.y = tgt.y; cur.size = tgt.size; rot.quaternion.copy(tgtQ);
      }
      poseVisible = !!p.visible;
    },

    render(t) {
      if (disposed || lost || !Number.isFinite(t)) return;
      const dt = lastT < 0 ? 1 / 60 : Math.min(0.1, Math.max(0, t - lastT));
      lastT = t;

      cur.vis = ease(cur.vis, tgt.vis, 1 - Math.exp(-(tgt.vis > cur.vis ? 9 : 6) * dt));
      if (cur.vis < 0.004 && tgt.vis === 0) {
        if (!cleared) { renderer.clear(); cleared = true; }
        return;
      }
      cleared = false;

      const kp = 1 - Math.exp(-18 * dt), ks = 1 - Math.exp(-12 * dt), kr = 1 - Math.exp(-14 * dt), kg = 1 - Math.exp(-10 * dt);
      cur.x = ease(cur.x, tgt.x, kp); cur.y = ease(cur.y, tgt.y, kp); cur.size = ease(cur.size, tgt.size, ks);
      rot.quaternion.slerp(tgtQ, kr);
      cur.ax = ease(cur.ax, tgt.ax, kp); cur.ay = ease(cur.ay, tgt.ay, kp); cur.asize = ease(cur.asize, tgt.asize, ks);
      cur.anchor = ease(cur.anchor, tgt.anchor, kg); cur.grab = ease(cur.grab, tgt.grab, kg);

      // shared look uniforms
      const g = Math.sin(t * 1.9) * Math.sin(t * 3.1 + 1);
      let flicker = 0.95 + 0.05 * Math.sin(t * 61) * Math.sin(t * 9.7);
      if (g > 0.93) flicker -= 0.3 * (g - 0.93) / 0.07;
      U.uTime.value = t; U.uFlicker.value = flicker; U.uOpacity.value = cur.vis; U.uGrab.value = cur.grab;

      // object: normalized canvas coords -> world plane z=0
      const scale = Math.max(0.001, cur.size * HALF_H);
      const ox = (cur.x * 2 - 1) * halfW, oy = (1 - cur.y * 2) * HALF_H + Math.sin(t * 1.7) * 0.02 * scale;
      const pxWorld = (H * pr) / (2 * HALF_H);
      objPos.position.set(ox, oy, 0);
      objPos.scale.setScalar(scale);
      U.uPx.value = scale * pxWorld; U.uPxW.value = pxWorld;
      U.uSweep.value.set((1 - cur.y) * H * pr, Math.max(1, cur.size * 0.5 * H * pr));
      reticle.material.uniforms.uAlpha.value = cur.grab * 0.9;
      reticle.visible = cur.grab > 0.02;
      reticle.scale.setScalar(1.3 - 0.14 * cur.grab);
      reticle.rotation.z = t * 0.6;
      if (model && model.update) model.update(t, dt);

      // projector ring, beam and particle stream at the palm
      const pa = cur.anchor, hasAnchor = pa > 0.01;
      projector.group.visible = beam.visible = stream.visible = hasAnchor;
      if (hasAnchor) {
        const R = Math.max(0.01, cur.asize * HALF_H * 0.6) * (1 - 0.16 * cur.grab);
        const ax = (cur.ax * 2 - 1) * halfW, ay = (1 - cur.ay * 2) * HALF_H;
        projector.group.position.set(ax, ay, 0);
        projector.group.scale.setScalar(R);
        projector.ticks.rotation.z = t * 0.5; projector.dash.rotation.z = -t * 0.8;
        for (let i = 0; i < projector.mats.length; i++) projector.mats[i].uniforms.uAlpha.value = projector.mats[i].userData.a0 * pa * (1 + 0.5 * cur.grab);
        const dx = ox - ax, dy = oy - ay, d = Math.sqrt(dx * dx + dy * dy);
        const len = Math.min(d - scale * 0.9, 6 * HALF_H);
        const hasBeam = len > R * 0.2;
        beam.visible = stream.visible = hasBeam;
        if (hasBeam) {
          const ux = dx / d, uy = dy / d;
          beam.position.set(ax, ay, 0);
          beam.rotation.z = Math.atan2(uy, ux) - Math.PI / 2;
          beam.scale.set(R * 1.8, len, 1);
          beam.material.uniforms.uAlpha.value = beam.material.userData.a0 * pa * (1 + 0.8 * cur.grab);
          beam.material.uniforms.uLen.value = len;
          streamU.uA.value.set(ax, ay, 0);
          streamU.uB.value.set(ax + ux * len, ay + uy * len, 0);
          streamU.uSpread.value = R * 0.5; streamU.uAmt.value = pa;
        }
      }
      renderer.render(world, camera);
    },

    resize,

    state() {
      return { model: modelId, triangles: modelTris, visible: poseVisible, contextLost: lost };
    },

    dispose() {
      if (disposed) return;
      disposed = true;
      seq++;
      canvas.removeEventListener('webglcontextlost', onLost);
      canvas.removeEventListener('webglcontextrestored', onRestored);
      if (model) { holder.remove(model.group); model.dispose(); model = null; }
      world.traverse((o) => { if (o.geometry) o.geometry.dispose(); });
      M.dispose();
      userBufs.clear();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
  return scene;
}

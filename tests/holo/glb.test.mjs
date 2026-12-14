// Run: node --test tests/holo/glb.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { validateGLB } from '../../ui/holo/glb.js';

const ROBOT = readFileSync(new URL('../../ui/holo/vendor/models/robot.glb', import.meta.url));
const robot = () => ROBOT.buffer.slice(ROBOT.byteOffset, ROBOT.byteOffset + ROBOT.byteLength);

const pad4 = (n) => (n + 3) & ~3;
const enc = (o) => new TextEncoder().encode(typeof o === 'string' ? o : JSON.stringify(o));

// Build a GLB from raw chunks [{type, bytes}]; header fields can be overridden.
function glb(chunks, { magic = 0x46546c67, version = 2, length } = {}) {
  const body = chunks.map((c) => 8 + pad4(c.bytes.length)).reduce((a, b) => a + b, 0);
  const buf = new ArrayBuffer(12 + body);
  const dv = new DataView(buf), u8 = new Uint8Array(buf);
  dv.setUint32(0, magic, true); dv.setUint32(4, version, true); dv.setUint32(8, length ?? buf.byteLength, true);
  let off = 12;
  for (const c of chunks) {
    const l = pad4(c.bytes.length);
    dv.setUint32(off, l, true); dv.setUint32(off + 4, c.type, true);
    u8.fill(0x20, off + 8, off + 8 + l); // JSON pads with spaces
    u8.set(c.bytes, off + 8);
    off += 8 + l;
  }
  return buf;
}
const JSON_T = 0x4e4f534a, BIN_T = 0x004e4942;
const good = (extra = {}) => glb([{ type: JSON_T, bytes: enc({ asset: { version: '2.0' }, ...extra }) }]);
const bad = (buf, re, opts) => assert.throws(() => validateGLB(buf, opts), (e) => e instanceof Error && re.test(e.message));

test('real robot.glb passes', () => {
  const { json } = validateGLB(robot());
  assert.equal(json.asset.version, '2.0');
  assert.ok(json.animations.some((a) => a.name === 'Idle'));
});

test('minimal GLB, with BIN chunk, passes', () => {
  validateGLB(good());
  validateGLB(glb([{ type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) }, { type: BIN_T, bytes: new Uint8Array(8) }]));
});

test('truncated file', () => {
  bad(robot().slice(0, 5000), /length|truncated/i);
  bad(robot().slice(0, 10), /too small/i);
  bad(new ArrayBuffer(0), /too small/i);
});

test('wrong magic / version / total length', () => {
  bad(glb([{ type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) }], { magic: 0x12345678 }), /Not a .glb/);
  bad(glb([{ type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) }], { version: 1 }), /version/i);
  bad(glb([{ type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) }], { length: 9999 }), /length/i);
});

test('chunk problems', () => {
  const j = { type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) }, b = { type: BIN_T, bytes: new Uint8Array(8) };
  bad(glb([b, j]), /first chunk is not JSON/);
  // chunk length lies (runs past EOF)
  const lie = good(); new DataView(lie).setUint32(12, 0x7fffff00, true);
  bad(lie, /past end/);
  // dangling bytes after the last chunk (header length patched to include them)
  const extra = new Uint8Array(good().byteLength + 4); extra.set(new Uint8Array(good()));
  new DataView(extra.buffer).setUint32(8, extra.byteLength, true);
  bad(extra.buffer, /dangling/);
});

test('malformed JSON', () => {
  bad(glb([{ type: JSON_T, bytes: enc('{"asset": {"version": "2.0"') }]), /malformed/);
  bad(glb([{ type: JSON_T, bytes: new Uint8Array([0xff, 0xfe, 0xfd, 0xfc]) }]), /UTF-8/);
  bad(glb([{ type: JSON_T, bytes: enc('[1,2]') }]), /not an object/);
  bad(glb([{ type: JSON_T, bytes: enc('null') }]), /not an object/);
  bad(glb([{ type: JSON_T, bytes: enc({ nope: 1 }) }]), /version/);
  bad(glb([{ type: JSON_T, bytes: enc({ asset: { version: '1.0' } }) }]), /version/);
  bad(glb([{ type: JSON_T, bytes: enc({ asset: { version: 2 } }) }]), /version/);
});

test('external uris are rejected, data: uris are fine', () => {
  const uris = ['http://evil.example/x.bin', 'https://evil.example/x.png', 'HTTP://x', 'file:///etc/passwd',
    '//evil.example/x', 'x.bin', '../x.bin', '/abs/x.bin', 'ftp://x', 'blob:abc', 'javascript:alert(1)', '', ' data:x', 42, null];
  for (const uri of uris) {
    bad(good({ buffers: [{ byteLength: 1, uri }] }), /External file reference in buffer 0/);
    bad(good({ images: [{ uri }] }), /External file reference in image 0/);
  }
  bad(good({ buffers: [{ byteLength: 1 }, { byteLength: 1, uri: 'http://x' }] }), /buffer 1/);
  validateGLB(good({ buffers: [{ byteLength: 1, uri: 'data:application/octet-stream;base64,AA==' }], images: [{ uri: 'DATA:image/png;base64,AA==' }, { bufferView: 0, mimeType: 'image/png' }] }));
});

test('extensions', () => {
  for (const e of ['KHR_draco_mesh_compression', 'EXT_meshopt_compression', 'KHR_texture_basisu']) {
    bad(good({ extensionsRequired: [e] }), /not supported/);
  }
  bad(good({ extensionsUsed: ['KHR_draco_mesh_compression'] }), /Draco/);
  bad(good({ extensionsUsed: ['EXT_meshopt_compression'] }), /meshopt/);
  bad(good({ extensionsRequired: ['VENDOR_weird'] }), /Unsupported required glTF extension: VENDOR_weird/);
  bad(good({ extensionsRequired: ['KHR_materials_x/../evil'] }), /Unsupported required/);
  bad(good({ extensionsRequired: 'KHR_materials_unlit' }), /malformed/);
  bad(good({ extensionsRequired: [7] }), /malformed/);
  validateGLB(good({
    extensionsUsed: ['KHR_materials_unlit', 'KHR_texture_basisu', 'VENDOR_optional'],
    extensionsRequired: ['KHR_materials_emissive_strength', 'KHR_texture_transform', 'KHR_mesh_quantization'],
  }));
});

test('absurd counts', () => {
  bad(good({ nodes: new Array(5001).fill({}) }), /5001 nodes/);
  bad(good({ meshes: new Array(2001).fill({}) }), /2001 meshes/);
  bad(good({ nodes: {} }), /not a list/);
  bad(good({ accessors: [{ count: 1e12, componentType: 5126, type: 'VEC3' }] }), /Accessor 0/);
  bad(good({ accessors: [{ count: 3, sparse: { count: -1 } }] }), /Accessor 0/);
  validateGLB(good({ nodes: new Array(5000).fill({}), meshes: new Array(2000).fill({}) }));
});

test('size limit', () => {
  bad(robot(), /too large/, { maxBytes: 1000 });
  validateGLB(robot(), { maxBytes: robot().byteLength });
  bad(new ArrayBuffer(31 * 1024 * 1024), /too large/);
});

test('non-ArrayBuffer input', () => {
  for (const v of [undefined, null, 'glTF', 42, {}, [], new Uint8Array(robot()), ROBOT, new DataView(robot()),
    typeof SharedArrayBuffer === 'function' ? new SharedArrayBuffer(64) : 1]) {
    bad(v, /must be an ArrayBuffer/);
  }
});

test('garbage never throws a non-Error', () => {
  let seed = 7;
  const rnd = () => (seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff;
  const src = new Uint8Array(robot());
  for (let i = 0; i < 300; i++) {
    const b = src.slice(0, 2000 + Math.floor(rnd() * 4000));
    for (let k = 0; k < 8; k++) b[Math.floor(rnd() * b.length)] = Math.floor(rnd() * 256);
    new DataView(b.buffer).setUint32(8, b.length, true); // keep header length consistent so deeper checks run
    try { validateGLB(b.buffer); } catch (e) { assert.ok(e instanceof Error); }
  }
});

// ---- found by the independent security review: the model loader takes the LAST json chunk, so only one may exist
test('a second JSON chunk is refused (hostile JSON could follow the benign JSON that was checked)', () => {
  const benign = { type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) };
  const hostile = { type: JSON_T, bytes: enc({ asset: { version: '2.0' }, buffers: [{ uri: 'http://127.0.0.1/leak.bin', byteLength: 4 }] }) };
  bad(glb([benign, hostile]), /more than one JSON chunk/);
  bad(glb([benign, { type: BIN_T, bytes: new Uint8Array(4) }, hostile]), /more than one JSON chunk/);
  validateGLB(glb([benign, { type: BIN_T, bytes: new Uint8Array(4) }]));  // JSON + one binary chunk is the normal shape
});

test('a second binary chunk and a pile of chunks are refused', () => {
  const json = { type: JSON_T, bytes: enc({ asset: { version: '2.0' } }) };
  const bin = { type: BIN_T, bytes: new Uint8Array(4) };
  bad(glb([json, bin, bin]), /more than one binary chunk/);
  bad(glb([json, ...Array.from({ length: 9 }, () => ({ type: 0x12345678, bytes: new Uint8Array(4) }))]), /too many chunks/);
});

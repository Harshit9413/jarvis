// Strict structural validator for user-supplied .glb files. Pure (no imports) so it runs in Node tests.
// Runs BEFORE GLTFLoader sees the bytes: bad input must fail here with a short readable Error.

const MAGIC = 0x46546c67;      // 'glTF'
const CHUNK_JSON = 0x4e4f534a; // 'JSON'
const CHUNK_BIN = 0x004e4942; // 'BIN\0'

// Never allow more than this many of anything; real models are far below these.
const LIMITS = {
  nodes: 5000, meshes: 2000, accessors: 20000, bufferViews: 20000, materials: 2000,
  textures: 500, images: 500, samplers: 500, animations: 500, skins: 100, buffers: 100,
  scenes: 100,
};
const MAX_ACCESSOR_COUNT = 10_000_000; // accessors without a bufferView allocate count*size zeros
const OK_EXT = /^KHR_materials_[A-Za-z0-9_]+$|^KHR_texture_transform$|^KHR_mesh_quantization$/;
const COMPRESSED = {
  KHR_draco_mesh_compression: 'Draco-compressed',
  EXT_meshopt_compression: 'meshopt-compressed',
  KHR_texture_basisu: 'KTX2/Basis-compressed',
};

const fail = (msg) => { throw new Error(msg); };

function checkUri(uri, where) {
  if (uri === undefined) return;
  if (typeof uri !== 'string' || !/^data:/i.test(uri)) {
    fail(`External file reference in ${where} is not allowed (only embedded data)`);
  }
}

function checkJson(json) {
  if (json === null || typeof json !== 'object' || Array.isArray(json)) fail('glTF JSON is not an object');
  const v = json.asset?.version;
  if (typeof v !== 'string' || !v.startsWith('2')) fail('Unsupported glTF version (need 2.x)');

  for (const k in LIMITS) {
    const a = json[k];
    if (a === undefined) continue;
    if (!Array.isArray(a)) fail(`glTF "${k}" is not a list`);
    if (a.length > LIMITS[k]) fail(`Model is too complex (${a.length} ${k}, limit ${LIMITS[k]})`);
  }

  for (const key of ['extensionsRequired', 'extensionsUsed']) {
    const list = json[key];
    if (list === undefined) continue;
    if (!Array.isArray(list) || list.some((e) => typeof e !== 'string')) fail(`glTF "${key}" is malformed`);
    for (const e of list) {
      if (COMPRESSED[e] && (key === 'extensionsRequired' || e !== 'KHR_texture_basisu')) {
        fail(`${COMPRESSED[e]} models are not supported (no decoder is bundled)`);
      }
      if (key === 'extensionsRequired' && !OK_EXT.test(e)) fail(`Unsupported required glTF extension: ${e.slice(0, 40)}`);
    }
  }

  (json.buffers || []).forEach((b, i) => checkUri(b?.uri, `buffer ${i}`));
  (json.images || []).forEach((b, i) => checkUri(b?.uri, `image ${i}`));
  (json.accessors || []).forEach((a, i) => {
    const n = a?.count;
    const sparse = a?.sparse?.count;
    if (!(n >= 0 && n <= MAX_ACCESSOR_COUNT) || (sparse !== undefined && !(sparse >= 0 && sparse <= MAX_ACCESSOR_COUNT))) {
      fail(`Accessor ${i} has an invalid or absurd element count`);
    }
  });
}

export function validateGLB(arrayBuffer, { maxBytes = 30 * 1024 * 1024 } = {}) {
  if (Object.prototype.toString.call(arrayBuffer) !== '[object ArrayBuffer]') fail('Model data must be an ArrayBuffer');
  const total = arrayBuffer.byteLength;
  if (total > maxBytes) fail(`File is too large (${(total / 1048576).toFixed(1)} MB, limit ${(maxBytes / 1048576).toFixed(0)} MB)`);
  if (total < 12 + 8) fail('File is too small to be a .glb model');

  const dv = new DataView(arrayBuffer);
  if (dv.getUint32(0, true) !== MAGIC) fail('Not a .glb file (bad header)');
  if (dv.getUint32(4, true) !== 2) fail('Unsupported .glb version (need 2)');
  if (dv.getUint32(8, true) !== total) fail('Corrupt .glb: declared length does not match file size (truncated?)');

  // Chunks must exactly tile the rest of the file.
  let off = 12, n = 0, jsonText = null, binChunks = 0;
  while (off < total) {
    if (off + 8 > total) fail('Corrupt .glb: dangling bytes after last chunk');
    const len = dv.getUint32(off, true), type = dv.getUint32(off + 4, true);
    if (off + 8 + len > total) fail('Corrupt .glb: chunk runs past end of file');
    if (n === 0) {
      if (type !== CHUNK_JSON) fail('Corrupt .glb: first chunk is not JSON');
      try {
        jsonText = new TextDecoder('utf-8', { fatal: true }).decode(new Uint8Array(arrayBuffer, off + 8, len));
      } catch { fail('Corrupt .glb: JSON chunk is not valid UTF-8'); }
    } else if (type === CHUNK_JSON) {
      // The model loader takes the LAST JSON chunk, so a second one would let hostile JSON in after the benign one was checked.
      fail('Corrupt .glb: more than one JSON chunk');
    } else if (type === CHUNK_BIN && binChunks++) {
      fail('Corrupt .glb: more than one binary chunk');
    }
    if (n >= 8) fail('Corrupt .glb: too many chunks');
    off += 8 + len;
    n++;
  }
  if (jsonText === null) fail('Corrupt .glb: no JSON chunk');

  let json;
  try { json = JSON.parse(jsonText); } catch { fail('Corrupt .glb: JSON chunk is malformed'); }
  checkJson(json);
  return { json };
}

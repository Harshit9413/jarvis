"""Download what Hologram Mode needs into ui/holo/vendor/ (run once, about 60 MB):

    python scripts/fetch_hologram_assets.py

Three.js and MediaPipe come from the npm registry and are checked against the checksum npm publishes. The hand-tracking
model and the robot model are checked against SHA-256 values pinned below, so a swapped or corrupted file is refused.
Everything is then served from this computer: the page never loads code or models from the internet.
"""
import base64
import hashlib
import io
import json
import sys
import tarfile
import urllib.request
from pathlib import Path

VENDOR = Path(__file__).resolve().parent.parent / "ui" / "holo" / "vendor"
THREE, MEDIAPIPE = ("three", "0.186.1"), ("@mediapipe/tasks-vision", "1.1.1")
# Pinned npm checksums (the registry's own value is checked too, but a pin here also catches a swapped package).
NPM_INTEGRITY = {
    "three@0.186.1": "sha512-blFeqb49wRCSGUGj7gtpfnSGHy2lwDk94RhUmS1c/hTby70kvChbWpkJ4Pm1390LqzzvTmzgXKHPEafJwCb8jA==",
    "@mediapipe/tasks-vision@1.1.1": "sha512-jwntgT5tzDrKOkqg6xNDNpRcTUnGvmylZE5DFnzPXossiWOIDdZX+C81LI75hlXhsG58YZW+lGzcmjH1qrQE/Q==",
}

# (url, where it goes under vendor/, pinned sha256)
FILES = [
    ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
     "hand_landmarker.task", "fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1"),
    ("https://raw.githubusercontent.com/mrdoob/three.js/r186/examples/models/gltf/RobotExpressive/RobotExpressive.glb",
     "models/robot.glb", "047f5e5fb3bb6d378bd1df16ca6137f2a596c99b3a1b5690b4020c05aaf6f319"),
]
# (member inside the npm tarball, where it goes under vendor/)
THREE_MEMBERS = [
    ("package/build/three.module.js", "three/three.module.js"),
    ("package/build/three.core.js", "three/three.core.js"),
    ("package/examples/jsm/loaders/GLTFLoader.js", "three/examples/jsm/loaders/GLTFLoader.js"),
    ("package/examples/jsm/utils/BufferGeometryUtils.js", "three/examples/jsm/utils/BufferGeometryUtils.js"),
    ("package/examples/jsm/utils/SkeletonUtils.js", "three/examples/jsm/utils/SkeletonUtils.js"),  # GLTFLoader imports it
    ("package/LICENSE", "three/LICENSE"),
]
MEDIAPIPE_MEMBERS = [
    ("package/vision_bundle.mjs", "mediapipe/vision_bundle.mjs"),
    ("package/package.json", "mediapipe/package.json"),  # its "license" field says Apache-2.0
] + [(f"package/wasm/{name}", f"mediapipe/wasm/{name}") for name in (
    "vision_wasm_internal.js", "vision_wasm_internal.wasm",
    "vision_wasm_nosimd_internal.js", "vision_wasm_nosimd_internal.wasm",
    "vision_wasm_module_internal.js", "vision_wasm_module_internal.wasm")]


def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "jarvis-hologram-setup"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def save(data: bytes, relative: str) -> None:
    path = VENDOR / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    print(f"  {relative}  ({len(data) / 1e6:.2f} MB)")


def npm(package: tuple, members: list) -> None:
    name, version = package
    print(f"{name} {version}")
    meta = json.loads(get(f"https://registry.npmjs.org/{name}/{version}"))
    tarball = get(meta["dist"]["tarball"])
    algorithm, _, expected = meta["dist"]["integrity"].partition("-")
    actual = base64.b64encode(hashlib.new(algorithm, tarball).digest()).decode()
    if actual != expected:
        sys.exit(f"REFUSED: {name} does not match the checksum npm publishes.")
    if f"{algorithm}-{actual}" != NPM_INTEGRITY[f"{name}@{version}"]:
        sys.exit(f"REFUSED: {name} {version} is not the package this project was built and tested with.")
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as archive:
        for member, relative in members:
            save(archive.extractfile(member).read(), relative)


def main() -> None:
    npm(THREE, THREE_MEMBERS)
    npm(MEDIAPIPE, MEDIAPIPE_MEMBERS)
    for url, relative, pinned in FILES:
        print(relative)
        data = get(url)
        digest = hashlib.sha256(data).hexdigest()
        if digest != pinned:
            sys.exit(f"REFUSED: {relative} has sha256 {digest}, expected {pinned}.")
        save(data, relative)
    print(f"Done. Hologram assets are in {VENDOR}")


if __name__ == "__main__":
    main()

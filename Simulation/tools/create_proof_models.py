"""Create original CC0 GLB fixtures without external libraries or editor assets.

The fixture is deliberately geometric: accurate unit dimensions allow checking
projection, visibility, and post-packaging model addition before realistic assets.
"""
import json
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "model-packages"


def cube(name, color, size):
    folder = ROOT / name
    folder.mkdir(parents=True, exist_ok=True)
    # Per-face vertices and normals, in glTF meters; outward CCW winding.
    faces = [
        ([(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1)], (0,0,1)),
        ([(1,-1,-1),(-1,-1,-1),(-1,1,-1),(1,1,-1)], (0,0,-1)),
        ([(1,-1,1),(1,-1,-1),(1,1,-1),(1,1,1)], (1,0,0)),
        ([(-1,-1,-1),(-1,-1,1),(-1,1,1),(-1,1,-1)], (-1,0,0)),
        ([(-1,1,1),(1,1,1),(1,1,-1),(-1,1,-1)], (0,1,0)),
        ([(-1,-1,-1),(1,-1,-1),(1,-1,1),(-1,-1,1)], (0,-1,0)),
    ]
    positions, normals, indices = [], [], []
    for vertices, normal in faces:
        offset = len(positions) // 3
        positions.extend(c * size / 2 for v in vertices for c in v)
        normals.extend(c for _ in vertices for c in normal)
        indices.extend(offset + i for i in (0,1,2,0,2,3))
    binary = struct.pack("<72f", *positions) + struct.pack("<72f", *normals) + struct.pack("<36H", *indices)
    gltf = {
        "asset": {"version": "2.0", "generator": "BASTION original geometric fixture"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 288, "target": 34962},
                        {"buffer": 0, "byteOffset": 288, "byteLength": 288, "target": 34962},
                        {"buffer": 0, "byteOffset": 576, "byteLength": 72, "target": 34963}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 24, "type": "VEC3", "min": [-size/2]*3, "max": [size/2]*3},
                      {"bufferView": 1, "componentType": 5126, "count": 24, "type": "VEC3"},
                      {"bufferView": 2, "componentType": 5123, "count": 36, "type": "SCALAR"}],
        "materials": [{"pbrMetallicRoughness": {"baseColorFactor": color + [1], "metallicFactor": 0, "roughnessFactor": 0.8}, "alphaMode": "OPAQUE"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2, "material": 0}]}],
    }
    encoded = json.dumps(gltf, separators=(",", ":")).encode()
    encoded += b" " * (-len(encoded) % 4)
    blob = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(encoded) + 8 + len(binary))
    blob += struct.pack("<II", len(encoded), 0x4E4F534A) + encoded
    blob += struct.pack("<II", len(binary), 0x004E4942) + binary
    (folder / "model.glb").write_bytes(blob)
    manifest = {"schema_version": 1, "id": name, "asset": "model.glb", "mesh_index": 0,
                "license": "CC0-1.0", "provenance": "Original BASTION geometric fixture",
                "dimensions_m": [size]*3}
    (folder / "package.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    cube("proof-cube", [0.8, 0.12, 0.04], 2)
    cube("proof-new-cube", [0.05, 0.2, 0.9], 2)

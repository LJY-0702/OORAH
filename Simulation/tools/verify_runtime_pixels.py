"""Independent CPU ray/box check of the packaged opaque render proof (stdlib only)."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import struct
import zlib


def read_png(path):
    blob = path.read_bytes()
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("Invalid PNG signature")
    offset, compressed = 8, bytearray()
    while offset < len(blob):
        size = struct.unpack_from(">I", blob, offset)[0]
        kind, data = blob[offset+4:offset+8], blob[offset+8:offset+8+size]
        crc = struct.unpack_from(">I", blob, offset+8+size)[0]
        if zlib.crc32(kind + data) & 0xFFFFFFFF != crc:
            raise ValueError("PNG CRC mismatch")
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", data)
            if depth != 8 or color not in (2, 6) or interlace:
                raise ValueError("Expected noninterlaced RGB/RGBA uint8 PNG")
            channels = 3 if color == 2 else 4
        elif kind == b"IDAT":
            compressed.extend(data)
        offset += size + 12
    stream = zlib.decompress(compressed)
    stride, previous, pixels = width * channels, bytearray(width * channels), []
    if len(stream) != (stride + 1) * height:
        raise ValueError("PNG decoded size mismatch")
    for y in range(height):
        filter_type = stream[y * (stride+1)]
        row = bytearray(stream[y*(stride+1)+1:(y+1)*(stride+1)])
        for i in range(stride):
            a = row[i-channels] if i >= channels else 0
            b = previous[i]
            c = previous[i-channels] if i >= channels else 0
            if filter_type == 0:
                predictor = 0
            elif filter_type == 1:
                predictor = a
            elif filter_type == 2:
                predictor = b
            elif filter_type == 3:
                predictor = (a+b)//2
            elif filter_type == 4:
                p = a+b-c
                da, db, dc = abs(p-a), abs(p-b), abs(p-c)
                predictor = a if da <= db and da <= dc else b if db <= dc else c
            else:
                raise ValueError("Invalid PNG row filter")
            row[i] = (row[i]+predictor) & 255
        pixels.extend(tuple(row[x:x+3]) for x in range(0,stride,channels))
        previous = row
    return width, height, pixels


def save_png(path, width, height, pixels):
    def chunk(kind, data):
        return struct.pack(">I",len(data)) + kind + data + struct.pack(">I",zlib.crc32(kind+data)&0xFFFFFFFF)
    rows = b"".join(b"\0" + bytes(c for rgb in pixels[y*width:(y+1)*width] for c in rgb) for y in range(height))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0)) + chunk(b"IDAT",zlib.compress(rows)) + chunk(b"IEND",b""))


def ray_box(direction, center):
    lo, hi = 0.0, float("inf")
    for d, c in zip(direction, center):
        if abs(d) < 1e-12:
            if c-1 > 0 or c+1 < 0:
                return float("inf")
        else:
            a, b = sorted(((c-1)/d,(c+1)/d))
            lo, hi = max(lo,a), min(hi,b)
    return lo if hi >= lo else float("inf")


def verify(run_dir, scenario_file):
    scenario = json.loads(scenario_file.read_text(encoding="utf-8-sig"))
    manifest = json.loads((run_dir/"manifest.json").read_text(encoding="utf-8-sig"))
    assert manifest["status"] == "success" and manifest["mask_palette_exact"]
    width, height, rgb = read_png(run_dir/"rgb_000000.png")
    mw, mh, mask = read_png(run_dir/"instance_000000.png")
    assert (width,height) == (mw,mh) == (scenario["width"],scenario["height"])
    assert all(g == b == 0 and r in (0,1,2,3) for r,g,b in mask)
    actual = [p[0] for p in mask]
    histogram = Counter(actual)
    for package in manifest["packages"]:
        histogram.setdefault(package["instance_id"], 0)
    assert histogram[1] > 0 and histogram[2] > 0 and histogram[3] == 0, histogram
    assert {str(k):v for k,v in histogram.items()} == manifest["visible_pixel_counts"]
    assert len(set(rgb)) > 8 and max(max(p) for p in rgb) > 20, "RGB is empty or flat"
    assert scenario["camera"]["position_m"] == [0,0,0] and scenario["camera"]["rotation_deg"] == [0,0,0]
    assert all(o["rotation_deg"] == [0,0,0] for o in scenario["objects"])
    focal = width/(2*math.tan(math.radians(scenario["camera"]["horizontal_fov_deg"])/2))
    expected = []
    for y in range(height):
        for x in range(width):
            ray = (1,(x+0.5-width/2)/focal,(height/2-y-0.5)/focal)
            hits = [(ray_box(ray,o["position_m"]),o["instance_id"]) for o in scenario["objects"]]
            distance, label = min(hits)
            expected.append(label if math.isfinite(distance) else 0)
    mismatches = [i for i,(a,b) in enumerate(zip(actual,expected)) if a != b]
    interior_errors = []
    for i in mismatches:
        y,x = divmod(i,width)
        neighbors = {expected[ny*width+nx] for ny in range(max(0,y-1),min(height,y+2)) for nx in range(max(0,x-1),min(width,x+2))}
        if actual[i] not in neighbors:
            interior_errors.append(i)
    assert not interior_errors, f"Incorrect interior visibility pixels: {len(interior_errors)}; first {interior_errors[:5]}"
    palette = {0:(8,12,20),1:(255,160,20),2:(40,180,255),3:(230,60,140)}
    preview = []
    for y in range(height):
        preview.extend(rgb[y*width:(y+1)*width])
        preview.extend(palette[i] for i in actual[y*width:(y+1)*width])
    save_png(run_dir/"preview.png",width*2,height,preview)
    result = {"status":"passed","histogram":dict(histogram),"analytic_ray_box_mismatches":len(mismatches),
              "interior_errors":0,"boundary_tolerance_pixels":1,"fully_occluded_instance_id":3,
              "rgb_sha256":hashlib.sha256((run_dir/"rgb_000000.png").read_bytes()).hexdigest(),
              "mask_sha256":hashlib.sha256((run_dir/"instance_000000.png").read_bytes()).hexdigest()}
    (run_dir/"pixel-validation.json").write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir",type=Path)
    parser.add_argument("scenario",type=Path)
    args = parser.parse_args()
    verify(args.run_dir,args.scenario)

"""One image for the phone, as bytes. The phone program reads the same layout in phone/native/jni.cpp.

A message `image` of phone.py: {event, raw, bytes} and zlib of, little-endian and without padding:
  f64[17]          camera, t, forget_before, search, remember, bodies, width, height, attitude[9] (world from camera)
  f64[bodies][4]   as m1.known_body()
  u16[height][width]   counts
camera: position among the observers of the job. event: number of the stretch of images, from 0. raw: bytes when unpacked. The images of
one camera come in time order. A file of images is these messages one after the other, so the laptop sends it as it is.
"""
from dataclasses import dataclass
import json
import zlib

import numpy as np

_IMAGE = 17
MAX_RAW = 1 << 26       # bytes of one unpacked image


@dataclass(frozen=True, eq=False)
class Image:
    camera: int
    t: float
    forget_before: float    # drop remembered images of this camera older than this first
    search: bool            # look for targets
    remember: bool          # add it to the sky memory afterwards
    attitude: np.ndarray    # (3, 3)
    bodies: np.ndarray      # (n, 4)
    counts: np.ndarray      # (height, width) uint16


def image_message(x, event):
    """(line and payload as sent, payload)"""
    height, width = x.counts.shape
    head = np.r_[x.camera, x.t, x.forget_before, x.search, x.remember, len(x.bodies), width, height, np.ravel(x.attitude), np.ravel(x.bodies)]
    raw = head.astype('<f8').tobytes() + x.counts.astype('<u2').tobytes()
    payload = zlib.compress(raw, 1)
    return json.dumps(dict(type='image', event=event, raw=len(raw), bytes=len(payload))).encode() + b'\n' + payload, payload


def read_image(payload, size):
    if not 8 * _IMAGE <= size <= MAX_RAW:
        raise ValueError('image of an impossible size')
    unpack = zlib.decompressobj()
    try:
        raw = unpack.decompress(payload, size)
    except zlib.error as error:
        raise ValueError(f'image damaged: {error}') from None
    if len(raw) != size or not unpack.eof and unpack.decompress(unpack.unconsumed_tail, 1):
        raise ValueError('image has the wrong length')
    head = np.frombuffer(raw, '<f8', _IMAGE)
    camera, bodies, width, height = (int(head[k]) for k in (0, 5, 6, 7))
    if min(bodies, width, height) < 0 or size != 8 * (_IMAGE + 4 * bodies) + 2 * width * height:
        raise ValueError('image has the wrong length')
    return Image(camera, float(head[1]), float(head[2]), bool(head[3]), bool(head[4]), head[8:].reshape(3, 3),
                 np.frombuffer(raw, '<f8', 4 * bodies, 8 * _IMAGE).reshape(bodies, 4), np.frombuffer(raw, '<u2', width * height, 8 * (_IMAGE + 4 * bodies)).reshape(height, width))

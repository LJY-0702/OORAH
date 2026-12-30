"""V2-13 checks of the prototype camera model for point sources (numpy only; no Unreal, no git-ignored files)."""
import math
import sys
import time
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'prototypes/point-source')]
import imaging  # noqa: E402
from od import m1  # noqa: E402

FAILED = []
SIGMA = imaging.CAMERA['sigma_px']


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        FAILED.append(name)


def moments(image):
    total = image.sum(); yy, xx = np.indices(image.shape) + 0.5
    if total <= 0:
        return 0.0, math.inf, math.inf
    return total, (image*xx).sum()/total, (image*yy).sum()/total


def reference(size, u, v, electrons, sigma, diameter, sun, sub=48):
    """Independent brute force: Lambert sphere sampled on a fine grid, blurred numerically, then binned to pixels.
    16 samples per pixel are too coarse for a 0.3 px crescent (5 % pixel error); 48 converge."""
    n = size*sub; c = (np.arange(n) + .5)/sub
    x = (c[None, :] - u)/(diameter/2); y = (c[:, None] - v)/(diameter/2); rr = x*x + y*y
    light = np.where(rr < 1, np.maximum(0, x*sun[0] + y*sun[1] - np.sqrt(np.maximum(0, 1 - rr))*sun[2]), 0)
    k = np.arange(-int(6*sigma*sub), int(6*sigma*sub) + 1)/sub; g = np.exp(-k*k/(2*sigma*sigma)); g /= g.sum()
    for axis in (0, 1):
        light = np.apply_along_axis(lambda a: np.convolve(a, g, 'same'), axis, light)
    out = light.reshape(size, sub, size, sub).sum((1, 3))
    return out*electrons/out.sum()


def main():
    started = time.perf_counter()

    # 1 any sub-pixel position, unresolved target (0.03 px), still and streaked
    worst = {}
    for name, streak in (('still', (0, 0)), ('streak_3px', (2.4, -1.8))):
        flux = place = 0.0
        for a in np.linspace(0, 1, 21):
            for b in np.linspace(0, 1, 21):
                im = np.zeros((32, 32)); imaging.add_source(im, 15 + a, 16 + b, 1000., SIGMA, streak, 0.03, (0.6, 0, -0.8))
                f, x, y = moments(im); flux = max(flux, abs(f/1000 - 1)); place = max(place, abs(x - 15 - a), abs(y - 16 - b))
        worst[name] = (flux, place)
        check(f'point_{name}', place <= 0.02 and flux <= 0.02, f'worst centroid {place:.5f} px per axis, worst flux {100*flux:.3f} %, 441 positions')

    # 2 a source over the border keeps exactly its inside part and never wraps
    a = np.zeros((40, 40)); imaging.add_source(a, 20.0, 20.3, 1000., SIGMA)
    b = np.zeros((40, 20)); imaging.add_source(b, 20.0, 20.3, 1000., SIGMA)
    check('border_clipped', np.allclose(a[:, :20], b, atol=1e-9) and abs(b.sum() - 500) < 1)

    # 3 bodies with a real size match the oversampled reference, crescent included
    err = []
    for d in (0.3, 1.0, 2.5, 5.0):
        for phase in (30, 100, 140):
            sun = (math.sin(math.radians(phase)), 0.0, -math.cos(math.radians(phase)))
            im = np.zeros((24, 24)); imaging.add_source(im, 12.3, 11.6, 1000., SIGMA, (0, 0), d, sun)
            want = reference(24, 12.3, 11.6, 1000., SIGMA, d, sun)
            p, q = moments(im), moments(want); err.append((abs(p[1] - q[1]), abs(p[0]/q[0] - 1), np.abs(im - want).max()/want.max()))
    err = np.array(err).max(0)
    check('resolved_matches_reference', err[0] <= 0.02 and err[1] <= 0.02 and err[2] <= 0.02, f'centroid {err[0]:.4f} px, flux {100*err[1]:.3f} %, worst pixel {100*err[2]:.2f} % of peak')

    # 4 hand-over: grow the body; a rendered mesh that is 30 % brighter takes over without a jump.
    #   A growing crescent really moves its light centre, so the centroid is compared with one unbroken body model.
    sizes = np.geomspace(0.02, 8, 241); flux = []; shift = []
    sun = (math.sin(1.7), 0.0, -math.cos(1.7))
    for d in sizes:
        w = imaging.hand_over(d); im = np.zeros((32, 32))
        imaging.add_source(im, 16.4, 15.7, 1000.*(1 - w), SIGMA, (0, 0), d, sun)
        if w > 0:
            im += w*reference(32, 16.4, 15.7, 1300., SIGMA, d, sun, 24)
        f, x, y = moments(im); a, b, light = imaging.sunlit_disc(sun, 200)
        flux.append(f); shift.append((x - 16.4 - (a @ light)*d/2, y - 15.7 - (b @ light)*d/2))
    step = np.abs(np.diff(flux)).max()/1000; jump = np.abs(np.diff(shift, axis=0)).max(); off = np.abs(shift).max()
    check('hand_over_smooth', step <= 0.02 and jump <= 0.02 and off <= 0.02 and imaging.hand_over(0.03) == 0 and imaging.hand_over(8) == 1,
          f'241 sizes 0.02-8 px: largest flux step {100*step:.2f} %, centroid jump {jump:.4f} px, centroid error {off:.4f} px')

    # 5 photometry: electrons follow the magnitude law and the project's own magnitude formula
    e = imaging.electrons(np.array([0.0, 5.0, np.nan]))
    check('photometry', abs(e[0]/e[1] - 100) < 1e-9 and e[2] == 0 and abs(e[0]/2.766e5 - 1) < 0.01, f'V=0 gives {e[0]:.3g} electrons per frame')

    # 6 unchanged M1 on noiseless linear 8-bit spots, random positions
    rng = np.random.default_rng(13); cam = imaging.CAMERA; light = np.zeros((1024, 1024)); true = []
    for i in range(10):
        for j in range(10):
            u, v = 60 + 95*i + rng.random(), 60 + 95*j + rng.random(); true.append((u, v)); imaging.add_source(light, u, v, 8000., SIGMA)
    s = m1.detect(imaging.quantise(light, 20), np.eye(3), *(imaging.focal_px(cam),)*2, 512, 512)
    e = np.array([[(s['u'] - u)[k], (s['v'] - v)[k]] for u, v in true for k in [np.argmin(np.hypot(s['u'] - u, s['v'] - v))]])
    check('m1_reads_it', len(s['u']) == 100 and np.sqrt((e**2).mean()) < 0.05, f'{len(s["u"])} of 100 spots, {np.sqrt((e**2).mean()):.4f} px RMS per axis')

    print(f'{time.perf_counter() - started:.1f} s; point source: {"FAIL " + ", ".join(FAILED) if FAILED else "all checks passed"}')
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())

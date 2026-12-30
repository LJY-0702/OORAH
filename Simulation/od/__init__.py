"""Angle-only orbit determination, one module per model:

    M1 m1.detect            image -> light spots
    M2 m2.link              detections of one camera -> tracklets
    M3 m3.find_candidates   one tracklet -> candidate orbits
    M4 m4.associate         tracklets of all cameras -> groups, one per object
    M5 m5.refine            one group -> catalogue orbit

Shared: orbit (two-body mathematics), fit (least squares), data (types and file formats), parallel.
ideal reads the simulated input. scoring compares with the truth; it is the only module that may read it.
"""
import os

# One thread per process: the work is spread over processes. Set before numpy is loaded, inherited by workers.
for _name in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS'):
    os.environ.setdefault(_name, '1')

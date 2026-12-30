"""Run with Python and the Simulation dependencies. No Unreal or GMAT run."""
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Simulation'))
from adapter.trajectory import Trajectory

track = Trajectory(sys.argv[1])
if (track.n, track.count, track.step, track.duration) != (1, 31, 2, 60):
    raise ValueError('Expected one entity at t=0,2,...,60')
radius = 6378137.0 + 550000.0
omega = math.sqrt(398600441800000.0 / radius**3)
for t in (0, 1, 29, 60):
    state = track.at(t)[0]
    x, y = radius * math.cos(omega*t), radius * math.sin(omega*t)
    dp = math.dist(state[:3], (x, y, 0.0))
    dv = math.dist(state[3:], (-omega*y, omega*x, 0.0))
    print(f't={t}s position_error={dp:.9g} m velocity_error={dv:.9g} m/s')
    if not (dp < 0.001 and dv < 0.00001):
        raise ValueError('Unexpected state')

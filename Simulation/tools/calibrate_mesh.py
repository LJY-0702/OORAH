"""Brightness calibration of the 3D models for sensor mode, and checks of the renderer behind it (V2-13). Needs the Unreal runtime.

    python -B Simulation/tools/calibrate_mesh.py --output <new folder> --runtime <BastionSim-Win64-Shipping.exe> [--write]

Renders about one second of a made-up world (no GMAT) in one Unreal process:
  models     every model package at three phase angles and two spin axes, 30 attitudes each, 20 pixels wide. The mean light
             gives `sphere_albedo`: the albedo of the diffuse sphere of diameter size_m that is as bright as the mesh.
  ball       a sphere of known albedo, the same way: checks the absolute scale of the renderer.
  hand-over  the ball moves away from 6 to 1.5 pixels: checks the change from mesh to point source.
  satellite  a resolved observer satellite in front of an unresolved target: checks that it is drawn and hides the target.
  limbs      Earth and Moon: checks that the drawn body and the occlusion test of the point sources have the same edge.
--write stores the result in contracts/mesh-calibration.json.
"""
import argparse
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import time
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model as model, sensor_scene as scene  # noqa: E402
from adapter.autonomous_world import prepare  # noqa: E402
from adapter.fsutil import link_tree  # noqa: E402
from adapter.live_world import atomic_json, read_capture_ack  # noqa: E402
from adapter.solar_system import SolarSystem  # noqa: E402
from blocks.trajectory_reader import write_trajectory  # noqa: E402

MODELS = ['nasa-landsat7', 'nasa-landsat7-source-pbr', 'nasa-bennu-shaped', 'kenney-banana', 'contract-cube']
BALL = 'calibration-ball'; BALL_ALBEDO = 0.5; PHASES = (20, 60, 100); SIZE_M = 5.0; WIDTH_PX = 20.0; FPS = 30; EPOCH = '2026-10-12T00:00:00Z'
CAMERA = dict(projection='pinhole', width=1024, height=1024, horizontal_fov_deg=30, exposure_ev100=0, exposure_s=0.0333, aperture_m=0.05, profile='wide',
              body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))
FOCAL = 512/math.tan(math.radians(15)); STILL = [0.0, 0.0, 0.0]


def unit(v):
    return np.asarray(v, float)/np.linalg.norm(v)


def quaternion(forward):
    """xyzw of a camera (x right, y down, z forward) that looks along `forward`."""
    z = unit(forward); x = unit(np.cross(z, [0.1, 0.2, 1.0])); m = np.stack([x, np.cross(z, x), z], 1)
    k = np.array([[m[0, 0]-m[1, 1]-m[2, 2], 0, 0, 0], [m[0, 1]+m[1, 0], m[1, 1]-m[0, 0]-m[2, 2], 0, 0],
                  [m[0, 2]+m[2, 0], m[1, 2]+m[2, 1], m[2, 2]-m[0, 0]-m[1, 1], 0], [m[2, 1]-m[1, 2], m[0, 2]-m[2, 0], m[1, 0]-m[0, 1], np.trace(m)]])/3
    return [float(a) for a in np.linalg.eigh(k)[1][:, -1]], m


def ball_package(folder):
    """A diffuse sphere of diameter 1 m as a model package (Unreal's diffuse is Lambert only at roughness 0); its bounding `dimensions_m` are chosen so that size_m is the diameter."""
    folder.mkdir(parents=True); rows, cols = 96, 192
    a = np.linspace(0, math.pi, rows + 1)[:, None]; b = np.linspace(0, 2*math.pi, cols + 1)[None]
    normal = np.stack([np.sin(a)*np.cos(b), np.cos(a)*np.ones_like(b), -np.sin(a)*np.sin(b)], -1).reshape(-1, 3).astype('<f4')
    uv = np.stack(np.broadcast_arrays(b/(2*math.pi), a/math.pi), -1).reshape(-1, 2).astype('<f4')
    i = (np.arange(rows)[:, None]*(cols + 1) + np.arange(cols)).ravel(); index = np.stack([i, i + cols + 1, i + 1, i + 1, i + cols + 1, i + cols + 2], 1).ravel().astype('<u4')
    parts = [(normal/2).astype('<f4').tobytes(), normal.tobytes(), uv.tobytes(), index.tobytes()]; at = np.cumsum([0] + [len(p) for p in parts]); n = len(normal)
    head = dict(asset=dict(version='2.0'), scene=0, scenes=[dict(nodes=[0])], nodes=[dict(mesh=0)], extensionsUsed=['KHR_materials_specular'],
                meshes=[dict(primitives=[dict(attributes=dict(POSITION=0, NORMAL=1, TEXCOORD_0=2), indices=3, material=0)])],
                materials=[dict(pbrMetallicRoughness=dict(baseColorFactor=[BALL_ALBEDO]*3 + [1], metallicFactor=0, roughnessFactor=0), extensions=dict(KHR_materials_specular=dict(specularFactor=0)))],
                accessors=[dict(bufferView=0, componentType=5126, count=n, type='VEC3', min=[-.5]*3, max=[.5]*3), dict(bufferView=1, componentType=5126, count=n, type='VEC3'),
                           dict(bufferView=2, componentType=5126, count=n, type='VEC2'), dict(bufferView=3, componentType=5125, count=len(index), type='SCALAR')],
                bufferViews=[dict(buffer=0, byteOffset=int(at[k]), byteLength=len(p)) for k, p in enumerate(parts)], buffers=[dict(byteLength=int(at[-1]))])
    text = json.dumps(head).encode(); text += b' '*(-len(text) % 4); data = b''.join(parts)
    (folder/'model.glb').write_bytes(struct.pack('<4sII', b'glTF', 2, 28 + len(text) + len(data)) + struct.pack('<I4s', len(text), b'JSON') + text + struct.pack('<I4s', len(data), b'BIN\0') + data)
    atomic_json(folder/'package.json', dict(schema_version=1, id=BALL, asset='model.glb', mesh_index=0, license='CC0-1.0', provenance='generated by tools/calibrate_mesh.py'))
    atomic_json(folder/'model.json', dict(model_id=BALL, body_from_asset=dict(translation_m=STILL, quaternion_xyzw=[0, 0, 0, 1]), dimensions_m=[1/math.sqrt(3)]*3))


def build(root):
    """World folder; returns (scenario, tests), one test per observer."""
    native = root/'native'; native.mkdir(parents=True); ball_package(root/'packages'/BALL)
    for name in MODELS:  # two packages share one model_id, so each gets its folder name as id for this run
        folder = root/'packages'/name; link_tree(ROOT/'model-packages'/name, folder); own = json.loads((folder/'model.json').read_text(encoding='utf-8'))
        (folder/'model.json').unlink(); atomic_json(folder/'model.json', dict(own, model_id=name))
        if not (folder/'package.json').is_file():
            atomic_json(folder/'package.json', dict(schema_version=1, id=name, asset=own['asset']['file'], mesh_index=own['asset']['mesh_index'], license=own['license']['spdx'], provenance=own['license']['source']))
    env = ROOT/'environment-packages'
    kernel = env/'hipparcos-starfield/de440s.bsp'; solar = SolarSystem(kernel, EPOCH, require_centers=('sun', 'earth', 'moon'))
    at = {b['body_id']: np.array(b['position_m']) for b in solar.snapshot(0, FPS)['bodies']}; solar.close()
    sun, moon = at['sun'] - at['earth'], at['moon'] - at['earth']; s = unit(sun); p = unit(np.cross(s, [0, 0, 1])); q = np.cross(s, p)
    objects, observers, bounds, states, tests = [], [], [], [], []; seat = []

    def add(kind, where, look, target, model_id=BALL, velocity=STILL, spin=STILL, size=SIZE_M, **extra):
        quat, _ = quaternion(look); start = dict(quaternion_body_to_world_xyzw=[0, 0, 0, 1], angular_velocity_body_rad_s=[float(x) for x in spin])
        objects.append(dict(instance_id=len(objects) + 1, model_id=model_id, required=True, size_m=size, albedo=BALL_ALBEDO,
                            initial_state=dict(start, position_m=[float(x) for x in target], velocity_m_s=[float(x) for x in velocity])))
        observers.append(dict(observer_id=f'camera-{len(observers):02d}', body_model_id='nasa-landsat7', camera=CAMERA,
                              initial_state=dict(position_m=[float(x) for x in where], velocity_m_s=STILL, quaternion_body_to_world_xyzw=quat, angular_velocity_body_rad_s=STILL)))
        states.append([*target, *velocity]); seat.append([*where, *STILL]); bounds.append(float(np.linalg.norm(velocity))); tests.append(dict(kind=kind, model=model_id, **extra))
    away = SIZE_M*FOCAL/WIDTH_PX
    for name in [BALL, *MODELS]:
        for phase in PHASES:
            for axis in ([0.3, 0.5, 0.8], [0.9, -0.4, 0.2]):
                where = 4.2e7*p + 2e5*len(tests)*q; a = math.radians(phase); look = -math.cos(a)*s + math.sin(a)*p
                add('model', where, look, where + away*look, name, spin=2*math.pi*unit(axis), phase=phase)
    look = -math.cos(1.0)*s + math.sin(1.0)*p; where = 4.2e7*p + 2e5*len(tests)*q; _, m = quaternion(look); ray = unit(m @ [90/FOCAL, -110/FOCAL, 1])
    near, far = SIZE_M*FOCAL/6, SIZE_M*FOCAL/1.5; add('hand_over', where, look, where + near*ray, velocity=(far - near)*ray)
    where = 4.2e7*p + 2e5*len(tests)*q; add('satellite', where, look, where + 3e5*look, size=1.0)
    add('other', where + 1000*look, -look, where - 3e5*look, size=1.0)  # its body stands in the line of sight
    where = 9e6*unit(s + 0.6*p); look = unit(-where + 6.4e6*q); add('earth', where, look, where + 1e6*look, size=1.0)
    where = moon + 6e6*unit(s + 0.6*p); look = unit(moon - where + 1.7e6/6e6*4e6*q); add('moon', where, look, where + 1e6*look, size=1.0)
    now = np.array(states + seat + [[*sun, *STILL], [*moon, *STILL]]); drift = np.c_[now[:, 3:], np.zeros((len(now), 3))]
    write_trajectory(native/'trajectory.bin', np.stack([now, now + drift]), 1.0, 1.0)
    package = lambda name: os.path.relpath(env/name, root).replace('\\', '/')  # noqa: E731
    manifest = lambda name: str(root/'packages'/name/'model.json')  # noqa: E731
    s = dict(contract='bastion.scenario', schema_version=1, scenario_id='mesh-calibration', epoch_utc=EPOCH, seed=0, duration_s=1, fps=FPS, world_frame='GCRF',
             model_packages=[dict(model_id=n, manifest=manifest(n)) for n in [BALL, *MODELS]], objects=objects, observers=observers, dynamics={},
             environment=dict(earth_manifest=package('wgs84-viirs-earth-smooth/package.json'), starfield_manifest=package('hipparcos-starfield/package.json'),
                              moon_manifest=package('physical-moon/package.json'), sun_direction_gcrf=[1, 0, 0.3], earth_orientation='ERA_UTC_as_UT1_CIRS_as_GCRF',
                              starfield_reference='Hipparcos_J1991.25_observer_GCRS', star_display=dict(gain=5, radius_px=2, normalization='schematic', solar_reference_intensity=5),
                              illumination=dict(exposure_bias_ev=2.5, sun_intensity=5, atmosphere_enabled=False, earthshine_enabled=False, film_toe=0, target_shadow_mode='raytraced_sun')))
    atomic_json(root/'scenario.json', s)
    report = dict(bounds=[dict(max_speed_m_s=v, max_acceleration_m_s2=0.0, hermite_position_error_bound_m=0.0) for v in bounds + [0.0]*len(observers)])
    prepare(root/'scenario.json', native, report, dict(noise=False, mesh_calibration=None, star_limit_mag=2.0))
    settings = json.loads((native/'world.json').read_text(encoding='utf-8')); settings.update(capture_capacity=32, spool_capacity=128, run_duration_s=1.0); atomic_json(native/'world.json', settings)
    atomic_json(native/'consumer-progress.json', dict(consumed_captures=0)); return s, tests


def packets(root, runtime):
    """Start Unreal and yield (metadata, planes) of every capture."""
    native = root/'native'
    with (root/'native.stdout.log').open('wb') as out:
        run = subprocess.Popen([str(runtime), '/Game/Runtime/BastionRuntime', f'-BastionWorld={native}', '-unattended', '-RenderOffscreen', '-nosound', '-nosplash', '-windowed'],
                               cwd=runtime.parent, stdout=out, stderr=out, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            index = 0; started = time.monotonic()
            while True:
                file = native/'spool'/f'{index:09d}.pkt'
                if file.exists():
                    raw = file.read_bytes(); size = struct.unpack_from('<I', raw)[0]; meta = json.loads(raw[4:4 + size]); yield meta, scene.read_planes(meta, raw[4 + size:])
                    file.unlink(); index += 1
                    if index % 20 == 0:
                        atomic_json(native/'consumer-progress.json', dict(consumed_captures=index))
                elif run.poll() is not None:
                    done = read_capture_ack(native/'native-world.json')
                    if done['status'] != 'completed' or run.returncode:
                        raise RuntimeError(done.get('error') or 'Unreal failed')
                    if index >= done['captures']:
                        return
                elif time.monotonic() - started > 600:
                    raise RuntimeError('Unreal took longer than 10 minutes')
                else:
                    time.sleep(.005)
        finally:
            if run.poll() is None:
                run.kill(); run.wait()


def sphere_light(phase, width):
    """Sum over pixels of scene value / sun intensity for a diffuse sphere of albedo 1 and this diameter in pixels."""
    return width**2/4*2/3*(math.sin(phase) + (math.pi - phase)*math.cos(phase))/math.pi


def main():
    a = argparse.ArgumentParser(); a.add_argument('--output', type=Path, required=True); a.add_argument('--runtime', type=Path, required=True); a.add_argument('--write', action='store_true')
    a = a.parse_args(); root = a.output.resolve(); s, tests = build(root); world = scene.SensorScene.load(root/'native', s); found = {}; hand = []; edges = {}; failed = []; behind = []; samples = set(); began = time.monotonic()
    for meta, planes in packets(root, a.runtime.resolve()):
        k = meta['observer_index'] - world.geo.N; test = tests[k]; intensity = meta['sun_intensity']
        if test['kind'] == 'model':
            tile = {i['kind']: (i, x) for i, x in planes if i.get('label') == k + 1}
            i, x = tile['tile_rgba16f']; own = tile['tile_label_u16'][1] == k + 1; step = i['size']/i['width']; samples.add(i['width']/i['size'])
            light = float((x[..., :3].astype(float) @ scene.LUMINANCE)[own].sum()/intensity*step*step); spill = float((x[..., :3].astype(float) @ scene.LUMINANCE)[~own].sum()/intensity*step*step)
            r = found.setdefault(test['model'], {}).setdefault(test['phase'], []); r.append((light/sphere_light(math.radians(test['phase']), WIDTH_PX), own.sum()*step*step, spill))
        elif test['kind'] == 'hand_over':
            out = world.compose(meta, planes); t = next(t for t in out['records'] if t['label'] == k + 1); light = sum(p[0].sum() for p in t['parts'])
            mx = sum((p[0].sum(0) @ (np.arange(p[0].shape[1]) + p[2] + .5)) for p in t['parts'])/light; my = sum((p[0].sum(1) @ (np.arange(p[0].shape[0]) + p[1] + .5)) for p in t['parts'])/light
            hand.append((t['diameter_px'], t['mesh_share'], light/float(world.sensor.electrons(t['mag'])), mx - t['u'], my - t['v']))
        elif test['kind'] == 'satellite':
            label = world.geo.N + k + 2; out = world.compose(meta, planes); own = [(x == label).sum() for i, x in planes if i['kind'] == 'tile_label_u16' and i['label'] == label]
            dark = world.compose(meta, [])['records']; pick = lambda rows: next(t['electrons'] for t in rows if t['label'] == k + 1)  # noqa: E731
            behind.append((int(own[0]) if own else 0, pick(out['records']), pick(dark), float(out['light'].sum()), sum(i['kind'] == 'bodies_rgba16f' for i, _ in planes)))
        elif test['kind'] in ('earth', 'moon') and test['kind'] not in edges:
            image = next(x for i, x in planes if i['kind'] == 'bodies_rgba16f')[..., :3].astype(float) @ scene.LUMINANCE; yy, xx = np.mgrid[0:1024, 0:1024] + .5
            g = world.geo; r, off = g.cams.pose(np.array([0.0]), np.array([k])); pos, _ = world.reader.sample(np.zeros(world.count), np.arange(world.count)); centre = pos[g.N + k] + off[0]
            ray = np.stack([(xx.ravel() - 512)/FOCAL, (yy.ravel() - 512)/FOCAL, np.ones(xx.size)], 1) @ r[0].T
            solid = scene.blocked(centre, ray, pos[g.sun + 1], infinite=True).reshape(image.shape); drawn = image > 0
            near = np.zeros_like(solid); near[1:-1, 1:-1] = solid[1:-1, 1:-1] & solid[:-2, 1:-1] & solid[2:, 1:-1] & solid[1:-1, :-2] & solid[1:-1, 2:]
            grown = solid.copy(); grown[1:] |= solid[:-1]; grown[:-1] |= solid[1:]; grown[:, 1:] |= solid[:, :-1]; grown[:, :-1] |= solid[:, 1:]
            edges[test['kind']] = (int(solid.sum()), int(drawn.sum()), int((drawn & ~solid).sum()), int((drawn & ~grown).sum()), int((solid & ~drawn).sum()), float(np.median(image[near & drawn])) if (near & drawn).any() else 0.0)

    def check(name, ok, detail):
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
        if not ok:
            failed.append(name)
    table = {}
    for name, phases in found.items():
        mean = {k: float(np.mean([x[0] for x in v])) for k, v in phases.items()}; allv = np.array([x for v in phases.values() for x in v])
        file = json.loads((root/'packages'/name/'model.json').read_text(encoding='utf-8')); table[name] = dict(asset_sha256=file.get('asset', {}).get('sha256'), sphere_albedo=round(float(np.mean(list(mean.values()))), 4), by_phase_deg={str(k): round(v, 4) for k, v in mean.items()},
                           attitude_spread_mag=round(float(np.mean([np.std(-2.5*np.log10(np.maximum([x[0] for x in v], 1e-6))) for v in phases.values()])), 2), frames=len(allv))
        print(f'{name}: {table[name]}, area {allv[:, 1].mean():.1f} px, light outside own label {100*allv[:, 2].sum()/max(1e-9, (allv[:, 0]).sum()):.2f}')
    b = table.pop(BALL); worst = max(abs(x/BALL_ALBEDO - 1) for x in b['by_phase_deg'].values())
    check('absolute_radiometry', worst < 0.02, f'ball of albedo {BALL_ALBEDO}: measured {b["by_phase_deg"]}; tile samples per pixel {sorted(samples)}')
    h = np.array(sorted(hand)); check('hand_over', len(h) == FPS and h[:, 1].min() == 0 and h[:, 1].max() == 1 and np.abs(h[:, 2] - 1).max() < 0.03 and np.ptp(h[:, 2]) < 0.03,
                                      f'{len(h)} frames from {h[0, 0]:.2f} to {h[-1, 0]:.2f} px: light/expected {h[:, 2].min():.4f}..{h[:, 2].max():.4f}')
    print(np.round(h[::3], 4))
    hide = np.array(behind); check('satellite_hides', len(hide) == FPS and hide[:, 0].min() > 0 and hide[:, 1].max() == 0 and hide[:, 2].min() > 0 and hide[:, 3].min() > 0,
                                f'{len(hide)} frames, satellite {hide[:, 0].min():.0f} samples, target {hide[:, 1].max():.0f} e behind it and {hide[:, 2].min():.0f} e without it, light {hide[:, 3].min():.3g} e')
    for name, e in edges.items():
        check(f'{name}_edge', e[3] == 0 and e[1] > 1000, f'body pixels {e[0]}, drawn and lit {e[1]}, lit outside the geometric disc {e[2]} (more than 1 px outside: {e[3]}), dark inside {e[4]}, median value {e[5]:.4f}')
    print(f'{time.monotonic() - began:.0f} s'); info = json.loads((ROOT/'contracts/sensor-default.json').read_text(encoding='utf-8'))
    if a.write and not failed:
        atomic_json(ROOT/'contracts'/info['mesh_calibration'] if info['mesh_calibration'] else ROOT/'contracts/mesh-calibration.json', dict(schema='bastion.mesh-calibration/1', method='tools/calibrate_mesh.py',
                    phases_deg=PHASES, ball_check=b, models=table))
    print('mesh calibration: ' + ('FAIL ' + ', '.join(failed) if failed else 'all checks passed')); return bool(failed)


if __name__ == '__main__':
    raise SystemExit(main())

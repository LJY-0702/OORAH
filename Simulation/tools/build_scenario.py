"""build_scenario.py — BASTION T03 scenario builder.

Usage (CLI):
    py -B Simulation/tools/build_scenario.py --spec <json> --output <dir> [--no-check]

Programmatic:
    from tools.build_scenario import build
    manifest = build(spec, output, check=True)

spec may be a dict or a path to a JSON file.
output must NOT already exist (mkdir(parents=True, exist_ok=False)).

Writes:
  output/scenario.json
  output/elements.json
  output/build-manifest.json

Returns the build-manifest dict.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

# ── sys.path so that sibling packages resolve ─────────────────────────────────
_SIM_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_SIM_ROOT))

from adapter.provenance import progress
from contracts.validate import validate, read as _read_json
from dynamics.observer_mounting import mount
from dynamics.orbit_families import (
    kepler,
    leo_mixed as _leo_mixed,
    encounter as _encounter,
    high_ellipse as _high_ellipse,
    hyperbolic as _hyperbolic,
    comet as _comet,
    debris_cloud as _debris_cloud,
    ORBIT_CLASS_MAP,
    _elements_from_state,
    R_EARTH,
    MU_SUN,
)

# ── Constants ─────────────────────────────────────────────────────────────────
_SOURCE_SCENARIO = 'stargaze-gmat-50-10.json'
_JSON_SEP = (',', ':')   # compact, no whitespace → deterministic SHA-256

# SIZE_ALBEDO_DEFAULTS (inference)
SIZE_ALBEDO_DEFAULTS: dict[str, dict[str, list[float]]] = {
    'leo_mixed':    {'size_m': [0.1, 10.0], 'albedo': [0.05, 0.3]},
    'encounter':    {'size_m': [0.1, 10.0], 'albedo': [0.05, 0.3]},
    'high_ellipse': {'size_m': [0.5, 10.0], 'albedo': [0.05, 0.3]},
    'hyperbolic':   {'size_m': [1.0, 50.0], 'albedo': [0.05, 0.3]},
    'comet':        {'size_m': [50.0, 500.0], 'albedo': [0.02, 0.06]},
    'debris_cloud': {'size_m': [0.05, 1.0], 'albedo': [0.05, 0.3]},
}


# ═══════════════════════════════════════════════════════════════════════════════
# Helpers
# ═══════════════════════════════════════════════════════════════════════════════

def _sha256_str(s: str) -> str:
    return hashlib.sha256(s.encode('utf-8')).hexdigest()


def _spec_sha256(spec: dict) -> str:
    return _sha256_str(json.dumps(spec, sort_keys=True, separators=_JSON_SEP))


def _load_spec(spec) -> dict:
    if isinstance(spec, (str, Path)):
        return json.loads(Path(spec).read_text(encoding='utf-8'))
    return dict(spec)


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, separators=_JSON_SEP) + '\n', encoding='utf-8')


# ═══════════════════════════════════════════════════════════════════════════════
# Build
# ═══════════════════════════════════════════════════════════════════════════════

def build(spec, output, check: bool = True, targets: list[dict] | None = None) -> dict:
    """Build a scenario directory.

    Parameters
    ----------
    spec   : dict or path to a JSON spec file.
    output : Path-like; must not exist.  Created with mkdir(parents=True, exist_ok=False).
    check  : if True, run ideal-layer visibility check and re-draw failures (≤5 attempts).
    targets: ready-made target dicts (same keys the orbit families return) to use instead of drawing them;
             spec['targets'] must then only state the matching families and counts.

    Returns the build-manifest dict.
    """
    spec   = _load_spec(spec)
    output = Path(output)

    # ── Validate spec fields ─────────────────────────────────────────────────
    obs_count = spec['observers']['count']
    if not (1 <= obs_count <= 50):
        raise ValueError(f'observers.count must be 1..50, got {obs_count}')

    total_targets = sum(t['count'] for t in spec['targets'])
    if not (1 <= total_targets <= 30000):
        raise ValueError(f'Total target count must be 1..30000, got {total_targets}')

    force_model = spec.get('force_model', 'point_mass')
    # j2/full are valid scenario values; adapter.trajectory.build refuses them (v1, D1).
    if force_model not in ('point_mass', 'j2', 'full'):
        raise ValueError(f'force_model must be point_mass, j2 or full, got {force_model}')

    # ── Load camera profile ──────────────────────────────────────────────────
    camera_profile_name = spec.get('camera_profile', 'wide')
    if camera_profile_name is None:
        camera_profile_name = 'wide'
    prof_file = _SIM_ROOT / 'contracts' / 'camera-profiles' / f'{camera_profile_name}.json'
    if not prof_file.exists():
        raise ValueError(f'Camera profile not found: {prof_file}')
    profile_data = json.loads(prof_file.read_text(encoding='utf-8'))

    # ── Resolve effective size & albedo defaults per family ──────────────────
    size_albedo_defaults: dict[str, dict[str, list[float]]] = {}
    for tspec in spec.get('targets', []):
        fam = tspec['family']
        base_def = SIZE_ALBEDO_DEFAULTS[fam]
        fam_sz = list(tspec.get('size_m', base_def['size_m']))
        fam_alb = list(tspec.get('albedo', base_def['albedo']))
        size_albedo_defaults[fam] = {
            'size_m': [float(fam_sz[0]), float(fam_sz[1])],
            'albedo': [float(fam_alb[0]), float(fam_alb[1])],
        }

    # ── Load source scenario ─────────────────────────────────────────────────
    source_path = _SIM_ROOT / 'scenarios' / spec['observers']['source']
    base = _read_json(source_path)

    # ── fps match with camera profile ─────────────────────────────────────────
    profile_fps = profile_data['fps']
    fps = spec.get('fps', profile_fps)
    if fps != profile_fps:
        raise ValueError(
            f'fps mismatch: spec fps ({fps}) != profile fps ({profile_fps})'
        )

    # ── Create output directory ──────────────────────────────────────────────
    output.mkdir(parents=True, exist_ok=False)

    # ── Prepare inertia axes (for spin sampling) ─────────────────────────────
    target_model_id = spec.get('target_model', 'nasa-landsat7')
    model_ref  = next((x for x in base['model_packages'] if x['model_id'] == target_model_id), None)
    if model_ref is None:
        raise ValueError(f'target_model {target_model_id!r} not found in source scenario model_packages')

    model_manifest_path = (source_path.parent / model_ref['manifest']).resolve()
    model_data  = json.loads(model_manifest_path.read_text(encoding='utf-8'))
    inertia     = np.array(model_data['inertia_kg_m2'])
    _eigvals, axes = np.linalg.eigh(inertia)

    # ── Observers (take first obs_count) ─────────────────────────────────────
    observers = copy.deepcopy(base['observers'][:obs_count])
    for obs in observers:
        cam = obs['camera']
        cam['width'] = profile_data['width']
        cam['height'] = profile_data['height']
        cam['horizontal_fov_deg'] = profile_data['horizontal_fov_deg']
        cam['profile'] = profile_data['profile']
        cam['exposure_s'] = profile_data['exposure_s']
        cam['aperture_m'] = profile_data['aperture_m']
        cam.update({k: profile_data[k] for k in ('limiting_mag', 'sun_exclusion_deg') if k in profile_data})
    if 'mounting' in spec['observers']:
        observers = mount(observers, spec['observers']['mounting'])

    mu = base['dynamics']['gravity_mu_m3_s2']

    # ── Solar system state at epoch (for comet conversion) ───────────────────
    sky_manifest_path = (source_path.parent / base['environment']['starfield_manifest']).resolve()
    sky_data   = json.loads(sky_manifest_path.read_text(encoding='utf-8'))
    kernel_rel = sky_data['astronomy']['kernel']
    kernel_path = sky_manifest_path.parent / kernel_rel

    epoch_utc = spec.get('epoch_utc', base['epoch_utc'])

    from adapter.solar_system import SolarSystem
    solar = SolarSystem(str(kernel_path), epoch_utc, require_centers=('sun', 'earth', 'moon'))
    # snapshot at frame 0 (epoch)
    snap0 = solar.snapshot(0, fps)
    bodies0 = {b['body_id']: b for b in snap0['bodies']}
    earth0  = bodies0['earth']
    sun0    = bodies0['sun']

    # Geocentric sun position and velocity at epoch
    sun_geo_pos = [s - e for s, e in zip(sun0['position_m'], earth0['position_m'])]
    sun_geo_vel = [s - e for s, e in zip(sun0['velocity_m_s'], earth0['velocity_m_s'])]

    # Earth heliocentric state at epoch (relative to Sun)
    earth_helio_pos = [e - s for e, s in zip(earth0['position_m'], sun0['position_m'])]
    earth_helio_vel = [e - s for e, s in zip(earth0['velocity_m_s'], sun0['velocity_m_s'])]

    solar.close()

    # ── Build encounter context ───────────────────────────────────────────────
    duration_s = spec.get('duration_s', base['duration_s'])

    ctx_base: dict = dict(
        observers=observers,
        mu=mu,
        epoch_utc=epoch_utc,
        fps=fps,
        sun_state=(sun_geo_pos, sun_geo_vel),
        duration_s=duration_s,
    )

    # ── RNG — single stream, deterministic ───────────────────────────────────
    seed = spec['seed']
    rng  = random.Random(seed)

    # ── Generate targets ─────────────────────────────────────────────────────
    all_targets: list[dict] = []          # raw dicts from orbit_families
    family_counts: dict[str, int] = {}
    cloud_index = 0

    target_specs = list(spec['targets'])   # preserve declared order; never use set/dict iteration
    total_steps  = len(target_specs)

    for step_i, tspec in enumerate(target_specs):
        family = tspec['family']
        count  = tspec['count']
        family_counts[family] = family_counts.get(family, 0) + count

        progress('產生目標', step_i, total_steps, f'{family} ×{count}')

        # Build family-specific context overrides
        ctx = dict(ctx_base)
        if 'encounter_window_s' in tspec:
            ctx['encounter_window_s'] = tspec['encounter_window_s']
        else:
            ctx['encounter_window_s'] = [60, min(3600, duration_s - 60)]
        if 'range_m' in tspec:
            ctx['range_m'] = tspec['range_m']

        if targets is not None:
            batch = []
        elif family == 'leo_mixed':
            batch = _leo_mixed(rng, count, observers, mu, axes)
        elif family == 'encounter':
            batch = _encounter(rng, count, observers, mu, axes,
                               encounter_window_s=ctx['encounter_window_s'])
        elif family == 'high_ellipse':
            batch = _high_ellipse(rng, count, observers, mu, axes, ctx)
        elif family == 'hyperbolic':
            batch = _hyperbolic(rng, count, observers, mu, axes, ctx)
        elif family == 'comet':
            batch = _comet(rng, count, observers, mu, axes, ctx,
                           earth_helio_state=(earth_helio_pos, earth_helio_vel))
        elif family == 'debris_cloud':
            breakup_time_s = tspec.get('breakup_time_s', -600.0)
            dv_sigma_m_s   = tspec.get('dv_sigma_m_s', 30.0)
            # each debris_cloud group uses its own cloud_index
            batch = _debris_cloud(rng, count, observers, mu, axes, ctx,
                                  breakup_time_s=breakup_time_s,
                                  dv_sigma_m_s=dv_sigma_m_s,
                                  cloud_index=cloud_index)
            cloud_index += 1
        else:
            raise ValueError(f'Unknown orbit family: {family!r}')

        all_targets.extend(batch)

    if targets is not None:
        if len(targets) != total_targets:
            raise ValueError(f'{len(targets)} ready-made targets but spec states {total_targets}')
        all_targets = [dict(t) for t in targets]

    progress('產生目標', total_steps, total_steps)

    # ── Assign instance IDs (from 10001) ─────────────────────────────────────
    for idx, t in enumerate(all_targets):
        t['instance_id'] = 10001 + idx

    # ── check=True: visibility confirmation loop ─────────────────────────────
    check_results: list[dict] = []
    if check:
        check_results, redesigned = _run_check(
            rng=rng,
            spec=spec,
            output=output,
            all_targets=all_targets,
            source_path=source_path,
            base=base,
            observers=observers,
            mu=mu,
            axes=axes,
            ctx_base=ctx_base,
            earth_helio_state=(earth_helio_pos, earth_helio_vel),
            target_model_id=target_model_id,
            duration_s=duration_s,
            fps=fps,
            cloud_index_start=cloud_index,
        )
        # Redesigned targets replace the originals (same instance_id) before anything is written.
        by_id = {t['instance_id']: t for t in redesigned}
        all_targets = [by_id.get(t['instance_id'], t) for t in all_targets]

    # ── Sample physical properties (size_m, albedo) ───────────────────────────
    phys_rng = random.Random(f'{seed}-physical')
    for t in sorted(all_targets, key=lambda x: x['instance_id']):
        fam = t['family']
        fam_bounds = size_albedo_defaults.get(fam, SIZE_ALBEDO_DEFAULTS.get(fam))
        if fam_bounds is None:
            raise ValueError(f'No size/albedo defaults for family: {fam}')
        s_min, s_max = fam_bounds['size_m']
        a_min, a_max = fam_bounds['albedo']
        log_s = phys_rng.uniform(math.log(s_min), math.log(s_max))
        albedo = phys_rng.uniform(a_min, a_max)
        if targets is None or 'size_m' not in t:  # ready-made targets may bring their own
            t['size_m'] = float(math.exp(log_s))
            t['albedo'] = float(albedo)

    # ── Build scenario dict ───────────────────────────────────────────────────
    s = copy.deepcopy(base)

    # Rewrite manifest paths relative to output directory
    for package in s['model_packages']:
        old = (source_path.parent / package['manifest']).resolve()
        package['manifest'] = os.path.relpath(old, output).replace('\\', '/')
    for field in ('earth_manifest', 'starfield_manifest', 'moon_manifest'):
        if field in s['environment']:
            s['environment'][field] = os.path.relpath(
                (source_path.parent / s['environment'][field]).resolve(),
                output
            ).replace('\\', '/')

    # Overwrite scenario identity fields from spec
    s['scenario_id'] = spec['scenario_id']
    s['seed']        = seed
    s['epoch_utc']   = epoch_utc
    s['duration_s']  = duration_s
    s['fps']         = fps

    # Build objects list
    objects = []
    for t in all_targets:
        obj: dict = dict(
            instance_id=t['instance_id'],
            model_id=target_model_id,
            required=True,
            orbit_class=t['orbit_class'],
            initial_state=dict(
                position_m=[float(x) for x in t['r']],
                velocity_m_s=[float(x) for x in t['v']],
                quaternion_body_to_world_xyzw=[float(x) for x in t['quat']],
                angular_velocity_body_rad_s=[float(x) for x in t['omega']],
            ),
            size_m=t['size_m'],
            albedo=t['albedo'],
        )
        if t.get('debris_cloud_id') is not None:
            obj['debris_cloud_id'] = t['debris_cloud_id']
        objects.append(obj)

    s['objects']   = objects
    s['observers'] = observers
    s['contract']  = 'bastion.scenario'
    s['schema_version'] = 1
    s['world_frame'] = 'GCRF'
    if 'photometry' in spec:
        s['photometry'] = spec['photometry']

    # Update dynamics: force_model + correct approximations
    has_third_body = any(
        t['orbit_class'] in ('hyperbolic', 'comet') for t in all_targets
    )
    s['dynamics']['force_model'] = force_model
    approx = [
        a for a in s['dynamics'].get('approximations', [])
        if 'point-mass only' not in a.lower()
        and 'no third bodies' not in a.lower()
        and 'no third body' not in a.lower()
        and 'Earth point-mass only' not in a
    ]
    if has_third_body:
        approx.insert(0,
            'Earth point mass; hyperbolic and comet objects additionally have '
            'Sun and Moon point-mass perturbations via GMAT built-in ephemeris'
        )
    else:
        approx.insert(0, 'Earth point mass; no third-body perturbations')
    s['dynamics']['approximations'] = approx

    # ── Validate & write scenario.json ───────────────────────────────────────
    validate(s, 'scenario', output, True)
    _write_json(output / 'scenario.json', s)

    # ── Build elements.json ──────────────────────────────────────────────────
    elements_rows = []
    for t in all_targets:
        elems = t.get('elements') or _elements_from_state(t['r'], t['v'], mu)
        row: dict = dict(
            instance_id    = t['instance_id'],
            family         = t['family'],
            orbit_class    = t['orbit_class'],
            debris_cloud_id= t.get('debris_cloud_id'),
            size_m         = t['size_m'],
            albedo         = t['albedo'],
            a_m            = elems['a_m'],
            e              = elems['e'],
            inclination_rad= elems['inclination_rad'],
            raan_rad       = elems['raan_rad'],
            argp_rad       = elems['argp_rad'],
            perigee_m      = elems['perigee_m'],
            specific_energy_j_kg = elems['specific_energy_j_kg'],
            orbit_conditioned_encounter = t.get('orbit_conditioned_encounter', False),
            encounter_epoch_s  = t.get('encounter_epoch_s'),
            encounter_observer = t.get('encounter_observer'),
            encounter_range_m  = t.get('encounter_range_m'),
        )
        # comet extras
        if t['family'] == 'comet':
            row['heliocentric_a_m'] = t.get('heliocentric_a_m')
            row['heliocentric_e']   = t.get('heliocentric_e')
        # debris extras
        if t['family'] == 'debris_cloud':
            row['breakup_time_s'] = t.get('breakup_time_s')
        elements_rows.append(row)

    _write_json(output / 'elements.json', elements_rows)

    # ── build-manifest.json ──────────────────────────────────────────────────
    from adapter.provenance import git_state
    repo_root = _SIM_ROOT.parent

    v1_simplifications = [
        '一個世界一種設定檔',
        'exposure_s 與 aperture_m 只記錄，不影響渲染，渲染仍由 exposure_ev100 控制',
        'size_m 縮放渲染模型在 T08 實作',
    ]

    manifest = dict(
        contract      = 'bastion.build_scenario',
        spec          = spec,
        spec_sha256   = _spec_sha256(spec),
        commit        = git_state(repo_root),
        seed          = seed,
        counts        = family_counts,
        check         = check_results if check else 'skipped',
        labels        = dict(
            distribution_params = 'inference',
            thresholds          = 'inference',
        ),
        camera_profile = profile_data,
        size_albedo_defaults = size_albedo_defaults,
        v1_simplifications   = v1_simplifications,
        built_at       = datetime.now(timezone.utc).isoformat(),
    )

    _write_json(output / 'build-manifest.json', manifest)

    print(f'wrote {output}', flush=True)
    return manifest


# ═══════════════════════════════════════════════════════════════════════════════
# Check loop (check=True)
# ═══════════════════════════════════════════════════════════════════════════════

def _run_check(
    rng: random.Random,
    spec: dict,
    output: Path,
    all_targets: list[dict],
    source_path: Path,
    base: dict,
    observers: list,
    mu: float,
    axes: np.ndarray,
    ctx_base: dict,
    earth_helio_state: tuple,
    target_model_id: str,
    duration_s: float,
    fps: int,
    cloud_index_start: int,
) -> list[dict]:
    """Confirm that special-orbit targets appear in the ideal measurement layer.

    Returns list of attempt-result dicts (written into build-manifest).
    """
    from adapter.trajectory import build as build_trajectory
    from tools.run_ideal_measurements import run as run_ideal

    _SPECIAL_FAMILIES = {'high_ellipse', 'hyperbolic', 'comet', 'debris_cloud'}

    # Identify special targets (by family)
    special_targets = [t for t in all_targets if t['family'] in _SPECIAL_FAMILIES]
    if not special_targets:
        return [{'attempt': 0, 'status': 'no special targets', 'failures': []}], []

    # Group debris clouds for "any fragment visible" criterion
    cloud_groups: dict[str, list[int]] = {}   # cloud_id -> [instance_id]
    for t in special_targets:
        cid = t.get('debris_cloud_id')
        if cid:
            cloud_groups.setdefault(cid, []).append(t['instance_id'])

    check_root = output / '_check'
    check_results: list[dict] = []

    # determine duration for check: max t_e + 60, rounded to multiple of 2, <= duration_s
    max_te = max(
        (t.get('encounter_epoch_s') or 0.0) for t in special_targets
    )
    check_dur_raw = max_te + 60.0
    check_dur = int(math.ceil(check_dur_raw / 2.0)) * 2
    check_dur = max(2, min(int(duration_s), check_dur))

    current_special = list(special_targets)
    max_global_instance = max(t['instance_id'] for t in all_targets)

    for attempt_k in range(5):
        attempt_dir = check_root / f'attempt-{attempt_k:02d}'
        attempt_dir.mkdir(parents=True, exist_ok=True)

        # Build sub-scenario for this attempt
        sub_scen_path = _build_sub_scenario(
            attempt_dir=attempt_dir,
            source_path=source_path,
            base=base,
            observers=observers,
            special_targets=current_special,
            spec=spec,
            target_model_id=target_model_id,
            fps=fps,
            duration_s=duration_s,
            check_dur=check_dur,
            mu=mu,
        )
        traj_dir      = attempt_dir / 'native'
        ideal_dir     = attempt_dir / 'ideal'
        traj_dir.mkdir(parents=True, exist_ok=True)

        try:
            build_trajectory(str(sub_scen_path), str(traj_dir), check_dur, step=2)
            run_ideal(str(sub_scen_path), str(traj_dir / 'trajectory.bin'), str(ideal_dir), duration=check_dur)
        except Exception as exc:
            raise RuntimeError(f'build_scenario check attempt {attempt_k} failed: {exc}') from exc

        # Read events
        events_path = ideal_dir / 'events.jsonl'
        events = []
        if events_path.exists():
            for line in events_path.read_text(encoding='utf-8').splitlines():
                line = line.strip()
                if line:
                    events.append(json.loads(line))

        # Visible instance_ids (last - first >= 1)
        visible_ids: set[int] = set()
        for ev in events:
            first = ev.get('first_visible_frame', 0)
            last  = ev.get('last_visible_frame', 0)
            if last - first >= 1:
                visible_ids.add(ev['instance_id'])

        # Determine failures
        failures: list[int] = []
        seen_clouds: set[str] = set()
        for t in current_special:
            cid = t.get('debris_cloud_id')
            if cid is not None:
                if cid in seen_clouds:
                    continue
                seen_clouds.add(cid)
                # cloud passes if any fragment visible
                cloud_ids = [ct['instance_id'] for ct in current_special if ct.get('debris_cloud_id') == cid]
                if not any(iid in visible_ids for iid in cloud_ids):
                    # mark all fragment instance_ids as failing
                    failures.extend(cloud_ids)
            else:
                if t['instance_id'] not in visible_ids:
                    failures.append(t['instance_id'])

        attempt_result = dict(
            attempt   = attempt_k,
            status    = 'pass' if not failures else 'fail',
            visible   = sorted(visible_ids),
            failures  = sorted(failures),
        )
        check_results.append(attempt_result)

        if not failures:
            break

        if attempt_k < 4:
            # Re-design the failing targets using same rng (same stream)
            failed_set = set(failures)
            new_special = [t for t in current_special if t['instance_id'] not in failed_set]

            redone_clouds: set = set()
            for t in current_special:
                if t['instance_id'] not in failed_set:
                    continue
                family = t['family']
                if family == 'debris_cloud':
                    cid = t['debris_cloud_id']
                    if cid in redone_clouds:
                        continue
                    redone_clouds.add(cid)
                ctx = dict(ctx_base)
                ctx['encounter_window_s'] = spec.get('targets', [{}])[0].get(
                    'encounter_window_s',
                    [60, min(3600, int(duration_s) - 60)]
                )
                # find the original tspec for this family
                for tspec in spec.get('targets', []):
                    if tspec['family'] == family:
                        if 'encounter_window_s' in tspec:
                            ctx['encounter_window_s'] = tspec['encounter_window_s']
                        break

                if family == 'high_ellipse':
                    batch = _high_ellipse(rng, 1, observers, mu, axes, ctx)
                elif family == 'hyperbolic':
                    batch = _hyperbolic(rng, 1, observers, mu, axes, ctx)
                elif family == 'comet':
                    batch = _comet(rng, 1, observers, mu, axes, ctx,
                                   earth_helio_state=earth_helio_state)
                elif family == 'debris_cloud':
                    tspec_deb = next((ts for ts in spec.get('targets', []) if ts['family'] == 'debris_cloud'), {})
                    members = [ct for ct in current_special if ct.get('debris_cloud_id') == cid]
                    ci = int(cid.split('-')[1]) - 1  # keep the cloud id
                    batch = _debris_cloud(
                        rng, len(members), observers, mu, axes, ctx,
                        breakup_time_s=tspec_deb.get('breakup_time_s', -600.0),
                        dv_sigma_m_s=tspec_deb.get('dv_sigma_m_s', 30.0),
                        cloud_index=ci,
                    )
                else:
                    batch = []

                originals = members if family == 'debris_cloud' else [t]
                for nb, old in zip(batch, originals):
                    nb['instance_id'] = old['instance_id']  # keep original ID
                    nb['quat']  = old['quat']
                    nb['omega'] = old['omega']
                    new_special.append(nb)
            new_special.sort(key=lambda x: x['instance_id'])

            current_special = new_special
        else:
            raise RuntimeError(
                f'build_scenario check: failed after 5 attempts. '
                f'Targets still not visible: {failures}'
            )

    return check_results, current_special


def _build_sub_scenario(
    attempt_dir: Path,
    source_path: Path,
    base: dict,
    observers: list,
    special_targets: list[dict],
    spec: dict,
    target_model_id: str,
    fps: int,
    duration_s: float,
    check_dur: int,
    mu: float,
) -> None:
    """Write a sub-scenario JSON for the check attempt."""
    import copy

    sub = copy.deepcopy(base)

    # Fix manifest paths relative to attempt_dir
    for package in sub['model_packages']:
        old = (source_path.parent / package['manifest']).resolve()
        package['manifest'] = os.path.relpath(old, attempt_dir).replace('\\', '/')
    for field in ('earth_manifest', 'starfield_manifest', 'moon_manifest'):
        if field in sub['environment']:
            sub['environment'][field] = os.path.relpath(
                (source_path.parent / sub['environment'][field]).resolve(),
                attempt_dir
            ).replace('\\', '/')

    sub['scenario_id'] = spec['scenario_id'] + '-check'
    sub['seed']        = spec['seed']
    sub['epoch_utc']   = spec.get('epoch_utc', base['epoch_utc'])
    sub['duration_s']  = float(check_dur)
    sub['fps']         = fps
    sub['contract']    = 'bastion.scenario'
    sub['schema_version'] = 1
    sub['world_frame'] = 'GCRF'
    sub['observers']   = observers

    has_third_body = any(t['orbit_class'] in ('hyperbolic', 'comet') for t in special_targets)
    force_model = spec.get('force_model', 'point_mass')
    sub['dynamics']['force_model'] = force_model
    approx = [
        a for a in sub['dynamics'].get('approximations', [])
        if 'point-mass only' not in a.lower()
        and 'no third bodies' not in a.lower()
        and 'no third body' not in a.lower()
        and 'Earth point-mass only' not in a
    ]
    if has_third_body:
        approx.insert(0,
            'Earth point mass; hyperbolic and comet objects additionally have '
            'Sun and Moon point-mass perturbations via GMAT built-in ephemeris (check sub-scenario)'
        )
    else:
        approx.insert(0, 'Earth point mass; no third-body perturbations (check sub-scenario)')
    sub['dynamics']['approximations'] = approx

    objects = []
    for t in special_targets:
        obj: dict = dict(
            instance_id=t['instance_id'],
            model_id=target_model_id,
            required=True,
            orbit_class=t['orbit_class'],
            initial_state=dict(
                position_m=[float(x) for x in t['r']],
                velocity_m_s=[float(x) for x in t['v']],
                quaternion_body_to_world_xyzw=[float(x) for x in t['quat']],
                angular_velocity_body_rad_s=[float(x) for x in t['omega']],
            ),
        )
        if t.get('debris_cloud_id') is not None:
            obj['debris_cloud_id'] = t['debris_cloud_id']
        objects.append(obj)
    sub['objects'] = objects

    # Create world subdir (expected by trajectory builder)
    (attempt_dir / 'world').mkdir(parents=True, exist_ok=True)

    validate(sub, 'check-sub-scenario', attempt_dir, True)
    sub_path = attempt_dir / 'scenario.json'
    sub_path.write_text(json.dumps(sub, separators=_JSON_SEP) + '\n', encoding='utf-8')
    return sub_path


# ═══════════════════════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    parser = argparse.ArgumentParser(
        description='BASTION T03 scenario builder',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--spec',   required=True, type=Path,
                        help='Path to spec JSON file')
    parser.add_argument('--output', required=True, type=Path,
                        help='Output directory (must not exist)')
    parser.add_argument('--no-check', action='store_true',
                        help='Skip ideal-layer visibility check')
    args = parser.parse_args()

    manifest = build(args.spec, args.output, check=not args.no_check)
    print(json.dumps({'status': 'ok', 'output': str(args.output),
                      'counts': manifest['counts']}, indent=2))


if __name__ == '__main__':
    main()

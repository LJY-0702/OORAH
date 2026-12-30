"""Offline ICRS catalogue motion and observer-aware GCRS directions.

Astropy/ERFA supplies astronomy; BASTION supplies SI observer navigation.
Reference and limitations: docs/archive/research-visual-realism.md, cards 6–10.
This module does not alter camera pointing, exposure, or dynamics.
"""
from pathlib import Path

import numpy as np
import astropy.units as u
from astropy.coordinates import (
    CartesianRepresentation, Distance, GCRS, SkyCoord,
    get_body_barycentric, solar_system_ephemeris,
)
from astropy.time import Time, TimeDelta
from astropy.utils import iers

iers.conf.auto_download = False


def read_hipparcos(path, magnitude_limit=6):
    """Read original H8/H9, not rounded/precessed mirror RA/Dec columns.

    ESA 1997 SP-1200 / CDS I/239, CC BY-NC 3.0 IGO, Credit: ESA.
    Preserve published error/correlation and multiplicity flags for auditing.
    No radial velocity is present in this source.
    """
    from astropy.io import fits
    result = []
    def number(value):
        return float('nan') if str(value).strip().lower() in ('null','') else float(value)
    with fits.open(path) as hdus:
        for row in hdus[1].data:
            fields = dict(ra_deg='ra_deg', dec_deg='dec_deg', parallax_mas='parallax',
                          pm_ra_cosdec_mas_yr='pm_ra', pm_dec_mas_yr='pm_dec', vmag='vmag')
            values = {key: number(row[source]) for key,source in fields.items()}
            if not all(np.isfinite(v) for v in values.values()):
                continue
            if values['vmag'] > magnitude_limit or values['parallax_mas'] <= 0:
                continue
            result.append(dict(hip=int(row['hip_number']), epoch_jyear_tt=1991.25,
                **values,
                source_errors={k: number(row[k]) for k in ('ra_error','dec_error',
                    'parallax_error','pm_ra_error','pm_dec_error')},
                source_correlations={k: number(row[k]) for k in row.array.names if k.startswith('crl_')},
                multiplicity_flag=str(row['dbl_mult_annex']).strip().replace('null',''),
                astrometric_reference=str(row['astrom_ref_dbl']).strip().replace('null','')))
    return result


class Astronomy:
    def __init__(self, kernel, catalogue, epoch_utc):
        self.kernel = Path(kernel).resolve()
        if not self.kernel.is_file():
            raise FileNotFoundError(f'Local ephemeris missing: {self.kernel}')
        self.epoch = Time(epoch_utc, format='isot', scale='utc')
        self.catalogue = catalogue
        self.fixed_star_result = None
        if not catalogue:
            raise ValueError('An authoritative catalogue with its original epoch is required')
        for row in catalogue:
            if row['parallax_mas'] <= 0:
                raise ValueError(f"HIP {row['hip']}: positive measured parallax required for this tier")
        self.stars = SkyCoord(
            ra=[r['ra_deg'] for r in catalogue]*u.deg,
            dec=[r['dec_deg'] for r in catalogue]*u.deg,
            distance=Distance(parallax=[r['parallax_mas'] for r in catalogue]*u.mas),
            pm_ra_cosdec=[r['pm_ra_cosdec_mas_yr'] for r in catalogue]*u.mas/u.yr,
            pm_dec=[r['pm_dec_mas_yr'] for r in catalogue]*u.mas/u.yr,
            radial_velocity=[r.get('radial_velocity_km_s', 0) for r in catalogue]*u.km/u.s,
            obstime=Time([r['epoch_jyear_tt'] for r in catalogue], format='jyear', scale='tt'),
            frame='icrs',
        )

    def frame(self, timestamp_s, position_m, velocity_m_s, fixed_stars=False):
        """Input navigation axes are ICRS-aligned geocentric inertial axes.

        Star output is apparent GCRS direction, including annual + satellite
        aberration, parallax and solar deflection. Solar-system lighting uses
        geometric same-time vectors, deliberately distinct from apparent discs.
        Missing radial velocities are explicitly zero assumptions, not measured.
        """
        time = self.epoch + TimeDelta(timestamp_s, format='sec')
        frame = GCRS(obstime=time,
                     obsgeoloc=CartesianRepresentation(np.asarray(position_m)*u.m),
                     obsgeovel=CartesianRepresentation(np.asarray(velocity_m_s)*u.m/u.s))
        with solar_system_ephemeris.set(str(self.kernel)):
            if not fixed_stars or self.fixed_star_result is None:
                apparent = self.stars.apply_space_motion(new_obstime=time).transform_to(frame)
                xyz = apparent.cartesian.xyz.value.T
                directions = xyz/np.linalg.norm(xyz, axis=1)[:, None]
                stars=[dict(hip=r['hip'], apparent_direction_gcrs=d.tolist(),
                            radial_velocity_assumed_zero='radial_velocity_km_s' not in r)
                       for r,d in zip(self.catalogue,directions)]
                if fixed_stars:self.fixed_star_result=(time.utc.isot+'Z',stars)
            else:stars=self.fixed_star_result[1]
            earth = get_body_barycentric('earth', time)
            bodies = {}
            for name in ('sun', 'moon'):
                geocentric = (get_body_barycentric(name, time)-earth).xyz.to_value(u.m)
                local = geocentric-np.asarray(position_m)
                distance = float(np.linalg.norm(local))
                bodies[name] = dict(position_gcrf_m=geocentric.tolist(),
                                    observer_distance_m=distance,
                                    geometric_direction_gcrf=(local/distance).tolist())
        return dict(timestamp_utc=time.utc.isot+'Z', timestamp_s=timestamp_s,
                    direction_frame='GCRS_ICRS_aligned_axes',
                    stars=stars,
                    fixed_star_background=fixed_stars,
                    star_reference_timestamp_utc=self.fixed_star_result[0] if fixed_stars else time.utc.isot+'Z',
                    **bodies)

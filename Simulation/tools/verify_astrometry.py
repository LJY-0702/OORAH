"""Bounded requested astronomy acceptance; no rendering or dynamics test suite.

Independent implementation check shares ESA inputs and JPL kernel. It cannot
establish absolute source accuracy or a calibrated image centroid.
"""
import csv
import hashlib
import json
import math
from pathlib import Path
import sys
import warnings

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import numpy as np
from astropy.time import Time
from astropy.utils.exceptions import AstropyWarning
from skyfield.api import load, load_file, Star
from skyfield.vectorlib import VectorFunction
from adapter.astronomy import Astronomy, read_hipparcos

CACHE=ROOT/'.setup-cache/environment-assets'


class Navigation(VectorFunction):
    center=399
    target=-100001

    def __init__(self,position,velocity):
        self.position=np.asarray(position)/149597870700
        self.velocity=np.asarray(velocity)*86400/149597870700

    def _at(self,time):
        return self.position,self.velocity,self.position,None


def separation(a,b):
    return math.degrees(math.atan2(np.linalg.norm(np.cross(a,b)),np.dot(a,b)))*3600


def main():
    # NASA export has invalid TNULL metadata for floating columns; original
    # values remain floats/NaN. Only suppress this named formatting warning.
    warnings.filterwarnings('ignore', message='Invalid keyword for column.*', category=AstropyWarning)
    catalogue=read_hipparcos(CACHE/'hipparcos.fits')
    single=[r for r in catalogue if not r['multiplicity_flag'] and not r['astrometric_reference']]
    sample=sorted(single,key=lambda r:r['vmag'])[:19]
    hip2021=next(r for r in catalogue if r['hip']==2021)
    sample.append(hip2021)
    astronomy=Astronomy(CACHE/'de440s.bsp',sample,'2026-10-12T00:00:00')
    ts=load.timescale(builtin=True)
    kernel=load_file(str(CACHE/'de440s.bsp'))
    stars=Star(ra_hours=np.array([r['ra_deg']/15 for r in sample]),
               dec_degrees=np.array([r['dec_deg'] for r in sample]),
               ra_mas_per_year=np.array([r['pm_ra_cosdec_mas_yr'] for r in sample]),
               dec_mas_per_year=np.array([r['pm_dec_mas_yr'] for r in sample]),
               parallax_mas=np.array([r['parallax_mas'] for r in sample]),
               epoch=ts.tt_jd(Time(1991.25,format='jyear',scale='tt').jd))
    comparisons=[]
    for seconds in (0,5,10):
        for name,position,velocity in [('observer-1',[6878137,0,0],[0,7600,0]),
                                       ('observer-2',[0,6878137,0],[-7600,0,0])]:
            result=astronomy.frame(seconds,position,velocity)
            time=ts.from_astropy(Time(result['timestamp_utc'],scale='utc'))
            observer=(kernel['earth']+Navigation(position,velocity)).at(time)
            apparent=observer.observe(stars).apparent()
            reference=apparent.position.au.T
            reference/=np.linalg.norm(reference,axis=1)[:,None]
            sun=observer.observe(kernel['sun']).apparent().position.au
            sun/=np.linalg.norm(sun)
            for row,computed,expected in zip(sample,result['stars'],reference):
                elongation=separation(expected,sun)/3600
                residual=separation(computed['apparent_direction_gcrs'],expected)
                comparisons.append(dict(hip=row['hip'],observer=name,timestamp_s=seconds,
                                        solar_elongation_deg=elongation,residual_arcsec=residual,
                                        in_gate=elongation>=15))
    eligible=[r['residual_arcsec'] for r in comparisons if r['in_gate']]
    # Source discrepancy checks position epoch BEFORE apparent transformation.
    source_motion=Astronomy(CACHE/'de440s.bsp',[hip2021],'2000-01-01T12:00:00')
    propagated=source_motion.stars.apply_space_motion(new_obstime=Time('J2000',scale='tt'))
    with (CACHE/'hyg-v41.csv').open(encoding='utf-8') as stream:
        hyg=next(r for r in csv.DictReader(stream) if r['hip']=='2021')
    ra,dec=float(hyg['rarad']),float(hyg['decrad'])
    source_residual=separation(propagated.cartesian.xyz.value[:,0]/np.linalg.norm(propagated.cartesian.xyz.value[:,0]),
                              [math.cos(dec)*math.cos(ra),math.cos(dec)*math.sin(ra),math.sin(dec)])
    report=dict(evidence_label='project-validated',implementation_gate_passed=max(eligible)<=1,
                max_transform_disagreement_arcsec=max(eligible),gate_arcsec=1,
                sample_hip_ids=[r['hip'] for r in sample],comparisons=comparisons,
                hip2021_hyg_j2000_source_discrepancy_arcsec=source_residual,
                source_sha256={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in
                    (CACHE/'hipparcos.fits',CACHE/'de440s.bsp')},
                limitations=['shared catalogue/kernel; agreement does not prove absolute sky accuracy',
                    'missing radial velocities assumed zero in both implementations',
                    'catalogue covariance retained but not yet propagated',
                    'this numerical check does not exercise Unreal; see separate star-projection.json and integrated sky smoke',
                    'source data CC BY-NC 3.0 IGO, Credit ESA; not unrestricted commercial data'])
    destination=ROOT/'docs/validation/astrometry.json'
    destination.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('comparisons','source_sha256','limitations','sample_hip_ids')}))
    if not report['implementation_gate_passed']:raise SystemExit(1)


if __name__=='__main__':main()

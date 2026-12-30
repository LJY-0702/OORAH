"""Persistent GMAT orbit propagation, without GUI.

API references: NASA GMAT R2026a Ex_R2020a_PropagationStep.py / BasicFM,
D. Conway, Thinking Systems, Inc.; upstream code/licensing retained in
dependencies/gmat-reference. This adapter is original BASTION code.
"""
from datetime import datetime
import math
import os
from pathlib import Path
import sys
import numpy as np

ROOT=Path(__file__).resolve().parents[1]


class GmatOrbits:
    def __init__(self, bodies, epoch, mu, third_body=False):
        install=Path(os.environ.get('BASTION_GMAT_ROOT',ROOT/'.setup-cache/gmat/R2026a')).resolve()
        startup=install/'bin/api_startup_file.txt'
        if not startup.is_file():
            raise RuntimeError(f'GMAT startup missing: {startup}; run Setup-Gmat.ps1. No RK4 fallback.')
        sys.path.insert(0,str(install/'bin'))
        import gmatpy as g
        self.g=g
        # The Python wrapper returns None on successful Setup; failures raise.
        g.Setup(str(startup))
        g.Clear()
        earth=g.GetSolarSystem().GetBody('Earth')
        earth.SetField('Mu',mu/1e9)
        coords=g.Construct('CoordinateSystem','BastionEarthICRF')
        coords.SetField('Origin','Earth')
        coords.SetRefObject(g.Construct('ICRF','BastionICRFAxes'),g.AXIS_SYSTEM,'')
        utc=datetime.fromisoformat(epoch.replace('Z','+00:00'))
        months=['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec']
        date=f'{utc.day:02d} {months[utc.month-1]} {utc.year} {utc:%H:%M:%S}.{utc.microsecond//1000:03d}'
        self.ships=[]
        for i,body in enumerate(bodies):
            s=g.Construct('Spacecraft',f'BastionBody{i}')
            s.SetField('DateFormat','UTCGregorian');s.SetField('Epoch',date)
            s.SetField('CoordinateSystem','BastionEarthICRF');s.SetField('DisplayStateType','Cartesian')
            state=body[2]
            for key,value in zip(['X','Y','Z','VX','VY','VZ'],state['position_m']+state['velocity_m_s']):
                s.SetField(key,value/1000)
            self.ships.append(s)
        force=g.Construct('ForceModel','BastionForces');force.SetField('CentralBody','Earth')
        pm=g.Construct('PointMassForce','BastionEarthGravity');pm.SetField('BodyName','Earth');force.AddForce(pm)
        if third_body:
            sun_pm=g.Construct('PointMassForce','BastionSunGravity');sun_pm.SetField('BodyName','Sun');force.AddForce(sun_pm)
            moon_pm=g.Construct('PointMassForce','BastionMoonGravity');moon_pm.SetField('BodyName','Luna');force.AddForce(moon_pm)
        prop=g.Construct('Propagator','BastionProp')
        prop.SetReference(g.Construct('PrinceDormand78','BastionIntegrator'));prop.SetReference(force)
        prop.SetField('InitialStepSize',.25);prop.SetField('MinStep',0);prop.SetField('Accuracy',1e-12)
        g.Initialize()
        if not math.isclose(float(earth.GetField('Mu'))*1e9,mu,rel_tol=1e-13):
            raise RuntimeError('GMAT Earth gravitational parameter differs from scenario')
        for s in self.ships:prop.AddPropObject(s)
        prop.PrepareInternals()
        self.prop=prop;self.integrator=prop.GetPropagator();self.time=0.0
        self.converter=g.CoordinateConverter()
        self.internal_coords=g.GetObject('EarthMJ2000Eq');self.external_coords=coords
        self.epoch_a1=self.ships[0].GetEpoch()
        # EarthICRF external states are converted by GMAT to its internal MJ2000 frame.
        # Preserve the API objects throughout; GetCartesianState converts back.
        for s,body in zip(self.ships,bodies):
            got=[float(s.GetCartesianState()[i])*1000 for i in range(6)]
            expected=body[2]['position_m']+body[2]['velocity_m_s']
            if max(abs(a-b) for a,b in zip(got,expected))>1e-5:
                raise RuntimeError('GMAT initial Cartesian frame/unit round-trip failed')

    def step(self,dt):
        if not self.integrator.Step(dt):raise RuntimeError('GMAT propagation failed')
        achieved=self.integrator.GetStepTaken()
        if not math.isclose(achieved,dt,rel_tol=1e-10,abs_tol=1e-10):
            raise RuntimeError(f'GMAT step {achieved} differs from requested {dt}')
        self.integrator.UpdateSpaceObject();self.time+=dt
        # All bodies share epoch and Earth origin. Ask GMAT for the linear
        # frame transform once, rather than 30,000 Python/native conversions.
        g=self.g;epoch=self.ships[0].GetEpoch();columns=[]
        for axis in range(3):
            value=[0.]*6;value[axis]=1.;converted=g.Rvector6()
            if not self.converter.Convert(g.A1Mjd(epoch),g.Rvector6(*value),self.internal_coords,converted,self.external_coords):
                raise RuntimeError('GMAT frame conversion failed')
            columns.append([float(converted[i]) for i in range(6)])
        transform=np.array(columns).T
        raw=np.array(self.integrator.GetState(),dtype=np.float64).reshape(-1,6)
        if len(raw)!=len(self.ships):raise RuntimeError('GMAT state layout differs from six Cartesian values per object')
        result=np.empty_like(raw);result[:,:3]=raw[:,:3]@transform[:3].T
        result[:,3:]=raw[:,3:]@transform[:3].T+raw[:,:3]@transform[3:].T
        result*=1000
        if not np.isfinite(result).all():raise RuntimeError('Nonfinite GMAT state')
        for s in (self.ships[0],self.ships[-1]):
            if abs((s.GetEpoch()-self.epoch_a1)*86400-self.time)>1e-4:
                raise RuntimeError('GMAT epoch drift exceeds 100 microseconds')
        return result.tolist()

"""Compare scheduling against saved native masks and independent dense triangles."""
import json
from pathlib import Path
import sys
import tempfile
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.population_stream import PopulationStream
from adapter.geometry import camera_pose


def check():
    scenario=ROOT/'scenarios/stargaze-gmat-50-10.json'
    with tempfile.TemporaryDirectory(dir=ROOT/'outputs',prefix='scheduler-check-') as temporary:
        stream=PopulationStream(scenario,Path(temporary)/'world',10)
        world=[json.loads(x) for x in (ROOT/'outputs/mask-events-boundary-native-01/worldstate.jsonl').read_text().splitlines()]
        annotations=[json.loads(x) for x in (ROOT/'outputs/mask-events-boundary-native-01/annotations.jsonl').read_text().splitlines()]
        visible_frames=0
        for r,a in zip(world,annotations):
            stream.states=[o['state'] for o in r['objects']]+[o['state'] for o in r['observers']]
            scheduled=stream.possible(0)
            if any(t['visible_pixel_count'] for t in a['truth']['targets']):
                assert scheduled[a['observer_id']],f"Native hit missed at {r['frame_index']}"
                visible_frames+=1
        rng=np.random.default_rng(7)
        camera=dict(width=32,height=32,K=[[60,0,16],[0,60,16],[0,0,1]])
        dense_hits=0
        for _ in range(300):
            z=rng.uniform(20,100);pixel=rng.integers(2,30,size=2)+.5
            centre=np.r_[(pixel-16)*z/60,z]
            velocity=rng.uniform(-10,10,size=3);acceleration=rng.uniform(-.2,.2,size=3)
            radius=rng.uniform(.2,1)
            offsets=np.array([[-.7,-.5,0],[.7,-.5,0],[0,.8,0]])*radius
            covered=False
            grid=np.stack(np.meshgrid(np.arange(32)+.5,np.arange(32)+.5),axis=-1).reshape(-1,2)
            for t in np.linspace(0,1,31):
                vertices=centre+velocity*t+.5*acceleration*t*t+offsets
                triangle=vertices[:,:2]/vertices[:,2,None]*60+16
                ab,ac=triangle[1]-triangle[0],triangle[2]-triangle[0]
                determinant=ab[0]*ac[1]-ab[1]*ac[0]
                if abs(determinant)<1e-12:continue
                q=grid-triangle[0]
                u=(q[:,0]*ac[1]-q[:,1]*ac[0])/determinant
                v=(ab[0]*q[:,1]-ab[1]*q[:,0])/determinant
                if np.any((u>=0)&(v>=0)&(u+v<=1)):covered=True;break
            if covered:
                bound=radius+.5*np.linalg.norm(acceleration)
                assert stream.pixel_capsule_possible(centre[None,:],(centre+velocity)[None,:],np.array([bound]),camera)
                dense_hits+=1
    report=dict(evidence_kind='project-validated',passed=True,native_visible_frames_checked=visible_frames,
        independent_dense_triangle_cases=300,dense_hit_cases=dense_hits,
        scope='saved satellite01 native mask sequence plus bounded synthetic projected triangles; not complete month or all50 dense native equivalence')
    (ROOT/'docs/validation/population-scheduler.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))


if __name__=='__main__':check()

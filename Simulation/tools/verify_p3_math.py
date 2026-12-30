"""Independent mathematical checks for source normals and finite Earth light."""
import json
import math
from pathlib import Path
import sys
import numpy as np

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.glb import load,write,flat_material
from adapter.earthshine import disk_lights


def main():
    temporary=ROOT/'.cache/p3-math';temporary.mkdir(parents=True,exist_ok=True)
    original=temporary/'nonuniform.glb'
    normal=np.array([1,1,1])/math.sqrt(3)
    write(original,[dict(positions=[[0,0,0],[1,0,0],[0,1,0]],normals=[normal.tolist()]*3,
        indices=[0,1,2],material=flat_material([.5]*3))])
    # Modify the node scale in a second GLB while retaining its binary chunk.
    import struct
    blob=original.read_bytes();size=struct.unpack_from('<I',blob,12)[0]
    document=json.loads(blob[20:20+size]);document['nodes'][0]['scale']=[2,1,.5]
    binary=blob[28+size:];text=json.dumps(document).encode();text+=b' '*((-len(text))%4)
    testblob=struct.pack('<III',0x46546c67,2,28+len(text)+len(binary))+struct.pack('<II',len(text),0x4e4f534a)+text+struct.pack('<II',len(binary),0x004e4942)+binary
    actual=np.asarray(load(testblob,preserve_normals=True)[0]['normals'])
    expected=np.array([.5,1,2]);expected/=np.linalg.norm(expected)
    error=float(np.max(np.abs(actual-expected)))
    if error>1e-7:raise AssertionError('Inverse-transpose normals incorrect')
    cases=[]
    for position,sun in [([6900000,0,0],[1.5e11,0,0]),([-6900000,0,0],[1.5e11,0,0]),([0,6900000,0],[0,1.5e11,0])]:
        coarse,meta=disk_lights(position,sun,5)
        fine,_=disk_lights(position,sun,5,64,64)
        # A test surface facing Earth's center; integrate source radiance*cos.
        face=-np.asarray(position,dtype=float)/np.linalg.norm(position)
        def irradiance(lights):
            return sum(s['solar_relative_radiance_solid_angle']*max(0,np.dot(face,s['source_direction_gcrf'])) for s in lights)
        a,b=irradiance(coarse),irradiance(fine)
        relative=abs(a-b)/b if b else abs(a-b)
        if relative>.015:raise AssertionError('Earth disk quadrature exceeds declared 1.5% check')
        cases.append(dict(position_m=position,relative_irradiance=float(a),fine_relative_irradiance=float(b),relative_error=float(relative)))
    if cases[1]['relative_irradiance']!=0 or abs(cases[0]['relative_irradiance']-cases[2]['relative_irradiance'])>1e-12:
        raise AssertionError('Night-side or rotational symmetry check failed')
    report=dict(evidence_label='project-validated',passed=True,normal_inverse_transpose_max_error=error,earthshine_cases=cases,
        limitation='Validates this grey Lambert numerical model, not real Earth/cloud/ocean BRDF or absolute lux')
    (ROOT/'docs/validation/p3-math.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':main()

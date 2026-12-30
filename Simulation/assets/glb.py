"""Original bounded GLB builder/importer for static triangle assets (glTF 2.0)."""
import copy
import json
import math
import os
from pathlib import Path
import struct
import sys
from adapter.geometry import rotation


def write(path,primitives):
    binary=bytearray();views=[];accessors=[];materials=[];images=[];textures=[];meshes=[]
    def blob(data,target=None):
        binary.extend(b'\0'*((-len(binary))%4));offset=len(binary);binary.extend(data)
        view=dict(buffer=0,byteOffset=offset,byteLength=len(data))
        if target:view['target']=target
        views.append(view);return len(views)-1
    def attribute(values,size,component=5126,kind=None):
        flat=[v for row in values for v in row] if size>1 else values
        view=blob(struct.pack('<'+('f' if component==5126 else 'I')*len(flat),*flat),34962 if component==5126 else 34963)
        value=dict(bufferView=view,componentType=component,count=len(values),type=kind or ('SCALAR' if size==1 else f'VEC{size}'))
        if size==3 and component==5126:
            value['min']=[min(row[i] for row in values) for i in range(3)];value['max']=[max(row[i] for row in values) for i in range(3)]
        accessors.append(value);return len(accessors)-1
    for primitive in primitives:
        attributes=dict(POSITION=attribute(primitive['positions'],3),NORMAL=attribute(primitive['normals'],3))
        if 'uv' in primitive:attributes['TEXCOORD_0']=attribute(primitive['uv'],2)
        if 'colors' in primitive:attributes['COLOR_0']=attribute(primitive['colors'],4)
        material=copy.deepcopy(primitive['material'])
        if 'image' in material:
            image=material.pop('image');images.append(dict(bufferView=blob(image['bytes']),mimeType=image['mime']))
            textures.append(dict(source=len(images)-1))
            material['pbrMetallicRoughness']['baseColorTexture']=dict(index=len(textures)-1)
        materials.append(material)
        meshes.append(dict(attributes=attributes,indices=attribute(primitive['indices'],1,5125),material=len(materials)-1,mode=4))
    binary.extend(b'\0'*((-len(binary))%4))
    document=dict(asset=dict(version='2.0',generator='BASTION original static asset converter'),scene=0,scenes=[dict(nodes=[0])],nodes=[dict(mesh=0)],
                  meshes=[dict(primitives=meshes)],materials=materials,buffers=[dict(byteLength=len(binary))],bufferViews=views,accessors=accessors)
    if images:document.update(images=images,textures=textures)
    extensions=sorted({name for material in materials for name in material.get('extensions',{})})
    if extensions:document['extensionsUsed']=extensions
    encoded=json.dumps(document,separators=(',',':')).encode();encoded+=b' '*((-len(encoded))%4)
    path.write_bytes(struct.pack('<III',0x46546c67,2,28+len(encoded)+len(binary))+struct.pack('<II',len(encoded),0x4e4f534a)+encoded+struct.pack('<II',len(binary),0x004e4942)+binary)


def flat_material(color,unlit=False):
    value=dict(pbrMetallicRoughness=dict(baseColorFactor=list(color)+[1],metallicFactor=0,roughnessFactor=.7),alphaMode='OPAQUE')
    if unlit:value['extensions']=dict(KHR_materials_unlit={})
    return value


def load(blob,preserve_textures=False,image_loader=None,*,preserve_normals=False,preserve_materials=False):
    size=struct.unpack_from('<I',blob,12)[0];j=json.loads(blob[20:20+size]);binary=blob[28+size:]
    formats={5121:'B',5123:'H',5125:'I',5126:'f'};sizes={'SCALAR':1,'VEC2':2,'VEC3':3,'VEC4':4}
    def accessor(index):
        a=j['accessors'][index]
        if 'sparse' in a or a.get('normalized'):raise ValueError('Sparse/normalized accessors require a separate converter')
        v=j['bufferViews'][a['bufferView']];n=sizes[a['type']];fmt='<'+formats[a['componentType']]*n
        stride=v.get('byteStride',struct.calcsize(fmt));offset=v.get('byteOffset',0)+a.get('byteOffset',0)
        return [list(struct.unpack_from(fmt,binary,offset+i*stride)) for i in range(a['count'])]
    def matmul(a,b):return [[sum(a[i][k]*b[k][l] for k in range(4)) for l in range(4)] for i in range(4)]
    identity=[[int(i==k) for k in range(4)] for i in range(4)]
    primitives=[]
    def visit(index,parent,chain):
        if index in chain or len(chain)>64:raise ValueError('Invalid node hierarchy')
        node=j['nodes'][index]
        if 'matrix' in node:m=[[node['matrix'][col*4+row] for col in range(4)] for row in range(4)]
        else:
            q=node.get('rotation',[0,0,0,1]);length=math.hypot(*q);q=[v/length for v in q]
            r=rotation(q);scale=node.get('scale',[1,1,1]);t=node.get('translation',[0,0,0])
            m=[[r[row][col]*scale[col] for col in range(3)]+[t[row]] for row in range(3)]+[[0,0,0,1]]
        world=matmul(parent,m)
        if 'mesh' in node:
            for p in j['meshes'][node['mesh']]['primitives']:
                if p.get('mode',4)!=4:raise ValueError('Only triangle primitives supported')
                compression=p.get('extensions',{}).get('KHR_draco_mesh_compression')
                decoded=None
                if compression:
                    installed=Path(__file__).resolve().parents[1]/'.setup-cache/dracopy/installed'
                    sys.path.insert(0,str(installed))
                    dependency=next(installed.glob('*.data/platlib'))
                    with os.add_dll_directory(str(dependency)):
                        import DracoPy
                    view=j['bufferViews'][compression['bufferView']];offset=view.get('byteOffset',0)
                    decoded=DracoPy.decode(binary[offset:offset+view['byteLength']])
                    def decoded_attribute(name):return decoded.get_attribute_by_unique_id(compression['attributes'][name])['data'].tolist()
                    positions=decoded_attribute('POSITION')
                else:positions=accessor(p['attributes']['POSITION'])
                positions=[[sum(world[row][col]*v[col] for col in range(3))+world[row][3] for row in range(3)] for v in positions]
                indices=decoded.faces.reshape(-1).tolist() if decoded is not None else ([v[0] for v in accessor(p['indices'])] if 'indices' in p else list(range(len(positions))))
                source=j.get('materials',[{}])[p.get('material',0)]
                pbr=source.get('pbrMetallicRoughness',{})
                if preserve_materials:
                    material=copy.deepcopy(source)
                    # Two-sided faces are baked below; avoid two overlapping
                    # two-sided raster surfaces while preserving their shading.
                    material.pop('doubleSided',None)
                    pbr_copy=material.setdefault('pbrMetallicRoughness',{})
                    pbr_copy.setdefault('baseColorFactor',[1,1,1,1])
                    pbr_copy.setdefault('metallicFactor',1)
                    pbr_copy.setdefault('roughnessFactor',1)
                    if any('Texture' in key for key in pbr_copy if key!='baseColorTexture') or any('Texture' in key for key in material):
                        raise ValueError('Additional material textures require a dedicated texture-preserving converter')
                    if 'baseColorTexture' in pbr_copy and not preserve_textures:
                        raise ValueError('Material preservation requires texture preservation')
                else:
                    material=flat_material([max(0,min(1,c)) for c in pbr.get('baseColorFactor',[.7,.7,.7,1])[:3]])
                uv=None
                if preserve_textures and 'baseColorTexture' in pbr:
                    texture=j['textures'][pbr['baseColorTexture']['index']];image=j['images'][texture['source']]
                    if 'uri' in image:
                        if image_loader is None:raise ValueError('External image requires explicit archive loader')
                        image_bytes=image_loader(image['uri'])
                    else:
                        view=j['bufferViews'][image['bufferView']];offset=view.get('byteOffset',0);image_bytes=binary[offset:offset+view['byteLength']]
                    material['image']=dict(bytes=image_bytes,mime=image.get('mimeType','image/png' if image_bytes.startswith(b'\x89PNG') else 'image/jpeg'))
                    uv=decoded_attribute('TEXCOORD_0') if decoded is not None else accessor(p['attributes']['TEXCOORD_0'])
                elif preserve_materials and 'TEXCOORD_0' in p['attributes']:
                    uv=decoded_attribute('TEXCOORD_0') if decoded is not None else accessor(p['attributes']['TEXCOORD_0'])
                source_normals=None
                if preserve_normals and 'NORMAL' in p['attributes']:
                    raw=decoded_attribute('NORMAL') if decoded is not None else accessor(p['attributes']['NORMAL'])
                    a=[row[:3] for row in world[:3]]
                    cofactors=[[
                        a[(i+1)%3][(k+1)%3]*a[(i+2)%3][(k+2)%3]-a[(i+1)%3][(k+2)%3]*a[(i+2)%3][(k+1)%3]
                        for k in range(3)] for i in range(3)]
                    # Cyclic minors already include the cofactor signs.
                    determinant=sum(a[0][k]*cofactors[0][k] for k in range(3))
                    if abs(determinant)<1e-15:raise ValueError('Singular baked normal transform')
                    source_normals=[]
                    for n in raw:
                        transformed=[sum(cofactors[i][k]*n[k] for k in range(3))/determinant for i in range(3)]
                        length=math.hypot(*transformed)
                        if not math.isfinite(length) or length<1e-15:raise ValueError('Invalid source normal')
                        source_normals.append([x/length for x in transformed])
                # Face normals make arbitrary baked node scales safe; preserve geometry/material groups.
                vertices=[];normals=[];newindices=[];newuv=[]
                for start in range(0,len(indices),3):
                    triangle=[positions[i] for i in indices[start:start+3]]
                    a=[triangle[1][i]-triangle[0][i] for i in range(3)];b=[triangle[2][i]-triangle[0][i] for i in range(3)]
                    normal=[a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];length=math.hypot(*normal)
                    if length<1e-15:continue
                    normal=[v/length for v in normal]
                    for order in ([0,1,2],[2,1,0]) if source.get('doubleSided') else ([0,1,2],):
                        for corner in order:
                            shade=source_normals[indices[start+corner]] if source_normals is not None else normal
                            newindices.append(len(vertices));vertices.append(triangle[corner]);normals.append(shade if order==[0,1,2] else [-v for v in shade])
                            if uv:newuv.append(uv[indices[start+corner]])
                value=dict(positions=vertices,normals=normals,indices=newindices,material=material,source_mesh_name=j['meshes'][node['mesh']].get('name',''))
                if uv:value['uv']=newuv
                primitives.append(value)
        for child in node.get('children',[]):visit(child,world,chain+[index])
    roots=j.get('scenes',[dict(nodes=list(range(len(j['nodes']))) )])[j.get('scene',0)]['nodes']
    for node in roots:visit(node,identity,[])
    return primitives

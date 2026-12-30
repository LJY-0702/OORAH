"""Visible boxes and projection metadata for the current proof-local renderer."""
import math
import io
from pathlib import Path
import struct
import zlib


class AnnotationError(Exception):
    def __init__(self, location, message):
        self.detail = dict(code="annotation_failed", location=str(location), message=message)
        super().__init__(message)


def mask_labels(path, encoding=None):
    path = Path(path)
    try:
        blob = path.read_bytes()
        if blob[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("Invalid PNG signature")
        offset, compressed, header, ended = 8, bytearray(), None, False
        while offset < len(blob):
            if offset+12 > len(blob): raise ValueError("Truncated PNG chunk")
            size = struct.unpack_from(">I",blob,offset)[0]
            if offset+size+12 > len(blob): raise ValueError("Truncated PNG data")
            kind, data = blob[offset+4:offset+8], blob[offset+8:offset+8+size]
            crc = struct.unpack_from(">I",blob,offset+8+size)[0]
            if zlib.crc32(kind+data)&0xffffffff != crc: raise ValueError("PNG CRC mismatch")
            if kind == b"IHDR":
                if header is not None or size != 13: raise ValueError("Invalid PNG header")
                header = struct.unpack(">IIBBBBB",data)
            elif kind == b"IDAT": compressed.extend(data)
            elif kind == b"IEND": ended=True
            offset += size+12
        if header is None or not ended: raise ValueError("Incomplete PNG")
        width,height,depth,color,compression,filter_method,interlace = header
        if not 16 <= width <= 2048 or not 16 <= height <= 2048 or depth != 8 or color not in (2,6) or compression or filter_method or interlace:
            raise ValueError("Expected bounded noninterlaced RGB/RGBA uint8 mask")
        channels = 3 if color == 2 else 4
        stride = width*channels
        expected = (stride+1)*height
        decoder = zlib.decompressobj()
        stream = decoder.decompress(compressed,expected+1)
        if len(stream) != expected or not decoder.eof or decoder.unused_data: raise ValueError("PNG decompressed size mismatch")
        if any(stream[y*(stride+1)]>4 for y in range(height)):raise ValueError('Invalid PNG filter')
        # Keep strict CRC/header/decompression checks above, then use Pillow's
        # native PNG unfiltering instead of millions of Python byte iterations.
        try:
            from PIL import Image
        except ImportError as error:
            raise ValueError('Pillow dependency missing; run tools/Setup-MaskDecoder.ps1') from error
        with Image.open(io.BytesIO(blob)) as image:
            if image.size!=(width,height) or image.mode!=('RGB' if channels==3 else 'RGBA'):
                raise ValueError('PNG decoder mode/dimensions mismatch')
            pixels=image.tobytes()
        import numpy as np
        values=np.frombuffer(pixels,dtype=np.uint8).reshape(-1,channels)
        if np.any(values[:,2]):raise ValueError('Mask B channel must be zero')
        if encoding and 'R+256*G' in encoding:
            labels=values[:,0].astype(np.uint16)+256*values[:,1].astype(np.uint16)
        else:
            if np.any(values[:,1]):raise ValueError('Legacy mask G channel must be zero')
            labels=values[:,0].astype(np.uint16)
        return width,height,labels
    except (OSError,ValueError,struct.error,zlib.error) as error:
        raise AnnotationError(path,str(error)) from error


def basis(rotation_deg):
    pitch,yaw,roll = map(math.radians,rotation_deg)
    cp,sp,cy,sy,cr,sr = math.cos(pitch),math.sin(pitch),math.cos(yaw),math.sin(yaw),math.cos(roll),math.sin(roll)
    # UE FRotationTranslationMatrix rows: local forward/right/up in world.
    return [[cp*cy,cp*sy,sp], [sr*sp*cy-cr*sy,sr*sp*sy+cr*cy,-sr*cp],
            [-(cr*sp*cy+sr*sy),cy*sr-cr*sp*sy,cr*cp]]


def camera_metadata(camera,width,height):
    forward,right,up = basis(camera["rotation_deg"])
    rotation = [right,[-v for v in up],forward]
    center=camera["position_m"]
    transform = [row+[-sum(a*b for a,b in zip(row,center))] for row in rotation]+[[0,0,0,1]]
    focal=width/(2*math.tan(math.radians(camera["horizontal_fov_deg"])/2))
    return dict(world_frame="proof_local_X_forward_Y_right_Z_up", world_units="m",
                camera_frame="CV_X_right_Y_down_Z_forward", matrix_convention="row-major, column vectors",
                pixel_convention="top-left image edges; pixel centers at x+0.5,y+0.5",
                K=[[focal,0,width/2],[0,focal,height/2],[0,0,1]],
                T_camera_from_world_m=transform,position_m=center,rotation_deg_pitch_yaw_roll=camera["rotation_deg"],
                horizontal_fov_deg=camera["horizontal_fov_deg"],width=width,height=height)


def frame_annotation(folder, sample, scene, rendered):
    path=Path(folder)/rendered["instance_mask"]
    import numpy as np
    width,height,labels=mask_labels(path,rendered.get('mask_encoding'))
    if (width,height)!=(scene["width"],scene["height"]): raise AnnotationError(path,"Mask dimensions mismatch")
    loaded={package["instance_id"]:package for package in rendered["packages"]}
    counts={label:0 for label in [0,*loaded]}
    boxes={label:None for label in loaded}
    undeclared=set(np.unique(labels).tolist())-set(counts)
    if undeclared:raise AnnotationError(path,f'Undeclared mask labels {sorted(undeclared)}')
    histogram=np.bincount(labels,minlength=max(counts)+1)
    for label in counts:
        counts[label]=int(histogram[label])
        if label and counts[label]:
            selected=(labels.reshape(height,width)==label)
            ys,xs=np.nonzero(selected)
            xmin,xmax,ymin,ymax=map(int,(xs.min(),xs.max(),ys.min(),ys.max()))
            boxes[label]=[xmin,ymin,xmax+1,ymax+1]
    if {str(k):v for k,v in counts.items()}!=rendered["visible_pixel_counts"]:
        raise AnnotationError(path,"Mask histogram differs from renderer manifest")
    camera=camera_metadata(scene["camera"],width,height)
    transform=camera["T_camera_from_world_m"]
    objects=[]
    for state in sample["objects"]:
        label=state["instance_id"]
        position=state["position_m"]
        camera_position=[sum(row[i]*position[i] for i in range(3))+row[3] for row in transform[:3]]
        axes=basis(state["rotation_deg"])
        world_rotation=[[axes[col][row] for col in range(3)] for row in range(3)]
        world_pose=[row+[position[index]] for index,row in enumerate(world_rotation)]+[[0,0,0,1]]
        camera_pose=[[sum(transform[i][k]*world_pose[k][j] for k in range(4)) for j in range(4)] for i in range(4)]
        objects.append(dict(instance_id=label,loaded=label in loaded,model_id=loaded.get(label,{}).get("package_id"),
                            object_frame="renderer_object_after_glTF_runtime_asset_conversion",
                            visible_pixel_count=counts.get(label,0),visible_bbox_xyxy=boxes.get(label),
                            T_world_from_object_m=world_pose,T_camera_from_object_m=camera_pose,
                            position_camera_m=camera_position))
    return dict(schema_version=1,frame_index=sample["frame_index"],timestamp_s=sample["timestamp_s"],
                camera=camera,objects=objects,mask_encoding=rendered["mask_encoding"],
                bbox_convention="[xmin,ymin,xmax,ymax), visible pixels only; null when invisible")

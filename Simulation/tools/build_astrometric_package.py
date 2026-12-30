"""Build separately licensed observer-aware sky package from locked NASA export."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import warnings
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from astropy.utils.exceptions import AstropyWarning
from adapter.astronomy import Astronomy,read_hipparcos
from assets.apparent_stars import write_star_package


def main():
    warnings.filterwarnings('ignore',message='Invalid keyword for column.*',category=AstropyWarning)
    cache=ROOT/'.setup-cache/environment-assets'
    lock=json.loads((ROOT/'docs/validation/astrometry.json').read_text())['source_sha256']
    for name,expected in lock.items():
        if hashlib.sha256((cache/name).read_bytes()).hexdigest()!=expected:raise ValueError(f'Source hash mismatch: {name}')
    rows=read_hipparcos(cache/'hipparcos.fits')
    apparent=Astronomy(cache/'de440s.bsp',rows,'2026-10-12T00:00:00').frame(0,[0,0,0],[0,0,0])
    folder=ROOT/'environment-packages/hipparcos-starfield'
    manifest=write_star_package(folder,apparent,rows,1e-4)
    # JSON has no NaN extension: absent formal values remain explicitly unknown.
    def finite(value):
        import math
        if isinstance(value,float) and not math.isfinite(value):return None
        if isinstance(value,dict):return {k:finite(v) for k,v in value.items()}
        if isinstance(value,list):return [finite(v) for v in value]
        return value
    (folder/'catalogue.json').write_text(json.dumps(finite(rows),indent=2,allow_nan=False)+'\n',encoding='utf-8',newline='\n')  # LF: the hash below must match a git checkout
    shutil.copyfile(cache/'de440s.bsp',folder/'de440s.bsp')
    manifest['astronomy']=dict(catalogue='catalogue.json',catalogue_sha256=hashlib.sha256((folder/'catalogue.json').read_bytes()).hexdigest(),
        kernel='de440s.bsp',kernel_sha256=lock['de440s.bsp'],source_sha256=lock,
        source_url='https://heasarc.gsfc.nasa.gov/xamin/query?table=hipparcos&format=FITS&fields=*&resultmax=200000',
        source_epoch='J1991.25 TT',star_count=len(rows),selection='V <= 6; finite RA/Dec/PM; positive parallax',
        limitations=['missing radial velocity assumed zero','multiples/accelerating stars flagged; no guarantee of absolute astrometric precision',
                    'negative/missing parallax entries omitted; sky coverage is incomplete',
                    'static model.glb is reference geometry only; dynamic mode regenerates camera-visible directions per frame'])
    (folder/'package.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8',newline='\n')
    (folder/'LICENSE.txt').write_text((folder/'LICENSE.txt').read_text()+'\nJPL / NASA NAIF DE440s ephemeris:\nhttps://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/de440s.bsp\nAstronomy algorithms: Astropy 8.0.1 / PyERFA 2.0.1.5 (BSD-3-Clause); jplephem 2.24 (MIT).\nSkyfield 1.54 (Brandon Rhodes, MIT) is used only for independent development comparison.\n',encoding='utf-8')
    print(json.dumps(manifest['astronomy']))


if __name__=='__main__':main()

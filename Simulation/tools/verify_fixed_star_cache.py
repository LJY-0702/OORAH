"""Real ephemeris regression: stars freeze, solar-system vectors keep moving."""
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.astronomy import Astronomy


def main():
    source=ROOT/'outputs/population-profile-1s/capture/environment/starfield'
    parameters=json.loads((source/'package.json').read_text())['astronomy']
    catalogue=json.loads((source/parameters['catalogue']).read_text())
    astronomy=Astronomy(source/parameters['kernel'],catalogue,'2026-10-12T00:00:00')
    first=astronomy.frame(0,[6900000,0,0],[0,7600,0],fixed_stars=True)
    later=astronomy.frame(30*86400,[0,6900000,0],[-7600,0,0],fixed_stars=True)
    assert first['stars'] is later['stars']
    assert first['star_reference_timestamp_utc']==later['star_reference_timestamp_utc']
    assert first['timestamp_utc']!=later['timestamp_utc']
    assert first['sun']['position_gcrf_m']!=later['sun']['position_gcrf_m']
    assert first['moon']['position_gcrf_m']!=later['moon']['position_gcrf_m']
    report=dict(evidence_kind='project-validated',scope='real Astronomy fixed-star cache across 30 days; not 30-day world run',
        star_count=len(first['stars']),identical_star_array=True,sun_moves=True,moon_moves=True)
    (ROOT/'docs/validation/fixed-star-cache.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))


if __name__=='__main__':main()

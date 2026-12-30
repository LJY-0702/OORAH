"""M20 bounded fault acceptance; generated fixtures stay outside source assets."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import zipfile
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.alpha_suite import suite
from adapter.physical_replay import generate
from contracts.validate import read,validate
from replay import sequence as replay_module


def main():
    folder=ROOT/'outputs/alpha-fault-inputs';folder.mkdir(exist_ok=False)
    base=read(ROOT/'scenarios/occlusion-reappearance-alpha.json')
    base.update(scenario_id='alpha-fault-small',duration_s=1/30)
    base.pop('environment')
    base['observers'][0]['camera'].update(width=64,height=64)
    base['dynamics']['approximations'].append('Fault fixture only; no celestial environment; not alpha training data')
    for reference in base['model_packages']:
        reference['manifest']=os.path.relpath((ROOT/'scenarios'/reference['manifest']).resolve(),folder).replace('\\','/')
    valid=folder/'valid.json';valid.write_text(json.dumps(base)+'\n',encoding='utf-8')
    bad=copy.deepcopy(base);bad['model_packages'][0]['manifest']='missing-required-model/model.json'
    missing=folder/'missing-model.json';missing.write_text(json.dumps(bad)+'\n',encoding='utf-8')
    malformed=folder/'malformed.json';malformed.write_text('{ invalid JSON',encoding='utf-8')
    runtime=ROOT/'dist/runtime-proof/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
    lock=read(ROOT/'dependencies/ffmpeg.lock.json')
    ffmpeg=ROOT/'.setup-cache/ffmpeg'/Path(lock['name']).stem/'bin/ffmpeg.exe'
    results={}
    actual=suite([missing,malformed,valid],runtime,ffmpeg,ROOT/'outputs/alpha-fault-suite',120)
    statuses=[r['status'] for r in actual['cases']]
    assert statuses==['failed','failed','completed'] and actual['status']=='failed'
    for item in actual['cases']:
        manifest=read(ROOT/'outputs/alpha-fault-suite'/item['output']/'manifest.json')
        validate(manifest,item['output'])
        assert manifest['validation_passed']==(item['status']=='completed')
    results['independent_cases']=dict(statuses=statuses,suite_status=actual['status'],later_valid_case_completed=True)

    def must_fail(name,encoder=ffmpeg):
        output=ROOT/'outputs'/('alpha-fault-'+name)
        try:generate(valid,None,runtime,encoder,output,120)
        except Exception as error:
            manifest=read(output/'manifest.json');validate(manifest,name)
            assert manifest['status']=='failed' and manifest['validation_passed'] is False and manifest['errors']
            results[name]=dict(status=manifest['status'],error=manifest['errors'][0],rendered_frames=manifest['actual_frames_by_observer'])
        else:raise AssertionError(name+' incorrectly completed')
    must_fail('missing-encoder',ROOT/'outputs/no-such-encoder.exe')
    must_fail('encoding-failure',ROOT/'.setup-cache/python313-embed/python.exe')

    # Deliberately simulate a renderer returning exit 0 without its promised
    # output. This exercises the real replay read/manifest failure path.
    original_run=replay_module.subprocess.run
    def empty_renderer(arguments,**kwargs):
        if Path(arguments[0]).resolve()==runtime:
            return replay_module.subprocess.CompletedProcess(arguments,0,b'',b'')
        return original_run(arguments,**kwargs)
    try:
        replay_module.subprocess.run=empty_renderer
        must_fail('missing-frame')
    finally:replay_module.subprocess.run=original_run

    blocked=ROOT/'outputs/alpha-fault-existing-output';blocked.write_text('DO NOT OVERWRITE',encoding='utf-8')
    try:generate(valid,None,runtime,ffmpeg,blocked,120)
    except Exception as error:
        assert blocked.read_text()=='DO NOT OVERWRITE'
        results['output_unavailable']=dict(failed=True,existing_output_unchanged=True,cause=str(error),
            persistence='output is a file; error is available to caller/suite, no writable run manifest can exist there')
    else:raise AssertionError('Unusable output incorrectly completed')
    report=dict(evidence_label='project-validated',passed=True,scope='M20 failure contract; tiny diagnostic fixtures, no policy changes',cases=results,
        injection='missing-frame case intercepts only renderer subprocess and emits no files; other failures use actual code paths')
    (ROOT/'docs/validation/alpha-failures.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(passed=True,checks=list(results))))


if __name__=='__main__':main()

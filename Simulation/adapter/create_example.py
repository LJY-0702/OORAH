"""Original short physical rendering fixture; no downloaded models."""
import copy
import json
from pathlib import Path

root=Path(__file__).resolve().parents[1]
scenario=json.loads((root/'contracts/examples/physical-sequence.json').read_text(encoding='utf-8'))
scenario.update(scenario_id='physical-render-demo',duration_s=2)
observer=copy.deepcopy(scenario['observers'][0])
observer['initial_state']['position_m']=[6999980,0,0]
observer['initial_state']['velocity_m_s']=[0,scenario['objects'][0]['initial_state']['velocity_m_s'][1]-.5,0]
observer['camera'].update(width=512,height=512)
observer['camera']['body_from_camera']['translation_m']=[.2,.1,.05]
observer['camera']['pointing']=dict(mode='ideal_target_lock',target_instance_id=1001)
scenario['observers']=[observer]
# Scene is stored in scenarios/, one directory shallower than contracts/examples/.
scenario['model_packages'][0]['manifest']='../model-packages/contract-cube/model.json'
(root/'scenarios/physical-render-demo.json').write_text(json.dumps(scenario,indent=2)+'\n',encoding='utf-8')

"""Create the original three-observer physics fixture from the M06 contract example."""
import copy
import json
import math
from pathlib import Path

examples = Path(__file__).resolve().parents[1]/'contracts/examples'
scenario = json.loads((examples/'scenario.json').read_text(encoding='utf-8-sig'))
scenario.update(scenario_id='physics-three-observers', duration_s=10)
scenario['dynamics']['approximations'] = [
    'Earth point-mass only; no J2, drag or third bodies',
    'GCRF treated as fixed geocentric inertial axes; no EOP correction',
    'No external or gravity-gradient torque',
    'observer_attitude_constant_body_rate']
scenario['objects'][0]['initial_state']['angular_velocity_body_rad_s'] = [0.3, 0.4, 0.5]
scenario['objects'][0]['initial_state']['velocity_m_s'] = [0, math.sqrt(scenario['dynamics']['gravity_mu_m3_s2']/7000000), 0]
observer = scenario['observers'][0]
scenario['observers'] = []
for index in range(3):
    item = copy.deepcopy(observer)
    item['observer_id'] = f'observer-{index+1}'
    item['initial_state']['position_m'] = [6999900, index*100, 0]
    item['initial_state']['angular_velocity_body_rad_s'] = [0, 0, 0.02*index]
    scenario['observers'].append(item)
(examples/'physical-sequence.json').write_text(json.dumps(scenario, indent=2)+'\n', encoding='utf-8')

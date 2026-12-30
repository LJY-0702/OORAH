"""Export the normative, offline Draft-7 JSON Schemas for physical contracts."""
import copy
import json
from pathlib import Path


def obj(properties, required=None):
    return dict(type="object",properties=properties,required=list(properties) if required is None else required,additionalProperties=False)


def arr(item,count=None,minimum=1,maximum=255):
    return dict(type="array",items=item,minItems=count if count is not None else minimum,maxItems=count if count is not None else maximum)


number=dict(type="number")
positive=dict(type="number",exclusiveMinimum=0)
identifier=dict(type="string",minLength=1,maxLength=128,pattern="^[A-Za-z0-9][A-Za-z0-9_.-]*$")
instance=dict(type="integer",minimum=1,maximum=2147483647)
text=dict(type="string",minLength=1)
sha=dict(type="string",pattern="^[a-f0-9]{64}$")
vec3=arr(number,3)
quat=arr(number,4)
mat3=arr(vec3,3)
mat4=arr(arr(number,4),4)
utc=dict(type="string",format="date-time",pattern="Z$")
pose=obj(dict(translation_m=vec3,quaternion_xyzw=quat))
state=obj(dict(position_m=vec3,velocity_m_s=vec3,quaternion_body_to_world_xyzw=quat,angular_velocity_body_rad_s=vec3))
provenance=obj(dict(kind=dict(enum=["measured","derived","estimated","synthetic_assumption"]),source=text))


def schema(kind,properties):
    result=obj(dict(contract=dict(const=f"bastion.{kind}"),schema_version=dict(type="integer",const=1),**properties))
    result.update({"$schema":"http://json-schema.org/draft-07/schema#","$id":f"https://bastion.invalid/contracts/{kind}-1.schema.json"})
    return result


model=schema("model",dict(model_id=identifier,display_name=text,
    body_origin=dict(const="center_of_mass"),render_scope=dict(const="opaque_static_pbr"),
    asset=obj(dict(file=text,sha256=sha,mesh_index=dict(type="integer",minimum=0))),
    body_from_asset=pose,dimensions_m=arr(positive,3),mass_kg=positive,inertia_kg_m2=mat3,
    physical_provenance=obj(dict(dimensions=provenance,mass=provenance,inertia=provenance)),
    license=obj(dict(spdx=text,source=text,notice_file=text,redistribution_allowed=dict(const=True),dataset_use_allowed=dict(const=True)))))
pointing=obj(dict(mode=dict(enum=["inertial_fixed","ideal_target_lock","body_fixed"]),target_instance_id=instance),["mode"])
pointing["allOf"]=[{"if":{"properties":{"mode":{"const":"ideal_target_lock"}}},"then":{"required":["target_instance_id"]}}]
camera=obj(dict(projection=dict(const="pinhole"),width=dict(type="integer",minimum=16,maximum=2048),
    height=dict(type="integer",minimum=16,maximum=2048),horizontal_fov_deg=dict(type="number",exclusiveMinimum=1,exclusiveMaximum=170),
    exposure_ev100=number,body_from_camera=pose,pointing=pointing))
scenario=schema("scenario",dict(scenario_id=identifier,epoch_utc=utc,seed=dict(type="integer",minimum=0,maximum=4294967295),
    duration_s=positive,fps=dict(type="integer",minimum=1,maximum=120),world_frame=dict(const="GCRF"),
    model_packages=arr(obj(dict(model_id=identifier,manifest=text))),
    objects=arr(obj(dict(instance_id=instance,model_id=identifier,required=dict(type="boolean"),initial_state=state)),maximum=30000),
    observers=arr(obj(dict(observer_id=identifier,initial_state=state,camera=camera)),minimum=1,maximum=50),
    dynamics=obj(dict(mode=dict(enum=["two_body_torque_free","kinematic_calibration"]),integrator=dict(enum=["RK4","GMAT_PrinceDormand78","given_samples"]),
                      gravity_mu_m3_s2=positive,physics_steps_per_frame=dict(type="integer",const=4),approximations=arr(text,minimum=0,maximum=20)))))
world_object=obj(dict(instance_id=instance,exists=dict(type="boolean"),state={"anyOf":[state,{"type":"null"}]}))
scenario['properties']['observers']['items']['properties']['body_model_id']=identifier
scenario['properties']['environment']=obj(dict(earth_manifest=text,starfield_manifest=text,sun_direction_gcrf=vec3,
    earth_orientation=dict(const='ERA_UTC_as_UT1_CIRS_as_GCRF'),
    starfield_reference=dict(enum=['ICRS_J2000_static_no_proper_motion','Hipparcos_J1991.25_observer_GCRS']),
    moon_manifest=text,
    illumination=obj(dict(exposure_bias_ev=dict(type='number',minimum=-20,maximum=20),
        sun_intensity=dict(type='number',minimum=0,maximum=200000),atmosphere_enabled=dict(type='boolean'),
        film_toe=dict(type='number',minimum=0,maximum=1),earthshine_enabled=dict(type='boolean'),
        target_shadow_mode=dict(type='string',enum=['none','shadowmap_sun','raytraced_sun'])),
        required=['exposure_bias_ev','sun_intensity','atmosphere_enabled']),
    star_display=obj(dict(gain=dict(type='number',minimum=0),radius_px=positive,
        normalization=dict(enum=['schematic','relative_solar_v']),solar_reference_intensity=positive),required=['gain','radius_px'])),
    required=['earth_manifest','starfield_manifest','sun_direction_gcrf','earth_orientation','starfield_reference'])
world_object["allOf"]=[{"if":{"properties":{"exists":{"const":True}}},"then":{"properties":{"state":state}},"else":{"properties":{"state":{"type":"null"}}}}]
worldstate=schema("worldstate",dict(scenario_id=identifier,epoch_utc=utc,frame_index=dict(type="integer",minimum=0),timestamp_s=dict(type="number",minimum=0),
    fps=dict(type="integer",minimum=1,maximum=120),world_frame=dict(const="GCRF"),
    dynamics=copy.deepcopy(scenario["properties"]["dynamics"]),
    producer=obj(dict(name=text,version=text,evidence_kind=dict(enum=["contract_fixture","simulated","measured"]))),
    objects=arr(world_object,maximum=30000),observers=arr(obj(dict(observer_id=identifier,state=state)),minimum=1,maximum=50)))
camera_record=obj(dict(width=camera["properties"]["width"],height=camera["properties"]["height"],K=mat3,T_camera_from_world_m=mat4,
    coordinate_frame=dict(const="CV_X_right_Y_down_Z_forward"),pixel_convention=dict(const="top_left_edges_pixel_centers_half")))
target=obj(dict(instance_id=instance,exists=dict(type="boolean"),world_state={"anyOf":[state,{"type":"null"}]},
    range_m={"anyOf":[dict(type="number",exclusiveMinimum=0),{"type":"null"}]},
    relative_position_world_m={"anyOf":[vec3,{"type":"null"}]},relative_velocity_world_m_s={"anyOf":[vec3,{"type":"null"}]},
    range_rate_m_s={"anyOf":[number,{"type":"null"}]},
    visible_pixel_count=dict(type="integer",minimum=0),visible_bbox_xyxy={"anyOf":[arr(dict(type="integer",minimum=0),4),{"type":"null"}]},
    visibility_reason=dict(enum=["visible","occluded","out_of_view","unloaded","not_present","unknown"]),
    mask_value=dict(type="integer",minimum=1,maximum=65535)))
target['properties']['visibility_reason_basis']=dict(enum=['pixel_mask','frustum_bounds','frustum_and_mask_inference','undetermined'])
observation=schema("observation",dict(scenario_id=identifier,epoch_utc=utc,frame_index=dict(type="integer",minimum=0),timestamp_s=dict(type="number",minimum=0),
    fps=dict(type="integer",minimum=1,maximum=120),observer_id=identifier,
    inputs=obj(dict(rgb_file=text,observer_navigation_state=state,navigation_source=dict(enum=["truth","simulated_measurement","measured"]),camera=camera_record)),
    truth=obj(dict(world_frame=dict(const="GCRF"),targets=arr(target,maximum=30000),mask_file=text,
                  relative_reference=dict(const="observer_body_origin_center_of_mass"),
                  observer_world_state=state,camera=camera_record,
                  orbit_representation=dict(const="state_vector_at_epoch_with_gravity_model"),gravity_mu_m3_s2=positive)),
    producer=copy.deepcopy(worldstate["properties"]["producer"])))
error=obj(dict(code=text,location=text,cause=text,fix=text))
run=schema("run",dict(run_id=identifier,scenario_id=identifier,status=dict(enum=["validating","simulating","rendering","exporting","completed","failed"]),
    input_scenario_sha256={"anyOf":[sha,{"type":"null"}]},seed={"anyOf":[scenario["properties"]["seed"],{"type":"null"}]},expected_frame_count=dict(type="integer",minimum=0),
    actual_frames_by_observer=dict(type="object",additionalProperties=dict(type="integer",minimum=0)),
    required_model_ids=arr(identifier,minimum=0),loaded_model_ids=arr(identifier,minimum=0),
    validation_passed=dict(type="boolean"),artifacts=arr(obj(dict(path=text,sha256=sha,kind=dict(enum=["rgb","mask","worldstate","annotations","mp4","log"]),
         observer_id={"anyOf":[identifier,{"type":"null"}]},frame_index={"anyOf":[dict(type="integer",minimum=0),{"type":"null"}]})),minimum=0,maximum=1000000),errors=arr(error,minimum=0,maximum=1000000)))
run['allOf']=[{"if":{"properties":{"status":{"enum":["validating","simulating","rendering","exporting","completed"]}}},
    "then":{"properties":{"input_scenario_sha256":sha,"seed":scenario['properties']['seed'],"expected_frame_count":{"type":"integer","minimum":1}}}}]
celestial_snapshot=schema('celestial_snapshot',dict(snapshot_id=text,epoch_utc=utc,
    frame_index=dict(type='integer',minimum=0),fps=dict(type='integer',minimum=1,maximum=120),elapsed_s=dict(type='number',minimum=0),
    timestamp_utc=utc,time_scale=dict(const='TDB'),jd_tdb=arr(number,2),frame=dict(const='ICRS_aligned_SSB'),units=dict(const='SI'),time_assumptions=arr(text,minimum=1),
    bodies=arr(obj(dict(body_id=dict(enum=['sun','mercury','venus','earth','moon','mars','jupiter','saturn','uranus','neptune']),
        represented_naif_id=dict(type='integer'),ephemeris_target_id=dict(type='integer'),center_id=dict(const=0),
        center_kind=dict(enum=['body_center','system_barycenter_proxy']),position_m=vec3,velocity_m_s=vec3,
        orientation=obj(dict(status=dict(const='unavailable'),source=text)))),10),
    producer=obj(dict(name=dict(const='bastion-de440s'),version=dict(const='1.0.0'),kernel_sha256=sha)),coverage_jd_tdb=arr(number,2)))
SCHEMAS=dict(model=model,scenario=scenario,worldstate=worldstate,observation=observation,run=run,celestial_snapshot=celestial_snapshot)

if __name__=="__main__":
    destination=Path(__file__).parent/"schemas"
    destination.mkdir(exist_ok=True)
    for kind,value in SCHEMAS.items():
        (destination/f"{kind}-1.schema.json").write_text(json.dumps(value,indent=2)+"\n",encoding="utf-8")
    print(f"Exported {len(SCHEMAS)} Draft-7 contracts.")

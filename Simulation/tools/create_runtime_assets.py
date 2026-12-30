"""Create the empty proof map and cooked label material using UE's Python commandlet."""
import unreal

assets = unreal.get_editor_subsystem(unreal.EditorAssetSubsystem)
tools = unreal.AssetToolsHelpers.get_asset_tools()
path = "/Game/Runtime/M_InstanceLabel"
material = assets.load_asset(path) if assets.does_asset_exist(path) else None
if material is None:
    material = tools.create_asset("M_InstanceLabel", "/Game/Runtime", unreal.Material, unreal.MaterialFactoryNew())
    material.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    material.set_editor_property("two_sided", False)
    parameter = unreal.MaterialEditingLibrary.create_material_expression(material, unreal.MaterialExpressionVectorParameter, -300, 0)
    parameter.set_editor_property("parameter_name", "InstanceColor")
    parameter.set_editor_property("default_value", unreal.LinearColor(1, 0, 0, 1))
    unreal.MaterialEditingLibrary.connect_material_property(parameter, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    unreal.MaterialEditingLibrary.recompile_material(material)
    if not assets.save_loaded_asset(material):
        raise RuntimeError("Could not save label material")
map_path = "/Game/Runtime/BastionRuntime"
if not assets.does_asset_exist(map_path):
    levels = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
    if not levels.new_level(map_path):
        raise RuntimeError("Could not create empty runtime map")
    if not levels.save_current_level():
        raise RuntimeError("Could not save runtime map")
unreal.log("BASTION_RUNTIME_ASSETS: passed")

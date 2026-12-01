"""Blender entry point. Each stage reads the previous on-disk checkpoint."""
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy
import numpy as np
from config import PROFILES, write_json


def cloth_sheen(meshes):
    """The Blender exporter writes tint verbatim while discarding nonzero sheen weights."""
    cloth = [o for o in meshes if o.name in ("Hero_Outer_Jacket","Hero_Pleated_Skirt","Hero_Cloth_Trousers")]
    atlas = None
    for obj in cloth:
        shader = next(n for n in obj.data.materials[0].node_tree.nodes if n.type=="BSDF_PRINCIPLED")
        if atlas is None:
            image = shader.inputs["Base Color"].links[0].from_node.image
            w,h = image.size
            atlas = np.empty((h,w,4),np.float32)
            image.pixels.foreach_get(atlas.ravel())
        layer = obj.data.uv_layers.active
        uv = np.empty((len(layer.data),2),np.float32)
        layer.data.foreach_get("uv",uv.ravel())
        pixels = ((uv[::13]%1.0)*[w,h]).astype(int)
        fabric = np.median(atlas[pixels[:,1],pixels[:,0],:3],axis=0)
        weight = shader.inputs["Sheen Weight"].default_value
        tint = (.12+.88*fabric.clip(0,1))*weight
        shader.inputs["Sheen Tint"].default_value = (*tint,1)
        shader.inputs["Sheen Roughness"].default_value = .70


def run(profile, stage):
    work = profile.work
    work.mkdir(parents=True, exist_ok=True)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.context.preferences.filepaths.temporary_directory = str(work)
    if stage == "prepare":
        from prepare_surface import prepare
        bpy.ops.wm.read_factory_settings(use_empty=True)
        prepare(profile)
        return
    if stage == "geometry":
        from geometry import build_geometry
        meshes, stats = build_geometry(profile)
        write_json(work / "geometry.json", stats)
        return
    checkpoint = "geometry" if stage == "rig" else "rig"
    bpy.ops.wm.open_mainfile(filepath=str(work / (checkpoint + ".blend")))
    meshes = [o for o in bpy.context.scene.objects if o.type == 'MESH' and o.name.startswith('Hero_')]
    if stage == "rig":
        from rig import build_rig
        arm, stats = build_rig(meshes, profile)
        write_json(work / "rig.json", stats)
        bpy.ops.wm.save_as_mainfile(filepath=str(work / "rig.blend"), compress=False)
        return
    from motion import build_motion
    arm, = [o for o in bpy.context.scene.objects if o.type == 'ARMATURE']
    stats = build_motion(arm, meshes, profile)
    write_json(work / "motion.json", stats)
    cloth_sheen(meshes)
    bpy.ops.object.select_all(action='DESELECT')
    for obj in [arm, *meshes]:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = arm
    asset = work / profile.desktop.name
    result = bpy.ops.export_scene.gltf(
        filepath=str(asset), export_format='GLB', use_selection=True, export_yup=True,
        export_apply=False, export_texcoords=True, export_normals=True, export_tangents=True,
        export_image_format='AUTO', export_materials='EXPORT', export_skins=True,
        export_all_influences=False, export_influence_nb=4, export_animations=True,
        export_animation_mode='NLA_TRACKS', export_anim_slide_to_zero=True,
        export_rest_position_armature=True, export_frame_range=False, export_force_sampling=True,
        export_optimize_animation_size=False, export_frame_step=1, export_cameras=False,
        export_lights=False, export_morph=False)
    if result != {'FINISHED'}:
        raise RuntimeError(f"Export failed for {asset}: {result}")


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("character", choices=PROFILES)
    args.add_argument("stage", choices=("prepare", "geometry", "rig", "export"))
    options = args.parse_args(sys.argv[sys.argv.index("--") + 1:])
    run(PROFILES[options.character], options.stage)

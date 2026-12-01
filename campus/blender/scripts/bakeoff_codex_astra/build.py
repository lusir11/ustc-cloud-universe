"""Blender 5.2 raw-to-GLB entry point. Reuse stages via -- --geometry-cache or --rig-cache."""
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
OUT = ROOT / "references/bakeoff_char01/codex_astra"
WORK = OUT / "work"
GLB = OUT / "hero_female_b_codex_astra.glb"
sys.path.insert(0, str(HERE))

import bpy

def read_stats(name):
    return json.loads((WORK / (name + ".json")).read_text(encoding="utf-8-sig"))

def write_stats(name, data):
    (WORK / (name + ".json")).write_text(json.dumps(data, indent=2), encoding="utf-8")

def scene_meshes():
    return [o for o in bpy.context.scene.objects if o.type == 'MESH' and o.name.startswith('Hero_')]

def main():
    WORK.mkdir(parents=True, exist_ok=True)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.context.preferences.filepaths.temporary_directory = str(WORK)
    if '--rig-cache' in sys.argv:
        bpy.ops.wm.open_mainfile(filepath=str(WORK / 'rig.blend'))
        meshes = scene_meshes()
        arm, = [o for o in bpy.context.scene.objects if o.type == 'ARMATURE']
        geometry_stats, rig_stats = read_stats('geometry'), read_stats('rig')
    else:
        if '--geometry-cache' in sys.argv:
            bpy.ops.wm.open_mainfile(filepath=str(WORK / 'geometry.blend'))
            meshes, geometry_stats = scene_meshes(), read_stats('geometry')
        else:
            bpy.ops.wm.read_factory_settings(use_empty=True)
            import geometry
            from prepare_surface import prepare
            prepare()
            meshes, geometry_stats = geometry.build_geometry()
            write_stats('geometry', geometry_stats)
        import rig
        arm, rig_stats = rig.build_rig(meshes)
        write_stats('rig', rig_stats)
        bpy.ops.wm.save_as_mainfile(filepath=str(WORK / 'rig.blend'), compress=False)
    if '--rig-only' in sys.argv:
        return
    import motion
    animation_stats = motion.build_motion(arm, meshes)
    write_stats('motion', animation_stats)
    bpy.ops.object.select_all(action='DESELECT')
    for o in [arm, *meshes]:
        o.select_set(True)
    bpy.context.view_layer.objects.active = arm
    result = bpy.ops.export_scene.gltf(
        filepath=str(GLB), export_format='GLB', use_selection=True, export_yup=True,
        export_apply=False, export_texcoords=True, export_normals=True, export_tangents=True,
        export_image_format='AUTO', export_materials='EXPORT', export_skins=True,
        export_all_influences=False, export_influence_nb=4, export_animations=True,
        export_animation_mode='NLA_TRACKS', export_anim_slide_to_zero=True,
        export_rest_position_armature=True, export_frame_range=False, export_force_sampling=True,
        export_optimize_animation_size=False, export_frame_step=1, export_cameras=False,
        export_lights=False, export_morph=False)
    if result != {'FINISHED'} or not GLB.is_file():
        raise RuntimeError(f'GLB export failed: {result}')
    report = dict(asset=GLB.name, bytes=GLB.stat().st_size, blender=bpy.app.version_string,
                  target="Godot 4.7.1 Forward+", geometry=geometry_stats, rig=rig_stats,
                  motion=animation_stats)
    (OUT / 'build_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(f'Built {GLB} ({GLB.stat().st_size:,} bytes)', flush=True)

if __name__ == '__main__':
    main()

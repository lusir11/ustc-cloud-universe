"""Render camera views of a cold-imported desktop GLB. run.py assembles the sheets."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy
from mathutils import Vector
from config import PROFILES


def aim(obj, point):
    obj.rotation_euler = (Vector(point)-obj.location).to_track_quat("-Z", "Y").to_euler()


def lights(scene):
    scene.world = bpy.data.worlds.new("Studio")
    scene.world.use_nodes = True
    background = scene.world.node_tree.nodes.get("Background")
    background.inputs[0].default_value = (.43, .48, .56, 1)
    background.inputs[1].default_value = .65
    for name, xyz, power, size, tint in (
        ("Key", (-2, 3, 3.6), 330, 2.5, (1, .94, .89)),
        ("Fill", (2.4, 2, 2), 155, 2.5, (.87, .93, 1)),
        ("Rim", (.35, -2.4, 3.2), 340, 2, (.86, .92, 1)),
    ):
        bpy.ops.object.light_add(type="AREA", location=xyz)
        obj = bpy.context.object
        obj.name = name
        obj.data.energy, obj.data.size, obj.data.color = power, size, tint
        aim(obj, (0, 0, 1))
    bpy.ops.mesh.primitive_plane_add(size=100, location=(0, 0, -.001))
    floor = bpy.data.materials.new("Floor")
    floor.diffuse_color = (.19, .22, .27, 1)
    bpy.context.object.data.materials.append(floor)
    return bpy.context.object


def run(profile):
    folder = profile.work / "tiles"
    folder.mkdir(exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = 48
    bpy.ops.import_scene.gltf(filepath=str(profile.work / profile.desktop.name))
    arm, = (o for o in scene.objects if o.type == "ARMATURE")
    actions = {tr.name: tr.strips[0].action for tr in arm.animation_data.nla_tracks}
    for track in arm.animation_data.nla_tracks:
        track.mute = True
    scene.render.engine = "BLENDER_EEVEE"
    scene.eevee.taa_render_samples = 32
    scene.render.resolution_x, scene.render.resolution_y = 520, 640
    scene.render.resolution_percentage = 100
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.file_format = "PNG"
    floor = lights(scene)
    bpy.ops.object.camera_add()
    cam = bpy.context.object
    cam.data.type = "ORTHO"
    scene.camera = cam
    front, three_q, profile_v, back = (0, 3, .15), (-2, 3, .18), (-3, .18, .12), (1.6, -3, .24)
    panels = [
        [("Idle", .25, front, "face"), ("Idle", .25, front, "full"),
         ("Idle", .50, three_q, "full"), ("Idle", .75, profile_v, "full")],
        *[[(clip, fraction, view, "full") for fraction, view in
           zip((0, .25, .50, .75), (three_q, profile_v, back, profile_v))] for clip in ("Walk", "Run")],
        [("Jump", .48, three_q, "full"), ("Fall", .38, back, "full"),
         ("Run", .21, (-2.7, 2.4, .2), "hand"), ("Jump", .48, (-.3, 1.0, -.72), "underside")],
    ]
    for i, sheet in enumerate(panels):
        for j, (clip, phase, view, crop) in enumerate(sheet):
            action = actions[clip]
            arm.animation_data.action = action
            arm.animation_data.action_slot = action.slots[0]
            f0, f1 = action.frame_range
            scene.frame_set(round(f0+(f1-f0)*phase))
            def joint(name):
                return arm.matrix_world @ arm.pose.bones[name].head
            height = profile.height
            target = Vector((0, 0, height*.5))
            size = height*1.17
            if crop == "face":
                head = arm.pose.bones["Head"]
                target = joint("Head") + Vector((0, 0, height*.922-head.bone.head_local.z))
                size = height*.265
            elif crop == "hand":
                target = (joint("LeftHand")+joint("LeftMiddleDistal"))*.5
                size = height*.205
            elif crop == "underside":
                target = joint("Hips") - Vector((0, 0, height*.065))
                size = height*.49
            elif clip in ("Jump", "Fall"):
                target.z = max(target.z, joint("Head").z*.55)
                size = height*1.22
            cam.location = target + Vector(view)
            aim(cam, target)
            cam.data.ortho_scale = size
            floor.hide_render = crop in ("underside", "face", "hand")
            scene.render.filepath = str(folder / f"{i}_{j}.png")
            bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    run(PROFILES[sys.argv[sys.argv.index("--")+1]])

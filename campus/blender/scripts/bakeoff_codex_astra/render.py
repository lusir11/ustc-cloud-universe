"""Lightweight EEVEE inspection of the *exported* GLB, including contact and joint crops."""
import argparse
import json
import math
from pathlib import Path
import sys
import bpy
from mathutils import Vector

OUT = Path(__file__).resolve().parents[3] / 'references/bakeoff_char01/codex_astra'

def point(obj, target):
    obj.rotation_euler = (Vector(target)-obj.location).to_track_quat('-Z','Y').to_euler()

def area(name, xyz, target, power, size, tint):
    data=bpy.data.lights.new(name,'AREA')
    data.energy, data.shape, data.size, data.color = power,'DISK',size,tint
    obj=bpy.data.objects.new(name,data)
    bpy.context.collection.objects.link(obj)
    obj.location=xyz
    point(obj,target)

def prepare(asset):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    s=bpy.context.scene
    s.render.fps=48
    bpy.ops.import_scene.gltf(filepath=str(asset),import_pack_images=True)
    arm,=[o for o in s.objects if o.type=='ARMATURE']
    ad=arm.animation_data
    actions={tr.name:tr.strips[0].action for tr in ad.nla_tracks if tr.strips}
    for tr in ad.nla_tracks: tr.mute=True
    if not actions: actions={a.name:a for a in bpy.data.actions}
    print('Imported actions', {n:a.name for n,a in actions.items()}, flush=True)
    s.render.engine='BLENDER_EEVEE'
    s.eevee.taa_render_samples=8
    s.world=bpy.data.worlds.new('Studio world')
    s.world.use_nodes=True
    s.world.node_tree.nodes.get('Background').inputs[0].default_value=(.47,.51,.58,1)
    s.world.node_tree.nodes.get('Background').inputs[1].default_value=.7
    bpy.ops.mesh.primitive_plane_add(size=200,location=(0,0,-.003))
    mat=bpy.data.materials.new('Studio floor')
    mat.diffuse_color=(.235,.275,.32,1)
    bpy.context.object.data.materials.append(mat)
    area('Softbox',(-2.3,3.2,4.2),(0,0,1),370,3.0,(1,.92,.86))
    area('Fill',(2.0,2.2,2.2),(0,0,1),145,2.6,(.82,.9,1))
    area('Rim',(.3,-2,3),(0,0,1.1),370,2.0,(.86,.91,1))
    bpy.ops.object.camera_add()
    cam=bpy.context.object
    cam.data.type='ORTHO'
    s.camera=cam
    s.render.resolution_percentage=100
    s.render.image_settings.file_format='PNG'
    s.render.image_settings.color_mode='RGB'
    return arm,actions,s,cam

# Fraction of each imported take, viewpoint offset, orthographic height.
VIEWS=[
    ('Idle','front',0.,(0,4,.12),2.02),
    ('Idle','profile',.45,(4,.15,.08),2.02),
    ('Idle','back',.78,(-1.8,-3.4,.24),2.02),
    ('Walk','contact',0.,(-1.5,3.8,.18),2.04),
    ('Walk','passing',.27,(3.8,1.3,.12),2.04),
    ('Walk','opposite',.52,(.7,-4,.19),2.04),
    ('Run','contact',.06,(-1.3,3.8,.18),2.1),
    ('Run','flight',.28,(3.95,.8,.14),2.1),
    ('Run','opposite',.56,(-1.1,-3.9,.2),2.1),
    ('Jump','loading',.14,(-1,3.8,.18),2.16),
    ('Jump','takeoff',.50,(3.7,1.2,.18),2.16),
    ('Jump','recovery',.82,(-1,-3.8,.17),2.16),
    ('Fall','suspended',.46,(-1.4,3.8,.18),2.12),
    ('Idle','face',.25,(.24,4,.06),.53),
    ('Idle','shoulders',.47,(-.8,4,.16),.70),
    ('Walk','hand',.34,(-2.9,2.6,.12),.32),
    ('Run','hand',.18,(2.85,2.9,.17),.32),
    ('Walk','hips',.42,(-1.2,3.8,-.12),.83),
    ('Run','knees',.28,(3.7,.70,.10),.94),
    ('Jump','underhem',.45,(-.9,3.1,-1.55),.82),
]

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--asset',type=Path,default=OUT/'hero_female_b_codex_astra.glb')
    ap.add_argument('--out',type=Path,default=OUT/'self_verify')
    ap.add_argument('--preview',action='store_true')
    args=ap.parse_args(sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else [])
    args.asset=args.asset.resolve()
    args.out=args.out.resolve()
    if not args.out.is_relative_to(OUT):
        raise ValueError(f'Render output outside contender directory: {args.out}')
    args.out.mkdir(parents=True,exist_ok=True)
    arm,actions,s,cam=prepare(args.asset)
    def joint(b): return arm.matrix_world @ arm.pose.bones[b].head
    def center(*bones): return sum((joint(b) for b in bones),Vector())/len(bones)
    manifest=[]
    views=VIEWS[:1] if args.preview else VIEWS
    for name,view,phase,offset,scale in views:
        action=actions.get(name) or next(a for a in actions.values() if a.name.endswith(name))
        arm.animation_data.action=action
        if action.slots: arm.animation_data.action_slot=action.slots[0]
        start,end=action.frame_range
        frame=round(start+(end-start)*phase)
        s.frame_set(frame)
        target=Vector((0,0,.85))
        if view=='face': target=joint('Head')+Vector((0,.015,.09))
        elif view=='shoulders': target=center('LeftUpperArm','RightUpperArm')+Vector((0,0,-.055))
        elif view=='hand':
            side='Left' if offset[0]<0 else 'Right'
            target=center(side+'Hand',side+'MiddleDistal')
        elif view in ('hips','underhem'): target=joint('Hips') + Vector((0,0,-.09))
        elif view=='knees': target=center('LeftLowerLeg','RightLowerLeg')
        elif name in ('Jump','Fall'): target.z=max(.87,joint('Head').z*.55)
        direction=Vector(offset)
        if view=='underhem':
            direction=direction.normalized()*1.15
        elif scale>=2.0:
            direction.z+=.36
        cam.location=target+direction
        point(cam,target)
        cam.data.ortho_scale=scale
        s.render.resolution_x,s.render.resolution_y=(520,620) if not args.preview else (300,360)
        file=name.lower()+'_'+view+'.png'
        s.render.filepath=str(args.out/file)
        bpy.ops.render.render(write_still=True)
        manifest.append(dict(file=file,clip=name,view=view,frame=frame,phase=phase))
        print('Rendered',file,flush=True)
    (args.out/'renders.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')

if __name__=='__main__': main()

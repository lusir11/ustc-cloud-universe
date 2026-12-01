"""Re-import the contender and test posed garment/skin intersections at baked keys.

Blender background entry point; the test excludes cuffs, waistband and generated
inner lining from the exposed-skin collision probes.
"""
from pathlib import Path
import json
import sys

sys.dont_write_bytecode = True
import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

OUT=Path(__file__).resolve().parents[3]/"references/bakeoff_char01/codex_astra"
DIGITS=("Index","Middle","Ring","Little")


def points(mesh):
    xyz=np.empty((len(mesh.vertices),3),np.float32)
    mesh.vertices.foreach_get("co",xyz.ravel())
    return xyz


def faces(obj):
    mesh=obj.data
    mesh.calc_loop_triangles()
    tri=np.empty((len(mesh.loop_triangles),3),np.int32)
    mesh.loop_triangles.foreach_get("vertices",tri.ravel())
    return tri,points(mesh)[tri].mean(axis=1)


def subset(tri,mask):
    selection=tri[mask]
    idx,local=np.unique(selection,return_inverse=True)
    return idx,local.reshape(-1,3).tolist()


def tree(xyz,selection):
    idx,faces=selection
    return BVHTree.FromPolygons(xyz[idx].tolist(),faces,all_triangles=True)


def fingertip_groups(body,arm):
    mesh=body.data
    rest=points(mesh)
    tips={}
    for side in ("Left","Right"):
        for digit in DIGITS:
            name=side+digit+"Distal"
            g=body.vertex_groups[name].index
            idx=np.array([v.index for v in mesh.vertices if any(i.group==g and i.weight>.35 for i in v.groups)],dtype=np.int32)
            a=arm.data.bones[name].head_local
            b=arm.data.bones[side+digit+"Proximal"].head_local
            d=(a-b).normalized()
            projection=(rest[idx]-a)@np.array(d)
            tips[side,digit]=idx[projection>=np.percentile(projection,75)] if len(idx) else idx
    return tips


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.scene.render.fps=48
    source=next((a for a in sys.argv if a.endswith(".glb")),str(OUT/"hero_female_b_codex_astra.glb"))
    bpy.ops.import_scene.gltf(filepath=source,import_pack_images=True)
    arm=next(x for x in bpy.context.scene.objects if x.type=="ARMATURE")
    body=bpy.data.objects["Hero_Body_Skin"]
    skirt=bpy.data.objects["Hero_Pleated_Skirt"]
    jacket=bpy.data.objects["Hero_Outer_Jacket"]
    tri,c=faces(body)
    thighs=subset(tri,(np.abs(c[:,0])<.205)&(c[:,2]>.69)&(c[:,2]<.837))
    hands=subset(tri,(np.abs(c[:,0])>.32)&(c[:,2]<.929))
    st,c=faces(skirt)
    outer_skirt=subset(st,(c[:,2]>.833)&(c[:,2]<1.055))
    jt,c=faces(jacket)
    torso=subset(jt,(abs(c[:,0])<.151)&(c[:,2]<1.36))
    sleeves=subset(jt,(abs(c[:,0])>.145)&(c[:,2]<1.22))
    tips=fingertip_groups(body,arm)
    print("Digit probes:",{str(k):len(v) for k,v in tips.items()},flush=True)
    scene=bpy.context.scene
    ad=arm.animation_data
    ad.action=None
    tracks=list(ad.nla_tracks)
    for track in tracks: track.mute=True
    result={}
    for track in tracks:
        clip=track.name
        if clip not in ("Idle","Walk","Run","Jump","Fall"): continue
        track.mute=False
        counts={"thigh_skirt":[],"hand_skirt":[],"cuff_skirt":[],"hand_top":[]}
        crossing={s:[] for s in ("Left","Right")}
        min_tip_spacing={s:1. for s in crossing}
        for f in range(int(track.strips[0].frame_start),int(track.strips[0].frame_end)+1):
            scene.frame_set(f)
            deps=bpy.context.evaluated_depsgraph_get()
            p=[points(o.evaluated_get(deps).data) for o in (body,skirt,jacket)]
            skirt_tree=tree(p[1],outer_skirt)
            hand_tree=tree(p[0],hands)
            others={"thigh_skirt":(tree(p[0],thighs),skirt_tree),
                    "hand_skirt":(hand_tree,skirt_tree),"cuff_skirt":(tree(p[2],sleeves),skirt_tree),
                    "hand_top":(hand_tree,tree(p[2],torso))}
            for key,(a,b) in others.items():
                pairs=a.overlap(b)
                if pairs: counts[key].append((f,len(pairs)))
            for s in crossing:
                across=arm.pose.bones[s+"LittleProximal"].head-arm.pose.bones[s+"IndexProximal"].head
                centers=[p[0][tips[s,d]].mean(axis=0) for d in DIGITS if len(tips[s,d])]
                spatial=np.diff(centers,axis=0)
                spacing=spatial@np.array(across.normalized())
                if len(spacing) and min(spacing)<-.002: crossing[s].append(f)
                if len(spatial): min_tip_spacing[s]=min(min_tip_spacing[s],float(np.linalg.norm(spatial,axis=1).min()))
        track.mute=True
        result[clip]={"triangle_intersections_by_frame":counts,
                      "finger_tip_centroid_order_reversals_over_2mm":crossing,
                      "minimum_adjacent_tip_centroid_spacing_m":min_tip_spacing}
        print(clip,{k:(len(v),max((n for _,n in v),default=0)) for k,v in counts.items()},
              crossing,min_tip_spacing,flush=True)
    assert len(result)==5,"Imported NLA tracks missing"
    output = Path(sys.argv[sys.argv.index("--output")+1]) if "--output" in sys.argv else OUT/"self_verify"/"clearance.json"
    output.write_text(json.dumps(result,indent=2),encoding="utf-8")


if __name__=="__main__":
    main()

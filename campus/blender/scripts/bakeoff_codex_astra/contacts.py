"""Evaluate strict triangle crossings on exported GLB animation frames in Blender."""
import argparse
import json
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree


OUT = Path(__file__).resolve().parents[3]/"references/bakeoff_char01/codex_astra"
EPS = .00002


def positions(obj):
    a = np.empty((len(obj.data.vertices),3),dtype=np.float32)
    obj.data.vertices.foreach_get("co",a.ravel())
    return a


def topology(obj):
    mesh = obj.data
    mesh.calc_loop_triangles()
    f = np.empty((len(mesh.loop_triangles),3),dtype=np.int32)
    mesh.loop_triangles.foreach_get("vertices",f.ravel())
    return f


def thigh_color_mask(obj):
    mesh = obj.data
    mat = mesh.materials[0]
    shader = next(n for n in mat.node_tree.nodes if n.type=="BSDF_PRINCIPLED")
    image = shader.inputs["Base Color"].links[0].from_node.image
    image.scale(1024,1024)
    rgb = np.empty((1024,1024,4),np.float32)
    image.pixels.foreach_get(rgb.ravel())
    loops = np.empty((len(mesh.loop_triangles),3),np.int32)
    mesh.loop_triangles.foreach_get("loops",loops.ravel())
    uv = np.empty((len(mesh.loops),2),np.float32)
    mesh.uv_layers.active.data.foreach_get("uv",uv.ravel())
    uv = np.mod(uv[loops].mean(axis=1),1.)
    tx = np.minimum((uv*1024).astype(int),1023)
    r,g,b = rgb[tx[:,1],tx[:,0],:3].T
    # Blender's CPU image buffer is scene-linear. Exclude the black inner shorts
    # and garment lining, including any partial triangle assigned the same body material.
    return (r>.16)&(r>1.16*b)&(r>1.08*g)


class Region:
    def __init__(self, tris, vertices, mask):
        self.full = tris[mask]
        self.ids,idx = np.unique(self.full,return_inverse=True)
        self.tris = idx.reshape(-1,3).tolist()
        self.rest = vertices[self.full].mean(axis=1)

    def pose(self, vertices):
        self.tri = vertices[self.full]
        self.tree = BVHTree.FromPolygons(vertices[self.ids].tolist(),self.tris,all_triangles=True)


def cross_depth(src, dst):
    n = np.cross(dst[:,1]-dst[:,0],dst[:,2]-dst[:,0])
    n /= np.maximum(np.linalg.norm(n,axis=1)[:,None],1.e-12)
    d = np.einsum("nvi,ni->nv",src-dst[:,:1],n)
    return np.minimum(d.max(axis=1),-d.min(axis=1))


def crossings(a,b,cuff):
    pairs=np.array(a.tree.overlap(b.tree),dtype=int)
    if not len(pairs):
        return 0,0.,None
    u,v=pairs.T
    if cuff:
        # Only the pair's original, same-side cuff neighbourhood can be excluded.
        # An animated hand crossing a different part of its own jacket still counts.
        sewn=(abs(b.rest[v,0])>.27)&(np.linalg.norm(a.rest[u]-b.rest[v],axis=1)<.020)
        u,v=u[~sewn],v[~sewn]
    if not len(u):
        return 0,0.,None
    ta,tb=a.tri[u],b.tri[v]
    depth=np.minimum(cross_depth(ta,tb),cross_depth(tb,ta))
    valid=depth>EPS
    if not np.any(valid):
        return 0,0.,None
    i=int(np.argmax(depth))
    return int(valid.sum()),float(depth[i]),{
        "body_rest_xyz_m":a.rest[u[i]].tolist(), "cloth_rest_xyz_m":b.rest[v[i]].tolist(),
        "posed_xyz_m":ta[i].mean(axis=0).tolist(),
    }


def audit(asset):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene=bpy.context.scene
    scene.render.fps=48
    bpy.ops.import_scene.gltf(filepath=str(asset))
    arm,=[o for o in scene.objects if o.type=="ARMATURE"]
    meshes={k:bpy.data.objects["Hero_"+k] for k in ("Body_Skin","Outer_Jacket","Pleated_Skirt")}
    rest={k:positions(o) for k,o in meshes.items()}
    faces={k:topology(o) for k,o in meshes.items()}
    body = rest["Body_Skin"][faces["Body_Skin"]].mean(axis=1)
    x,y,z=body.T
    hands=(abs(x)>.28)&(z<1.025)&((abs(x)-.342)*.53-(z-.993)*.848>.026)
    thighs=(abs(x)<.205)&(z>.54)&(z<.976)&thigh_color_mask(meshes["Body_Skin"])
    regions={
        "hand":Region(faces["Body_Skin"],rest["Body_Skin"],hands),
        "thigh":Region(faces["Body_Skin"],rest["Body_Skin"],thighs),
        "jacket":Region(faces["Outer_Jacket"],rest["Outer_Jacket"],slice(None)),
        "skirt":Region(faces["Pleated_Skirt"],rest["Pleated_Skirt"],slice(None)),
    }
    pairs=(("hand","jacket"),("hand","skirt"),("thigh","skirt"))
    def counts(p):
        for region,key in (("hand","Body_Skin"),("thigh","Body_Skin"),("jacket","Outer_Jacket"),("skirt","Pleated_Skirt")):
            regions[region].pose(p[key])
        return {a+"_"+b:crossings(regions[a],regions[b],b=="jacket") for a,b in pairs}
    result={"epsilon_m":EPS,"sample_rate_hz":48,
            "measurement":"Strict triangle-triangle intersections, excluding tangencies and same-side original cuff attachment within 20 mm. Thigh query uses warm scene-linear albedo to omit dark shorts and lining. Plane straddle is a local crossing magnitude, not full penetration depth.",
            "region_triangles":{k:len(r.full) for k,r in regions.items()},
            "rest":counts(rest),"clips":{}}
    tracks=arm.animation_data.nla_tracks
    actions={track.name:track.strips[0].action for track in tracks}
    for track in tracks:
        track.mute=True
    dg=bpy.context.evaluated_depsgraph_get()
    for name,action in actions.items():
        arm.animation_data.action=action
        if action.slots:
            arm.animation_data.action_slot=action.slots[0]
        start,end=[int(round(f)) for f in action.frame_range]
        summary={a+"_"+b:dict(frames_with_crossings=0,max_crossing_pairs=0,max_plane_straddle_m=0) for a,b in pairs}
        for frame in range(start,end+1):
            scene.frame_set(frame)
            measured=counts({k:positions(o.evaluated_get(dg)) for k,o in meshes.items()})
            for key,(n,d,point) in measured.items():
                row=summary[key]
                row["frames_with_crossings"]+=int(n>0)
                if n>row["max_crossing_pairs"]:
                    row.update(max_crossing_pairs=n,frame_most_pairs=frame)
                if d>row["max_plane_straddle_m"]:
                    row.update(max_plane_straddle_m=d,frame_max_straddle=frame,location=point)
        result["clips"][name]={"start":start,"end":end,**summary}
        print(name,summary,flush=True)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--asset",type=Path,default=OUT/"hero_female_b_codex_astra.glb")
    parser.add_argument("--output",type=Path,default=OUT/"self_verify"/"contacts.json")
    args=parser.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    args.output.write_text(json.dumps(audit(args.asset.resolve()),indent=2),encoding="utf-8")

"""Evaluate hand/garment intersections and animated edge strain on the exported GLB."""
import argparse
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils.bvhtree import BVHTree

sys.path.insert(0,str(Path(__file__).resolve().parent))
from config import PROFILES, read_json, write_json


def array(mesh, member, field, width, dtype):
    seq = getattr(mesh,member)
    out = np.empty((len(seq),width),dtype=dtype)
    seq.foreach_get(field,out.ravel())
    return out


class Patch:
    def __init__(self, faces, rest):
        self.vertices,self.indices=np.unique(faces,return_inverse=True)
        self.indices=self.indices.reshape(-1,3).tolist()
        self.faces=faces
        self.bind=rest[faces].mean(axis=1)

    def pose(self, vertices):
        self.triangles=vertices[self.faces]
        self.tree=BVHTree.FromPolygons(vertices[self.vertices].tolist(),self.indices,all_triangles=True)


def straddle(a,b):
    normal=np.cross(b[:,1]-b[:,0],b[:,2]-b[:,0])
    normal/=np.maximum(np.linalg.norm(normal,axis=1)[:,None],1e-12)
    distances=np.einsum("nvi,ni->nv",a-b[:,:1],normal)
    return np.minimum(distances.max(1),-distances.min(1))


def intersections(hand, garment, sewn_cuff):
    pairs=np.asarray(hand.tree.overlap(garment.tree),dtype=int)
    if not len(pairs):
        return 0,0.
    a,b=pairs.T
    if sewn_cuff:
        include=np.linalg.norm(hand.bind[a]-garment.bind[b],axis=1)>.020
        a,b=a[include],b[include]
    if not len(a):
        return 0,0.
    ta,tb=hand.triangles[a],garment.triangles[b]
    depth=np.minimum(straddle(ta,tb),straddle(tb,ta))
    return int(np.count_nonzero(depth>.00002)),float(max(0,depth.max())*1000)


def thigh_and_exterior(profile,body,skirt,rest):
    fit=read_json(profile.work/"geometry.json")["garment_fit"]
    cut,waist=fit["cut"],fit["waist"]
    def triangles(obj):
        return array(obj.data,"loop_triangles","vertices",3,np.int32)
    f=triangles(body)
    loops=array(body.data,"loop_triangles","loops",3,np.int32)
    uv=np.empty((len(body.data.loops),2),np.float32)
    body.data.uv_layers.active.data.foreach_get("uv",uv.ravel())
    # These two rings use the skin swatch on the measured source cut contour.
    # The dark inset shorts and their independent pelvis cylinder begin above.
    z=rest[body.name][f,2]
    rings=(np.ptp(uv[loops],axis=1).max(1)<.0002) & (z.min(1)>cut-.0001)
    rings &= (z.max(1)<cut+.261*(waist-cut)) & (abs(rest[body.name][f,0]).max(1)<.14*profile.height)
    thigh=Patch(f[rings],rest[body.name])
    f=triangles(skirt)
    tr=rest[skirt.name][f]
    centers=tr.mean(1)
    normal=np.cross(tr[:,1]-tr[:,0],tr[:,2]-tr[:,0])
    radial=centers[:,:2]-np.median(rest[skirt.name][:,:2],axis=0)
    cosine=np.einsum("ni,ni->n",normal[:,:2],radial)
    outer=cosine>.1*np.linalg.norm(normal,axis=1)*np.linalg.norm(radial,axis=1)
    # Omit the sewn waistband, the underside of the fold and inward-facing lining.
    outer &= (centers[:,2]<waist-.006*profile.height) & (centers[:,2]>np.quantile(centers[:,2],.01))
    exterior=Patch(f[outer],rest[skirt.name])
    if not len(thigh.faces) or not len(exterior.faces):
        raise ValueError("The exported thigh skin rings or outward skirt panel are missing")
    return thigh,exterior


def measure(profile, asset):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene=bpy.context.scene
    scene.render.fps=24
    bpy.ops.import_scene.gltf(filepath=str(asset))
    arm,=[o for o in scene.objects if o.type=="ARMATURE"]
    meshes={o.name:o for o in scene.objects if o.type=="MESH" and o.name.startswith("Hero_")}
    body="Hero_Body_Skin"
    cloth=["Hero_Outer_Jacket","Hero_Pleated_Skirt" if profile.has_skirt else "Hero_Cloth_Trousers"]
    hand_groups=("Hand","Thumb","Index","Middle","Ring","Little")
    rest,edges,length,groups,patches={}, {}, {}, {}, {}
    for name,obj in meshes.items():
        p=rest[name]=array(obj.data,"vertices","co",3,np.float32)
        ed=edges[name]=array(obj.data,"edges","vertices",2,np.int32)
        length[name]=np.linalg.norm(p[ed[:,0]]-p[ed[:,1]],axis=1)
        groups[name]=[obj.vertex_groups[max(v.groups,key=lambda g:g.weight).group].name for v in obj.data.vertices]
        if name != body and name not in cloth:
            continue
        obj.data.calc_loop_triangles()
        f=array(obj.data,"loop_triangles","vertices",3,np.int32)
        if name==body:
            mask=np.array([any(d in g for d in hand_groups) for g in groups[name]])
            f=f[mask[f].all(1)]
        patches[name]=Patch(f,p)
    result=dict(asset=asset.name, sample_rate_hz=24,
        intersection_measurement="Strict triangle crossings above 0.02 mm of mutual plane straddle. "
            "Hand triangles have all three vertices predominantly assigned to hands or fingers. "
            "Exclude original cuff neighbours within 20 mm only for hand/jacket comparisons.",
        edge_measurement="All modular mesh edges, largest elongation in mm. Gross stretching flag "
            "requires extension >20 mm and length more than twice bind. Counts are unique edges per clip.",
        hand_triangles=len(patches[body].faces),clips={})
    if profile.has_skirt:
        thigh,exterior=thigh_and_exterior(profile,meshes[body],meshes[cloth[1]],rest)
        result["thigh_exterior_measurement"]=dict(
            scope="Generated bare-thigh skin swatch rings from cut to the start of the shorts, "
                  "against outward-facing skirt triangles below the sewn waist and above the bottom fold. "
                  "Mutual plane straddle >0.02 mm. Run sampled at 48 Hz including the camera's finger close-up.",
            skin_triangles=len(thigh.faces),outer_skirt_triangles=len(exterior.faces))
    joins=[(body,"Hero_Outer_Jacket")]
    if not profile.has_skirt:
        joins.extend([("Hero_Cloth_Trousers",n) for n in ("Hero_Outer_Jacket","Hero_Boots_Accessories")])
    lookup={n:{tuple(p):i for i,p in enumerate(rest[n].round(6))} for n in {n for pair in joins for n in pair}}
    joins={p:tuple(np.array([lookup[n][x] for x in shared],dtype=int) for n in p)
           for p in joins if (shared:=sorted(lookup[p[0]].keys()&lookup[p[1]].keys()))}
    result["sewn_interface_points"]={" / ".join(p):len(ids[0]) for p,ids in joins.items()}
    tracks=arm.animation_data.nla_tracks
    actions={t.name:t.strips[0].action for t in tracks}
    for t in tracks:
        t.mute=True
    for name,action in actions.items():
        arm.animation_data.action=action
        arm.animation_data.action_slot=action.slots[0]
        start,end=action.frame_range
        hz=48 if name=="Run" else 24
        frames=np.r_[np.arange(start,end,24/hz),end]
        crossings={c:dict(frames=0,max_pairs=0,max_straddle_mm=0.) for c in cloth}
        thigh_contacts=dict(frames=0,max_pairs=0,max_straddle_mm=0.)
        worst={}
        gaps={" / ".join(p):0. for p in joins}
        flagged={n:np.zeros(len(ed),dtype=bool) for n,ed in edges.items()}
        for frame in frames:
            base=int(np.floor(frame))
            scene.frame_set(base,subframe=float(frame-base))
            dg=bpy.context.evaluated_depsgraph_get()
            posed={}
            for part,obj in meshes.items():
                p=posed[part]=array(obj.evaluated_get(dg).data,"vertices","co",3,np.float32)
                if part in patches:
                    patches[part].pose(p)
                ed=edges[part]
                original=length[part]
                extension=np.linalg.norm(p[ed[:,0]]-p[ed[:,1]],axis=1)-original
                flagged[part] |= (extension>.020)&(extension>original)
                i=int(extension.argmax())
                if part not in worst or extension[i]*1000>worst[part]["max_extension_mm"]:
                    a,b=ed[i]
                    worst[part]=dict(max_extension_mm=float(extension[i]*1000),
                        ratio_at_worst=float(1+extension[i]/max(original[i],1e-8)),
                        frame=float(frame),joint_pair=[groups[part][a],groups[part][b]],
                        bind_midpoint_m=((rest[part][a]+rest[part][b])*.5).tolist())
            for c in cloth:
                n,depth=intersections(patches[body],patches[c],c=="Hero_Outer_Jacket")
                if n:
                    row=crossings[c]
                    row["frames"]+=1
                    row["max_pairs"]=max(row["max_pairs"],n)
                    row["max_straddle_mm"]=max(row["max_straddle_mm"],depth)
            if profile.has_skirt:
                thigh.pose(posed[body])
                exterior.pose(posed[cloth[1]])
                n,depth=intersections(thigh,exterior,False)
                if n:
                    thigh_contacts["frames"]+=1
                    thigh_contacts["max_pairs"]=max(thigh_contacts["max_pairs"],n)
                    thigh_contacts["max_straddle_mm"]=max(thigh_contacts["max_straddle_mm"],depth)
            for pair,(i,j) in joins.items():
                a,b=pair
                key=" / ".join(pair)
                gaps[key]=max(gaps[key],float(np.linalg.norm(posed[a][i]-posed[b][j],axis=1).max()*1000))
        for part in worst:
            worst[part]["gross_edges"]=int(flagged[part].sum())
        result["clips"][name]=dict(sample_rate_hz=hz,samples=len(frames),hand_cloth=crossings,edge_strain=worst,
                                   max_sewn_interface_gap_mm=gaps,
                                   thigh_to_outer_skirt=thigh_contacts if profile.has_skirt else None)
        print(name,crossings,{p:w["gross_edges"] for p,w in worst.items()},flush=True)
    return result


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("character",choices=PROFILES)
    parser.add_argument("--asset",type=Path)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args(sys.argv[sys.argv.index("--")+1:])
    profile=PROFILES[args.character]
    write_json(args.output or profile.eval_dir/"deformation.json",
               measure(profile,args.asset or profile.desktop))

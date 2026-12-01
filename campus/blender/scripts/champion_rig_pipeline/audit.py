"""Cold-read both production variants. Measurements use glTF Y-up metres and actual skinning."""
import itertools
import numpy as np
from scipy.spatial.transform import Rotation

from config import ROOT, read_json, write_json
from glb import Container, source_ao

SIDES = ("Left", "Right")
DIGITS = ("Thumb", "Index", "Middle", "Ring", "Little")
LEGS = ("UpperLeg", "LowerLeg", "Foot", "Toes")
CLIPS = {"Idle", "Walk", "Run", "Jump", "Fall"}
DTYPES = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
SIZES = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def expected_bones(profile):
    names = set("Root Hips Spine Chest UpperChest Neck Head".split())
    for side in SIDES:
        names.update(side + n for n in ("Shoulder", "UpperArm", "LowerArm", "Hand", *LEGS))
        names.update(side+d+n for d in DIGITS for n in ("Proximal", "Intermediate", "Distal"))
    if profile.has_skirt:
        names.update(f"Skirt_{s}_{i:02}" for s in ("F","FR","R","BR","B","BL","L","FL") for i in (1,2))
    if profile.has_ponytail:
        names.update(f"Hair_Ponytail_{i:02}" for i in range(1,6))
    if profile.has_bust:
        names.update(("Bust_L", "Bust_R"))
    return names


class Actor(Container):
    def access(self, i):
        a = self.doc["accessors"][i]
        dt = np.dtype(DTYPES[a["componentType"]])
        dim = SIZES[a["type"]]
        v = self.doc["bufferViews"][a["bufferView"]]
        values = np.ndarray((a["count"], dim), dt, self.view(a["bufferView"]), a.get("byteOffset", 0),
                            (v.get("byteStride", dt.itemsize*dim), dt.itemsize))
        return values.astype(float)/np.iinfo(dt).max if a.get("normalized") else values

    def __init__(self, path):
        super().__init__(path)
        self.nodes = self.doc["nodes"]
        self.names = {n.get("name"): i for i,n in enumerate(self.nodes)}
        self.parents = {child:i for i,n in enumerate(self.nodes) for child in n.get("children", [])}
        def depth(i):
            return 1+depth(self.parents[i]) if i in self.parents else 0
        self.order = sorted(range(len(self.nodes)), key=depth)
        sk, = self.doc["skins"]
        self.joints = sk["joints"]
        self.bones = np.array([self.nodes[i]["name"] for i in self.joints])
        self.bind = self.access(sk["inverseBindMatrices"]).reshape(-1, 4, 4).transpose(0, 2, 1)
        self.parts = {}
        for node in self.nodes:
            if "mesh" not in node:
                continue
            prim, = self.doc["meshes"][node["mesh"]]["primitives"]
            attrs = prim["attributes"]
            p, w, j, normal = [self.access(attrs[k]) for k in ("POSITION","WEIGHTS_0","JOINTS_0","NORMAL")]
            self.parts[node["name"]] = dict(p=p, w=w, j=j, normal=normal, faces=self.access(prim["indices"]).reshape(-1,3),
                extra=any(k.startswith(("JOINTS_", "WEIGHTS_")) and not k.endswith("_0") for k in attrs),
                material=self.doc["materials"][prim["material"]]["name"])

    def world(self, times, anim=None):
        # SLERP at subframes and compose the full animation hierarchy in batches.
        trs = {k:np.tile([n.get(k, default) for n in self.nodes], (len(times), 1, 1)).astype(float) for
               k, default in (("translation",[0,0,0]), ("rotation",[0,0,0,1]), ("scale",[1,1,1]))}
        for c in anim["channels"] if anim else ():
            smp = anim["samplers"][c["sampler"]]
            if smp.get("interpolation", "LINEAR") != "LINEAR":
                raise ValueError("Expected linear sampled NLA tracks")
            stamps = self.access(smp["input"]).ravel()
            values = self.access(smp["output"]).astype(float)
            lo = np.searchsorted(stamps, times, side="right").clip(1,len(stamps))-1
            hi = (lo+1).clip(max=len(stamps)-1)
            f = ((times-stamps[lo])/np.maximum(1e-12,stamps[hi]-stamps[lo])).clip(0,1)[:,None]
            a,b = values[lo], values[hi]
            path = c["target"]["path"]
            if path == "rotation":
                dot = (a*b).sum(axis=1,keepdims=True)
                b = np.where(dot<0, -b, b)
                angle = np.arccos(abs(dot).clip(0,1))
                denom = np.maximum(np.sin(angle), 1e-12)
                value = np.where(angle>1e-5, (np.sin((1-f)*angle)*a+np.sin(f*angle)*b)/denom, (1-f)*a+f*b)
            else:
                value = a*(1-f)+b*f
            trs[path][:,c["target"]["node"]] = value
        world = np.tile(np.eye(4), (len(times), len(self.nodes), 1, 1))
        world[:,:,:3,:3] = Rotation.from_quat(trs["rotation"].reshape(-1,4)).as_matrix().reshape(
            len(times),-1,3,3) * trs["scale"][:,:,None,:]
        world[:,:,:3,3] = trs["translation"]
        for i in self.order:
            if "matrix" in self.nodes[i]:
                world[:,i] = np.array(self.nodes[i]["matrix"]).reshape(4,4).T
            if i in self.parents:
                world[:,i] = world[:,self.parents[i]] @ world[:,i]
        return world


def deformation(part):
    # Most boots have just one/two nonzero influences per sole point.
    # Pre-weight homogeneous vertices once, then evaluate their contributing matrices.
    coord = np.column_stack((part["p"], np.ones(len(part["p"]))))
    groups = []
    j,w = part["j"],part["w"]
    for bone in np.unique(j[w>0]):
        idx, slot = np.where((j==bone)&(w>0))
        groups.append((bone,idx,coord[idx]*w[idx,slot,None]))
    def apply(matrices):
        out = np.zeros((len(coord),3))
        for bone, idx, weighted in groups:
            out[idx] += weighted @ matrices[bone,:3].T
        return out
    return apply


def structural(actor, profile):
    world = actor.world([0])[0]
    mats = world[actor.joints] @ actor.bind
    rest = {name:deformation(part)(mats) for name,part in actor.parts.items()}
    hip = np.stack([world[actor.names[s+"UpperLeg"],:3,3] for s in SIDES])
    mid = hip[:,0].mean()
    total = over4 = unnorm = cross = skirt = hair = tested = 0
    rows = {}
    for name,part in actor.parts.items():
        j,w,p = part["j"],part["w"],rest[name]
        total += len(p)
        unnorm += int(np.count_nonzero(abs(w.sum(axis=1)-1)>1e-5))
        over4 += int((np.sum(w>0,axis=1)>4).sum()) if not part["extra"] else len(p)
        bones = actor.bones[j]
        if name == "Hero_Hair":
            hair = int(((w>0) & ~((bones=="Head")|np.char.startswith(bones,"Hair_"))).any(axis=1).sum())
        elif name == "Hero_Pleated_Skirt":
            skirt = int(((w>0) & ~((bones=="Hips")|np.char.startswith(bones,"Skirt_"))).any(axis=1).sum())
        if name in ("Hero_Body_Skin","Hero_Cloth_Trousers","Hero_Boots_Accessories"):
            for i,s in enumerate(SIDES):
                side = ((p[:,0]-mid)*np.sign(hip[i,0]-mid)>.01*profile.height) & (p[:,1]<min(hip[:,1])-.035*profile.height)
                tested += int(side.sum())
                cross += int((side & ((w>1e-6) & np.isin(bones,[SIDES[1-i]+b for b in LEGS])).any(axis=1)).sum())
        f = part["faces"]
        tri = part["p"][f]
        normal = np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0])
        area = np.linalg.norm(normal,axis=1)
        opposite = np.einsum("ij,ij->i", normal,part["normal"][f].mean(axis=1)) < -.25*area
        rows[name] = dict(vertices=len(p),triangles=len(f),material=part["material"],
                          faces_opposed_to_shading_normals=int((opposite & (area>1e-8)).sum()))
    measures = dict(vertices=total,unnormalized_verts=unnorm,over4_influence_verts=over4,
        cross_leg_vertices=cross,cross_leg_tested=tested,cross_leg_bleed_pct=100*cross/max(tested,1),
        hair_to_torso_vertices=hair,hair_to_torso_bleed_pct=100*hair/len(rest["Hero_Hair"]),
        skirt_to_leg_vertices=skirt if profile.has_skirt else None,
        skirt_to_leg_bleed_pct=100*skirt/len(rest["Hero_Pleated_Skirt"]) if profile.has_skirt else None)
    interfaces = {}
    locations = {k:{tuple(x): i for i,x in enumerate(p.round(6))} for k,p in rest.items()}
    for a,b in itertools.combinations(rest,2):
        common = locations[a].keys() & locations[b].keys()
        if not common:
            continue
        weights = []
        for part_name in (a,b):
            part = actor.parts[part_name]
            idx = [locations[part_name][pt] for pt in common]
            dense = np.zeros((len(idx),len(actor.bones)))
            np.add.at(dense, (np.arange(len(idx))[:,None],part["j"][idx]),part["w"][idx])
            weights.append(dense)
        errors = abs(weights[0]-weights[1]).sum(axis=1)
        interfaces[a+" / "+b] = dict(shared_positions=len(errors),mean_weight_L1=float(errors.mean()),
                                     max_weight_L1=float(errors.max()))
    return rows, measures, rest, interfaces


def motion_metrics(actor, rest, motion):
    boots = "Hero_Boots_Accessories"
    sole = rest[boots]
    skin = deformation(actor.parts[boots])
    bind = actor.world([0])[0]
    ankle_x = [bind[actor.names[s+"Foot"],0,3] for s in SIDES]
    split = np.mean(ankle_x)
    foot_masks = [(sole[:,0]-split)*np.sign(x-split)>0 for x in ankle_x]
    footprint = [mask & (sole[:,1]<sole[mask,1].min()+.005) for mask in foot_masks]
    results = {}
    for anim in actor.doc["animations"]:
        clip = anim["name"]
        meta = motion["clips"][clip]
        n = meta["keyed_frames"]
        end = max(actor.access(s["input"])[-1,0] for s in anim["samplers"])
        if abs(end-meta["duration_seconds"])>1e-5:
            raise ValueError(f"Exported {clip} duration differs from its baked timebase")
        times = np.linspace(0,end,2*n-1,dtype=float)
        world = actor.world(times,anim)
        mats = world[:,actor.joints] @ actor.bind
        heights, drift, sliding, knees, widths, tread_width = [],[],[],[],[],[]
        origins = [None,None]
        last = [None,None]
        intervals = 0
        ground = float("inf")
        stance = meta["stance"]
        for i,t in enumerate(times):
            pos = skin(mats[i])
            ground = min(ground,float(pos[:,1].min()))
            for k,s in enumerate(SIDES):
                f, half = divmod(i,2)
                flags = stance[s]
                def marked(mark):
                    return f in flags[mark] and (not half or f+1 in flags[mark])
                mask = foot_masks[k]
                bottom = pos[mask,1].min()
                contact = marked("contact_frames")
                if contact:
                    heights.append(abs(bottom))
                if marked("flat_frames"):
                    if origins[k] is None:
                        anchor = mask & (pos[:,1] <= bottom+.0015)
                        origins[k] = anchor, pos[anchor][:,[0,2]], t
                    anchor, start, t0 = origins[k]
                    disp = pos[anchor][:,[0,2]]-start
                    disp[:,1] -= meta["travel_mps"]*(t-t0)
                    drift.append(np.linalg.norm(disp,axis=1).max())
                else:
                    origins[k] = None
                if not half:
                    if contact and last[k] is not None:
                        other, previous_t = last[k]
                        pivot = mask & (pos[:,1]<.0025) & (other[:,1]<.0025)
                        if pivot.any():
                            delta = (pos[pivot]-other[pivot])[:,[0,2]]
                            delta[:,1] -= meta["travel_mps"]*(t-previous_t)
                            sliding.append(np.median(np.linalg.norm(delta,axis=1)))
                            intervals += 1
                    last[k] = (pos,t) if contact else None
            if clip == "Idle":
                for s in SIDES:
                    hip,knee,foot = [world[i,actor.names[s+b],:3,3] for b in LEGS[:3]]
                    a,b = knee-hip,foot-knee
                    knees.append(np.degrees(np.arccos(np.clip(a@b/(np.linalg.norm(a)*np.linalg.norm(b)),-1,1))))
                widths.append(abs(world[i,actor.names["LeftFoot"],0,3]-world[i,actor.names["RightFoot"],0,3]))
                centers = [(.5*(pos[m,0].max()+pos[m,0].min())) for m in footprint]
                tread_width.append(abs(centers[1]-centers[0]))
        first,last_pose = world[0,actor.joints],world[-1,actor.joints]
        delta_rot = Rotation.from_matrix(first[:,:3,:3]).inv() * Rotation.from_matrix(last_pose[:,:3,:3])
        row = dict(keys=n,floor_sample_hz=2*motion["fps"],min_boot_height_mm=ground*1000,
            stance_samples=len(heights),worst_stance_contact_mm=float(max(heights)*1000) if heights else None,
            max_flat_plant_drift_mm=float(max(drift)*1000) if drift else None,
            max_rolling_stance_step_mm=float(max(sliding)*1000) if sliding else None,rolling_step_intervals=intervals,
            loop=meta["cyclic"],endpoint_position_mm=float(np.linalg.norm(first[:,:3,3]-last_pose[:,:3,3],axis=1).max()*1000),
            endpoint_rotation_deg=float(np.degrees(delta_rot.magnitude()).max()))
        if knees:
            row.update(knee_flexion_deg=[float(min(knees)),float(max(knees))],
                       ankle_width_cm=[float(min(widths)*100),float(max(widths)*100)],
                       sole_center_width_cm=[float(min(tread_width)*100),float(max(tread_width)*100)])
        results[clip] = row
    return results


def variant_info(glb, size, red):
    sizes = []
    for i in range(len(glb.doc["images"])):
        with glb.image(i) as img:
            sizes.append(list(img.size))
    mats = glb.doc["materials"]
    occlusion = [m["name"] for m in mats if "occlusionTexture" in m]
    cloth = [m for m in mats if m["name"] in ("Mat_Outer_Jacket","Mat_Pleated_Skirt","Mat_Cloth_Trousers")]
    cloth_settings = {m["name"]:{
        "metallic_factor":m["pbrMetallicRoughness"].get("metallicFactor",1.0),
        "sheen_tint":m.get("extensions",{}).get("KHR_materials_sheen",{}).get("sheenColorFactor",[0,0,0])
    } for m in cloth}
    return dict(image_dimensions=sizes, textures_correct=bool(sizes) and all(s==[size,size] for s in sizes),
                occlusion_materials=occlusion, ao_safe=(len(occlusion)==len(mats) if red>.05 else not occlusion),
                cloth_settings=cloth_settings,matte_cloth=len(cloth)==2 and
                all(v["metallic_factor"]<=.05 and 0<max(v["sheen_tint"])<=.36 for v in cloth_settings.values()),
                pbr_complete=all("baseColorTexture" in m["pbrMetallicRoughness"] and
                                 "metallicRoughnessTexture" in m["pbrMetallicRoughness"] and "normalTexture" in m for m in mats))


def audit(profile):
    desktop = Actor(profile.work / profile.desktop.name)
    web = Container(profile.work / profile.web.name)
    roles = desktop.texture_roles()
    texviews = {desktop.doc["images"][i]["bufferView"] for i in roles}
    # Identical mesh, weights, binds and animations make the cold desktop measurements apply to web.
    same = ({k:v for k,v in desktop.doc.items() if k not in ("bufferViews","buffers","images")} ==
            {k:v for k,v in web.doc.items() if k not in ("bufferViews","buffers","images")})
    same &= all(desktop.view(i)==web.view(i) for i in range(len(desktop.doc["bufferViews"])) if i not in texviews)
    raw_red = source_ao(profile.raw)
    variants = {k:variant_info(g,size,raw_red) for k,g,size in (("desktop",desktop,4096),("web",web,2048))}
    rows, weights, rest, interfaces = structural(desktop,profile)
    motion = motion_metrics(desktop,rest,read_json(profile.work/"motion.json"))
    body = desktop.parts["Hero_Body_Skin"]
    support = np.bincount(body["j"][body["w"]>.05],minlength=len(desktop.bones))
    fingers = {str(n):int(support[i]) for i,n in enumerate(desktop.bones) if any(d in n for d in DIGITS)}
    missing = expected_bones(profile)-set(desktop.bones)
    extra = set(desktop.bones)-expected_bones(profile)
    optional = [str(n) for n in extra if n.startswith(("Skirt","Bust","Hair"))]
    parts = {"Hero_"+n for n in ("Body_Skin","Hair","Outer_Jacket","Boots_Accessories",
                                  "Pleated_Skirt" if profile.has_skirt else "Cloth_Trousers")}
    points = np.concatenate(list(rest.values()))
    geometry = read_json(profile.work/"geometry.json")
    windings = geometry["winding_diagnostic"]["modular_surfaces"].values()
    checks = dict(skeleton=not missing and not optional,finger_support=len(fingers)==30 and min(fingers.values())>0,
        parts=set(rows)==parts,materials_per_part=
        all(row["material"]==key.replace("Hero_", "Mat_", 1) for key,row in rows.items()),
        height=abs(np.ptp(points[:,1])-profile.height)<.001,
        closed_skirt=not profile.has_skirt or (geometry["skirt_open_edges"]==0 and
            len(geometry["cut_ring_vertices"])==2 and min(geometry["cut_ring_vertices"])>2 and geometry["hem_fold_edges"]>0
            and geometry["shell_checks"]["free_edges_at_thigh_reconstruction"]==0),
        hair_back=not profile.has_skirt or geometry["shell_checks"]["unbacked_hair_contact_edges_below_nape"]==0,
        shading_normals=not any(v["faces_opposed_to_shading_normals"] for v in rows.values()),
        shell_winding=all(v["same_direction_two_face_edges"]==0 and v["nonorientable_components"]==0 for v in windings),
        weights=weights["unnormalized_verts"]==weights["over4_influence_verts"]==0,
        bleed=all(not weights[n] for n in ("cross_leg_vertices","skirt_to_leg_vertices","hair_to_torso_vertices")),
        pbr=all(v["ao_safe"] and v["textures_correct"] and v["pbr_complete"] and v["matte_cloth"] for v in variants.values()),
        identical_web_rig=bool(same),clips=set(motion)==CLIPS,
        loops=all(motion[n]["endpoint_position_mm"]<.005 and motion[n]["endpoint_rotation_deg"]<.005 for n in CLIPS-{"Jump"}),
        feet_clear=all(m["min_boot_height_mm"]>=-1 for m in motion.values()),
        sole_contact=all(motion[n]["stance_samples"] and motion[n]["worst_stance_contact_mm"]<1.5 for n in ("Idle","Walk","Run","Jump")),
        no_sliding=all(motion[n]["rolling_step_intervals"]>0 and motion[n]["max_flat_plant_drift_mm"] is not None and
                       max(motion[n]["max_rolling_stance_step_mm"],motion[n]["max_flat_plant_drift_mm"])<1 for n in ("Idle","Walk","Run","Jump")))
    report = dict(character=profile.id,source=profile.raw.relative_to(ROOT).as_posix(),
        desktop=profile.desktop.relative_to(ROOT).as_posix(),web=profile.web.relative_to(ROOT).as_posix(),
        height_m=float(np.ptp(points[:,1])),bones=len(desktop.bones),
        missing_bones=sorted(missing),unexpected_optional_bones=optional,raw_orm_red_mean=raw_red,variants=variants,
        components=rows,triangles=sum(r["triangles"] for r in rows.values()),weights=weights,
        finger_vertices_above_5pct=fingers,
        coincident_component_interfaces=interfaces,motion=motion,
        geometry=geometry,checks={k:bool(v) for k,v in checks.items()})
    write_json(profile.eval_dir/"eval_report.json",report)
    return report

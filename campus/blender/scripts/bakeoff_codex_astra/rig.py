"""Character 01 bind skeleton and material-aware linear-blend skin fields, in metres."""
from math import cos, pi, sin

import bpy
import numpy as np
from mathutils import Vector


UP = (0, 0, 1)
FORWARD = (0, 1, 0)
SECTORS = ("F", "FR", "R", "BR", "B", "BL", "L", "FL")
DIGITS = ("Thumb", "Index", "Middle", "Ring", "Little")


def coordinates(obj):
    p = np.empty((len(obj.data.vertices), 3), dtype=np.float32)
    obj.data.vertices.foreach_get("co", p.ravel())
    return p.astype(float)


def center(p, lo=5, hi=95):
    return np.percentile(p, [lo, hi], axis=0).mean(axis=0)


def unit(a):
    return a / np.linalg.norm(a)


def smooth(a, b, x):
    t = np.clip((x-a)/(b-a), 0, 1)
    return t*t*(3-2*t)


def hand_fit(tris, sign):
    # Slice triangles instead of sampling vertices. The high-detail face and lower
    # density hand then have no influence on the location of each digit's centre.
    tris = tris[np.all(tris[:, :, 0]*sign > .275, axis=1)]
    origin = np.array((.342*sign, -.009, .993))
    axis = unit(np.array((.53*sign, 0, -.848)))
    depths = (tris-origin) @ axis

    def slice_points(t):
        cut = (depths.min(axis=1) < t) & (depths.max(axis=1) >= t)
        d = depths[cut]-t
        a = tris[cut]
        hits = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            use = (d[:, i] < 0) != (d[:, j] < 0)
            frac = d[use, i] / (d[use, i]-d[use, j])
            hits.append(a[use, i] + (a[use, j]-a[use, i])*frac[:, None])
        return np.vstack(hits)

    # Station and fan priors for this sculpt, measured in its own wrist frame.
    # Each of the three centres per digit is re-fitted on the actual mesh.
    stations = [
        ((.066,.106,.137), (.021,.034,.040)),
        ((.099,.149,.190), (.010,.017,.018)),
        ((.104,.155,.198), (-.004,-.005,-.005)),
        ((.102,.150,.188), (-.018,-.022,-.022)),
        ((.099,.137,.165), (-.030,-.036,-.036)),
    ]
    fingers = {}
    for name, (axial, lateral) in zip(DIGITS, stations):
        chain = []
        for t, y in zip(axial, lateral):
            for retry in (0, .002, .004, .007, .01):
                pts = slice_points(t-retry)
                if len(pts):
                    pts = pts[np.abs(pts[:, 1]-y) < .008]
                if len(pts) >= 2:
                    chain.append((pts.min(axis=0)+pts.max(axis=0))*.5)
                    break
            else:
                raise ValueError(f"No surface section at {name} {t:.3f}")
        fingers[name] = chain
    wrist = center(slice_points(.034), 2, 98)
    knuckles = np.mean([fingers[d][0] for d in DIGITS[1:]], axis=0)
    long_axis = unit(knuckles-wrist)
    width_axis = unit(fingers["Index"][0]-fingers["Little"][0])
    palm = unit(np.cross(long_axis, width_axis))
    if palm[0]*sign > 0:
        palm *= -1
    return wrist, knuckles, palm, fingers


def fit_skeleton(objs, points):
    body, jacket = points["Body_Skin"], points["Outer_Jacket"]
    torso = np.vstack((body, jacket))
    hair, skirt = points["Hair"], points["Pleated_Skirt"]
    arm_data = bpy.data.armatures.new("Character01_Skeleton")
    arm = bpy.data.objects.new("HeroArmature", arm_data)
    bpy.context.scene.collection.objects.link(arm)
    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    segments = {}

    def add(name, head, tail, parent=None, roll=FORWARD):
        h, t = np.array(head, dtype=float), np.array(tail, dtype=float)
        b = arm_data.edit_bones.new(name)
        b.head, b.tail = Vector(h), Vector(t)
        if parent:
            b.parent = arm_data.edit_bones[parent]
            b.use_connect = bool(np.linalg.norm(segments[parent][1]-h) < 1e-6)
        b.align_roll(Vector(roll))
        segments[name] = (h, t)

    def section_center(cloud, z, mask, band=.014):
        p = cloud[mask & (np.abs(cloud[:, 2]-z)<band)]
        v = center(p)
        v[2] = z
        return v

    sections = [.943, 1.044, 1.16, 1.281, 1.397, 1.465, 1.651]
    spine = []
    for z in sections:
        p = torso[(abs(torso[:, 2]-z)<.015) & (abs(torso[:, 0])<.076) & (torso[:, 1]>-.081)]
        y = center(p)[1] if len(p) else -.01
        spine.append((0, float(np.clip(y,-.035,.008)), z))
    add("Root",(0,0,0),(0,0,.1))
    parent = "Root"
    for name,h,t in zip(("Hips","Spine","Chest","UpperChest","Neck","Head"),spine,spine[1:]):
        add(name,h,t,parent)
        parent = name

    skin_mesh = objs["Body_Skin"].data
    skin_mesh.calc_loop_triangles()
    indices = np.empty((len(skin_mesh.loop_triangles),3),np.int32)
    skin_mesh.loop_triangles.foreach_get("vertices", indices.ravel())
    tri = body[indices]
    boots = points["Boots_Accessories"]
    for side, sign in (("Left",-1),("Right",1)):
        x = body[:,0]*sign
        hip = section_center(body,.926,(x>.017)&(x<.16),.028)
        hip[0] = sign*np.clip(abs(hip[0]),.079,.094)
        hip[1] = np.clip(hip[1],-.016,.006)
        knee = section_center(body,.565,(x>.01)&(x<.17))
        ankle = section_center(boots,.102,boots[:,0]*sign>.02)
        knee[1] = max(knee[1], (hip[1]+ankle[1])*.5+.013)
        foot = boots[(boots[:,0]*sign>.02)&(boots[:,2]<.052)]
        fore = foot[foot[:,1]>np.quantile(foot[:,1],.57)]
        toe = center(foot[foot[:,1]>np.quantile(foot[:,1],.94)])
        ball = center(fore)
        ball[1] = np.quantile(foot[:,1],.025)+.70*np.ptp(foot[:,1])
        ball[2], toe[2] = .032,.020
        for region,h,t,parent,roll in (
            ("UpperLeg",hip,knee,"Hips",FORWARD),("LowerLeg",knee,ankle,side+"UpperLeg",FORWARD),
            ("Foot",ankle,ball,side+"LowerLeg",UP),("Toes",ball,toe,side+"Foot",UP)):
            add(side+region,h,t,parent,roll)
        shoulder = section_center(torso,1.352,(torso[:,0]*sign>.105)&(torso[:,0]*sign<.169)&(torso[:,1]>-.08))
        elbow = section_center(torso,1.145,(torso[:,0]*sign>.156)&(torso[:,0]*sign<.31))
        wrist,palm_end,palm,fingers = hand_fit(tri,sign)
        elbow[1] = min(elbow[1],(shoulder[1]+wrist[1])*.5-.012)
        add(side+"Shoulder",(.032*sign,shoulder[1],1.366),shoulder,"UpperChest")
        add(side+"UpperArm",shoulder,elbow,side+"Shoulder")
        add(side+"LowerArm",elbow,wrist,side+"UpperArm")
        add(side+"Hand",wrist,palm_end,side+"LowerArm",palm)
        for digit,(a,b,c) in fingers.items():
            add(side+digit+"Proximal",a,b,side+"Hand",palm)
            add(side+digit+"Distal",b,c,side+digit+"Proximal",palm)
        add("Bust_"+side[0],(.058*sign,.020,1.264),(.063*sign,.09,1.256),"Chest",UP)

    # Follow the off-centre sculpted fall instead of assuming a centred straight spring.
    rear = hair[hair[:,1]<-.069]
    bottom = max(.98, np.quantile(rear[:,2],.012))
    zs = np.linspace(1.633, bottom, 6)
    chain = []
    for i,z in enumerate(zs):
        layer = rear[np.abs(rear[:,2]-z)<.024]
        if len(layer)<4:
            layer = rear[np.argsort(abs(rear[:,2]-z))[:16]]
        layer = layer[layer[:,1]<=np.quantile(layer[:,1],.72)]
        p = center(layer)
        p[2] = z
        chain.append(p)
    for i,(h,t) in enumerate(zip(chain,chain[1:]),1):
        add(f"Hair_Ponytail_{i:02d}",h,t, "Head" if i==1 else f"Hair_Ponytail_{i-1:02d}")

    waist, hem = np.percentile(skirt[:,2], [96, 3])
    skirt_center = np.array((0,center(skirt)[1]))
    for i, tag in enumerate(SECTORS):
        angle = 2*pi*i/8
        radial = np.array((sin(angle), cos(angle)))
        d = skirt[:,:2]-skirt_center
        cosine = d@radial/np.maximum(np.linalg.norm(d,axis=1),.001)
        chain = []
        for t in (0,.48,1):
            z = waist+(hem-waist)*t
            sel = (abs(skirt[:,2]-z)<.025)&(cosine>.91)
            near = d[sel]
            if len(near)<2:
                near = d[np.argsort(abs(skirt[:,2]-z)+.2*(1-cosine))[:14]]
            r = np.quantile(near@radial,.5)-.007
            chain.append((*list(skirt_center+radial*r),z))
        k = f"Skirt_{tag}_"
        add(k+"01",chain[0],chain[1],"Hips",(*radial,0))
        add(k+"02",chain[1],chain[2],k+"01",(*radial,0))
    bpy.ops.object.mode_set(mode="OBJECT")
    for bone in arm.pose.bones:
        bone.rotation_mode = "QUATERNION"
    return arm, segments


def mesh_edges(obj):
    e = np.empty((len(obj.data.edges),2),dtype=np.int32)
    obj.data.edges.foreach_get("vertices",e.ravel())
    return e


def joint_plane(p, prev, pivot, end, half_width):
    tangent = unit(unit(pivot-prev)+unit(end-pivot))
    return smooth(-half_width,half_width,(p-pivot)@tangent)


def anatomical_weights(p, edges, s, idx):
    x,y,z = p.T
    ax = np.abs(x)
    fields = np.zeros((len(p),len(idx)))
    # Ambiguous axilla points relax on welded triangle edges. The fixed sleeve and
    # rib-cage seeds on either bank of a gap cannot diffuse across empty space.
    line = np.interp(z,[.7,.90,1.,1.11,1.19,1.26,1.32,1.365,1.425],
                      [.245,.246,.203,.158,.140,.128,.121,.125,.145])
    span = np.interp(z,[1.19,1.27,1.34,1.4],[.016,.030,.043,.043])
    region = smooth(-span,span,ax-line)*smooth(.72,.78,z)*(1-smooth(1.375,1.44,z))
    def relax(field, mask):
        a,b = edges.T
        w = 1/np.maximum(np.linalg.norm(p[a]-p[b],axis=1),.001)
        den = np.maximum(np.bincount(a,w,len(p))+np.bincount(b,w,len(p)),1.)
        prior = field.copy()
        for _ in range(26):
            avg = (np.bincount(a,w*field[b],len(p))+np.bincount(b,w*field[a],len(p)))/den
            field[mask] = .09*prior[mask]+.91*avg[mask]
    relax(region,(region>.004)&(region<.996)&(z<1.30))
    hipheight = s["LeftUpperLeg"][0][2]
    leg = (1-smooth(hipheight-.075,hipheight+.074,z+.018*(1-smooth(.014,.09,ax))))*(1-region)
    axial = (1-region)-leg
    torso = axial.copy()
    clav = smooth(.052,.150,ax)*(1-smooth(1.393,1.441,z))*smooth(1.250,1.354,z)*.87
    torso *= 1-clav
    chain = ("Hips","Spine","Chest","UpperChest","Neck","Head")
    remaining = np.ones(len(p))
    for first, second, width in zip(chain,chain[1:],(.055,.074,.067,.042,.032)):
        u = smooth(s[second][0][2]-width,s[second][0][2]+width,z)
        fields[:,idx[first]] += torso*remaining*(1-u)
        remaining *= u
    fields[:,idx["Head"]] += torso*remaining

    for side,sign in (("Left",-1),("Right",1)):
        onside = (x*sign>=0) if sign==1 else (x*sign>0)
        def set_region(name,val):
            fields[:,idx[side+name]] += val*onside
        hip,knee = s[side+"UpperLeg"]
        _,ankle = s[side+"LowerLeg"]
        _,ball = s[side+"Foot"]
        k = joint_plane(p,hip,knee,ankle,.066)
        a = 1-smooth(.065,ankle[2]+.049,z)
        to = smooth(ball[1]-.034,ball[1]+.035,y)
        set_region("UpperLeg",leg*(1-k))
        set_region("LowerLeg",leg*k*(1-a))
        set_region("Foot",leg*k*a*(1-to))
        set_region("Toes",leg*k*a*to)
        sh,el = s[side+"UpperArm"]
        _,wr = s[side+"LowerArm"]
        _,hd = s[side+"Hand"]
        sh_dist = (p-sh)@unit(el-sh)
        sh_in = smooth(-.048,.068,sh_dist)
        elbow = joint_plane(p,sh,el,wr,.061)
        wrist = joint_plane(p,el,wr,hd,.032)
        set_region("Shoulder",axial*clav + region*(1-sh_in))
        arm = region*sh_in
        set_region("UpperArm",arm*(1-elbow))
        set_region("LowerArm",arm*elbow*(1-wrist))
        hand = arm*elbow*wrist
        hidx = np.where(onside&(hand>0))[0]
        hp = p[hidx]
        if len(hidx):
            finger_scores,proxes,splits = [], [], []
            for digit in DIGITS:
                fa,fb=s[side+digit+"Proximal"]
                _,fc=s[side+digit+"Distal"]
                finger_axis=unit(fc-fa)
                t=(hp-fa)@finger_axis
                dist = np.linalg.norm(hp-(fa+np.clip(t,0,np.linalg.norm(fc-fa))[:,None]*finger_axis),axis=1)
                finger_scores.append(-.5*(dist/.0040)**2)
                proxes.append(smooth(-.014,.017,t))
                splits.append(joint_plane(hp,fa,fb,fc,.013))
            logs=np.stack(finger_scores,axis=1)
            mix=np.exp(logs-logs.max(axis=1,keepdims=True))
            mix/=mix.sum(axis=1,keepdims=True)
            fweight=hand[hidx,None]*mix*np.stack(proxes,axis=1)
            fields[hidx,idx[side+"Hand"]] += hand[hidx]-fweight.sum(axis=1)
            for i,digit in enumerate(DIGITS):
                fields[hidx,idx[side+digit+"Proximal"]] += fweight[:,i]*(1-splits[i])
                fields[hidx,idx[side+digit+"Distal"]] += fweight[:,i]*splits[i]
        bust = np.exp(-.5*((x-sign*.063)/.045)**2-.5*((z-1.265)/.044)**2)*smooth(.018,.079,y)*.38
        bust *= onside
        support = fields[:,idx["Chest"]]+fields[:,idx["UpperChest"]]
        fields[:,idx["Bust_"+side[0]]] = support*bust
        for name in ("Chest","UpperChest"):
            fields[:,idx[name]] *= 1-bust
    return fields


def hair_weights(p,s,idx):
    fields = np.zeros((len(p),len(idx)))
    # Front fringe, forehead and temples are held by Head. The plume frees
    # behind the tie, then progressively hands ownership down the chain.
    z=p[:,2]; y=p[:,1]
    release = (1-smooth(1.592,1.656,z))*(1-smooth(-.106,-.055,y))
    release=np.maximum(release,1-smooth(1.42,1.49,z))
    fields[:,idx["Head"]]=1-release
    cuts = [s[f"Hair_Ponytail_{i:02d}"][0][2] for i in range(1,6)]
    for i in range(1,6):
        if i<5:
            t = 1-smooth(cuts[i]-.026,cuts[i]+.026,z)
            fields[:,idx[f"Hair_Ponytail_{i:02d}"]]=release*(1-t)
            release=release*t
        else:
            fields[:,idx[f"Hair_Ponytail_{i:02d}"]]=release
    return fields


def skirt_weights(p,s,idx):
    fields=np.zeros((len(p),len(idx)))
    cy=(s["Skirt_F_01"][0][1]+s["Skirt_B_01"][0][1])*.5
    angle=np.mod(np.arctan2(p[:,0],p[:,1]-cy),2*pi)*4/pi
    z=p[:,2]
    top,mid=s["Skirt_F_01"]
    free=1-smooth(top[2]-.086,top[2]-.012,z)
    distal=1-smooth(mid[2]-.042,mid[2]+.034,z)
    fields[:,idx["Hips"]]=1-free
    for i,sector in enumerate(SECTORS):
        delta=abs((angle-i+4)%8-4)
        share=np.maximum(0,1-delta)
        fields[:,idx[f"Skirt_{sector}_01"]]=free*(1-distal)*share
        fields[:,idx[f"Skirt_{sector}_02"]]=free*distal*share
    return fields


def build_rig(meshes):
    objs={o.name.removeprefix("Hero_"):o for o in meshes}
    points={k:coordinates(v) for k,v in objs.items()}
    arm,segments=fit_skeleton(objs,points)
    names=list(segments)
    idx={n:i for i,n in enumerate(names)}
    shell=("Body_Skin","Outer_Jacket","Boots_Accessories")
    order=list(shell)+["Hair","Pleated_Skirt"]
    coords=np.vstack([points[k] for k in order])
    offsets=np.cumsum([0]+[len(points[k]) for k in order])
    # A common vertex field across split seams also covers coincident vertices at
    # UV charts, mirrored normal splits and the attached skin-to-sleeve interface.
    _,first,inv=np.unique(np.round(coords,6),axis=0,return_index=True,return_inverse=True)
    pooled=coords[first]
    links=np.vstack([inv[mesh_edges(objs[k])+offsets[i]] for i,k in enumerate(shell)])
    field=anatomical_weights(pooled,links,segments,idx)
    hair_ids=inv[offsets[3]:offsets[4]]
    skirt_ids=inv[offsets[4]:]
    unique_hair=np.unique(hair_ids)
    unique_skirt=np.unique(skirt_ids)
    skin_ids=np.unique(inv[:offsets[3]])
    hairline=np.intersect1d(unique_hair,skin_ids)
    # The geometry pass has physically detached and backed the free plume.
    # Remaining identical hair/skin positions trace the scalp and face hairline.
    field[hairline]=0
    field[hairline,idx["Head"]]=1
    waist=np.intersect1d(unique_skirt,skin_ids)
    waist=waist[pooled[waist,2]>.991]
    field[waist]=0
    field[waist,idx["Hips"]]=1
    bypart={k:field[inv[offsets[i]:offsets[i+1]]] for i,k in enumerate(order)}
    bypart["Hair"]=hair_weights(points["Hair"],segments,idx)
    bypart["Hair"][np.isin(hair_ids,hairline)]=field[hair_ids[np.isin(hair_ids,hairline)]]
    bypart["Pleated_Skirt"]=skirt_weights(points["Pleated_Skirt"],segments,idx)
    bypart["Pleated_Skirt"][np.isin(skirt_ids,waist)]=field[skirt_ids[np.isin(skirt_ids,waist)]]
    stats={}
    for k,obj in objs.items():
        weights=np.maximum(bypart[k],0)
        ids=np.argsort(-weights,axis=1,kind="stable")[:,:4]
        values=np.take_along_axis(weights,ids,axis=1)
        values[values<.00005]=0
        sums=values.sum(axis=1)
        if not np.all(sums>.999e-1):
            raise ValueError(f"Unbound {k} vertices")
        values/=sums[:,None]
        groups={i:obj.vertex_groups.new(name=names[i]) for i in np.unique(ids[values>0])}
        for vertex,(bones,ws) in enumerate(zip(ids, values)):
            for b,w in zip(bones,ws):
                if w:
                    groups[b].add([vertex],float(w),"REPLACE")
        obj.parent=arm
        mod=obj.modifiers.new("Armature","ARMATURE")
        mod.object=arm
        mod.use_deform_preserve_volume=False  # Match actual glTF/Godot LBS during authoring.
        stats[k]={"groups":len(groups),"vertices":len(weights),"max_influences":int((values>0).sum(axis=1).max()),
                  "max_sum_error":float(np.max(abs(values.sum(axis=1)-1)))}
    return arm, {"bones":len(segments),"components":stats,
                 "joint_fit":"Bilateral body cross-sections, individually sliced digit centres, measured ponytail and radial skirt chains.",
                 "weights":"Welded multi-part surface field; constrained axilla graph relaxation, finite-width joint planes, local digit capsules, segregated cloth fields, top-four normalized LBS.",
                 "rest_segments_m":{k:[a.tolist(),b.tolist()] for k,(a,b) in segments.items()}}

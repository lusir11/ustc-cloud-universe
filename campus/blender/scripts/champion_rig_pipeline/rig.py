"""Fit and bind the production SkeletonProfileHumanoid to normalized modular meshes."""
from math import cos, pi, sin
import bpy
import numpy as np
from mathutils import Vector

from hands import DIGITS, fit_hand, unit

UP = (0, 0, 1)
FORWARD = (0, 1, 0)
SECTORS = ("F", "FR", "R", "BR", "B", "BL", "L", "FL")
SIDES = (("Left", -1), ("Right", 1))


def coordinates(obj):
    p = np.empty((len(obj.data.vertices), 3), dtype=np.float32)
    obj.data.vertices.foreach_get("co", p.ravel())
    return p.astype(float)


def triangles(obj, points):
    obj.data.calc_loop_triangles()
    f = np.empty((len(obj.data.loop_triangles), 3), dtype=np.int32)
    obj.data.loop_triangles.foreach_get("vertices", f.ravel())
    return points[f]


def center(p, lo=4, hi=96):
    return np.percentile(p, [lo, hi], axis=0).mean(axis=0)


def smooth(a, b, x):
    t = np.clip((x-a)/(b-a), 0, 1)
    return t*t*(3-2*t)


def band(points, z, h, half=.008):
    layer = points[abs(points[:,2]-z)<half*h]
    if len(layer) < 6:
        layer = points[np.argsort(abs(points[:,2]-z))[:16]]
    return layer


def centre_at(points, z, h):
    v = center(band(points,z,h))
    v[2] = z
    return v


def arm_envelope(tri, sign, wrist, shoulder, height):
    """Find real air gaps between the trunk and sleeve in horizontal triangle cuts."""
    tri = tri[(sign*tri[:,:,0]).max(axis=1)>0]
    depths = tri[:,:,2]
    lo,hi = depths.min(1),depths.max(1)
    hand_tip = depths[(tri[:,:,0]*sign).min(1) > .79 * abs(wrist[0])].min()
    stations, mids, gaps = [], [], []
    for z in np.linspace(hand_tip+.003*height, shoulder[2], 56):
        cut = (lo<z)&(hi>=z)
        d = depths[cut]-z
        x = tri[cut,:,0]*sign
        pos = d>=0
        lone = np.where((pos.sum(1)==1)[:,None],pos,~pos).argmax(1)
        row = np.arange(len(x))
        ends = []
        for j in ((lone+1)%3,(lone+2)%3):
            t = d[row,lone]/(d[row,lone]-d[row,j])
            ends.append(x[row,lone] + t*(x[row,j]-x[row,lone]))
        bounds = np.sort(np.stack(ends,axis=1),axis=1)
        bounds = bounds[np.argsort(bounds[:,0])]
        right = np.maximum.accumulate(bounds[:,1])
        gap = bounds[1:,0]-right[:-1]
        ids = np.flatnonzero((right[:-1]>.045*height)&(gap>.006*height))
        if not len(ids):
            continue
        i = ids[np.argmax(gap[ids])]
        if bounds[i+1,0]>.68*abs(shoulder[0]):
            stations.append(z)
            mids.append((bounds[i+1,0]+right[i])*.5)
            gaps.append(gap[i])
    if len(stations)<5:
        raise ValueError("Could not resolve torso/sleeve gap")
    end = stations[-1]
    heights = np.r_[stations,shoulder[2],shoulder[2]+.055*height]
    lines = np.r_[mids,abs(shoulder[0])*.87,abs(shoulder[0])]
    # Spread the socket weights along both banks of the fused axilla. Lock the free
    # sleeve and ribs only beyond this contact patch, where a section has a true gap.
    banks = np.r_[gaps,gaps[-1],gaps[-1]]*.45
    junction = smooth(end-.045*height,end+.040*height,heights)
    spans = (1-junction)*np.minimum(.018*height,banks)+junction*.086*height
    return heights, lines, spans, end, hand_tip


def fit_skeleton(objs, points, profile):
    h = profile.height
    shell_names = ("Body_Skin","Outer_Jacket","Boots_Accessories")
    if not profile.has_skirt:
        shell_names += ("Cloth_Trousers",)
    trunk = np.vstack([points["Body_Skin"],points["Outer_Jacket"]])
    shell = np.vstack([points[k] for k in shell_names])
    cloud = np.vstack(list(points.values()))
    tri = np.vstack([triangles(objs[k],points[k]) for k in shell_names])
    legs = shell[(abs(shell[:,0]) < .14*h) & (shell[:,2] < .64*h)]
    centerline = trunk[abs(trunk[:,0]) < .050*h]
    top_z = cloud[:,2].max()
    # Narrow neck between the sloping shoulder and jaw; obtain the skull base from its
    # rise in width. Hair is excluded so a low ponytail cannot shift the neck.
    neck_grid = np.linspace(.806*h, .916*h, 43)
    widths = np.array([np.percentile(abs(band(trunk,z,h,.005)[:,0]),91) for z in neck_grid])
    neck_i = int(np.argmin(np.convolve(np.pad(widths,2,mode="edge"),np.ones(5)/5,"valid")))
    neck_mid = neck_grid[neck_i]
    upper_grid = np.linspace(neck_mid-.109*h,neck_mid-.024*h,35)
    outer = np.array([np.percentile(abs(band(trunk,z,h,.007)[:,0]),97) for z in upper_grid])
    acromion = upper_grid[np.flatnonzero(outer >= min(.79*np.median(outer[:13]),.087*h))[-1]]
    shoulder_z = acromion-.016*h
    neck_z = neck_mid - .014*h
    skull_z = min(neck_mid + .026*h, top_z-.074*h)
    # Anatomical hip pivot sits above the leg bifurcation. Use actual trouser crotch
    # or reconstructed inner thighs and ignore skirts, coat panels and the hands.
    lower = points["Body_Skin"] if profile.has_skirt else points["Cloth_Trousers"]
    crotch_grid = np.linspace(.405*h,.575*h,67)
    crotch = next((z for z in crotch_grid
                   if np.percentile(abs(band(lower,z,h,.004)[:,0]),.6) < .001*h), .515*h)
    if profile.has_skirt:
        waist = np.quantile(points["Pleated_Skirt"][:,2],.97)
        hip_z = np.clip(waist-.047*h,.505*h,.58*h)
    else:
        hip_z = np.clip(crotch+.039*h,.505*h,.583*h)

    spine = []
    for z in (hip_z+.008*h, hip_z+.27*(neck_z-hip_z), hip_z+.53*(neck_z-hip_z),
              hip_z+.76*(neck_z-hip_z),neck_z,skull_z,top_z-.023*h):
        v = centre_at(centerline, z, h)
        v[0] = 0.
        spine.append(v)

    arm_data = bpy.data.armatures.new(profile.id + "_Skeleton")
    arm = bpy.data.objects.new("HeroArmature", arm_data)
    bpy.context.scene.collection.objects.link(arm)
    bpy.ops.object.select_all(action="DESELECT")
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    segments = {}

    def add(name, head, tail, parent=None, roll=FORWARD):
        head, tail = np.asarray(head,dtype=float), np.asarray(tail,dtype=float)
        bone = arm_data.edit_bones.new(name)
        bone.head, bone.tail = Vector(head), Vector(tail)
        if parent:
            bone.parent = arm_data.edit_bones[parent]
            bone.use_connect = bool(np.linalg.norm(segments[parent][1]-head) < 1e-6)
        bone.align_roll(Vector(roll))
        segments[name] = (head,tail)

    add("Root",(0,0,0),(0,0,.056*h))
    parent = "Root"
    for n,a,b in zip(("Hips","Spine","Chest","UpperChest","Neck","Head"),spine,spine[1:]):
        add(n,a,b,parent)
        parent = n

    hands, soles, envelopes = {}, {}, {}
    for side,sign in SIDES:
        leg = legs[sign*legs[:,0] > .004*h]
        # Locate the knee constriction between the thigh and the calf bulge, regularized
        # only within the anatomical range of the measured hip height.
        knee_grid = np.linspace(.51*hip_z,.625*hip_z,22)
        widths = [np.ptp(np.percentile(band(leg,z,h)[:,0],[5,95])) for z in knee_grid]
        knee_z = knee_grid[np.argmin(np.asarray(widths) + .36*abs(knee_grid-.563*hip_z))]
        knee = centre_at(leg, knee_z, h)
        hip_layer = band(lower[sign*lower[:,0] > .004*h], hip_z, h)
        hip = center(hip_layer)
        if profile.has_skirt:
            # The highest skin section may only contain a jacket/torso cap at the hip.
            thigh = centre_at(leg, hip_z-.050*h,h)
            hip[:2] = thigh[:2]
        hip[2] = hip_z
        shoe = points["Boots_Accessories"]
        shoe = shoe[(sign*shoe[:,0] > 0) & (shoe[:,2]<.18*h)]
        ankle_grid = np.linspace(.048*h,.079*h,17)
        ankle_widths = [np.ptp(np.percentile(band(leg,z,h)[:,0],[5,95])) for z in ankle_grid]
        ankle_z = ankle_grid[np.argmin(np.asarray(ankle_widths) + .25*abs(ankle_grid-.061*h))]
        ankle = centre_at(leg,ankle_z,h)
        foot = shoe[shoe[:,2] < ankle_z*.72]
        ymin, ymax = np.percentile(foot[:,1],[.5,99.5])
        length = ymax-ymin
        def foot_landmark(u):
            target = ymin + u*length
            patch = foot[abs(foot[:,1]-target)<.075*length]
            p = center(patch)
            p[1] = target
            p[2] = np.quantile(patch[:,2],.06) + .009*h
            return p
        heel,ball,toe = [foot_landmark(u) for u in (.06,.70,.965)]
        soles[side] = {"heel_m":heel.tolist(),"ball_m":ball.tolist(),"toe_m":toe.tolist(),
                       "sole_min_z_m":float(shoe[:,2].min()),
                       "sole_vertices":int((shoe[:,2]<shoe[:,2].min()+.004*h).sum())}
        knee[1] = max(knee[1],(hip[1]+ankle[1])*.5+.007*h)
        for n,a,b,p,roll in (("UpperLeg",hip,knee,"Hips",FORWARD),("LowerLeg",knee,ankle,side+"UpperLeg",FORWARD),
                             ("Foot",ankle,ball,side+"LowerLeg",UP),("Toes",ball,toe,side+"Foot",UP)):
            add(side+n,a,b,p,roll)
        wrist, knuckles, palm, fingers, hands[side] = fit_hand(tri, sign, h)
        q = band(trunk[sign*trunk[:,0] > 0],shoulder_z,h)
        edge = np.percentile(q[:,0]*sign,97)
        shoulder = center(q[(q[:,0]*sign>.67*edge)&(q[:,0]*sign<.95*edge)])
        shoulder[2] = shoulder_z
        envelopes[side] = arm_envelope(tri,sign,wrist,shoulder,h)
        heights, lines, spans, axilla, low = envelopes[side]
        elbow_z = wrist[2]+.491*(shoulder[2]-wrist[2])
        q = band(shell,elbow_z,h,.011)
        forearm_center = abs(shoulder[0]) + .51*(abs(wrist[0])-abs(shoulder[0]))
        q = q[q[:,0]*sign > max(np.interp(elbow_z,heights,lines),forearm_center-.050*h)]
        elbow = center(q)
        elbow[2] = elbow_z
        elbow[1] = min(elbow[1],(shoulder[1]+wrist[1])*.5-.006*h)
        collar = np.array([sign*.22*abs(shoulder[0]), spine[3][1], shoulder_z+.009*h])
        add(side+"Shoulder",collar,shoulder,"UpperChest")
        add(side+"UpperArm",shoulder,elbow,side+"Shoulder")
        add(side+"LowerArm",elbow,wrist,side+"UpperArm")
        add(side+"Hand",wrist,knuckles,side+"LowerArm",palm)
        for digit, chain in fingers.items():
            parent = side+"Hand"
            for suffix,a,b in zip(("Proximal","Intermediate","Distal"),chain,chain[1:]):
                name = side+digit+suffix
                add(name,a,b,parent,palm)
                parent = name
        if profile.has_bust:
            z = spine[2][2]+.28*(spine[3][2]-spine[2][2])
            q = band(trunk[(trunk[:,0]*sign>.019*h)&(trunk[:,0]*sign<.062*h)],z,h)
            front = q[q[:,1] >= np.quantile(q[:,1],.78)]
            tip = center(front)
            base = tip.copy()
            base[1] = spine[2][1]+.30*(tip[1]-spine[2][1])
            add("Bust_"+side[0],base,tip,"Chest",UP)

    if profile.has_ponytail:
        hair = points["Hair"]
        rear = hair[hair[:,1] < np.quantile(hair[:,1],.43)]
        bottom = np.quantile(rear[:,2],.012)
        tie = np.quantile(rear[:,2],.88)
        curve = []
        for z in np.linspace(tie,bottom,6):
            layer = band(rear,z,h,.013)
            v = center(layer[layer[:,1] <= np.quantile(layer[:,1],.72)])
            v[2] = z
            curve.append(v)
        for i,(a,b) in enumerate(zip(curve,curve[1:]),1):
            add(f"Hair_Ponytail_{i:02d}",a,b,"Head" if i==1 else f"Hair_Ponytail_{i-1:02d}")
    if profile.has_skirt:
        skirt = points["Pleated_Skirt"]
        waist, hem = np.percentile(skirt[:,2],[96,3])
        origin = center(skirt)[:2]
        d = skirt[:,:2]-origin
        for i,sector in enumerate(SECTORS):
            angle = 2*pi*i/8
            radial = np.array([sin(angle),cos(angle)])
            cosine = d@radial/np.maximum(np.linalg.norm(d,axis=1),1e-6)
            chain = []
            for t in (0,.48,1):
                z = waist+(hem-waist)*t
                ids = np.argsort(abs(skirt[:,2]-z)+.14*h*(1-cosine))[:40]
                radius = np.median(d[ids]@radial)-.003*h
                chain.append((*list(origin+radial*radius),z))
            k = "Skirt_"+sector+"_"
            add(k+"01",chain[0],chain[1],"Hips",(*radial,0))
            add(k+"02",chain[1],chain[2],k+"01",(*radial,0))
    bpy.ops.object.mode_set(mode="OBJECT")
    for bone in arm.pose.bones:
        bone.rotation_mode = "QUATERNION"
    return arm,segments,envelopes,{"finger_sections":hands,"foot_landmarks":soles}


def mesh_edges(obj):
    e = np.empty((len(obj.data.edges), 2), dtype=np.int32)
    obj.data.edges.foreach_get("vertices",e.ravel())
    return e


def joint_plane(p, prev, pivot, end, half_width):
    tangent = unit(unit(pivot-prev)+unit(end-pivot))
    return smooth(-half_width,half_width,(p-pivot)@tangent)


def relax_surface(field, p, edges, mask):
    a,b = edges.T
    w = 1/np.maximum(np.linalg.norm(p[a]-p[b],axis=1),.001)
    den = np.maximum(np.bincount(a,w,len(p))+np.bincount(b,w,len(p)),1.)
    prior = field.copy()
    for _ in range(80):
        avg = (np.bincount(a,w*field[b],len(p))+np.bincount(b,w*field[a],len(p)))/den
        field[mask] = .018*prior[mask]+.982*avg[mask]


def anatomical_weights(p, edges, s, idx, envelopes, profile):
    h = profile.height
    x,y,z = p.T
    ax = abs(x)
    fields = np.zeros((len(p),len(idx)))
    region = np.zeros(len(p))
    clavicle = np.zeros(len(p))
    relax_mask = np.zeros(len(p),dtype=bool)
    for side,sign in SIDES:
        heights,mid,span,end,hand_tip = envelopes[side]
        line = np.interp(z,heights,mid)
        span = np.interp(z,heights,span)
        shoulder = s[side+"UpperArm"][0]
        onside = x*sign>=0
        r = smooth(-span,span,ax-line) * smooth(hand_tip-.024*h,hand_tip-.008*h,z)
        r *= 1-smooth(shoulder[2]+.010*h,shoulder[2]+.055*h,z)
        region[onside] = r[onside]
        clav = smooth(.33*abs(shoulder[0]),abs(shoulder[0]),ax)
        clav *= smooth(shoulder[2]-.068*h,shoulder[2],z) * (1-smooth(shoulder[2]+.02*h,shoulder[2]+.056*h,z))
        clavicle[onside] = .87*clav[onside]
        relax_mask |= onside & (z < shoulder[2]+.032*h)
    relax_surface(region,p,edges,relax_mask & (region>.004) & (region<.996))
    hipheight = s["LeftUpperLeg"][0][2]
    leg = (1-smooth(hipheight-.044*h,hipheight+.044*h,z+.010*h*(1-smooth(.008*h,.05*h,ax))))*(1-region)
    if not profile.has_skirt:
        # A trouser crotch is one continuous panel. Fade leg ownership into the pelvis
        # before crossing the inseam, without introducing an opposite-side joint.
        loose_crotch = hipheight-.051*h
        leg = (1-smooth(loose_crotch-.054*h,loose_crotch+.052*h,z))*(1-region)
    axial = 1-region-leg
    torso = axial*(1-clavicle)
    chain = ("Hips","Spine","Chest","UpperChest","Neck","Head")
    remaining = np.ones(len(p))
    for first,second,width in zip(chain,chain[1:],(.032,.044,.040,.025,.018)):
        u = smooth(s[second][0][2]-width*h,s[second][0][2]+width*h,z)
        fields[:,idx[first]] += torso*remaining*(1-u)
        remaining *= u
    fields[:,idx["Head"]] += torso*remaining

    for side,sign in SIDES:
        onside = (x*sign>=0) if sign==1 else (x*sign>0)
        def assign(name, val):
            fields[:,idx[side+name]] += val*onside
        hip,knee = s[side+"UpperLeg"]
        _,ankle = s[side+"LowerLeg"]
        _,ball = s[side+"Foot"]
        k = joint_plane(p,hip,knee,ankle,.038*h)
        a = 1-smooth(ankle[2]-.019*h,ankle[2]+.028*h,z)
        to = smooth(ball[1]-.019*h,ball[1]+.020*h,y)
        assign("UpperLeg",leg*(1-k))
        assign("LowerLeg",leg*k*(1-a))
        assign("Foot",leg*k*a*(1-to))
        assign("Toes",leg*k*a*to)
        sh,el = s[side+"UpperArm"]
        _,wr = s[side+"LowerArm"]
        _,hd = s[side+"Hand"]
        into_arm = smooth(-.028*h,.040*h,(p-sh)@unit(el-sh))
        elbow = joint_plane(p,sh,el,wr,.036*h)
        wrist = joint_plane(p,el,wr,hd,.018*h)
        assign("Shoulder",axial*clavicle+region*(1-into_arm))
        arm = region*into_arm
        assign("UpperArm",arm*(1-elbow))
        assign("LowerArm",arm*elbow*(1-wrist))
        hand = arm*elbow*wrist
        ids = np.flatnonzero(onside & (hand>0))
        hp = p[ids]
        scores, roots, proximal, distal = [], [], [], []
        for digit in DIGITS:
            fa,fb = s[side+digit+"Proximal"]
            _,fc = s[side+digit+"Intermediate"]
            _,fd = s[side+digit+"Distal"]
            dist = np.full(len(hp),np.inf)
            for start,finish in ((fa,fb),(fb,fc),(fc,fd)):
                vec = finish-start
                depth = np.clip(((hp-start)@vec)/np.dot(vec,vec),0,1)
                dist = np.minimum(dist,np.linalg.norm(hp-(start+depth[:,None]*vec),axis=1))
            scores.append(-.5*(dist/(.00225*h))**2)
            roots.append(smooth(-.008*h,.009*h,(hp-fa)@unit(fb-fa)))
            proximal.append(joint_plane(hp,fa,fb,fc,.006*h))
            distal.append(joint_plane(hp,fb,fc,fd,.005*h))
        logs = np.stack(scores,axis=1)
        mix = np.exp(logs-logs.max(axis=1,keepdims=True))
        mix /= mix.sum(axis=1,keepdims=True)
        fw = hand[ids,None]*mix*np.stack(roots,axis=1)
        fields[ids,idx[side+"Hand"]] += hand[ids]-fw.sum(axis=1)
        for i,digit in enumerate(DIGITS):
            fields[ids,idx[side+digit+"Proximal"]] += fw[:,i]*(1-proximal[i])
            fields[ids,idx[side+digit+"Intermediate"]] += fw[:,i]*proximal[i]*(1-distal[i])
            fields[ids,idx[side+digit+"Distal"]] += fw[:,i]*proximal[i]*distal[i]
        if profile.has_bust:
            base,tip = s["Bust_"+side[0]]
            bust = np.exp(-.5*((x-tip[0])/(.027*h))**2-.5*((z-tip[2])/(.026*h))**2)
            bust *= smooth(base[1],tip[1],y)*.38*onside
            support = fields[:,idx["Chest"]]+fields[:,idx["UpperChest"]]
            fields[:,idx["Bust_"+side[0]]] = support*bust
            for name in ("Chest","UpperChest"):
                fields[:,idx[name]] *= 1-bust
    return fields


def hair_weights(p,s,idx):
    fields = np.zeros((len(p),len(idx)))
    fields[:,idx["Head"]] = 1.
    if "Hair_Ponytail_01" not in idx:
        return fields
    tie = s["Hair_Ponytail_01"][0]
    neck = s["Neck"][0]
    z,y = p[:,2],p[:,1]
    cuts = [s[f"Hair_Ponytail_{i:02d}"][0][2] for i in range(1,6)]
    length = tie[2]-s["Hair_Ponytail_05"][1][2]
    release = (1-smooth(tie[2]-.095*length,tie[2]+.035*length,z)) * (1-smooth(tie[1],.5*(tie[1]+neck[1]),y))
    release = np.maximum(release,1-smooth(neck[2],neck[2]+.12*length,z))
    fields[:,idx["Head"]] = 1-release
    for i in range(1,6):
        t = 1-smooth(cuts[i]-.044*length,cuts[i]+.044*length,z) if i<5 else 0
        fields[:,idx[f"Hair_Ponytail_{i:02d}"]] = release*(1-t)
        release *= t
    return fields


def skirt_weights(p,s,idx):
    fields = np.zeros((len(p),len(idx)))
    cy = (s["Skirt_F_01"][0][1]+s["Skirt_B_01"][0][1])*.5
    cx = (s["Skirt_R_01"][0][0]+s["Skirt_L_01"][0][0])*.5
    angle = np.mod(np.arctan2(p[:,0]-cx,p[:,1]-cy),2*pi)*4/pi
    top,mid = s["Skirt_F_01"]
    length = top[2]-s["Skirt_F_02"][1][2]
    z = p[:,2]
    free = 1-smooth(top[2]-.47*length,top[2]-.06*length,z)
    distal = 1-smooth(mid[2]-.21*length,mid[2]+.17*length,z)
    # The folded inner lining can approach the skirt axis, where the polar angle is
    # undefined. Support that lining on the pelvis; let the measured outer pleats swing.
    centered = p[:,:2]-np.percentile(p[:,:2],[5,95],axis=0).mean(0)
    radius = np.linalg.norm(centered/np.percentile(abs(centered),95,axis=0),axis=1)
    free *= smooth(.18,.87,radius)
    fields[:,idx["Hips"]] = 1-free
    for i,sector in enumerate(SECTORS):
        delta = abs((angle-i+4)%8-4)
        share = np.maximum(0,1-delta)
        fields[:,idx[f"Skirt_{sector}_01"]] = free*(1-distal)*share
        fields[:,idx[f"Skirt_{sector}_02"]] = free*distal*share
    return fields


def build_rig(meshes, profile):
    objs = {o.name.removeprefix("Hero_"):o for o in meshes}
    points = {k:coordinates(v) for k,v in objs.items()}
    arm,segments,envelopes,measured = fit_skeleton(objs,points,profile)
    names = list(segments)
    idx = {n:i for i,n in enumerate(names)}
    shell = ["Body_Skin","Outer_Jacket","Boots_Accessories"]
    if not profile.has_skirt:
        shell.append("Cloth_Trousers")
    order = shell+["Hair"]+(["Pleated_Skirt"] if profile.has_skirt else [])
    coords = np.vstack([points[k] for k in order])
    offsets = np.cumsum([0]+[len(points[k]) for k in order])
    _,first,inv = np.unique(np.round(coords,6),axis=0,return_index=True,return_inverse=True)
    pooled = coords[first]
    part_ids = {k:inv[offsets[i]:offsets[i+1]] for i,k in enumerate(order)}
    links = np.vstack([part_ids[k][mesh_edges(objs[k])] for k in shell])
    field = anatomical_weights(pooled,links,segments,idx,envelopes,profile)
    if profile.has_skirt:
        from config import read_json
        fit = read_json(profile.work/"geometry.json")["garment_fit"]
        body_ids = np.unique(part_ids["Body_Skin"])
        thigh = body_ids[abs(pooled[body_ids,0]) < .14*profile.height]
        start = fit["cut"]-.015*profile.height
        rise = fit["waist"]-fit["cut"]
        # A short reconstruction needs pelvis support under the pleats in Run.
        # A longer reconstruction must follow the femur through the forward stride.
        pelvis_share = .35-.30*smooth(.165,.20,rise/profile.height)
        blend = pelvis_share*smooth(start,start+.32*rise,pooled[thigh,2])
        for side,_ in SIDES:
            upper = idx[side+"UpperLeg"]
            shift = field[thigh,upper]*blend
            field[thigh,upper] -= shift
            field[thigh,idx["Hips"]] += shift
    else:
        from garment_weights import fit_inseam
        trouser_edges = part_ids["Cloth_Trousers"][mesh_edges(objs["Cloth_Trousers"])]
        measured["inseam_adjusted_vertices"] = fit_inseam(pooled,trouser_edges,field,idx,segments,profile.height)
    skin_ids = np.unique(np.concatenate([part_ids[k] for k in shell]))
    hair_ids = part_ids["Hair"]
    hairline = np.intersect1d(hair_ids,skin_ids)
    hairline = hairline[pooled[hairline,2] >= segments["Head"][0][2]+.004*profile.height]
    field[hairline] = 0
    field[hairline,idx["Head"]] = 1
    if profile.has_skirt:
        skirt_ids = part_ids["Pleated_Skirt"]
        waist = np.intersect1d(skirt_ids,skin_ids)
        belt_z = segments["Skirt_F_01"][0][2]
        belt_radius = max(abs(segments["Skirt_R_01"][0][0]),abs(segments["Skirt_L_01"][0][0]))
        waist = waist[(pooled[waist,2] >= belt_z-.025*profile.height)
                      & (pooled[waist,2] <= belt_z+.025*profile.height)
                      & (abs(pooled[waist,0]) <= belt_radius+.012*profile.height)]
        arm_indices = [idx[side+n] for side,_ in SIDES for n in ("Shoulder","UpperArm","LowerArm","Hand")]
        waist = waist[field[waist][:,arm_indices].sum(axis=1)<.015]
        field[waist] = 0
        field[waist,idx["Hips"]] = 1
    bypart = {k:field[part_ids[k]] for k in shell}
    if profile.has_skirt:
        marker = objs["Body_Skin"].data.attributes["champion_pelvis_lining"]
        lining = np.fromiter((i for i,item in enumerate(marker.data) if item.value),dtype=np.int32)
        bypart["Body_Skin"][lining] = 0
        bypart["Body_Skin"][lining,idx["Hips"]] = 1
        measured["pelvis_lining_vertices"] = len(lining)
    bypart["Hair"] = hair_weights(points["Hair"],segments,idx)
    shared = np.isin(hair_ids,hairline)
    bypart["Hair"][shared] = field[hair_ids[shared]]
    if profile.has_skirt:
        bypart["Pleated_Skirt"] = skirt_weights(points["Pleated_Skirt"],segments,idx)
        shared = np.isin(skirt_ids,waist)
        bypart["Pleated_Skirt"][shared] = field[skirt_ids[shared]]
    stats = {}
    finger_support = {n:0 for n in names if any(d in n for d in DIGITS)}
    for k,obj in objs.items():
        weights = np.maximum(bypart[k],0)
        ids = np.argsort(-weights,axis=1,kind="stable")[:,:4]
        values = np.take_along_axis(weights,ids,axis=1)
        values[values<.00005] = 0
        sums = values.sum(axis=1)
        if not np.all(np.isfinite(sums) & (sums>.09)):
            raise ValueError(f"Unbound {k} vertices")
        values /= sums[:,None]
        for name in finger_support:
            finger_support[name] += int(np.count_nonzero((ids==idx[name]) & (values>.05)))
        groups = {i:obj.vertex_groups.new(name=names[i]) for i in np.unique(ids[values>0])}
        for v,(bones,ws) in enumerate(zip(ids,values)):
            for b,w in zip(bones,ws):
                if w:
                    groups[b].add([v],float(w),"REPLACE")
        obj.parent = arm
        modifier = obj.modifiers.new("Armature","ARMATURE")
        modifier.object = arm
        modifier.use_deform_preserve_volume = False
        stats[k] = {"groups":len(groups),"vertices":len(weights),
                    "max_influences":int((values>0).sum(axis=1).max()),
                    "max_sum_error":float(np.max(abs(values.sum(axis=1)-1)))}
    if any(count==0 for count in finger_support.values()):
        raise ValueError(f"Fitted finger joint has no skin support: {finger_support}")
    return arm,dict(bones=len(segments),components=stats,finger_vertices_above_5pct=finger_support,**measured,
                    rest_segments_m={n:[a.tolist(),b.tolist()] for n,(a,b) in segments.items()})


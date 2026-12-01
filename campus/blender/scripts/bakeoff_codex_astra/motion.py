"""Quaternius humanoid FK retarget and per-sample boot-contact IK for Character 01."""
import json
import math
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector


LIBRARY = Path(__file__).resolve().parents[3] / "references/open_source_mocap/quaternius_ual/glTF/AnimationLibrary_Godot_Standard.gltf"
FPS = 192
SIDES = ("Left", "Right")
Z = Vector((0, 0, 1))
Y = Vector((0, 1, 0))
X = Vector((1, 0, 0))
IDENTITY = Quaternion()
# The library's +X is anatomical left and its +Z is forward, with glTF +Y up.
TO_BODY = Matrix(((-1, 0, 0), (0, 0, 1), (0, 1, 0))).to_quaternion()


class Library:
    def __init__(self):
        data = json.loads(LIBRARY.read_bytes())
        binary = (LIBRARY.parent / data["buffers"][0]["uri"]).read_bytes()
        self.nodes = data["nodes"]
        self.names = [n["name"] for n in self.nodes]
        self.indices = {name: i for i, name in enumerate(self.names)}
        self.parents = {}
        for i, node in enumerate(self.nodes):
            for child in node.get("children", ()):
                self.parents[child] = i
        self.order = []
        def visit(i):
            self.order.append(i)
            for child in self.nodes[i].get("children", ()):
                visit(child)
        visit(self.indices["Rig"])
        self.trans = [Vector(n.get("translation", (0, 0, 0))) for n in self.nodes]
        self.rots = [self.quat(n.get("rotation", (0, 0, 0, 1))) for n in self.nodes]
        def read(i):
            a = data["accessors"][i]
            v = data["bufferViews"][a["bufferView"]]
            dim = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}[a["type"]]
            assert a["componentType"] == 5126
            return np.ndarray((a["count"], dim), dtype="<f4", buffer=binary,
                              offset=v.get("byteOffset", 0) + a.get("byteOffset", 0),
                              strides=(v.get("byteStride", dim * 4), 4))
        self.animations = {}
        for a in data["animations"]:
            if a["name"] not in {"Idle_Loop","Walk_Loop","Sprint_Loop","Jump_Start","Jump_Loop"}:
                continue
            channels = []
            for ch in a["channels"]:
                node, kind = ch["target"]["node"], ch["target"]["path"]
                if kind == "scale":
                    continue
                s = a["samplers"][ch["sampler"]]
                times, values = read(s["input"])[:, 0], read(s["output"])
                channels.append((node, kind, times, values, s["interpolation"]))
            self.animations[a["name"]] = (float(max(x[2][-1] for x in channels)), channels)
        self.rest = self.pose(None, 0)

    @staticmethod
    def quat(v):
        return Quaternion((v[3], v[0], v[1], v[2])).normalized()

    def pose(self, name, phase):
        trans, rots = self.trans.copy(), self.rots.copy()
        if name:
            dur, channels = self.animations[name]
            t = phase * dur
            for node, kind, times, vals, interp in channels:
                k = int(np.clip(np.searchsorted(times, t, side="right") - 1, 0, len(times)-1))
                k2 = min(k+1, len(times)-1)
                alpha = 0 if k == k2 or interp == "STEP" else float((t-times[k])/(times[k2]-times[k]))
                if kind == "rotation":
                    rots[node] = self.quat(vals[k]).slerp(self.quat(vals[k2]), alpha)
                else:
                    trans[node] = Vector(vals[k]).lerp(Vector(vals[k2]), alpha)
        pos, rot = {}, {}
        for i in self.order:
            key = self.names[i]
            if i in self.parents:
                parent = self.names[self.parents[i]]
                pos[key] = pos[parent] + rot[parent] @ trans[i]
                rot[key] = rot[parent] @ rots[i]
            else:
                pos[key] = TO_BODY @ trans[i]
                rot[key] = TO_BODY @ rots[i]
        return pos, rot


def smooth(t):
    t = min(max(t, 0), 1)
    return t * t * (3 - 2*t)


def frame_quat(long_axis, across):
    y = long_axis.normalized()
    x = (across - y*y.dot(across)).normalized()
    return Matrix((x, y, x.cross(y))).transposed().to_quaternion()


class FK:
    """Compose desired armature-space transforms and record local pose quaternions."""
    def __init__(self, arm):
        self.bones = {b.name: b for b in arm.data.bones}
        self.rot = {n: b.matrix_local.to_quaternion() for n,b in self.bones.items()}
        self.pos = {n: b.head_local.copy() for n,b in self.bones.items()}
        self.parent = {n: b.parent.name if b.parent else None for n,b in self.bones.items()}
        self.delta = {}
        self.location = Vector((0,0,0))

    def solve(self, name, deform):
        self.delta[name] = deform.normalized()

    def deformation(self,n):
        if n in self.delta:
            return self.delta[n]
        return self.deformation(self.parent[n]) if self.parent[n] else IDENTITY

    def head(self, n):
        p = self.parent[n]
        loc = self.location if n == "Hips" else Vector((0,0,0))
        return loc + (self.head(p) + self.deformation(p) @ (self.pos[n]-self.pos[p]) if p else self.pos[n])

    def local(self, n):
        parent_d = self.deformation(self.parent[n]) if self.parent[n] else IDENTITY
        return self.rot[n].inverted() @ parent_d.inverted() @ self.deformation(n) @ self.rot[n]

    def aim(self, bone, rest_axis, direction, twist):
        swung = twist @ rest_axis
        self.solve(bone, swung.rotation_difference(direction) @ twist)


class Sole:
    def __init__(self, obj, side, fk):
        self.base = fk.pos[side+"Foot"]
        # Find tread support directly on the actual footwear in armature space.
        coords = np.array([v.co[:] for v in obj.data.vertices])
        sign = -1 if side == "Left" else 1
        self.verts = coords[(coords[:,0]*sign > 0) & (coords[:,2] < 0.14)] - np.array(self.base)
        self.verts = np.unique(self.verts, axis=0)

    def offset(self, theta):
        rel = self.verts
        z = math.sin(theta)*rel[:,1] + math.cos(theta)*rel[:,2]
        return float(z.min())

    def roll_shift(self, theta):
        # Integrate the no-slip condition d ankle_y / d angle = contact_z.
        # The minimum rotated support height is the exact lever arm for the active tread.
        n = max(1, math.ceil(abs(theta)/0.025))
        return sum(self.offset(theta*(k+0.5)/n) for k in range(n)) * theta/n


SPINE = {"Hips":"hips","Spine":"spine.001","Chest":"spine.002","UpperChest":"spine.003",
         "Neck":"neck","Head":"head"}


def arm_pose(fk, side, src, bind, clip, phase):
    p,q = src
    p0,r0 = bind
    suff = ".L" if side=="Left" else ".R"
    sign = -1 if side=="Left" else 1
    key = lambda n: "DEF-"+n+suff
    deform = lambda n: q[key(n)] @ r0[key(n)].inverted()
    fk.solve(side+"Shoulder", deform("shoulder"))
    arm_bones = [(side+"UpperArm",side+"LowerArm","upper_arm","forearm"),
                 (side+"LowerArm",side+"Hand","forearm","hand")]
    for bone, child, sb, sc in arm_bones:
        rest = fk.pos[child]-fk.pos[bone]
        source_axis = p0[key(sc)]-p0[key(sb)]
        # Calibrate the target A-pose to the mannequin's straight T-pose before transfer.
        d = deform(sb) @ rest.rotation_difference(source_axis)
        target = (p[key(sc)]-p[key(sb)]).normalized()
        endpoint = fk.head(bone) + target*rest.length
        if bone.endswith("LowerArm"):
            limit = .311 if clip in ("Idle","Walk") else .322
        else:
            limit = .209 if clip in ("Idle","Walk") else .221
        # The source mannequin has a much wider upper torso. Restore space for the
        # target's pleated hem, palm thickness and padded cuffs in pelvis coordinates.
        extra=max(0,limit-sign*(endpoint.x-fk.head("Hips").x))
        target=target*rest.length + X*(sign*extra*1.22)
        fk.aim(bone, rest, target, d)
    hand = side+"Hand"
    a, b = side+"IndexProximal", side+"LittleProximal"
    across = fk.pos[a]-fk.pos[b]
    knuckles = (fk.pos[a]+fk.pos[b])*0.5
    frame0 = frame_quat(knuckles-fk.pos[hand], across)
    i = p[key("f_index.01")]
    j = p[key("f_pinky.01")]
    frame1 = frame_quat((i+j)*0.5-p[key("hand")], i-j)
    fk.solve(hand, frame1 @ frame0.inverted())

    # Finger segment rolls come from the fitted palmar normal. Flexion follows the
    # source phalanges and adds a small progressive living-hand curl on distal digits.
    for index,(digit,sb) in enumerate((("Thumb","thumb"),("Index","f_index"),("Middle","f_middle"),
                                       ("Ring","f_ring"),("Little","f_pinky"))):
        palm = frame_quat((i+j)*0.5-p[key("hand")], i-j)
        palm0 = frame_quat((p0[key("f_index.01")]+p0[key("f_pinky.01")])*0.5-p0[key("hand")],
                           p0[key("f_index.01")]-p0[key("f_pinky.01")])
        dirs = [p[key(sb+".02")]-p[key(sb+".01")], p[key(sb+".03")]-p[key(sb+".02")]]
        reference = p0[key(sb+".02")]-p0[key(sb+".01")]
        source_bend = (palm @ palm0.inverted() @ reference).angle(dirs[0])
        middle_bend = dirs[0].angle(dirs[1])
        effort = {"Idle":0.06,"Walk":0.12,"Run":0.40,"Jump":0.11,"Fall":0.06}[clip]
        pulse = (0.5+0.5*math.sin(2*math.pi*phase+index*.24+sign*.5))
        amounts = (min(.61, source_bend*.39 + effort*.38 + index*.019 + .038*pulse),
                   min(.63, middle_bend*.36 + effort*.32 + index*.019 + .045*pulse))
        for seg,bend in zip(("Proximal","Distal"), amounts):
            n=side+digit+seg
            parent = fk.deformation(fk.parent[n])
            fk.solve(n, parent @ fk.rot[n] @ Quaternion(X,bend) @ fk.rot[n].inverted())


def gait_target(side, clip, phase, duration, source, bind, scale, sole, gait_ends):
    sf = ".L" if side=="Left" or clip in ("Walk","Run") else ".R"
    p,_ = source
    p0,_ = bind
    foot, toe="DEF-foot"+sf,"DEF-toe"+sf
    d = p[toe]-p[foot]
    d0 = p0[toe]-p0[foot]
    raw_pitch = math.atan2(d.z,d.y)-math.atan2(d0.z,d0.y)
    raw_pitch = max(-1.15,min(0.48,raw_pitch))
    base = sole.base.copy()
    if clip in ("Walk","Run"):
        ph=(phase+(0.5 if side=="Right" else 0.))%1
        walk=clip=="Walk"
        speed, span, heel, release = (4.6/1.95,.53,9,17) if walk else (5.4,.19,4,31)
        stride = speed*duration
        bias = -.015 if walk else -.067
        heel, release = math.radians(heel), math.radians(release)
        weight = ph/span
        contact = ph <= span+1e-9
        if contact:
            angle = heel*(1-smooth(weight/.20))-release*smooth((weight-.57)/.43)
            offset = bias+stride*(span*.5-ph)+sole.roll_shift(angle)
            height = 0.
        else:
            w=(ph-span)/(1-span)
            mix = smooth(min(w/.22,(1-w)/.22))
            angle = ((1-w)*(-release) + w*heel)*(1-mix) + raw_pitch*(.51 if walk else .92)*mix
            start=bias-stride*span*.5+sole.roll_shift(-release)
            end=bias+stride*span*.5+sole.roll_shift(heel)
            first,last=gait_ends[side]
            # Use the Quaternius swing timing in Y; match its position to each
            # planted boundary and join its tangents to the moving ground.
            reach=.91 if walk else .77
            raw = reach*scale*(p[foot].y-p0[foot].y) + (1-smooth(w))*(start-first) + smooth(w)*(end-last)
            locked = (start-stride*(ph-span)) if w<.5 else (end+stride*(1-ph))
            blend = smooth(min(w/.14,(1-w)/.14))
            offset=raw*blend+locked*(1-blend)
            rise = max(0,(p[foot].z-p0[foot].z)*scale)
            height = math.sin(math.pi*w)**1.15*((.012 if walk else .027) + rise*(.26 if walk else .64))
        base.y += offset
        base.z = .00055 + height - sole.offset(angle)
        return base, angle, bool(contact and .20-1e-8 <= weight <= .57+1e-8), contact
    if clip=="Idle":
        base.x += (p[foot].x-p0[foot].x)*scale*.46
        base.y += (p[foot].y-p0[foot].y)*scale*.38
        base.z = .00055-sole.offset(0.0)
        return base, 0., True, True
    base += (p[foot]-p0[foot])*scale
    if clip=="Jump":
        # Grounded pre-extension transitions into the authored airborne leg pose.
        mix = smooth((phase-.045)/.075)
        anchored = sole.base.copy()
        anchored.x += (p[foot].x-p0[foot].x)*scale*.46
        anchored.y += (p[foot].y-p0[foot].y)*scale*.38
        base.x = anchored.x*(1-mix)+base.x*mix
        base.y = anchored.y*(1-mix)+base.y*mix
        raw_pitch *= mix
        base.z = max(.00055-sole.offset(raw_pitch), base.z*mix + (.00055-sole.offset(raw_pitch))*(1-mix))
    base.z = max(base.z,.00055-sole.offset(raw_pitch))
    return base, raw_pitch, False, False


def leg_pose(fk, side, target, angle, src):
    thigh, shin, foot = [side+n for n in ("UpperLeg","LowerLeg","Foot")]
    knee0, hip0, ankle0 = fk.pos[shin], fk.pos[thigh], fk.pos[foot]
    a,b = (knee0-hip0).length, (ankle0-knee0).length
    h=fk.head(thigh)
    axis=(target-h).normalized()
    l=min((target-h).length,a+b-1.e-6)
    along = (a*a-b*b+l*l)/(2*l)
    # The source knee guides the pole on the target's sagittal plane.
    sp=src[0]; sf=".L" if side=="Left" else ".R"
    upper, lower, ankle = [sp["DEF-"+n+sf] for n in ("thigh","shin","foot")]
    sa=(ankle-upper).normalized()
    pole=lower-upper
    pole-=sa*pole.dot(sa)
    pole=Y.lerp(pole.normalized(),.72)
    pole=(pole-axis*pole.dot(axis)).normalized()
    k=h+axis*along + pole*math.sqrt(max(0.,a*a-along*along))
    fk.aim(thigh,knee0-hip0,k-h,IDENTITY)
    fk.aim(shin,ankle0-knee0,target-k,IDENTITY)
    q=Quaternion(X,angle)
    fk.solve(foot, q)
    fk.solve(side+"Toes",q)


def secondary_pose(fk, phase, history, clip):
    pelvis = fk.deformation("Hips")
    # Measure flexion in pelvis space so banking the hips cannot lift the opposite panel.
    axes = {}
    for side in SIDES:
        axis=fk.head(side+"LowerLeg")-fk.head(side+"UpperLeg")
        axes[side] = pelvis.inverted() @ axis.normalized()
    sagittal={}
    lateral={}
    for s in SIDES:
        axis=axes[s]
        rest=(fk.pos[s+"LowerLeg"]-fk.pos[s+"UpperLeg"]).normalized()
        sagittal[s]=math.atan2(axis.y,-axis.z)-math.atan2(rest.y,-rest.z)
        lateral[s]=math.asin(max(-1.,min(1.,axis.x)))-math.asin(max(-1.,min(1.,rest.x)))
    for label in ("F","FR","R","BR","B","BL","L","FL"):
        b1,b2 = [f"Skirt_{label}_{i:02}" for i in (1,2)]
        side="Left" if "L" in label else "Right"
        vals=list(sagittal.values())
        if label=="F":
            pitch=max(0,*vals)
        elif label=="B":
            pitch=min(0,*vals)
        elif "F" in label:
            pitch=max(0,sagittal[side],max(vals)*.35)
        elif "B" in label:
            pitch=min(0,sagittal[side],min(vals)*.35)
        else:
            pitch=sagittal[side]*.64
        # A thigh moves through the garment sagittally. Rotating diagonal panels
        # radially would pull the side hems into the hands and leave a gap ahead.
        roll=0 if label in ("F","B") else -lateral[side]*.65
        fk.solve(b1,pelvis @ Quaternion(Y,roll) @ Quaternion(X,pitch*.76))
        fk.solve(b2,pelvis @ Quaternion(Y,roll) @ Quaternion(X,pitch*.90))
    # Inertial follow-through from the authored trajectory at successively delayed
    # samples, plus a modest backward drag relative to the runner's acceleration.
    npresent = history[0]
    for i in range(1,6):
        name=f"Hair_Ponytail_{i:02}"
        past=history[i]
        head=fk.deformation("Head")
        dx,dy,dz=npresent-past
        lean = {"Idle":.006,"Walk":.023,"Run":.072,"Jump":.046,"Fall":.055}[clip]
        pitch = lean*i/5 + min(.10,max(-.10,(dy*1.0-dz*.57)))
        bank=min(.10,max(-.10,dx*1.2))
        # A downward chain rotates backward about negative X.
        fk.solve(name, head @ Quaternion(Y,bank) @ Quaternion(X,-pitch))


def add_action(arm, name, samples):
    a=bpy.data.actions.new(name)
    a.use_fake_user=True
    slot=a.slots.new(id_type='OBJECT',name=arm.name)
    strip=a.layers.new('Baked FK and contacts').strips.new(type='KEYFRAME')
    bag=strip.channelbag(slot,ensure=True)
    frames=np.arange(1,len(samples)+1,dtype=np.float32)
    def curves(path, values):
        coords=np.empty((len(values),2),dtype=np.float32)
        coords[:,0]=frames
        for i in range(values.shape[1]):
            curve=bag.fcurves.new(path,index=i)
            curve.keyframe_points.add(len(values))
            coords[:,1]=values[:,i]
            curve.keyframe_points.foreach_set('co',coords.ravel())
            for k in curve.keyframe_points:
                k.interpolation='LINEAR'
            curve.update()
    for n in samples[0][0]:
        quats=[]
        for rots,loc in samples:
            q=rots[n].copy()
            if quats and q.dot(quats[-1])<0:
                q.negate()
            quats.append(q)
        curves(arm.pose.bones[n].path_from_id('rotation_quaternion'),np.array(quats))
    curves(arm.pose.bones["Hips"].path_from_id('location'),np.array([s[1] for s in samples]))
    track=arm.animation_data.nla_tracks.new()
    track.name=name
    ns=track.strips.new(name,1,a)
    ns.action_slot=slot
    ns.extrapolation='NOTHING'
    return a


def build_motion(arm, meshes):
    lib=Library()
    boots=next(obj for obj in (meshes.values() if isinstance(meshes,dict) else meshes)
               if obj.name=="Hero_Boots_Accessories")
    binding=FK(arm)
    sole={s:Sole(boots,s,binding) for s in SIDES}
    source_leg=(lib.rest[0]["DEF-thigh.L"]-lib.rest[0]["DEF-shin.L"]).length + (lib.rest[0]["DEF-shin.L"]-lib.rest[0]["DEF-foot.L"]).length
    target_leg=(binding.pos["LeftUpperLeg"]-binding.pos["LeftLowerLeg"]).length + (binding.pos["LeftLowerLeg"]-binding.pos["LeftFoot"]).length
    scale=target_leg/source_leg
    scene=bpy.context.scene
    scene.render.fps=FPS
    scene.render.fps_base=1.0
    arm.animation_data_clear()
    arm.animation_data_create()
    for pb in arm.pose.bones:
        pb.matrix_basis=Matrix.Identity(4)
        pb.rotation_mode='QUATERNION'
    report=dict(source="Quaternius Universal Animation Library, Godot Standard glTF (CC0)",
                method="Absolute source FK in anatomical coordinates, wrist frame from MCP landmarks, calibrated arm swing and local digital flexion, two-link target leg IK, transported boot support, per-sector hip-relative thigh clearance and delayed ponytail response",
                fps=FPS,contact_frame_convention=f"zero-based inclusive frame indices at {FPS} fps; Blender keys start at 1",clips={})
    for clip,source,n in (("Idle","Idle_Loop",120),("Walk","Walk_Loop",32),
                          ("Run","Sprint_Loop",32),("Jump","Jump_Start",42),("Fall","Jump_Loop",120)):
        n*=FPS//48
        duration=n/FPS
        cyclic=clip!="Jump"
        poses=[]
        samples=[]
        gait_ends={}
        if clip in ("Walk","Run"):
            span=.53 if clip=="Walk" else .19
            for side in SIDES:
                k="DEF-foot.L"
                reach=.91 if clip=="Walk" else .77
                gait_ends[side]=[reach*scale*(lib.pose(source,u)[0][k].y-lib.rest[0][k].y)
                                 for u in (span,0.)]
        metadata={s:{"flat_frames":[],"contact_frames":[]} for s in SIDES}
        for f in range(n+1):
            phase=0 if cyclic and f==n else f/n
            source_phase = .028+.972*(.47*phase+.53*phase*phase) if clip=="Jump" else phase
            poses.append(lib.pose(source, source_phase))
        for f,src in enumerate(poses):
            phase=0. if cyclic and f==n else f/n
            fk=FK(arm)
            p,q=src
            p0,r0=lib.rest
            fk.location=(p["DEF-hips"]-p0["DEF-hips"])*scale
            for bone,sb in SPINE.items():
                k="DEF-"+sb
                fk.solve(bone, q[k] @ r0[k].inverted())
            targets={}
            drop=0
            for s in SIDES:
                # The source sprinter's right toe-off is about one source key late.
                # Mirror the sampled sagittal footprint clock for the repeated strides
                # while retaining both authored hip, knee-pole and upper-body tracks.
                foot_src=poses[0] if clip=="Idle" else src
                if s=="Right" and clip in ("Walk","Run"):
                    foot_src=poses[(f+n//2)%n]
                base,angle,flat,contact=gait_target(s,clip,phase,duration,foot_src,lib.rest,scale,sole[s],gait_ends)
                if flat:
                    metadata[s]["flat_frames"].append(f)
                if contact:
                    metadata[s]["contact_frames"].append(f)
                targets[s]=(base,angle)
                h=fk.head(s+"UpperLeg")
                lengths=sum((fk.pos[s+x]-fk.pos[s+y]).length for x,y in (("UpperLeg","LowerLeg"),("LowerLeg","Foot")))
                d=base-h
                # Preserve a small bend so the knee cannot flip at full extension.
                max_dz=math.sqrt(max(.01,(lengths*.988)**2-d.x**2-d.y**2))
                drop=min(drop,base.z+max_dz-h.z)
            fk.location.z+=drop
            for s in SIDES:
                leg_pose(fk,s,*targets[s],src)
                arm_pose(fk,s,src,lib.rest,clip,phase)
            def at(delayed):
                t=f-delayed
                return poses[t%n if cyclic else max(0,t)][0]["DEF-head"]
            secondary_pose(fk,phase,[at(i*(FPS//48)) for i in range(6)],clip)
            samples.append(({k:fk.local(k) for k in fk.delta}, fk.rot["Hips"].inverted() @ fk.location))
        if cyclic:
            samples[-1]=samples[0]
        add_action(arm,clip,samples)
        report["clips"][clip]=dict(source_clip=source,source_seconds=lib.animations[source][0],
                                   duration_seconds=duration,keyed_frames=n+1,cyclic=cyclic,
                                   travel_mps={"Walk":4.6/1.95,"Run":5.4}.get(clip,0.),
                                   stance=metadata)
        print(f"[Motion] {clip} <- {source}, {n+1} anatomical/boot/contact evaluations",flush=True)
    scene.frame_start,scene.frame_end=1,int(FPS*2.5)+1
    scene.frame_set(1)
    return report

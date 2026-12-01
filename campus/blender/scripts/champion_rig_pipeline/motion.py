"""Quaternius FK retarget, fitted campus idle, and footwear support IK."""
import json
import math
from copy import copy
from pathlib import Path

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector


LIBRARY = Path(__file__).resolve().parents[3] / "references/open_source_mocap/quaternius_ual/glTF/AnimationLibrary_Godot_Standard.gltf"
# Rolling toe-off changes the active support vertex on lug soles and narrow
# heels. Dense IK keys keep interpolated (between-key) contact within tolerance.
FPS = 384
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
            if a["name"] not in {"Idle_Loop", "Walk_Loop", "Walk_Formal_Loop", "Sprint_Loop",
                                 "Jog_Fwd_Loop", "Jump_Start", "Jump_Loop"}:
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
        # Include the whole shoe up to just above the fitted ankle. This covers
        # both the heel post and the ball on heels, as well as thick boot treads.
        foot = coords[coords[:,0]*sign > 0]
        ground = float(foot[:,2].min())
        foot = foot[foot[:,2] <= ground + 1.4 * (self.base.z-ground)]
        tread = foot[foot[:,2] <= ground + .005]
        self.center_x = float((tread[:,0].min() + tread[:,0].max()) * .5)
        self.verts = foot - np.array(self.base)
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


def arm_clearances(fk, side, style):
    """Natural elbow and wrist tracks relative to the shoulder, before cloth fitting."""
    shoulder = abs(fk.pos[side+"UpperArm"].x-fk.pos["Hips"].x)
    slack = 1. - style.elbow_tuck
    return shoulder + .009 + .045*slack, shoulder + .004 + .025*slack


def arm_pose(fk, side, src, bind, clip, phase, clearance, style, outward=0.):
    p, q = src
    p0, r0 = bind
    sign = -1 if side == "Left" else 1
    suffix = ".L" if side == "Left" else ".R"
    def key(bone):
        return "DEF-" + bone + suffix

    shoulder = side+"Shoulder"
    chest_source = q["DEF-spine.003"] @ r0["DEF-spine.003"].inverted()
    clavicle = q[key("shoulder")] @ r0[key("shoulder")].inverted()
    fk.solve(shoulder, fk.deformation(fk.parent[shoulder]) @
             IDENTITY.slerp(chest_source.inverted() @ clavicle, style.shoulder_damp))
    upper, lower, hand = [side+n for n in ("UpperArm","LowerArm","Hand")]
    upper_src = p[key("forearm")]-p[key("upper_arm")]
    lower_src = p[key("hand")]-p[key("forearm")]
    # Elevations are measured forward from vertical. Keep the gesture in the
    # sagittal plane and retain the jog's changing elbow flexion through the pump.
    upper_deg = math.degrees(math.atan2(upper_src.y,-upper_src.z))
    lower_deg = math.degrees(math.atan2(lower_src.y,-lower_src.z))
    scale = style.arm_swing_scale
    if clip == "Run":
        bend = 84 + .28*scale*(lower_deg-upper_deg-85)
        upper_deg = -14 + .69*scale*(upper_deg+36)
        lower_deg = upper_deg+bend
    elif clip == "Walk":
        lead = math.cos(2*math.pi*phase) * sign
        upper_deg = -5 + scale*(.7*(upper_deg+12)+10*lead)
        lower_deg = 8 + scale*(.65*(lower_deg-14)+10*lead)
    elif clip == "Idle":
        # A hand draped just ahead of a flared side seam hangs closer to the hip.
        upper_deg = -4 + 10*(1.-scale) + (upper_deg+11)*.30
        lower_deg = 10 + 24*(1.-scale) + (lower_deg-18)*.34
    else:
        # The library throws the right arm behind the back. Preserve its timing
        # while gathering the hands toward the waist in the middle of the leap.
        upper_deg = 2 + (12+9*scale)*math.tanh((upper_deg+8)/53.)
        gather = math.sin(math.pi*phase) if clip=="Jump" else .68
        source_bend = math.degrees(upper_src.angle(lower_src))
        bend = 40 + 8*scale + 10*math.tanh((source_bend-60)/35.) + 12*gather
        lower_deg = upper_deg+bend

    # Match the signed fingertip direction and thumb side to a softly extended
    # palm. Rotating the forearm with the palm shares pronation across the cuff.
    a, b = side+"IndexProximal", side+"LittleProximal"
    across = fk.pos[a]-fk.pos[b]
    palm_rest = frame_quat((fk.pos[a]+fk.pos[b])*.5-fk.pos[hand], across)
    wrist_pitch = math.radians(lower_deg*(.80 if clip=="Run" else .67)-3.)
    wrist = Quaternion(X,wrist_pitch)
    palm_axis = (wrist @ -Z) + X*(sign*-.035)
    palm_pose = frame_quat(palm_axis,wrist @ Y)
    hand_rotation = palm_pose @ palm_rest.inverted()
    for i,(bone,child,angle) in enumerate(((upper,lower,upper_deg),(lower,hand,lower_deg))):
        rest = fk.pos[child]-fk.pos[bone]
        width = clearance[i]+outward*(.29 if i==0 else 1.)
        dx = fk.head("Hips").x + sign*width - fk.head(bone).x
        sagittal = math.sqrt(max(.0001,rest.length_squared-dx*dx))
        direction = (Quaternion(X,math.radians(angle)) @ -Z)*sagittal + X*dx
        if i==0:
            swing = rest.rotation_difference(direction)
            fk.solve(bone,swing)
        else:
            fk.aim(bone,rest,direction,hand_rotation)
    fk.solve(hand,hand_rotation)

    i, j = p[key("f_index.01")], p[key("f_pinky.01")]
    i0, j0 = p0[key("f_index.01")], p0[key("f_pinky.01")]
    palm = frame_quat((i+j)*.5-p[key("hand")], i-j)
    source_rest = frame_quat((i0+j0)*.5-p0[key("hand")], i0-j0)
    for index,(digit,sb) in enumerate((("Thumb","thumb"),("Index","f_index"),("Middle","f_middle"),
                                       ("Ring","f_ring"),("Little","f_pinky"))):
        v1 = p[key(sb+".02")]-p[key(sb+".01")]
        v2 = p[key(sb+".03")]-p[key(sb+".02")]
        reference = p0[key(sb+".02")]-p0[key(sb+".01")]
        bend = (palm @ source_rest.inverted() @ reference).angle(v1)
        effort = {"Idle":.015,"Walk":.025,"Run":.075,"Jump":.13,"Fall":.12}[clip]
        pulse = .5+.5*math.sin(2*math.pi*phase+index*.24+sign*.5)
        proximal = style.hand_curl*min(.37,.035+bend*.23+effort+index*.023+.025*pulse)
        middle = style.hand_curl*min(.39,.045+v1.angle(v2)*.21+effort+index*.025+.035*pulse)
        for seg,flex in (("Proximal",proximal),("Intermediate",middle),("Distal",middle*.63)):
            name = side+digit+seg
            parent = fk.deformation(fk.parent[name])
            fk.solve(name,parent @ fk.rot[name] @ Quaternion(X,flex) @ fk.rot[name].inverted())



def gait_target(side, clip, phase, source, bind, scale, sole, planted, style, gait):
    if clip=="Idle":
        return planted, 0., True, True
    sign = -1 if side=="Left" else 1
    sf = ".L" if side=="Left" or clip in ("Walk","Run") else ".R"
    p,_ = source
    p0,_ = bind
    foot, toe="DEF-foot"+sf,"DEF-toe"+sf
    d = p[toe]-p[foot]
    d0 = p0[toe]-p0[foot]
    raw_pitch = math.atan2(d.z,d.y)-math.atan2(d0.z,d0.y)
    raw_pitch = max(-1.15,min(0.48,raw_pitch))
    base = planted.copy()
    if clip in ("Walk","Run"):
        ph=(phase+(0.5 if side=="Right" else 0.))%1
        walk=clip=="Walk"
        span,stride,reach,first,last = gait
        track = style.walk_track_x if walk else style.run_track_x
        # The anchor measures the tread, including the lateral ankle-to-heel
        # offset on a fitted boot. Keep the support line fixed while it bears weight.
        base.x += sign*(track-style.idle_width)*.5
        bias = -.008 if walk else -.022
        heel = math.radians(8 if walk else 5)*style.heel_pitch_scale
        release = math.radians(16 if walk else 24)*style.heel_pitch_scale
        weight = ph/span
        contact = ph <= span+1e-9
        if contact:
            angle = heel*(1-smooth(weight/.20))-release*smooth((weight-.57)/.43)
            offset = bias+stride*(span*.5-ph)+sole.roll_shift(angle)
            height = 0.
        else:
            w=(ph-span)/(1-span)
            mix = smooth(min(w/.22,(1-w)/.22))
            angle = ((1-w)*(-release) + w*heel)*(1-mix) + raw_pitch*(.50 if walk else .62)*style.heel_pitch_scale*mix
            start=bias-stride*span*.5+sole.roll_shift(-release)
            end=bias+stride*span*.5+sole.roll_shift(heel)
            # Use the Quaternius swing timing in Y; match its position to each
            # planted boundary and join its tangents to the moving ground.
            raw = reach*scale*(p[foot].y-p0[foot].y) + (1-smooth(w))*(start-first) + smooth(w)*(end-last)
            locked = (start-stride*(ph-span)) if w<.5 else (end+stride*(1-ph))
            blend = smooth(min(w/.14,(1-w)/.14))
            offset=raw*blend+locked*(1-blend)
            rise = max(0,(p[foot].z-p0[foot].z)*scale)
            lift = style.walk_lift_scale if walk else style.run_lift_scale
            height = math.sin(math.pi*w)**1.15*((.012 if walk else .022) + rise*(.28 if walk else .50))*lift
        base.y = sole.base.y + offset
        base.z = .00055 + height - sole.offset(angle)
        return base, angle, bool(contact and .20-1e-8 <= weight <= .57+1e-8), contact
    jump = clip=="Jump"
    spread = style.jump_spread_x if jump else style.fall_spread_x
    tuck = style.jump_lift_scale if jump else style.fall_tuck_scale
    delta = (p[foot]-p0[foot])*scale
    # Scale the whole source track about the body's midline. Scaling only the
    # displacement from the boot's bind stance would retain the mannequin's width.
    base.x -= sign*style.idle_width*.5
    base.x += (p[foot].x-p["DEF-hips"].x)*scale*spread
    base.y += delta.y*(.46 + .35*spread)
    raw_pitch *= style.heel_pitch_scale*(.50+.30*spread)
    lift = max(0., delta.z)*tuck
    if clip=="Jump":
        # Keep the source's leading knee, then return both feet to the same
        # supports on recovery. The shared arc carries pelvis and treads together.
        release, landing = (.085,.965) if side=="Left" else (.16,.91)
        flight = smooth((phase-release)/.07)*smooth((landing-phase)/.11)
        base = planted.lerp(base,flight)
        raw_pitch *= flight
        base.z = .00055-sole.offset(raw_pitch) + flight*(lift + jump_arc(phase,style))
        return base, raw_pitch, flight==0., flight==0.
    base.z = .032-sole.offset(raw_pitch)+lift
    return base, raw_pitch, False, False


def jump_arc(phase, style):
    airborne = min(1.,max(0.,(phase-.16)/.75))
    return (.065+.26*style.jump_lift_scale)*math.sin(math.pi*airborne)**2


def leg_pose(fk, side, target, angle, src, style):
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
    pole=Y.lerp(pole.normalized(),.48*style.jump_spread_x)
    pole=(pole-axis*pole.dot(axis)).normalized()
    k=h+axis*along + pole*math.sqrt(max(0.,a*a-along*along))
    fk.aim(thigh,knee0-hip0,k-h,IDENTITY)
    fk.aim(shin,ankle0-knee0,target-k,IDENTITY)
    q=Quaternion(X,angle)
    fk.solve(foot, q)
    fk.solve(side+"Toes",q)


def idle_pelvis(fk, targets, phase, style):
    """Solve pelvis elevation and bank from the two desired knee flexion angles."""
    wave = math.sin(2*math.pi*phase)
    fk.location.x = .20*style.hip_sway_m*wave
    fk.location.y *= .10
    for _ in range(2):
        corrections = []
        for side, sign in (("Left",-1),("Right",1)):
            hip,knee,ankle = [fk.pos[side+n] for n in ("UpperLeg","LowerLeg","Foot")]
            a,b = (hip-knee).length,(ankle-knee).length
            flexion = style.idle_knee_deg + sign*(.65+.65*wave)
            length2 = a*a+b*b+2*a*b*math.cos(math.radians(flexion))
            head = fk.head(side+"UpperLeg")
            delta = targets[side][0]-head
            rise = math.sqrt(max(0,length2-delta.x**2-delta.y**2))
            corrections.append(delta.z+rise)
        spread = fk.head("RightUpperLeg").x-fk.head("LeftUpperLeg").x
        bank = math.atan2(corrections[0]-corrections[1],spread)
        fk.solve("Hips", Quaternion(Y,bank) @ fk.deformation("Hips"))
        fk.location.z += sum(corrections)*.5


class SkinPatch:
    """The same predominantly hand-weighted triangles tested by the exported-asset audit."""
    def __init__(self, obj, accept):
        names = [g.name for g in obj.vertex_groups]
        coords, dominant, influences = [], [], {}
        remap = np.full(len(obj.data.vertices),-1,dtype=int)
        for vertex in obj.data.vertices:
            links = vertex.groups
            bone = names[max(links,key=lambda g:g.weight).group]
            if not accept(bone):
                continue
            index = len(coords)
            remap[vertex.index] = index
            coords.append(vertex.co[:])
            dominant.append(bone)
            for group in links:
                if group.weight:
                    influences.setdefault(names[group.group],[]).append((index,group.weight))
        self.coords = np.asarray(coords,np.float32)
        self.influences = {}
        for bone,links in influences.items():
            indices = np.array([i for i,w in links])
            weights = np.array([w for i,w in links],np.float32)[:,None]
            self.influences[bone] = indices, weights, self.coords[indices]*weights
        obj.data.calc_loop_triangles()
        tris = np.empty((len(obj.data.loop_triangles),3),np.int32)
        obj.data.loop_triangles.foreach_get("vertices",tris.ravel())
        tris = remap[tris]
        self.faces = tris[(tris>=0).all(1)]
        self.bind_centers = self.coords[self.faces].mean(axis=1)
        arms = np.array([bone.endswith(("Arm","Hand","Shoulder")) or any(d in bone for d in
                        ("Thumb","Index","Middle","Ring","Little")) for bone in dominant])
        self.sleeve = arms[self.faces].any(axis=1)
        self.jacket = obj.name=="Hero_Outer_Jacket"

    def pose(self, fk):
        out = np.zeros_like(self.coords)
        for bone,(indices,weight,weighted) in self.influences.items():
            rotation = fk.deformation(bone)
            offset = np.asarray(fk.head(bone)-rotation @ fk.pos[bone],np.float32)
            out[indices] += weighted @ np.asarray(rotation.to_matrix(),np.float32).T + weight*offset
        return out


def triangle_tree(triangles):
    from mathutils.bvhtree import BVHTree
    return BVHTree.FromPolygons(triangles.reshape(-1,3).tolist(),
                                np.arange(triangles.size//3).reshape(-1,3).tolist(),all_triangles=True)


class HandClearance:
    def __init__(self, meshes):
        body = next(obj for obj in meshes if obj.name=="Hero_Body_Skin")
        self.garments = [SkinPatch(obj,lambda bone:True) for obj in meshes
                         if obj.name in ("Hero_Pleated_Skirt","Hero_Outer_Jacket","Hero_Cloth_Trousers")]
        digits = ("Hand","Thumb","Index","Middle","Ring","Little")
        self.hands = {side:SkinPatch(body,lambda bone:bone.startswith(tuple(side+d for d in digits)))
                      for side in SIDES}

    def correction(self, fk, side, surfaces):
        """Measure lateral clearance on each actual palm/fingertip slice of the posed outfit."""
        sign = -1 if side=="Left" else 1
        patch = self.hands[side]
        points = patch.pose(fk)
        hand_tri = points[patch.faces]
        hand_bvh = triangle_tree(hand_tri)
        hmin,hmax = points.min(axis=0),points.max(axis=0)
        shift = 0.
        for garment,tri,low,high in surfaces:
            # Only faces in the hand's sagittal & vertical interval can obstruct
            # a lateral fit. Keep triangles spanning the interval, including folds.
            limb_side = (high[:,0]>0) if sign>0 else (low[:,0]<0)
            nearby = np.flatnonzero(limb_side & (high[:,1:]>=hmin[1:]-.008).all(1) &
                                    (low[:,1:]<=hmax[1:]+.008).all(1))
            if not len(nearby):
                continue
            faces = tri[nearby]
            bvh = triangle_tree(faces)
            pairs = np.asarray(hand_bvh.overlap(bvh),dtype=int)
            if len(pairs):
                hand_i,cloth_i = pairs.T
                cloth_i = nearby[cloth_i]
                if garment.jacket:
                    sewn = np.linalg.norm(patch.bind_centers[hand_i]-garment.bind_centers[cloth_i],axis=1)<=.020
                    cloth_i = cloth_i[~sewn]
                    hand_i = hand_i[~sewn]
                if len(hand_i):
                    edge = (sign*tri[cloth_i,:,0]).max(axis=1) - (sign*hand_tri[hand_i,:,0]).min(axis=1)
                    # Edges on opposite sides of a long triangle seldom coincide
                    # at the same Y/Z. The ray fit below refines the estimate.
                    shift = max(shift,min(.012,float(edge.max())+.005))
            panels = nearby[~garment.sleeve[nearby]]
            if not len(panels):
                continue
            if len(panels)!=len(nearby):
                bvh = triangle_tree(tri[panels])
            # Cast from outside back onto the wrapper on each unique hand vertex's
            # Y/Z line. This detects even a digit already fully inside the garment.
            samples = points[(sign*points[:,0]) < (sign*tri[panels,:,0]).max()+.007]
            for x,y,z in samples:
                hit,_,_,_ = bvh.ray_cast((sign*1.,float(y),float(z)),(-sign,0.,0.),1.)
                if hit is not None:
                    shift = max(shift,sign*(hit.x-float(x))+.006)
        return shift

    def fit(self, snapshots, poses, bind, clearance, style, clip, cyclic):
        """Fit at 48 Hz (96 Hz in takeoff), then ease each correction into adjacent dense keys."""
        last = len(snapshots)-1
        step = FPS//(96 if clip=="Jump" else 48)
        keys = np.unique(np.append(np.arange(0,last,step),last))
        offsets = np.zeros((len(keys),2))
        for i,frame in enumerate(keys):
            if cyclic and frame==last:
                offsets[i] = offsets[0]
                continue
            fk = snapshots[frame]
            for _ in range(4):
                surfaces = []
                for garment in self.garments:
                    triangles = garment.pose(fk)[garment.faces]
                    surfaces.append((garment,triangles,triangles.min(axis=1),triangles.max(axis=1)))
                corrections = [self.correction(fk,side,surfaces) for side in SIDES]
                if max(corrections)<.001:
                    break
                for j,(side,delta) in enumerate(zip(SIDES,corrections)):
                    if delta>=.001:
                        offsets[i,j] += delta
                        arm_pose(fk,side,poses[frame],bind,clip,frame/last,clearance[side],style,offsets[i,j])
        # Rise early and settle late around a pleat to avoid an isolated wrist twitch.
        eased = offsets.copy()
        for i,frame in enumerate(keys):
            distance = abs(keys-frame)
            if cyclic:
                distance = np.minimum(distance,last-distance)
            blend = np.clip(1-distance/(.075*FPS),0.,1.)
            eased[i] = np.max(offsets*(blend*blend*(3-2*blend))[:,None],axis=0)
        dense = [np.interp(np.arange(last+1),keys,eased[:,j]) for j in range(2)]
        for frame,fk in enumerate(snapshots):
            phase = 0. if cyclic and frame==last else frame/last
            for j,side in enumerate(SIDES):
                if dense[j][frame]>0:
                    arm_pose(fk,side,poses[frame],bind,clip,phase,clearance[side],style,dense[j][frame])
        return {side:round(float(eased[:,j].max()),5) for j,side in enumerate(SIDES)}



def spine_pose(fk, src, rest, clip, phase, style):
    """Preserve the gait's counter-rotation and fit the torso lean to this rig."""
    source_axis = src[0]["DEF-neck"] - src[0]["DEF-hips"]
    source_lean = math.atan2(source_axis.y, source_axis.z)
    pitch = style.spine_pitch_scale
    rad = math.radians
    if clip == "Run":
        # Even the light jog source leans about 23 degrees. Keep the small
        # recoil at each strike around this character's authored inclination.
        lean = rad(style.run_lean_deg) + rad(1.4)*math.tanh((source_lean-rad(23))*pitch/rad(1.4))
    elif clip == "Walk":
        lean = source_lean * pitch * .70
    elif clip == "Idle":
        lean = source_lean * pitch * .16
    else:
        lean = rad(1.) + rad(6.) * math.tanh(source_lean * pitch / rad(6.))

    breath = rad(style.breath_deg)*math.sin(math.tau*phase) if clip == "Idle" else 0.
    for bone,sb in SPINE.items():
        k="DEF-"+sb
        x,y,z = (src[1][k] @ rest[1][k].inverted()).to_euler("XYZ")
        gaze = bone in ("Neck","Head")
        x = rad(16)*math.tanh(x/rad(16)) * pitch * (.32 if gaze else 1.)
        y = rad(12)*math.tanh(y/rad(12)) * style.spine_yaw_scale * (.45 if gaze else .80)
        z = rad(22)*math.tanh(z/rad(22)) * style.spine_yaw_scale * (.65 if gaze else 1.)
        if bone in ("Chest","UpperChest"):
            x += breath
        fk.solve(bone, Euler((x,y,z),"XYZ").to_quaternion())

    axis = fk.head("Neck") - fk.head("Hips")
    correction = Quaternion(X, math.atan2(axis.y,axis.z) - lean)
    for bone in ("Hips","Spine","Chest","UpperChest"):
        fk.solve(bone, correction @ fk.deformation(bone))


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
        if b1 not in fk.bones:
            continue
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
        if name not in fk.bones:
            break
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


def build_motion(arm, meshes, profile):
    lib=Library()
    meshes = list(meshes.values()) if isinstance(meshes,dict) else list(meshes)
    boots=next(obj for obj in meshes if obj.name=="Hero_Boots_Accessories")
    binding=FK(arm)
    sole={s:Sole(boots,s,binding) for s in SIDES}
    source_leg=(lib.rest[0]["DEF-thigh.L"]-lib.rest[0]["DEF-shin.L"]).length + (lib.rest[0]["DEF-shin.L"]-lib.rest[0]["DEF-foot.L"]).length
    target_leg=(binding.pos["LeftUpperLeg"]-binding.pos["LeftLowerLeg"]).length + (binding.pos["LeftLowerLeg"]-binding.pos["LeftFoot"]).length
    scale=target_leg/source_leg
    style = profile.motion
    stance = style.idle_width
    anchors, clearance = {}, {}
    for side,sign in (("Left",-1),("Right",1)):
        support = sole[side]
        position = support.base.copy()
        position.x += binding.pos["Hips"].x+sign*stance*.5-support.center_x
        position.y += sign * style.idle_stagger*.5
        position.z = .00055-support.offset(0)
        anchors[side] = position
        clearance[side] = arm_clearances(binding,side,style)
    outfit = HandClearance(meshes)
    scene=bpy.context.scene
    scene.render.fps=FPS
    scene.render.fps_base=1.0
    arm.animation_data_clear()
    arm.animation_data_create()
    for pb in arm.pose.bones:
        pb.matrix_basis=Matrix.Identity(4)
        pb.rotation_mode='QUATERNION'
    report=dict(source="Quaternius Universal Animation Library, Godot Standard glTF (CC0)", persona=style.persona,
                method="Persona-fitted torso and sagittal arm swing, articulated fingers, posed hand/garment BVH clearance, two-link leg IK on moving sole supports, thigh-driven skirt and delayed ponytail response",
                fps=FPS,contact_frame_convention=f"zero-based inclusive frame indices at {FPS} fps; Blender keys start at 1",
                idle_footprint_center_separation_m=stance,
                neutral_elbow_wrist_tracks_x_m=clearance,
                support_vertices={s:len(sole[s].verts) for s in SIDES},clips={})
    for clip,source,n in (("Idle","Idle_Loop",120),("Walk",style.walk_source,style.walk_frames),
                          ("Run",style.run_source,style.run_frames),
                          ("Jump","Jump_Start",42),("Fall","Jump_Loop",120)):
        n*=FPS//48
        duration=n/FPS
        cyclic=clip!="Jump"
        poses=[]
        snapshots=[]
        gait=None
        stride=0.
        hip_loop_delta=Vector((0,0,0))
        if clip in ("Walk","Run"):
            walk = clip=="Walk"
            span = .53 if walk else .265
            stride = 1.45*style.walk_stride_scale if walk else 2.50*style.run_stride_scale
            reach = .84*style.walk_stride_scale if walk else .67*style.run_stride_scale
            first,last = [reach*scale*(lib.pose(source,u)[0]["DEF-foot.L"].y-lib.rest[0]["DEF-foot.L"].y)
                          for u in (span,0.)]
            gait = span,stride,reach,first,last
            hip_loop_delta = (lib.pose(source,1)[0]["DEF-hips"]-lib.pose(source,0)[0]["DEF-hips"])*scale
        metadata={s:{"flat_frames":[],"contact_frames":[]} for s in SIDES}
        bends, inclinations = [], []
        for f in range(n+1):
            phase=0 if cyclic and f==n else f/n
            source_phase = .028+.972*(.47*phase+.53*phase*phase) if clip=="Jump" else phase
            poses.append(lib.pose(source, source_phase))
        for f,src in enumerate(poses):
            phase=0. if cyclic and f==n else f/n
            fk=copy(binding)
            fk.delta={}
            fk.location=(src[0]["DEF-hips"]-lib.rest[0]["DEF-hips"])*scale
            if gait:
                # Some source loops end on a slightly different pelvis height.
                fk.location -= hip_loop_delta*smooth(phase)
                if clip=="Walk":
                    fk.location.x = -style.hip_sway_m*math.sin(2*math.pi*phase)
                    fk.location.z *= .65
                else:
                    fk.location.x *= .46
                    fk.location.z *= .26+.16*style.run_lift_scale
            elif clip=="Jump":
                fk.location *= .19+.11*style.jump_lift_scale
                fk.location.z += jump_arc(phase,style)
            elif clip=="Fall":
                fk.location *= .27
                fk.location.z += .018
            spine_pose(fk,src,lib.rest,clip,phase,style)
            targets={}
            drop=0
            for s in SIDES:
                # Use the same step timing on alternating feet. The source
                # still leads the knee poles and upper body independently.
                foot_src=src
                if s=="Right" and clip in ("Walk","Run"):
                    foot_src=poses[(f+n//2)%n]
                base,angle,flat,contact=gait_target(s,clip,phase,foot_src,lib.rest,scale,sole[s],anchors[s],style,gait)
                if flat:
                    metadata[s]["flat_frames"].append(f)
                if contact:
                    metadata[s]["contact_frames"].append(f)
                targets[s]=(base,angle)
                h=fk.head(s+"UpperLeg")
                lengths=sum((fk.pos[s+x]-fk.pos[s+y]).length for x,y in (("UpperLeg","LowerLeg"),("LowerLeg","Foot")))
                d=base-h
                # Preserve a small bend so the knee cannot flip at full extension.
                max_dz=math.sqrt(max(.01,(lengths*.993)**2-d.x**2-d.y**2))
                drop=min(drop,base.z+max_dz-h.z)
            if clip=="Idle":
                idle_pelvis(fk,targets,phase,style)
            else:
                fk.location.z+=drop
            axis = fk.head("Neck") - fk.head("Hips")
            inclinations.append(math.degrees(math.atan2(axis.y,axis.z)))
            for s in SIDES:
                leg_pose(fk,s,*targets[s],src,style)
                hip,knee,ankle = (fk.head(s+b) for b in ("UpperLeg","LowerLeg","Foot"))
                bends.append(math.degrees((knee-hip).angle(ankle-knee)))
                arm_pose(fk,s,src,lib.rest,clip,phase,clearance[s],style)
            def at(delayed):
                t=f-delayed
                return poses[t%n if cyclic else max(0,t)][0]["DEF-head"]
            secondary_pose(fk,phase,[at(i*(FPS//48)) for i in range(6)],clip)
            snapshots.append(fk)
        hand_offsets = outfit.fit(snapshots,poses,lib.rest,clearance,style,clip,cyclic)
        samples=[({k:fk.local(k) for k in fk.delta},fk.rot["Hips"].inverted() @ fk.location) for fk in snapshots]
        if cyclic:
            samples[-1]=samples[0]
        add_action(arm,clip,samples)
        report["clips"][clip]=dict(source_clip=source,source_seconds=lib.animations[source][0],
                                   duration_seconds=duration,keyed_frames=n+1,cyclic=cyclic,
                                   max_wrist_clearance_offset_m=hand_offsets,
                                   travel_mps=stride/duration, stance=metadata,
                                   torso_forward_lean_deg=[min(inclinations),max(inclinations)],
                                   knee_flexion_deg=[min(bends),max(bends)])
        if gait:
            report["clips"][clip].update(stride_m=stride,
                sole_track_m=style.walk_track_x if clip=="Walk" else style.run_track_x)
        print(f"[Motion] {clip} <- {source}, {n+1} anatomical/boot/contact evaluations",flush=True)
    scene.frame_start,scene.frame_end=1,int(FPS*2.5)+1
    scene.frame_set(1)
    return report

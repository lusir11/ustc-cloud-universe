"""Independent NumPy glTF 2.0 audit. Units are metres, glTF axes are X/Y(up)/Z."""
import argparse
import io
import itertools
import json
from pathlib import Path
import struct
import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

OUT = Path(__file__).resolve().parents[3] / 'references/bakeoff_char01/codex_astra'
SIDE = ('Left', 'Right')
REQUIRED = {'Root','Hips','Spine','Chest','UpperChest','Neck','Head','Bust_L','Bust_R'}
REQUIRED.update(s+b for s in SIDE for b in ('Shoulder','UpperArm','LowerArm','Hand','UpperLeg','LowerLeg','Foot','Toes'))
REQUIRED.update(s+d+k for s in SIDE for d in ('Thumb','Index','Middle','Ring','Little') for k in ('Proximal','Distal'))
REQUIRED.update('Hair_Ponytail_%02d'%i for i in range(1,6))
REQUIRED.update('Skirt_'+p+'_'+n for p in ('F','FR','R','BR','B','BL','L','FL') for n in ('01','02'))
DTYPES = {5120:'i1',5121:'u1',5122:'<i2',5123:'<u2',5125:'<u4',5126:'<f4'}
SIZE = {'SCALAR':1,'VEC2':2,'VEC3':3,'VEC4':4,'MAT4':16}
PARTS = ['Body_Skin','Hair','Outer_Jacket','Pleated_Skirt','Boots_Accessories']
CLIPS = {'Idle','Walk','Run','Jump','Fall'}

class GLB:
    def __init__(self, path):
        data = path.read_bytes()
        magic, version, length, n, kind = struct.unpack_from('<4s4I', data)
        assert (magic,version,length,kind)==(b'glTF',2,len(data),0x4e4f534a)
        self.doc = json.loads(data[20:20+n])
        self.bin = memoryview(data)[28+n:]
        self.nodes = self.doc['nodes']
        self.names = {node['name']:i for i,node in enumerate(self.nodes) if 'name' in node}
        self.parents = {c:i for i,node in enumerate(self.nodes) for c in node.get('children',[])}
        def depth(i): return 1+depth(self.parents[i]) if i in self.parents else 0
        self.order = sorted(range(len(self.nodes)),key=depth)
        skin, = self.doc['skins']
        self.joint_nodes = np.array(skin['joints'])
        self.bones = np.array([self.nodes[i]['name'] for i in self.joint_nodes])
        self.bind = self.access(skin['inverseBindMatrices']).reshape(-1,4,4).transpose(0,2,1)
        self.t = np.array([n.get('translation',[0,0,0]) for n in self.nodes],float)
        self.q = np.array([n.get('rotation',[0,0,0,1]) for n in self.nodes],float)
        self.s = np.array([n.get('scale',[1,1,1]) for n in self.nodes],float)
        self.parts = {}
        for node in self.nodes:
            if 'mesh' not in node: continue
            prim, = self.doc['meshes'][node['mesh']]['primitives']
            attrs = prim['attributes']
            p = self.access(attrs['POSITION']).astype(float)
            j = self.access(attrs['JOINTS_0'])
            w = self.access(attrs['WEIGHTS_0']).astype(float)
            self.parts[node['name']] = dict(p=p,j=j,w=w,triangles=self.access(prim['indices']).size//3,
                faces=self.access(prim['indices']).reshape(-1,3),
                extra=any(k.startswith(('JOINTS_','WEIGHTS_')) and not k.endswith('_0') for k in attrs),
                mat=self.doc['materials'][prim['material']]['name'])
        self.anims = {}
        for anim in self.doc['animations']:
            channels = []
            for c in anim['channels']:
                sampler = anim['samplers'][c['sampler']]
                times = self.access(sampler['input']).reshape(-1).astype(float)
                values = self.access(sampler['output']).astype(float)
                channels.append((c['target']['node'],c['target']['path'],times,values,sampler.get('interpolation','LINEAR')))
            self.anims[anim['name']] = channels

    def access(self, i):
        a = self.doc['accessors'][i]
        b = self.doc['bufferViews'][a['bufferView']]
        dt = np.dtype(DTYPES[a['componentType']])
        dim = SIZE[a['type']]
        ar = np.ndarray((a['count'],dim),dt,self.bin,b.get('byteOffset',0)+a.get('byteOffset',0),
                        (b.get('byteStride',dt.itemsize*dim),dt.itemsize))
        if a.get('normalized'): return ar.astype(float) / np.iinfo(dt).max
        return ar

    def matrices(self, channels=(), time=0.):
        t,q,s = self.t.copy(),self.q.copy(),self.s.copy()
        target = {'translation':t,'rotation':q,'scale':s}
        for i,path,ts,vs,mode in channels:
            k = int(np.clip(np.searchsorted(ts,time,side='right')-1,0,len(ts)-1))
            value = vs[k]
            if k < len(ts)-1 and mode == 'LINEAR' and time > ts[k]:
                f = (time-ts[k])/(ts[k+1]-ts[k])
                other = vs[k+1]
                if path=='rotation':
                    dot = float(value @ other)
                    if dot<0: other,dot = -other,-dot
                    ang = np.arccos(np.clip(dot,-1,1))
                    if ang>1e-6:
                        value=(np.sin((1-f)*ang)*value+np.sin(f*ang)*other)/np.sin(ang)
                    else: value=value*(1-f)+other*f
                else: value=value*(1-f)+other*f
            target[path][i] = value
        local = np.tile(np.eye(4),(len(t),1,1))
        local[:,:3,:3] = Rotation.from_quat(q).as_matrix()*s[:,None,:]
        local[:,:3,3] = t
        for i in self.order:
            if 'matrix' in self.nodes[i]:
                local[i] = np.array(self.nodes[i]['matrix']).reshape(4,4).T
            if i in self.parents: local[i] = local[self.parents[i]] @ local[i]
        return local

def skin(part, matrices, indices=None):
    p,j,w = (part[k] for k in ('p','j','w'))
    if indices is not None: p,j,w = p[indices],j[indices],w[indices]
    m = matrices[j]
    transformed = np.einsum('nvij,nj->nvi',m[:,:,:3,:3],p) + m[:,:,:3,3]
    return np.einsum('nvi,nv->ni',transformed,w)

def shared_pairs(rest):
    # glTF can split a vertex at UVs and tangents; use one representative per component.
    lookup = {k:{tuple(p):i for i,p in enumerate(v.round(6))} for k,v in rest.items()}
    pairs = {}
    for a,b in itertools.combinations(rest,2):
        shared = sorted(lookup[a].keys() & lookup[b].keys())
        if shared: pairs[a,b] = tuple(np.array([lookup[k][p] for p in shared]) for k in (a,b))
    return pairs

def angle_at(pts,indices):
    a,b,c=pts[indices]
    first,last=a-b,c-b
    return float(np.degrees(np.arccos(np.clip(first@last/(np.linalg.norm(first)*np.linalg.norm(last)),-1,1))))

def joint_regions(glb,rest):
    regions=[]
    for part in ('Hero_Body_Skin','Hero_Outer_Jacket'):
        tris=glb.parts[part]['faces']
        p=rest[part][tris]
        centre=p.mean(1)
        x=np.abs(centre[:,0]); h=centre[:,1]
        double_area=np.linalg.norm(np.cross(p[:,1]-p[:,0],p[:,2]-p[:,0]),axis=1)
        for name,zone in [('shoulder',(x>.095)&(x<.205)&(h>1.26)&(h<1.40)),
                          ('hip',(x<.17)&(h>.81)&(h<.98)),('knee',(x<.17)&(h>.50)&(h<.615))]:
            subset=zone & (double_area>6e-6)
            if np.any(subset):
                verts,tr=np.unique(tris[subset],return_inverse=True)
                regions.append((name+' / '+part,part,verts,tr.reshape(-1,3),double_area[subset]))
    return regions

def run(path, fps=48):
    glb = GLB(path)
    rest_matrix = glb.matrices()[glb.joint_nodes]@glb.bind
    rest = {name:skin(part,rest_matrix) for name,part in glb.parts.items()}
    allpts = np.concatenate(list(rest.values()))
    lo,hi = allpts.min(0),allpts.max(0)
    pairs = shared_pairs(rest)
    regions=joint_regions(glb,rest)
    seams = {a+' / '+b:{'shared_bind_positions':len(i),'max_animated_gap_m':0.} for (a,b),(i,_) in pairs.items()}
    info = {}
    for name,part in glb.parts.items():
        w,j = part['w'],part['j']
        bad = np.zeros_like(w,dtype=bool)
        if name.endswith('Pleated_Skirt'): bad = ~np.isin(glb.bones[j],['Hips',*(b for b in REQUIRED if b.startswith('Skirt_'))])
        if name=='Hero_Hair': bad = ~np.isin(glb.bones[j],['Head',*(b for b in REQUIRED if b.startswith('Hair_'))])
        info[name] = dict(vertices=len(w), triangles=part['triangles'], material=part['mat'],
                          max_weight_sum_error=float(np.max(abs(w.sum(1)-1))),
                          max_influences=int((w>0).sum(1).max()), min_weight=float(w.min()),
                          forbidden_influence_vertices=int(((w>0)&bad).any(1).sum()),extra_sets=part['extra'])
    images = {}
    for img in glb.doc['images']:
        b = glb.doc['bufferViews'][img['bufferView']]
        off = b.get('byteOffset',0)
        with Image.open(io.BytesIO(glb.bin[off:off+b['byteLength']])) as image:
            images[img['name']] = list(image.size)
    def image_name(tex):
        if tex is None: return None
        return glb.doc['images'][glb.doc['textures'][tex['index']]['source']]['name']
    textures = {}
    for mat in glb.doc['materials']:
        pbr = mat.get('pbrMetallicRoughness',{})
        textures[mat['name']] = {'albedo':image_name(pbr.get('baseColorTexture')),
              'metallic_roughness':image_name(pbr.get('metallicRoughnessTexture')),
              'normal':image_name(mat.get('normalTexture')), 'occlusion':image_name(mat.get('occlusionTexture'))}
    clips = {}
    build = OUT/'build_report.json'
    motion_info = json.loads(build.read_text(encoding='utf-8'))['motion'] if path.resolve()==(OUT/'hero_female_b_codex_astra.glb').resolve() and build.exists() else {}
    motion = motion_info.get('clips',{})
    fps = motion_info.get('fps',fps)
    bname = 'Hero_Boots_Accessories'
    boots = rest[bname]
    # Bind sole below ankle. During toe-off the upper partly rotated boot may be lower, so
    # ground penetration uses the entire boot, separately from the sole contact velocity.
    soles = [(boots[:,0]<0)&(boots[:,1]<.045),(boots[:,0]>=0)&(boots[:,1]<.045)]
    for name,channels in glb.anims.items():
        duration = max(c[2][-1] for c in channels)
        times = np.linspace(0,duration,round(duration*fps)+1)
        low,mid_low,slips = [],[],[]
        flat_intervals, flat_drift = [],[]
        planted_origin = [None,None]
        grounded = [[],[]]
        previous = None
        speed = {'Walk':4.6/1.95,'Run':5.4}.get(name,0)
        closure = 0.
        area_ratio={key:[float('inf'),0.] for key,*_ in regions}
        bends={j:[180.,0.] for j in ('elbow','knee')}
        for fi,t in enumerate(times):
            world=glb.matrices(channels,t)
            mats = world[glb.joint_nodes]@glb.bind
            if fi%max(1,round(fps/24))==0:
                for key,part,verts,tr,original in regions:
                    tri=skin(glb.parts[part],mats,verts)[tr]
                    area=np.linalg.norm(np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0]),axis=1)
                    lo_a,hi_a=np.percentile(area/original,[5,95])
                    area_ratio[key]=[min(area_ratio[key][0],float(lo_a)),max(area_ratio[key][1],float(hi_a))]
                for side in SIDE:
                    for joint,chain in [('elbow',('UpperArm','LowerArm','Hand')),('knee',('UpperLeg','LowerLeg','Foot'))]:
                        theta=angle_at(world[:,:3,3],[glb.names[side+b] for b in chain])
                        bends[joint]=[min(bends[joint][0],theta),max(bends[joint][1],theta)]
            p = skin(glb.parts[bname],mats)
            low.append(float(p[:,1].min()))
            for foot,mask in enumerate(soles):
                foot_y = p[mask,1].min()
                grounded[foot].append(float(foot_y))
                if previous is not None and name in ('Walk','Run','Idle'):
                    plant = mask & (p[:,1]<.003) & (previous[:,1]<.003)
                    if plant.any():
                        delta = (p[plant]-previous[plant])[:,[0,2]]
                        delta[:,1] -= speed*(t-times[fi-1])
                        slips.append(float(np.median(np.linalg.norm(delta,axis=1))))
                marker = motion.get(name,{}).get('stance',{}).get(SIDE[foot],{}).get('flat_frames',[])
                if fi in marker and name in ('Walk','Run','Idle'):
                    if planted_origin[foot] is None:
                        planted_origin[foot]=(fi,p.copy(),mask & (p[:,1]<.003))
                    fi0,p0,subset=planted_origin[foot]
                    if fi!=fi0 and subset.any():
                        displacement=(p[subset]-p0[subset])[:,[0,2]]
                        displacement[:,1]-=speed*(t-times[fi0])
                        flat_drift.append(float(np.linalg.norm(displacement,axis=1).max()))
                        delta=(p[subset]-previous[subset])[:,[0,2]]
                        delta[:,1]-=speed*(t-times[fi-1])
                        flat_intervals.append(float(np.linalg.norm(delta,axis=1).max()))
                else:
                    planted_origin[foot]=None
            previous = p
            for (a,b),(ia,ib) in pairs.items():
                gap = np.linalg.norm(skin(glb.parts[a],mats,ia)-skin(glb.parts[b],mats,ib),axis=1).max()
                rec = seams[a+' / '+b]
                rec['max_animated_gap_m'] = max(rec['max_animated_gap_m'],float(gap))
            if fi == 0: first = mats.copy()
            if fi == len(times)-1:
                closure = max(float(np.linalg.norm(skin(part,mats)-skin(part,first),axis=1).max()) for part in glb.parts.values())
            if fi:
                mid = glb.matrices(channels,(t+times[fi-1])*.5)[glb.joint_nodes]@glb.bind
                mid_low.append(float(skin(glb.parts[bname],mid)[:,1].min()))
        clips[name] = dict(seconds=float(duration),frames=len(times),min_boot_y_m=min(low),
                   min_boot_y_including_half_frames_m=min(low+mid_low),
                   max_lower_boot_y_m=max(low),max_sole_y_m_each=[max(v) for v in grounded],
                   loop_endpoint_max_surface_distance_m=closure,
                   joint_included_angle_range_degrees=bends,
                   posed_to_rest_triangle_area_ratio_worst_frame_p05_p95=area_ratio,
                   world_stance_motion=dict(treadmill_mps=speed,
                     criterion='same sole vertices below 3 mm at both adjacent samples; per-foot median horizontal displacement after controller travel',
                     foot_intervals=len(slips),max_m_per_frame=max(slips,default=None),
                     median_m_per_frame=float(np.median(slips)) if slips else None),
                   authored_flat_plant=dict(intervals=len(flat_intervals),
                     max_vertex_drift_during_contiguous_plant_m=max(flat_drift,default=None),
                     max_vertex_displacement_m_per_frame=max(flat_intervals,default=None)))
    triangles = sum(c['triangles'] for c in info.values())
    checks = dict(required_joints=REQUIRED.issubset(glb.bones), clips=set(clips)==CLIPS,
        component_and_material_names=set(info)=={'Hero_'+p for p in PARTS} and all(info['Hero_'+p]['material']=='Mat_'+p for p in PARTS),
        weight_limits=all(s['max_influences']<=4 and s['min_weight']>=0 and s['max_weight_sum_error']<1e-5 and not s['extra_sets'] for s in info.values()),
        exclusive_groups=all(s['forbidden_influence_vertices']==0 for s in info.values()),
        textures_4k=all(size==[4096,4096] for size in images.values()) and all(v['albedo'] and v['metallic_roughness'] and v['normal'] and v['occlusion']==v['metallic_roughness'] for v in textures.values()),
        triangles=60000<=triangles<=75000, height_ground_center=abs(hi[1]-lo[1]-1.7)<.001 and abs(lo[1])<.001 and abs(hi[0]+lo[0])<.002,
        floor=min(v['min_boot_y_including_half_frames_m'] for v in clips.values())>=-.005,
        cycle_closure=all(clips[n]['loop_endpoint_max_surface_distance_m']<1e-4 for n in CLIPS-{'Jump'}))
    return dict(checks={k:bool(v) for k,v in checks.items()},bone_count=len(glb.bones),missing_bones=sorted(REQUIRED-set(glb.bones)),
      triangle_count=triangles,rest_height_m=float(hi[1]-lo[1]),rest_ground_m=float(lo[1]),rest_center_x_m=float((hi[0]+lo[0])/2),
      vertex_count=sum(c['vertices'] for c in info.values()),components=info,embedded_images=images,material_textures=textures,
      sample_rate_hz=fps,floor_sample_rate_hz=2*fps,clips=clips,shared_component_interfaces=seams)

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--asset',type=Path,default=OUT/'hero_female_b_codex_astra.glb')
    ap.add_argument('--output',type=Path,default=OUT/'self_verify/audit.json')
    args=ap.parse_args()
    result=run(args.asset)
    args.output.write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result['checks'],indent=2))

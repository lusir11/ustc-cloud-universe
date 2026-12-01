"""Measure native Godot AnimationPlayer tracks against native ArrayMesh footwear."""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parent))
from audit import deformation
from config import EVAL, HERE, PROFILES, ROOT, read_json, write_json


def measure_variant(folder,variant,motion):
    header=read_json(folder/(variant+".json"))
    raw=np.fromfile(folder/(variant+".bin"),dtype="<f4")
    n=header["vertices"]
    width=header["influences"]
    p=raw[:3*n].reshape(n,3).astype(float)
    offset=3*n
    j=raw[offset:offset+n*width].view("<i4").reshape(n,width).copy()
    offset+=n*width
    w=raw[offset:offset+n*width].reshape(n,width).astype(float)
    offset+=n*width
    binds=header["bind_indices"]
    table=np.zeros(max(binds)+1,dtype=int)
    table[binds]=np.arange(len(binds))
    j[w==0]=binds[0]
    # UV seams create duplicate vertices. Identical rest positions, influences
    # and weights necessarily follow the same trajectory under native skinning.
    _,keep,multiplicity=np.unique(np.column_stack((p,j,w)),axis=0,return_index=True,return_counts=True)
    p=p[keep]
    skin=deformation(dict(p=p,j=table[j[keep]],w=w[keep]))
    midpoint=np.mean(header["ankle_x_m"])
    sides=[(p[:,0]-midpoint)*np.sign(x-midpoint)>0 for x in header["ankle_x_m"]]
    results={}
    for clip in header["clips"]:
        name=clip["name"]
        metadata=motion["clips"][name]
        ns=clip["samples"]
        if ns != 2*metadata["keyed_frames"]-1:
            raise ValueError(f"{variant}/{name}: native duration differs from the authored stance schedule")
        count=ns*len(binds)*12
        matrices=raw[offset:offset+count].reshape(ns,len(binds),4,3).transpose(0,1,3,2)
        offset+=count
        times=np.linspace(0.,clip["length_s"],ns)
        flags={side:{mark:set(seq) for mark,seq in data.items()} for side,data in metadata["stance"].items()}
        lowest=float("inf")
        error,drift,rolling=[],[],[]
        starts=[None,None]
        previous=[None,None]
        speed=metadata["travel_mps"]
        for i,t in enumerate(times):
            pos=skin(matrices[i])
            lowest=min(lowest,float(pos[:,1].min()))
            frame,half=divmod(i,2)
            for k,side in enumerate(("Left","Right")):
                mask=sides[k]
                bottom=pos[mask,1].min()
                def marked(mark):
                    return frame in flags[side][mark] and (not half or frame+1 in flags[side][mark])
                contact=marked("contact_frames")
                if contact:
                    error.append(abs(bottom))
                if marked("flat_frames"):
                    if starts[k] is None:
                        tread=mask & (pos[:,1]<=bottom+.0015)
                        starts[k]=(t,tread,pos[tread][:,[0,2]])
                    t0,tread,point=starts[k]
                    delta=pos[tread][:,[0,2]]-point
                    delta[:,1]-=speed*(t-t0)
                    drift.append(np.linalg.norm(delta,axis=1).max())
                else:
                    starts[k]=None
                if not half:
                    if contact and previous[k] is not None:
                        old,t0=previous[k]
                        pivot=mask & (pos[:,1]<.0025) & (old[:,1]<.0025)
                        if pivot.any():
                            delta=(pos[pivot]-old[pivot])[:,[0,2]]
                            delta[:,1]-=speed*(t-t0)
                            rolling.append(np.median(np.repeat(np.linalg.norm(delta,axis=1),multiplicity[pivot])))
                    previous[k]=(pos,t) if contact else None
        def max_mm(values):
            return float(max(values)*1000) if values else None
        results[name]=dict(max_native_track_keys=clip["max_track_keys"],samples=ns,
            native_duration_seconds=clip["length_s"],min_boot_height_mm=lowest*1000,
            stance_samples=len(error),worst_stance_contact_mm=max_mm(error),
            max_flat_plant_drift_mm=max_mm(drift),max_rolling_stance_step_mm=max_mm(rolling))
        if metadata["cyclic"]:
            for key in ("native_endpoint_position_mm","native_endpoint_rotation_deg","endpoint_bones"):
                results[name][key]=clip[key]
    if offset!=len(raw):
        raise ValueError(f"Unexpected native trace length for {variant}")
    support=[results[k] for k in ("Idle","Walk","Run","Jump")]
    cyclic=[results[k] for k in ("Idle","Walk","Run","Fall")]
    checks=dict(ground=all(r["min_boot_height_mm"]>=-1 for r in results.values()),
                contact=all(r["stance_samples"]>0 and r["worst_stance_contact_mm"]<1.5 for r in support),
                flat_plant=all(r["max_flat_plant_drift_mm"] is not None and r["max_flat_plant_drift_mm"]<1 for r in support),
                rolling_stance=all(r["max_rolling_stance_step_mm"] is not None and r["max_rolling_stance_step_mm"]<1 for r in support),
                loop_closure=all(r["native_endpoint_position_mm"]<.05 and r["native_endpoint_rotation_deg"]<.05 for r in cyclic))
    return dict(native_boot_vertices=n,distinct_deform_trajectories=len(keep),clips=results,
                checks=checks,passed=all(checks.values()))


def run_native_motion(godot,characters):
    motions={id:read_json(PROFILES[id].work/"motion.json") for id in characters}
    sample_hz,={2*m["fps"] for m in motions.values()}
    variants=[id+suffix for id in characters for suffix in ("","_web")]
    with tempfile.TemporaryDirectory(prefix="native-motion-",dir=EVAL) as scratch:
        cmd=[str(godot),"--headless","--path",str(ROOT/"godot"),"--script",str(HERE/"native_motion.gd"),
             "--",scratch,str(sample_hz),*variants]
        with (EVAL/"godot_native_motion.log").open("w",encoding="utf-8") as log:
            subprocess.run(cmd,stdout=log,stderr=subprocess.STDOUT,check=True)
        results={}
        for id,motion in motions.items():
            data={quality:measure_variant(Path(scratch),id+suffix,motion)
                  for quality,suffix in (("desktop",""),("web","_web"))}
            report=dict(sample_rate_hz=sample_hz,
                measurement="Native Godot AnimationPlayer.seek evaluated on the imported scene without avatar overlays. "
                "Native ArrayMesh boot vertices, weights and Skin binds are skinned with Skeleton3D global poses. "
                "Stance windows and horizontal controller travel come from the authored clip.",
                variants=data,passed=all(v["passed"] for v in data.values()))
            write_json(PROFILES[id].eval_dir/"native_motion.json",report)
            results[id]=report["passed"]
    return results


def main(argv=None):
    parser=argparse.ArgumentParser()
    parser.add_argument("characters",nargs="*",choices=PROFILES)
    parser.add_argument("--godot",default=r"D:\productivity\godot\Godot_v4.7.1-stable_win64_console.exe")
    args=parser.parse_args(argv)
    result=run_native_motion(args.godot,args.characters or list(PROFILES))
    print(result)
    return 0 if all(result.values()) else 1


if __name__=="__main__":
    raise SystemExit(main())

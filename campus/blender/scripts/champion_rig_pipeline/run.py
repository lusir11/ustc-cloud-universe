"""Run the roster in production order, or resume a selected stage on selected characters."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from PIL import Image, ImageDraw, ImageFont
from audit import audit
from config import EVAL, HERE, PROFILES, ROOT, read_json, write_json
from glb import make_web

STAGES = ("prepare","geometry","rig","export","web","audit","deformation","render","publish")
SHEETS = ("sheet_01_idle_face.png","sheet_02_walk_4phases.png","sheet_03_run_4phases.png","sheet_04_jump_stress.png")


def execute(command, log, temp):
    env = dict(os.environ, TEMP=str(temp), TMP=str(temp), OPENBLAS_NUM_THREADS="1", PYTHONDONTWRITEBYTECODE="1")
    print("Running", subprocess.list2cmdline(list(map(str,command))), flush=True)
    with log.open("w",encoding="utf-8") as stream:
        args = list(map(str,command))
        code = subprocess.call(args,stdout=stream,stderr=subprocess.STDOUT,env=env)
    if code:
        print(log.read_text(encoding="utf-8",errors="replace")[-4000:])
        raise RuntimeError(f"Exit {code}. See {log}")
    return code


def assemble(profile):
    labels = [
        ("Face", "Front", "Three-quarter", "Profile"),
        tuple(f"Walk   {p}%" for p in (0,25,50,75)),
        tuple(f"Run   {p}%" for p in (0,25,50,75)),
        ("Jump", "Fall / back", "Run / fingers", "Jump / underside"),
    ]
    font = ImageFont.load_default(size=16)
    profile.eval_dir.mkdir(exist_ok=True,parents=True)
    for i,name in enumerate(SHEETS):
        with Image.open(profile.work/"tiles"/f"{i}_0.png") as tile:
            w,h = tile.size
        sheet = Image.new("RGB",(w*2,(h+30)*2),(36,42,49))
        draw = ImageDraw.Draw(sheet)
        for j,label in enumerate(labels[i]):
            x,y = (j%2)*w,(j//2)*(h+30)
            with Image.open(profile.work/"tiles"/f"{i}_{j}.png") as tile:
                sheet.paste(tile,(x,y))
            draw.text((x+10,y+h+5),label,font=font,fill="white")
        sheet.save(profile.eval_dir/name)


def run_character(profile, stages, blender):
    work = profile.work
    work.mkdir(parents=True,exist_ok=True)
    for stage in stages:
        print(f"{profile.id}  {stage}",flush=True)
        command = [blender,"-b","-t","5","--factory-startup","--disable-autoexec","--python-exit-code","11","--python"]
        if stage in STAGES[:4]:
            execute([*command,HERE/"build.py","--",profile.id,stage],work/(stage+".log"),work)
        elif stage == "web":
            make_web(work/profile.desktop.name,work/profile.web.name)
        elif stage == "audit":
            report = audit(profile)
            failed = [k for k,v in report["checks"].items() if not v]
            if failed:
                raise ValueError(f"{profile.id} failed {failed}. See {profile.eval_dir/'eval_report.json'}")
        elif stage == "deformation":
            execute([*command,HERE/"deformation.py","--",profile.id,"--asset",work/profile.desktop.name],
                    work/"deformation.log",work)
            integrate_deformation(profile)
        elif stage == "render":
            execute([*command,HERE/"render.py","--",profile.id],work/"render.log",work)
            assemble(profile)
        elif stage == "publish":
            report_path = profile.eval_dir/"eval_report.json"
            report = read_json(report_path)
            if not report.get("deformation") or not all(report["checks"].values()):
                raise ValueError(f"Resolve the failed checks for {profile.id} before publishing")
            export_time = max((work/f.name).stat().st_mtime_ns for f in (profile.desktop,profile.web))
            desktop_time = (work/profile.desktop.name).stat().st_mtime_ns
            evidence = [profile.eval_dir/"deformation.json",*(profile.eval_dir/n for n in SHEETS)]
            if report_path.stat().st_mtime_ns<export_time or any(path.stat().st_mtime_ns<desktop_time for path in evidence):
                raise ValueError(f"{profile.id} has a newer export than its audits or sheets")
            for target in (profile.desktop,profile.web):
                # Rename a fully copied GLB so a running editor never sees a partial buffer.
                ready = target.with_suffix(".champion-tmp")
                shutil.copyfile(work/target.name,ready)
                ready.replace(target)


def integrate_deformation(profile):
    path = profile.eval_dir/"eval_report.json"
    report = read_json(path)
    result = read_json(profile.eval_dir/"deformation.json")
    clips = list(result["clips"].values())
    crossings = sum(c["frames"] for v in clips for c in v["hand_cloth"].values())
    thigh_crossings = sum(v["thigh_to_outer_skirt"]["frames"] for v in clips) if profile.has_skirt else None
    gap = max((g for v in clips for g in v["max_sewn_interface_gap_mm"].values()), default=0.)
    report["deformation"] = dict(detail="deformation.json",sample_rate_hz=result["sample_rate_hz"],
        hand_cloth_crossing_frame_pairs=crossings, thigh_to_outer_skirt_crossing_frames=thigh_crossings,
        max_sewn_interface_gap_mm=gap,
        gross_edge_counts={name:{p:w["gross_edges"] for p,w in r["edge_strain"].items()}
                          for name,r in result["clips"].items()})
    report["checks"].update(hand_clearance=crossings==0, thigh_clearance=not thigh_crossings, sewn_interfaces=gap<.1)
    write_json(path,report)
    if not all(report["checks"].values()):
        raise ValueError(f"{profile.id} did not pass the deformation audit. See {path}")


def engine(godot, characters):
    EVAL.mkdir(parents=True,exist_ok=True)
    common = [godot,"--headless","--path",ROOT/"godot"]
    log = EVAL/"godot_import.log"
    assets = [(path,read_json(PROFILES[id].work/"motion.json")["fps"]) for id in characters
              for path in (PROFILES[id].desktop,PROFILES[id].web)]
    if any(not asset.with_suffix(".glb.import").exists() for asset,_ in assets):
        execute([*common,"--import"],EVAL/"godot_initial_import.log",EVAL)
    settings = [value for asset,rate in assets for value in (asset.stem,str(rate))]
    execute([*common,"--script",HERE/"import_settings.gd","--",*settings],
            EVAL/"godot_import_settings.log",EVAL)
    code = execute([*common,"--import"],log,EVAL)
    execute([*common,"--script",HERE/"engine_check.gd","--",EVAL/"godot_assets.json",*characters],
            EVAL/"godot_assets.log",EVAL)
    write_json(EVAL/"godot_import.json",dict(exit_code=code,log=log.name,characters=characters))
    from native_motion import run_native_motion
    results = run_native_motion(godot,characters)
    if not all(results.values()):
        raise ValueError(f"Imported Godot motion failures: {[k for k,v in results.items() if not v]}")


def summarize():
    imported = read_json(EVAL/"godot_import.json")
    native = read_json(EVAL/"godot_assets.json")
    rows = {}
    for id,p in PROFILES.items():
        r = read_json(p.eval_dir/"eval_report.json")
        motions = r["motion"]
        native_motion = read_json(p.eval_dir/"native_motion.json")
        r["native_motion"] = dict(detail="native_motion.json",sample_rate_hz=native_motion["sample_rate_hz"],
                                  passed=native_motion["passed"])
        r["checks"]["godot_motion"] = native_motion["passed"]
        native_clips = [clip for v in native_motion["variants"].values() for clip in v["clips"].values()]
        for sheet in SHEETS:
            with Image.open(p.eval_dir/sheet) as im:
                im.verify()
        scene_ok = True
        for name,size in ((id,4096),(id+"_web",2048)):
            entry = native[name]
            scene_ok &= (entry["bones"] == r["bones"] and set(entry["animations"])==set(motions)
                         and set(r["components"])==set(entry["parts"])
                         and all(part["albedo_size"]==[size,size] for part in entry["parts"].values())
                         and entry["ik_active"] and entry["spring_chains"]==8*p.has_skirt+2*p.has_bust+p.has_ponytail
                         and (r["raw_orm_red_mean"]>.05 or not any(m["ao_enabled"] for m in entry["parts"].values())))
        r["checks"]["godot_scene"] = scene_ok
        write_json(p.eval_dir/"eval_report.json",r)
        accepted = all(r["checks"].values())
        weights = r["weights"]
        shell = r["geometry"]
        winding = shell["winding_diagnostic"]["modular_surfaces"].values()
        rows[id] = dict(passed=accepted,report=f"{id}/eval_report.json",
            desktop_bytes=p.desktop.stat().st_size,web_bytes=p.web.stat().st_size,triangles=r["triangles"],bones=r["bones"],
            smooth_shaded_pct=shell["smooth_shaded_pct"],hem_fold_edges=shell["hem_fold_edges"],
            open_skirt_edges=shell["skirt_open_edges"],shell_checks=shell["shell_checks"],
            unnormalized=weights["unnormalized_verts"],over4=weights["over4_influence_verts"],
            bleed_pct={k:weights[k+"_bleed_pct"] for k in ("cross_leg","skirt_to_leg","hair_to_torso")},
            raw_orm_red_mean=r["raw_orm_red_mean"],occlusion_materials={
                k:v["occlusion_materials"] for k,v in r["variants"].items()},
            opposed_shading_faces=sum(p["faces_opposed_to_shading_normals"] for p in r["components"].values()),
            inconsistent_winding_edges=sum(v["same_direction_two_face_edges"] for v in winding),
            nonorientable_components=sum(v["nonorientable_components"] for v in winding),
            hand_cloth_crossing_frame_pairs=r["deformation"]["hand_cloth_crossing_frame_pairs"],
            thigh_to_outer_skirt_crossing_frames=r["deformation"].get("thigh_to_outer_skirt_crossing_frames"),
            sewn_gap_mm=round(r["deformation"]["max_sewn_interface_gap_mm"],5),
            idle_knee_deg=[round(v,2) for v in motions["Idle"]["knee_flexion_deg"]],
            idle_sole_center_cm=[round(v,2) for v in motions["Idle"]["sole_center_width_cm"]],
            native_sample_hz=native_motion["sample_rate_hz"],
            native_max_stance_contact_mm=round(max(v["worst_stance_contact_mm"] or 0 for v in native_clips),5),
            native_min_boot_mm=round(min(v["min_boot_height_mm"] for v in native_clips),5),
            native_max_plant_drift_mm=round(max(v["max_flat_plant_drift_mm"] or 0 for v in native_clips),5),
            native_max_rolling_step_mm=round(max(v["max_rolling_stance_step_mm"] or 0 for v in native_clips),5),
            native_loop_error_mm=round(max(v.get("native_endpoint_position_mm",0) for v in native_clips),7),
            native_loop_error_deg=round(max(v.get("native_endpoint_rotation_deg",0) for v in native_clips),7),
            max_loop_error_mm=round(max(v["endpoint_position_mm"] for v in motions.values() if v["loop"]),6),
            max_loop_error_deg=round(max(v["endpoint_rotation_deg"] for v in motions.values() if v["loop"]),6),
            clips={clip:{k:round(v[k],5) if v[k] is not None else None for k in ("worst_stance_contact_mm",
                "max_flat_plant_drift_mm","max_rolling_stance_step_mm","min_boot_height_mm")} for clip,v in motions.items()})
    passed = imported["exit_code"]==0 and all(r["passed"] for r in rows.values())
    write_json(EVAL/"all_5_summary.json",dict(passed=passed,godot_import_exit_code=imported["exit_code"],
        measurement="Exported glTF and imported Godot AnimationPlayer/ArrayMesh skinning at each key and midpoint. Native metrics include both desktop and web. Flat drift includes controller travel. Fall is airborne.",
        sheets_per_character=list(SHEETS),characters=rows))
    if not passed:
        raise RuntimeError("See all_5_summary.json for failed production checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("characters",nargs="*",metavar="CHARACTER")
    parser.add_argument("--from-stage",choices=STAGES,default="prepare")
    parser.add_argument("--through",choices=STAGES,default="publish")
    parser.add_argument("--blender",default=r"D:\productivity\blender.exe")
    parser.add_argument("--godot",default=r"D:\productivity\godot\Godot_v4.7.1-stable_win64_console.exe")
    parser.add_argument("--engine-only",action="store_true")
    args = parser.parse_args()
    characters = args.characters or list(PROFILES)
    if set(characters)-PROFILES.keys():
        parser.error(f"Choose character IDs from {list(PROFILES)}")
    if not args.engine_only:
        stages = STAGES[STAGES.index(args.from_stage):STAGES.index(args.through)+1]
        if not stages:
            parser.error("--through precedes --from-stage")
        for id in characters:
            run_character(PROFILES[id],stages,args.blender)
    if args.engine_only or (args.through=="publish" and set(characters)==set(PROFILES)):
        engine(args.godot,characters)
        if set(characters)==set(PROFILES):
            summarize()

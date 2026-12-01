"""Attach results measured from the on-disk GLB to its authoring report."""
import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[3]/'references/bakeoff_char01/codex_astra'
QA = OUT/'self_verify'

def load(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))

def finish():
    dest=OUT/'build_report.json'
    report=load(dest)
    audit=load(QA/'audit.json')
    contacts=load(QA/'contacts.json')
    clearance=load(QA/'clearance.json')
    engine=load(QA/'godot.json')
    visual=load(QA/'renders.json')
    report['self_verification']={
        'binary_audit':audit,
        'collision_measurement':contacts['measurement'],
        'collision_epsilon_m':contacts['epsilon_m'],
        'collision_frames_by_clip':{
            clip:{k:v['frames_with_crossings'] for k,v in data.items() if isinstance(v,dict)}
            for clip,data in contacts['clips'].items()},
        'surface_proximity_sample_counts':{
            clip:{k:len(v) for k,v in data['triangle_intersections_by_frame'].items()}
            for clip,data in clearance.items()},
        'fingertip_order_reversals':sum(len(v) for c in clearance.values()
            for v in c['finger_tip_centroid_order_reversals_over_2mm'].values()),
        'minimum_adjacent_fingertip_centroid_spacing_m':min(v for c in clearance.values()
            for v in c['minimum_adjacent_tip_centroid_spacing_m'].values()),
        'godot_headless_integration':engine,
        'eevee':{'rendered_file_count':len(visual),'files':[v['file'] for v in visual],
                 'locomotion_sheet':'self_verify/locomotion.jpg','detail_sheet':'self_verify/details.jpg'},
        'scope':'The asset test uses linear blend skinning in glTF coordinates. The Godot check loads the submitted GLB into an isolated headless project and executes the supplied production avatar setup and state selection. EEVEE renders use reimported GLB data.'}
    report['integration_notes']=[
        'Walk is authored at 4.6 / 1.95 m/s and Run at 5.4 m/s. The existing controller walk playback clamp makes sustained 4.6 m/s cruise and intermediate speeds scaled by speed / 2.2 different calibrations. Stance error metrics use the reported authored speed.',
        'A shared bind-space coordinate is an attached seam only where the geometry is sewn. The detached, independently backed ponytail can move away from the body and jacket. The interface table also includes these intentional contacts.',
        'Floor limits apply in actor space. Jump and Fall are evaluated with the player supplying world altitude; Run has a flight phase.'
    ]
    dest.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print('Updated',dest)

if __name__=='__main__': finish()

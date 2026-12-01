"""Roster, source masters and stage destinations shared by Blender and the audit."""
from dataclasses import dataclass
from pathlib import Path
import json

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
EVAL = ROOT / "references" / "champion_eval"
WORK = ROOT / "references" / "champion_work"


@dataclass(frozen=True)
class MotionStyle:
    persona: str
    idle_width: float                 # Sole centre separation, metres
    idle_stagger: float               # Total fore/aft offset between soles
    idle_knee_deg: float
    walk_track_x: float               # Full track width, metres
    run_track_x: float
    walk_frames: int                  # Cycle length on the source 48 Hz clock
    run_frames: int
    walk_stride_scale: float          # Relative to 1.45 m walk / 2.50 m jog cycles
    run_stride_scale: float
    walk_lift_scale: float
    run_lift_scale: float
    heel_pitch_scale: float
    hip_sway_m: float
    run_lean_deg: float               # Sagittal inclination from hips to neck
    spine_pitch_scale: float
    spine_yaw_scale: float
    breath_deg: float
    arm_swing_scale: float
    elbow_tuck: float
    shoulder_damp: float
    hand_curl: float
    jump_spread_x: float
    fall_spread_x: float
    jump_lift_scale: float
    fall_tuck_scale: float
    walk_source: str = "Walk_Formal_Loop"
    run_source: str = "Jog_Fwd_Loop"


@dataclass(frozen=True)
class Character:
    id: str
    height: float
    motion: MotionStyle
    eye_symmetry: bool = False
    eye_z: float | None = None
    has_ponytail: bool = False
    has_skirt: bool = True
    has_bust: bool = True
    is_male: bool = False

    @property
    def raw(self):
        return ROOT / "references" / self.id / "hunyuan_v36_2m_8k_raw.glb"

    @property
    def work(self):
        return WORK / self.id

    @property
    def eval_dir(self):
        return EVAL / self.id

    @property
    def desktop(self):
        return ROOT / "godot" / "assets" / (self.id + ".glb")

    @property
    def web(self):
        return self.desktop.with_stem(self.id + "_web")


PROFILES = {c.id: c for c in (
    Character("hero_male_e", 1.82, MotionStyle(
        "冷峻校园男神", idle_width=.24, idle_stagger=.026, idle_knee_deg=13.5,
        walk_track_x=.17, run_track_x=.16, walk_frames=40, run_frames=30,
        walk_stride_scale=1.13, run_stride_scale=1.10, walk_lift_scale=1.05,
        run_lift_scale=1.05, heel_pitch_scale=.92, hip_sway_m=.005,
        run_lean_deg=15.5, spine_pitch_scale=.56, spine_yaw_scale=.53, breath_deg=.38,
        arm_swing_scale=.95, elbow_tuck=.80, shoulder_damp=.42, hand_curl=1.06,
        jump_spread_x=.62, fall_spread_x=.60, jump_lift_scale=.38, fall_tuck_scale=.46,
    ), has_skirt=False, has_bust=False, is_male=True),
    Character("hero_female_b", 1.70, MotionStyle(
        "高马尾甜酷女神", idle_width=.18, idle_stagger=.025, idle_knee_deg=13.5,
        walk_track_x=.13, run_track_x=.13, walk_frames=36, run_frames=29,
        walk_stride_scale=.98, run_stride_scale=.99, walk_lift_scale=.92,
        run_lift_scale=.90, heel_pitch_scale=.82, hip_sway_m=.011,
        run_lean_deg=11.5, spine_pitch_scale=.43, spine_yaw_scale=.45, breath_deg=.53,
        arm_swing_scale=.84, elbow_tuck=.90, shoulder_damp=.35, hand_curl=.91,
        jump_spread_x=.43, fall_spread_x=.42, jump_lift_scale=.23, fall_tuck_scale=.36,
    ), eye_symmetry=True, has_ponytail=True),
    Character("hero_female_a", 1.72, MotionStyle(
        "黑长卷高定御姐", idle_width=.16, idle_stagger=.050, idle_knee_deg=12.8,
        walk_track_x=.10, run_track_x=.105, walk_frames=40, run_frames=31,
        walk_stride_scale=.93, run_stride_scale=.92, walk_lift_scale=.71,
        run_lift_scale=.72, heel_pitch_scale=.60, hip_sway_m=.014,
        run_lean_deg=8.5, spine_pitch_scale=.32, spine_yaw_scale=.32, breath_deg=.32,
        arm_swing_scale=.66, elbow_tuck=.94, shoulder_damp=.26, hand_curl=.86,
        jump_spread_x=.39, fall_spread_x=.38, jump_lift_scale=.18, fall_tuck_scale=.28,
    )),
    Character("hero_female_c", 1.70, MotionStyle(
        "清冷学院女神", idle_width=.16, idle_stagger=.019, idle_knee_deg=13.,
        walk_track_x=.11, run_track_x=.11, walk_frames=38, run_frames=30,
        walk_stride_scale=.87, run_stride_scale=.87, walk_lift_scale=.76,
        run_lift_scale=.76, heel_pitch_scale=.72, hip_sway_m=.007,
        run_lean_deg=8., spine_pitch_scale=.27, spine_yaw_scale=.28, breath_deg=.23,
        arm_swing_scale=.60, elbow_tuck=.96, shoulder_damp=.23, hand_curl=.80,
        jump_spread_x=.38, fall_spread_x=.37, jump_lift_scale=.16, fall_tuck_scale=.25,
    )),
    Character("hero_female_d", 1.70, MotionStyle(
        "新中式冷美人", idle_width=.15, idle_stagger=.036, idle_knee_deg=12.5,
        walk_track_x=.09, run_track_x=.095, walk_frames=39, run_frames=29,
        walk_stride_scale=.76, run_stride_scale=.83, walk_lift_scale=.56,
        run_lift_scale=.53, heel_pitch_scale=.45, hip_sway_m=.006,
        run_lean_deg=6.5, spine_pitch_scale=.22, spine_yaw_scale=.22, breath_deg=.26,
        arm_swing_scale=.48, elbow_tuck=.98, shoulder_damp=.18, hand_curl=.76,
        jump_spread_x=.35, fall_spread_x=.35, jump_lift_scale=.13, fall_tuck_scale=.21,
    ), eye_symmetry=True, eye_z=1.582),
)}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

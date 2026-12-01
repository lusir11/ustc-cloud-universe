# Champion character pipeline

Run from the campus project root in PowerShell. Blender handles mesh and motion stages. The host Python needs NumPy, SciPy and Pillow. The following paths match this workstation.

```powershell
$driver = 'D:\AI\ComfyUI_windows_portable-G313\python_embeded\python.exe'
$pipeline = 'blender/scripts/champion_rig_pipeline/run.py'
$env:OPENBLAS_NUM_THREADS = '1'
& $driver -B $pipeline
```

Preparation uses the CPython 3.13 Windows wheel for PyMeshLab. To provision a fresh checkout with the Blender version used here, run the following command with a 64-bit CPython 3.13 interpreter.

```powershell
python -m pip install --only-binary=:all: --no-deps --target references/champion_work/packages pymeshlab==2025.7.post1
```

The default build reads the five raw masters in the order in `config.py`. Each actor progresses through preparation, geometry, rig, motion export, WebGL texture reduction, exported-asset audits, EEVEE rendering and publication. The full run ends with a Godot project import, native scene loading and a roster summary.

To add a Hunyuan roster member, place its master at `references/<id>/hunyuan_v36_2m_8k_raw.glb` and add a `Character` entry with its height and garment, hair and bust flags. The fitter measures both sides of the normalized mesh, intersects the hand triangles along each measured hand axis, and uses the actual outsole for contact. The garment pass samples the albedo and the local garment contours to locate the waistband and hem.

To rebake motion and everything downstream from a saved rig, or repeat the Godot import on the published roster, use:

```powershell
& $driver -B $pipeline hero_male_e --from-stage export
& $driver -B $pipeline --engine-only
```

Use `--through` to stop after a named stage. Stage logs, the three Blender checkpoints and staged GLBs are in `references/champion_work/<id>`. Desktop and web files publish to `godot/assets`. Reports and contact sheets are in `references/champion_eval/<id>`.

## Measurement conventions

- The foot audit skins exported vertices at each baked key and halfway between keys. Stance error is the largest absolute floor distance of the lowest point on each supporting foot. Flat-plant drift measures the worst displacement of an individual tread vertex across a continuous plant, including controller travel. Rolling contact uses the median horizontal displacement of low tread vertices present at consecutive keys. Fall is airborne.
- The loop audit compares joint positions and orientations at both ends of Idle, Walk, Run and Fall. Jump includes takeoff and recovery.
- The Godot stage sets each scene's animation import rate to the authored 384 Hz and disables key reduction on its AnimationPlayer. The native audit seeks each imported desktop and web clip at 768 Hz and measures the skinned soles using Godot's own boot vertices and skeleton transforms.
- The deformation report measures hand/garment triangle crossings and gaps at shared sewn vertices. It also reports edge elongation inside each mesh for locating stretched folds.
- WebGL reuses the desktop mesh and animation buffers. The texture conversion averages albedo in linear light, filters roughness and metallic as data, and renormalizes tangent-space normals. Both GLB material dictionaries are checked against the source ORM red-channel mean.
- Godot spring names come from `player_avatar.gd`: `Hair_Ponytail_01..05`, `Skirt_<sector>_01..02` and `Bust_L/R`. The profile selects which chains to include.

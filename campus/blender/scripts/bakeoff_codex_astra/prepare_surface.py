"""Prepare the UV-preserving, eye-corrected rest surface from the supplied 2M source."""

import gc
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
BASE = HERE.parents[2]
WORK = BASE / "references/bakeoff_char01/codex_astra/work"
RAW = BASE / "references/hero_female_b/hunyuan_v36_2m_8k_raw.glb"
sys.path.insert(0, str(HERE.parent))

import bpy
import numpy as np
import build_aaa_hero as reference


def prepare():
    WORK.mkdir(exist_ok=True, parents=True)
    mesh = reference.import_and_normalize(str(RAW), 1.7)
    source = reference.find_pbr_images(mesh.data.materials[0])
    arrays = {}
    for channel, image in source.items():
        image.scale(4096, 4096)
        arrays[channel] = reference.image_to_numpy(image)
    reference.apply_eye_symmetry_and_polish(mesh, arrays, 1.7, True)
    for channel, image in source.items():
        data = arrays.pop(channel)
        if channel == "normal":
            for block in np.array_split(data, 32):
                normal = block[:, :, :3] * 2.0 - 1.0
                normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-8)
                block[:, :, :3] = normal * 0.5 + 0.5
        replacement = reference.replace_blender_image(
            image, data, f"Character01_{channel}_4096", "sRGB" if channel == "albedo" else "Non-Color"
        )
        replacement.file_format = "PNG"
        bpy.data.images.remove(image)
        del data
    gc.collect()
    reference.decimate_preserving_face(mesh, 71400, 1.7)
    reference.orient_for_godot(mesh)
    mesh.name = "PreparedSurface"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(WORK / "prepared_surface.blend"), compress=False)


if __name__ == "__main__":
    prepare()

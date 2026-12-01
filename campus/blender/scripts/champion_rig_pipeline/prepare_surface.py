"""Weld, normalize and prepare a UV-preserving 4K rest surface from a roster master."""
from pathlib import Path
import gc
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import bpy
import numpy as np
import build_aaa_hero as reference


def prepare(profile):
    profile.work.mkdir(exist_ok=True, parents=True)
    mesh = reference.import_and_normalize(str(profile.raw), profile.height)
    source = reference.find_pbr_images(mesh.data.materials[0])
    if set(source) != {"albedo", "orm", "normal"}:
        raise ValueError(f"{profile.id}: incomplete PBR channels {sorted(source)}")
    arrays = {}
    for channel, image in source.items():
        image.scale(4096, 4096)
        arrays[channel] = reference.image_to_numpy(image)
    if profile.eye_symmetry:
        reference.apply_eye_symmetry_and_polish(mesh, arrays, profile.height, True, eye_z=profile.eye_z)
    for channel, image in source.items():
        data = arrays.pop(channel)
        if channel == "normal":
            for block in np.array_split(data, 32):
                normal = block[:, :, :3] * 2.0 - 1.0
                normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-8)
                block[:, :, :3] = normal * 0.5 + 0.5
        replacement = reference.replace_blender_image(
            image, data, f"{profile.id}_{channel}_4096", "sRGB" if channel == "albedo" else "Non-Color"
        )
        replacement.file_format = "PNG"
        bpy.data.images.remove(image)
        del data
    gc.collect()
    from detail import reduce_surface
    reduce_surface(mesh)
    reference.orient_for_godot(mesh)
    # Decimation can shift the extremal sole or hair vertex. Normalize once here
    # so all subsequent fitted contours, bones and skin weights share this frame.
    co = np.empty((len(mesh.data.vertices), 3), dtype=np.float32)
    mesh.data.vertices.foreach_get("co", co.ravel())
    co[:, 0] -= (co[:, 0].min() + co[:, 0].max()) / 2
    co[:, 2] -= co[:, 2].min()
    co *= profile.height / co[:, 2].max()
    mesh.data.vertices.foreach_set("co", co.ravel())
    mesh.data.update()
    mesh.name = "PreparedSurface"
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(profile.work / "prepared_surface.blend"), compress=False)
    return mesh


if __name__ == "__main__":
    from config import PROFILES
    prepare(PROFILES[sys.argv[sys.argv.index("--") + 1]])

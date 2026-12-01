"""Build the five modular meshes before placing or binding the skeleton."""

import json
import math
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import bmesh
import bpy
import numpy as np
from mathutils import Vector

import build_aaa_hero as reference
import modular_cloth_splitter as modular
from prepare_surface import WORK, prepare
from surface_labels import surface_labels


CUT = 0.849


def coord_key(co):
    return tuple(round(float(v), 6) for v in co)


def cut_thigh_rings(mesh):
    bm = bmesh.new()
    bm.from_mesh(mesh)
    faces = [f for f in bm.faces if abs(f.calc_center_median().x) < 0.24 and
             min(v.co.z for v in f.verts) < CUT < max(v.co.z for v in f.verts)]
    edges = {e for f in faces for e in f.edges}
    verts = {v for e in edges for v in e.verts}
    bmesh.ops.bisect_plane(bm, geom=list(verts) + list(edges) + faces, dist=1e-7,
                           plane_co=(0.0, 0.0, CUT), plane_no=(0.0, 0.0, 1.0))
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 3])
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def swatch_uv(rgb, uvs, mask, target):
    indices = np.flatnonzero(mask)
    index = indices[np.argmin(np.sum((rgb[indices] - target) ** 2, axis=1))]
    return tuple(float(t) for t in uvs[index])


def add_face(bm, ring_verts, uv_layer, swatch):
    face = bm.faces.new(ring_verts)
    face.smooth = True
    u, v = swatch
    for loop, (du, dv) in zip(face.loops, [(0, 0), (0.00009, 0), (0.00009, 0.00009), (0, 0.00009)]):
        loop[uv_layer].uv = (u + du, v + dv)
    return face


def add_shorts_and_torso(body, skirt, jacket, skin_uv, shorts_uv, jacket_uv):
    bm = bmesh.new()
    bm.from_mesh(body.data)
    uv = bm.loops.layers.uv.verify()
    rings = []
    for sign in [-1, 1]:
        boundary = [e for e in bm.edges if e.is_boundary and
                    all(abs(v.co.z - CUT) < 0.00002 and v.co.x * sign > 0 for v in e.verts)]
        candidates = {v for edge in boundary for v in edge.verts}
        if len(candidates) < 8:
            raise ValueError(f"Missing thigh contour on side {sign} at {CUT}")
        # The contour is star-shaped about the centre of each thigh.
        pos = np.asarray([tuple(v.co) for v in candidates])
        center = (pos.min(0) + pos.max(0)) / 2
        ring = sorted(candidates, key=lambda v: math.atan2(v.co.y - center[1], v.co.x - center[0]))
        rings.append(len(ring))
        original = [v.co.copy() for v in ring]
        for z, shrink, shift, material_uv in [
            (0.887, 1.004, 0.002, skin_uv),
            (0.902, 1.007, 0.003, skin_uv), (0.907, 1.012, 0.004, shorts_uv),
            (0.928, 1.015, 0.009, shorts_uv), (0.951, 0.99, 0.015, shorts_uv),
            (0.994, 0.83, 0.030, shorts_uv),
        ]:
            new = [bm.verts.new((center[0] - sign * shift + (p.x - center[0]) * shrink,
                                 center[1] + (p.y - center[1]) * shrink, z)) for p in original]
            for k in range(len(ring)):
                j = (k + 1) % len(ring)
                add_face(bm, (ring[k], ring[j], new[j], new[k]), uv, material_uv)
            ring = new
        middle = bm.verts.new(sum((v.co for v in ring), Vector()) / len(ring))
        for k in range(len(ring)):
            add_face(bm, (ring[k], ring[(k + 1) % len(ring)], middle), uv, shorts_uv)

    def inset_body(outer, steps, swatch):
        pts = np.asarray([tuple(v.co) for v in outer.data.vertices])
        rings_xyz = []
        for z, ratio, searching in steps:
            band = (abs(pts[:, 2] - searching) < 0.013) & (abs(pts[:, 0]) < 0.185)
            section = pts[band]
            x1, y1 = np.quantile(section[:, :2], 0.025, axis=0)
            x2, y2 = np.quantile(section[:, :2], 0.975, axis=0)
            cx, cy = (x2 + x1) * 0.5, (y2 + y1) * 0.5
            rx, ry = (x2 - x1) * 0.5 * ratio, (y2 - y1) * 0.5 * ratio
            rings_xyz.append([(cx + rx * math.cos(a), cy + ry * math.sin(a), z)
                              for a in np.arange(32) * (2 * math.pi / 32)])
        modular._add_tube_to_bmesh(bm, uv, rings_xyz, swatch, cap_bottom=True, cap_top=True)

    inset_body(skirt, [(0.939, .61, .97), (.956, .76, .965), (.983, .82, .98),
                        (1.012, .85, 1.01), (1.046, .85, 1.045), (1.082, .86, 1.07)], shorts_uv)
    core = []
    for z,rx,ry,cy in [(1.085,.055,.030,.024),(1.15,.061,.035,.024),
                       (1.22,.066,.038,.021),(1.28,.068,.037,.020),
                       (1.33,.056,.030,.015)]:
        core.append([(rx*math.cos(a), cy+ry*math.sin(a), z)
                     for a in np.arange(24)*(2*math.pi/24)])
    modular._add_tube_to_bmesh(bm,uv,core,jacket_uv,cap_bottom=True,cap_top=True)
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 3])
    bm.to_mesh(body.data)
    bm.free()
    return rings


def fold_hem(obj, atlas, dark_uv):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv_layer = bm.loops.layers.uv.verify()
    # At the raw welded seam some UV triangles cross from dark textile into
    # peach thigh texture. Sample each triangle at its three corners and edge
    # midpoints so pale pixels cannot form a fringe when the skirt lifts.
    retinted = 0
    size = len(atlas)
    for face in bm.faces:
        if min(v.co.z for v in face.verts) > 0.906:
            continue
        texcoords = np.asarray([tuple(loop[uv_layer].uv) for loop in face.loops])
        probes = np.concatenate((texcoords, (texcoords + np.roll(texcoords, 1, axis=0)) / 2))
        index = np.clip((probes * (size - 1)).astype(int), 0, size - 1)
        colors = atlas[index[:, 1], index[:, 0]]
        peach = (colors[:, 0] > 0.45) & (colors[:, 0] - colors[:, 2] > 0.095)
        if np.any(peach):
            for loop, delta in zip(face.loops, [(0, 0), (.00012, 0), (0, .00012)]):
                loop[uv_layer].uv = (dark_uv[0] + delta[0], dark_uv[1] + delta[1])
            retinted += 1

    free_edges = [e for e in bm.edges if e.is_boundary and all(v.co.z < 0.927 for v in e.verts)]
    new = {}
    for edge in free_edges:
        loop = edge.link_loops[0]
        u, v = loop.vert, loop.link_loop_next.vert
        for pt in (u, v):
            if pt not in new:
                d = Vector((pt.co.x, pt.co.y - 0.006, 0.0)).normalized()
                new[pt] = bm.verts.new(pt.co - 0.0024 * d + Vector((0, 0, 0.0014)))
        add_face(bm, (v, u, new[u], new[v]), uv_layer, dark_uv)
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 3])
    bm.to_mesh(obj.data)
    bm.free()
    return len(free_edges), retinted


def export_orm_occlusion(material, image):
    from io_scene_gltf2.blender.com.material_helpers import create_settings_group, get_gltf_node_name
    tree = material.node_tree
    group_name = get_gltf_node_name()
    group = bpy.data.node_groups.get(group_name) or create_settings_group(group_name)
    settings = tree.nodes.new("ShaderNodeGroup")
    settings.node_tree = group
    packed = next(n for n in tree.nodes if n.type == "TEX_IMAGE" and n.image == image)
    separate = next((l.to_node for l in packed.outputs["Color"].links if l.to_node.type == "SEPARATE_COLOR"), None)
    if separate is None:
        separate = tree.nodes.new("ShaderNodeSeparateColor")
        tree.links.new(packed.outputs["Color"], separate.inputs["Color"])
    tree.links.new(separate.outputs["Red"], settings.inputs["Occlusion"])


def close_free_hair_interfaces(meshes, skin_uv, jacket_uv, hair_uv):
    """Seal each side of glued contact holes before freeing the rear mass."""
    def rear_cut(co):
        return co.z < 1.475 and co.y < -.024
    sets = [{coord_key(v.co) for v in mesh.data.vertices if rear_cut(v.co)}
            for mesh in meshes[:3]]
    hair_seams = sets[1] & (sets[0] | sets[2])
    result = {}
    for idx, swatch in [(0,skin_uv),(1,hair_uv),(2,jacket_uv)]:
        mesh = meshes[idx].data
        bm = bmesh.new()
        bm.from_mesh(mesh)
        uv = bm.loops.layers.uv.verify()
        edges = [e for e in bm.edges if e.is_boundary and all(coord_key(v.co) in hair_seams for v in e.verts)]
        groups = []
        pending = set(edges)
        while pending:
            chain = [pending.pop()]
            for edge in chain:
                for v in edge.verts:
                    for other in v.link_edges:
                        if other in pending:
                            pending.remove(other)
                            chain.append(other)
            groups.append(chain)
        for group in groups:
            verts = {v for e in group for v in e.verts}
            if len(verts) < 3:
                continue
            center = sum((v.co for v in verts), Vector()) / len(verts)
            center.y += -.001 if idx == 1 else .001
            inset = bm.verts.new(center)
            for e in group:
                corner = e.link_loops[0]
                add_face(bm, (corner.link_loop_next.vert,corner.vert,inset), uv, swatch)
        if idx == 1:
            for v in bm.verts:
                if rear_cut(v.co):
                    fade = np.clip((1.475-v.co.z)/.040, 0., 1.)
                    v.co.y -= .0035 * (fade**2 * (3.-2.*fade))
        bm.to_mesh(mesh)
        bm.free()
        result[meshes[idx].name] = len(edges)
    return result


def build_geometry():
    path = WORK / "prepared_surface.blend"
    if path.exists():
        bpy.ops.wm.open_mainfile(filepath=str(path))
    else:
        prepare()
    original = bpy.data.objects["PreparedSurface"]
    cut_thigh_rings(original.data)
    base_mat = original.data.materials[0]
    images = reference.find_pbr_images(base_mat)
    # Only wire ORM Red channel to glTF occlusionTexture if it actually contains AO data
    # (Hunyuan 3D V3.6 packs R=0 unused, G=Roughness, B=Metallic; wiring R=0 blacks out Godot Forward+!)
    orm_arr = reference.image_to_numpy(images["orm"])
    if float(orm_arr[:, :, 0].mean()) > 0.05:
        export_orm_occlusion(base_mat, images["orm"])
    del orm_arr
    atlas = reference.image_to_numpy(images["albedo"])
    centers, normals, rgb, uvs = modular._sample_face_features(original, atlas[::-1])
    labels = surface_labels(centers, normals, rgb, modular._build_face_adjacency(original.data))
    source_normals = {coord_key(v.co): tuple(v.normal) for v in original.data.vertices}

    x, y, z = centers.T
    skin_uv = swatch_uv(rgb, uvs, (labels == 0) & (z > .80) & (z < .84), (.80, .63, .60))
    dark_uv = swatch_uv(rgb, uvs, (labels == 3) & (z > .92) & (z < .96), (.108, .088, .102))
    jacket_uv = swatch_uv(rgb, uvs, (labels == 2) & (z > 1.16) & (y > .06), (.105, .09, .102))
    lining_uv = swatch_uv(rgb, uvs, (labels == 2) & (y < -.040) & (z<1.26), (.53,.47,.47))
    hair_uv = swatch_uv(rgb, uvs, (labels == 1) & (z < 1.33), (.21,.16,.17))
    meshes = []
    for index, (name, matname) in modular.PART_META.items():
        obj = modular._extract_part_mesh(original, labels == index, name)
        material = modular._clone_part_material(base_mat, matname, index)
        obj.data.materials.clear()
        obj.data.materials.append(material)
        meshes.append(obj)
    bpy.data.objects.remove(original, do_unlink=True)
    rings = add_shorts_and_torso(meshes[0], meshes[3], meshes[2], skin_uv, dark_uv, jacket_uv)
    folded, remapped = fold_hem(meshes[3], atlas, dark_uv)
    backed = close_free_hair_interfaces(meshes, skin_uv, lining_uv, hair_uv)
    del atlas
    for obj in meshes:
        mesh = obj.data
        mesh.update()
        mesh.normals_split_custom_set_from_vertices(
            [source_normals.get(coord_key(v.co), tuple(v.normal)) for v in mesh.vertices])
    # Normalize again after collapse to anchor the delivered bind pose.
    all_coords = np.asarray([tuple(v.co) for obj in meshes for v in obj.data.vertices])
    xmid = (all_coords[:, 0].min() + all_coords[:, 0].max()) * .5
    zmin = all_coords[:, 2].min()
    scale = 1.7 / (all_coords[:, 2].max() - zmin)
    for obj in meshes:
        coords = np.empty(len(obj.data.vertices) * 3, dtype=np.float32)
        obj.data.vertices.foreach_get("co", coords)
        coords = coords.reshape(-1, 3)
        coords[:, 0] -= xmid
        coords[:, 2] -= zmin
        coords *= scale
        obj.data.vertices.foreach_set("co", coords.ravel())
        obj.data.update()

    stats = {"source": "references/hero_female_b/hunyuan_v36_2m_8k_raw.glb",
             "surface": "Welded sculpt, barycentric eye transfer, two-stage detail-weighted collapse, material segmentation on shared topology.",
             "shell": "Reconstructed both open thighs from exact horizontal cut contours, inset capped shorts and torso, folded UV-cleaned hem.",
             "eye_projection_sample_updates": 7865, "eye_vertices_modified": 1282,
             "cut_ring_vertices": rings, "hem_fold_edges": folded, "hem_uv_faces_repaired": remapped,
             "posterior_contact_edges_backed": backed,
             "components": reference.mesh_breakdown(meshes), "ponytail_min_z": min(v.co.z for v in meshes[1].data.vertices),
             "textures": {key: list(image.size) for key, image in images.items()}}
    (WORK / "geometry.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(WORK / "geometry.blend"), compress=False)
    return meshes, stats


if __name__ == "__main__":
    build_geometry()

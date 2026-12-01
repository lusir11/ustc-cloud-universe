"""Modularize a welded character and reconstruct hidden surfaces at moving seams."""
import math
import sys
from pathlib import Path
import bmesh
import bpy
import numpy as np
from mathutils import Vector

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import build_aaa_hero as reference
import modular_cloth_splitter as modular
from config import write_json
from prepare_surface import prepare
from surface_labels import garment_fit, surface_labels


def key(co):
    return tuple(round(float(v), 6) for v in co)


def bisect_thighs(mesh, z, extent):
    bm = bmesh.new()
    bm.from_mesh(mesh)
    faces = [f for f in bm.faces if abs(f.calc_center_median().x) < extent and
             min(v.co.z for v in f.verts) < z < max(v.co.z for v in f.verts)]
    edges = {e for f in faces for e in f.edges}
    vertices = {v for e in edges for v in e.verts}
    bmesh.ops.bisect_plane(bm, geom=[*vertices, *edges, *faces], dist=1e-7,
                           plane_co=(0, 0, z), plane_no=(0, 0, 1))
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 3])
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()


def swatch(rgb, uvs, mask, color):
    candidates = np.flatnonzero(mask)
    if not len(candidates):
        raise ValueError("Empty material sampling region")
    idx = candidates[np.argmin(np.linalg.norm(rgb[candidates]-color, axis=1))]
    return tuple(uvs[idx])


def make_face(bm, vertices, uv, color):
    f = bm.faces.new(vertices)
    f.smooth = True
    for loop, (du, dv) in zip(f.loops, ((0, 0), (.00007, 0), (.00007, .00007), (0, .00007))):
        loop[uv].uv = (color[0]+du, color[1]+dv)
    return f


def shell_thighs(body, skirt, fit, profile, skin_uv, shorts_uv):
    bm = bmesh.new()
    bm.from_mesh(body.data)
    uv = bm.loops.layers.uv.verify()
    cut = fit['cut']
    waist = fit['waist']
    hem = fit['hem']
    h = profile.height
    ring_sizes = []
    for sign in (-1, 1):
        edges = [e for e in bm.edges if e.is_boundary and
                 all(abs(v.co.z-cut) < .000015 and sign*v.co.x > 0 for v in e.verts)]
        # Follow the measured cut edges in mesh order. Sorting a concave
        # contour by angle can connect unrelated neighbors and flip faces.
        incident = {}
        for e in edges:
            for v in e.verts:
                incident.setdefault(v, []).append(e)
        loops = []
        todo = set(edges)
        while todo:
            e = todo.pop()
            ring = list(e.verts)
            while ring[-1] != ring[0]:
                rest = [other for other in incident[ring[-1]] if other in todo]
                if not rest:
                    break
                e = rest[0]
                todo.remove(e)
                ring.append(e.other_vert(ring[-1]))
            if ring[-1] == ring[0]:
                loops.append(ring[:-1])
        if not loops:
            raise ValueError(f"{profile.id}: no closed thigh cut at {cut:.4f} on side {sign}")
        ring = max(loops, key=len)
        ring_sizes.append(len(ring))
        base = np.asarray([tuple(v.co) for v in ring])
        center = (base.min(0)+base.max(0))/2
        area = np.sum(base[:, 0]*np.roll(base[:, 1], -1)-base[:, 1]*np.roll(base[:, 0], -1))
        if area < 0:
            ring.reverse()
            base = base[::-1]
        rise = waist-cut
        # Body and shorts share the true thigh boundary. The leg openings,
        # glute volumes and capped shorts are contained inside the skirt.
        for fraction, scale, shift, material in [
                (.16, 1.0, .000, skin_uv), (.26, 1.0, .001, skin_uv),
                (.28, 1.01, .002, shorts_uv), (.46, .98, .006, shorts_uv),
                (.62, .92, .009, shorts_uv), (.77, .80, .014, shorts_uv)]:
            top = [bm.verts.new((center[0]+(p[0]-center[0])*scale-sign*shift*h,
                                 center[1]+(p[1]-center[1])*scale, cut+rise*fraction)) for p in base]
            for i, a in enumerate(ring):
                j = (i+1) % len(ring)
                make_face(bm, (a, ring[j], top[j], top[i]), uv, material)
            ring = top
        center_vert = bm.verts.new(sum((v.co for v in ring), Vector())/len(ring))
        for i, a in enumerate(ring):
            make_face(bm, (a, ring[(i+1) % len(ring)], center_vert), uv, shorts_uv)
    skirt_points = np.array([tuple(v.co) for v in skirt.data.vertices])
    rings = []
    for fraction, ratio in ((.43, .57), (.57, .72), (.72, .78), (.90, .83), (.985, .85)):
        z = cut+fraction*(waist-cut)
        band = skirt_points[abs(skirt_points[:, 2]-z) < .008*h]
        if len(band) < 8:
            continue
        low, high = np.quantile(band[:, :2], [.02, .98], axis=0)
        cx, cy = (low+high)/2
        rx, ry = (high-low)*ratio/2
        rings.append([(cx+rx*math.cos(t), cy+ry*math.sin(t), z) for t in np.arange(40)*math.tau/40])
    if len(rings) < 2:
        raise ValueError(f"{profile.id}: insufficient measured waistband sections")
    lining = bm.verts.layers.int.new("champion_pelvis_lining")
    existing_vertices = set(bm.verts)
    modular._add_tube_to_bmesh(bm, uv, rings, shorts_uv, cap_top=True, cap_bottom=True)
    for vert in bm.verts:
        if vert not in existing_vertices:
            vert[lining] = 1
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 3])
    bm.to_mesh(body.data)
    bm.free()
    return ring_sizes


def trim_hidden_skirt_surface(mesh, labels, centers, normals, rgb, fit, profile):
    """Remove original fused thigh/shorts infill concealed by the garment exterior.

    The torso center moves in depth with height. Cast an inward horizontal ray
    through each triangle centroid from outside that measured section. Recessed
    original faces behind the first woven layer become visible if left attached
    to the radial skirt bones when the thighs separate in Jump.
    """
    from mathutils.bvhtree import BVHTree
    indices = np.flatnonzero(labels == 3)
    points = [tuple(v.co) for v in mesh.vertices]
    faces = [list(mesh.polygons[int(i)].vertices) for i in indices]
    bvh = BVHTree.FromPolygons(points, faces, all_triangles=True)
    h = profile.height
    c = centers[indices]
    levels = np.linspace(fit['cut'], fit['waist'], 34)
    mid_y = []
    for z in levels:
        nearby = np.abs(c[:, 2]-z)
        section = c[nearby < .009*h, 1]
        if len(section) < 6:
            section = c[np.argsort(nearby)[:12], 1]
        mid_y.append(float(np.mean(np.quantile(section, [.03, .97]))))
    # Bare painted infill can also have been assigned to the skin mesh at
    # the inner waistband. Only remove it when the actual garment covers it.
    skin_in_slip = ((labels == 0) & (centers[:,2] > fit['cut']) &
                    (centers[:,2] < fit['waist']+.006*h) & (abs(centers[:,0]) < .136*h))
    candidates = np.r_[indices, np.flatnonzero(skin_in_slip)]
    removed = []
    for face in candidates:
        x, y, z = centers[face]
        skin_face = labels[face] == 0
        if not skin_face and z > fit['waist']-.020*h:
            continue
        yc = np.interp(z, levels, mid_y)
        radial = Vector((x, y-yc, 0)).normalized()
        origin = Vector((0, yc, z)) + .28*h*radial
        hit, _, _, _ = bvh.ray_cast(origin, -radial)
        if hit is None:
            continue
        depth = (hit - Vector(centers[face])).dot(radial)
        if skin_face:
            if depth > .0012*h:
                removed.append(face)
            continue
        r, g, b = rgb[face]
        warm = r > .45 and r-b > .074 and r-g > .056
        inward = radial.dot(Vector(normals[face])) < -.28
        if (depth > .014*h or
            (depth > .0035*h and (inward or warm)) or
            (warm and normals[face, 2] < -.38)):
            removed.append(face)
    labels[removed] = -1
    return len(removed)


def back_skirt_hair_openings(skirt, hair, swatch_uv):
    """Restore skirt surface occluded by a fused hair tip before adding the lining."""
    contacts = boundary_keys(hair)
    bm = bmesh.new()
    bm.from_mesh(skirt.data)
    uv = bm.loops.layers.uv.verify()
    pending = {e for e in bm.edges if e.is_boundary}
    added = 0
    while pending:
        loop = [pending.pop()]
        for edge in loop:
            for v in edge.verts:
                for other in v.link_edges:
                    if other in pending:
                        pending.remove(other)
                        loop.append(other)
        if not all(tuple(sorted(key(v.co) for v in e.verts)) in contacts for e in loop):
            continue
        # The source can contain a chord across the aperture, for which holes_fill
        # silently returns no face. Follow the actual boundary once, in opposite
        # winding to its first incident face, then tessellate the resulting polygon.
        boundary = set(loop)
        start = loop[0].link_loops[0]
        ring = [start.link_loop_next.vert,start.vert]
        boundary.remove(loop[0])
        while boundary:
            next_edge = next((e for e in ring[-1].link_edges if e in boundary),None)
            if next_edge is None:
                raise ValueError("Hair/skirt contact is not a closed boundary")
            boundary.remove(next_edge)
            ring.append(next_edge.other_vert(ring[-1]))
        if ring[-1] != ring[0]:
            raise ValueError("Open hair/skirt contact contour")
        # An inset centre also keeps the patch triangulation disjoint from pre-existing
        # diagonals between nonconsecutive boundary vertices.
        center = bm.verts.new(sum((v.co for v in ring[:-1]),Vector())/(len(ring)-1))
        for v,w in zip(ring,ring[1:]):
            make_face(bm,(v,w,center),uv,swatch_uv)
        added += len(loop)
    bm.to_mesh(skirt.data)
    bm.free()
    return added


def fold_skirt(obj, atlas, swatch_uv, fit, h):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv = bm.loops.layers.uv.verify()
    retinted = 0
    points = np.array([tuple(v.co) for v in bm.verts])
    center_y = np.median(points[:,1])
    def sector(x, y):
        return int(((math.atan2(y-center_y,x)+math.pi)/math.tau*64)) % 64
    bins = np.array([sector(x,y) for x,y,z in points])
    low_edge = []
    for k in range(64):
        band = np.isin(bins, [(k-1)%64,k,(k+1)%64])
        low_edge.append(np.quantile(points[band,2],.025))
    for f in bm.faces:
        center = f.calc_center_median()
        if min(v.co.z for v in f.verts) > low_edge[sector(center.x,center.y)]+.007*h:
            continue
        if not any(v.is_boundary for v in f.verts):
            continue
        tex = np.array([tuple(l[uv].uv) for l in f.loops])
        xy = np.concatenate([tex, (tex+np.roll(tex, 1, axis=0))/2])
        xy = (xy*(atlas.shape[0]-1)).astype(int).clip(0, atlas.shape[0]-1)
        r, g, b = atlas[xy[:, 1], xy[:, 0], :3].T
        if np.count_nonzero((r > .58) & (r-b > .125) & (r-g > .090)) >= 2:
            for loop, delta in zip(f.loops, ((0, 0), (.00009, 0), (0, .00009))):
                loop[uv].uv = (swatch_uv[0]+delta[0], swatch_uv[1]+delta[1])
            retinted += 1
    edge_count = sum(e.is_boundary and max(v.co.z for v in e.verts) < fit['hem']+.053*h for e in bm.edges)
    bm.to_mesh(obj.data)
    bm.free()
    # A continuous inner lining meets the outer face at every cut edge,
    # including the upper rim, pleat notches and the open wrap-skirt slit.
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new("Inward lining and folded hem", 'SOLIDIFY')
    # Mark only generated faces so their UVs can receive the measured dark
    # lining swatch. The exterior keeps its original floral or plaid atlas.
    obj.data.materials.append(obj.data.materials[0])
    mod.material_offset = 1
    mod.material_offset_rim = 1
    mod.solidify_mode = 'NON_MANIFOLD'
    mod.nonmanifold_thickness_mode = 'FIXED'
    mod.thickness = .0014*h
    mod.offset = -1
    mod.use_rim = True
    mod.use_even_offset = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    uv = bm.loops.layers.uv.verify()
    for face in bm.faces:
        if face.material_index == 0:
            continue
        face.material_index = 0
        for k, loop in enumerate(face.loops):
            dx, dy = ((0, 0), (.00007, 0), (.00007, .00007), (0, .00007))[k % 4]
            loop[uv].uv = (swatch_uv[0]+dx, swatch_uv[1]+dy)
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 3])
    open_edges = sum(e.is_boundary for e in bm.edges)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.materials.pop(index=1)
    return edge_count, retinted, open_edges


def seal_hair(meshes, fit, h, swatches):
    # Select exact coincident free edges from the initially welded sculpt. Complete
    # boundary loops are capped on both sides before hair can move independently.
    def boundary_edges(obj):
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        edges = {tuple(sorted(key(v.co) for v in e.verts)) for e in bm.edges if e.is_boundary}
        bm.free()
        return edges
    boundaries = [boundary_edges(m) for m in meshes[:3]]
    contacts = boundaries[1] & (boundaries[0] | boundaries[2])
    hair_points = np.asarray([tuple(v.co) for v in meshes[1].data.vertices])
    # Inspect only interfaces on the free hanging mass below the neck. The
    # scalp and face share the head bone and their border is already pinned.
    if hair_points[:, 2].min() >= fit['neck']-.035*h:
        return {m.name: 0 for m in meshes[:3]}
    contacts = {edge for edge in contacts if max(p[2] for p in edge) < fit['neck']-.006*h}
    counts = {}
    for idx in (0, 1, 2):
        obj = meshes[idx]
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        uv = bm.loops.layers.uv.verify()
        # Every backing face takes the opposite direction to the existing
        # boundary half-edge. A fan may share its centre only along a single
        # consistently directed trail. Fusing two trails at a branch can turn
        # an orientable back patch into a M?bius strip.
        shared = [e for e in bm.edges if e.is_boundary and
                  tuple(sorted(key(v.co) for v in e.verts)) in contacts]
        from collections import defaultdict
        outgoing, incoming = defaultdict(list), defaultdict(list)
        endpoints = {}
        for e in shared:
            loop = e.link_loops[0]
            a, b = loop.vert, loop.link_loop_next.vert
            outgoing[a].append(e)
            incoming[b].append(e)
            endpoints[e] = (a,b)
        def regular(v):
            return len(incoming[v]) == 1 and len(outgoing[v]) == 1
        starts = [e for e in shared if not regular(endpoints[e][0])]
        remaining = set(shared)
        for seed in starts + shared:
            if seed not in remaining:
                continue
            e = seed
            trail = []
            while e in remaining:
                a,b = endpoints[e]
                trail.append(e)
                remaining.remove(e)
                if not regular(b):
                    break
                e = outgoing[b][0]
            vs = {v for e in trail for v in e.verts}
            center = sum((v.co for v in vs), Vector())/len(vs)
            if len(vs)==2:
                into_surface = trail[0].link_faces[0].calc_center_median()-center
                center -= into_surface.normalized()*.0008*h
            center.y += (-1 if idx==1 else 1)*.0007*h
            inset = bm.verts.new(center)
            for e in trail:
                a,b = endpoints[e]
                make_face(bm,(b,a,inset),uv,swatches[idx])
        total = len(shared)
        bm.to_mesh(obj.data)
        bm.free()
        counts[obj.name] = total
    return counts


def boundary_keys(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    edges = {tuple(sorted(key(v.co) for v in edge.verts)) for edge in bm.edges if edge.is_boundary}
    bm.free()
    return edges


def source_junction_keys(mesh):
    edge_indices = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("edge_index", edge_indices)
    counts = np.bincount(edge_indices, minlength=len(mesh.edges))
    return {tuple(sorted(key(mesh.vertices[i].co) for i in mesh.edges[int(e)].vertices))
            for e in np.flatnonzero(counts > 2)}


def orient_extracted_surface(mesh, source_junctions):
    """Orient the extracted sheets, keeping source junctions as coincident seams when needed."""
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bad = [e for e in bm.edges if e.is_manifold and not e.is_contiguous]
    visited = set()
    reverse = []
    cuts = []
    for edge in bad:
        start = edge.link_faces[0]
        if start in visited:
            continue
        faces = [start]
        visited.add(start)
        edges = set()
        for f in faces:
            for e in f.edges:
                if not e.is_manifold:
                    continue
                edges.add(e)
                a, b = e.link_faces
                other = b if a == f else a
                if other not in visited:
                    faces.append(other)
                    visited.add(other)
        # Joining ordinary source edges first ensures a contradictory cycle
        # opens only at a pre-existing 3+-face sculpt junction. Duplicated
        # boundary coordinates and their UVs remain exactly coincident.
        ordered = sorted(edges, key=lambda e: (
            tuple(sorted(key(v.co) for v in e.verts)) in source_junctions, e.index))
        parent = {f:f for f in faces}
        parity = {f:False for f in faces}
        size = {f:1 for f in faces}
        def find(face):
            node, orientation = face, False
            while parent[node] != node:
                orientation ^= parity[node]
                node = parent[node]
            parent[face], parity[face] = node, orientation
            return node, orientation
        for e in ordered:
            a,b = e.link_faces
            ra,pa = find(a)
            rb,pb = find(b)
            change = pa ^ pb ^ (not e.is_contiguous)
            if ra == rb:
                if change:
                    if tuple(sorted(key(v.co) for v in e.verts)) not in source_junctions:
                        raise ValueError(f"{mesh.name}: winding cycle away from an original junction")
                    cuts.append(e)
            else:
                if size[ra] > size[rb]:
                    ra, rb = rb, ra
                parent[ra], parity[ra] = rb, change
                size[rb] += size[ra]
        sides = [[],[]]
        for f in faces:
            sides[int(find(f)[1])].append(f)
        reverse.extend(min(sides, key=lambda side: sum(f.calc_area() for f in side)))
    if cuts:
        bmesh.ops.split_edges(bm, edges=cuts)
    if reverse:
        bmesh.ops.reverse_faces(bm, faces=reverse)
    if cuts or reverse:
        bm.to_mesh(mesh)
    bm.free()
    return dict(winding_repaired_faces=len(reverse), split_original_junctions=len(cuts))


def winding_diagnostic(mesh):
    """Separate opposed winding on orientable patches from genuinely nonorientable junctions."""
    bm = bmesh.new()
    bm.from_mesh(mesh)
    opposed = [e for e in bm.edges if e.is_manifold and not e.is_contiguous]
    visited = set()
    orientable_faces = 0
    orientable_area = 0.0
    nonorientable = 0
    conflicting_edges = set()
    for seed in opposed:
        start = seed.link_faces[0]
        if start in visited:
            continue
        faces = [start]
        parity = {start: False}
        conflicts = set()
        for f in faces:
            for edge in f.edges:
                # Boundaries and 3+-face raw sculpt junctions have no unique
                # adjacent opposite face, so they cannot constrain winding.
                if not edge.is_manifold:
                    continue
                a, b = edge.link_faces
                neighbor = b if a == f else a
                expected = parity[f] ^ (not edge.is_contiguous)
                if neighbor not in parity:
                    parity[neighbor] = expected
                    faces.append(neighbor)
                elif parity[neighbor] != expected:
                    conflicts.add(edge)
        visited.update(faces)
        if conflicts:
            nonorientable += 1
            conflicting_edges.update(conflicts)
            continue
        area = [0.0, 0.0]
        count = [0, 0]
        for f in faces:
            side = int(parity[f])
            area[side] += f.calc_area()
            count[side] += 1
        small = int(area[1] < area[0])
        orientable_faces += count[small]
        orientable_area += area[small]
    stats = dict(
        same_direction_two_face_edges=len(opposed),
        smaller_orientable_patch_faces=orientable_faces,
        smaller_orientable_patch_area_mm2=round(orientable_area*1e6, 3),
        nonorientable_components=nonorientable,
        conflicting_edges_in_nonorientable_components=len(conflicting_edges))
    bm.free()
    return stats


def check_shells(meshes, profile, fit):
    if not profile.has_skirt:
        return {}
    body, hair, jacket = (boundary_keys(mesh) for mesh in meshes[:3])
    shared = hair & (body | jacket)
    return {
        "free_edges_at_thigh_reconstruction": sum(
            all(abs(p[2] - fit['cut']) < .000015 and abs(p[0]) < .15 * profile.height for p in e)
            for e in body),
        "unbacked_hair_contact_edges_below_nape": sum(
            max(p[2] for p in e) < fit['neck'] - .006 * profile.height for e in shared),
    }


def configure_occlusion(mat, image, red_mean):
    from io_scene_gltf2.blender.com.material_helpers import create_settings_group, get_gltf_node_name
    tree = mat.node_tree
    group_name = get_gltf_node_name()
    nodes = [n for n in tree.nodes if n.type == 'GROUP' and n.node_tree and n.node_tree.name == group_name]
    for node in nodes:
        for link in list(node.inputs['Occlusion'].links):
            tree.links.remove(link)
    if red_mean <= .05:
        return
    if nodes:
        settings = nodes[0]
    else:
        settings = tree.nodes.new("ShaderNodeGroup")
        settings.node_tree = bpy.data.node_groups.get(group_name) or create_settings_group(group_name)
    tex = next(n for n in tree.nodes if n.type == 'TEX_IMAGE' and n.image == image)
    sep = next(
        (link.to_node for link in tex.outputs['Color'].links if link.to_node.type == 'SEPARATE_COLOR'), None)
    if sep is None:
        sep = tree.nodes.new('ShaderNodeSeparateColor')
        tree.links.new(tex.outputs['Color'], sep.inputs['Color'])
    tree.links.new(sep.outputs['Red'], settings.inputs['Occlusion'])


def build_geometry(profile):
    cache = profile.work/'prepared_surface.blend'
    if cache.exists():
        bpy.ops.wm.open_mainfile(filepath=str(cache))
        original = bpy.data.objects["PreparedSurface"]
    else:
        original = prepare(profile)
    source_winding = winding_diagnostic(original.data)
    base = original.data.materials[0]
    images = reference.find_pbr_images(base)
    orm = reference.image_to_numpy(images['orm'])
    red_mean = float(orm[:, :, 0].mean(dtype=np.float64))
    del orm
    configure_occlusion(base, images['orm'], red_mean)
    atlas = reference.image_to_numpy(images['albedo'])
    c, n, rgb, uv = modular._sample_face_features(original, atlas[::-1])
    fit = garment_fit(c, rgb, profile)
    if profile.has_skirt:
        bisect_thighs(original.data, fit['cut'], .15*profile.height)
        c, n, rgb, uv = modular._sample_face_features(original, atlas[::-1])
    adjacent = modular._build_face_adjacency(original.data)
    labels = surface_labels(c, n, rgb, adjacent, profile, fit)
    infill_removed = (trim_hidden_skirt_surface(original.data, labels, c, n, rgb, fit, profile)
                     if profile.has_skirt else 0)
    source_junctions = source_junction_keys(original.data)
    normals = {key(v.co): tuple(v.normal) for v in original.data.vertices}
    meta = dict(modular.PART_META)
    if not profile.has_skirt:
        meta[3] = ("Hero_Cloth_Trousers", "Mat_Cloth_Trousers")
    meshes = []
    for idx, (name, matname) in meta.items():
        o = modular._extract_part_mesh(original, labels == idx, name)
        if o is None:
            raise ValueError(f"{profile.id} has empty component {name}")
        o.data.materials.clear()
        o.data.materials.append(modular._clone_part_material(base, matname, idx))
        meshes.append(o)
    bpy.data.objects.remove(original, do_unlink=True)
    z = c[:, 2]
    skin_domain = (labels == 0)
    if profile.has_skirt:
        skin_domain &= (z < fit['cut']) & (z > fit['cut']-.055*profile.height)
    skin = swatch(rgb, uv, skin_domain, [.8, .64, .59])
    jacket = swatch(rgb, uv, labels == 2, np.median(rgb[labels == 2], axis=0))
    hair = swatch(rgb, uv, labels == 1, np.median(rgb[labels == 1], axis=0))
    rings = []
    folded = repaired = 0
    open_skirt_edges = None
    backed_skirt_edges = 0
    if profile.has_skirt:
        dark = swatch(rgb, uv, labels == 3, [.095, .08, .10])
        rings = shell_thighs(meshes[0], meshes[3], fit, profile, skin, dark)
        if fit.get("high_contrast_waist"):
            backed_skirt_edges = back_skirt_hair_openings(meshes[3],meshes[1],dark)
        folded, repaired, open_skirt_edges = fold_skirt(meshes[3], atlas, dark, fit, profile.height)
    del atlas
    oriented = {o.name: orient_extracted_surface(o.data, source_junctions) for o in meshes}
    backed = seal_hair(meshes, fit, profile.height, [skin, hair, jacket])
    smooth_faces = 0
    total_faces = 0
    for o in meshes:
        # All components, including solidified inner folds, use smooth shading
        # with explicit split normals on geometrically opposed corners.
        o.data.polygons.foreach_set("use_smooth", np.ones(len(o.data.polygons), dtype=bool))
        o.data.update()
        mesh = o.data
        vertex_n = np.asarray([normals.get(key(v.co), tuple(v.normal))
                              for v in mesh.vertices], dtype=np.float32)
        loop_idx = np.empty(len(mesh.loops), np.int32)
        mesh.loops.foreach_get('vertex_index', loop_idx)
        corners = vertex_n[loop_idx].reshape(-1, 3, 3)
        face_normals = np.empty((len(mesh.polygons), 3), np.float32)
        mesh.polygons.foreach_get('normal', face_normals.ravel())
        # Correct back-facing split normals on thin folds without hardening
        # ordinary source shading or averaging across independently skinned seams.
        wrong = np.einsum('fij,fj->fi', corners, face_normals) < 0.015
        corners[wrong] = np.broadcast_to(face_normals[:, None, :], corners.shape)[wrong]
        mesh.normals_split_custom_set(corners.reshape(-1, 3).tolist())
        smooth = np.empty(len(mesh.polygons), dtype=bool)
        mesh.polygons.foreach_get("use_smooth", smooth)
        smooth_faces += int(smooth.sum())
        total_faces += len(smooth)
    shell_checks = check_shells(meshes, profile, fit)
    stats = dict(smooth_shaded_faces=smooth_faces, total_faces=total_faces,
                 smooth_shaded_pct=100*smooth_faces/total_faces, source=profile.raw.relative_to(profile.work.parents[2]).as_posix(), surface="UV-preserving welded source", eye_symmetry=profile.eye_symmetry,
                 garment_fit=fit, original_skirt_infill_removed=infill_removed, shell_checks=shell_checks, cut_ring_vertices=rings, hem_fold_edges=folded, hem_uv_faces_repaired=repaired,
                 skirt_open_edges=open_skirt_edges, skirt_hair_contact_edges_backed=backed_skirt_edges, posterior_contact_edges_backed=backed, orm_red_mean=red_mean,
                 occlusion_enabled=red_mean > .05, components=reference.mesh_breakdown(meshes),
                 textures={k: list(v.size) for k, v in images.items()})
    stats["winding_diagnostic"] = {
        "prepared_welded_surface": source_winding,
        "orientation_repairs": oriented,
        "modular_surfaces": {o.name: winding_diagnostic(o.data) for o in meshes},
    }
    write_json(profile.work/'geometry.json', stats)
    bpy.context.preferences.filepaths.save_version = 0
    bpy.ops.wm.save_as_mainfile(filepath=str(profile.work/'geometry.blend'), compress=False)
    return meshes, stats


if __name__ == '__main__':
    from config import PROFILES
    for character in sys.argv[sys.argv.index('--')+1:]:
        build_geometry(PROFILES[character])

"""Texture-coordinate-aware reduction of the welded, per-corner UV source."""
import os
import sys
import tempfile
from pathlib import Path
import numpy as np
import bpy


def reduce_surface(obj, target=74000):
    from config import WORK
    deps = Path(os.environ.get("CHAMPION_PYTHON_PACKAGES", str(WORK/"packages")))
    sys.path.append(str(deps))
    import pymeshlab
    mesh = obj.data
    mesh.calc_loop_triangles()
    tris = mesh.loop_triangles
    corners = np.empty((len(tris),3),dtype=np.int32)
    indices = np.empty_like(corners)
    tris.foreach_get("vertices",indices.ravel())
    tris.foreach_get("loops",corners.ravel())
    p = np.empty((len(mesh.vertices),3),np.float32)
    mesh.vertices.foreach_get("co",p.ravel())
    uv = np.empty((len(mesh.loops),2),np.float32)
    mesh.uv_layers.active.data.foreach_get("uv",uv.ravel())
    ms = pymeshlab.MeshSet()
    height = float(np.ptp(p[:,2]))
    # The front half of the skull contains thin, independent UV islands for the
    # eyelids, iris, nostril and vermilion. Reserve finer triangles for these islands.
    skull = (p[:,2]>.845*height) & (p[:,2]<.955*height) & (abs(p[:,0])<.06*height)
    front = float(np.percentile(p[skull,1],57))
    # A wedge includes its texture index. The PyMeshLab array constructor only
    # assigns UV coordinates. The PLY loader reads both fields for each face.
    with tempfile.TemporaryDirectory(dir=WORK) as scratch:
        path = Path(scratch)/"surface.ply"
        (path.parent/"atlas.ppm").write_bytes(b"P6\n1 1\n255\n\xff\xff\xff")
        with path.open("wb") as stream:
            header = ("ply\nformat binary_little_endian 1.0\ncomment TextureFile atlas.ppm\n"
                f"element vertex {len(p)}\nproperty float x\nproperty float y\nproperty float z\n"
                f"element face {len(tris)}\nproperty list uchar int vertex_indices\n"
                "property list uchar float texcoord\nproperty int texnumber\nend_header\n")
            stream.write(header.encode("ascii"))
            p.tofile(stream)
            dtype = [("n","u1"),("v","<i4",3),("m","u1"),("uv","<f4",(3,2)),("atlas","<i4")]
            for start in range(0,len(tris),65536):
                end = min(start+65536,len(tris))
                batch = np.zeros(end-start,dtype=dtype)
                batch["n"],batch["m"] = 3,6
                batch["v"],batch["uv"] = indices[start:end],uv[corners[start:end]]
                batch.tofile(stream)
        ms.load_new_mesh(str(path))
    del p, indices, corners, uv
    # Reduce dense source tessellation before reserving the facial region.
    # The selected filter's target counts selected faces only.
    ms.meshing_decimation_quadric_edge_collapse_with_texture(
        targetfacenum=min(len(tris), 410000), preservenormal=True, extratcoordw=2., qualitythr=.3)
    reducible = f"z0<={.845*height} || z0>={.958*height} || abs(x0)>={.057*height} || y0>={front}"
    ms.compute_selection_by_condition_per_face(condselect=reducible)
    preserved = ms.current_mesh().face_number()-ms.current_mesh().selected_face_number()
    print(f"Retaining {preserved:,} facial triangles",flush=True)
    ms.meshing_decimation_quadric_edge_collapse_with_texture(
        targetfacenum=target, preservenormal=True, extratcoordw=2.0, qualitythr=.3, selected=True)
    result = ms.current_mesh()
    result.compact()
    p = result.vertex_matrix().astype(np.float32)
    f = result.face_matrix().astype(np.int32)
    uv = result.wedge_tex_coord_matrix().astype(np.float32)
    print(f"UV-weighted reduction {len(tris):,} to {len(f):,} triangles",flush=True)
    out = bpy.data.meshes.new("ReducedSurface")
    out.vertices.add(len(p))
    out.vertices.foreach_set("co",p.ravel())
    out.loops.add(f.size)
    out.loops.foreach_set("vertex_index",f.ravel())
    out.polygons.add(len(f))
    out.polygons.foreach_set("loop_start",np.arange(0,f.size,3,dtype=np.int32))
    out.polygons.foreach_set("use_smooth",np.ones(len(f),dtype=bool))
    out.uv_layers.new(name="UVMap").data.foreach_set("uv",uv.ravel())
    out.update(calc_edges=True)
    for mat in mesh.materials:
        out.materials.append(mat)
    obj.data=out
    bpy.data.meshes.remove(mesh)

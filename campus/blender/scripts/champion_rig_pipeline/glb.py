"""Embedded glTF buffers and texture-only WebGL derivative."""
import io
import json
import struct

import numpy as np
from PIL import Image, ImageStat


class Container:
    def __init__(self, path):
        with path.open("rb") as stream:
            magic, version, size, n, tag = struct.unpack("<4s4I", stream.read(20))
            if (magic, version, size, tag) != (b"glTF", 2, path.stat().st_size, 0x4e4f534a):
                raise ValueError(f"Invalid GLB header in {path}")
            self.doc = json.loads(stream.read(n))
            length, kind = struct.unpack("<2I", stream.read(8))
            self.binary = memoryview(stream.read(length))
            if kind != 0x004e4942 or len(self.binary) != length:
                raise ValueError(f"Invalid GLB binary chunk in {path}")

    def view(self, i):
        v = self.doc["bufferViews"][i]
        start = v.get("byteOffset", 0)
        return self.binary[start:start + v["byteLength"]]

    def image(self, i):
        return Image.open(io.BytesIO(self.view(self.doc["images"][i]["bufferView"])))

    def source(self, texture):
        return self.doc["textures"][texture["index"]]["source"]

    def texture_roles(self):
        roles = {}
        for material in self.doc["materials"]:
            pbr = material["pbrMetallicRoughness"]
            for role, binding in (("albedo", pbr.get("baseColorTexture")),
                                  ("orm", pbr.get("metallicRoughnessTexture")),
                                  ("orm", material.get("occlusionTexture")),
                                  ("normal", material.get("normalTexture"))):
                if binding is not None:
                    source = self.source(binding)
                    if roles.setdefault(source, role) != role:
                        raise ValueError("Image shared between incompatible color spaces")
        return roles


def source_ao(path):
    raw = Container(path)
    pbr = raw.doc["materials"][0]["pbrMetallicRoughness"]
    with raw.image(raw.source(pbr["metallicRoughnessTexture"])) as image:
        return ImageStat.Stat(image.getchannel("R")).mean[0] / 255


def reduce_texture(image, role):
    """Box filter 2:1. Integrate albedo in linear light and re-normalize normals."""
    if image.size != (4096, 4096):
        raise ValueError(f"Expected 4K source, found {image.size}")
    if role == "orm":
        return image.reduce(2)
    rgb = image.convert("RGB")
    source = np.asarray(rgb)
    result = np.empty((2048, 2048, 3), dtype=np.uint8)
    linear = np.arange(256, dtype=np.float32) / 255
    linear = np.where(linear <= .04045, linear / 12.92, ((linear + .055) / 1.055) ** 2.4)
    for y in range(0, 2048, 64):
        block = source[2*y:2*(y+64)].reshape(64, 2, 2048, 2, 3)
        if role == "albedo":
            color = linear[block].mean(axis=(1, 3))
            out = np.where(color <= .0031308, 12.92*color, 1.055*color**(1/2.4)-.055)
        else:
            normal = block.mean(axis=(1, 3), dtype=np.float32) * (2/255) - 1
            normal /= np.maximum(np.linalg.norm(normal, axis=2, keepdims=True), 1e-9)
            out = (normal+1)*.5
        result[y:y+64] = np.rint(out.clip(0, 1)*255).astype(np.uint8)
    reduced = Image.fromarray(result)
    if "A" in image.getbands():
        reduced.putalpha(image.getchannel("A").reduce(2))
    return reduced


def make_web(desktop, web):
    glb = Container(desktop)
    replacements = {}
    for i, role in glb.texture_roles().items():
        info = glb.doc["images"][i]
        with glb.image(i) as source:
            reduced = reduce_texture(source, role)
        stream = io.BytesIO()
        reduced.save(stream, format="PNG", compress_level=4)
        replacements[info["bufferView"]] = stream.getvalue()
        info.update(mimeType="image/png", name=f"{web.stem}_{role}_{i}_2048")
    binary = bytearray()
    for i, view in enumerate(glb.doc["bufferViews"]):
        payload = replacements[i] if i in replacements else glb.view(i)
        binary.extend(bytes(-len(binary) % 4))
        view.update(byteOffset=len(binary), byteLength=len(payload))
        binary.extend(payload)
    glb.doc["buffers"][0]["byteLength"] = len(binary)
    binary.extend(bytes(-len(binary) % 4))
    doc = json.dumps(glb.doc, separators=(",", ":")).encode("utf-8")
    doc += b" " * (-len(doc) % 4)
    with web.open("wb") as stream:
        stream.write(struct.pack("<4s4I", b"glTF", 2, 28+len(doc)+len(binary), len(doc), 0x4e4f534a))
        stream.write(doc)
        stream.write(struct.pack("<2I", len(binary), 0x004e4942))
        stream.write(binary)

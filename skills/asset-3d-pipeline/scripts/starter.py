# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块，不可 pip 安装；不要用 uv run 执行本文件。
# dependencies = []
# ///
"""Blender background example. Copy to the project and replace build() for each asset."""
from math import cos, pi, sin
import sys
import bpy

# Model in metres with Z up, looking towards -Y. Scale uniformly to this nominal height.
HEIGHT = 0.36
ENAMEL = "13766A"


def material(name, hex_rgb, roughness=0.34, metallic=0.0, emission=0.0):
    rgb = [int(hex_rgb[i:i+2], 16) / 255 for i in (0, 2, 4)]
    rgba = [c / 12.92 if c <= 0.04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb] + [1.0]
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = rgba
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    for key, value in [("Base Color", rgba), ("Roughness", roughness), ("Metallic", metallic),
                       ("Emission Color", rgba), ("Emission Strength", emission)]:
        shader.inputs[key].default_value = value
    return mat


def lathe(group, name, profile, mat, *, xy=(0, 0), grooves=0, segments=80, closed=False):
    """Revolve an ordered (radius, z) section in mm, outer wall going upwards."""
    count = max(segments, grooves * 8)
    origin_z = sum(p[1] for p in profile) / len(profile)
    vertices, faces = [], []
    for j, (radius, z) in enumerate(profile):
        for i in range(count):
            a = 2 * pi * i / count
            r = radius * (1 + (.005 * cos(grooves*a) if grooves else 0))
            vertices.append((r*cos(a)/1000, r*sin(a)/1000, (z-origin_z)/1000))
            if j or closed:
                lo = (j-1) % len(profile) * count
                hi = j * count
                k = (i+1) % count
                faces.append((lo+i, lo+k, hi+k, hi+i))
    if not closed:
        faces.extend([tuple(reversed(range(count))), tuple(range(len(vertices)-count, len(vertices)))])
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    for f in mesh.polygons:
        f.use_smooth = len(f.vertices) == 4
    mesh.materials.append(mat)
    obj = bpy.data.objects.new(name, mesh)
    group.objects.link(obj)
    obj.location = (xy[0]/1000, xy[1]/1000, origin_z/1000)
    return obj


def build(group):
    """Replace this example with the requested geometry. Keep the collection contract."""
    if HEIGHT <= 0:
        raise ValueError("Set HEIGHT to a positive value in metres")
    jade = material("Enamel", ENAMEL, .25, .17)
    brass = material("Brushed brass", "DFAB54", .25, .84)
    rubber = material("Felt", "241C1A", .79)
    opal = material("Opal", "FFCA82", .30, emission=1.6)
    lathe(group, "Pad", [(55, 0), (57, 1), (57, 4)], rubber)
    lathe(group, "Plinth", [(55, 3), (60, 4), (62, 6), (62, 10), (60, 12)], brass)
    lathe(group, "Base", [(59, 11), (62, 14), (61, 19), (53, 23), (27, 26), (15, 31)], jade)
    lathe(group, "Column", [(15, 30), (16, 34), (13, 37), (8, 39), (8, 228),
                            (12, 232), (17, 234), (17, 244)], brass)
    lathe(group, "Diffuser", [(13, 241), (37, 245), (62, 254), (77, 268), (77, 275)], opal)
    outer = [(118*cos(i*pi/72), 262+91*sin(i*pi/72)) for i in range(36)]
    inner = [(r-3, z-2) for r, z in reversed(outer)]
    lathe(group, "Fluted shade", outer+inner, jade, grooves=36, closed=True)
    lathe(group, "Rolled lip", [(115, 257), (119, 258), (120, 261), (119, 264),
                              (114, 265), (112, 261)], brass, closed=True)
    lathe(group, "Finial", [(11, 350), (11, 354), (9, 358), (5, 360)], brass)
    lathe(group, "Chain", [(1, 160), (1, 286)], brass, xy=(73, -19), segments=16)
    lathe(group, "Switch", [(4, 145), (6, 148), (6, 161), (4, 164)], jade, xy=(73, -19))
    lathe(group, "End cap", [(3, 143), (6, 145), (6, 148)], brass, xy=(73, -19))
    root = bpy.data.objects.new("Lamp", None)
    group.objects.link(root)
    root.empty_display_size = .012
    for obj in list(group.objects):
        if obj != root:
            obj.parent = root
    root.scale = (HEIGHT/.36,) * 3


if __name__ == "__main__":
    if not bpy.app.background or bpy.data.filepath or "--factory-startup" not in sys.argv:
        raise RuntimeError("Use a fresh background Blender process with --factory-startup")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 1.0
    collection = bpy.data.collections.new("Model")
    scene.collection.children.link(collection)
    build(collection)

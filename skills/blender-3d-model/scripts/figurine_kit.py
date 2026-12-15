"""Reusable character-figurine helpers for background Blender builds.

Import this module from a build script, define build(group) with these
helpers, then call run(build). Replaces copying the helper block from
../examples/piccolo-figurine.py for every new character.

Usage in a build script (any working directory):

    import sys, os
    sys.path.insert(0, os.path.join(<skill_dir>, "scripts"))
    import figurine_kit as fk

    def build(group):
        skin = fk.material("Skin", "4A7A3A", .45)
        fk.lathe(group, "Base", [(110, 0), (110, 6), (104, 8)], fk.material("Base", "26221F"))
        ...
        fk.make_root(group, "MyCharacter", HEIGHT, nominal=0.36)

    fk.run(build, height=0.36)

All coordinates are millimetres, Z up, character faces -Y. Blender 4.5+.
"""
from math import cos, pi, sin

import bpy


def material(name, hex_rgb, roughness=0.4, metallic=0.0):
    rgb = [int(hex_rgb[i:i+2], 16) / 255 for i in (0, 2, 4)]
    rgba = [c / 12.92 if c <= 0.04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb] + [1.0]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    for key, value in [("Base Color", rgba), ("Roughness", roughness), ("Metallic", metallic)]:
        shader.inputs[key].default_value = value
    return mat


def _link(group, obj):
    group.objects.link(obj)
    return obj


def ellipsoid(group, name, mat, xyz_mm, r_xyz, rot=(0, 0, 0), segments=32, ring_count=16):
    """UV sphere scaled per axis. xyz_mm in mm, r_xyz = radii in mm."""
    xyz = tuple(v / 1000 for v in xyz_mm)
    bpy.ops.mesh.primitive_uv_sphere_add(segments=segments, ring_count=ring_count, radius=1.0)
    obj = bpy.context.active_object
    obj.name = name
    obj.location = xyz
    obj.rotation_euler = rot
    obj.scale = tuple(r / 1000 for r in r_xyz)
    bpy.ops.object.shade_smooth()
    obj.data.materials.append(mat)
    return _link(group, obj)


def capsule_limb(group, name, mat, p0_mm, p1_mm, r0, r1, n=6):
    """Tapered limb from p0 to p1 (mm) built from oriented ellipsoid slices."""
    from mathutils import Vector
    p0 = tuple(v / 1000 for v in p0_mm)
    p1 = tuple(v / 1000 for v in p1_mm)
    d = Vector((p1[i] - p0[i] for i in range(3)))
    length = d.length
    rot = d.to_track_quat('Z', 'Y').to_euler()
    parts = []
    for i in range(n + 1):
        t = i / n
        r = (r0 + (r1 - r0) * t) / 1000
        pos = tuple(p0[k] + d[k] * t for k in range(3))
        part = ellipsoid(group, f"{name}-{i}", mat, tuple(v * 1000 for v in pos),
                         (r * 1000, r * 1000, length / n * 520), ring_count=10)
        part.rotation_euler = rot
        parts.append(part)
    return parts[-1]


def cone(group, name, mat, xyz_mm, r, depth, rot=(0, 0, 0)):
    xyz = tuple(v / 1000 for v in xyz_mm)
    bpy.ops.mesh.primitive_cone_add(radius1=r / 1000, depth=depth / 1000, vertices=24)
    obj = bpy.context.active_object
    obj.name = name
    obj.location = xyz
    obj.rotation_euler = rot
    bpy.ops.object.shade_smooth()
    obj.data.materials.append(mat)
    return _link(group, obj)


def lathe(group, name, profile, mat, segments=64):
    """Revolve ordered (radius, z) in mm around Z; caps both ends."""
    origin_z = sum(p[1] for p in profile) / len(profile)
    vertices, faces = [], []
    for j, (radius, z) in enumerate(profile):
        for i in range(segments):
            a = 2 * pi * i / segments
            vertices.append((radius * cos(a) / 1000, radius * sin(a) / 1000, (z - origin_z) / 1000))
            if j:
                lo, hi = (j - 1) * segments, j * segments
                k = (i + 1) % segments
                faces.append((lo + i, lo + k, hi + k, hi + i))
    faces.extend([tuple(reversed(range(segments))), tuple(range(len(vertices) - segments, len(vertices)))])
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    _link(group, obj)
    obj.location = (0, 0, origin_z / 1000)
    for f in mesh.polygons:
        f.use_smooth = True
    mesh.materials.append(mat)
    return obj


def make_root(group, name, height, nominal=0.36):
    """Create a root empty, parent every object in the group, scale to height (metres)."""
    root = bpy.data.objects.new(name, None)
    _link(group, root)
    root.empty_display_size = 0.012
    for obj in list(group.objects):
        if obj != root:
            obj.parent = root
    root.scale = (height / nominal,) * 3
    return root


def run(build, height=0.36):
    """Scene bootstrap for background builds. Call instead of a __main__ block."""
    import sys
    if not bpy.app.background or bpy.data.filepath or "--factory-startup" not in sys.argv:
        raise RuntimeError("Use a fresh background Blender process with --factory-startup")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 1.0
    collection = bpy.data.collections.new("Model")
    scene.collection.children.link(collection)
    build(collection)

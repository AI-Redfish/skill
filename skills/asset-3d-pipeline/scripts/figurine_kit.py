# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块，不可 pip 安装；不要用 uv run 执行本文件。
# dependencies = []
# ///
"""Reusable character-figurine helpers for background Blender builds.

Import this module from a build script, define build(group) with these
helpers, then call run(build). See the shared implementation used by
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
from math import cos, isfinite, pi, sin
from mathutils import Vector

import bpy


def material(name, hex_rgb, roughness=0.4, metallic=0.0):
    rgb = [int(hex_rgb[i:i+2], 16) / 255 for i in (0, 2, 4)]
    rgba = [c / 12.92 if c <= 0.04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb] + [1.0]
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    mat.diffuse_color = rgba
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


def _solid(group, name, mat, rings):
    """Join matching rings, with a flat cap at each end. Convert mm only here."""
    n = len(rings[0])
    if n < 3 or len(rings) < 2 or any(len(row) != n for row in rings):
        raise ValueError(f'{name}: need at least two matching rings')
    origin = sum(map(Vector, rings[0]), Vector()) / n
    verts = [(Vector(p) - origin) * .001 for row in rings for p in row]
    if not all(isfinite(x) for v in verts for x in v):
        raise ValueError(f'{name}: non-finite vertex')
    faces = []
    for row in range(len(rings)-1):
        for j in range(n):
            a, b = row*n+j, row*n+(j+1)%n
            faces.append((a, b, b+n, a+n))
    faces += [tuple(reversed(range(n))), tuple(range(len(verts)-n, len(verts)))]
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    for p in me.polygons:
        p.use_smooth = p.index < len(faces)-2
    me.materials.append(mat)
    obj = _link(group, bpy.data.objects.new(name, me))
    obj.location = origin * .001
    obj['fk_ring'] = n
    return obj


def loft(group, name, material, profile, segments=32, warp=None):
    """loft(group, name, material, profile): ascending (z,x,y,rx,ry) sections in mm."""
    if not isinstance(group, bpy.types.Collection) or not isinstance(name, str) or not isinstance(material, bpy.types.Material):
        raise TypeError('loft expects (Collection, str, Material, profile); check argument order')
    rows = []
    last = -float('inf')
    for i, (z, x, y, w, d) in enumerate(profile):
        if not (z > last and min(w, d) > 0 and segments >= 3):
            raise ValueError(f'{name}: invalid loft section {i}')
        last = z
        row = []
        for j in range(segments):
            a = 2*pi*j/segments
            p = (x+w*sin(a), y-d*cos(a), z)
            row.append(warp(p, a, i) if warp else p)
        rows.append(row)
    if not rows:
        raise ValueError(f'{name}: empty profile')
    return _solid(group, name, material, rows)


def sweep(group, name, material, path, segments=20, aspect=1.0):
    """sweep(group, name, material, path): tube path rows are (x,y,z,r) in mm."""
    if not isinstance(group, bpy.types.Collection) or not isinstance(name, str) or not isinstance(material, bpy.types.Material):
        raise TypeError('sweep expects (Collection, str, Material, path); check argument order')
    path = list(path)
    if len(path) < 2 or segments < 3 or not isfinite(aspect) or aspect <= 0:
        raise ValueError(f'{name}: invalid sweep dimensions')
    if any(len(p)!=4 or not all(map(isfinite, p)) or p[3]<=0 for p in path):
        raise ValueError(f'{name}: require finite xyz and positive radius')
    centers = [Vector(p[:3]) for p in path]
    steps = [b-a for a,b in zip(centers, centers[1:])]
    if any(d.length < 1e-5 for d in steps):
        raise ValueError(f'{name}: zero length segment')
    tangents = [d.normalized() for d in steps]
    prev = tangents[0]
    axis = Vector((1, 0, 0)) if abs(prev.x) < .95 else Vector((0, 1, 0))
    u = (axis - prev*axis.dot(prev)).normalized()
    rows = []
    for i, center in enumerate(centers):
        t = tangents[max(i-1, 0)] + tangents[min(i, len(tangents)-1)]
        if t.length < 1e-4:
            raise ValueError(f'{name}: path doubles back at {i}')
        t.normalize()
        u = (prev.rotation_difference(t) @ u).normalized()
        v = t.cross(u).normalized()
        prev = t
        rows.append([center+path[i][3]*(cos(a)*u+sin(a)*v*aspect)
                     for a in (2*pi*j/segments for j in range(segments))])
    obj = _solid(group, name, material, rows)
    obj['fk_sweep'] = True
    return obj


def capsule_limb(group, name, mat, p0_mm, p1_mm, r0, r1, n=6):
    """Legacy signature; endpoints are cap centres. Return the entire limb."""
    if not isinstance(n, int) or n < 1:
        raise ValueError('n must be a positive integer')
    a, b = Vector(p0_mm), Vector(p1_mm)
    return sweep(group, name, mat, [(*a.lerp(b, i/n), r0+(r1-r0)*i/n) for i in range(n+1)])


def surface_patch(group, name, mat, strips, front_y, offset=.45, depth=1.2):
    """Solid relief, ascending (x, lower_z, upper_z) strips on a -Y face."""
    rows = []
    for x, lo, hi in strips:
        if hi <= lo or depth <= 0 or (rows and x <= rows[-1][0][0]):
            raise ValueError(f'{name}: invalid strip')
        rows.append([(x, front_y(x,z)-offset+d, z) for d,z in
                     [(0,lo),(depth,lo),(depth,hi),(0,hi)]])
    if not rows:
        raise ValueError('empty patch')
    return _solid(group, name, mat, rows)


def contacts(group, pairs, tolerance_mm=.5):
    """Persist required physical contacts on the collection, including after reopen."""
    import json
    pairs = [(a.name, b.name) for a,b in pairs]
    if not pairs or not isfinite(tolerance_mm) or tolerance_mm < 0:
        raise ValueError('Need contact pairs and non-negative tolerance')
    group['fk_contacts'] = json.dumps([pairs, tolerance_mm])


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
    """Parent group objects and apply dimensionless height/nominal scale.

    height and nominal are metres. Geometry is authored in mm and converted once
    by helpers; use this only when nominal matches the unscaled world-space height.
    """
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

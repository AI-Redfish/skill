"""Example: Piccolo-style stylized figurine, Blender background build.

Character-figurine reference for build scripts based on ../scripts/starter.py:
per-part ellipsoid/cone/capsule helpers, all coordinates in mm converted to
metres, root empty scales to HEIGHT. Copy to a working directory and edit
build() for new characters; outputs go to .agents/out/YYYYMMDD/.
"""
from math import cos, pi, sin
import sys
import bpy

HEIGHT = 0.36  # nominal figurine height in metres


def material(name, hex_rgb, roughness=0.4, metallic=0.0):
    rgb = [int(hex_rgb[i:i+2], 16) / 255 for i in (0, 2, 4)]
    rgba = [c / 12.92 if c <= 0.04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb] + [1.0]
    mat = bpy.data.materials.new(name)
    mat.diffuse_color = rgba
    mat.use_nodes = True
    shader = mat.node_tree.nodes.get("Principled BSDF")
    for key, value in [("Base Color", rgba), ("Roughness", roughness), ("Metallic", metallic)]:
        shader.inputs[key].default_value = value
    return mat


def link(group, obj):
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
    return link(group, obj)


def capsule_limb(group, name, mat, p0_mm, p1_mm, r0, r1):
    """Tapered limb between two points (mm), radii in mm. Series of ellipsoids."""
    p0 = tuple(v / 1000 for v in p0_mm)
    p1 = tuple(v / 1000 for v in p1_mm)
    dx, dy, dz = (p1[i] - p0[i] for i in range(3))
    length = (dx * dx + dy * dy + dz * dz) ** 0.5
    n = 6
    parts = []
    for i in range(n + 1):
        t = i / n
        r = (r0 + (r1 - r0) * t) / 1000
        pos = (p0[0] + dx * t, p0[1] + dy * t, p0[2] + dz * t)
        parts.append(ellipsoid(group, f"{name}-{i}", mat, pos,
                               (r * 1000, r * 1000, length / n * 520), ring_count=10))
    # orient along direction: rotate each blob so its Z axis follows limb
    from mathutils import Vector
    d = Vector((dx, dy, dz))
    rot = d.to_track_quat('Z', 'Y').to_euler()
    for p in parts:
        p.rotation_euler = rot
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
    return link(group, obj)


def lathe(group, name, profile, mat, segments=64):
    """Revolve ordered (radius, z) in mm around Z, centred on average z."""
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
    bpy_obj = bpy.data.objects.new(name, mesh)
    link(group, bpy_obj)
    bpy_obj.location = (0, 0, origin_z / 1000)
    for f in mesh.polygons:
        f.use_smooth = True
    mesh.materials.append(mat)
    return bpy_obj


def build(group):
    skin = material("GreenSkin", "3E9B4F", .45)
    skin_dark = material("GreenDark", "2F7A3D", .45)
    gi = material("PurpleGi", "5B4B8A", .55)
    gi_dark = material("PurpleDark", "463A6B", .55)
    white = material("CapeWhite", "F2F0EA", .5)
    brown = material("BootBrown", "8A5A33", .5)
    red = material("BeltRed", "B03A2E", .5)
    eye_white = material("EyeWhite", "FFFFFF", .25)
    black = material("Black", "1A1A1A", .35)
    pink = material("PinkLips", "C97BA0", .5)
    base_mat = material("BaseDark", "26221F", .6)

    # ---- proportions (mm, Z up, total ~360) ----
    z_foot, z_hip, z_chest, z_neck, z_head = 12, 150, 220, 262, 300

    # base
    lathe(group, "Base", [(110, 0), (110, 6), (104, 8), (104, 10)], base_mat)

    # legs (purple gi pants, wide stance)
    for side, x in (("L", -32), ("R", 32)):
        capsule_limb(group, f"Thigh-{side}", gi, (x * .45, 0, z_hip), (x, 5, z_foot + 42), 26, 20)
        capsule_limb(group, f"Shin-{side}", gi, (x, 5, z_foot + 46), (x, 5, z_foot + 14), 20, 17)
        ellipsoid(group, f"Boot-{side}", brown, (x, 8, z_foot + 8), (24, 40, 14))
        ellipsoid(group, f"BootCuff-{side}", brown, (x, 5, z_foot + 20), (23, 21, 10))

    # hips + torso
    ellipsoid(group, "Hips", gi, (0, 0, z_hip + 8), (42, 30, 26))
    capsule_limb(group, "Torso", gi, (0, 0, z_hip + 20), (0, 0, z_chest), 40, 46)
    ellipsoid(group, "Chest", gi, (0, 0, z_chest + 12), (48, 32, 34))
    # red sash
    ellipsoid(group, "Sash", red, (0, 0, z_hip + 26), (44, 33, 10))
    # gi V-collar hint (dark purple chest panel)
    ellipsoid(group, "GiCollar", gi_dark, (0, -8, z_chest + 8), (26, 14, 30))

    # cape: back panel + shoulder pads + collar
    cape = ellipsoid(group, "Cape", white, (0, 26, z_chest - 10), (56, 16, 95), ring_count=24)
    cape.scale = (0.056, 0.016, 0.10)
    ellipsoid(group, "CapeTop", white, (0, 20, z_chest + 40), (50, 20, 14))
    for side, x in (("L", -52), ("R", 52)):
        pad = ellipsoid(group, f"ShoulderPad-{side}", white, (x, -4, z_chest + 44), (26, 26, 18))
        pad.rotation_euler = (0, 0.25 if side == "L" else -0.25, 0)
    ellipsoid(group, "CapeCollar", white, (0, -6, z_neck + 6), (30, 20, 14))

    # arms: shoulders out, elbows bent, fists near hips
    for side, s in (("L", -1), ("R", 1)):
        shoulder_x = s * 46
        capsule_limb(group, f"UpperArm-{side}", skin, (shoulder_x, 0, z_chest + 40),
                     (s * 62, 2, z_chest - 6), 15, 13)
        capsule_limb(group, f"Forearm-{side}", skin, (s * 62, 2, z_chest - 8),
                     (s * 54, -14, z_hip + 40), 13, 11)
        ellipsoid(group, f"Fist-{side}", skin, (s * 52, -16, z_hip + 32), (14, 14, 16))

    # neck
    capsule_limb(group, "Neck", skin, (0, 0, z_neck - 4), (0, 0, z_neck + 10), 12, 12)

    # head: green, wider jaw
    head = ellipsoid(group, "Head", skin, (0, 0, z_head + 18), (34, 36, 38), segments=48, ring_count=24)
    head.scale = (0.034, 0.036, 0.038)
    # brow ridge
    ellipsoid(group, "Brow", skin_dark, (0, -28, z_head + 26), (30, 12, 8))
    # pointy ears
    for side, s in (("L", -1), ("R", 1)):
        cone(group, f"Ear-{side}", skin, (s * 32, 4, z_head + 24), 9, 34,
             rot=(0, s * -1.35, 0))
    # antennae (two short feelers on forehead)
    for side, s in (("L", -1), ("R", 1)):
        capsule_limb(group, f"Antenna-{side}", skin, (s * 7, -20, z_head + 50),
                     (s * 13, -26, z_head + 64), 3.5, 1.5)
    # eyes: white + pupil, angled angrily
    for side, s in (("L", -1), ("R", 1)):
        eye = ellipsoid(group, f"Eye-{side}", eye_white, (s * 13, -30, z_head + 22), (8.5, 6, 7))
        eye.rotation_euler = (0, 0, s * -0.35)
        ellipsoid(group, f"Pupil-{side}", black, (s * 14, -34.5, z_head + 21.5), (3.6, 2.5, 3.8))
    # brow lines (angry)
    for side, s in (("L", -1), ("R", 1)):
        bar = ellipsoid(group, f"BrowLine-{side}", black, (s * 13, -32, z_head + 31), (11, 3, 2.2))
        bar.rotation_euler = (0, 0, s * -0.45)
    # nose + mouth
    ellipsoid(group, "Nose", skin_dark, (0, -35, z_head + 12), (4, 5, 5))
    ellipsoid(group, "Mouth", pink, (0, -32, z_head + 2), (8, 3, 2.5))
    # fangs
    for side, s in (("L", -1), ("R", 1)):
        cone(group, f"Fang-{side}", eye_white, (s * 6, -34, z_head - 1), 2.2, 6, rot=(pi, 0, 0))

    # purple gi wrist bands
    for side, s in (("L", -1), ("R", 1)):
        ellipsoid(group, f"WristBand-{side}", gi_dark, (s * 56, -10, z_hip + 46), (14, 14, 8))

    # root empty
    root = bpy.data.objects.new("Piccolo", None)
    link(group, root)
    root.empty_display_size = 0.012
    for obj in list(group.objects):
        if obj != root:
            obj.parent = root
    root.scale = (HEIGHT / .36,) * 3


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

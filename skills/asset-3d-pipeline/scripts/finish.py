# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块；numpy 在 Blender 内已内置，以下声明仅供静态检查提示。
# dependencies = ["numpy>=1.26"]
# ///
"""Publish a named collection from a background Blender 4.5 process. All lengths in metres."""
import argparse
import json
import math
from pathlib import Path
import struct
import sys

import bpy
from mathutils import Vector
import numpy as np

ANGLES = {"hero": (24, 15), "front": (0, 0), "right": (90, 0),
          "back": (180, 0), "left": (-90, 0), "top": (0, 90)}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def options():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path, help="New output stem without extension")
    p.add_argument("--collection", default="Model", help="Collection including subcollections")
    p.add_argument("--formats", nargs="+", choices=("blend", "png", "glb"), default=["blend", "png", "glb"])
    p.add_argument("--views", nargs="+", choices=list(ANGLES), default=["hero"])
    p.add_argument("--size", type=int, default=900, help="Square PNG side in pixels")
    p.add_argument("--samples", type=int, default=12)
    args = p.parse_args(sys.argv[sys.argv.index("--")+1:] if "--" in sys.argv else [])
    require(64 <= args.size <= 8192 and 1 <= args.samples <= 4096, "Use 64–8192 pixels and 1–4096 samples")
    args.out = args.out.resolve()
    require(args.out.name and not args.out.is_dir(), "Supply a file stem, not a directory")
    args.views = list(dict.fromkeys(args.views))
    return args


def objects(name):
    bpy.context.view_layer.update()
    group = bpy.context.scene.collection.children_recursive
    target = next((c for c in group if c.name == name), None)
    require(target, f"Collection {name!r} missing from active scene. Available: {[c.name for c in group]}")
    parts = list(target.all_objects)
    require(parts and any(o.type == "MESH" for o in parts), f"Put mesh geometry in {name!r}")
    names = {o.name for o in parts}
    for o in parts:
        require(o.type in {"EMPTY", "MESH"} and o.instance_type == "NONE",
                f"{o.name}: convert text/curves and realise instances in a work copy. Keep studio objects outside")
        require(o.name in bpy.context.view_layer.objects and not o.hide_render and not o.hide_viewport,
                f"{o.name}: include the intended visible parts in the active layer")
        require(not o.parent or o.parent.name in names, f"{o.name}: include parent in the export collection")
    return parts


def bounds(parts):
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    clouds, count = [], 0
    for obj in parts:
        if obj.type != "MESH":
            continue
        ob = obj.evaluated_get(deps)
        mesh = ob.data
        require(len(mesh.polygons) > 0, f"{obj.name}: no faces, check modifiers")
        xyz = np.empty(len(mesh.vertices)*3, dtype=np.float32)
        mesh.vertices.foreach_get("co", xyz)
        mat = np.asarray(ob.matrix_world)
        world = xyz.reshape((-1, 3)) @ mat[:3, :3].T + mat[:3, 3]
        require(np.isfinite(world).all(), f"{obj.name}: invalid coordinates")
        clouds.extend([world.min(axis=0), world.max(axis=0)])
        count += 1
    require(count, "No mesh to measure")
    lo, hi = np.min(clouds, axis=0), np.max(clouds, axis=0)
    require((hi-lo).max() > 1e-8, "Geometry is collapsed, check object scales")
    return np.stack([lo, hi]), count


def figure_checks(parts):
    """Run before either publisher writes files. Only inspect marked or legacy geometry."""
    import re
    import bmesh
    from mathutils.bvhtree import BVHTree
    meshes = {o.name: o for o in parts if o.type == 'MESH'}
    stacks = {}
    solids = []
    for name, ob in meshes.items():
        match = re.fullmatch(r'((?:Thigh|Shin|Torso|UpperArm|Forearm|Neck|Antenna)(?:-[LR])?)-(\d+)', name, re.I)
        if match:
            stacks.setdefault(match[1], set()).add(int(match[2]))
        if ob.get('fk_ring'):
            solids.append(ob)
    for key, ids in stacks.items():
        if set(range(7)) <= ids:
            raise ValueError(f'{key}: legacy ellipsoid slices; rebuild with sweep/loft in mm')
    groups = {g for ob in parts for g in ob.users_collection if 'fk_contacts' in g}
    if not solids and not groups:
        return []
    deps = bpy.context.evaluated_depsgraph_get()
    for ob in solids:
        bm = bmesh.new()
        try:
            bm.from_object(ob, deps)
            if not all(e.is_manifold and e.is_contiguous for e in bm.edges) or not bm.faces:
                raise ValueError(f'{ob.name}: open surface or inconsistent normals')
            if bm.calc_volume(signed=True) <= 0:
                raise ValueError(f'{ob.name}: inverted or collapsed surface')
        finally:
            bm.free()
        if ob.get('fk_sweep'):
            n = ob['fk_ring']
            xyz = np.array([v.co[:] for v in ob.data.vertices], dtype=float)
            if len(xyz)%n or len(xyz)<2*n:
                raise ValueError(f'{ob.name}: broken sweep rings')
            rows = xyz.reshape(-1,n,3)
            radii = np.linalg.norm(rows-rows.mean(axis=1,keepdims=True), axis=2).mean(axis=1)
            valleys = radii[1:-1] < .6*np.minimum(radii[:-2], radii[2:])
            if np.count_nonzero(valleys) >= 3:
                raise ValueError(f'{ob.name}: accordion profile; use continuous anatomical sections')
    cache = {}
    def surface(name):
        if name not in meshes:
            raise ValueError(f'missing contact object: {name}')
        if name not in cache:
            ev = meshes[name].evaluated_get(deps)
            verts = [ev.matrix_world @ v.co for v in ev.data.vertices]
            tree = BVHTree.FromPolygons(verts, [p.vertices[:] for p in ev.data.polygons])
            cache[name] = tree, verts
        return cache[name]
    units = bpy.context.scene.unit_settings
    scale = units.scale_length if units.system != 'NONE' else 1.0
    count = 0
    for group in groups:
        pairs, tol = json.loads(group['fk_contacts'])
        for a,b in pairs:
            ta, va = surface(a)
            tb, vb = surface(b)
            if not ta.overlap(tb):
                dist = min(min(tb.find_nearest(v)[3] for v in va),
                           min(ta.find_nearest(v)[3] for v in vb))*1000*scale
                if dist > tol+1e-4:
                    raise ValueError(f'{a} / {b}: gap {dist:.3f} mm exceeds {tol:g} mm')
            count += 1
    return [f'figure: {len(solids)} closed solids, {count} declared contacts; visual review separate']


def verify(actual, reference, label):
    box, count = actual
    before, expected = reference
    tol = max((before[1]-before[0]).max()*0.0002, 1e-7)
    require(count == expected and np.allclose(box, before, rtol=0, atol=tol),
            f"{label}: mesh count or bounds changed ({count}/{expected}, {box.tolist()} vs {before.tolist()})")


def frame(camera, box, view):
    azimuth, elevation = map(math.radians, ANGLES[view])
    direction = Vector((math.sin(azimuth)*math.cos(elevation),
                        -math.cos(azimuth)*math.cos(elevation), math.sin(elevation)))
    center = Vector((box[0]+box[1])/2)
    size = float((box[1]-box[0]).max())
    q = direction.to_track_quat("Z", "Y")
    camera.location = center + direction*size*3
    camera.rotation_euler = q.to_euler()
    # Project the bounding box onto both film axes to allow for depth at oblique angles.
    spans = np.abs(np.asarray(q.to_matrix()).T) @ (box[1]-box[0])
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = float(max(spans[:2]))*1.16
    camera.data.clip_start = max(.000001, size*.002)
    camera.data.clip_end = max(1., size*12)
    return center, size


def studio(scene, box, first, args):
    rig = bpy.data.collections.new("Preview studio")
    scene.collection.children.link(rig)
    cam = bpy.data.objects.new("Model view", bpy.data.cameras.new("Product camera"))
    rig.objects.link(cam)
    center, size = frame(cam, box, first)
    scene.camera = cam
    for name, xyz, power, width, color in (
            ("Key", (-1.1, -1.4, 1.6), 83, 1.18, (1, .86, .71)),
            ("Fill", (1.4, -.9, .62), 50, 1.55, (.71, .86, 1)),
            ("Rim", (.5, 1.25, 1.54), 115, .96, (1, .82, .61))):
        data = bpy.data.lights.new(name, "AREA")
        data.energy, data.shape, data.size = power*size*size, "DISK", width*size
        data.color = color
        ob = bpy.data.objects.new(name, data)
        rig.objects.link(ob)
        ob.location = center + Vector(xyz)*size
        ob.rotation_euler = (center-ob.location).to_track_quat("-Z", "Y").to_euler()
    scene.world = bpy.data.worlds.new("Slate")
    scene.world.color = (.079, .084, .115)
    scene.render.engine = "CYCLES"
    scene.cycles.samples = args.samples
    scene.cycles.max_bounces = 5
    scene.cycles.use_denoising = True
    scene.render.resolution_x = scene.render.resolution_y = args.size
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.film_transparent = False
    scene.render.use_border = False
    scene.render.use_stamp = False
    scene.render.use_compositing = False
    scene.render.use_sequencer = False
    scene.render.use_multiview = False
    scene.render.pixel_aspect_x = scene.render.pixel_aspect_y = 1
    scene.render.filepath = "//preview.png"
    for ob in rig.objects:
        ob.hide_set(True)
    for a in bpy.context.screen.areas if bpy.context.screen else []:
        if a.type == "VIEW_3D":
            sp = a.spaces.active
            sp.overlay.show_overlays = False
            sp.shading.type, sp.shading.color_type = "SOLID", "MATERIAL"
            sp.region_3d.view_perspective = "CAMERA"
            sp.region_3d.view_camera_zoom = -6
            sp.clip_start, sp.clip_end = cam.data.clip_start, cam.data.clip_end
    return cam


def export(parts, path, unit, reference):
    # Work on the disposable background copy after the .blend and PNG have been saved.
    for ob in bpy.context.view_layer.objects:
        ob.select_set(False)
    for ob in parts:
        ob.hide_set(False)
        ob.hide_select = False
        ob.select_set(True)
        if not ob.parent:
            ob.location *= unit
            ob.scale *= unit
    bpy.context.scene.unit_settings.scale_length = 1
    verify(bounds(parts), reference, "conversion to metres")
    result = bpy.ops.export_scene.gltf(
        filepath=str(path), export_format="GLB", use_selection=True, export_apply=True,
        export_animations=False, export_cameras=False, export_lights=False, export_yup=True)
    require("FINISHED" in result, "GLB export failed. Check the glTF 2.0 add-on")
    with path.open("rb") as f:
        tag, version, length, n, kind = struct.unpack("<4s4I", f.read(20))
        require((tag, version, length, kind) == (b"glTF", 2, path.stat().st_size, 0x4E4F534A),
                "GLB header or file size is invalid")
        doc = json.loads(f.read(n))
    require(doc.get("meshes") and not doc.get("cameras") and not doc.get("animations"),
            "Expected static meshes without cameras")
    require(not any("uri" in item for k in ("images", "buffers") for item in doc.get(k, [])),
            "GLB contains external resources. Embed the textures and try again")
    bpy.ops.wm.read_factory_settings(use_empty=True)
    require("FINISHED" in bpy.ops.import_scene.gltf(filepath=str(path)), "GLB reimport failed")
    incoming = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    verify(bounds(incoming), reference, "GLB reimport")
    return len(doc.get("materials", []))


def publish():
    require(bpy.app.background and "--factory-startup" in sys.argv,
            "Start a new background process with --factory-startup")
    args = options()
    stem = str(args.out)
    paths = {fmt: Path(stem+"."+fmt) for fmt in ("blend", "glb") if fmt in args.formats}
    if "png" in args.formats:
        for v in args.views:
            paths[v] = Path(stem+"-"+v+".png")
    for f in paths.values():
        require(not f.exists() and not f.is_symlink(), f"Output already exists: {f}. Use a new --out")
    parts = objects(args.collection)
    scene = bpy.context.scene
    box, count = bounds(parts)
    unit = scene.unit_settings.scale_length if scene.unit_settings.system != "NONE" else 1.0
    metric = box*unit, count
    report = {"mesh_objects": count, "size_m": ((box[1]-box[0])*unit).round(7).tolist(),
              "paths": {k: str(v) for k, v in paths.items()}, "checked": figure_checks(parts)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if "png" in args.formats or "blend" in paths:
        # This preset is for an isolated asset. Leave unrelated data in the source file untouched.
        other = [o.name for o in scene.objects if o not in parts and o.type not in {"LIGHT","CAMERA"}]
        if "blend" in paths:
            require(not other and len(bpy.data.scenes) == 1,
                    "Use an isolated scene for a new .blend. Use --formats png glb for an existing project")
        selected = set(parts)
        for ob in scene.objects:
            ob.hide_render = ob not in selected
        cam = studio(scene, box, args.views[0], args)
        if "blend" in paths:
            result = bpy.ops.wm.save_as_mainfile(filepath=str(paths["blend"]), compress=True)
            require("FINISHED" in result, "Could not save .blend. Check the output directory")
        if "png" in args.formats:
            for v in args.views:
                frame(cam, box, v)
                scene.render.filepath = str(paths[v])
                require("FINISHED" in bpy.ops.render.render(write_still=True), f"Render failed: {v}")
                with paths[v].open("rb") as f:
                    head = f.read(24)
                require(head[:8] == b"\x89PNG\r\n\x1a\n" and
                        struct.unpack(">II", head[16:]) == (args.size, args.size), "Check the rendered PNG")
                report["checked"].append(v+" PNG dimensions")
    if "blend" in paths:
        result = bpy.ops.wm.open_mainfile(filepath=str(paths["blend"]), load_ui=False, use_scripts=False)
        require("FINISHED" in result, "Could not reopen .blend")
        parts = objects(args.collection)
        verify(bounds(parts), (box, count), "Blender reopen")
        require(bpy.context.scene.camera, "Missing camera on reopen")
        missing = [p for p in bpy.utils.blend_paths(absolute=True, packed=False) if not Path(p).exists()]
        require(not missing, f"Check external dependencies: {missing}")
        report["checked"].append("blend reopened")
    if "glb" in paths:
        report["glb_materials"] = export(parts, paths["glb"], unit, metric)
        report["checked"].append("glb reimported")
    return report


if __name__ == "__main__":
    try:
        result = publish()
    except Exception as exc:
        print(json.dumps({"status":"error", "error":str(exc)}, ensure_ascii=False), flush=True)
        raise
    print(json.dumps({"status":"ok", "data":result}, ensure_ascii=False), flush=True)

# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块，不可 pip 安装；不要用 uv run 执行本文件。
# dependencies = []
# ///
"""Publish painted static meshes; see references/one-pass.md for inputs and provenance."""
import argparse
import json
from pathlib import Path
import re
import struct
import sys
import bpy

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import finish as pub
from finish import require


def parse():
    start = sys.argv.index('--') + 1
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--paint', action='append', default=[])
    parser.add_argument('--allow-gray', action='store_true')
    extra, rest = parser.parse_known_args(sys.argv[start:])
    sys.argv[start:] = rest
    args = pub.options()
    args.palette = {}
    args.allow_gray = extra.allow_gray
    for rule in extra.paint:
        name, sep, value = rule.rpartition('=')
        require(name and sep and name not in args.palette and re.fullmatch('[0-9a-fA-F]{6}', value),
                'Expected unique NAME=RRGGBB: ' + rule)
        srgb = [v / 255 for v in bytes.fromhex(value)]
        args.palette[name] = tuple(v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in srgb)
    return args


def base(mat):
    if not mat.use_nodes or not mat.node_tree:
        return None
    out = mat.node_tree.get_output_node('ALL')
    if out and out.inputs['Surface'].is_linked:
        node = out.inputs['Surface'].links[0].from_node
        if node.type == 'BSDF_PRINCIPLED' and not node.inputs['Base Color'].is_linked:
            return node.inputs['Base Color']
    return None


def close(actual, rgb):
    return all(abs(a-b) < 2e-5 for a,b in zip(actual[:3], rgb))


def slots(parts):
    for ob in parts:
        if ob.type != 'MESH':
            continue
        for i in sorted({f.material_index for f in ob.data.polygons}):
            require(i < len(ob.material_slots) and ob.material_slots[i].material,
                    f'{ob.name}: missing material on slot {i}; assign before publishing')
            yield ob, ob.material_slots[i].material


def views():
    return [a.spaces.active for s in bpy.data.screens for a in s.areas if a.type == 'VIEW_3D']


def colorize(parts, args):
    used, linked, colors, fixes = set(), set(), {}, 0
    for ob in parts:
        if ob.type != 'MESH' or ob.material_slots:
            continue
        key = '@' + ob.name
        require(key in args.palette, 'Missing --paint ' + key + '=RRGGBB')
        if ob.data.users > 1:
            ob.data = ob.data.copy()
        mat = bpy.data.materials.new('Paint ' + ob.name)
        mat.use_nodes = True
        base(mat).default_value = (*args.palette[key], 1.0)
        ob.data.materials.append(mat)
        used.add(key)
    for ob, mat in slots(parts):
        n = mat.name
        if n not in colors:
            port = base(mat)
            if port is None:
                require(n not in args.palette, 'Refusing to replace linked/custom shader: ' + n)
                linked.add(n)
                continue
            if n in args.palette:
                port.default_value = (*args.palette[n], port.default_value[3])
                used.add(n)
            rgb = tuple(port.default_value[:3])
            colors[n] = rgb
            fixes += int(not close(mat.diffuse_color, rgb))
            mat.diffuse_color = (*rgb, mat.diffuse_color[3])
        if len(ob.material_slots) == 1:
            ob.color = (*colors[n], ob.color[3])
    require(not set(args.palette)-used, f'Unknown paint targets: {set(args.palette)-used}')
    require(args.allow_gray or linked or any(max(c)-min(c) > .001 for c in colors.values()),
            'All gray: supply --paint or confirm monochrome with --allow-gray')
    for space in views():
        shade = space.shading
        shade.type = 'MATERIAL' if linked else 'SOLID'
        if not linked:
            shade.color_type = 'MATERIAL'
            shade.show_xray = False
        space.overlay.show_face_orientation = False
    return colors, sorted(linked), fixes


def verify_blend(parts, colors, linked):
    seen = set()
    for ob, mat in slots(parts):
        seen.add(mat.name)
        if mat.name in colors:
            rgb = colors[mat.name]
            port = base(mat)
            require(port is not None and close(port.default_value, rgb) and close(mat.diffuse_color, rgb),
                    'Saved RGB mismatch: ' + mat.name)
            if len(ob.material_slots) == 1:
                require(close(ob.color, rgb), 'Object RGB mismatch: ' + ob.name)
    require(seen == set(colors).union(linked), 'Saved material set changed')
    require(views(), 'No saved viewport')
    for space in views():
        sh = space.shading
        require(sh.type == 'MATERIAL' if linked else sh.type == 'SOLID' and sh.color_type == 'MATERIAL',
                'Saved viewport mismatch')


def verify_glb(path, colors):
    with path.open('rb') as f:
        _, _, _, length, _ = struct.unpack('<4s4I', f.read(20))
        doc = json.loads(f.read(length))
    indices = {p.get('material') for m in doc['meshes'] for p in m['primitives']}
    require(None not in indices, 'GLB primitive lacks a material')
    used = {doc['materials'][i].get('name'):doc['materials'][i] for i in indices}
    for name, rgb in colors.items():
        require(name in used, 'Missing GLB material: ' + name)
        pbr = used[name].get('pbrMetallicRoughness', {})
        require(close(pbr.get('baseColorFactor', [1,1,1,1]), rgb), 'GLB RGB mismatch: ' + name)
    return len(doc.get('images', []))


def stage(scene, parts, box, args):
    selected = set(parts)
    for ob in scene.objects:
        ob.hide_render = ob not in selected
    return pub.studio(scene, box, args.views[0], args)


def publish():
    require(bpy.app.background and '--factory-startup' in sys.argv, 'Use a clean background process')
    args = parse()
    prefix = str(args.out)
    paths = {k:Path(prefix+'.'+k) for k in ('blend','glb') if k in args.formats}
    png = 'png' in args.formats
    if png:
        paths.update({v:Path(prefix+'-'+v+'.png') for v in args.views})
    for p in paths.values():
        require(not p.exists() and not p.is_symlink(), 'Choose a new prefix: ' + str(p))
    scene = bpy.context.scene
    existing = bool(bpy.data.filepath)
    parts = pub.objects(args.collection)
    box, count = pub.bounds(parts)
    unit = scene.unit_settings.scale_length if scene.unit_settings.system != 'NONE' else 1.0
    if not existing and (png or 'blend' in paths):
        stage(scene, parts, box, args)
    colors, linked, fixes = colorize(parts, args)
    checked = ['material slots']
    checked.extend(pub.figure_checks(parts))
    report = dict(paths={k:str(v) for k,v in paths.items()}, checked=checked,
                  mesh_objects=count, size_m=((box[1]-box[0])*unit).round(7).tolist(),
                  triangles_source=sum(len(o.data.loop_triangles) for o in parts if o.type=='MESH'),
                  flat_materials=len(colors), viewport_fixes=fixes, review_shaders=linked)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if 'blend' in paths:
        require('FINISHED' in bpy.ops.wm.save_as_mainfile(filepath=str(paths['blend']), compress=True), 'Save failed')
        require('FINISHED' in bpy.ops.wm.open_mainfile(filepath=str(paths['blend']), load_ui=True,
                                                       use_scripts=False), 'Reopen failed')
        scene = bpy.context.scene
        parts = pub.objects(args.collection)
        pub.verify(pub.bounds(parts), (box,count), 'Blend reopen')
        verify_blend(parts, colors, linked)
        missing = [p for p in bpy.utils.blend_paths(absolute=True, packed=False) if not Path(p).exists()]
        require(not missing, f'Missing assets: {missing}')
        checked.append('blend reopened: slots, flat RGB, viewport, bounds')
    if png:
        cam = stage(scene, parts, box, args) if existing else scene.camera
        for view in args.views:
            pub.frame(cam, box, view)
            scene.render.filepath = str(paths[view])
            require('FINISHED' in bpy.ops.render.render(write_still=True), 'Render failed')
            with paths[view].open('rb') as stream:
                header = stream.read(24)
            require(header.startswith(b'\x89PNG\r\n\x1a\n') and struct.unpack('>II',header[16:]) == (args.size,)*2,
                    'Unexpected PNG size')
            checked.append(view+' PNG dimensions')
    if 'glb' in paths:
        report['glb_materials'] = pub.export(parts, paths['glb'], unit, (box*unit,count))
        report['images'] = verify_glb(paths['glb'], colors)
        checked.append('GLB reimport: bounds, material references and flat RGB')
    return report


if __name__ == '__main__':
    try:
        report = publish()
    except Exception as exc:
        print(json.dumps({'status':'error', 'error':str(exc)}), flush=True)
        raise
    print(json.dumps({'status':'ok','data':report}), flush=True)

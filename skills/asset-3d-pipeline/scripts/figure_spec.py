# /// script
# # 运行环境：Blender 内置 Python（blender -b --factory-startup -P 本文件）。
# # bpy/mathutils/bmesh 为 Blender 自带模块，不可 pip 安装；不要用 uv run 执行本文件。
# dependencies = []
# ///
"""Checked static-figure blueprint. No network or user-supplied Python."""
import hashlib
import json
import math
from pathlib import Path
import re
import sys

CHOICES = dict(ears=('pointed','round'), crown=('horns','hair','bare','feelers'),
               hand=('open','fist'), face=('soft','sharp'), badge=('moon','star','none'))
RANGES = dict(height_mm=(80,600), head_scale=(.90,1.17), build=(.87,1.10))
CHECKS = ('front','right','back','hero','face','identity','support','materials')


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def keys(obj, expected, name):
    require(isinstance(obj, dict) and set(obj)==set(expected), f'{name}: expected keys {list(expected)}')


def filled(s):
    return isinstance(s,str) and bool(s.strip())


def king_spec():
    from king import blueprint
    return blueprint()


def is_king(subject):
    return bool(re.search(r'比克大魔王|短笛大魔王|ピッコロ大魔王|king[ _-]*piccolo|piccolo[ _-]*daima',subject,re.I))


def validate(data):
    require(isinstance(data,dict), 'expected a JSON object')
    keys(data, ['subject','source','evidence','inferred','features','shape','colors'] +
         (['references'] if data.get('source')=='observed' else []), 'blueprint')
    require(filled(data['subject']) and data['source'] in ('observed','unverified','original'), 'subject/source')
    for k in ('evidence','inferred','references'):
        values = data.get(k,[])
        require(isinstance(values,list) and all(map(filled,values)),k)
    require(len(set(data['evidence']))>=2, 'give at least two distinct defining features')
    if data['source']=='observed':
        require(data['references'], 'observed needs reviewed image sources')
    if is_king(data['subject']):
        preset = king_spec()
        require(data['features']==preset['features'] and data['source']=='observed' and
                data['references']==preset['references'], 'king: use --preset king for restored standing version only')
        require(isinstance(data['shape'],dict) and data['shape'].get('head_scale')==1 and
                data['shape'].get('build')==1, 'king: fixed proportions')
    keys(data['features'],CHOICES,'features')
    for k,values in CHOICES.items():
        if k=='badge' and is_king(data['subject']):
            continue
        require(data['features'][k] in values, f'{k}: choose from {values}')
    keys(data['shape'],RANGES,'shape')
    for k,(lo,hi) in RANGES.items():
        v = data['shape'][k]
        require(type(v) in (int,float) and math.isfinite(v) and lo<=v<=hi, f'{k}: {lo}..{hi}')
    keys(data['colors'], ('skin','cloth','trim','accent'), 'colors')
    for k,c in data['colors'].items():
        require(filled(c) and re.fullmatch('[0-9a-fA-F]{6}',c), f'{k}: use RRGGBB')
    return data


def review_template(data):
    raw = json.dumps(validate(data), sort_keys=True, separators=(',',':')).encode()
    generator = hashlib.sha256()
    files = ['figure_spec.py','figurine_kit.py','finish.py']
    if is_king(data['subject']):
        files.append('king.py')
    for name in files:
        generator.update(Path(__file__).with_name(name).read_bytes())
    return dict(spec_sha256=hashlib.sha256(raw).hexdigest(), generator_sha256=generator.hexdigest(),
                reviewer='',notes='',
                checks=dict.fromkeys(CHECKS,False))


def can_publish(data, record):
    template = review_template(data)
    return (data['source']!='unverified' and isinstance(record,dict)
            and record.get('spec_sha256')==template['spec_sha256']
            and record.get('generator_sha256')==template['generator_sha256']
            and record.get('reviewer') in ('human','vision') and filled(record.get('notes'))
            and isinstance(record.get('checks'),dict)
            and all(record['checks'].get(k) is True for k in CHECKS))


def build(g, data):
    from math import sin, cos, sqrt
    from mathutils import Vector
    import bpy
    import figurine_kit as fk
    import finish
    validate(data)
    if is_king(data['subject']):
        import king
        return king.build(g,data)
    colors, shape, feat = (data[k] for k in ('colors', 'shape', 'features'))
    jade = fk.material('Jade', colors['skin'])
    dark = fk.material('Ink', '182137')
    cloth = fk.material('Indigo', colors['cloth'])
    blue = fk.material('Storm', colors['trim'])
    rust = fk.material('Leather', '813D32')
    gold = fk.material('Amber', colors['accent'], .32, .38)
    ivory = fk.material('Porcelain', 'FFF1D5')
    contacts = []

    def join(*chain):
        contacts.extend(zip(chain, chain[1:]))

    def tube(name, mat, path, n=16):
        return fk.sweep(g, name, mat, path, n)

    def folds(p, a, i):
        x,y,z = p
        f = sin(6*a+.6*i)*sin(i*.45)
        return x+1.7*sin(a)*f, y-1.7*cos(a)*f, z+1.3*f

    base = fk.lathe(g, 'Basalt', [(92,0),(95,2),(95,6),(91,9),(88,10)], dark, 80)
    fk.lathe(g, 'Base inlay', [(95,3),(95.4,3.3),(95.4,4.8),(95,5)], gold, 80)
    torso = fk.loft(g, 'Mantle', cloth, [
        (131,0,0,25,22),(142,0,0,42,29),(155,0,0,42,31),(172,0,0,34,25),
        (182,0,0,37,28),(190,0,0,42,30),(196,0,0,40,30),(212,0,0,48,33),
        (234,0,0,58,36),(247,0,0,60,34),(256,0,0,51,30),(267,0,0,24,18)],40,folds)
    for i in range(3):
        z = 160+6*i
        fk.loft(g,'Silk',blue,[(z,0,0,41,31),(z+3,0,0,44,33),(z+9,0,0,41,30)],40,
                lambda p,a,j: (p[0],p[1],p[2]+(5-i)*sin(a)))
    neck = fk.capsule_limb(g,'Neck',jade,(0,0,250),(0,0,290),21,17)
    fk.loft(g,'Collar',blue,[(255,0,0,43,31),(259,0,0,43,32),(264,0,0,35,28),
                             (269,0,0,27,24),(271,0,0,22,21)])
    skull = [(273,0,-13,7,8),(277,0,-9,16,15),(286,0,-4,23,22),
             (299,0,-2,28,25),(310,0,-1,29,26),(323,0,0,28,26),
             (332,0,0,24,23),(339,0,0,16,15),(342,0,0,8,8),(343,0,0,2,2)]
    head_start = set(g.objects)
    head = fk.loft(g,'Portrait',jade,skull,48)
    join(torso,neck,head)

    def front(x,z):
        for a,b in zip(skull,skull[1:]):
            if a[0]<=z<=b[0]:
                t = (z-a[0])/(b[0]-a[0])
                _,y,w,d = [u+(v-u)*t for u,v in zip(a[1:],b[1:])]
                return y-d*sqrt(max(0,1-(x/w)**2))
        raise ValueError('outside face')

    def line(name, mat, points):
        return tube(name,mat,[(x,front(x,z)-.35,z,r) for x,z,r in points],10)

    line('Grin',dark,[(x,287+.022*x*x,.9 if abs(x)<12 else .2) for x in range(-12,13,3)])
    fk.loft(g,'Nose',jade,[(291,0,-25,2,2),(294,0,-27,4,5),(298,0,-27,3,4),(306,0,-25,1,2)],16)
    if feat['crown']=='hair':
        cap = fk.loft(g,'Hair cap',dark,[(316,0,2,30,26),(323,0,2,32,29),
                        (335,0,2,28,25),(343,0,2,21,19),(348,0,2,9,9)],40)
        join(head,cap)
        for j in range(-3,4):
            x = 7*j
            tube('Hair lock',dark,[(x,0,336-abs(j)*2,8), (x,-12,341-abs(j)*3,9),
                      (x+2,-21,333-abs(j)*3,8),(x+5,-26+abs(j)*1.7,323-abs(j)*2,5),
                      (x+9,-27+abs(j)*2,313+abs(j),.35)])
    head_parts = set(g.objects)-head_start
    if feat['badge']!='none':
        crest = fk.ellipsoid(g,'Sun',gold,(0,-35,221),(18,5,18))
        join(torso,crest)
        fk.ellipsoid(g,'Enamel',dark,(0,-38,221),(15,3,15))
        if feat['badge']=='moon':
            tube('Moon',gold,[(x,-41,221+z,r) for x,z,r in [(6,10,.4),(-2,10,2.6),
                 (-8,6,3.5),(-9,0,3.6),(-6,-7,3.5),(1,-10,2),(8,-8,.3)]])
        else:
            fk.surface_patch(g,'Star',gold,[(-11,220,222),(-3,218,224),(0,208,234),(3,218,224),(11,220,222)],
                             lambda x,z: -38-3*sqrt(max(0,1-(x*x+(z-221)**2)/225)), offset=1.05, depth=1.8)
    for s in (-1,1):
        def mirror(points):
            return [(s*x,y,z,r) for x,y,z,r in points]

        before = set(g.objects)
        if feat['ears']=='pointed':
            ear = fk.sweep(g,'Ear',jade,mirror([(19,0,297,9),(29,0,301,11),
                       (39,3,309,8),(48,5,320,4),(54,7,332,.5)]),20,.65)
            tube('Ear ridge',blue,mirror([(27,-6,298,2),(32,-6,303,3),(40,-2,311,2),(49,3,323,.3)]))
        else:
            ear = fk.ellipsoid(g,'Ear',jade,(s*27,0,299),(7,5,11))
            fk.ellipsoid(g,'Stud',gold,(s*30,-4,294),(2.7,2,2.7),segments=16)
        join(head,ear)
        if feat['crown']=='horns':
            horn = tube('Crown',gold,mirror([(13,-5,330,7),(17,-7,338,6),
                         (22,-9,345,4),(28,-11,350,2),(35,-11,352,.35)]))
            join(head,horn)
        if feat['crown']=='feelers':
            antenna = tube('Feeler',jade,mirror([(8,-17,335,3.2),(10,-24,340,2.8),
                       (15,-31,345,2.3),(21,-36,346,2.2),(26,-39,343,2.1),
                       (28,-40,338,2.2),(28,-40,334,1.7)]))
            join(head,antenna)
        soft = feat['face']=='soft'
        eye = ([(4,301,304),(8,298,307),(13,297,308),(18,299,307),(20,301,304)] if soft else
               [(4,299,301),(8,298,304),(13,298,307),(18,300,309),(21,304,310)])
        for inset,mat,off in [(0,dark,.55),(.8,ivory,.98)]:
            strips = sorted((s*x,lo+inset,hi-inset) for x,lo,hi in eye)
            patch = fk.surface_patch(g,'Eye',mat,strips,front,off,2)
            join(head,patch)
        fk.ellipsoid(g,'Pupil',dark,(s*12,front(12,302)-1,302),(3.3 if soft else 2.1,1.45,3.4),segments=16)
        line('Brow',dark,[(s*x,z,r) for x,z,r in ([(4,310,.4),(10,312,1.4),(16,312,1.4),(21,310,.3)] if soft else [(2,304,1),(7,307,2.6),(15,311,2.8),(23,314,.3)])])
        line('Cheek',blue,[(s*8,296,.1),(s*15,296,1),(s*21,300,.1)])
        head_parts.update(set(g.objects)-before)
        x = s*49
        boot = fk.loft(g,'Boot',rust,[(10,x,-11,16,30),(13,x,-12,18,32),(17,x,-12,18,32),
                  (22,x,-9,17,29),(27,x,-5,16,23),(36,x,0,15,17),(47,x,0,14,15)])
        fk.loft(g,'Boot cuff',gold,[(34,x,0,15,17),(36,x,0,17,19),(41,x,0,16,18)])
        leg = fk.loft(g,'Trousers',cloth,[(z,s*cx,y,w,w+2) for z,cx,y,w in [
            (38,49,0,13),(43,49,0,18),(49,49,0,22),(54,49,0,20),(59,48,-1,23),
            (75,46,-3,21),(90,44,-6,21),(96,43,-6,24),(101,42,-5,22),
            (113,39,-2,26),(134,32,0,29),(147,27,0,28),(161,22,0,22)]],32,folds)
        join(torso,leg,boot,base)
        sleeve = tube('Sleeve',cloth,mirror([(41,0,243,18),(53,0,244,24),
                    (61,0,240,25),(67,0,232,23),(71,0,225,24)]),24)
        tube('Hem',blue,mirror([(68,0,230,24),(71,0,225,25),(73,0,222,23)]),24)
        arm = tube('Arm',jade,mirror([(68,0,230,16),(76,0,218,18),(82,-2,204,16),
                    (85,-5,197,13),(87,-13,189,15),(87,-22,179,17),(85,-30,169,14),(82,-37,158,10)]),24)
        tube('Bracer',gold,mirror([(85,-30,169,14.6),(84,-32,166,15),(82,-38,157,12)]),24)
        palm = fk.ellipsoid(g,'Palm',jade,(s*81,-41,149),(13,12,14))
        join(torso,sleeve,arm,palm)
        for i in range(4):
            u = 71+6.6*i
            if feat['hand']=='open' and s==-1:
                end = 119+abs(i-1.5)*4
                path = [(u,-44,147,4.2),(u,-45,139,3.9),
                        (u+2*(i-1.5),-46,130,3.5),(u+3*(i-1.5),-49,end,2.9),
                        (u+3*(i-1.5),-50,end-2,1.5)]
            else:
                path = [(u,-45,152,4),(u,-51,148,4.2),(u,-52,142,4),
                        (u,-48,137,3.7),(u,-42,138,3)]
            join(palm,tube('Finger',jade,mirror(path),12))
        thumb = tube('Thumb',jade,mirror([(72,-44,155,6),(68,-50,151,5),
                     (70,-55,148,4.8),(77,-55,146,3)]))
        join(palm,thumb)
    # Anchor head changes at the neck; scale the complete body and outfit together.
    pivot = Vector((0,0,.273))
    for ob in g.objects:
        if ob in head_parts:
            ob.location = pivot+(ob.location-pivot)*shape['head_scale']
            ob.scale *= shape['head_scale']
        elif ob.name not in ('Basalt','Base inlay'):
            ob.location.x *= shape['build']
            ob.scale.x *= shape['build']
    bpy.context.view_layer.update()
    box, _ = finish.bounds(list(g.objects))
    root = fk.make_root(g,'Figure',shape['height_mm']*.001, nominal=float(box[1,2]-box[0,2]))
    root['blueprint'] = review_template(data)['spec_sha256']
    fk.contacts(g,contacts)


VIEWS = ('hero','front','right','back','face')


def preview_digest(stem):
    digest = hashlib.sha256()
    for view in VIEWS:
        path = Path(f'{stem}-{view}.png')
        require(path.is_file() and path.stat().st_size, f'missing preview: {path.name}')
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main():
    import argparse
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import finish
    import figurine_kit as fk
    parser = argparse.ArgumentParser(allow_abbrev=False)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--spec',type=Path)
    inputs.add_argument('--preset',choices=['king'])
    parser.add_argument('--review',type=Path)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--formats',nargs='+',choices=['blend','glb'],default=['blend','glb'])
    args = parser.parse_args(sys.argv[sys.argv.index('--')+1:])
    data = validate(king_spec() if args.preset else json.loads(args.spec.read_text(encoding='utf-8-sig')))
    output = args.out.resolve()
    template = Path(str(output)+'-review.json')
    if args.review:
        record = json.loads(args.review.read_text(encoding='utf-8-sig'))
        require(can_publish(data,record),'Need matching visual review; unverified references allow previews only')
        require(args.review.name.endswith('-review.json'),'keep original review name')
        stem = str(args.review.resolve())[:-len('-review.json')]
        require(record.get('views_sha256')==preview_digest(stem),'previews changed; repeat review')
        options = ['--formats',*args.formats,'--views','hero']
    else:
        require(not template.exists() and not template.is_symlink(),'choose a fresh preview prefix')
        options = ['--formats','png','--views',*VIEWS,'--size','480','--samples','4']
    fk.run(lambda group: build(group,data))
    meshes = finish.objects('Model')
    triangles = sum(len(o.data.loop_triangles) for o in meshes if o.type=='MESH')
    require(triangles<=50000,f'over figure budget: {triangles}')
    face = next(o for o in meshes if o.name=='Portrait')
    head_box,_ = finish.bounds([face])
    finish.ANGLES['face'] = (0,0)
    original_frame = finish.frame

    def frame(camera, box, view):
        if view=='face':
            center, size = original_frame(camera,head_box,view)
            camera.data.ortho_scale = size*1.85
            camera.data.clip_end = max(camera.data.clip_end, size*15)
            return center, size
        return original_frame(camera,box,view)

    finish.frame = frame
    sys.argv[sys.argv.index('--')+1:] = ['--out', str(output), *options]
    vertices = sum(len(o.data.vertices) for o in meshes if o.type=='MESH')
    report = finish.publish()
    report['vertices_source'] = vertices
    report['subject'] = data['subject']
    report['triangles'] = triangles
    if not args.review:
        record = review_template(data)
        record['views_sha256'] = preview_digest(output)
        with template.open('x',encoding='utf-8') as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        report['review'] = str(template)
    print(json.dumps(dict(status='ok' if args.review else 'preview',data=report)))


if __name__=='__main__':
    main()

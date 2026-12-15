"""Jade guardian. Legacy example path; only reuse the construction methods."""
from math import cos, sin, sqrt
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import figurine_kit as fk


def build(g):
    jade = fk.material('Jade', '65B865')
    dark = fk.material('Ink', '182137')
    cloth = fk.material('Indigo', '393965')
    blue = fk.material('Storm', '288998')
    rust = fk.material('Leather', '813D32')
    gold = fk.material('Amber', 'F7AC49', .32, .38)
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
    fk.loft(g,'Collar',blue,[(251,0,0,41,29),(257,0,0,38,29),(266,0,0,26,23),(268,0,0,21,20)])
    skull = [(273,0,-13,7,8),(277,0,-9,16,15),(286,0,-4,23,22),
             (299,0,-2,28,25),(310,0,-1,29,26),(323,0,0,28,26),
             (332,0,0,24,23),(339,0,0,16,15),(342,0,0,8,8),(343,0,0,2,2)]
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
    crest = fk.ellipsoid(g,'Sun',gold,(0,-35,221),(18,5,18))
    join(torso,crest)
    fk.ellipsoid(g,'Enamel',dark,(0,-38,221),(15,3,15))
    fk.surface_patch(g,'Star',gold,[(-11,220,222),(-3,218,224),(0,208,234),(3,218,224),(11,220,222)],
                     lambda x,z: -38-3*sqrt(max(0,1-(x*x+(z-221)**2)/225)))
    for s in (-1,1):
        def mirror(points):
            return [(s*x,y,z,r) for x,y,z,r in points]

        ear = fk.sweep(g,'Ear',jade,mirror([(19,0,297,9),(29,0,301,11),
                    (39,3,309,8),(48,5,320,4),(54,7,332,.5)]),20,.65)
        join(head,ear)
        tube('Ear ridge',blue,mirror([(27,-6,298,2),(32,-6,303,3),(40,-2,311,2),(49,3,323,.3)]))
        horn = tube('Crown',gold,mirror([(13,-5,330,7),(17,-7,338,6),
                    (22,-9,345,4),(28,-11,350,2),(35,-11,352,.35)]))
        join(head,horn)
        eye = [(4,299,301),(8,298,304),(13,298,307),(18,300,309),(21,304,310)]
        for inset,mat,off in [(0,dark,.55),(.8,ivory,.98)]:
            strips = sorted((s*x,lo+inset,hi-inset) for x,lo,hi in eye)
            patch = fk.surface_patch(g,'Eye',mat,strips,front,off,2)
            join(head,patch)
        fk.ellipsoid(g,'Pupil',dark,(s*10,front(10,302)-1,302),(2.1,1.3,3.1),segments=16)
        line('Brow',dark,[(s*x,z,r) for x,z,r in [(2,304,1),(7,307,2.6),(15,311,2.8),(23,314,.3)]])
        line('Cheek',blue,[(s*8,296,.1),(s*15,296,1),(s*21,300,.1)])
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
            finger = tube('Finger',jade,mirror([(u,-45,152,4),(u,-51,148,4.2),
                         (u,-52,142,4),(u,-48,137,3.7),(u,-42,138,3)]),12)
            join(palm,finger)
        thumb = tube('Thumb',jade,mirror([(72,-44,155,6),(68,-50,151,5),
                     (70,-55,148,4.8),(77,-55,146,3)]))
        join(palm,thumb)
    fk.make_root(g,'Mountain guardian',.36)
    fk.contacts(g,contacts)


if __name__ == '__main__':
    fk.run(build)

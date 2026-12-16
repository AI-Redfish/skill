"""Restored King Piccolo. Original procedural sculpture; dimensions in mm."""
from math import sin, cos, sqrt, pi


def blueprint():
    base = 'https://www.dbzfigures.com/wp-content/uploads/2025/07/'
    return dict(subject='比克大魔王 · 恢复青春站姿', source='observed',
        references=[base+'514333951_1142416417921478_535666259763925699_n-819x1024.jpg',
                    base+'514402259_1142416411254812_316826668671608638_n-819x1024.jpg',
                    base+'514404620_1142416421254811_9084454314132650764_n-819x1024.jpg'],
        evidence=['站姿：双拳垂下，紫色腰封，宽裤收在棕色尖鞋上方；背面不可见',
                  '俯视：双触角向外弯，金黄色臂纹有红边；鞋底不可见',
                  '坐姿仅参考脸和胸：尖耳上挑，白底红边紫色魔字；背面被椅背挡住'],
        inferred=['背部衣褶、鞋底、展示台，表情与关节简化为静态雕塑'],
        features=dict(ears='pointed',crown='feelers',hand='fist',face='sharp',badge='ma'),
        shape=dict(height_mm=240,head_scale=1,build=1),
        colors=dict(skin='79AF32',cloth='192E49',trim='764991',accent='F7CE80'))


def build(g, data):
    import figurine_kit as fk
    import finish
    c = data['colors']
    skin, cloth, purple, amber = [fk.material(k,c[k],.46) for k in ('skin','cloth','trim','accent')]
    ink, shade, red, white, boot, sole, brass = [fk.material(k,v,.43) for k,v in (
        ('Ink','201631'),('Leaf','416920'),('Piping','CB183C'),('Ivory','FFF8E9'),
        ('Suede','AC5B2C'),('Basalt','131829'),('Brass','CF9653'))]
    pairs=[]
    def chain(*parts):
        pairs.extend(zip(parts,parts[1:]))
    def loft(name,m,rows,n=32,warp=None):
        return fk.loft(g,name,m,rows,n,warp)
    def ball(name,m,center,r):
        return fk.ellipsoid(g,name,m,center,r,segments=20,ring_count=12)
    def tube(name,m,path,n=10):
        return fk.sweep(g,name,m,path,n)
    def front(rows):
        def y(x,z):
            for a,b in zip(rows,rows[1:]):
                if a[0]<=z<=b[0]:
                    t=(z-a[0])/(b[0]-a[0])
                    u,v,w,h=[p+(q-p)*t for p,q in zip(a[1:],b[1:])]
                    return v-h*sqrt(max(0,1-((x-u)/w)**2))
            raise ValueError((x,z))
        return y
    def folds(p,a,i):
        x,y,z=p
        wave=sin(5*a+i*.69)+.5*sin(9*a-i*.37)
        f=wave*min(1.65,i*.52)
        return x+sin(a)*f,y-cos(a)*f,z+f*1.23
    base=fk.lathe(g,'Obsidian',[(85,0),(89,2),(89,6),(87,8),(83,9)],sole,80)
    fk.lathe(g,'Gilt line',[(88.9,3),(89.3,3.4),(89.3,4.6),(88.9,5)],brass,80)
    hips=loft('Gather',cloth,[(154,0,0,14,15),(160,0,0,31,21),(178,0,0,37,25),(194,0,0,31,22)],36,folds)
    chest=[(187,0,0,28,20),(198,0,0,32,24),(205,0,0,37,27),(210,0,0,34,25),
           (215,0,0,39,27),(224,0,0,41,28),(232,0,0,44,30),(243,0,0,49,32),
           (255,0,0,51,33),(265,0,0,50,31),(272,0,0,45,28),(277,0,0,24,21),(278,0,0,18,18)]
    vest=loft('Sleeveless tunic',cloth,chest,56)
    neck=loft('Neck',skin,[(270,0,0,21,19),(279,0,0,17,16),(290,0,-1,14,14),(305,0,0,15,14)])
    chain(hips,vest,neck)
    for i in range(4):
        z=183+4.6*i
        loft('Sash',purple,[(z,0,0,34,25),(z+2,0,0,36,27),(z+5,0,0,36,27),(z+7,0,0,33,25)],44,
             lambda p,a,j:(p[0],p[1],p[2]+(3-i*1.8)*sin(a)+1.3*sin(a*3+i)))
    # Concentric curved relief, profiled into the actual chest. No system font required.
    # Project both the background and the lettering onto the same shallow cylinder.
    def fabric(x,z):
        return -33.1 + .0055*x*x
    for radius,mat,offset in [(23,red,1.1),(21,white,1.85)]:
        strips=[(radius*sin(a),248-radius*cos(a),248+radius*cos(a)) for a in [i*pi/48 for i in range(-23,24)]]
        disc=fk.surface_patch(g,'Roundel',mat,strips,fabric,offset,9)
        chain(vest,disc)
    # Hand-drawn strokes of 广, 林 and 鬼 in local x,z coordinates.
    strokes=[ [(-1,17),(1,15)],[(-13,13),(13,13)],[(-12,13),(-12,1),(-13,-5),(-16,-9)],
        [(-10,9),(0,9)],[(-5,11),(-5,3)],[(-5,9),(-10,4)],[(-5,9),(-1,5)],
        [(2,9),(13,9)],[(7,11),(7,3)],[(7,9),(1,4)],[(7,9),(13,4)],
        [(0,4),(-2,1)],[(-8,1),(10,1)], [(-8,1),(-8,-7)],[(10,1),(10,-7)],
        [(-8,-3),(10,-3)],[(-8,-7),(10,-7)],[(1,1),(1,-7)],
        [(-2,-7),(-4,-12),(-10,-15)],[(1,-7),(1,-13),(3,-15),(11,-15),(13,-12)],
        [(6,-8),(4,-11),(10,-11)],[(9,-9),(11,-12)]]
    for stroke in strokes:
        path=[]
        for (x,z),(u,v) in zip(stroke,stroke[1:]):
            steps=max(1,int(max(abs(u-x),abs(v-z))/2))
            path.extend((x+(u-x)*j/steps,z+(v-z)*j/steps) for j in range(steps))
        path.append(stroke[-1])
        tube('Calligraphy',purple,[(x,fabric(x,248+z)-1.96,248+z,.96) for x,z in path],8)
    skull=[(289,0,-12,5,7),(292,0,-10,9,12),(298,0,-7,14,16),(306,0,-4,18,20),
           (315,0,-2,21,22),(324,0,-1,22,23),(333,0,0,21.8,22),(341,0,0,19,20),
           (347,0,0,14,15),(351,0,0,8,9),(352,0,0,3,4)]
    head=loft('Portrait',skin,skull,48)
    chain(neck,head)
    face=front(skull)
    def stroke(name,m,coords,off=.3):
        return tube(name,m,[(x,face(x,z)-off,z,r) for x,z,r in coords])
    def patch(name,m,rows,off):
        ob=fk.surface_patch(g,name,m,sorted(rows),face,off,3)
        chain(head,ob)
    patch('Smirk',ink,[(x,296+.047*x*x,302+.022*x*x) for x in range(-11,12)],.65)
    patch('Teeth',white,[(x,298.7+.031*x*x,301.4+.022*x*x) for x in range(-10,11)],1.05)
    loft('Nose',skin,[(304,0,-23,2,2),(306,0,-25,3.2,4),(311,0,-23,2,4),(316,0,-22,1.5,2.2)],16)
    for s in (-1,1):
        def mirror(rows):
            return [(x*s,y,z,r) for x,y,z,r in rows]
        def line(name,m,rows,off=.3):
            return stroke(name,m,[(s*x,z,r) for x,z,r in rows],off)
        ear=fk.sweep(g,'Ear',skin,mirror([(15,0,307,6),(21,0,309,9),(27,1,314,7),(33,3,321,4.3),(39,5,331,.32)]),20,.55)
        chain(head,ear)
        tube('Concha',shade,mirror([(22,-4,308,1),(25,-3,312,3),(30,0,318,2),(36,3,326,.2)]))
        antenna=tube('Feeler',skin,mirror([(8,-19,332,2.7),(10,-24,334,2.25),(14,-30,337,1.95),(19,-35,339,1.65),(25,-39,339,1.5),(30,-42,337,1.4),(32,-43,334,1.05)]),16)
        chain(head,antenna)
        eye=[(2.8,312,314),(6,310.5,316),(10,310.7,318.5),(14,312,321),(17,315,322),(18,318,322)]
        for inset,m,o in [(0,ink,.64),(.76,white,1.07)]:
            patch('Gaze',m,[(s*x,lo+inset,hi-inset) for x,lo,hi in eye],o)
        ball('Iris',ink,(s*7.2,face(7.2,314.5)-1.1,314.5),(1.36,.93,2.08))
        line('Brow ridge',skin,[(1,317,1),(5,319,2.85),(11,323,3),(17,326,1.9),(20,327,.25)],.7)
        line('Furrow',shade,[(1.2,320,.2),(3,324,.75),(7,328,.1)])
        line('Malar',shade,[(4,309,.1),(10,308,.65),(16,311,.15)])
        line('Cheek',skin,[(7,306,.35),(12,307,1.35),(17,311,.25)],0)
        line('Fang',white,[(7,301.8,1.32),(7,298,.1)],1.22)
        # Pants flare from the ankle and gather above the knee.
        leg=loft('Silk trousers',cloth,[(z,s*x,y,w,h) for z,x,y,w,h in [
            (42,53,0,10,12),(47,53,0,16,18),(54,53,0,20,21),(64,52,0,24,24),
            (77,49,-1,24,24),(83,48,-2,21,22),(87,47,-4,23,25),(99,45,-6,22,23),
            (105,44,-6,20,22),(110,43,-6,25,26),(116,42,-6,24,25),(130,37,-4,26,27),
            (151,31,0,27,27),(168,24,0,25,24),(178,19,0,18,19),(187,14,0,14,16)]],40,folds)
        def shoe(name,m,rows):
            return loft(name,m,[(z,s*(53-y*.24),y,w,h) for z,y,w,h in rows],32,
                lambda p,a,i:(p[0]+s*cos(a)*rows[i][3]*.24,p[1],p[2]))
        foot=shoe('Pointed boot',boot,[(9,-12,12,28),(11,-13,13,30),(15,-11,13,28),(20,-7,12,23),(25,-3,12,17),(31,0,11,13),(39,0,10,11),(47,0,10,11)])
        shoe('Turned cuff',boot,[(31,0,11,13),(34,0,14,15),(37,0,12,14),(39,0,14,15),(42,0,13,14)])
        chain(hips,leg,foot,base)
        arm_rows=[(z,s*x,y,w,w+1) for z,x,y,w in [
            (170,77,-20,8),(181,78,-17,10),(193,79,-13,14),(202,78,-9,15),(213,76,-4,11),
            (219,74,-2,11),(230,70,-1,15),(241,66,0,16),(249,61,0,17),(258,56,0,19),
            (265,54,0,17),(270,52,0,12),(272,51,0,5)]]
        arm=loft('Arm',skin,arm_rows,48)
        # Map closed elliptic sections from angular coordinates onto the arm.
        # Each rib lies outside the rim; their backs penetrate the support.
        def arm_section(z):
            for a,b in zip(arm_rows,arm_rows[1:]):
                if a[0]<=z<=b[0]:
                    t=(z-a[0])/(b[0]-a[0])
                    return [u+(v-u)*t for u,v in zip(a[1:],b[1:])]
            raise ValueError(z)
        for z0,h,angle,width in [(258,13.7,1.12,1.52),(232,13.8,.18,1.03),(196,16.6,.86,1.16)]:
            rim=None
            for border,m in [(True,red),(False,amber)]:
                rows=[]
                for j in range(35):
                    t=(j-17)*pi/35
                    z=z0+(h if border else h-1.45)*sin(t)
                    rows.append((z,0,0,width*cos(t)*(1 if border else .89),cos(t)))
                def conform(p,a,j):
                    arc,depth,z=p
                    x,y,w,d=arm_section(z)
                    theta=angle+s*arc
                    relief=(.34 if border else 1.12)-depth*(1.23 if border else 2.42+.58*cos(1.46*(z-z0)))
                    return x+s*(w+relief)*sin(theta),y-(d+relief)*cos(theta),z
                panel=loft('Piping' if border else 'Ribbed plate',m,rows,24,conform)
                if border:
                    rim=panel
                    chain(arm,rim)
                else:
                    chain(rim,panel)
        for j in range(3):
            z=170+3*j
            loft('Wrist wrap',red,[(z,s*77,-20,10,11),(z+2,s*77,-20,11,12),(z+4,s*77,-20,10,11)],20)
        palm=loft('Palm',skin,[(z,s*76,y,w,h) for z,y,w,h in [(151,-23,7,7),(155,-24,11,10),(163,-23,12,10),(170,-21,9,9),(174,-20,8,8)]],20)
        chain(vest,arm,palm)
        for j in range(4):
            x=67.6+5.6*j
            dz=abs(j-1.2)*1.45
            chain(palm,tube('Knuckle',skin,mirror([(x,-28,164-dz,3.25),(x,-32,160-dz,3.4),(x,-32,155-dz,3.2),(x,-29,151-dz,3.1),(x,-24,152-dz,2.5)]),12))
        chain(palm,tube('Thumb',skin,mirror([(68,-24,167,4.5),(65,-29,164,4.45),(67,-34,160,4),(73,-35,158,3)]),14))
    box,_=finish.bounds(list(g.objects))
    fk.make_root(g,'King Piccolo',data['shape']['height_mm']*.001,nominal=float(box[1,2]-box[0,2]))
    fk.contacts(g,pairs)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gerber2epro.py - 把 Gerber 压缩包按比例缩小，转成嘉立创EDA专业版工程 (.epro2)

用法:
    python gerber2epro.py 你的Gerber.zip                 # 默认最长边缩到 99mm
    python gerber2epro.py 你的Gerber.zip --size 95       # 最长边缩到 95mm
    python gerber2epro.py 你的Gerber.zip --scale 0.5     # 指定缩放倍数
    python gerber2epro.py 你的Gerber.zip --raw           # 嵌赛证书也不做减金处理
也可以直接把 Gerber 压缩包拖到 拖到这里运行.bat 上。

依赖: Python 3.8+, shapely>=2.0, pillow(画预览图，可选)

只处理图形层: 顶/底层铜、顶/底层阻焊、顶/底层丝印、板框。钻孔、内层、贴片层会被忽略。
图形全部画成无网络的"填充"，适合证书、logo 这类 PCB 工艺品。
识别到 148x210mm 的嵌赛 PCB 证书时，会自动把背面边框等改成丝印，让沉金面积压到 20 平方厘米以内。
同目录下的 pcb_template.txt 是嘉立创EDA新建 PCB 的默认图层和规则设置，缺了也能用。
"""
import argparse, io, json, math, os, re, secrets, sys, time, zipfile

try:
    from shapely.geometry import Polygon, LineString, Point, MultiPolygon, GeometryCollection, box
    from shapely.ops import unary_union, polygonize
    from shapely import affinity
    from shapely.geometry.polygon import orient
except ImportError:
    print('缺少 shapely，请先运行: pip install shapely')
    sys.exit(1)

MIL = 1 / 0.0254
EDITOR_VERSION = '4.1.97'

# 文件名后缀 -> (EDA 图层号, 中文名)
LAYER_MAP = [
    (('.gtl',), 1, '顶层铜'),
    (('.gbl',), 2, '底层铜'),
    (('.gto',), 3, '顶层丝印'),
    (('.gbo',), 4, '底层丝印'),
    (('.gts',), 5, '顶层阻焊(开窗)'),
    (('.gbs',), 6, '底层阻焊(开窗)'),
]
OUTLINE_EXT = ('.gko', '.gm1', '.gml')


# ---------------------------------------------------------------- Gerber 解析
class Gerber:
    def __init__(self, text, name=''):
        self.name = name
        self.unit = 1.0
        self.dec = 5
        self.zero_trailing = False
        self.ndigits = 6
        self.aps = {}
        self.items = []          # (polarity, kind, data)
        self.warn = set()
        self._parse(text)

    def _num(self, s):
        if s is None:
            return None
        neg = s.startswith('-')
        s = s.lstrip('+-')
        if '.' in s:
            v = float(s)
        else:
            if self.zero_trailing:
                s = s.ljust(self.ndigits, '0')
            v = int(s) / 10 ** self.dec
        return (-v if neg else v) * self.unit

    def _parse(self, text):
        x = y = 0.0
        mode = 'G01'
        quadrant = 'G75'
        polarity = 'D'
        cur = None
        region = False
        contour = []
        tokens = re.findall(r'%[^%]*%|[^%*]+\*', text.replace('\r', '').replace('\n', ''))
        for tok in tokens:
            if tok.startswith('%'):
                for blk in tok.strip('%').split('*'):
                    blk = blk.strip()
                    if not blk:
                        continue
                    m = re.match(r'FS([LT])([AI])X(\d)(\d)Y(\d)(\d)', blk)
                    if m:
                        self.zero_trailing = m.group(1) == 'T'
                        if m.group(2) == 'I':
                            self.warn.add('不支持增量坐标格式')
                        self.dec = int(m.group(4))
                        self.ndigits = int(m.group(3)) + int(m.group(4))
                    elif blk.startswith('MOIN'):
                        self.unit = 25.4
                    elif blk.startswith('MOMM'):
                        self.unit = 1.0
                    elif blk.startswith('LPD'):
                        polarity = 'D'
                    elif blk.startswith('LPC'):
                        polarity = 'C'
                    elif blk.startswith('AM'):
                        self.warn.add('含有宏孔径(AM)，该部分图形会被忽略')
                    else:
                        m = re.match(r'ADD(\d+)([A-Za-z_][\w.$]*),?(.*)', blk)
                        if m:
                            p = [float(v) for v in m.group(3).split('X') if v]
                            self.aps[int(m.group(1))] = (m.group(2), p)
                continue
            line = tok[:-1].strip()
            if not line or line.startswith('G04') or line.startswith('M0'):
                continue
            m = re.match(r'^G0*(\d+)', line)
            if m:
                g = int(m.group(1))
                if g in (1, 2, 3):
                    mode = 'G0%d' % g
                elif g in (74, 75):
                    quadrant = 'G%d' % g
                elif g == 36:
                    region, contour = True, []
                elif g == 37:
                    if len(contour) > 2:
                        self.items.append((polarity, 'region', contour))
                    region, contour = False, []
                line = line[m.end():]
            m = re.fullmatch(r'D0*(\d+)', line)
            if m and int(m.group(1)) >= 10:
                cur = int(m.group(1))
                continue
            m = re.match(r'^(?:X([+-]?[\d.]+))?(?:Y([+-]?[\d.]+))?(?:I([+-]?[\d.]+))?(?:J([+-]?[\d.]+))?D0*([123])$', line)
            if not m:
                continue
            nx = self._num(m.group(1)) if m.group(1) is not None else x
            ny = self._num(m.group(2)) if m.group(2) is not None else y
            i = self._num(m.group(3)) or 0.0
            j = self._num(m.group(4)) or 0.0
            d = m.group(5)
            if d == '2':
                if region:
                    if len(contour) > 2:
                        self.items.append((polarity, 'region', contour))
                    contour = [(nx, ny)]
                x, y = nx, ny
                continue
            if d == '3':
                self.items.append((polarity, 'flash', (cur, nx, ny)))
                x, y = nx, ny
                continue
            pts = [(x, y), (nx, ny)] if mode == 'G01' else self._arc(x, y, nx, ny, i, j, mode, quadrant)
            if region:
                if not contour:
                    contour = [(x, y)]
                contour.extend(pts[1:])
            else:
                self.items.append((polarity, 'stroke', (cur, pts)))
            x, y = nx, ny

    @staticmethod
    def _arc(x, y, nx, ny, i, j, mode, quadrant):
        if quadrant == 'G74':
            best = None
            for si in (1, -1):
                for sj in (1, -1):
                    cx, cy = x + si * abs(i), y + sj * abs(j)
                    err = abs(math.hypot(x - cx, y - cy) - math.hypot(nx - cx, ny - cy))
                    if best is None or err < best[0]:
                        best = (err, cx, cy)
            cx, cy = best[1], best[2]
        else:
            cx, cy = x + i, y + j
        r = math.hypot(x - cx, y - cy)
        a0 = math.atan2(y - cy, x - cx)
        a1 = math.atan2(ny - cy, nx - cx)
        if mode == 'G03':
            if a1 <= a0 + 1e-12:
                a1 += 2 * math.pi
        else:
            if a1 >= a0 - 1e-12:
                a1 -= 2 * math.pi
        n = max(8, int(abs(a1 - a0) * max(r, 0.01) * 10) + 2)
        pts = [(cx + r * math.cos(a0 + (a1 - a0) * k / n), cy + r * math.sin(a0 + (a1 - a0) * k / n)) for k in range(n + 1)]
        pts[0], pts[-1] = (x, y), (nx, ny)
        return pts

    def _ap_shape(self, ap, cx, cy):
        if ap not in self.aps:
            return None
        t, p = self.aps[ap]
        u = self.unit
        if t == 'C':
            return Point(cx, cy).buffer(p[0] * u / 2, 32)
        if t == 'R':
            return box(cx - p[0] * u / 2, cy - p[1] * u / 2, cx + p[0] * u / 2, cy + p[1] * u / 2)
        if t == 'O':
            w, h = p[0] * u, p[1] * u
            if w >= h:
                return LineString([(cx - (w - h) / 2, cy), (cx + (w - h) / 2, cy)]).buffer(h / 2, 32) if w > h else Point(cx, cy).buffer(h / 2, 32)
            return LineString([(cx, cy - (h - w) / 2), (cx, cy + (h - w) / 2)]).buffer(w / 2, 32)
        if t == 'P':
            r, n = p[0] * u / 2, int(p[1])
            rot = math.radians(p[2]) if len(p) > 2 else 0
            return Polygon([(cx + r * math.cos(rot + 2 * math.pi * k / n), cy + r * math.sin(rot + 2 * math.pi * k / n)) for k in range(n)])
        self.warn.add('不认识的孔径类型 %s' % t)
        return None

    def _stroke(self, ap, pts):
        if ap not in self.aps:
            return None
        t, p = self.aps[ap]
        if len(pts) < 2 or LineString(pts).length == 0:
            return self._ap_shape(ap, *pts[0])
        if t == 'C':
            return LineString(pts).buffer(p[0] * self.unit / 2, 16)
        if t == 'R' and len(pts) == 2:
            a, b = self._ap_shape(ap, *pts[0]), self._ap_shape(ap, *pts[1])
            return unary_union([a, b]).convex_hull
        return LineString(pts).buffer(min(p[:2]) * self.unit / 2, 16)

    def geometry(self):
        result = None
        groups = []
        for pol, kind, data in self.items:
            if kind == 'region':
                g = Polygon(data).buffer(0)
            elif kind == 'flash':
                g = self._ap_shape(*data)
            else:
                g = self._stroke(*data)
            if g is None or g.is_empty:
                continue
            if groups and groups[-1][0] == pol:
                groups[-1][1].append(g)
            else:
                groups.append((pol, [g]))
        for pol, gs in groups:
            u = unary_union(gs)
            if pol == 'D':
                result = u if result is None else result.union(u)
            elif result is not None:
                result = result.difference(u)
        return result if result is not None else GeometryCollection()

    def centerlines(self):
        lines = []
        for pol, kind, data in self.items:
            if kind == 'stroke' and len(data[1]) > 1:
                lines.append(LineString(data[1]))
            elif kind == 'region':
                lines.append(LineString(list(data) + [data[0]]))
        return lines


# ---------------------------------------------------------------- 读取压缩包
def read_inputs(path):
    files = {}
    if os.path.isdir(path):
        for fn in os.listdir(path):
            fp = os.path.join(path, fn)
            if os.path.isfile(fp):
                files[fn] = open(fp, 'rb').read()
    else:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                if not info.is_dir():
                    files[os.path.basename(info.filename)] = z.read(info)
    return files


def pick(files, exts):
    for fn, data in files.items():
        if fn.lower().endswith(exts):
            return fn, data.decode('latin-1')
    return None, None


def polygons_of(g):
    if g is None or g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    if isinstance(g, (MultiPolygon, GeometryCollection)):
        out = []
        for x in g.geoms:
            out += polygons_of(x)
        return out
    return []


# ---------------------------------------------------------------- 嵌赛证书预设
# 2026 嵌赛 FPGA 赛道 PCB 证书(148x210mm)。坐标是原始尺寸下、从正面看过去的毫米数。
# 背面只保留中间安路科技广告的镀金，四周边框、二维码、横幅、底部花纹改成底层丝印，
# "安路科技"四个字削细，让沉金面积压到 19 平方厘米以内(嘉立创免费沉金上限 20)。
CERT_SIZE = (148.0, 210.0)
CERT_FRAME_MARGIN = 7.21
CERT_KEEP_Y_MIN = 42.0
CERT_KEEP_Y_MAX = 199.83
CERT_LOGO_BOX = (8.49, 182.0, 61.5, 199.4)
CERT_LOGO_THIN_MM = 0.10


def is_certificate(W0, H0, layer_ids):
    return abs(W0 - CERT_SIZE[0]) < 1 and abs(H0 - CERT_SIZE[1]) < 1 and 2 in layer_ids and 6 in layer_ids


def split_certificate_back(cu_polys, ox, oy, W0, H0):
    m = CERT_FRAME_MARGIN
    inner = box(ox + m, oy + m, ox + W0 - m, oy + H0 - m)
    gold, silk = [], []
    for p in cu_polys:
        frame = p.difference(inner).area / max(p.area, 1e-12) > 0.5
        y = p.representative_point().y - oy
        top = p.bounds[3] - oy
        (gold if (not frame and y > CERT_KEEP_Y_MIN and top <= CERT_KEEP_Y_MAX) else silk).append(p)
    return gold, silk


# ---------------------------------------------------------------- 生成工程
def rid():
    return secrets.token_hex(8)


def ring_path(coords):
    pts = list(coords)
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    flat = [round(pts[0][0] * MIL, 2), round(pts[0][1] * MIL, 2), 'L']
    for x, y in pts[1:]:
        flat += [round(x * MIL, 2), round(y * MIL, 2)]
    return flat


def rec(outer, inner):
    return json.dumps(outer, ensure_ascii=False, separators=(',', ':')) + '||' + json.dumps(inner, ensure_ascii=False, separators=(',', ':')) + '|'


def load_pcb_template():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pcb_template.txt')
    if not os.path.exists(p):
        return [], 0
    lines = [l.strip() for l in open(p, encoding='utf-8').read().split('\n') if l.strip()]
    mx = max(json.loads(l.split('||', 1)[0]).get('ticket', 0) for l in lines)
    return lines, mx


def build_epro2(title, layers, outline_poly):
    now = int(time.time() * 1000)
    client, board, pcb = rid(), rid(), rid()
    head = lambda doc, uuid: rec({'type': 'DOCHEAD'}, {'docType': doc, 'client': client, 'uuid': uuid, 'updateTime': now,
                                                       'version': str(now), 'editVersion': EDITOR_VERSION, 'user': {}})
    tpl, ticket = load_pcb_template()
    lines = [head('BOARD', board), rec({'type': 'META', 'ticket': 1, 'id': 'META'}, {'title': 'Board1', 'zIndex': 1}),
             head('PCB', pcb), rec({'type': 'META', 'ticket': 2, 'id': 'META'}, {'title': 'PCB1', 'parent': '', 'source': '', 'board': board, 'zIndex': None})]
    if tpl:
        lines += tpl
    else:
        lines.append(rec({'type': 'CANVAS', 'ticket': 3, 'id': 'CANVAS'}, {'originX': 0, 'originY': 0, 'unit': 'mm'}))
    ticket = max(ticket, 10) + 1
    lines.append(rec({'type': 'POLY', 'ticket': ticket, 'id': rid()},
                     {'partitionId': '', 'groupId': 0, 'netName': '', 'layerId': 11, 'width': 10, 'path': ring_path(outline_poly.exterior.coords),
                      'locked': False, 'zIndex': -1, 'polyType': 'NORMAL'}))
    for layer_id, polys in sorted(layers.items()):
        for p in polys:
            ticket += 1
            p = orient(p, sign=-1.0)
            path = [ring_path(p.exterior.coords)] + [ring_path(r.coords) for r in p.interiors]
            lines.append(rec({'type': 'FILL', 'ticket': ticket, 'id': rid()},
                             {'partitionId': '', 'groupId': 0, 'netName': '', 'layerId': layer_id, 'width': 0.2, 'fillStyle': 'SOLID', 'path': path,
                              'locked': False, 'zIndex': -1, 'isBridgingCopper': False, 'networkList': [], 'preNet': '', 'refs': [None]}))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('IMAGE/', b'')
        z.writestr('project2.json', json.dumps({'title': title, 'cbb_project': False, 'editorVersion': EDITOR_VERSION, 'introduction': '',
                                                'description': '', 'custom_tags': ''}, ensure_ascii=False, indent=2))
        z.writestr(title + '.epru', '\n'.join(lines) + '\n')
    return buf.getvalue()


def gold_area(layers, cu, mask):
    a = layers.get(cu, [])
    b = layers.get(mask, [])
    if not a or not b:
        return 0.0
    return unary_union(a).intersection(unary_union(b)).area


# ---------------------------------------------------------------- 预览图
def preview(path_png, layers, outline_poly, W, H):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    S = 12
    BOARD, CU, GOLD, SILK = (20, 70, 35), (45, 105, 55), (225, 175, 60), (245, 245, 245)
    w, h = int(W * S) + 20, int(H * S) + 20
    img = Image.new('RGB', (w * 2 + 20, h), (0, 0, 0))
    for side, (cu, mask, silk, mirror) in enumerate([(1, 5, 3, False), (2, 6, 4, True)]):
        sub = Image.new('RGB', (w, h), (0, 0, 0))
        dr = ImageDraw.Draw(sub)
        tf = lambda pt: ((pt[0] * S + 10) if not mirror else (w - 10 - pt[0] * S), h - 10 - pt[1] * S)
        dr.polygon([tf(pt) for pt in outline_poly.exterior.coords], fill=BOARD)

        def draw(g, col):
            for p in sorted(polygons_of(g), key=lambda q: -q.area):
                dr.polygon([tf(pt) for pt in p.exterior.coords], fill=col)
                for r in p.interiors:
                    dr.polygon([tf(pt) for pt in r.coords], fill=BOARD)
        cu_g = unary_union(layers.get(cu, []))
        draw(cu_g, CU)
        draw(cu_g.intersection(unary_union(layers.get(mask, []))), GOLD)
        draw(unary_union(layers.get(silk, [])), SILK)
        img.paste(sub, (side * (w + 20), 0))
    img.save(path_png)
    return True


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description='Gerber 压缩包 -> 嘉立创EDA专业版工程(.epro2)，可按比例缩放')
    ap.add_argument('gerber', nargs='?', help='Gerber 压缩包(.zip)或解压后的文件夹')
    ap.add_argument('--size', type=float, default=99.0, help='缩放后最长边(毫米)，默认 99；原图更小时不放大')
    ap.add_argument('--scale', type=float, help='直接指定缩放倍数，优先于 --size')
    ap.add_argument('--raw', action='store_true', help='识别到嵌赛证书时也不做减金处理，原样缩小')
    ap.add_argument('--name', help='工程名，默认用压缩包文件名')
    ap.add_argument('--out', help='输出 .epro2 路径，默认放在压缩包旁边')
    ap.add_argument('--no-pause', action='store_true', help='结束时不等待回车')
    a = ap.parse_args()
    pause = os.name == 'nt' and not a.no_pause
    code = 0
    try:
        run(a)
    except Exception as e:
        print('\n出错了:', e)
        code = 1
    if pause:
        input('\n按回车退出')
    sys.exit(code)


def run(a):
    src = a.gerber or input('把 Gerber 压缩包拖进来再按回车: ').strip().strip('"')
    if not os.path.exists(src):
        raise RuntimeError('找不到文件: ' + src)
    files = read_inputs(src)
    t0 = time.time()
    print('读取 %s' % src)

    drills = [fn for fn, d in files.items() if fn.lower().endswith(('.drl', '.xln')) or (b'M48' in d[:200])]
    if drills:
        print('注意: 发现钻孔文件 %s，钻孔会被忽略' % ', '.join(drills))

    raw = {}
    names = {}
    for exts, lid, cname in LAYER_MAP:
        fn, text = pick(files, exts)
        if not fn:
            continue
        g = Gerber(text, fn)
        geom = g.geometry()
        for w in g.warn:
            print('注意(%s): %s' % (fn, w))
        if geom.is_empty:
            continue
        raw[lid] = geom
        names[lid] = cname
        print('  读取 %-12s %s' % (cname, fn), flush=True)
    if not raw:
        raise RuntimeError('压缩包里没找到 .GTL/.GBL/.GTS/.GBS/.GTO/.GBO 图形层')

    ofn, otext = pick(files, OUTLINE_EXT)
    outline = None
    if ofn:
        og = Gerber(otext, ofn)
        faces = list(polygonize(unary_union(og.centerlines())))
        if faces:
            outline = Polygon(max(faces, key=lambda p: p.area).exterior)
            inner = [f for f in faces if f.area < outline.area and outline.contains(f.representative_point())]
            if inner:
                print('注意: 板框里还有 %d 个内部轮廓(挖空/槽孔)，只保留最外圈' % len(inner))
    if outline is None:
        minx, miny, maxx, maxy = unary_union(list(raw.values())).bounds
        outline = box(minx - 1, miny - 1, maxx + 1, maxy + 1)
        print('注意: 没找到闭合板框，按图形外接矩形外扩 1mm 生成板框')

    minx, miny, maxx, maxy = outline.bounds
    W0, H0 = maxx - minx, maxy - miny
    s = a.scale if a.scale else min(1.0, a.size / max(W0, H0))
    W, H = W0 * s, H0 * s
    print('原始尺寸 %.1f x %.1f mm，缩放 %.4f 倍 -> %.2f x %.2f mm' % (W0, H0, s, W, H))
    if max(W, H) > 100:
        print('注意: 缩放后仍超过 100mm')

    polys = {lid: polygons_of(g) for lid, g in raw.items()}
    cert = is_certificate(W0, H0, raw.keys()) and not a.raw
    if cert:
        print('识别为嵌赛 PCB 证书: 背面只保留中间广告镀金，边框/二维码/横幅改为底层丝印，"安路科技"削细')
        gold_cu, to_silk = split_certificate_back(polys[2], minx, miny, W0, H0)
        gold_mask, _ = split_certificate_back(polys[6], minx, miny, W0, H0)
        polys[2] = gold_cu
        polys[6] = gold_mask
        polys[4] = polygons_of(unary_union(polys.get(4, []) + to_silk))

    tf = lambda g: affinity.scale(affinity.translate(g, -minx, -miny), s, s, origin=(0, 0))
    outline_s = tf(outline)
    layers = {}
    logo_box = box(*[v * s for v in CERT_LOGO_BOX])
    for lid, ps in polys.items():
        if not ps:
            continue
        g = tf(unary_union(ps)).simplify(0.0015, preserve_topology=True)
        plist = [p for p in polygons_of(g) if p.area > 1e-5]
        if cert and lid in (2, 6):
            out = []
            for p in plist:
                if logo_box.contains(p.representative_point()):
                    out += [q for q in polygons_of(p.buffer(-CERT_LOGO_THIN_MM, join_style=2)) if q.area > 1e-5]
                else:
                    out.append(p)
            plist = out
        if plist:
            layers[lid] = plist
    for lid in sorted(layers):
        print('  %-12s %d 块图形' % (LAYER_NAME[lid], len(layers[lid])))

    gt, gb = gold_area(layers, 1, 5) / 100, gold_area(layers, 2, 6) / 100
    est = (gt + gb) * JLC_FACTOR
    print('沉金(露铜)面积: 正面 %.2f + 背面 %.2f = %.2f 平方厘米，嘉立创大约按 %.1f 算' % (gt, gb, gt + gb, est))
    if est > 19.5:
        print('注意: 可能超过嘉立创免费沉金的 20 平方厘米上限，可以选喷锡，或者用 --size 缩得更小')

    title = a.name or re.sub(r'[\\/:*?"<>|]', '_', os.path.splitext(os.path.basename(src.rstrip('\\/')))[0])
    if not a.name:
        title = '%s_%dx%dmm' % (title, round(W), round(H))
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(src)), title + '.epro2')
    data = build_epro2(title, layers, outline_s)
    open(out, 'wb').write(data)
    print('\n已生成工程: %s (%.1f MB)' % (out, len(data) / 1e6))
    png = os.path.splitext(out)[0] + '_预览.png'
    if preview(png, layers, outline_s, W, H):
        print('预览图: %s (左正面，右背面，金色=沉金，白色=丝印)' % png)
    print('用时 %.0f 秒' % (time.time() - t0))
    print('\n下一步: 打开嘉立创EDA专业版 -> 文件 -> 导入 -> 嘉立创EDA专业版，选这个 .epro2，打开 PCB1 后点"PCB下单"')


JLC_FACTOR = 29.0 / 28.22
LAYER_NAME = {1: '顶层铜', 2: '底层铜', 3: '顶层丝印', 4: '底层丝印', 5: '顶层阻焊开窗', 6: '底层阻焊开窗'}

if __name__ == '__main__':
    main()

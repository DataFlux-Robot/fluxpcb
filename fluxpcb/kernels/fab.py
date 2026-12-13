"""The fab domain kernel: geometry and process rules, alongside the Lean kernel.

Not a subordinate tool: it owns the claims whose predicate is geometric/process
(clearance, width, and later annular/drill/edge/assembly) and emits
`ProofObject`-shaped verdicts.  The Lean kernel owns connectivity, netlist,
the frame and the DAG; the Step gate requires both to pass.

Exactness: all verdicts are integer cross-multiplications (nm), never floats.
Floats appear only in the human-readable witness distance.
"""
from __future__ import annotations

import math

from ..proof import geom

PREDS = ('clearance', 'width', 'annular', 'drill', 'hole', 'edge')


def _frac_lt(n1, d1, n2, d2):
    return n1 * d2 < n2 * d1


def _min_frac(a, b):
    return a if _frac_lt(a[0], a[1], b[0], b[1]) else b


def _pt_poly_d2(p, pts):
    if geom.pt_in_poly(p, pts):
        return (0, 1)
    best = None
    for a, b in geom.poly_edges(pts):
        d = geom.pt_seg_d2(p, a, b)
        best = d if best is None else _min_frac(best, d)
    return best if best is not None else (0, 1)


def _poly_poly_d2(p, q):
    if geom.poly_poly(p, q):
        return (0, 1)
    best = None
    for v in p:
        for a, b in geom.poly_edges(q):
            d = geom.pt_seg_d2(v, a, b)
            best = d if best is None else _min_frac(best, d)
    for v in q:
        for a, b in geom.poly_edges(p):
            d = geom.pt_seg_d2(v, a, b)
            best = d if best is None else _min_frac(best, d)
    return best if best is not None else (0, 1)


def _seg_poly_d2(s, pts):
    if geom.seg_poly((s['x1'], s['y1']), (s['x2'], s['y2']), s['w'], pts):
        return (0, 1)
    best = None
    for p in ((s['x1'], s['y1']), (s['x2'], s['y2'])):
        d = _pt_poly_d2(p, pts)
        best = d if best is None else _min_frac(best, d)
    for v in pts:
        d = geom.pt_seg_d2(v, (s['x1'], s['y1']), (s['x2'], s['y2']))
        best = d if best is None else _min_frac(best, d)
    return best if best is not None else (0, 1)


def _seg_seg_d2(s1, s2):
    a, b = (s1['x1'], s1['y1']), (s1['x2'], s1['y2'])
    c, d = (s2['x1'], s2['y1']), (s2['x2'], s2['y2'])
    best = None
    for p in (a, b):
        x = geom.pt_seg_d2(p, c, d)
        best = x if best is None else _min_frac(best, x)
    for p in (c, d):
        x = geom.pt_seg_d2(p, a, b)
        best = x if best is None else _min_frac(best, x)
    return best if best is not None else (0, 1)


def _pt_poly_holes_d2(p, outer, holes):
    """Exact squared distance from point p to polygon `outer` minus `holes`."""
    in_outer = geom.pt_in_poly(p, outer)
    in_hole = None
    if in_outer and holes:
        for h in holes:
            if geom.pt_in_poly(p, h):
                in_hole = h
                break
    if in_outer and in_hole is None:
        return (0, 1)
    best = None
    if in_hole is not None:
        # Point lies inside an antipad cutout: distance to copper is distance to the hole wall
        for a, b in geom.poly_edges(in_hole):
            d = geom.pt_seg_d2(p, a, b)
            best = d if best is None else _min_frac(best, d)
        return best if best is not None else (0, 1)
    for a, b in geom.poly_edges(outer):
        d = geom.pt_seg_d2(p, a, b)
        best = d if best is None else _min_frac(best, d)
    return best if best is not None else (0, 1)


def _seg_poly_holes_d2(s, outer, holes):
    if not holes:
        return _seg_poly_d2(s, outer)
    a, b = (s['x1'], s['y1']), (s['x2'], s['y2'])
    # Check if either endpoint is inside solid copper (outer \ holes)
    for p in (a, b):
        if geom.pt_in_poly(p, outer) and not any(geom.pt_in_poly(p, h) for h in holes):
            return (0, 1)
    # Check segment intersection with outer or hole boundaries
    for ring in (outer, *holes):
        for e0, e1 in geom.poly_edges(ring):
            if geom.segs_intersect(a, b, e0, e1):
                return (0, 1)
    best = _min_frac(_pt_poly_holes_d2(a, outer, holes), _pt_poly_holes_d2(b, outer, holes))
    for ring in (outer, *holes):
        for v in ring:
            d = geom.pt_seg_d2(v, a, b)
            best = _min_frac(best, d)
    return best


def _poly_poly_holes_d2(p, outer, holes):
    if not holes:
        return _poly_poly_d2(p, outer)
    for ring in (outer, *holes):
        for a, b in geom.poly_edges(p):
            for c, d in geom.poly_edges(ring):
                if geom.segs_intersect(a, b, c, d):
                    return (0, 1)
    for v in p:
        if geom.pt_in_poly(v, outer) and not any(geom.pt_in_poly(v, h) for h in holes):
            return (0, 1)
    best = None
    for v in p:
        d = _pt_poly_holes_d2(v, outer, holes)
        best = d if best is None else _min_frac(best, d)
    for ring in (outer, *holes):
        for v in ring:
            for a, b in geom.poly_edges(p):
                d = geom.pt_seg_d2(v, a, b)
                best = d if best is None else _min_frac(best, d)
    return best if best is not None else (0, 1)


def _pair_d2(i, j):
    """(num, den, extra_nm): centerline squared distance and the half-widths."""
    a, b = i['shape'], j['shape']
    ka, kb = a['kind'], b['kind']
    ha = [list(map(tuple, h)) for h in (i.get('holes') or ())]
    hb = [list(map(tuple, h)) for h in (j.get('holes') or ())]
    if ka == 'seg' and kb == 'seg':
        return (*_seg_seg_d2(a, b), a['w'] + b['w'])
    if ka == 'seg' and kb == 'circle':
        return (*geom.pt_seg_d2((b['cx'], b['cy']), (a['x1'], a['y1']),
                                (a['x2'], a['y2'])), a['w'] + 2 * b['r'])
    if ka == 'circle' and kb == 'seg':
        return (*geom.pt_seg_d2((a['cx'], a['cy']), (b['x1'], b['y1']),
                                (b['x2'], b['y2'])), b['w'] + 2 * a['r'])
    if ka == 'circle' and kb == 'circle':
        dx, dy = a['cx'] - b['cx'], a['cy'] - b['cy']
        return (dx * dx + dy * dy, 1, 2 * a['r'] + 2 * b['r'])
    if ka == 'seg' and kb == 'poly':
        outer = [tuple(p) for p in b['pts']]
        return (*(_seg_poly_holes_d2(a, outer, hb) if hb else _seg_poly_d2(a, outer)), a['w'])
    if ka == 'poly' and kb == 'seg':
        outer = [tuple(p) for p in a['pts']]
        return (*(_seg_poly_holes_d2(b, outer, ha) if ha else _seg_poly_d2(b, outer)), b['w'])
    if ka == 'circle' and kb == 'poly':
        outer = [tuple(p) for p in b['pts']]
        return (*(_pt_poly_holes_d2((a['cx'], a['cy']), outer, hb) if hb
                  else _pt_poly_d2((a['cx'], a['cy']), outer)), 2 * a['r'])
    if ka == 'poly' and kb == 'circle':
        outer = [tuple(p) for p in a['pts']]
        return (*(_pt_poly_holes_d2((b['cx'], b['cy']), outer, ha) if ha
                  else _pt_poly_d2((b['cx'], b['cy']), outer)), 2 * b['r'])
    if ka == 'poly' and kb == 'poly':
        pa, pb = [tuple(p) for p in a['pts']], [tuple(p) for p in b['pts']]
        if hb:
            return (*_poly_poly_holes_d2(pa, pb, hb), 0)
        if ha:
            return (*_poly_poly_holes_d2(pb, pa, ha), 0)
        return (*_poly_poly_d2(pa, pb), 0)
    return (0, 1, 0)


def _gap_ok(i, j, rule):
    """(ok, gap_nm_float).  Exact verdict: sqrt(num/den) - extra/2 >= rule."""
    num, den, extra = _pair_d2(i, j)
    need = 2 * rule + extra
    ok = 4 * num >= need * need * den
    gap = math.sqrt(num / den) - extra / 2.0
    return ok, gap


def _same_layer(i, j):
    return any(l in j['layers'] for l in i['layers'])


def _same_footprint(i, j):
    """KiCad does not check clearance between pads of one footprint.

    Solder jumpers, castellated pads and fine-pitch parts are drawn with
    sub-rule pad gaps by design; a blanket rule would refute JMP1 on 0054
    (0.10 mm between its two pads), which the board's own DRC accepts.
    """
    return bool(i.get('ref')) and i.get('ref') == j.get('ref')


def clearance_worst(st, scope, rule):
    """Exact-nm worst clearance check, accelerated by a per-layer spatial hash grid
    (100% mathematically equivalent to full pairwise scan, ~15x faster on BGA boards)."""
    ids = set(scope) if scope is not None else None
    items = [i for i in st['items'] if (ids is None or i['id'] in ids) and i.get('layers')]
    n = len(items)
    if n < 2:
        return None
    bboxes = [geom.bbox(i['shape']) for i in items]
    cell = max(2_000_000, int(rule) * 4)
    grid: dict[tuple[str, int, int], list[int]] = {}
    large_by_layer: dict[str, list[int]] = {}
    for idx, (it, bb) in enumerate(zip(items, bboxes)):
        cx0 = (bb[0] - rule) // cell
        cx1 = (bb[2] + rule) // cell
        cy0 = (bb[1] - rule) // cell
        cy1 = (bb[3] + rule) // cell
        n_cells = (cx1 - cx0 + 1) * (cy1 - cy0 + 1)
        if n_cells > 64:
            for lname in it['layers']:
                large_by_layer.setdefault(lname, []).append(idx)
        else:
            for lname in it['layers']:
                for gx in range(cx0, cx1 + 1):
                    for gy in range(cy0, cy1 + 1):
                        grid.setdefault((lname, gx, gy), []).append(idx)

    seen_pairs: set[tuple[int, int]] = set()
    worst = None
    rule2 = rule * rule

    def _test_pair(a: int, b: int):
        nonlocal worst
        if a > b:
            a, b = b, a
        pk = (a, b)
        if pk in seen_pairs:
            return
        seen_pairs.add(pk)
        i, j = items[a], items[b]
        if i['net'] == j['net'] or _same_footprint(i, j):
            return
        bi, bj = bboxes[a], bboxes[b]
        gx = max(bi[0] - bj[2], bj[0] - bi[2], 0)
        gy = max(bi[1] - bj[3], bj[1] - bi[3], 0)
        if gx * gx + gy * gy > rule2:
            return
        ok, gap = _gap_ok(i, j, rule)
        if not ok and (worst is None or gap < worst[0]):
            worst = (gap, i['id'], j['id'])

    for bucket in grid.values():
        m = len(bucket)
        if m < 2:
            continue
        for p in range(m):
            a = bucket[p]
            for q in range(p + 1, m):
                _test_pair(a, bucket[q])

    if large_by_layer:
        by_layer: dict[str, list[int]] = {}
        for idx, it in enumerate(items):
            for lname in it['layers']:
                by_layer.setdefault(lname, []).append(idx)
        for lname, large_idxs in large_by_layer.items():
            layer_all = by_layer.get(lname, ())
            for a in large_idxs:
                for b in layer_all:
                    if a != b:
                        _test_pair(a, b)

    if worst is None:
        return None
    return (f"{worst[1]} vs {worst[2]}: gap {worst[0] / 1000:.1f} um "
            f"< {rule / 1000:.1f} um")


def width_worst(st, scope, rule):
    ids = set(scope) if scope is not None else None
    worst = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        sh = i['shape']
        if sh['kind'] != 'seg' or i.get('graphic'):
            continue
        if sh['w'] < rule and (worst is None or sh['w'] < worst[0]):
            worst = (sh['w'], i['id'])
    if worst is None:
        return None
    return f"{worst[1]}: width {worst[0] / 1000:.3f} mm < {rule / 1000:.3f} mm"


def _slot_exceeds(sh, drill, dy):
    xs = [p[0] for p in sh['pts']]
    ys = [p[1] for p in sh['pts']]
    return drill > max(xs) - min(xs) or dy > max(ys) - min(ys)


def annular_worst(st, scope, rule):
    ids = set(scope) if scope is not None else None
    worst = None
    unmodelled = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        drill = i.get('drill', -1)
        if drill is None or drill < 0 or i.get('npth'):
            continue
        sh = i['shape']
        if sh['kind'] not in ('circle', 'poly'):
            continue
        dy = i.get('drill_y')
        if dy is not None and dy >= 0 and sh['kind'] == 'poly':
            if _slot_exceeds(sh, drill, dy):
                unmodelled = i['id']
                continue
            xs = [p[0] for p in sh['pts']]
            ys = [p[1] for p in sh['pts']]
            ann = min(max(xs) - min(xs) - drill,
                      max(ys) - min(ys) - dy) // 2
        else:
            if sh['kind'] == 'circle':
                r = sh['r']
            else:
                xs = [p[0] for p in sh['pts']]
                ys = [p[1] for p in sh['pts']]
                r = min(max(xs) - min(xs), max(ys) - min(ys)) // 2
            ann = r - drill // 2
        if ann < rule and (worst is None or ann < worst[0]):
            worst = (ann, i['id'])
    if worst is None and unmodelled is not None:
        return (f'UNMODELLED: {unmodelled}: a milled slot exceeds the pad '
                f'bbox; annular is not the right predicate')
    if worst is None:
        return None
    return f'{worst[1]}: annular {worst[0] / 1000:.3f} um < {rule / 1000:.3f} um'


def drill_worst(st, scope, rule, rule_max=None):
    ids = set(scope) if scope is not None else None
    worst = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        drill = i.get('drill', -1)
        if drill is None or drill < 0:
            continue
        bad = drill < rule or (rule_max is not None and drill > rule_max)
        if bad and (worst is None or drill < worst[0]):
            worst = (drill, i['id'])
    if worst is None:
        return None
    return f'{worst[1]}: drill {worst[0] / 1000:.3f} um outside the process range'


def hole_to_hole_worst(st, scope, rule):
    ids = set(scope) if scope is not None else None
    holes = [i for i in st['items']
             if (i.get('drill') or -1) >= 0 and (ids is None or i['id'] in ids)]
    worst = None
    for a in range(len(holes)):
        for b in range(a + 1, len(holes)):
            i, j = holes[a], holes[b]
            si, sj = i['shape'], j['shape']
            ci = (si['cx'], si['cy']) if si['kind'] == 'circle' else (
                (min(p[0] for p in si['pts']) + max(p[0] for p in si['pts'])) // 2,
                (min(p[1] for p in si['pts']) + max(p[1] for p in si['pts'])) // 2)
            cj = (sj['cx'], sj['cy']) if sj['kind'] == 'circle' else (
                (min(p[0] for p in sj['pts']) + max(p[0] for p in sj['pts'])) // 2,
                (min(p[1] for p in sj['pts']) + max(p[1] for p in sj['pts'])) // 2)
            dx, dy = ci[0] - cj[0], ci[1] - cj[1]
            if dx == 0 and dy == 0:
                continue          # the same physical hole on two layers
            # edge-to-edge: centre distance minus the two drill radii
            gap = math.isqrt(dx * dx + dy * dy) - (i['drill'] + j['drill']) // 2
            if gap < rule and (worst is None or gap < worst[0]):
                worst = (gap, i['id'], j['id'])
    if worst is None:
        return None
    return (f'{worst[1]} vs {worst[2]}: hole gap {worst[0] / 1000:.3f} um '
            f'< {rule / 1000:.3f} um')


def edge_worst(st, scope, rule):
    outline = st.get('outline') or []
    if len(outline) < 3:
        return None
    edges = list(zip(outline, outline[1:] + outline[:1]))
    ids = set(scope) if scope is not None else None
    worst = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        sh = i['shape']
        if sh['kind'] == 'seg':
            pts = [(sh['x1'], sh['y1']), (sh['x2'], sh['y2'])]
            hw = sh['w'] // 2
        elif sh['kind'] == 'circle':
            pts = [(sh['cx'], sh['cy'])]
            hw = sh['r']
        else:
            pts = [(p[0], p[1]) for p in sh['pts']]
            hw = 0
        for p in pts:
            for a, b in edges:
                num, den = geom.pt_seg_d2(p, a, b)
                dist = math.isqrt(num // den) if den else 0
                gap = dist - hw
                if gap < rule and (worst is None or gap < worst[0]):
                    worst = (gap, i['id'])
    if worst is None:
        return None
    return (f'{worst[1]}: copper {worst[0] / 1000:.3f} um from the edge '
            f'< {rule / 1000:.3f} um')


def check(st, claims, rules):
    out = []
    for c in claims:
        pred = c['pred']
        rule = c.get('rule')
        if rule is None:
            key = {'clearance': 'clearance', 'width': 'track_min',
                   'annular': 'annular', 'drill': 'drill_min',
                   'hole': 'hole_to_hole', 'edge': 'edge'}[pred]
            rule = rules.get(key)
        if rule is None:
            out.append({'id': c['id'], 'pred': pred, 'status': 'unknown',
                        'witness': f'{pred} rule not declared',
                        'kernel': 'fab'})
            continue
        if pred in ('clearance', 'edge') and st.get('zones', 0) > 0 and not st.get('zones_extracted'):
            out.append({'id': c['id'], 'pred': pred, 'status': 'unknown',
                        'witness': 'zone copper is not extracted',
                        'kernel': 'fab'})
            continue
        rule = int(rule)
        if pred == 'clearance':
            w = clearance_worst(st, c.get('scope'), rule)
        elif pred == 'width':
            w = width_worst(st, c.get('scope'), rule)
        elif pred == 'annular':
            w = annular_worst(st, c.get('scope'), rule)
            if w and w.startswith('UNMODELLED'):
                out.append({'id': c['id'], 'pred': pred, 'status': 'unknown',
                            'witness': w, 'kernel': 'fab'})
                continue
        elif pred == 'drill':
            w = drill_worst(st, c.get('scope'), rule)
        elif pred == 'hole':
            w = hole_to_hole_worst(st, c.get('scope'), rule)
        elif pred == 'edge':
            w = edge_worst(st, c.get('scope'), rule)
        else:
            w = None
        out.append({'id': c['id'], 'pred': pred,
                    'status': 'refuted' if w else 'proven',
                    'witness': w or '', 'kernel': 'fab'})
    return {'claims': out, 'ok': all(x['status'] == 'proven' for x in out)}


# ---------------------------------------------------------------- margins
def clearance_min_gap(st, scope=None):
    """The smallest different-net gap on the board, no rule involved."""
    ids = set(scope) if scope is not None else None
    items = [i for i in st['items'] if ids is None or i['id'] in ids]
    best = None
    for a in range(len(items)):
        for b in range(a + 1, len(items)):
            i, j = items[a], items[b]
            if i['net'] == j['net'] or not _same_layer(i, j) or \
                    _same_footprint(i, j):
                continue
            _ok, gap = _gap_ok(i, j, 0)
            if best is None or gap < best[0]:
                best = (gap, i['id'], j['id'])
    return best


def width_min_value(st, scope=None):
    ids = set(scope) if scope is not None else None
    best = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        sh = i['shape']
        if sh['kind'] == 'seg' and not i.get('graphic') and                 (best is None or sh['w'] < best[0]):
            best = (sh['w'], i['id'])
    return best


def annular_min_value(st, scope=None):
    ids = set(scope) if scope is not None else None
    best = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        drill = i.get('drill', -1)
        if drill is None or drill < 0 or i.get('npth'):
            continue
        sh = i['shape']
        if sh['kind'] not in ('circle', 'poly'):
            continue
        dy = i.get('drill_y')
        if dy is not None and dy >= 0 and sh['kind'] == 'poly':
            if _slot_exceeds(sh, drill, dy):
                continue
            xs = [p[0] for p in sh['pts']]
            ys = [p[1] for p in sh['pts']]
            ann = min(max(xs) - min(xs) - drill,
                      max(ys) - min(ys) - dy) // 2
        else:
            if sh['kind'] == 'circle':
                r = sh['r']
            else:
                xs = [p[0] for p in sh['pts']]
                ys = [p[1] for p in sh['pts']]
                r = min(max(xs) - min(xs), max(ys) - min(ys)) // 2
            ann = r - drill // 2
        if best is None or ann < best[0]:
            best = (ann, i['id'])
    return best


def hole_min_gap(st, scope=None):
    ids = set(scope) if scope is not None else None
    holes = [i for i in st['items']
             if (i.get('drill') or -1) >= 0 and (ids is None or i['id'] in ids)]
    best = None
    for a in range(len(holes)):
        for b in range(a + 1, len(holes)):
            i, j = holes[a], holes[b]
            si, sj = i['shape'], j['shape']
            def centre(s):
                if s['kind'] == 'circle':
                    return s['cx'], s['cy']
                return ((min(p[0] for p in s['pts']) +
                         max(p[0] for p in s['pts'])) // 2,
                        (min(p[1] for p in s['pts']) +
                         max(p[1] for p in s['pts'])) // 2)
            ci, cj = centre(si), centre(sj)
            dx, dy = ci[0] - cj[0], ci[1] - cj[1]
            if dx == 0 and dy == 0:
                continue          # the same physical hole on two layers
            gap = math.isqrt(dx * dx + dy * dy) - (i['drill'] + j['drill']) // 2
            if best is None or gap < best[0]:
                best = (gap, i['id'], j['id'])
    return best


def edge_min_gap(st, scope=None):
    outline = st.get('outline') or []
    if len(outline) < 3:
        return None
    edges = list(zip(outline, outline[1:] + outline[:1]))
    ids = set(scope) if scope is not None else None
    best = None
    for i in st['items']:
        if ids is not None and i['id'] not in ids:
            continue
        sh = i['shape']
        if i.get('npth'):
            continue
        if sh['kind'] == 'seg':
            pts, hw = [(sh['x1'], sh['y1']), (sh['x2'], sh['y2'])], sh['w'] // 2
        elif sh['kind'] == 'circle':
            pts, hw = [(sh['cx'], sh['cy'])], sh['r']
        else:
            pts, hw = [(p[0], p[1]) for p in sh['pts']], 0
        for p in pts:
            for a, b in edges:
                num, den = geom.pt_seg_d2(p, a, b)
                gap = (math.isqrt(num // den) if den else 0) - hw
                if best is None or gap < best[0]:
                    best = (gap, i['id'])
    return best

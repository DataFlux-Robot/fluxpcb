# -*- coding: utf-8 -*-
"""Multi-objective simulated-annealing placement engine.

Upgraded from the overlap-only prototype to a full placement optimizer
supporting:
  - Real netlist-weighted Half-Perimeter Wirelength (HPWL)
  - 90-degree component rotation with true rotated bounding boxes
  - Double-sided placement (F.Cu / B.Cu) with per-side courtyard collision checks
  - Decoupling-capacitor-to-IC loop distance (net-aware when nets are given)
  - Edge-connector alignment & strict board-outline containment
  - Thermal hotspot separation (optional per-ref power dissipation map)
  - Routing-congestion feedback zones (Placement–Routing Co-Design)

All new parameters are optional with backward-compatible defaults so existing
callers of ``cost()`` and ``refine()`` continue to work unchanged.
"""
from __future__ import annotations

import math
import random
from typing import Any, Optional


def _norm_entry(entry) -> tuple[float, float, float, str]:
    """Normalize ``(x, y, rot)`` or ``(x, y, rot, side)`` to a 4-tuple."""
    if len(entry) >= 4:
        return float(entry[0]), float(entry[1]), float(entry[2]), str(entry[3])
    return float(entry[0]), float(entry[1]), float(entry[2]), "F"


def _pack_entry(x: float, y: float, rot: float, side: str, orig_len: int):
    if orig_len >= 4:
        return (x, y, rot, side)
    return (x, y, rot)


def _boxes(place: dict, footprints: dict) -> dict[str, tuple[float, float, float, float]]:
    """Compute axis-aligned bounding boxes (mm) accounting for footprint size and rotation."""
    # Support both (w, h) tuples/dicts AND KiCad footprint file paths (via hierplace)
    simple = all(
        isinstance(v, (tuple, list)) and len(v) == 2 and all(isinstance(x, (int, float)) for x in v)
        for v in footprints.values()
    ) if footprints else False
    if simple:
        out = {}
        for ref, ent in place.items():
            if ref not in footprints:
                continue
            x, y, rot, _ = _norm_entry(ent)
            w, h = float(footprints[ref][0]), float(footprints[ref][1])
            rad = math.radians(rot % 360.0)
            ca, sa = abs(math.cos(rad)), abs(math.sin(rad))
            rw = w * ca + h * sa
            rh = w * sa + h * ca
            out[ref] = (x - rw / 2.0, y - rh / 2.0, x + rw / 2.0, y + rh / 2.0)
        return out

    from fluxpcb.kicadgen.hierplace import cluster_boxes
    place3 = {r: _norm_entry(v)[:3] for r, v in place.items()}
    return cluster_boxes(place3, footprints)


def _bbox_overlap(a, b) -> float:
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, ox) * max(0.0, oy)


def netlist_hpwl(
    place: dict,
    nets: dict[str, list[str]] | None,
    net_weights: dict[str, float] | None = None,
) -> float:
    """Compute true netlist-weighted Half-Perimeter Wirelength (mm)."""
    if not nets:
        return 0.0
    weights = net_weights or {}
    total = 0.0
    for net_name, refs in nets.items():
        pts = []
        for r in refs:
            if r in place:
                x, y, _, _ = _norm_entry(place[r])
                pts.append((x, y))
        if len(pts) < 2:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        hpwl = (max(xs) - min(xs)) + (max(ys) - min(ys))
        w = float(weights.get(net_name, 1.0))
        # High-fanout power/ground nets get lower HPWL weight so they don't collapse layout
        if len(pts) > 8 and net_name not in weights:
            w = 0.15
        total += w * hpwl
    return total


def breakdown(
    place: dict,
    footprints: dict,
    board_w: float,
    board_h: float,
    edge_refs: tuple = ("J4",),
    decap_refs: tuple = (),
    ic_prefixes: tuple = ("U", "MOD"),
    nets: dict[str, list[str]] | None = None,
    net_weights: dict[str, float] | None = None,
    power_w: dict[str, float] | None = None,
    congestion_zones: list[dict[str, float]] | None = None,
) -> dict[str, float]:
    """Detailed cost decomposition for observability and Pareto selection."""
    boxes = _boxes(place, footprints)
    refs = sorted(boxes)
    sides = {r: _norm_entry(place[r])[3] for r in refs if r in place}

    # 1. Per-side courtyard overlap penalty
    overlap = 0.0
    for i, a in enumerate(refs):
        sa = sides.get(a, "F")
        A = boxes[a]
        for b in refs[i + 1:]:
            if sides.get(b, "F") != sa:
                continue
            ov = _bbox_overlap(A, boxes[b])
            if ov > 0.0:
                overlap += ov * 50.0

    # 2. True netlist HPWL
    hpwl = netlist_hpwl(place, nets, net_weights) * 0.4

    # 3. Decoupling capacitor loop distance (to net-paired IC or nearest IC)
    ics = [r for r in refs if r.startswith(ic_prefixes)]
    ic_for_decap: dict[str, list[str]] = {}
    if nets and decap_refs:
        ic_set = set(ics)
        decap_set = set(decap_refs)
        for n_refs in nets.values():
            present_ics = [r for r in n_refs if r in ic_set]
            if not present_ics:
                continue
            for r in n_refs:
                if r in decap_set:
                    ic_for_decap.setdefault(r, []).extend(present_ics)

    decap_cost = 0.0
    for d in decap_refs:
        if d not in boxes:
            continue
        dx, dy, dx2, dy2 = boxes[d]
        cx, cy = (dx + dx2) / 2.0, (dy + dy2) / 2.0
        targets = [r for r in ic_for_decap.get(d, ics) if r in boxes] or ics
        if not targets:
            continue
        best = min(
            ((boxes[i][0] + boxes[i][2]) / 2.0 - cx) ** 2
            + ((boxes[i][1] + boxes[i][3]) / 2.0 - cy) ** 2
            for i in targets
        )
        decap_cost += math.sqrt(best) * 0.6

    # 4. Edge-connector distance to nearest board edge
    edge_cost = 0.0
    for r in edge_refs:
        if r in boxes:
            x0, y0, x1, y1 = boxes[r]
            edge_cost += min(abs(x0), abs(y0), abs(board_w - x1), abs(board_h - y1)) * 2.0

    # 5. Board-outline containment
    contain_cost = 0.0
    for r in refs:
        x0, y0, x1, y1 = boxes[r]
        out = (
            max(0.0, 0.5 - x0)
            + max(0.0, 0.5 - y0)
            + max(0.0, x1 - (board_w - 0.5))
            + max(0.0, y1 - (board_h - 0.5))
        )
        contain_cost += out * 100.0

    # 6. Thermal hotspot separation (repulsion proportional to Pi*Pj / dist)
    thermal_cost = 0.0
    if power_w:
        hot = [(r, float(w)) for r, w in power_w.items() if float(w) > 0.2 and r in boxes]
        for i in range(len(hot)):
            ra, wa = hot[i]
            xa = (boxes[ra][0] + boxes[ra][2]) / 2.0
            ya = (boxes[ra][1] + boxes[ra][3]) / 2.0
            for j in range(i + 1, len(hot)):
                rb, wb = hot[j]
                xb = (boxes[rb][0] + boxes[rb][2]) / 2.0
                yb = (boxes[rb][1] + boxes[rb][3]) / 2.0
                dist = max(1.0, math.hypot(xa - xb, ya - yb))
                thermal_cost += (wa * wb) * 4.0 / dist

    # 7. Routing congestion feedback penalty (Placement–Routing Co-Design)
    congestion_cost = 0.0
    if congestion_zones:
        for z in congestion_zones:
            zb = (float(z["x1"]), float(z["y1"]), float(z["x2"]), float(z["y2"]))
            zw = float(z.get("weight", 5.0))
            for r in refs:
                ov = _bbox_overlap(boxes[r], zb)
                if ov > 0.0:
                    congestion_cost += ov * zw

    total = overlap + hpwl + decap_cost + edge_cost + contain_cost + thermal_cost + congestion_cost
    return {
        "total": total,
        "overlap": overlap,
        "hpwl": hpwl,
        "decap": decap_cost,
        "edge": edge_cost,
        "contain": contain_cost,
        "thermal": thermal_cost,
        "congestion": congestion_cost,
    }


def cost(
    place: dict,
    footprints: dict,
    board_w: float,
    board_h: float,
    edge_refs: tuple = ("J4",),
    decap_refs: tuple = (),
    ic_prefixes: tuple = ("U", "MOD"),
    nets: dict[str, list[str]] | None = None,
    net_weights: dict[str, float] | None = None,
    power_w: dict[str, float] | None = None,
    congestion_zones: list[dict[str, float]] | None = None,
) -> float:
    """Lower is better. Composite HPWL + overlap + decap + edge + thermal + congestion."""
    return breakdown(
        place,
        footprints,
        board_w,
        board_h,
        edge_refs=edge_refs,
        decap_refs=decap_refs,
        ic_prefixes=ic_prefixes,
        nets=nets,
        net_weights=net_weights,
        power_w=power_w,
        congestion_zones=congestion_zones,
    )["total"]


def refine(
    place: dict,
    footprints: dict,
    board_w: float,
    board_h: float,
    movable: tuple | None = None,
    iterations: int = 1500,
    seed: int = 42,
    log=print,
    edge_refs: tuple = ("J4",),
    decap_refs: tuple = (),
    ic_prefixes: tuple = ("U", "MOD"),
    nets: dict[str, list[str]] | None = None,
    net_weights: dict[str, float] | None = None,
    power_w: dict[str, float] | None = None,
    congestion_zones: list[dict[str, float]] | None = None,
    allow_rotate: bool = True,
    allow_flip: bool = False,
    flip_prefixes: tuple = ("C", "R"),
) -> tuple[dict, float, float]:
    """Simulated-annealing placement refinement with translate, 90-deg rotate,
    swap, and optional F/B flip moves. Monotonic best tracking: never worsens."""
    rng = random.Random(seed)
    movable_list = list(
        movable
        if movable is not None
        else (r for r in place if not r.startswith(("J", "H", "MH")))
    )
    if not movable_list:
        c0 = cost(
            place, footprints, board_w, board_h,
            edge_refs=edge_refs, decap_refs=decap_refs, ic_prefixes=ic_prefixes,
            nets=nets, net_weights=net_weights, power_w=power_w,
            congestion_zones=congestion_zones,
        )
        return dict(place), c0, c0

    orig_lens = {r: len(v) for r, v in place.items()}
    eval_kw = dict(
        edge_refs=edge_refs,
        decap_refs=decap_refs,
        ic_prefixes=ic_prefixes,
        nets=nets,
        net_weights=net_weights,
        power_w=power_w,
        congestion_zones=congestion_zones,
    )

    c0 = cost(place, footprints, board_w, board_h, **eval_kw)
    curr = dict(place)
    cc = c0
    best = dict(place)
    cb = c0
    T0, T1 = max(1.5, c0 * 0.05), 0.02

    for it in range(max(1, iterations)):
        frac = it / max(1, iterations - 1)
        T = T0 * (T1 / T0) ** frac
        ref = rng.choice(movable_list)
        x, y, rot, side = _norm_entry(curr[ref])
        cand = dict(curr)
        u = rng.random()

        if allow_flip and u < 0.08 and ref.startswith(flip_prefixes) and orig_lens[ref] >= 4:
            new_side = "B" if side == "F" else "F"
            cand[ref] = _pack_entry(x, y, rot, new_side, orig_lens[ref])
        elif allow_rotate and u < 0.25:
            new_rot = (rot + rng.choice((90.0, 180.0, 270.0))) % 360.0
            cand[ref] = _pack_entry(x, y, new_rot, side, orig_lens[ref])
        elif len(movable_list) >= 2 and u < 0.35:
            ref2 = rng.choice(movable_list)
            if ref2 != ref:
                x2, y2, rot2, side2 = _norm_entry(curr[ref2])
                cand[ref] = _pack_entry(x2, y2, rot, side, orig_lens[ref])
                cand[ref2] = _pack_entry(x, y, rot2, side2, orig_lens[ref2])
        else:
            # Adaptive step shrinks smoothly as temperature cools
            max_step = max(0.4, min(board_w, board_h) * 0.12 * (1.0 - 0.7 * frac))
            step = rng.uniform(0.15, max_step)
            ang = rng.uniform(0.0, 2.0 * math.pi)
            nx = min(max(0.5, x + step * math.cos(ang)), max(0.5, board_w - 0.5))
            ny = min(max(0.5, y + step * math.sin(ang)), max(0.5, board_h - 0.5))
            cand[ref] = _pack_entry(nx, ny, rot, side, orig_lens[ref])

        cn = cost(cand, footprints, board_w, board_h, **eval_kw)
        if cn <= cc or rng.random() < math.exp(-(cn - cc) / max(T, 1e-6)):
            curr, cc = cand, cn
            if cn < cb:
                best, cb = dict(cand), cn

    if cb <= c0:
        return best, c0, cb
    return dict(place), c0, c0

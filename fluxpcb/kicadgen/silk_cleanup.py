# -*- coding: utf-8 -*-
"""Deterministic silkscreen reference-designator cleanup (de-overlap & edge clamp).

Eliminates ``silk_overlap``, ``silk_edge_clearance``, and ``silk_over_copper``
warnings by compacting oversized labels on dense boards and placing each
footprint's Reference text at the closest collision-free position inside the
board outline (avoiding exposed pads, other reference texts, and footprint
silkscreen graphics).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

MM = 1_000_000


def _rect_intersects(a: tuple[int, int, int, int],
                     b: tuple[int, int, int, int],
                     pad: int = 0) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def _rect_area_overlap(a: tuple[int, int, int, int],
                       b: tuple[int, int, int, int],
                       pad: int = 0) -> float:
    ox = min(a[2] + pad, b[2]) - max(a[0] - pad, b[0])
    oy = min(a[3] + pad, b[3]) - max(a[1] - pad, b[1])
    if ox <= 0 or oy <= 0:
        return 0.0
    return float(ox) * float(oy) / (MM * MM)


def _board_bbox(board) -> tuple[int, int, int, int] | None:
    import pcbnew

    xs, ys = [], []
    for d in board.GetDrawings():
        if d.GetLayer() != pcbnew.Edge_Cuts:
            continue
        bb = d.GetBoundingBox()
        xs.extend([bb.GetLeft(), bb.GetRight()])
        ys.extend([bb.GetTop(), bb.GetBottom()])
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def cleanup_silkscreen(board, margin_mm: float = 0.50,
                       pad_clear_mm: float = 0.28,
                       text_clear_mm: float = 0.25,
                       gfx_clear_mm: float = 0.22) -> dict[str, Any]:
    """Reposition visible F.SilkS/B.SilkS reference labels in-place on ``board``.

    Avoids exposed copper pads, other reference texts, AND all static footprint
    silkscreen graphics (lines/rects/arcs/circles) with strict clearance margins
    and a dense local 2D fallback search when ring offsets collide.
    Returns ``{"moved": int, "total": int, "residual_overlaps": int}``.
    """
    import pcbnew

    outline = _board_bbox(board)
    if outline is None:
        return {"moved": 0, "total": 0, "residual_overlaps": 0}
    bx0, by0, bx1, by1 = outline
    margin = int(round(margin_mm * MM))
    pad_clr = int(round(pad_clear_mm * MM))
    txt_clr = int(round(text_clear_mm * MM))
    gfx_clr = int(round(gfx_clear_mm * MM))

    # Collect exposed pad bounding boxes per silkscreen side (F.SilkS / B.SilkS)
    pad_boxes: dict[int, list[tuple[int, int, int, int]]] = {
        pcbnew.F_SilkS: [],
        pcbnew.B_SilkS: [],
    }
    # Collect static footprint silkscreen graphic bboxes (excluding ref/value text)
    gfx_boxes: dict[int, list[tuple[int, int, int, int]]] = {
        pcbnew.F_SilkS: [],
        pcbnew.B_SilkS: [],
    }
    fps = list(board.GetFootprints())
    for fp in fps:
        for p in fp.Pads():
            bb = p.GetBoundingBox()
            rect = (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())
            ls = p.GetLayerSet()
            if ls.Contains(pcbnew.F_Mask) or ls.Contains(pcbnew.F_Cu):
                pad_boxes[pcbnew.F_SilkS].append(rect)
            if ls.Contains(pcbnew.B_Mask) or ls.Contains(pcbnew.B_Cu):
                pad_boxes[pcbnew.B_SilkS].append(rect)
        for gi in fp.GraphicalItems():
            lay = gi.GetLayer()
            if lay in gfx_boxes:
                bb = gi.GetBoundingBox()
                if bb.GetWidth() > 0 or bb.GetHeight() > 0:
                    gfx_boxes[lay].append(
                        (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())
                    )

    # Sort footprints from largest (ICs/connectors) to smallest (0603 passives)
    def _fp_area(fp) -> int:
        bb = fp.GetBoundingBox(False, False)
        return bb.GetWidth() * bb.GetHeight()

    fps.sort(key=lambda f: (-_fp_area(f), f.GetReference()))

    placed_texts: dict[int, list[tuple[int, int, int, int]]] = {
        pcbnew.F_SilkS: [],
        pcbnew.B_SilkS: [],
    }
    moved = 0
    total = 0
    residual = 0

    def _eval_cand(x: int, y: int, ang: float, tw: int, th: int,
                   cx: int, cy: int, pads_l, gfx_l, txts_l):
        rw, rh = (tw, th) if ang == 0.0 else (th, tw)
        r = (x - rw // 2, y - rh // 2, x + rw // 2, y + rh // 2)

        edge_pen = 0.0
        if r[0] < bx0 + margin:
            edge_pen += (bx0 + margin - r[0]) / MM
        if r[2] > bx1 - margin:
            edge_pen += (r[2] - (bx1 - margin)) / MM
        if r[1] < by0 + margin:
            edge_pen += (by0 + margin - r[1]) / MM
        if r[3] > by1 - margin:
            edge_pen += (r[3] - (by1 - margin)) / MM

        pad_pen = 0.0
        for pb in pads_l:
            if _rect_intersects(r, pb, pad_clr):
                pad_pen += 1.0 + _rect_area_overlap(r, pb, pad_clr)

        txt_pen = 0.0
        for tb in txts_l:
            if _rect_intersects(r, tb, txt_clr):
                txt_pen += 1.0 + _rect_area_overlap(r, tb, txt_clr)

        gfx_pen = 0.0
        for gb in gfx_l:
            if _rect_intersects(r, gb, gfx_clr):
                gfx_pen += 1.0 + _rect_area_overlap(r, gb, gfx_clr)

        dist_mm = (((x - cx) / MM) ** 2 + ((y - cy) / MM) ** 2) ** 0.5
        cost = (
            edge_pen * 1200.0
            + pad_pen * 600.0
            + txt_pen * 500.0
            + gfx_pen * 480.0
            + dist_mm * 0.6
            + (0.15 if ang != 0.0 else 0.0)
        )
        has_any = (edge_pen > 0 or pad_pen > 0 or txt_pen > 0 or gfx_pen > 0)
        return cost, r, has_any, dist_mm

    for fp in fps:
        ref = fp.Reference()
        if not ref.IsVisible():
            continue
        lay = ref.GetLayer()
        if lay not in pad_boxes:
            continue
        total += 1

        # Respect KiCad / JLC minimum text height (>=1.0mm, 0.15mm stroke)
        fp_bb = fp.GetBoundingBox(False, False)
        h_mm = 1.0
        w_mm = 0.80
        ref.SetTextSize(pcbnew.VECTOR2I(int(w_mm * MM), int(h_mm * MM)))
        ref.SetTextThickness(int(0.15 * MM))
        ref.SetKeepUpright(True)

        orig_pos = ref.GetPosition()
        orig_ang = ref.GetTextAngleDegrees()
        ref.SetTextAngleDegrees(0.0)
        tbb = ref.GetBoundingBox()
        # Pad text bbox by stroke width so KiCad DRC stroke-outline checks pass
        tw = max(int(1.0 * MM), tbb.GetWidth() + int(0.18 * MM))
        th = max(int(1.0 * MM), tbb.GetHeight() + int(0.18 * MM))

        cx = (fp_bb.GetLeft() + fp_bb.GetRight()) // 2
        cy = (fp_bb.GetTop() + fp_bb.GetBottom()) // 2
        half_w = max(int(0.8 * MM), fp_bb.GetWidth() // 2)
        half_h = max(int(0.8 * MM), fp_bb.GetHeight() // 2)

        cands: list[tuple[int, int, float]] = [
            (orig_pos.x, orig_pos.y, 0.0),
            (cx, cy, 0.0),
        ]
        for ring in (0.40, 1.0, 1.75, 2.6, 3.6, 4.8):
            off = int(ring * MM)
            dx_h = half_w + tw // 2 + off
            dy_h = half_h + th // 2 + off
            dx_v = half_w + th // 2 + off
            dy_v = half_h + tw // 2 + off
            cands.extend([
                (cx, cy - dy_h, 0.0),
                (cx, cy + dy_h, 0.0),
                (cx - dx_h, cy, 0.0),
                (cx + dx_h, cy, 0.0),
                (cx - dx_h // 2, cy - dy_h, 0.0),
                (cx + dx_h // 2, cy - dy_h, 0.0),
                (cx - dx_h // 2, cy + dy_h, 0.0),
                (cx + dx_h // 2, cy + dy_h, 0.0),
                (cx - dx_v, cy, 90.0),
                (cx + dx_v, cy, 90.0),
                (cx, cy - dy_v, 90.0),
                (cx, cy + dy_v, 90.0),
            ])

        pads_l = pad_boxes[lay]
        gfx_l = gfx_boxes[lay]
        txts_l = placed_texts[lay]

        best_cost = float("inf")
        best_choice = (orig_pos.x, orig_pos.y, orig_ang)
        best_rect = (orig_pos.x - tw // 2, orig_pos.y - th // 2,
                     orig_pos.x + tw // 2, orig_pos.y + th // 2)
        best_has_overlap = True

        for x, y, ang in cands:
            cost, r, has_any, dist_mm = _eval_cand(
                x, y, ang, tw, th, cx, cy, pads_l, gfx_l, txts_l)
            if cost < best_cost:
                best_cost, best_choice, best_rect, best_has_overlap = cost, (x, y, ang), r, has_any
                if not has_any and dist_mm < 2.2:
                    break

        # Dense 2D local grid fallback if all ring candidates collided
        if best_has_overlap:
            step = int(0.65 * MM)
            for gx in range(-14, 15):
                px = cx + gx * step
                if px < bx0 + margin or px > bx1 - margin:
                    continue
                for gy in range(-14, 15):
                    py = cy + gy * step
                    if py < by0 + margin or py > by1 - margin:
                        continue
                    for ang in (0.0, 90.0):
                        cost, r, has_any, _ = _eval_cand(
                            px, py, ang, tw, th, cx, cy, pads_l, gfx_l, txts_l)
                        if cost < best_cost:
                            best_cost, best_choice, best_rect, best_has_overlap = (
                                cost, (px, py, ang), r, has_any)

        bx, by, bang = best_choice
        if bx != orig_pos.x or by != orig_pos.y or abs(bang - orig_ang) > 0.1:
            moved += 1
        ref.SetPosition(pcbnew.VECTOR2I(bx, by))
        ref.SetTextAngleDegrees(bang)
        if best_has_overlap:
            residual += 1
        placed_texts[lay].append(best_rect)

    return {"moved": moved, "total": total, "residual_overlaps": residual}


def cleanup_board_file(board_path: Path) -> dict[str, Any]:
    """Load, clean silkscreen, and save preserving project rules."""
    import pcbnew
    from fluxpcb import repair_drc

    b = pcbnew.LoadBoard(str(board_path))
    res = cleanup_silkscreen(b)
    repair_drc.save_preserving_project(b, str(board_path))
    return res

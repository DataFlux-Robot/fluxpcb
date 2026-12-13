# -*- coding: utf-8 -*-
"""Footprint library intake linter (fp_lint).

Prevents broken third-party or auto-generated .kicad_mod files from entering
boards (e.g. UltraLibrarian zero-length degenerate courtyard lines, missing
Pin-1 markers, zero-size pads, or unclosed courtyards).
"""
from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from fluxpcb.proof.kicad_text import _child, _head, parse


def lint_footprint_file(path: Path) -> dict[str, Any]:
    """Validate a single .kicad_mod file -> {'ok', 'path', 'errors', 'warnings', 'pads'}."""
    p = Path(path)
    errors: list[str] = []
    warnings: list[str] = []
    try:
        root = parse(p.read_text(encoding="utf-8", errors="replace"))
    except Exception as e:
        return {"ok": False, "path": str(p), "errors": [f"parse error: {e}"], "warnings": [], "pads": []}

    if not isinstance(root, list) or _head(root) not in ("footprint", "module"):
        return {"ok": False, "path": str(p), "errors": ["root is not (footprint ...) or (module ...)"], "warnings": [], "pads": []}

    crtyd_edges: list[tuple[tuple[int, int], tuple[int, int]]] = []
    has_crtyd_rect = False
    has_silk_or_fab = False
    pads: list[str] = []

    def _pt(node) -> tuple[int, int] | None:
        if node is None or len(node) < 3:
            return None
        try:
            return (int(round(float(node[1]) * 1000)), int(round(float(node[2]) * 1000)))
        except (ValueError, TypeError):
            return None

    for ch in root[2:]:
        if not isinstance(ch, list):
            continue
        h = _head(ch)
        lay_node = _child(ch, "layer")
        lay = str(lay_node[1]) if lay_node is not None and len(lay_node) > 1 else ""
        if lay in ("F.SilkS", "B.SilkS", "F.Fab", "B.Fab"):
            has_silk_or_fab = True

        if h == "fp_line" and lay in ("F.CrtYd", "B.CrtYd"):
            a = _pt(_child(ch, "start"))
            b = _pt(_child(ch, "end"))
            if a is None or b is None:
                errors.append("fp_line on CrtYd missing start/end")
            elif a == b:
                errors.append(f"degenerate zero-length CrtYd line at {a}")
            else:
                crtyd_edges.append((a, b))
        elif h in ("fp_rect", "fp_poly", "fp_circle") and lay in ("F.CrtYd", "B.CrtYd"):
            has_crtyd_rect = True
        elif h == "pad":
            pnum = str(ch[1]) if len(ch) > 1 else ""
            pads.append(pnum)
            sz = _child(ch, "size")
            if sz is not None and len(sz) >= 3:
                try:
                    w, hh = float(sz[1]), float(sz[2])
                    if w <= 0 or hh <= 0:
                        errors.append(f"pad {pnum} has non-positive size ({w}, {hh})")
                except (ValueError, TypeError):
                    errors.append(f"pad {pnum} has unparseable size")

    if not crtyd_edges and not has_crtyd_rect:
        warnings.append("no courtyard geometry (F.CrtYd/B.CrtYd)")
    elif crtyd_edges and not has_crtyd_rect:
        deg: dict[tuple[int, int], int] = defaultdict(int)
        for a, b in crtyd_edges:
            deg[a] += 1
            deg[b] += 1
        odd_pts = [pt for pt, d in deg.items() if d % 2 != 0]
        if odd_pts:
            errors.append(f"unclosed CrtYd polyline ({len(odd_pts)} open endpoints)")

    if not has_silk_or_fab:
        warnings.append("no silkscreen/fab outline or Pin-1 indicator")

    return {
        "ok": not errors,
        "path": str(p),
        "errors": errors,
        "warnings": warnings,
        "pads": sorted(set(pads)),
    }


def lint_directory(root_dir: Path) -> dict[str, Any]:
    """Lint every .kicad_mod file under root_dir."""
    results = [lint_footprint_file(f) for f in sorted(Path(root_dir).rglob("*.kicad_mod"))]
    bad = [r for r in results if not r["ok"]]
    return {
        "ok": not bad,
        "checked": len(results),
        "failed": len(bad),
        "failures": bad,
    }

"""KiCad 10 .kicad_pcb generator.

Strategy: reuse official KiCad footprint libraries verbatim (parse -> inject
nets/reference/position -> embed), so pad geometry is factory-grade. Board
skeleton (layers/stackup/nets/outline) generated per target stackup.
"""
from __future__ import annotations

import os
import re
import uuid as uuidlib
from pathlib import Path


def find_kicad_footprints() -> Path:
    """Resolve official KiCad .pretty footprint root across OS/versions."""
    from fluxpcb import env as _env
    found = _env.kicad_footprints_dir()
    if found and found.exists():
        return found
    return Path("/usr/share/kicad/footprints")


KICAD_FP_DIR = find_kicad_footprints()


def uid() -> str:
    return str(uuidlib.uuid4())


# ------------------------------------------------------------- sexpr parsing
def parse(s: str):
    """Parse first top-level sexpr. Returns nested lists; atoms as ('a', v),
    strings as ('s', v)."""
    i = s.find("(")
    items, n = _parse_items(s, i + 1)
    return items


def _parse_items(s, i):
    items = []
    n = len(s)
    while i < n:
        c = s[i]
        if c == '"':
            j = i + 1
            while s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            items.append(("s", s[i + 1:j]))
            i = j + 1
        elif c == "(":
            child, end = _parse_items(s, i + 1)
            items.append(("n", child))
            i = end
        elif c == ")":
            return items, i + 1
        elif c.isspace():
            i += 1
        else:
            j = i
            while j < n and not s[j].isspace() and s[j] not in '()"':
                j += 1
            items.append(("a", s[i:j]))
            i = j
    return items, i


def render(items, depth=0) -> str:
    pad = "\t" * depth
    parts = []
    for kind, v in items:
        if kind == "s":
            parts.append('"' + v.replace('\\', '\\\\').replace('"', '\\"') + '"')
        elif kind == "a":
            parts.append(v)
        else:
            parts.append(render(v, depth + 1))
    inline = "\n" not in "".join(parts) and sum(len(p) + 1 for p in parts) < 70
    if inline:
        return pad + "(" + " ".join(p.strip() for p in parts) + ")"
    inner = "\n".join(p if p.startswith("\t") else p for p in parts)
    return f"{pad}(\n{inner}\n{pad})"


def _regen_uuids(node):
    """Replace every (uuid ...) / (tstamp ...) in a parsed footprint tree.

    Prevents duplicate pad/shape UUIDs when two footprints share one .kicad_mod
    (e.g. U4/U5 BMP388 on h743-fc produced 10 duplicate pad UUIDs that caused
    proof.state.extract to reject the board).
    """
    for kind, v in node:
        if kind != "n" or not v:
            continue
        if v[0] in (("a", "uuid"), ("a", "tstamp")) and len(v) >= 2:
            v[1] = ("s", uid()) if v[0] == ("a", "uuid") else ("a", uid())
        else:
            _regen_uuids(v)


def _rot_xy(x: float, y: float, rot: int) -> tuple[float, float]:
    """KiCad CCW rotation in Y-down PCB coordinates (matches pad baking)."""
    if rot == 90:
        return y, -x
    if rot == 180:
        return -x, -y
    if rot == 270:
        return -y, x
    return x, y


def _rotate_graphic_points(node, rot: int):
    """Rotate start/end/center/mid/xy coordinate pairs in footprint graphics."""
    for kind, v in node:
        if kind != "n" or not v:
            continue
        head = v[0][1] if v[0][0] == "a" else None
        if head in ("start", "end", "center", "mid", "xy") and len(v) >= 3:
            try:
                x, y = _rot_xy(float(v[1][1]), float(v[2][1]), rot)
                v[1] = ("a", _f(x))
                v[2] = ("a", _f(y))
            except ValueError:
                pass
        else:
            _rotate_graphic_points(v, rot)


def _find(items, head):
    for k, v in items:
        if k == "n" and v and v[0][1] == head:
            return v
    return None


def _find_all(items, head):
    return [v for k, v in items if k == "n" and v and v[0][1] == head]


# ------------------------------------------------------------- footprints
class Fp:
    """A placed footprint from the official library with injected nets."""

    def __init__(self, lib: str, name: str, ref: str, value: str,
                 x: float, y: float, rot: float = 0.0,
                 pad_nets: dict[str, str] | None = None):
        self.path = KICAD_FP_DIR / f"{lib}.pretty" / f"{name}.kicad_mod"
        # parse returns the item list INSIDE the footprint parens:
        # [("a","footprint"), ("s",name), ...children]
        self.tree = parse(self.path.read_text(encoding="utf-8", errors="replace"))
        # keep "footprint" head atom; replace the bare name with lib:name
        self.tree[1] = ("s", f"{lib}:{name}")
        self.lib, self.name = lib, name
        self.ref, self.value = ref, value
        self.x, self.y, self.rot = x, y, rot
        self.pad_nets = pad_nets or {}

    def inject(self, netmap: dict[str, tuple[int, str]]):
        """netmap: net name -> (number, name). Insert position/uuid and pad nets.

        Footprint rotation is BAKED into pads (position, size swap, pad angle)
        and the footprint saved with rot=0 — this mirrors what KiCad's own
        saver does and avoids transform ambiguity in DRC.
        """
        tree = self.tree
        _regen_uuids(tree)
        layer_i = next(i for i, (k, v) in enumerate(tree) if k == "n" and v[0][1] == "layer")
        tree.insert(layer_i + 1, ("n", [("a", "uuid"), ("s", uid())]))
        tree.insert(layer_i + 2, ("n", [("a", "at"), ("a", _f(self.x)),
                                        ("a", _f(self.y)), ("a", "0")]))
        # Reference / Value (both KiCad 8+ property and legacy KiCad 6/7 fp_text)
        for prop in _find_all(tree, "property"):
            key = prop[1][1]
            if key == "Reference":
                prop[2] = ("s", self.ref)
            elif key == "Value":
                prop[2] = ("s", self.value)
        for fpt in _find_all(tree, "fp_text"):
            if len(fpt) >= 3:
                key = fpt[1][1]
                if key == "reference":
                    fpt[2] = ("s", self.ref)
                elif key == "value":
                    fpt[2] = ("s", self.value)
        # bake rotation into pads AND footprint graphics (courtyard/silk/fab)
        rot = int(self.rot) % 360
        if rot:
            for pad in _find_all(tree, "pad"):
                for node in pad:
                    if node[0] != "n":
                        continue
                    head = node[1][0][1] if node[1] and node[1][0][0] == "a" else None
                    if head == "at":
                        vals = [it for it in node[1][1:]]
                        x, y = _rot_xy(float(vals[0][1]), float(vals[1][1]), rot)
                        ang = float(vals[2][1]) if len(vals) > 2 else 0.0
                        new = [("a", "at"), ("a", _f(x)), ("a", _f(y))]
                        if len(vals) > 2:            # original pad had an angle
                            new.append(("a", _f((ang + rot) % 360)))
                        node[1][:] = new
                    elif head == "size":
                        vals = node[1][1:]
                        w, h = float(vals[0][1]), float(vals[1][1])
                        if rot in (90, 270):
                            w, h = h, w
                        node[1][:] = [("a", "size"), ("a", _f(w)), ("a", _f(h))]
                    elif head == "drill" and rot in (90, 270):
                        # Oval slot drills (drill oval dx dy) must rotate with pad size!
                        vals = node[1][1:]
                        if len(vals) >= 3 and vals[0][1] == "oval":
                            try:
                                dx, dy = float(vals[1][1]), float(vals[2][1])
                                node[1][1:4] = [
                                    ("a", "oval"), ("a", _f(dy)), ("a", _f(dx))
                                ]
                            except ValueError:
                                pass
            for gtype in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly"):
                for gnode in _find_all(tree, gtype):
                    _rotate_graphic_points(gnode, rot)
        # pad nets
        for pad in _find_all(tree, "pad"):
            num = pad[1][1]
            netname = self.pad_nets.get(num)
            if not netname or netname not in netmap:
                continue
            nn, nm = netmap[netname]
            pad[:] = [it for it in pad if not (it[0] == "n" and it[1] and it[1][0][1] == "net")]
            layers = next((i for i, it in enumerate(pad)
                           if it[0] == "n" and it[1] and it[1][0][1] == "layers"), len(pad) - 1)
            pad.insert(layers + 1, ("n", [("a", "net"), ("a", str(nn)), ("s", nm)]))
        return self


def _f(v) -> str:
    s = f"{float(v):.4f}".rstrip("0").rstrip(".")
    return s if s else "0"


# ------------------------------------------------------------- board
LAYERS_4 = ['(0 "F.Cu" signal "top_copper")', '(31 "B.Cu" signal "bottom_copper")',
            '(36 "B.Paste" user)', '(37 "F.Paste" user)',
            '(38 "B.SilkS" user "B.Silkscreen")', '(39 "F.SilkS" user "F.Silkscreen")',
            '(40 "B.Mask" user)', '(41 "F.Mask" user)',
            '(44 "Edge.Cuts" user)', '(45 "Margin" user)',
            '(48 "B.Fab" user)', '(49 "F.Fab" user)']

# 6-layer BGA stackup: Sig / GND / Sig / Sig / PWR / Sig (4 signal + 2 planes).
# Every signal layer sits adjacent to a solid reference plane (F.Cu->In1 GND,
# In2->In1 GND, In3->In4 3V3, B.Cu->In4 3V3), giving 0.21mm prepreg controlled
# impedance and 4 unobstructed signal layers for 0.8mm BGA escape.
LAYERS_6 = ['(0 "F.Cu" signal "top_copper")',
            '(1 "In1.Cu" power "ground_copper")',
            '(2 "In2.Cu" signal "inner_signal_2")',
            '(3 "In3.Cu" signal "inner_signal_3")',
            '(4 "In4.Cu" power "power_copper")',
            '(31 "B.Cu" signal "bottom_copper")',
            '(36 "B.Paste" user)', '(37 "F.Paste" user)',
            '(38 "B.SilkS" user "B.Silkscreen")', '(39 "F.SilkS" user "F.Silkscreen")',
            '(40 "B.Mask" user)', '(41 "F.Mask" user)',
            '(44 "Edge.Cuts" user)', '(45 "Margin" user)',
            '(48 "B.Fab" user)', '(49 "F.Fab" user)']


def _diel(n, kind, th):
    tag = "prepreg" if kind == "pp" else "core"
    return (f'(layer "dielectric {n}" (type {tag}) (thickness {th}) '
            '(material "FR4") (epsilon_r 4.4) (loss_tangent 0.02))')


def stackup_6l() -> str:
    cu = '(layer "{}" (type copper) (thickness 0.035))'
    mask = '(layer "{}" (type "{} Solder Mask") (color "Green") (thickness 0.01))'
    silk = '(layer "{}" (type "{} Silk Screen") (color "White"))'
    rows = [silk.format('F.SilkS', 'Top'), mask.format('F.Mask', 'Top'),
            cu.format('F.Cu'), _diel(1, 'pp', 0.21),
            '(layer "In1.Cu" (type copper) (thickness 0.035))',
            _diel(2, 'core', 0.30),
            '(layer "In2.Cu" (type copper) (thickness 0.035))',
            _diel(3, 'pp', 0.21),
            '(layer "In3.Cu" (type copper) (thickness 0.035))',
            _diel(4, 'core', 0.30),
            '(layer "In4.Cu" (type copper) (thickness 0.035))',
            _diel(5, 'pp', 0.21),
            cu.format('B.Cu'), mask.format('B.Mask', 'Bottom'),
            silk.format('B.SilkS', 'Bottom')]
    return "\t(stackup\n" + "".join("\t\t" + r + "\n" for r in rows) + "\t)\n"


def stackup_4l() -> str:
    cu = '(layer "{}" (type copper) (thickness 0.035))'
    prepreg = ('(layer "dielectric {n}" (type prepreg) (thickness 0.21) '
               '(material "FR4") (epsilon_r 4.4) (loss_tangent 0.02))')
    core = ('(layer "dielectric {n}" (type core) (thickness 1.06) '
            '(material "FR4") (epsilon_r 4.4) (loss_tangent 0.02))')
    mask = '(layer "{}" (type "{} Solder Mask") (color "Green") (thickness 0.01))'
    silk = '(layer "{}" (type "{} Silk Screen") (color "White"))'
    return ("\t(stackup\n"
            f"\t\t{silk.format('F.SilkS', 'Top')}\n"
            f"\t\t{mask.format('F.Mask', 'Top')}\n"
            f"\t\t{cu.format('F.Cu')}\n"
            f"\t\t{prepreg.format(n=1)}\n"
            '\t\t(layer "In1.Cu" (type copper) (thickness 0.035))\n'
            f"\t\t{core.format(n=2)}\n"
            '\t\t(layer "In2.Cu" (type copper) (thickness 0.035))\n'
            f"\t\t{prepreg.format(n=3)}\n"
            f"\t\t{cu.format('B.Cu')}\n"
            f"\t\t{mask.format('B.Mask', 'Bottom')}\n"
            f"\t\t{silk.format('B.SilkS', 'Bottom')}\n"
            "\t)\n")


class Board:
    def __init__(self, title: str, w_mm: float, h_mm: float, net_names: list[str],
                 n_layers: int = 4):
        self.title = title
        self.w, self.h = w_mm, h_mm
        self.n_layers = n_layers
        self.nets: dict[str, int] = {}
        self.net_lines = ['\t(net 0 "")']
        for i, n in enumerate(net_names, 1):
            self.nets[n] = i
            self.net_lines.append(f'\t(net {i} "{n}")')
        self.footprints: list[Fp] = []

    def place(self, fp: Fp) -> Fp:
        self.footprints.append(fp)
        return fp

    def _zone(self, net_name: str, layer: str) -> str:
        n = self.nets.get(net_name, 0)
        inset = 0.35
        x0, y0 = _f(inset), _f(inset)
        x1, y1 = _f(self.w - inset), _f(self.h - inset)
        fine = getattr(self, "n_layers", 4) >= 6
        clr = "0.15" if fine else "0.25"
        min_th = "0.15" if fine else "0.2"
        t_gap = "0.2" if fine else "0.5"
        t_br = "0.2" if fine else "0.5"
        return (f'\t(zone (net {n}) (net_name "{net_name}") '
                f'(layer "{layer}") (uuid "{uid()}") (hatch edge 0.508) '
                f'(connect_pads (clearance {clr})) (min_thickness {min_th}) '
                f'(filled_areas_thickness no) '
                f'(fill (thermal_gap {t_gap}) (thermal_bridge_width {t_br})) '
                f'(polygon (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) '
                f'(xy {x0} {y1}))))')

    def ground_zones(self, net_name: str = "GND") -> list[str]:
        """Full-board GND pour.

        On 6+ layer boards (Sig/GND/Sig/Sig/PWR/Sig), the solid GND reference
        plane lives on In1.Cu so F.Cu/In2/In3/B.Cu remain 4 clean signal layers.
        On 2/4-layer boards, GND pours cover F.Cu/B.Cu.
        """
        if getattr(self, "n_layers", 4) >= 6:
            layers = ["In1.Cu"]
        else:
            layers = ["F.Cu", "B.Cu"]
        return [self._zone(net_name, ly) for ly in layers]

    def power_planes(self) -> list[str]:
        """Inner power plane on 6-layer boards: In4.Cu = 3V3 (or 5V fallback)."""
        if getattr(self, "n_layers", 4) < 6:
            return []
        if "3V3" in self.nets:
            return [self._zone("3V3", "In4.Cu")]
        if "5V" in self.nets:
            return [self._zone("5V", "In4.Cu")]
        return []

    def stitch_vias(self, points: list[tuple[float, float, str]]) -> list[str]:
        """Plane-stitching vias (net, F..B through) at explicit anchors."""
        fine = getattr(self, "n_layers", 4) >= 6
        vsize, vdrill = ("0.45", "0.25") if fine else ("0.6", "0.3")
        out = []
        for x, y, net in points:
            n = self.nets.get(net, 0)
            out.append(
                f'\t(via (at {_f(x)} {_f(y)}) (size {vsize}) (drill {vdrill}) '
                f'(layers "F.Cu" "B.Cu") (net {n}) '
                f'(uuid "{uid()}"))')
        return out

    def to_text(self) -> str:
        netmap = {n: (i, n) for n, i in self.nets.items()}
        fps = []
        for fp in self.footprints:
            fp.inject(netmap)
            fps.append(render(fp.tree, 1))
        outline = (f'\t(gr_rect (start 0 0) (end {_f(self.w)} {_f(self.h)}) '
                   f'(stroke (width 0.05) (type solid)) (fill no) (layer "Edge.Cuts") '
                   f'(uuid "{uid()}"))')
        header = f'''(kicad_pcb
\t(version 20241229)
\t(generator "flux_neurotransmitter")
\t(generator_version "10.0")
\t(general (thickness 1.6) (legacy_teardrops no))
\t(paper "A4")
\t(title_block (title "{self.title}") (company "FluxPCB"))
\t(layers
{chr(10).join(chr(9)+chr(9)+l[1:1] for l in [])}
\t)
'''
        if getattr(self, "n_layers", 4) >= 6:
            layers_block = "\n".join("\t\t" + l for l in LAYERS_6)
            stack_txt = stackup_6l()
        else:
            layers_block = "\n".join("\t\t" + l for l in LAYERS_4)
            stack_txt = stackup_4l()
        text = (f"(kicad_pcb\n"
                f"\t(version 20241229)\n"
                f"\t(generator \"flux_neurotransmitter\")\n"
                f"\t(generator_version \"10.0\")\n"
                f"\t(general (thickness 1.6) (legacy_teardrops no))\n"
                f"\t(paper \"A4\")\n"
                f"\t(title_block (title \"{self.title}\") "
                f"(company \"FluxPCB\"))\n"
                f"\t(layers\n{layers_block}\n\t)\n"
                f"\t(setup\n{stack_txt}"
                f"\t\t(pad_to_mask_clearance 0.05)\n"
                f"\t\t(allow_soldermask_bridges_in_footprints no)\n"
                f"\t\t(tenting front back)\n"
                f"\t)\n"
                f"\t(net 0 \"\")\n" +
                "\n".join(self.net_lines[1:]) + "\n" +
                "\n".join(fps) + "\n" +
                "\n".join(self.ground_zones() + self.power_planes() +
                         getattr(self, "_extra_vias", [])) + "\n" +
                outline + "\n)\n")
        return text


def default_kicad_pro(board: Board, stem: str,
                      rules: dict[str, float] | None = None) -> dict:
    """Build a valid KiCad companion .kicad_pro dict matched to board layer count.

    6+ layer boards default to JLC standard 6L BGA rules (0.127mm clearance/track,
    0.40/0.20mm via, 0.10mm annular, 0.30mm edge). Electrical/fab severities stay
    strictly 'error' (never unconnected_items='ignore').
    """
    n_layers = int(getattr(board, "n_layers", 4))
    if n_layers >= 6:
        base = {
            "min_clearance": 0.127,
            "min_track_width": 0.127,
            "min_via_diameter": 0.4,
            "min_through_hole_diameter": 0.2,
            "min_via_annular_width": 0.1,
            "min_copper_edge_clearance": 0.3,
            "min_hole_clearance": 0.2,
            "min_hole_to_hole": 0.25,
        }
    else:
        base = {
            "min_clearance": 0.15,
            "min_track_width": 0.15,
            "min_via_diameter": 0.5,
            "min_through_hole_diameter": 0.3,
            "min_via_annular_width": 0.1,
            "min_copper_edge_clearance": 0.3,
            "min_hole_clearance": 0.2,
            "min_hole_to_hole": 0.25,
        }
    if rules:
        base.update(rules)
    return {
        "board": {
            "design_settings": {
                "meta": {"version": 2},
                "rule_severities": {
                    "annular_width": "error",
                    "clearance": "error",
                    "connection_width": "warning",
                    "copper_edge_clearance": "error",
                    "copper_sliver": "warning",
                    "courtyards_overlap": "warning",
                    "creepage": "error",
                    "drill_out_of_range": "error",
                    "hole_clearance": "error",
                    "hole_to_hole": "warning",
                    "holes_co_located": "warning",
                    "invalid_outline": "error",
                    "isolated_copper": "warning",
                    "item_on_disabled_layer": "error",
                    "items_not_allowed": "error",
                    "lib_footprint_issues": "ignore",
                    "lib_footprint_mismatch": "ignore",
                    "microvia_drill_out_of_range": "error",
                    "npth_inside_courtyard": "error",
                    "pth_inside_courtyard": "ignore",
                    "shorting_items": "error",
                    "silk_edge_clearance": "warning",
                    "silk_over_copper": "warning",
                    "silk_overlap": "warning",
                    "solder_mask_bridge": "warning",
                    "starved_thermal": "warning",
                    "through_hole_pad_without_hole": "error",
                    "track_dangling": "warning",
                    "track_width": "error",
                    "tracks_crossing": "error",
                    "unconnected_items": "error",
                    "via_dangling": "warning",
                    "via_diameter": "error",
                    "zones_intersect": "error",
                },
                "rules": {
                    "max_error": 0.005,
                    "min_clearance": base["min_clearance"],
                    "min_connection": 0.0,
                    "min_copper_edge_clearance": base["min_copper_edge_clearance"],
                    "min_groove_width": 0.0,
                    "min_hole_clearance": base["min_hole_clearance"],
                    "min_hole_to_hole": base["min_hole_to_hole"],
                    "min_microvia_diameter": 0.2,
                    "min_microvia_drill": 0.1,
                    "min_resolved_spokes": 2,
                    "min_silk_clearance": 0.0,
                    "min_text_height": 0.8,
                    "min_text_thickness": 0.08,
                    "min_through_hole_diameter": base["min_through_hole_diameter"],
                    "min_track_width": base["min_track_width"],
                    "min_via_annular_width": base["min_via_annular_width"],
                    "min_via_diameter": base["min_via_diameter"],
                    "solder_mask_to_copper_clearance": 0.0,
                    "use_height_for_length_calcs": True,
                },
            }
        },
        "meta": {"filename": f"{stem}.kicad_pro", "version": 3},
        "net_settings": {
            "classes": [
                {
                    "bus_width": 12,
                    "clearance": base["min_clearance"],
                    "diff_pair_gap": 0.2,
                    "diff_pair_via_gap": 0.25,
                    "diff_pair_width": 0.2,
                    "line_style": 0,
                    "microvia_diameter": 0.3,
                    "microvia_drill": 0.1,
                    "name": "Default",
                    "pcb_color": "rgba(0, 0, 0, 0.000)",
                    "priority": 2147483647,
                    "schematic_color": "rgba(0, 0, 0, 0.000)",
                    "track_width": base["min_track_width"],
                    "via_diameter": base["min_via_diameter"],
                    "via_drill": base["min_through_hole_diameter"],
                    "wire_width": 6,
                }
            ],
            "meta": {"version": 4},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": [],
        },
    }


def write(board: Board, path, rules: dict[str, float] | None = None) -> None:
    import json as _json
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(board.to_text(), encoding="utf-8", newline="\n")
    pro = default_kicad_pro(board, p.stem, rules=rules)
    p.with_suffix(".kicad_pro").write_text(
        _json.dumps(pro, indent=2) + "\n", encoding="utf-8", newline="\n")

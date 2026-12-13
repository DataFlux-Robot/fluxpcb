# -*- coding: utf-8 -*-
"""MCU database layer — ST openMS pin XML -> PX4 FMU netlist machinery.

Generalizes the proven STM32N6 flow (ST-official XML, three-way verified)
to any ST MCU in STM32_open_pin_data: H743 TFBGA240 joins N6 TFBGA264 as
the second px4-fmu MCU instance.

Sources: STMicroelectronics/STM32_open_pin_data (official pin databases).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

NS = "{http://dummy.com}"
ROOT = Path(__file__).resolve().parent.parent.parent
REF = ROOT / "reference"

# PX4 FMU peripheral want-list (AF signals both MCUs share)
PX4_WANT = [
    "SPI1_SCK", "SPI1_MISO", "SPI1_MOSI", "SPI1_NSS",
    "SPI2_SCK", "SPI2_MISO", "SPI2_MOSI", "SPI2_NSS",
    "I2C1_SCL", "I2C1_SDA", "I2C2_SCL", "I2C2_SDA",
    "USART2_TX", "USART2_RX", "USART3_TX", "USART3_RX",
    "UART5_TX", "UART5_RX",
    "FDCAN1_TX", "FDCAN1_RX",
    "TIM1_CH1", "TIM1_CH2", "TIM1_CH3", "TIM1_CH4",
    "TIM3_CH1", "TIM3_CH2",
    "RCC_OSC_IN", "RCC_OSC_OUT", "RCC_OSC32_IN", "RCC_OSC32_OUT",
]

# Pixhawk-class full want-list (h743-fc): PX4 base minus TIM3 (8 PWM come
# from TIM1 x4 + TIM4 x4 instead) + 8 UART (USART1/6, UART4/7/8 join 2/3/5),
# microSD (SDMMC1), 2nd CAN, 2 ADC — all spellings verified against
# STM32H743XIHx.xml
FC_WANT = [s for s in PX4_WANT if not s.startswith("TIM3")] + [
    "TIM4_CH1", "TIM4_CH2", "TIM4_CH3", "TIM4_CH4",
    "USART1_TX", "USART1_RX", "USART6_TX", "USART6_RX",
    "UART4_TX", "UART4_RX", "UART7_TX", "UART7_RX", "UART8_TX", "UART8_RX",
    "SDMMC1_CK", "SDMMC1_CMD", "SDMMC1_D0", "SDMMC1_D1", "SDMMC1_D2",
    "SDMMC1_D3",
    "FDCAN2_TX", "FDCAN2_RX",
    "ADC1_INP10", "ADC1_INP11",
]

# TIM signal -> PWM channel net for the full FC (TIM1 x4 + TIM4 x4 = 8 ch)
FC_PWM_MAP = {f"TIM1_CH{i}": f"PWM_CH{i}" for i in range(1, 5)}
FC_PWM_MAP.update({f"TIM4_CH{i}": f"PWM_CH{i + 4}" for i in range(1, 5)})

USB_SIGNALS = {"n6": ["USB1_OTG_HS_DP", "USB1_OTG_HS_DM"],
               "h743": ["USB_OTG_FS_DP", "USB_OTG_FS_DM"]}

SWD_SIGNALS = ["DEBUG_JTMS-SWDIO", "DEBUG_JTCK-SWCLK"]
NRST_NAMES = ("NRST",)
BOOT_NAMES = {"n6": ("PDR_ON",), "h743": ("BOOT0",)}


MCU_CONFIG = {
    "n6": {
        "xml": REF / "n6lib" / "STM32N657X0HxQ.xml",
        "lib_symbol": "flux:STM32N657X0",
        "value": "STM32N657X0H3Q",
        "ref_prefix": "U1",
        "usb": "USB1_OTG_HS",
        # internal SMPS: VLXSMPS switch node needs an external inductor
        "smps": True,
        "vcap": False,
    },
    "h743": {
        "xml": REF / "n6lib" / "STM32H743XIHx.xml",
        "lib_symbol": "flux:STM32H743XI",
        "value": "STM32H743XIHx",
        "ref_prefix": "U1",
        "usb": "USB_OTG_FS",
        # H7: internal 1.8V LDO needs only VCAP caps (no inductor)
        "smps": False,
        "vcap": True,
    },
}


def load_st_xml(xml_path: Path) -> dict[str, dict]:
    """ST openMS pin XML -> {ball_position: {name, type, signals[]}}."""
    root = ET.parse(xml_path).getroot()
    pins = {}
    for p in root.iter(NS + "Pin"):
        pos = p.get("Position")
        pins[pos] = {
            "name": p.get("Name"),
            "type": p.get("Type"),
            "signals": [s.get("Name") for s in p.findall(NS + "Signal")],
        }
    return pins


def _place(sig: str, used: set, owner: dict, pins: dict, depth: int,
           banned: frozenset) -> str | None:
    """Ball for sig, recursively evicting holders (depth-limited chain).

    PB6-class BGAs multiplex 5+ wanted signals onto one ball; plain greedy
    starves the last one (UART5_TX vs I2C1_SCL/SDMMC1_CK/FDCAN2_TX). The
    chain: evict I2C1_SCL from B5 -> its alt D5 is held by TIM4_CH3 ->
    TIM4_CH3 has other balls. `banned` stops an evictee from retaking the
    ball it was just evicted from."""
    for pos in sorted(pins):
        if pos in banned or sig not in pins[pos]["signals"]:
            continue
        if pos not in used:
            used.add(pos)
            owner[pos] = sig
            return pos
        if depth <= 0:
            continue
        holder = owner[pos]
        used.discard(pos)
        del owner[pos]
        if _place(holder, used, owner, pins, depth - 1, banned | {pos}) is not None:
            used.add(pos)
            owner[pos] = sig
            return pos
        used.add(pos)
        owner[pos] = holder
    return None


def allocate(want: list[str], pins: dict) -> dict[str, dict]:
    """Priority AF allocation: signals -> {ball, pin_name, type}.

    Fixed-home signals (USB/SWD/OSC — dedicated pins on ST MCUs) claim
    their balls first so a shared pin like PA11 (TIM1_CH4 vs USB_DM)
    never orphans the USB function. SDMMC/FDCAN/I2C next: they live on
    only 1-2 balls each and get stolen by fungible TIM signals if those
    run first. Leftovers get depth-2 eviction chains."""
    prio = []
    for s in want:
        if any(k in s for k in ("USB", "SWD", "SWCLK", "OSC", "NRST")):
            prio.append((0, s))
        elif "FDCAN" in s or "I2C" in s or "SDMMC" in s:
            prio.append((1, s))
        elif s.startswith(("SPI", "USART", "UART")):
            prio.append((2, s))
        else:
            prio.append((3, s))          # TIM/ADC/other — most fungible
    prio.sort(key=lambda t: t[0])

    used: set[str] = set()
    owner: dict[str, str] = {}          # ball -> signal
    placed: set[str] = set()
    for _, sig in prio:
        if sig not in placed and _place(sig, used, owner, pins, depth=0,
                                        banned=frozenset()) is not None:
            placed.add(sig)
    # second pass with eviction chains for the starved signals
    for _, sig in prio:
        if sig not in placed and _place(sig, used, owner, pins, depth=2,
                                        banned=frozenset()) is not None:
            placed.add(sig)
    return {sig: {"ball": pos, "pin": pins[pos]["name"],
                  "type": pins[pos]["type"]}
            for pos, sig in owner.items()}


def allocate_spatial(want: list[str], pins: dict,
                     ball_xy: dict[str, tuple[float, float]],
                     dest_xy: dict[str, tuple[float, float]],
                     sig_to_net=None,
                     ring_weight: float = 3.5) -> dict[str, dict]:
    """Destination-aware min-cost max-flow AF pin allocator.

    Replaces alphabetical ball selection (`sorted(pins)` jammed 40+ signals
    into the top-right A..E quadrant on H743) with exact bipartite min-cost
    max-flow over ST XML alternate-function legality:
      cost(signal, ball) = dist(ball, peripheral_centroid) + ring_weight * ring(ball)
    Reserves power/NRST/BOOT0 balls automatically; falls back to `allocate`
    if any signal cannot be matched.
    """
    import math
    from collections import deque

    reserved = set(power_balls(pins).keys())
    for pos, info in pins.items():
        if info["name"] in ("NRST", "BOOT0", "PDR_ON"):
            reserved.add(pos)

    xs = sorted({round(x, 3) for x, _ in ball_xy.values()})
    ys = sorted({round(y, 3) for _, y in ball_xy.values()})
    if not xs or not ys:
        return allocate(want, pins)
    x_idx = {v: i for i, v in enumerate(xs)}
    y_idx = {v: i for i, v in enumerate(ys)}
    nx, ny = len(xs), len(ys)
    cx = (xs[0] + xs[-1]) / 2.0
    cy = (ys[0] + ys[-1]) / 2.0

    def ring_of(pos: str) -> int:
        x, y = ball_xy[pos]
        i = x_idx[round(x, 3)]
        j = y_idx[round(y, 3)]
        return min(i, j, nx - 1 - i, ny - 1 - j)

    # Build unit-capacity SPFA min-cost max-flow graph
    g: list[list[int]] = []
    to: list[int] = []
    cap: list[int] = []
    cost: list[int] = []

    def add_node() -> int:
        g.append([])
        return len(g) - 1

    def add_edge(a: int, b: int, c: int, w: int) -> int:
        g[a].append(len(to))
        to.append(b); cap.append(c); cost.append(w)
        g[b].append(len(to))
        to.append(a); cap.append(0); cost.append(-w)
        return len(to) - 2

    src, snk = add_node(), add_node()
    cands = {s: [pos for pos, info in pins.items()
                 if s in info["signals"] and pos in ball_xy and pos not in reserved]
             for s in want}
    s_nodes = {s: add_node() for s in want}
    all_balls = sorted({pos for lst in cands.values() for pos in lst})
    b_nodes = {pos: add_node() for pos in all_balls}
    for s in want:
        add_edge(src, s_nodes[s], 1, 0)
    for pos in all_balls:
        add_edge(b_nodes[pos], snk, 1, 0)

    edge_map = {}
    for s in want:
        net = sig_to_net(s) if sig_to_net else s
        dx, dy = dest_xy.get(net, (cx, cy))
        for pos in cands[s]:
            bx, by = ball_xy[pos]
            d = math.hypot(bx - dx, by - dy)
            r = ring_of(pos)
            w = int(round(d * 10.0 + r * ring_weight * 10.0))
            edge_map[(s, pos)] = add_edge(s_nodes[s], b_nodes[pos], 1, w)

    n = len(g)
    flow = 0
    while True:
        dist = [math.inf] * n
        inq = [False] * n
        prev = [-1] * n
        dist[src] = 0
        dq = deque([src])
        while dq:
            a = dq.popleft()
            inq[a] = False
            for e in g[a]:
                b = to[e]
                if cap[e] > 0 and dist[a] + cost[e] < dist[b]:
                    dist[b] = dist[a] + cost[e]
                    prev[b] = e
                    if not inq[b]:
                        inq[b] = True
                        dq.append(b)
        if prev[snk] < 0:
            break
        b = snk
        while b != src:
            e = prev[b]
            cap[e] -= 1
            cap[e ^ 1] += 1
            b = to[e ^ 1]
        flow += 1

    if flow < len(want):
        return allocate(want, pins)

    out = {}
    for (s, pos), ei in edge_map.items():
        if cap[ei] == 0:
            out[s] = {"ball": pos, "pin": pins[pos]["name"], "type": pins[pos]["type"]}
    return out


def power_balls(pins: dict, vdda_net: str = "3V3",
                include_pdr_on: bool = True) -> dict[str, str]:
    """ball -> rail net from name prefixes. VDD*/VBAT->3V3, VDDA/VREF+->vdda_net
    (VREF-/VSSA->GND), VSS*->GND, VCAP->VCAP, PDR_ON->3V3 (POR/PDR enabled)."""
    out = {}
    for pos, info in pins.items():
        n = info["name"].upper()
        if n.startswith("VSS"):
            out[pos] = "GND"
        elif n.startswith("VCAP"):
            out[pos] = "VCAP"
        elif n == "VREF-" or n == "VSSA":
            out[pos] = "GND"
        elif n in ("VDDA", "VREF+"):
            out[pos] = vdda_net
        elif n == "PDR_ON":
            if include_pdr_on:
                out[pos] = "3V3"
        elif n.startswith(("VDD", "VBAT", "VREF")):
            out[pos] = "3V3"
    return out


def grid(pins: dict) -> tuple[list[str], int, int]:
    """(row_letters, min_col, max_col) derived from the data — no guessing."""
    rows = sorted({p[0] for p in pins})
    cols = [int(p[1:]) for p in pins]
    return rows, min(cols), max(cols)


def all_balls(pins: dict) -> list[str]:
    """Every populated ball position in grid order."""
    rows, c0, c1 = grid(pins)
    order = {r: i for i, r in enumerate(rows)}
    return sorted(pins, key=lambda p: (order[p[0]], int(p[1:])))


def ball_positions(variant: str, pins: dict,
                   cx: float = 0.0, cy: float = 0.0,
                   pitch: float = 0.8) -> dict[str, tuple[float, float]]:
    """Board-space (x, y) mm of every populated BGA ball (matches gen_footprint)."""
    rows, c0, c1 = grid(pins)
    nrows, ncols = len(rows), c1 - c0 + 1
    a1x = cx - ((ncols - 1) / 2.0) * pitch
    a1y = cy - ((nrows - 1) / 2.0) * pitch
    row_i = {r: i for i, r in enumerate(rows)}
    out: dict[str, tuple[float, float]] = {}
    for pos in pins:
        r = row_i[pos[0]]
        c = int(pos[1:]) - c0
        out[pos] = (a1x + c * pitch, a1y + r * pitch)
    return out


def _signal_to_net(sig: str, gpio: str = "",
                   pwm_map: dict[str, str] | None = None) -> str:
    if sig.startswith(("SPI1_", "SPI2_")):
        return sig
    if sig.startswith(("I2C", "FDCAN", "USART", "UART", "SDMMC", "ADC1_INP")):
        return sig
    if sig.startswith("TIM"):
        if pwm_map and sig in pwm_map:
            return pwm_map[sig]
        return "PWM_" + sig.replace("TIM", "").replace("_CH", "")
    if "DP" in sig or "DM" in sig:
        return "USB_DP" if sig.endswith("DP") else "USB_DM"
    if sig.endswith("SWDIO"):
        return "SWDIO"
    if sig.endswith("SWCLK"):
        return "SWCLK"
    if sig.endswith("OSC_IN"):
        return "OSC_IN"
    if sig.endswith("OSC_OUT"):
        return "OSC_OUT"
    if sig.endswith("OSC32_IN"):
        return "OSC32_IN"
    if sig.endswith("OSC32_OUT"):
        return "OSC32_OUT"
    return gpio or sig


def build_ball_nets(variant: str, pins: dict,
                    want: list[str] | None = None,
                    pwm_map: dict[str, str] | None = None,
                    ball_xy: dict[str, tuple[float, float]] | None = None,
                    dest_xy: dict[str, tuple[float, float]] | None = None,
                    ring_weight: float = 2.0,
                    vdda_net: str = "3V3",
                    extra_gpios: list[str] | None = None) -> dict[str, str]:
    """ball -> net for every used ball (peripherals + USB + SWD + NRST/BOOT +
    power domains + optional extra_gpios for sensor DRDY/INT lines). This is
    the single source for board pad nets and the schematic pin map.

    want: peripheral want-list (default PX4_WANT). pwm_map: TIM signal ->
    PWM net (default keeps the legacy PWM_<tim><ch> naming; FC_PWM_MAP gives
    the Pixhawk-class PWM_CH1-8 channels). When both ball_xy and dest_xy are
    given, uses destination-aware MCMF allocate_spatial() instead of
    alphabetical greedy allocation to eliminate BGA escape jams."""
    import math as _math

    cfg = MCU_CONFIG[variant]
    want = list(want) if want is not None else list(PX4_WANT)
    want = want + USB_SIGNALS[variant] + SWD_SIGNALS
    if ball_xy and dest_xy:
        alloc = allocate_spatial(
            want, pins, ball_xy=ball_xy, dest_xy=dest_xy,
            sig_to_net=lambda s: _signal_to_net(s, "", pwm_map),
            ring_weight=ring_weight,
        )
    else:
        alloc = allocate(want, pins)
    nets: dict[str, str] = {}
    # peripherals -> functional nets
    for sig, a in alloc.items():
        nets[a["ball"]] = _signal_to_net(sig, a["pin"], pwm_map)
    # power domains first (include PDR_ON -> 3V3 unless variant uses PDR_ON as BOOT)
    pdr_is_boot = "PDR_ON" in BOOT_NAMES.get(variant, ())
    nets.update(power_balls(pins, vdda_net=vdda_net, include_pdr_on=not pdr_is_boot))
    # dedicated non-AF pins (NRST, BOOT0)
    for pos, info in pins.items():
        n = info["name"]
        if n in NRST_NAMES:
            nets[pos] = "NRST"
        elif n in BOOT_NAMES[variant]:
            nets[pos] = "BOOT0"
    # Allocate free outer-ring GPIO balls for extra board-level signals (e.g. sensor DRDY/INT)
    if extra_gpios:
        free_io = [
            pos for pos, info in sorted(pins.items())
            if pos not in nets and info.get("type") == "I/O"
            and re.match(r"^P[A-K]\d+$", str(info.get("name") or ""))
        ]
        if ball_xy:
            xs = sorted({round(x, 3) for x, _ in ball_xy.values()})
            ys = sorted({round(y, 3) for _, y in ball_xy.values()})
            x_idx = {v: i for i, v in enumerate(xs)}
            y_idx = {v: i for i, v in enumerate(ys)}
            nx, ny = len(xs), len(ys)
            cx = (xs[0] + xs[-1]) / 2.0
            cy = (ys[0] + ys[-1]) / 2.0

            def _ring(p: str) -> int:
                bx, by = ball_xy[p]
                i = x_idx[round(bx, 3)]
                j = y_idx[round(by, 3)]
                return min(i, j, nx - 1 - i, ny - 1 - j)
        else:
            cx = cy = 0.0

            def _ring(p: str) -> int:
                return 0

        for gnet in extra_gpios:
            if not free_io:
                break
            if ball_xy and dest_xy and gnet in dest_xy:
                dx, dy = dest_xy[gnet]
                best = min(
                    free_io,
                    key=lambda p: (_ring(p) * 3.0 + _math.hypot(ball_xy[p][0] - dx, ball_xy[p][1] - dy), p),
                )
            else:
                best = free_io[0]
            nets[best] = gnet
            free_io.remove(best)
    return nets


def gen_footprint(variant: str, out_path: Path) -> Path:
    """BGA footprint from the XML-derived grid (rows/cols/pitch 0.8mm)."""
    cfg = MCU_CONFIG[variant]
    pins = load_st_xml(cfg["xml"])
    rows, c0, c1 = grid(pins)
    nrows, ncols = len(rows), c1 - c0 + 1
    pitch = 0.8
    # AMD UG1099 for 0.8mm pitch: ~0.3mm NSMD balls. 0.4mm balls leave no
    # legal dog-bone via at the 4-ball center (566um center distance minus
    # 0.2 pad + 0.25 via annulus = 116um < 150um clearance) — the escape
    # fanout physically requires industry-sized pads
    ball = 0.3
    a1 = (-((ncols - 1) / 2) * pitch, -((nrows - 1) / 2) * pitch)
    row_i = {r: i for i, r in enumerate(rows)}
    pads = []
    for pos in sorted(pins, key=lambda p: (row_i[p[0]], int(p[1:]))):
        r, c = row_i[pos[0]], int(pos[1:]) - c0
        x = a1[0] + c * pitch
        y = a1[1] + r * pitch
        pads.append(
            f'    (pad "{pos}" smd circle (at {x:.2f} {y:.2f}) '
            f'(size {ball} {ball}) (layers "F.Cu" "F.Paste" "F.Mask"))')
    cr = ncols * pitch / 2 + 0.7
    body = cfg["value"].replace("x", "x")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        f'(footprint "flux:{variant.upper()}_BGA"\n'
        f'  (version 20250114)\n  (generator fluxpcb)\n  (layer "F.Cu")\n'
        f'  (descr "{cfg["value"]} from ST official pin XML")\n  (attr smd)\n'
        f'  (property "Reference" "U**" (at 0 -{cr + 1.2:.1f} 0) (layer "F.SilkS")\n'
        f'    (effects (font (size 1 1) (thickness 0.15))))\n'
        f'  (property "Value" "{cfg["value"]}" (at 0 {cr + 1.2:.1f} 0) (layer "F.Fab")\n'
        f'    (effects (font (size 1 1) (thickness 0.15))))\n'
        f'  (fp_line (start {-cr} {-cr}) (end {cr} {-cr}) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
        f'  (fp_line (start {cr} {-cr}) (end {cr} {cr}) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
        f'  (fp_line (start {cr} {cr}) (end {-cr} {cr}) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
        f'  (fp_line (start {-cr} {cr}) (end {-cr} {-cr}) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))\n'
        + "\n".join(pads) + "\n)\n", encoding="utf-8")
    return out_path

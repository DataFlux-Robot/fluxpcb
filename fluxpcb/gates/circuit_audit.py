# -*- coding: utf-8 -*-
"""Circuit-level completeness ERC, BOM-PCB single-source parity, and real
decoupling capacitor extraction.

Closes three systemic front-end EE blind spots exposed by end-to-end hardware
dogfooding:
  1. Closed-world ERC/Lean proves schematic==PCB consistency, NOT that the
     circuit actually powers up or oscillates. ``circuit_completeness`` audits
     real functional hardware invariants (USB-C CC 5.1k pull-downs, passive
     crystal dual-net + load caps, I2C pull-ups, regulator/MCU power decoupling,
     BOOT0/NRST determinism, CAN 120R termination) on ANY KiCad board.
  2. ``bom_pcb_consistency`` enforces 1:1 Single-Source-of-Truth parity between
     ``bom.json`` and placed footprints in the canonical ``.kicad_pcb``
     (catching pitch/package mismatches such as 2.54mm BOM vs 1.27mm PCB).
  3. ``extract_real_rail_decaps`` extracts the ACTUAL decoupling capacitor bank
     connected between each power rail and GND from the live board/BOM so PDN
     and SPICE simulations never rely on hardcoded imaginary capacitors.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from fluxpcb import board_files
from fluxpcb.gates import gate
from fluxpcb.models import GateResult, GateStatus


_GND_NAMES = frozenset({"GND", "VSS", "AGND", "DGND", "PGND", "GND_ISO"})
_RAIL_RE = re.compile(
    r"^(?:\+?(?:3V3(?:_\w+)?|3\.3V|5V(?:_\w+)?|5\.0V|1V8|1\.8V|1V2|2V5|12V|24V|VBUS\w*|VIN|VBAT|VDD\w*|VCC\w*|VCAP))$",
    re.I,
)
_MECH_REF_RE = re.compile(r"^(?:H|MH|FID|TP|LOGO)\d*$", re.I)


def _is_gnd(net: str) -> bool:
    u = (net or "").strip().upper()
    return u in _GND_NAMES or u.endswith("_GND") or u.startswith("GND")


def _is_power_rail(net: str) -> bool:
    u = (net or "").strip().upper()
    if not u or _is_gnd(u):
        return False
    return bool(_RAIL_RE.match(u))


def _parse_cap_uf(val: str) -> float | None:
    """Parse capacitor value text (e.g. '100nF', '10uF 16V', '18pF', '2.2u') -> uF."""
    s = (val or "").strip().lower().replace("µ", "u").replace("μ", "u")
    tok = re.split(r"[\s/,;]+", s)[0] if s else ""
    m = re.match(r"^(\d+(?:\.\d+)?)(pf|nf|uf|mf|f|p|n|u)$", tok)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2)
    scale = {
        "pf": 1e-6, "p": 1e-6,
        "nf": 1e-3, "n": 1e-3,
        "uf": 1.0,  "u": 1.0,
        "mf": 1e3,
        "f":  1e6,
    }[unit]
    return num * scale


def _parse_res_ohm(val: str) -> float | None:
    """Parse resistor value text (e.g. '5.1k', '4.7k 1%', '120', '120R', '10kΩ') -> Ohm."""
    s = (val or "").strip().lower().replace("ω", "").replace("ohm", "")
    tok = re.split(r"[\s/,;]+", s)[0] if s else ""
    m = re.match(r"^(\d+(?:\.\d+)?)(k|m|r)?$", tok)
    if not m:
        return None
    num = float(m.group(1))
    suf = m.group(2) or ""
    mult = {"": 1.0, "r": 1.0, "k": 1e3, "m": 1e6}[suf]
    return num * mult


def _esl_esr_for_pkg(fp_name: str, c_uf: float) -> tuple[float, float]:
    """Package-realistic (esl_nh, esr_ohm) for MLCC decoupling capacitors."""
    low = (fp_name or "").lower()
    if "0402" in low:
        esl = 0.5
    elif "0603" in low:
        esl = 0.7
    elif "0805" in low:
        esl = 0.9
    elif "1206" in low:
        esl = 1.2
    else:
        esl = 0.8
    if c_uf >= 10.0:
        esr = 0.03
    elif c_uf >= 1.0:
        esr = 0.05
    else:
        esr = 0.08
    return esl, esr


def _norm_fp_item(fp_str: str) -> str:
    """Normalize 'Lib:ItemName' -> 'ItemName' (lowercase) for footprint comparison."""
    s = (fp_str or "").strip()
    if ":" in s:
        s = s.split(":", 1)[1]
    return s.strip().lower()


def _extract_pcb_components(pcb_path: Path) -> tuple[dict[str, dict[str, Any]], dict[str, list[tuple[str, str]]]]:
    """Extract {ref: {value, fp_full, fp_item, pins: {pad: net}}} and {net: [(ref, pad)]}
    directly from the canonical .kicad_pcb file (pure text s-expr, no pcbnew needed)."""
    from fluxpcb.proof.kicad_text import _child, _head, parse

    root = parse(pcb_path.read_text(encoding="utf-8", errors="replace"))
    comps: dict[str, dict[str, Any]] = {}
    net_pins: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for node in root:
        if not (isinstance(node, list) and _head(node) == "footprint"):
            continue
        fp_full = str(node[1]) if len(node) > 1 and isinstance(node[1], str) else ""
        ref = ""
        val = ""
        pins: dict[str, str] = {}
        pad_count = 0
        for ch in node[2:]:
            if not isinstance(ch, list):
                continue
            h = _head(ch)
            if h == "property" and len(ch) >= 3:
                if ch[1] == "Reference":
                    ref = str(ch[2])
                elif ch[1] == "Value":
                    val = str(ch[2])
            elif h == "fp_text" and len(ch) >= 3:
                if ch[1] == "reference" and not ref:
                    ref = str(ch[2])
                elif ch[1] == "value" and not val:
                    val = str(ch[2])
            elif h == "pad" and len(ch) >= 2:
                pad_count += 1
                pnum = str(ch[1])
                net_node = _child(ch, "net")
                net_name = ""
                if net_node is not None:
                    if len(net_node) >= 3:
                        net_name = str(net_node[2])
                    elif len(net_node) == 2 and isinstance(net_node[1], str):
                        net_name = str(net_node[1])
                if pnum:
                    # Keep non-empty net if multiple pads share a number (e.g. SH)
                    if pnum not in pins or net_name:
                        pins[pnum] = net_name
                if net_name:
                    net_pins[net_name].append((ref, pnum))
        if not ref:
            continue
        # Backfill ref onto net_pins if pad appeared before property
        comps[ref] = {
            "ref": ref,
            "value": val,
            "fp_full": fp_full,
            "fp_item": _norm_fp_item(fp_full),
            "pins": pins,
            "pad_count": pad_count,
        }
    # Rebuild net_pins cleanly now that every ref is resolved
    clean_net_pins: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ref, info in comps.items():
        for pnum, net_name in info["pins"].items():
            if net_name:
                clean_net_pins[net_name].append((ref, pnum))
    return comps, dict(clean_net_pins)


def extract_real_rail_decaps(project_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Extract REAL decoupling capacitors per power rail directly from the
    project's canonical PCB (and BOM fallback for values/packages).

    Returns ``{rail_name: [{"ref": ..., "c_f": uF, "esr": Ohm, "esl_nh": nH}, ...]}``.
    Only capacitors >= 1 nF (0.001 uF) bridging ``rail <-> GND`` are counted as
    power decoupling (excluding pF-range crystal load caps).
    """
    pcbs = [p for p in board_files.gate_boards(project_dir) if ".ckpt" not in p.parts]
    if not pcbs:
        return {}
    comps, _ = _extract_pcb_components(pcbs[0])
    bom_by_ref: dict[str, dict] = {}
    bom_path = project_dir / "bom.json"
    if bom_path.exists():
        try:
            for row in json.loads(bom_path.read_text(encoding="utf-8")):
                if row.get("ref"):
                    bom_by_ref[str(row["ref"])] = row
        except Exception:
            pass

    rails: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ref, info in sorted(comps.items()):
        if not ref.upper().startswith("C"):
            continue
        nets = {n for n in info["pins"].values() if n}
        gnd_nets = [n for n in nets if _is_gnd(n)]
        pwr_nets = [n for n in nets if _is_power_rail(n)]
        if not (gnd_nets and len(pwr_nets) == 1):
            continue
        rail = pwr_nets[0]
        val_str = info["value"] or (bom_by_ref.get(ref) or {}).get("value", "")
        c_uf = _parse_cap_uf(val_str)
        if c_uf is None or c_uf < 0.001:   # ignore pF crystal load caps (<1nF)
            continue
        pkg_hint = info["fp_full"] or (bom_by_ref.get(ref) or {}).get("package", "")
        esl, esr = _esl_esr_for_pkg(pkg_hint, c_uf)
        rails[rail].append({
            "ref": ref,
            "value": val_str,
            "c_f": round(c_uf, 6),   # convention in pdn_input / pdn_ac: c_f in uF
            "esl_nh": esl,
            "esr": esr,
        })
    return dict(rails)


@gate("circuit_completeness")
def circuit_completeness(project_dir: Path, outputs: list[str], cfg: dict) -> GateResult:
    """Functional hardware completeness audit over real PCB connectivity + BOM.

    Catches bring-up-killing omissions that closed-world ERC/netlist checks
    miss when schematic and PCB omit the same support passives:
      1. USB-C CC1/CC2 5.1k pull-downs to GND
      2. Crystal (Y*) dual-oscillator topology + load capacitors
      3. Open-drain I2C pull-up resistors
      4. Regulator & active-IC power rail decoupling capacitors
      5. BOOT0 pull-down & NRST filter capacitor determinism
      6. CAN bus 120R differential termination
    """
    pcbs = [p for p in board_files.gate_boards(project_dir) if ".ckpt" not in p.parts]
    if not pcbs:
        return GateResult("circuit_completeness", GateStatus.BLOCKED, "无PCB文件")

    comps, net_pins = _extract_pcb_components(pcbs[0])
    if not comps:
        return GateResult("circuit_completeness", GateStatus.BLOCKED, "PCB无器件封装")

    bom_by_ref: dict[str, dict] = {}
    bom_path = project_dir / "bom.json"
    if bom_path.exists():
        try:
            for row in json.loads(bom_path.read_text(encoding="utf-8")):
                if row.get("ref"):
                    bom_by_ref[str(row["ref"])] = row
        except Exception:
            pass

    def _val(ref: str) -> str:
        return comps.get(ref, {}).get("value") or (bom_by_ref.get(ref) or {}).get("value", "")

    def _resistors_on(net_a: str, pred_b) -> list[tuple[str, float | None]]:
        hits = []
        for ref, _ in net_pins.get(net_a, []):
            if not ref.upper().startswith("R"):
                continue
            other = [n for n in comps[ref]["pins"].values() if n and n != net_a]
            if any(pred_b(n) for n in other):
                hits.append((ref, _parse_res_ohm(_val(ref))))
        return hits

    def _caps_to_gnd(net_a: str, min_uf: float = 0.0) -> list[tuple[str, float | None]]:
        hits = []
        for ref, _ in net_pins.get(net_a, []):
            if not ref.upper().startswith("C"):
                continue
            other = [n for n in comps[ref]["pins"].values() if n and n != net_a]
            if any(_is_gnd(n) for n in other):
                c_uf = _parse_cap_uf(_val(ref))
                if c_uf is None or c_uf >= min_uf:
                    hits.append((ref, c_uf))
        return hits

    findings: list[dict[str, Any]] = []
    checks_passed: list[str] = []

    # 1. USB-C CC1/CC2 5.1k pull-downs
    for ref, info in sorted(comps.items()):
        fp_low = info["fp_full"].lower()
        pins = info["pins"]
        is_usbc = (
            "usb_c" in fp_low
            or "usb-c" in fp_low
            or "type-c" in fp_low
            or "typec" in fp_low
            or (
                not ref.upper().startswith(("U", "IC"))
                and info["pad_count"] <= 36
                and "A5" in pins
                and "B5" in pins
                and ("A6" in pins or "B6" in pins)
            )
        )
        if is_usbc:
            for pad_id, label in (("A5", "CC1"), ("B5", "CC2")):
                if pad_id not in pins:
                    continue
                cc_net = pins.get(pad_id, "")
                if not cc_net:
                    findings.append({
                        "ref": ref, "pin": pad_id, "severity": "P0",
                        "issue": f"USB-C {ref}.{pad_id}({label}) 悬空: 缺少 5.1kΩ 下拉电阻到 GND (标准Type-C电源无法供电)",
                    })
                    continue
                pulldowns = _resistors_on(cc_net, _is_gnd)
                if not pulldowns:
                    findings.append({
                        "ref": ref, "pin": pad_id, "net": cc_net, "severity": "P0",
                        "issue": f"USB-C {ref}.{pad_id}({label}/{cc_net}) 缺少到 GND 的 5.1kΩ 下拉电阻",
                    })
                else:
                    bad_val = [r for r, oh in pulldowns if oh is not None and not (4500.0 <= oh <= 5700.0)]
                    if bad_val and len(bad_val) == len(pulldowns):
                        findings.append({
                            "ref": ref, "pin": pad_id, "severity": "P1",
                            "issue": f"USB-C {ref}.{pad_id}({label}) 下拉电阻 {bad_val} 阻值偏离 5.1kΩ",
                        })
                    else:
                        checks_passed.append(f"USB-C {ref}.{label} 5.1k下拉")

    # 2. Passive Crystals (Y*): must connect two distinct non-GND osc nets + load caps
    for ref, info in sorted(comps.items()):
        if not ref.upper().startswith("Y"):
            continue
        pins = info["pins"]
        # Distinguish passive crystal (2-pin or 4-pin w/ case GND) vs active oscillator (has VDD)
        non_gnd_nets = [n for n in pins.values() if n and not _is_gnd(n)]
        is_active_osc = any(_is_power_rail(n) for n in non_gnd_nets)
        if is_active_osc:
            checks_passed.append(f"有源晶振 {ref}")
            continue
        osc_nets = sorted(set(non_gnd_nets))
        if len(osc_nets) < 2:
            pin_desc = ", ".join(f"{k}={v or 'NC'}" for k, v in sorted(pins.items()))
            findings.append({
                "ref": ref, "severity": "P0",
                "issue": f"无源晶振 {ref} 引脚接法错误 ({pin_desc}): 两端必须接成对振荡网络(如 OSC_IN/OSC_OUT), 不可接地或短接",
            })
            continue
        missing_lc = [n for n in osc_nets if not _caps_to_gnd(n, min_uf=0.0)]
        if missing_lc:
            findings.append({
                "ref": ref, "severity": "P1",
                "issue": f"无源晶振 {ref} 缺少起振负载电容 (网络 {missing_lc} 无对地电容)",
            })
        else:
            checks_passed.append(f"晶振 {ref} 拓扑+负载电容")

    # 3. Open-drain I2C pull-ups
    i2c_nets = sorted(n for n in net_pins if re.match(r"^I2C\d*_S(?:CL|DA)$", n, re.I))
    for net in i2c_nets:
        pu = _resistors_on(net, _is_power_rail)
        if not pu:
            findings.append({
                "net": net, "severity": "P0",
                "issue": f"开漏总线 {net} 缺少上拉电阻到电源轨 (I2C 无法通信)",
            })
        else:
            checks_passed.append(f"I2C {net} 上拉")

    # 4. Real power rail decoupling (Regulators & Active ICs)
    real_decaps = extract_real_rail_decaps(project_dir)
    # 4a. Regulators (U* bridging two distinct power rails, e.g. 5V -> 3V3)
    for ref, info in sorted(comps.items()):
        if not ref.upper().startswith("U"):
            continue
        role = str((bom_by_ref.get(ref) or {}).get("role", "")).lower()
        rails_on_u = sorted({n for n in info["pins"].values() if _is_power_rail(n)})
        is_reg = role in ("ldo", "buck", "regulator", "pmic") or (
            len(rails_on_u) >= 2 and "5V" in rails_on_u and "3V3" in rails_on_u and info["pad_count"] <= 10
        )
        if is_reg:
            for rname in rails_on_u:
                if not real_decaps.get(rname):
                    findings.append({
                        "ref": ref, "rail": rname, "severity": "P0",
                        "issue": f"稳压器 {ref} 的电源轨 {rname} 缺少去耦/滤波电容",
                    })
                else:
                    checks_passed.append(f"稳压器 {ref} {rname}滤波电容({len(real_decaps[rname])}颗)")

    # 4b. Active ICs & BGA MCUs on main rails + VDDA
    ic_by_rail: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for ref, info in sorted(comps.items()):
        if not ref.upper().startswith(("U", "MOD")):
            continue
        pwr_pin_counts: dict[str, int] = defaultdict(int)
        for net in info["pins"].values():
            if _is_power_rail(net):
                pwr_pin_counts[net] += 1
        for rname, cnt in pwr_pin_counts.items():
            ic_by_rail[rname].append((ref, cnt))

    for rname, ic_list in sorted(ic_by_rail.items()):
        if rname == "VCAP":
            need = 1
        elif rname == "VDDA":
            need = 1
        elif any(cnt >= 10 for _, cnt in ic_list):
            need = 4   # High-pin-count BGA/QFP MCU requires multi-cap decoupling array
        elif len(ic_list) >= 2:
            need = 2
        else:
            need = 1
        have = len(real_decaps.get(rname, []))
        if have < need:
            findings.append({
                "rail": rname, "severity": "P0" if have == 0 else "P1",
                "issue": f"电源轨 {rname} 去耦电容不足: 实测 {have} 颗 < 最低要求 {need} 颗 (挂接 {len(ic_list)} 颗IC)",
            })
        else:
            checks_passed.append(f"电源轨 {rname} 去耦({have}>={need}颗)")

    # 5. MCU BOOT0 & NRST determinism
    if "BOOT0" in net_pins:
        if not _resistors_on("BOOT0", lambda n: _is_gnd(n) or _is_power_rail(n)):
            findings.append({
                "net": "BOOT0", "severity": "P0",
                "issue": "MCU BOOT0 引脚缺少下拉/上拉电阻 (上电启动模式不确定)",
            })
        else:
            checks_passed.append("BOOT0 上下拉确定")
    for rst_net in ("NRST", "RESET", "nRESET"):
        if rst_net in net_pins:
            has_cap = bool(_caps_to_gnd(rst_net, min_uf=0.001))
            has_pu = bool(_resistors_on(rst_net, _is_power_rail))
            if not (has_cap or has_pu):
                findings.append({
                    "net": rst_net, "severity": "P1",
                    "issue": f"复位网络 {rst_net} 缺少滤波电容(如 100nF 到 GND)或上拉电阻",
                })
            else:
                checks_passed.append(f"{rst_net} 复位网络")

    # 6. CAN differential termination (120 Ohm)
    can_buses = sorted({m.group(1).upper() for n in net_pins
                        for m in [re.match(r"^(CAN\d+)_H$", n, re.I)] if m})
    for bus in can_buses:
        h_net, l_net = f"{bus}_H", f"{bus}_L"
        if l_net not in net_pins:
            continue
        term = _resistors_on(h_net, lambda n, _l=l_net: n.upper() == _l.upper())
        if not term:
            findings.append({
                "net": f"{h_net}/{l_net}", "severity": "P1",
                "issue": f"CAN 总线 {bus} 缺少 120Ω 终端电阻",
            })
        else:
            checks_passed.append(f"{bus} 120Ω终端")

    # 7. Single-pin orphan signal nets (connected on only 1 pad — e.g. sensor INT never wired to MCU)
    orphan_nets = []
    for net_name, pts in sorted(net_pins.items()):
        nu = net_name.upper()
        if (not net_name or nu.startswith(("UNCONNECTED", "NC", "TP", "TEST"))
                or _is_gnd(net_name) or _is_power_rail(net_name)):
            continue
        if len(pts) < 2:
            orphan_nets.append((net_name, pts))
    if orphan_nets:
        for net_name, pts in orphan_nets:
            findings.append({
                "net": net_name, "severity": "P0",
                "issue": f"单脚孤立信号网 {net_name} 仅挂接 {pts} (未连至 MCU 或对端器件)",
            })
    else:
        checks_passed.append("无单脚孤立信号网")

    # 8. MCU mandatory power / POR system pins (ST XML aware: PDR_ON, VDD*, VCAP, VBAT, VDDA)
    try:
        from fluxpcb.kicadgen import mcu_db as _mdb
        _mcu_xml_map = {
            "STM32H743": _mdb.MCU_CONFIG["h743"]["xml"],
            "STM32N657": _mdb.MCU_CONFIG["n6"]["xml"],
        }
    except Exception:
        _mcu_xml_map = {}

    has_vdda_filter = any(
        ref.upper().startswith("FB") and "VDDA" in {n.upper() for n in info["pins"].values() if n}
        for ref, info in comps.items()
    )
    for ref, info in sorted(comps.items()):
        if not ref.upper().startswith("U"):
            continue
        v_up = (info["value"] + " " + info["fp_full"]).upper()
        xml_path = None
        for key, xp in _mcu_xml_map.items():
            if key in v_up and xp.exists():
                xml_path = xp
                break
        if xml_path is None:
            continue
        st_pins = _mdb.load_st_xml(xml_path)
        missing_sys = []
        vdda_balls_on_3v3 = []
        for ball, pinfo in sorted(st_pins.items()):
            pname = str(pinfo.get("name") or "").upper()
            ptyp = str(pinfo.get("type") or "")
            is_mandatory_sys = (
                pname == "PDR_ON"
                or ptyp == "Power"
                or pname.startswith(("VDD", "VSS", "VREF", "VBAT", "VCAP"))
            )
            if not is_mandatory_sys:
                continue
            net_here = info["pins"].get(ball, "")
            if not net_here:
                missing_sys.append(f"{ball}({pname})")
            elif has_vdda_filter and pname in ("VDDA", "VREF+") and net_here.upper() != "VDDA":
                vdda_balls_on_3v3.append(f"{ball}({pname}->{net_here})")
        if missing_sys:
            findings.append({
                "ref": ref, "severity": "P0",
                "issue": f"MCU {ref} 必接电源/复位系统脚悬空: {', '.join(missing_sys[:8])} (芯片可能无法正常上电启动)",
            })
        else:
            checks_passed.append(f"MCU {ref} 必接电源/PDR_ON完整")
        if vdda_balls_on_3v3:
            findings.append({
                "ref": ref, "severity": "P1",
                "issue": f"板载磁珠已产生独立 VDDA 网络, 但 MCU {ref} 模拟脚 {', '.join(vdda_balls_on_3v3)} 未接入 VDDA",
            })
        elif has_vdda_filter:
            checks_passed.append(f"MCU {ref} VDDA/VREF+ 独立滤波")

    # 9. USB-C VBUS vs external high-current servo/BEC 5V back-feed protection
    usbc_vbus_nets: list[tuple[str, str]] = []
    for ref, info in sorted(comps.items()):
        fp_low = info["fp_full"].lower()
        pins = info["pins"]
        if "usb_c" in fp_low or "usb-c" in fp_low or "type-c" in fp_low:
            for p_id in ("A4", "B4", "A9", "B9", "VBUS"):
                n = pins.get(p_id, "")
                if n and _is_power_rail(n):
                    usbc_vbus_nets.append((ref, n))
                    break
    for usb_ref, vbus_net in usbc_vbus_nets:
        for hdr_ref, hinfo in sorted(comps.items()):
            if hdr_ref == usb_ref or not hdr_ref.upper().startswith(("J", "P", "CN")):
                continue
            if hinfo["pad_count"] < 16:
                continue
            same_pwr_pads = sum(1 for n in hinfo["pins"].values() if n.upper() == vbus_net.upper())
            if same_pwr_pads >= 4:
                findings.append({
                    "ref": f"{usb_ref}/{hdr_ref}", "net": vbus_net, "severity": "P0",
                    "issue": (
                        f"USB-C {usb_ref} 与外部大电流排针 {hdr_ref}({same_pwr_pads}脚) 直接短接在同一 {vbus_net} 网络,"
                        " 缺少防倒灌二极管/ORing 保护 (双供电时可能烧毁主机 USB 口)"
                    ),
                })
                break
        else:
            checks_passed.append(f"USB-C {usb_ref} 5V 防倒灌隔离")

    # 10. Known multi-die / charge-pump sensor datasheet invariants (BMI088, IST8310)
    for ref, info in sorted(comps.items()):
        v_up = (info["value"] + " " + info["fp_full"]).upper()
        pins = info["pins"]
        if "BMI088" in v_up:
            # Dual-die accel+gyro: if gyro CSB2 (pin 5) is wired, gyro SDO2 (pin 10) must also be wired
            if pins.get("5") and not pins.get("10"):
                findings.append({
                    "ref": ref, "pin": "10", "severity": "P0",
                    "issue": f"BMI088 {ref} 已接陀螺仪片选 Pin5(CSB2), 但陀螺仪输出 Pin10(SDO2) 悬空 (陀螺仪无法读出数据)",
                })
            elif pins.get("5") and pins.get("10"):
                checks_passed.append(f"BMI088 {ref} 双裸片 SPI(SDO1+SDO2)")
        if "IST8310" in v_up:
            if not pins.get("5") or not pins.get("6"):
                findings.append({
                    "ref": ref, "pin": "5/6", "severity": "P0",
                    "issue": f"IST8310 {ref} I2C 地址脚 Pin5(CAD0)/Pin6(CAD1) 悬空 (地址不确定无法通信)",
                })
            else:
                checks_passed.append(f"IST8310 {ref} 地址脚固定")
            c1_net = pins.get("10", "")
            if not c1_net or not _caps_to_gnd(c1_net, min_uf=0.01):
                findings.append({
                    "ref": ref, "pin": "10", "severity": "P0",
                    "issue": f"IST8310 {ref} 电荷泵储能脚 Pin10(C1) 缺少对地电容 (如 100nF–220nF)",
                })
            else:
                checks_passed.append(f"IST8310 {ref} 电荷泵电容C1")

    details = {
        "board": pcbs[0].name,
        "checks_passed": checks_passed,
        "real_decaps": {k: [c["ref"] for c in v] for k, v in real_decaps.items()},
    }
    if findings:
        return GateResult(
            "circuit_completeness", GateStatus.FAIL,
            f"电路完备性发现 {len(findings)} 处功能/上电缺陷",
            findings=findings, details=details,
        )
    return GateResult(
        "circuit_completeness", GateStatus.PASS,
        f"电路完备性全部通过 ({len(checks_passed)} 项上电/时钟/总线/去耦规则)",
        details=details,
    )


@gate("bom_pcb_consistency")
def bom_pcb_consistency(project_dir: Path, outputs: list[str], cfg: dict) -> GateResult:
    """Single-Source-of-Truth check between bom.json and placed PCB footprints.

    Catches missing BOM lines, extra unplaced BOM parts, and physical footprint
    mismatches (e.g. 2.54mm header in BOM vs 1.27mm header placed on PCB).
    """
    bom_path = project_dir / "bom.json"
    if not bom_path.exists():
        return GateResult("bom_pcb_consistency", GateStatus.BLOCKED, "bom.json 不存在")
    pcbs = [p for p in board_files.gate_boards(project_dir) if ".ckpt" not in p.parts]
    if not pcbs:
        return GateResult("bom_pcb_consistency", GateStatus.BLOCKED, "无PCB文件")

    bom = json.loads(bom_path.read_text(encoding="utf-8"))
    bom_by_ref = {str(r["ref"]): r for r in bom if r.get("ref")}
    pcb_comps, _ = _extract_pcb_components(pcbs[0])

    findings: list[dict[str, Any]] = []
    # Check PCB -> BOM
    for ref, info in sorted(pcb_comps.items()):
        if _MECH_REF_RE.match(ref) and ref not in bom_by_ref:
            continue   # pure mechanical mounting hole / fiducial not required in SMT BOM
        if ref not in bom_by_ref:
            findings.append({
                "ref": ref, "severity": "P0",
                "issue": f"PCB 器件 {ref} ({info['fp_full']}) 在 BOM 中缺失",
            })
            continue
        b_fp = str(bom_by_ref[ref].get("footprint") or "")
        b_item = _norm_fp_item(b_fp)
        p_item = info["fp_item"]
        if b_item and p_item and b_item != p_item:
            findings.append({
                "ref": ref, "severity": "P0",
                "bom_footprint": b_fp,
                "pcb_footprint": info["fp_full"],
                "issue": f"封装错配 {ref}: BOM={b_fp} != PCB={info['fp_full']}",
            })

    # Check BOM -> PCB
    for ref, row in sorted(bom_by_ref.items()):
        if ref not in pcb_comps:
            findings.append({
                "ref": ref, "severity": "P0",
                "issue": f"BOM 器件 {ref} ({row.get('mpn','')}) 未放置在 PCB 上",
            })

    details = {
        "board": pcbs[0].name,
        "bom_count": len(bom_by_ref),
        "pcb_count": len(pcb_comps),
        "mismatches": len(findings),
    }
    if findings:
        return GateResult(
            "bom_pcb_consistency", GateStatus.FAIL,
            f"BOM 与 PCB 封装/位号不一致: {len(findings)} 处",
            findings=findings, details=details,
        )
    return GateResult(
        "bom_pcb_consistency", GateStatus.PASS,
        f"BOM({len(bom_by_ref)}) 与 PCB 封装/位号 100% 一致",
        details=details,
    )

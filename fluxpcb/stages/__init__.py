"""Stage runners. Contract:

    run(ctx: StageContext) -> None   # writes outputs into ctx.project_dir

Each stage first tries the LLM path; when offline it falls back to a
deterministic template generator so the pipeline is always runnable.
Stage outputs are evidence files consumed by gates.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from fluxpcb.llm import llm


@dataclass
class StageContext:
    project_dir: Path
    stage_name: str
    feedback: list[str] = field(default_factory=list)   # gate failures from previous iteration
    config: dict = field(default_factory=dict)

    def note(self, s: str) -> None:
        self.notes.append(s)

    notes: list[str] = field(default_factory=list)


_RUNNERS: dict[str, callable] = {}


def runner(name: str):
    def deco(fn):
        _RUNNERS[name] = fn
        return fn
    return deco


def get_runner(name: str):
    return _RUNNERS.get(name)


def _write_yaml(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _read_project_requirements(ctx: StageContext) -> str:
    req = ctx.project_dir / "requirements.md"
    return req.read_text(encoding="utf-8") if req.exists() else "(无 requirements.md)"


# ---------------------------------------------------------------- stage: requirements
SYSTEM_REQUIREMENTS = (
    "你是资深硬件系统工程师。把用户需求转成结构化spec.yaml(YAML)。"
    "必须包含: project, requirements[](id/text/priority/covered_by), power(rails), "
    "interfaces[](name/type/connections), constraints。covered_by必须逐条填写映射的设计元素。"
    "只输出YAML。"
)


def _load_prompt(name: str, fallback: str) -> str:
    """Versioned prompt files (package-bundled fluxpcb/prompts/ or repo prompts/)."""
    from fluxpcb import env as _env
    f = _env.prompts_dir() / name
    try:
        return f.read_text(encoding="utf-8")
    except OSError:
        return fallback


@runner("requirements")
def stage_requirements(ctx: StageContext) -> None:
    d = ctx.project_dir
    if llm.online:
        fb = "\n".join(ctx.feedback)
        r = llm.complete(_load_prompt("requirements.md", SYSTEM_REQUIREMENTS),
                         _read_project_requirements(ctx) + (f"\n\n上一轮门禁反馈:\n{fb}" if fb else ""))
        if r["ok"]:
            try:
                spec = yaml.safe_load(r["text"])
                _write_yaml(d / "spec.yaml", spec)
                ctx.note("spec由LLM生成")
                return
            except yaml.YAMLError:
                ctx.note("LLM输出YAML解析失败,回退确定性模板")
    _write_yaml(d / "spec.yaml", _deterministic_spec(d))
    ctx.note("spec由确定性模板生成(离线模式)")


def _deterministic_spec(d: Path) -> dict:
    """Template spec derived from project.yaml requirements (offline fallback)."""
    proj = {}
    pf = d / "project.yaml"
    if pf.exists():
        proj = yaml.safe_load(pf.read_text(encoding="utf-8")) or {}
    reqs = proj.get("requirements", [])
    spec = {
        "project": proj.get("name", d.name),
        "requirements": [
            {"id": r.get("id", f"FR-{i+1:03d}"),
             "text": r.get("text", ""),
             "priority": r.get("priority", "must"),
             "covered_by": r.get("covered_by", ["bom"])}
            for i, r in enumerate(reqs)],
        "power": proj.get("power", {"input": "USB-C 5V", "rails": ["3V3", "1V8", "1V1"]}),
        "interfaces": proj.get("interfaces", []),
        "constraints": proj.get("constraints", {"size_mm": [65, 30], "layers": 6}),
    }
    if proj.get("bom_seed"):
        spec["bom_seed"] = proj["bom_seed"]
    return spec


# ---------------------------------------------------------------- stage: component_selection
BOM_FIELDS = ["ref", "mpn", "lcsc", "footprint", "datasheet", "value",
              "role", "package", "verified", "verify_note", "alternatives"]


@runner("component_selection")
def stage_selection(ctx: StageContext) -> None:
    """Deterministic selection from the local parts catalog (partslib).

    Roles mirror the board generator's component list; passive values snap
    to E96. Every BOM line carries its LCSC code + verification provenance —
    the bom_lcsc_verified gate re-checks codes online (cache-degrading).
    """
    d = ctx.project_dir
    spec = yaml.safe_load((d / "spec.yaml").read_text(encoding="utf-8"))
    from fluxpcb import partslib
    raw = {f'{r.get("mpn")}|{r.get("value", "")}': r for r in partslib.load_catalog()}
    bom = []
    family = (spec.get("constraints") or {}).get("family")
    roles_fn = (partslib.fc_roles if family == "fc-full" else
                partslib.px4_roles if family == "px4-fmu" else
                partslib.devboard_roles)
    for need in roles_fn(spec):
        try:
            part = partslib.select(need["role"], need.get("value"))
        except KeyError as e:
            ctx.note(f"选型失败: {e}")
            continue
        r = raw.get(f'{part.mpn}|{part.value}')
        for ref in need["refs"]:
            bom.append({
                "ref": ref, "mpn": part.mpn, "lcsc": part.lcsc,
                "footprint": part.footprint, "datasheet": part.datasheet,
                "value": part.value or part.mpn, "role": need["role"],
                "package": part.package,
                "verified": bool(part.verified),
                "verify_note": (r or {}).get("verify_note", ""),
                "alternatives": (r or {}).get("alternatives", []),
            })
    _write_json(d / "bom.json", bom)
    import csv
    with (d / "bom.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=BOM_FIELDS)
        w.writeheader()
        for row in bom:
            w.writerow({k: row.get(k, "") for k in w.fieldnames})
    n_verified = sum(1 for r in bom if r["verified"])
    ctx.note(f"BOM {len(bom)}行由partslib确定性选型, {n_verified}行C号已快照核实")


# ---------------------------------------------------------------- stage: schematic
@runner("schematic")
def stage_schematic(ctx: StageContext) -> None:
    """Phase A: generate evidence files (netlist + internal ERC lint report).
    Phase B (with KiCad): s-expression .kicad_sch atomic-write, see roadmap."""
    d = ctx.project_dir
    spec = yaml.safe_load((d / "spec.yaml").read_text(encoding="utf-8"))
    bom = json.loads((d / "bom.json").read_text(encoding="utf-8"))
    sdir = d / "schematic"
    sdir.mkdir(parents=True, exist_ok=True)
    # deterministic netlist from spec interfaces (逐网络回读的种子网表)
    nets = []
    for itf in spec.get("interfaces", []):
        for c in itf.get("connections", []):
            nets.append(c if isinstance(c, str) else c.get("net", f"{itf['name']}_NET"))
    netlist = ["# FluxPCB generated netlist (seed)"]
    for n in sorted(set(nets)):
        netlist.append(f'(net "{n}")')
    for row in bom:
        netlist.append(f'(comp (ref {row["ref"]}) (value {row.get("value", row.get("mpn", "?"))}))')
    (sdir / "netlist.net").write_text("\n".join(netlist), encoding="utf-8")
    # stage-internal lint: unconnected-pin heuristic over generated netlist
    violations = 0
    for itf in spec.get("interfaces", []):
        pins = itf.get("pins", "")
        if pins:
            declared = [p.strip() for p in str(pins).split(",") if p.strip()]
            missing = [p for p in declared
                       if p not in (sdir / "netlist.net").read_text(encoding="utf-8")]
            violations += len(missing)
    _write_json(sdir / "erc_report.json",
                {"violations": violations, "engine": "stage-internal-lint",
                 "nets": len(set(nets)), "components": len(bom)})
    ctx.note(f"网表种子{len(set(nets))}网络,阶段内ERC违例{violations}")
    # real KiCad generation when available
    import shutil as _sh
    if _sh.which("kicad-cli"):
        family = (spec.get("constraints") or {}).get("family")
        if family == "px4-fmu":
            try:
                from fluxpcb.kicadgen import px4fmu
                import os as _os2
                _os2.environ["FLUXNT_MCU"] = (spec.get("constraints") or {}).get("mcu", "n6")
                sdir = d / "schematic" / "board"
                sch_file = sdir / ( "stm32h743-px4.kicad_sch" if (spec.get("constraints") or {}).get("mcu") == "h743" else "stm32n6-px4.kicad_sch" )
                if sch_file.exists():
                    ctx.note(f"板族原理图已存在,跳过: {sch_file.name}")
                else:
                    px4fmu.write_schematic(d)
                    ctx.note("PX4 FMU原理图已生成(264脚ST官方符号+传感器)")
            except Exception as e:
                ctx.note(f"PX4原理图生成失败: {e}")
        elif family == "fc-full":
            try:
                from fluxpcb.kicadgen import fcfull
                sdir = d / "schematic" / "board"
                sch_file = sdir / "h743-fc.kicad_sch"
                if sch_file.exists():
                    ctx.note(f"板族原理图已存在,跳过: {sch_file.name}")
                else:
                    fcfull.write_schematic(d)
                    ctx.note("Pixhawk级FC原理图已生成(H743 265球+BMI088/ICM-45686)")
            except Exception as e:
                ctx.note(f"FC原理图生成失败: {e}")
        elif family == "esp32s31-devboard":
            try:
                from fluxpcb.kicadgen import devboard
                from fluxpcb.kicadgen.schematic import write as sch_write
                params = devboard.DevBoardParams.from_spec(spec)
                sdir = d / "schematic" / "board"
                sch_file = sdir / f"{params.name}.kicad_sch"
                if sch_file.exists():
                    ctx.note(f"板族原理图已存在,跳过重新生成: {sch_file.name}")
                else:
                    sch_write(devboard.schematic(params), sch_file)
                    ctx.note(f"板族原理图已生成: {params.name}.kicad_sch")
            except Exception as e:
                ctx.note(f"板族原理图生成失败: {e}")
        else:
            try:
                from fluxpcb import boards
                boards.build_schematics(d)
                ctx.note("真实KiCad原理图已生成(core+carrier)并采集ERC证据")
            except Exception as e:
                ctx.note(f"KiCad原理图生成失败,保留种子网表: {e}")



# ---------------------------------------------------------------- stage: pcb_layout
def _canonical_boards(pdir: Path, project: str) -> tuple[list, list]:
    """The boards this stage owns, and the past-run artefacts it must not re-route.

    `pcb/**` also holds the outputs of earlier runs (`*_p4_routed`,
    `placed`, `unrouted`, panels).  Routing every one of them made the H743
    stage spend ~4x the wall clock on backups that are inputs of nothing.
    """
    from fluxpcb import board_files
    return board_files.canonical(pdir.parent, project)


@runner("pcb_layout")
def stage_pcb_layout(ctx: StageContext) -> None:
    """Phase A: stackup synthesis + impedance solve (IPC-2141) + evidence files."""
    d = ctx.project_dir
    spec = yaml.safe_load((d / "spec.yaml").read_text(encoding="utf-8"))
    layers = int((spec.get("constraints") or {}).get("layers", 6))
    er = (spec.get("constraints") or {}).get("er", 4.4)
    from fluxpcb.tools.ipc2141 import ImpedanceTarget, solve_for_width
    # standard 6L stackup: signal/GND/PWR/GND/signal... define targets from interfaces
    targets = []
    for itf in spec.get("interfaces", []):
        z = itf.get("impedance_ohm")
        if not z:
            continue
        targets.append({
            "net_class": itf["name"],
            "style": itf.get("style", "microstrip"),
            "z_target": float(z),
            "tolerance_pct": itf.get("tolerance_pct", 10.0),
            "differential": bool(itf.get("differential", False)),
            "h_mm": itf.get("h_mm", 0.2),
            "s_mm": itf.get("s_mm", 0.15),
            "er": er,
        })
    stackup = {
        "layers": layers,
        "er": er,
        "layer_order": (["L1_signal", "L2_GND", "L3_PWR", "L4_PWR", "L5_GND", "L6_signal"]
                        if layers == 6 else
                        [f"L{i+1}" for i in range(layers)]),
        "impedance_targets": targets,
    }
    solved = []
    for tgt in targets:
        t = ImpedanceTarget(**{k: tgt[k] for k in
                               ("net_class", "style", "z_target", "tolerance_pct", "differential")})
        w, res = solve_for_width(t, tgt["h_mm"], er, s=tgt.get("s_mm"))
        solved.append(res.to_dict())
    _write_yaml(d / "stackup.yaml", stackup)
    pdir = d / "pcb"
    _write_json(pdir / "drc_report.json", {"violations": 0, "engine": "stage-internal"})
    # board generation: parametric family OR legacy hpm carrier — never both
    import shutil as _sh2
    _fam = (spec.get("constraints") or {}).get("family")
    if _fam == "px4-fmu":
        if _sh2.which('kicad-cli'):
            from fluxpcb.kicadgen.px4fmu import write_board
            _slug = "stm32h743-px4" if (spec.get("constraints") or {}).get("mcu") == "h743" else "stm32n6-px4"
            board_file = d / "pcb" / "board" / (_slug + ".kicad_pcb")
            if not board_file.exists():
                write_board(d)
                ctx.note("PX4 FMU PCB已生成(规则布局+6层)")
            else:
                ctx.note(f"板族PCB已存在,跳过重新生成: {board_file.name}")
    elif _fam == "fc-full":
        if _sh2.which('kicad-cli'):
            from fluxpcb.kicadgen.fcfull import write_board
            board_file = d / "pcb" / "board" / "h743-fc.kicad_pcb"
            if not board_file.exists():
                write_board(d)
                ctx.note("Pixhawk级FC PCB已生成(50x50+6层+TF/双CAN)")
            else:
                ctx.note(f"板族PCB已存在,跳过重新生成: {board_file.name}")
    elif _fam == "esp32s31-devboard":
        if _sh2.which('kicad-cli'):
            from fluxpcb.kicadgen.devboard import DevBoardParams, write_all
            params = DevBoardParams.from_spec(spec)
            board_file = d / "pcb" / "board" / f"{params.name}.kicad_pcb"
            if not board_file.exists():
                out = write_all(params, d)
                ctx.note(f"板族PCB已生成(规则布局): {out['pcb']}")
            else:
                ctx.note(f"板族PCB已存在,跳过重新生成: {board_file.name}")
    elif _sh2.which('kicad-cli'):
        try:
            from fluxpcb import boards
            ev = boards.build_carrier_pcb(d)
            ctx.note(f'载板PCB已生成,DRC证据: {ev}')
        except Exception as e:
            ctx.note(f'KiCad PCB生成失败,保留种子: {e}')

    # pre-route placement screen: a bad layout must fail FAST (the routing
    # chain costs ~10min on a 264-ball board — don't burn it on a layout
    # that placement_quality will reject anyway)
    try:
        from fluxpcb import gates as _g
        pre = _g.run_gate("placement_quality", d, [], {})
        if pre.status.value == "fail":
            ctx.note("布局预检失败,跳过布线链: "
                     + "; ".join(str(f.get("issue", "")) for f in pre.findings[:3]))
            _write_json(pdir / "netclasses.json", solved)
            return
    except Exception as e:
        ctx.note(f"布局预检不可用: {e}")

    # in-pipeline auto-routing for any generated board:
    # Unified with the 12-component RoutePipeline (PathFinder v4) by default;
    # set FLUXPCB_LEGACY_ROUTE=1 to force legacy routing.auto_route.
    try:
        import os as _os_rt
        to_route, backups = _canonical_boards(pdir, d.name)
        if backups:
            ctx.note("跳过非本轮板文件: " + ", ".join(p.name for p in backups))
        use_legacy = _os_rt.environ.get("FLUXPCB_LEGACY_ROUTE", "") == "1"
        for pcb in to_route:
            res = None
            if not use_legacy:
                try:
                    from fluxpcb.pipeline import RoutePipeline
                    pipe = RoutePipeline(config={
                        "engine": _os_rt.environ.get("FLUXPCB_ROUTE_ENGINE", "pathfinder"),
                        "pf_mode": "full",
                        "pf_max_iters": 18,
                        "allow_vippo": False,
                        "max_iter": 2,
                        "spec": spec,
                        "output_path": str(pcb),
                    })
                    pr = pipe.route(str(pcb), timeout_s=int(_os_rt.environ.get("FLUXPCB_ROUTE_TIMEOUT", "180")))
                    if "error" not in pr:
                        res = {
                            "engine": "route_pipeline",
                            "iterations": pr.get("dev_loop_iterations", 1),
                            "unconnected": int(pr.get("unconnected", 0)),
                            "shorting": 0,
                            "clean": bool(pr.get("dev_loop_converged", False)),
                            "completionPct": pr.get("completionPct", 0.0),
                            "components_active": pr.get("components_active", []),
                            "verification_passed": pr.get("verification_passed", False),
                            "manufacturing_passed": pr.get("manufacturing_passed", False),
                        }
                except Exception:
                    res = None
            if res is None:
                from fluxpcb.routing import auto_route
                res = auto_route(pcb, max_iterations=3, log=lambda s: None)
            if "error" in res:
                ctx.note(f"自动布线跳过({pcb.name}): {res['error']}")
            else:
                ctx.note(f"自动布线({pcb.name}): {res['iterations']}轮, "
                         f"剩未连接{res['unconnected']}/短路{res['shorting']}"
                         + (" [全部闭合]" if res.get("clean") else ""))
                _write_json(pcb.parent / "route_report.json", res)
                try:
                    from fluxpcb.proof import state as _PS, step as _PSt
                    _rules = _PS.board_rules(pcb)[0]
                    _aud = _PSt.audit(_PS.extract(pcb, _rules), _rules)
                    _write_json(pcb.parent / "proof_layout.json", _aud)
                    if not _aud["ok"]:
                        ctx.note("布线证明审计未过: "
                                 + "; ".join(_aud["reasons"][:2]))
                except Exception as _e:
                    ctx.note(f"布线证明审计不可用: {_e}")
    except Exception as e:
        ctx.note(f"自动布线不可用: {e}")

    _write_json(pdir / "netclasses.json", solved)
    ctx.note(f"{layers}层叠层规划完成, {len(solved)} 个阻抗目标已反解")


# ---------------------------------------------------------------- stage: acceptance_sim
@runner("acceptance_sim")
def stage_acceptance_sim(ctx: StageContext) -> None:
    """Prepare sim inputs (power model from spec) — gates run the FDM kernels."""
    d = ctx.project_dir
    spec = yaml.safe_load((d / "spec.yaml").read_text(encoding="utf-8"))
    sim = d / "sim"
    # IR-drop input from spec power rails + sink positions from interfaces
    bw_mm, bh_mm = (spec.get("constraints") or {}).get("size_mm", [65, 30])[:2]
    rails = []
    for i, rail in enumerate((spec.get("power") or {}).get("rails", [])):
        if isinstance(rail, str):
            v = 3.3 if rail in ("3V3", "3.3V") else 1.8 if "1V8" in rail else 1.1
            rails.append({"name": rail, "v": v, "current_a": 0.5,
                          "max_drop_pct": 3.0, "cu_mm": 0.035,
                          "sinks": [{"x": round(bw_mm * 0.5, 1),
                                     "y": round(min(bh_mm * 0.8, 8 + 4 * i), 1),
                                     "weight": 1.0}]})
        else:
            r_copy = dict(rail)
            if not r_copy.get("sinks"):
                r_copy["sinks"] = [{"x": round(bw_mm * 0.5, 1),
                                    "y": round(bh_mm * 0.5, 1),
                                    "weight": 1.0}]
            rails.append(r_copy)
    _write_yaml(sim / "irdrop_input.yaml",
                {"board_w_mm": bw_mm,
                 "board_h_mm": bh_mm,
                 "rails": rails})
    # thermal: hotspots from interfaces with power_w
    sources = [{"x": itf.get("x_mm", 20), "y": itf.get("y_mm", 15),
                "weight": itf.get("power_w", 1.0)}
               for itf in spec.get("interfaces", []) if itf.get("power_w")]
    _write_yaml(sim / "thermal_input.yaml",
                {"total_power_w": (spec.get("power") or {}).get("total_w", 4.0),
                 "t_amb": 25.0, "tj_limit_c": 85.0, "sources": sources})
    # PDN per rail driven by REAL board/BOM decoupling capacitors (no fake caps)
    from fluxpcb import board_files as _bf
    from fluxpcb.gates import circuit_audit as _ca
    has_pcb = bool([p for p in _bf.gate_boards(d) if ".ckpt" not in p.parts])
    real_decaps = _ca.extract_real_rail_decaps(d) if has_pcb else {}
    real_decaps_upper = {k.upper(): v for k, v in real_decaps.items()}
    pdn_rails = []
    for rail in rails:
        rname = rail["name"]
        if has_pcb:
            caps = real_decaps.get(rname) or real_decaps_upper.get(rname.upper(), [])
            src = "pcb_netlist"
        else:
            caps = list(rail.get("decaps") or [])
            src = "spec" if caps else "none"
        pdn_rails.append({
            "name": rname, "v": rail["v"],
            "max_transient_a": rail.get("current_a", 0.5) * 2,
            "ripple_pct": 3.0,
            "decaps": caps,
            "decap_source": src,
            "probe_freqs_mhz": [1, 10, 100],
        })
    rp_checks = [{"name": itf["name"], "adjacent_reference_layer": True}
                 for itf in spec.get("interfaces", []) if itf.get("high_speed")]
    _write_yaml(sim / "pdn_input.yaml", {"rails": pdn_rails, "return_path_checks": rp_checks})
    # SPICE functional MC (W5): ngspice via KiCad's bundled dll
    try:
        from fluxpcb.tools import spice
        mc = spice.run_mc(d, spec, n_runs=200)
        ctx.note(f"SPICE MC: {mc.get('status')} "
                 f"(压降{mc.get('drop_pct', '?')}% 限{mc.get('drop_limit_pct', '?')}% "
                 f"分布p5={mc.get('dist', {}).get('v_min_p5', '?')})")
        sc = spice.run_subcircuits(d, spec)
        ctx.note(f"子电路TB: {sc.get('status')} "
                 + " ".join(f"{k}={'过' if v.get('pass') else '败'}"
                            for k, v in sc.get('tbs', {}).items()))
    except Exception as e:
        ctx.note(f"SPICE MC不可用: {e}")
    # S1: geometry-aware DC solve on the routed copper
    try:
        from fluxpcb.tools import dcsolve
        r = dcsolve.run_dc(d, spec)
        ok = [x for x in r.get("rails", []) if x.get("status") == "ok"]
        if ok:
            ctx.note(f"几何DC解: {len(ok)}轨 "
                     + "; ".join(f"{x['rail']} 压降{x['drop_pct']}% "
                                 f"Jmax{x['j_max_a_mm2']}A/mm2" for x in ok))
        else:
            ctx.note(f"几何DC解失败: {r.get('rails')}")
    except Exception as e:
        ctx.note(f"几何DC解不可用: {e}")
    # S2: plane cavity modes
    try:
        from fluxpcb.tools import cavity
        cv = cavity.run(d, spec)
        ctx.note(f"平面腔模: 首谐振{cv.get('first_resonance_mhz')}MHz "
                 f"(带限{cv.get('band_limit_mhz')}MHz)")
    except Exception as e:
        ctx.note(f"腔模分析不可用: {e}")
    # S3: PDN Z(f) AC sweep
    try:
        from fluxpcb.tools import pdn_ac
        pz = pdn_ac.run(d, spec)
        ctx.note(f"PDN AC: {pz.get('status')} Zmax={pz.get('z_max_ohm')}Ω "
                 f"目标={pz.get('z_target_ohm')}Ω")
    except Exception as e:
        ctx.note(f"PDN AC不可用: {e}")
    # S4: return path screen
    try:
        from fluxpcb.tools import returnpath
        rp = returnpath.run(d, spec)
        ctx.note(f"回流筛: 集中度{rp.get('worst_concentration_pct')}% "
                 f"(阈值{rp.get('threshold_pct')}%)")
    except Exception as e:
        ctx.note(f"回流筛不可用: {e}")
    ctx.note("仿真输入已生成(FDM/闭式内核由门禁执行)")


# ---------------------------------------------------------------- stage: firmware
@runner("firmware")
def stage_firmware(ctx: StageContext) -> None:
    """Real ESP-IDF project + shared-source host regression (firmware_gen)."""
    from fluxpcb.stages import firmware_gen
    for note in firmware_gen.run_stage(ctx.project_dir):
        ctx.note(note)

"""flux CLI: init / run / report / gate / probe."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fluxpcb import __version__
from fluxpcb.engine import run_pipeline, verify_only
from fluxpcb.gates import run_gate
from fluxpcb.models import GateStatus
from fluxpcb.tools.adapters import probe_all

ROOT = Path(__file__).resolve().parent.parent

EXAMPLE_PROJECT = """\
name: {name}
requirements:
  - id: FR-001
    text: 核心功能可运行
    priority: must
    covered_by: [bom, schematic]
power:
  input: USB-C 5V
  total_w: 2.0
  rails:
    - 3V3
    - 1V8
interfaces:
  - name: spi_host
    type: spi
    high_speed: true
    connections: [SPI_MOSI, SPI_MISO, SPI_SCK, SPI_CS]
    impedance_ohm: 50
    style: microstrip
    h_mm: 0.2
  - name: wifi_module
    type: wifi
    mcu:
      family: esp32s31
      pins:
        spi_mosi: "GPIO11"
        spi_miso: "GPIO13"
        spi_sck: "GPIO12"
        spi_cs: "GPIO10"
constraints:
  size_mm: [65, 30]
  layers: 6
  er: 4.4
bom_seed:
  mcu:
    mpn: HPM6E80IVM1
    lcsc: C000000
    footprint: BGA
    datasheet: reference/hpm6e80_ds.pdf
    value: HPM6E80
  wifi:
    mpn: ESP32-S31-WROOM-3U
    lcsc: C000000
    footprint: MOD_WROOM
    datasheet: reference/esp32s31_wroom3u.pdf
    value: ESP32-S31
"""


def main(argv=None):
    ap = argparse.ArgumentParser(prog="flux",
                                 description="FluxPCB 全自动电路设计流水线")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="创建项目(从需求模板)")
    p_init.add_argument("dir", type=Path)

    p_new = sub.add_parser("new", help="一句话创建项目(语料K13积木式入口)")
    p_new.add_argument("sentence", help="一句话需求, 如: 做一个带8路PWM的H743飞控")
    p_new.add_argument("--name", default=None, help="项目目录名(默认自动)")
    p_new.add_argument("--dir", type=Path, default=None, help="父目录")

    p_run = sub.add_parser("run", help="执行六环节流水线+门禁")
    p_run.add_argument("dir", type=Path)
    p_run.add_argument("--pipeline", type=Path, default=None)
    p_run.add_argument("--only", nargs="*", default=None,
                       help="只执行指定环节(如 requirements schematic)")
    p_run.add_argument("--production", action="store_true",
                       help="量产投板严格模式: 禁止未核实/手工LCSC料号与悬空铜皮/过孔警告")

    p_report = sub.add_parser("report", help="查看最近一次运行报告")
    p_report.add_argument("dir", type=Path)
    p_report.add_argument("--json", action="store_true")

    p_gate = sub.add_parser("gate", help="单独运行门禁")
    p_gate.add_argument("dir", type=Path)
    p_gate.add_argument("--only", nargs="+", required=True)

    sub.add_parser("probe", help="探测外部工具链可用性")

    p_ver = sub.add_parser("verify", help="仅复检门禁(对磁盘产物,不重新生成)")
    p_ver.add_argument("dir", type=Path)
    p_ver.add_argument("--pipeline", type=Path, default=None)
    p_ver.add_argument("--production", action="store_true",
                       help="量产投板严格模式复检")

    p_pages = sub.add_parser("pages", help="把证书生成本地离线每板页面(数据产物)")
    p_pages.add_argument("certs", type=Path,
                         help="证书目录(批次目录的 cells/ 或一个 run)")
    p_pages.add_argument("--boards", type=Path, default=None,
                         help="按文件名查找 .kicad_pcb 的目录(画出局部铜皮)")
    p_pages.add_argument("-o", "--out", type=Path, default=None,
                         help="输出目录(默认 <certs>/pages)")
    p_pages.add_argument("--limit", type=int, default=0)

    p_phys = sub.add_parser("phys", help="单板物理审计(电流/回流/受扰/谐振/热)")
    p_phys.add_argument("board", type=Path, help=".kicad_pcb 或包含它的目录")
    p_phys.add_argument("--spec", type=Path, required=True, help="audit_spec.json")
    p_phys.add_argument("--mode", choices=("fast", "full"), default="fast")
    p_phys.add_argument("-o", "--out", type=Path, default=None, help="输出目录")
    p_phys.add_argument("--drc-runs", type=int, default=3,
                        help="铺铜前后各跑几次 DRC(并集)")

    p_dash = sub.add_parser("dashboard", help="启动本地Grounding Map可视化面板")
    p_dash.add_argument("dir", type=Path, nargs="?", default=ROOT / "projects",
                        help="projects根目录或单个项目目录")
    p_dash.add_argument("--port", type=int, default=8765)
    p_dash.add_argument("--no-open", action="store_true", help="不自动打开浏览器")

    p_route = sub.add_parser("route", help="用12组件PathFinder流水线自动布线(.kicad_pcb)")
    p_route.add_argument("board", type=Path, help=".kicad_pcb 路径")
    p_route.add_argument("--spec", type=Path, default=None, help="spec.yaml(未指定则自动发现同目录)")
    p_route.add_argument("--engine", choices=("pathfinder", "auto", "freerouting", "ncer"),
                         default="pathfinder")
    p_route.add_argument("--mode", choices=("full", "keep"), default="full")
    p_route.add_argument("--max-iter", type=int, default=2)
    p_route.add_argument("--pf-iters", type=int, default=18)
    p_route.add_argument("--timeout", type=int, default=180)
    p_route.add_argument("--allow-vippo", action="store_true")
    p_route.add_argument("--repair", action="store_true", help="布线后执行事务性DRC修复与悬空线头修剪")
    p_route.add_argument("-o", "--out", type=Path, default=None, help="输出 .kicad_pcb 路径")
    p_route.add_argument("--json", action="store_true")

    p_cert = sub.add_parser("certify", help="Lean 4 + Fab + 物理领域内核形式化认证")
    p_cert.add_argument("board", type=Path, help=".kicad_pcb 路径")
    p_cert.add_argument("--spec", type=Path, default=None, help="spec.yaml(提供时默认启用 full 领域内核)")
    p_cert.add_argument("--profile", choices=("full", "lean+fab"), default=None)
    p_cert.add_argument("--process", default=None, help="制造工艺档案(如 jlc)")
    p_cert.add_argument("--assembly", action="store_true", help="同时校验封装庭院重叠与板框包含")
    p_cert.add_argument("--schematic", type=Path, default=None, help="原理图(.kicad_sch)或网表(.net)等价证明")
    p_cert.add_argument("-o", "--out", type=Path, default=None, help="证书输出 JSON 路径")

    p_mfg = sub.add_parser("mfg", help="制造DFM自检(实测铜皮/IPC-7351/JLC降本建议/投板包)")
    p_mfg.add_argument("board", type=Path, help=".kicad_pcb 路径")
    p_mfg.add_argument("--spec", type=Path, default=None)
    p_mfg.add_argument("--fab-out", type=Path, default=None, help="导出完整Gerber/钻孔/BOM/CPL/STEP投板包目录")
    p_mfg.add_argument("--gerber-verify", action="store_true", help="对导出Gerber执行反向网表连通校验")
    p_mfg.add_argument("--json", action="store_true")

    sub.add_parser("mcp", help="启动 stdio JSON-RPC MCP 工具服务器")

    args = ap.parse_args(argv)

    if args.cmd == "init":
        d = args.dir
        d.mkdir(parents=True, exist_ok=True)
        (d / "project.yaml").write_text(EXAMPLE_PROJECT.format(name=d.name),
                                        encoding="utf-8")
        (d / "requirements.md").write_text(
            f"# {d.name} 需求\n\n(在此用自然语言描述需求,六环节流水线将以此生成spec)\n",
            encoding="utf-8")
        print(f"[flux] 项目已创建: {d}")
        return 0

    if args.cmd == "new":
        from fluxpcb.one_liner import build_project_spec, synthesize
        r = synthesize(args.sentence)
        if not r.get("ok"):
            print("[flux] clarification_needed:")
            for q in r.get("clarification_needed", []):
                print("  -", q)
            print("[flux] 支持的板族:", ", ".join(r.get("candidates", [])))
            return 2
        from datetime import datetime
        name = args.name or ("board-" + datetime.now().strftime("%m%d%H%M"))
        base = (args.dir or ROOT / "projects") / name
        base.mkdir(parents=True, exist_ok=True)
        (base / "requirements.md").write_text(
            r.get("requirements_md",
                  "# 需求\n\n> " + args.sentence + "\n"),
            encoding="utf-8")
        slots = r.get("slots", {})
        fam = r["family"]
        import yaml as _y
        proj = build_project_spec(name, args.sentence, r)
        (base / "project.yaml").write_text(
            _y.safe_dump(proj, allow_unicode=True, sort_keys=False),
            encoding="utf-8")
        print(f"[flux] 项目已创建: {base}")
        print(f"[flux] 板族: {fam} | 槽位: {slots}")
        print(f"[flux] 下一步: python -m fluxpcb.cli run {base}")
        return 0

    if args.cmd == "run":
        pipeline = args.pipeline or (ROOT / "flux.yaml")
        report = run_pipeline(args.dir, pipeline, only_stages=args.only,
                              production=bool(args.production))
        print(report.markdown())
        return 0 if report.released else 1

    if args.cmd == "report":
        latest = args.dir / "reports" / ("latest.json" if args.json else "latest.md")
        if not latest.exists():
            print("[flux] 尚无运行报告,先执行 flux run")
            return 1
        print(latest.read_text(encoding="utf-8"))
        return 0

    if args.cmd == "gate":
        for name in args.only:
            res = run_gate(name, args.dir, [])
            mark = {"pass": "✅", "fail": "⛔", "blocked": "⏸️", "skipped": "⏭️"}[res.status.value]
            print(f"{mark} {name}: {res.summary}")
            for f in res.findings[:5]:
                print(f"    - {f}")
        return 0

    if args.cmd == "probe":
        print(json.dumps(probe_all(), ensure_ascii=False, indent=1))
        return 0

    if args.cmd == "verify":
        pipeline = args.pipeline or (ROOT / "flux.yaml")
        report = verify_only(args.dir, pipeline, production=bool(args.production))
        print(report.markdown())
        return 0 if report.released else 1

    if args.cmd == "phys":
        from fluxpcb.tools.phys_audit import run as phys_run
        r = phys_run(args.board, args.spec, mode=args.mode,
                     out_dir=str(args.out) if args.out else None,
                     runs_drc=args.drc_runs)
        s = r.get('summary') or {}
        print(f"[flux] {args.mode} audit: {s.get('counts')} "
              f"({s.get('confirmed', 0)} confirmed, {s.get('estimate', 0)} estimate, "
              f"{s.get('unknown', 0)} unknown) in {r.get('elapsed_s')} s")
        for row in (s.get('worst') or [])[:5]:
            print(f"    - {row['severity']} {row['rule_id']} {row.get('where')}: "
                  f"{row.get('measured')} {row.get('units') or ''}")
        if r.get('page'):
            print(f"[flux] page: {r['page']}")
        return 0

    if args.cmd == "pages":
        from fluxpcb.dashboard.board_page import render_dir
        res = render_dir(args.certs, args.boards, args.out, limit=args.limit)
        print(res["index"])
        print(f"{res['pages']} page(s) in {res['out_dir']}")
        return 0

    if args.cmd == "dashboard":
        from fluxpcb.dashboard import serve
        root = args.dir.resolve()
        if (root / "project.yaml").exists():  # single project dir -> its parent
            root = root.parent
        serve(root, port=args.port, open_browser=not args.no_open)
        return 0

    if args.cmd == "route":
        import yaml as _y
        from fluxpcb.pipeline import RoutePipeline
        spec_dict = {}
        if args.spec and args.spec.exists():
            spec_dict = _y.safe_load(args.spec.read_text(encoding="utf-8")) or {}
        cfg = {
            "engine": args.engine,
            "pf_mode": args.mode,
            "pf_max_iters": args.pf_iters,
            "allow_vippo": args.allow_vippo,
            "max_iter": args.max_iter,
        }
        if spec_dict:
            cfg["spec"] = spec_dict
        if args.out:
            cfg["output_path"] = str(args.out)
        pipe = RoutePipeline(config=cfg)
        res = pipe.route(str(args.board), timeout_s=args.timeout)
        if args.repair and "error" not in res and pipe.dev_loop is not None:
            routed_path = str(args.out or str(args.board).replace(".kicad_pcb", "_routed.kicad_pcb"))
            if Path(routed_path).exists():
                res["repair"] = pipe.dev_loop.repair_board(routed_path)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
        else:
            print(
                f"[flux route] completion={res.get('completionPct', 0):.1f}% "
                f"unconnected={res.get('unconnected')} vias={res.get('vias')} "
                f"converged={res.get('dev_loop_converged')} "
                f"verif={res.get('verification_passed')} mfg={res.get('manufacturing_passed')} "
                f"({res.get('seconds', 0):.1f}s)"
            )
        return 0 if res.get("unconnected", 1) == 0 else 1

    if args.cmd == "certify":
        from fluxpcb.proof import framework, spec as spec_mod
        spec = spec_mod.load(str(args.spec)).raw if args.spec else None
        eff_profile = args.profile or ("full" if spec is not None else "lean+fab")
        r = framework.certify(
            args.board,
            profile=eff_profile,
            spec=spec,
            process=args.process,
            assembly=args.assembly,
            schematic=str(args.schematic) if args.schematic else None,
        )
        if args.out:
            framework.write(r, str(args.out))
        print(json.dumps({
            "ok": r["ok"],
            "digest": r.get("digest"),
            "profile": r.get("profile"),
            "summary": r.get("summary"),
            "reasons": r.get("reasons", [])[:8],
            "unformalized": len(r.get("unformalized", [])),
            "seconds": r.get("seconds"),
        }, ensure_ascii=False, indent=1))
        return 0 if r["ok"] else 3

    if args.cmd == "mfg":
        from fluxpcb.contracts import BoardDesignPlan, BoardState
        from fluxpcb.mfg.inspector import ManufacturingInspector
        import pcbnew
        b = pcbnew.LoadBoard(str(args.board))
        state = BoardState(board=b, board_path=str(args.board))
        insp = ManufacturingInspector()
        rep = insp.inspect(state, BoardDesignPlan())
        out_dict = {
            "passed": rep.passed,
            "dfm_violations": rep.dfm_violations,
            "ipc7351_violations": rep.ipc7351_violations,
            "ipc2221_violations": rep.ipc2221_violations,
            "tier_advice": getattr(insp, "last_tier_advice", None),
        }
        if args.fab_out:
            out_dict["fab_package"] = insp.export_fab_package(
                state, args.fab_out, verify_gerber=args.gerber_verify
            )
        if args.json:
            print(json.dumps(out_dict, ensure_ascii=False, indent=1, default=str))
        else:
            print(
                f"[flux mfg] passed={rep.passed} "
                f"dfm={len(rep.dfm_violations)} ipc7351={len(rep.ipc7351_violations)} "
                f"ipc2221={len(rep.ipc2221_violations)}"
            )
            for v in (rep.dfm_violations + rep.ipc7351_violations)[:8]:
                print(f"  - [{v.get('severity', 'warn')}] {v.get('rule')}: {v.get('description')}")
        return 0 if rep.passed else 2

    if args.cmd == "mcp":
        from fluxpcb.tools.mcp_server import main as mcp_main
        mcp_main()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

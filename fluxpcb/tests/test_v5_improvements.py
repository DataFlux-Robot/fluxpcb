# -*- coding: utf-8 -*-
"""Comprehensive regression tests for FluxPCB architecture & kernel improvements:

  1. Cross-platform env discovery & bundled prompt loading
  2. DevRouteLoop persistent repair overrides, fingerprint refresh, & domain convergence
  3. Multi-objective SA placement (real netlist HPWL, rotation, double-sided, congestion)
  4. PathFinder v4 multi-hop diff-pair ordering, symmetric via pairs, & pcb.py oval drill rotation
  5. Zone-aware canonical state, antipad cutout holes, spatial-hash Fab, & Lean 4 roundtrip
  6. Composable subcircuit IR, electrical rule check, & eviction-chain Pinmux solver
  7. Multi-MCU firmware generation (STM32 HAL, RP2040 Pico SDK, ESP-IDF + board_pinmap.json)
  8. Expanded engineering MCP server & geometry-driven EM adapters
"""
from __future__ import annotations

import io
import json
import math
from pathlib import Path

import pytest


# ------------------------------------------------------------ 1. Env & Prompts
class TestEnvAndPrompts:
    def test_prompts_bundled_and_discoverable(self):
        from fluxpcb import env
        from fluxpcb.stages import _load_prompt
        pdir = env.prompts_dir()
        assert pdir.is_dir()
        txt = _load_prompt("requirements.md", "FALLBACK_SENTINEL")
        assert txt != "FALLBACK_SENTINEL" and len(txt) > 50

    def test_env_summary_has_expected_keys(self):
        from fluxpcb import env
        s = env.summary()
        assert {"repo_root", "prompts_dir", "kicad_cli", "kicad_python"} <= set(s)


# ------------------------------------------------------------ 2. DevRouteLoop fixes
class TestDevRouteLoopPersistence:
    def test_repair_overrides_persist_and_fingerprint_refreshes(self):
        from fluxpcb.contracts import (
            BoardDesignPlan, BoardState, DispatchPlan, NetTask, RouteResult,
            SignalClass, StateFingerprint, VerificationReport, VerificationResult,
        )
        from fluxpcb.devloop.route_loop import DevRouteLoop
        from fluxpcb.feedback.feedback_runtime import FeedbackRuntime

        seen_plans = []
        bind_calls = []

        class FakeComm:
            def __init__(self):
                self._n = 0
                self._fp = StateFingerprint(board_hash="init0", track_count=0)

            def bind_state(self, board):
                self._n += 1
                self._fp = StateFingerprint(board_hash=f"hash_{self._n}", track_count=self._n * 10)
                bind_calls.append(self._fp.board_hash)
                return type("B", (), {"fingerprint": self._fp})()

            def get_fingerprint(self):
                return self._fp

        class FakeSubagents:
            def dispatch(self, state, comm):
                return (
                    {"5V": SignalClass.POWER},
                    [NetTask(net="5V", cls=SignalClass.POWER)],
                )

        class FakeDispatch:
            def dispatch(self, task):
                return DispatchPlan(net=task.net, track_width=0.2, neck_width_mm=0.127)

        class FakeRouter:
            board = object()

            def route(self, tasks, plans, guide):
                seen_plans.append({k: (v.track_width, v.escape_strategy) for k, v in plans.items()})
                # First iter: 0 opens geometrically, but domain verifier will fail IR-drop;
                # Second iter: widened track passes!
                return RouteResult(opens=0, shorts=0, drc_errors=0, completion_pct=100.0)

        class FakeVerifiers:
            def __init__(self):
                self.fps = []

            def run_all(self, state, plan):
                self.fps.append(state.fingerprint.board_hash)
                if len(self.fps) == 1:
                    vr = VerificationResult(
                        name="domain_kernels",
                        status="fail",
                        severity="error",
                        findings=[{"net": "5V", "issue": "IR-drop 210mV > 150mV"}],
                    )
                    return VerificationReport(results=[vr], passed=False, fingerprint=state.fingerprint)
                vr = VerificationResult(name="domain_kernels", status="pass", severity="info")
                return VerificationReport(results=[vr], passed=True, fingerprint=state.fingerprint)

        comm = FakeComm()
        ver = FakeVerifiers()
        state = BoardState(board=object(), fingerprint=StateFingerprint(board_hash="init0"))
        loop = DevRouteLoop(
            board_state=state,
            design_plan=BoardDesignPlan(),
            comm=comm,
            subagents=FakeSubagents(),
            dispatch=FakeDispatch(),
            router=FakeRouter(),
            verifiers=ver,
            feedback=FeedbackRuntime(comm=comm),
        )
        res = loop.run(max_iter=3)
        assert res.converged is True
        assert res.iterations == 2
        # Verifier saw post-route refreshed fingerprints (not stale 'init0')
        assert ver.fps == ["hash_1", "hash_2"]
        # Second iteration MUST carry the persisted 'widen_power' width increase
        assert seen_plans[0]["5V"][0] == pytest.approx(0.2)
        assert seen_plans[1]["5V"][0] > 0.2
        assert seen_plans[1]["5V"][1] == "widen_power"


# ------------------------------------------------------------ 3. Multi-objective SA Placement
class TestPlacementEngine:
    def test_real_hpwl_and_rotation_and_double_sided(self):
        from fluxpcb.placement import breakdown, cost, netlist_hpwl, refine

        fps = {"U1": (10.0, 10.0), "U2": (4.0, 4.0), "C1": (2.0, 1.0), "J1": (4.0, 8.0)}
        nets = {"SPI_CLK": ["U1", "U2"], "3V3": ["U1", "C1"]}
        # Place U2 far from U1 and C1 far from U1 on a 50x50 board
        init_place = {
            "U1": (25.0, 25.0, 0.0, "F"),
            "U2": (45.0, 45.0, 0.0, "F"),
            "C1": (5.0, 45.0, 0.0, "F"),
            "J1": (3.0, 25.0, 0.0, "F"),
        }
        assert netlist_hpwl(init_place, nets) > 60.0
        opt, c0, c1 = refine(
            init_place, fps, 50.0, 50.0,
            edge_refs=("J1",), decap_refs=("C1",), nets=nets,
            iterations=600, seed=7, allow_rotate=True, allow_flip=True,
            log=lambda *a: None,
        )
        assert c1 < c0
        assert netlist_hpwl(opt, nets) < netlist_hpwl(init_place, nets)

        # Double-sided non-collision: C1 directly under U1 on 'B' has zero overlap!
        stacked = {
            "U1": (25.0, 25.0, 0.0, "F"),
            "C1": (25.0, 25.0, 0.0, "B"),
        }
        bd = breakdown(stacked, {"U1": (10.0, 10.0), "C1": (2.0, 1.0)}, 50.0, 50.0, edge_refs=())
        assert bd["overlap"] == 0.0

        # Congestion zone penalizes parts placed inside congested corridor
        bd_cong = breakdown(
            {"U2": (20.0, 20.0, 0.0, "F")},
            {"U2": (4.0, 4.0)},
            50.0, 50.0, edge_refs=(),
            congestion_zones=[{"x1": 18.0, "y1": 18.0, "x2": 22.0, "y2": 22.0, "weight": 10.0}],
        )
        assert bd_cong["congestion"] > 0.0


# ------------------------------------------------------------ 4. PathFinder v4 & pcb.py oval drill
class TestPathFinderV4AndOvalDrill:
    def test_multi_hop_diff_pair_ordering(self):
        import sys
        kg = str(Path(__file__).resolve().parents[2] / "fluxpcb" / "kicadgen")
        if kg not in sys.path:
            sys.path.insert(0, kg)
        import route_pathfinder as rp

        # MCU at x=10mm, ESD TVS at x=25mm, USB-C connector at x=45mm
        hops = rp.order_diff_pair_hops({
            "J10": (45_000_000, 20_000_000),
            "U1": (10_000_000, 20_000_000),
            "D_TVS": (25_000_000, 21_000_000),
        })
        assert len(hops) == 2
        assert hops[0][1] == "D_TVS" and hops[1][0] == "D_TVS"
        assert {hops[0][0], hops[1][1]} == {"U1", "J10"}

    def test_symmetric_via_pair_spacing_and_gnd_stitch(self):
        import sys
        kg = str(Path(__file__).resolve().parents[2] / "fluxpcb" / "kicadgen")
        if kg not in sys.path:
            sys.path.insert(0, kg)
        import route_pathfinder as rp

        vp, vn, gnd_cands = rp.plan_symmetric_via_pair(
            mid_pt=(20_000_000, 20_000_000),
            dir_vec=(1.0, 0.0),
            half_cc_nm=240_000,
            via_r_nm=200_000,
            clear_nm=132_000,
            hole_nm=250_000,
            via_drill_nm=200_000,
        )
        sep = math.hypot(vp[0] - vn[0], vp[1] - vn[1])
        assert sep >= 2 * 200_000 + 132_000
        assert len(gnd_cands) == 4

    def test_pcb_rot90_swaps_oval_drill_axes(self):
        from fluxpcb.kicadgen import pcb as pcb_mod
        fp_src = (
            '(footprint "Test:USBC" (layer "F.Cu") '
            '(pad "SH" thru_hole oval (at 0 0) (size 1 2.1) (drill oval 0.6 1.7) '
            '(layers "*.Cu" "*.Mask")))'
        )

        class DummyFp(pcb_mod.Fp):
            def __init__(self):
                self.tree = pcb_mod.parse(fp_src)
                self.lib, self.name = "Test", "USBC"
                self.ref, self.value = "J10", "USB_C"
                self.x, self.y, self.rot = 10.0, 10.0, 90.0
                self.pad_nets = {"SH": "GND"}

        fp = DummyFp()
        fp.inject({"GND": (1, "GND")})
        txt = pcb_mod.render(fp.tree)
        assert "(size 2.1 1)" in txt
        assert "(drill oval 1.7 0.6)" in txt


# ------------------------------------------------------------ 5. Zone-aware Lean 4 & Spatial-hash Fab
class TestZonesAndFormalKernels:
    def test_zone_with_antipad_hole_clears_foreign_pad_and_proves_in_lean(self):
        from fluxpcb.kernels import fab
        from fluxpcb.proof import bridge, certs, claims, geom, state as S

        # GND copper zone covers [0, 10mm] x [0, 10mm] with an antipad hole [4mm, 6mm] x [4mm, 6mm]
        zone_item = {
            "id": "z_gnd",
            "net": "GND",
            "layers": ["In1.Cu"],
            "zone": True,
            "shape": {"kind": "poly", "pts": [[0, 0], [10_000_000, 0], [10_000_000, 10_000_000], [0, 10_000_000]]},
            "holes": [[[4_000_000, 4_000_000], [6_000_000, 4_000_000],
                       [6_000_000, 6_000_000], [4_000_000, 6_000_000]]],
        }
        # Two GND vias touching the solid zone copper outside the hole
        v_gnd1 = {"id": "vg1", "net": "GND", "layers": ["F.Cu", "In1.Cu"],
                  "shape": {"kind": "circle", "cx": 1_000_000, "cy": 1_000_000, "r": 200_000}, "drill": 200_000}
        v_gnd2 = {"id": "vg2", "net": "GND", "layers": ["F.Cu", "In1.Cu"],
                  "shape": {"kind": "circle", "cx": 9_000_000, "cy": 9_000_000, "r": 200_000}, "drill": 200_000}
        # Foreign SIG via centered inside the antipad hole (5mm, 5mm), r=0.2mm -> 0.8mm clearance to hole wall!
        v_sig = {"id": "vs1", "net": "SIG", "layers": ["F.Cu", "In1.Cu"],
                 "shape": {"kind": "circle", "cx": 5_000_000, "cy": 5_000_000, "r": 200_000}, "drill": 200_000}
        # Same-net GND pad inside the antipad hole must NOT falsely touch the zone!
        v_gnd_in_hole = {"id": "vg_h", "net": "GND", "layers": ["In1.Cu"],
                         "shape": {"kind": "circle", "cx": 5_000_000, "cy": 5_000_000, "r": 200_000}}
        assert geom.item_touch(zone_item, v_gnd1) is True
        assert geom.item_touch(zone_item, v_gnd_in_hole) is False

        st = S.freeze({
            "schema": S.SCHEMA,
            "board": "zone_test",
            "layers": ["F.Cu", "In1.Cu"],
            "items": [zone_item, v_gnd1, v_gnd2, v_sig],
            "rules": {"clearance": 150_000, "track_min": 127_000},
            "netPads": {"GND": ["vg1", "vg2"]},
            "footprints": {},
            "zones": 1,
            "zones_extracted": True,
        })
        # Fab clearance MUST prove clean (gap inside antipad = 0.8mm >= 0.15mm)
        rep_fab = fab.check(st, [{"id": "FAB:CLEARANCE", "pred": "clearance", "scope": None, "rule": 150_000}], st["rules"])
        assert rep_fab["ok"] is True

        # Lean 4 kernel MUST agree on canonical digest (drift=False) and prove GND connected through zone!
        if bridge.available():
            cl = [c for c in claims.bench_claims(st) if c["pred"] not in fab.PREDS]
            cs = certs.connectivity_certs(st)
            res = bridge.run(bridge.request(st, cl, cs, obligations=[c["id"] for c in cl]))
            assert res["drift"] is False
            assert res["ok"] is True


# ------------------------------------------------------------ 6. Composable Subcircuit IR & Pinmux
class TestComposableSynthesis:
    def test_circuit_graph_erc_and_spec_compilation(self):
        from fluxpcb.synthesis import (
            CircuitGraph, PortSpec, SubcircuitBlock,
            block_buck_3v3, block_can_transceiver, block_i2c_baro,
            block_mcu, block_spi_imu, block_usb_c_power,
        )

        g = CircuitGraph("custom-fc", layers=6, size_mm=(45.0, 45.0))
        g.add_block(block_usb_c_power("J_USB"))
        g.add_block(block_buck_3v3("U_BUCK", max_a=2.0))
        g.add_block(block_mcu("stm32h7", "U1"))
        g.add_block(block_spi_imu("U_IMU", "SPI1"))
        g.add_block(block_i2c_baro("U_BARO", "I2C1"))
        g.add_block(block_can_transceiver("U_CAN1", 1))
        g.connect("J_USB", "VBUS", "U_BUCK", "VIN")
        g.connect("U_BUCK", "VOUT", "U1", "VDD")
        g.connect("U_BUCK", "VOUT", "U_IMU", "VDD")
        g.connect("U_BUCK", "VOUT", "U_BARO", "VDD")
        g.connect("U_BUCK", "VOUT", "U_CAN1", "VDD")
        g.connect("J_USB", "USB_DP_DM", "U1", "USB")
        g.connect("U1", "SPI1", "U_IMU", "SPI")
        g.connect("U1", "I2C1", "U_BARO", "I2C")
        g.connect("U1", "CAN1", "U_CAN1", "CAN_TTL")

        erc1 = g.validate()
        assert erc1["ok"] is True
        assert any("pull-up" in w for w in erc1["warnings"])

        g.add_pullups("I2C1_SCL", "I2C1_SDA")
        erc2 = g.validate()
        assert erc2["ok"] is True and not erc2["warnings"]

        spec = g.compile_spec(pinmap={"SPI1_SCK": "PA5"})
        assert spec["constraints"]["family"] == "composable"
        assert spec["constraints"]["mcu"] == "stm32h7"
        assert any(i.get("differential") and i.get("impedance_ohm") == 90.0 for i in spec["interfaces"])

        # Voltage mismatch must be caught!
        g_bad = CircuitGraph("bad-volt")
        g_bad.add_block(block_usb_c_power("J_USB"))
        g_bad.add_block(block_mcu("rp2040", "U1"))
        g_bad.connect("J_USB", "VBUS", "U1", "VDD")  # 5V -> 3.3V!
        erc_bad = g_bad.validate()
        assert erc_bad["ok"] is False
        assert any("voltage domain mismatch" in e for e in erc_bad["errors"])

    def test_pinmux_eviction_and_spatial_minimization(self):
        from fluxpcb.synthesis import solve_pinmux
        caps = {
            "PA0": {"UART1_TX", "SPI1_SCK"},
            "PA1": {"UART1_TX"},
            "PA2": {"SPI1_MOSI", "I2C1_SCL"},
            "PA3": {"I2C1_SCL"},
        }
        res = solve_pinmux(
            caps,
            [("S_SPI_SCK", "SPI1_SCK"), ("S_UART_TX", "UART1_TX"),
             ("S_SPI_MOSI", "SPI1_MOSI"), ("S_I2C_SCL", "I2C1_SCL")],
        )
        assert res["ok"] is True
        assert res["assignment"] == {
            "S_I2C_SCL": "PA3",
            "S_SPI_MOSI": "PA2",
            "S_SPI_SCK": "PA0",
            "S_UART_TX": "PA1",
        }


# ------------------------------------------------------------ 7. Multi-MCU Firmware
class TestMultiMcuFirmware:
    def test_render_main_c_dispatches_by_mcu_family(self):
        from fluxpcb.stages.firmware_gen import _render_main_c
        h7 = _render_main_c("stm32h7", "my-fc")
        assert "stm32h7xx_hal.h" in h7 and "driver/gpio.h" not in h7
        rp = _render_main_c("rp2040", "my-pico")
        assert "pico/stdlib.h" in rp and "driver/gpio.h" not in rp
        esp = _render_main_c("esp32s31", "my-esp")
        assert "driver/gpio.h" in esp


# ------------------------------------------------------------ 8. MCP Server & EM Adapters
class TestExpandedMcpAndEm:
    def test_mcp_exposes_engineering_tools_and_ping(self):
        from fluxpcb.tools.builtins import builtins
        from fluxpcb.tools.mcp_server import serve

        reg = builtins()
        req = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "drop_tier_advice",
                "arguments": {"measured": {"track_width": 0.10, "clearance": 0.10}},
            }}) + "\n"
        )
        out = io.StringIO()
        serve(reg, stdin=io.StringIO(req), stdout=out)
        lines = [json.loads(x) for x in out.getvalue().strip().splitlines()]
        assert lines[0]["result"] == {}
        names = {t["name"] for t in lines[1]["result"]["tools"]}
        assert {"probe_toolchain", "compile_spec", "route_board", "certify_board",
                "inspect_mfg", "drop_tier_advice", "plan_placement", "phys_audit"} <= names
        assert not lines[2]["result"]["isError"]

    def test_em_adapters_use_real_spec_dimensions(self, tmp_path):
        import yaml
        from fluxpcb.tools import em_adapters
        (tmp_path / "spec.yaml").write_text(
            yaml.safe_dump({
                "project": "custom-board",
                "constraints": {"size_mm": [88.0, 42.0], "er": 3.8},
                "interfaces": [{"name": "usb", "high_speed": True, "h_mm": 0.15, "w_mm": 0.25}],
            }),
            encoding="utf-8",
        )
        cases = em_adapters.generate_cases(tmp_path)
        assert len(cases) == 4
        assert (tmp_path / "sim" / "em_cases" / "plane_cavity.xml").exists()
        res_src = (tmp_path / "sim" / "em_cases" / "resonance_sweep.py").read_text(encoding="utf-8")
        assert "88.0" in res_src and "42.0" in res_src
        rc_src = (tmp_path / "sim" / "em_cases" / "return_current.py").read_text(encoding="utf-8")
        assert "0.15" in rc_src and "0.25" in rc_src


# ------------------------------------------------------------ 9. H7 Flight Controller E2E Regressions
class TestH7DogfoodingRegressions:
    def test_one_liner_h7_prompt_and_rich_spec(self):
        from fluxpcb.one_liner import build_project_spec, synthesize

        r = synthesize("绘制H7飞控")
        assert r["ok"] is True
        assert r["family"] == "fc-full"
        assert r["slots"]["mcu"] == "h743"

        proj = build_project_spec("h7-fc-e2e", "绘制H7飞控", r)
        assert proj["constraints"]["family"] == "fc-full"
        assert proj["constraints"]["layers"] == 6
        rails = {x["name"]: x for x in proj["power"]["rails"]}
        assert "3V3" in rails and rails["3V3"]["source_ref"] == "U7"
        assert "5V" in rails and rails["5V"]["source_ref"] == "D2"
        itfs = {x["name"]: x for x in proj["interfaces"]}
        assert itfs["usb"]["differential"] is True and itfs["usb"]["impedance_ohm"] == 90
        assert itfs["can1"]["differential"] is True and itfs["can1"]["impedance_ohm"] == 120
        assert itfs["can2"]["differential"] is True and itfs["can2"]["impedance_ohm"] == 120

        # PX4 without MCU must still honestly ask for clarification
        r_px4 = synthesize("做个PX4飞控")
        assert r_px4["ok"] is False
        assert any("mcu" in q for q in r_px4["clarification_needed"])

    def test_pcb_write_emits_strict_6l_kicad_pro_and_clean_stackup(self, tmp_path):
        from fluxpcb.kicadgen.pcb import Board, write

        b = Board("test-6l", 50.0, 50.0, ["GND", "3V3", "5V"], n_layers=6)
        out = tmp_path / "test6l.kicad_pcb"
        write(b, out)
        pro = out.with_suffix(".kicad_pro")
        assert pro.exists()
        data = json.loads(pro.read_text(encoding="utf-8"))
        ds = data["board"]["design_settings"]
        assert ds["rules"]["min_clearance"] == 0.127
        assert ds["rules"]["min_via_diameter"] == 0.4
        assert ds["rules"]["min_through_hole_diameter"] == 0.2
        assert ds["rule_severities"]["unconnected_items"] == "error"
        assert ds["rule_severities"]["hole_clearance"] == "error"

        pcb_txt = out.read_text(encoding="utf-8")
        assert '(1 "In1.Cu" power "ground_copper")' in pcb_txt
        assert '(2 "In2.Cu" signal "inner_signal_2")' in pcb_txt
        assert '(3 "In3.Cu" signal "inner_signal_3")' in pcb_txt
        assert '(4 "In4.Cu" power "power_copper")' in pcb_txt

    def test_icm42688_courtyard_has_no_degenerate_zero_length_lines(self):
        import re
        repo_root = Path(__file__).resolve().parent.parent.parent
        for rel in ("reference/fculib/ICM-42688-P.kicad_mod",
                    "reference/fculib_v8/ICM-42688-P.kicad_mod"):
            p = repo_root / rel
            if not p.exists():
                continue
            txt = p.read_text(encoding="utf-8")
            degen = re.findall(r'\(fp_line \(start ([^)]+)\) \(end \1\)[^\n]*\n[^\n]*CrtYd', txt)
            assert not degen, f"{rel} still has degenerate CrtYd lines"

    def test_fcfull_schematic_footprints_and_usbc_shield_pin(self):
        from fluxpcb.kicadgen import fcfull

        sch = fcfull.schematic()
        assert len(sch.instances) >= 30
        missing_fp = [inst.designator for inst, _ in sch.instances if not inst.footprint]
        assert not missing_fp, f"symbols missing footprints: {missing_fp}"
        j10 = next(inst for inst, _ in sch.instances if inst.designator == "J10")
        assert j10.pin_nets.get("SH") == "GND"
        assert "S1" not in j10.pin_nets

    def test_power_drop_path_handles_fdm_sink_dicts_gracefully(self):
        from fluxpcb.kernels import derive

        st = {
            "items": [
                {"id": "p_src", "net": "3V3", "ref": "U7", "layers": ["F.Cu"],
                 "shape": {"kind": "circle", "cx": 0, "cy": 0, "r": 300_000}},
                {"id": "t1", "net": "3V3", "layers": ["F.Cu"],
                 "shape": {"kind": "seg", "x1": 0, "y1": 0, "x2": 10_000_000, "y2": 0, "w": 400_000}},
                {"id": "p_snk", "net": "3V3", "ref": "U1", "layers": ["F.Cu"],
                 "shape": {"kind": "circle", "cx": 10_000_000, "cy": 0, "r": 300_000}},
            ],
            "netPads": {"3V3": ["p_src", "p_snk"]},
        }
        res = derive.power_drop_path(
            st, "3V3", current_a=0.5, v_rail=3.3,
            sinks=[{"x": 25.0, "y": 25.0, "weight": 1.0}],
            source_ref="U7", sink_refs=["U1"],
        )
        assert res["status"] == "derived"
        assert res["measured"] > 0 and res["measured"] < 50.0


# ------------------------------------------------------------ 10. Front-End EE, BOM-PCB SSOT & Rev A Tape-Out Overhaul
class TestFrontEndEEAndTapeOutOverhaul:
    def test_circuit_completeness_catches_missing_support_passives(self, tmp_path):
        from fluxpcb.gates import run_gate
        from fluxpcb.models import GateStatus

        # Minimal synthetic PCB with broken crystal, floating USB-C CC, I2C without pull-ups, 0 decaps
        pcb = tmp_path / "pcb" / "board" / "broken.kicad_pcb"
        pcb.parent.mkdir(parents=True)
        pcb.write_text(
            '(kicad_pcb (version 20240108)\n'
            '  (footprint "Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12"\n'
            '    (property "Reference" "J1") (property "Value" "USB-C")\n'
            '    (pad "A4" smd rect (net 1 "5V"))\n'
            '    (pad "A5" smd rect (net 0 ""))\n'
            '    (pad "B5" smd rect (net 0 ""))\n'
            '    (pad "A6" smd rect (net 2 "USB_DP")))\n'
            '  (footprint "Crystal:Crystal_SMD_5032-2Pin_5.0x3.2mm"\n'
            '    (property "Reference" "Y1") (property "Value" "24MHz")\n'
            '    (pad "1" smd rect (net 3 "OSC_IN"))\n'
            '    (pad "2" smd rect (net 4 "GND")))\n'
            '  (footprint "Package_TO_SOT_Smd:SOT-23-5"\n'
            '    (property "Reference" "U7") (property "Value" "AP2112K")\n'
            '    (pad "1" smd rect (net 1 "5V"))\n'
            '    (pad "2" smd rect (net 4 "GND"))\n'
            '    (pad "5" smd rect (net 5 "3V3")))\n'
            '  (footprint "flux:MCU"\n'
            '    (property "Reference" "U1") (property "Value" "MCU")\n'
            '    (pad "1" smd rect (net 5 "3V3"))\n'
            '    (pad "2" smd rect (net 4 "GND"))\n'
            '    (pad "3" smd rect (net 6 "I2C1_SCL"))\n'
            '    (pad "4" smd rect (net 7 "I2C1_SDA"))\n'
            '    (pad "5" smd rect (net 8 "BOOT0"))\n'
            '    (pad "6" smd rect (net 9 "NRST"))\n'
            '    (pad "7" smd rect (net 10 "CAN1_H"))\n'
            '    (pad "8" smd rect (net 11 "CAN1_L")))\n'
            ')\n',
            encoding="utf-8",
        )
        r = run_gate("circuit_completeness", tmp_path, [])
        assert r.status == GateStatus.FAIL
        issues = "\n".join(f["issue"] for f in r.findings)
        assert "CC1" in issues and "CC2" in issues
        assert "无源晶振 Y1" in issues
        assert "I2C1_SCL" in issues and "I2C1_SDA" in issues
        assert "去耦电容" in issues
        assert "BOOT0" in issues and "NRST" in issues
        assert "CAN1" in issues

    def test_bom_pcb_consistency_catches_pitch_mismatch(self, tmp_path):
        from fluxpcb.gates import run_gate
        from fluxpcb.models import GateStatus

        pcb = tmp_path / "pcb" / "board" / "mismatch.kicad_pcb"
        pcb.parent.mkdir(parents=True)
        pcb.write_text(
            '(kicad_pcb (version 20240108)\n'
            '  (footprint "Connector_PinHeader_1.27mm:PinHeader_1x04_P1.27mm_Vertical"\n'
            '    (property "Reference" "J4") (property "Value" "UART"))\n'
            '  (footprint "MountingHole:MountingHole_3.2mm_M3"\n'
            '    (property "Reference" "H1") (property "Value" "M3"))\n'
            ')\n',
            encoding="utf-8",
        )
        bom = [{
            "ref": "J4",
            "mpn": "HDR-4",
            "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
        }]
        (tmp_path / "bom.json").write_text(json.dumps(bom), encoding="utf-8")
        r = run_gate("bom_pcb_consistency", tmp_path, [])
        assert r.status == GateStatus.FAIL
        assert any("封装错配 J4" in f["issue"] for f in r.findings)

        # Fixing BOM footprint -> PASS (and non-BOM H1 mechanical hole is allowed)
        bom[0]["footprint"] = "Connector_PinHeader_1.27mm:PinHeader_1x04_P1.27mm_Vertical"
        (tmp_path / "bom.json").write_text(json.dumps(bom), encoding="utf-8")
        r2 = run_gate("bom_pcb_consistency", tmp_path, [])
        assert r2.status == GateStatus.PASS

    def test_emc_precompliance_fails_honestly_on_zero_decaps(self, tmp_path):
        import yaml
        from fluxpcb.gates import run_gate
        from fluxpcb.models import GateStatus

        sim = tmp_path / "sim"
        sim.mkdir()
        (sim / "pdn_input.yaml").write_text(
            yaml.safe_dump({
                "rails": [{
                    "name": "3V3", "v": 3.3, "max_transient_a": 1.0,
                    "ripple_pct": 3.0, "decaps": [], "decap_source": "pcb_netlist",
                }],
                "return_path_checks": [],
            }),
            encoding="utf-8",
        )
        r = run_gate("emc_precompliance", tmp_path, [])
        assert r.status == GateStatus.FAIL
        assert any("0 颗去耦电容" in f["issue"] for f in r.findings)

    def test_fp_lint_catches_degenerate_courtyard_and_passes_reference_dir(self, tmp_path):
        from fluxpcb.kicadgen.fp_lint import lint_directory, lint_footprint_file

        bad = tmp_path / "bad.kicad_mod"
        bad.write_text(
            '(footprint "bad"\n'
            '  (fp_line (start 1 1) (end 1 1) (layer "F.CrtYd"))\n'
            '  (pad "1" smd rect (at 0 0) (size 0 0.5))\n'
            ')\n',
            encoding="utf-8",
        )
        res = lint_footprint_file(bad)
        assert res["ok"] is False
        assert any("degenerate zero-length" in e for e in res["errors"])
        assert any("non-positive size" in e for e in res["errors"])

        repo_root = Path(__file__).resolve().parent.parent.parent
        rep = lint_directory(repo_root / "reference")
        assert rep["ok"] is True, f"broken .kicad_mod in reference/: {rep['failures']}"

    def test_production_mode_blocks_manual_lcsc_parts(self, tmp_path):
        from fluxpcb.gates import run_gate
        from fluxpcb.models import GateStatus

        bom = [
            {"ref": "U7", "mpn": "AP2112K-3.3", "lcsc": "C51118", "verified": True},
            {"ref": "U1", "mpn": "STM32H743", "lcsc": "", "verified": False,
             "verify_note": "下单前核实"},
        ]
        (tmp_path / "bom.json").write_text(json.dumps(bom), encoding="utf-8")
        r_std = run_gate("bom_lcsc_verified", tmp_path, [], {"production": False})
        assert r_std.status == GateStatus.PASS
        r_prod = run_gate("bom_lcsc_verified", tmp_path, [], {"production": True})
        assert r_prod.status == GateStatus.FAIL
        assert "量产模式" in r_prod.summary

    def test_rev_a_fcfull_passes_circuit_bom_and_assembly_and_real_decaps(self, tmp_path):
        from fluxpcb import partslib
        from fluxpcb.gates import run_gate
        from fluxpcb.gates.circuit_audit import extract_real_rail_decaps
        from fluxpcb.kicadgen import fcfull
        from fluxpcb.models import GateStatus

        assert fcfull.validate_placement() == []
        roles = partslib.fc_roles({})
        bom = []
        for need in roles:
            part = partslib.select(need["role"], need.get("value"))
            for ref in need["refs"]:
                bom.append({
                    "ref": ref, "role": need["role"], "mpn": part.mpn,
                    "value": part.value, "package": part.package,
                    "footprint": part.footprint, "lcsc": part.lcsc,
                    "verified": part.verified,
                })
        (tmp_path / "bom.json").write_text(json.dumps(bom), encoding="utf-8")
        pcb = fcfull.write_board(tmp_path)
        sch = fcfull.schematic()

        # Verify Y1 OSC_OUT fix + J10 CC1/CC2 + 4x M3 mounting holes
        y1 = next(inst for inst, _ in sch.instances if inst.designator == "Y1")
        assert y1.pin_nets == {"1": "OSC_IN", "2": "OSC_OUT"}
        j10 = next(inst for inst, _ in sch.instances if inst.designator == "J10")
        assert j10.pin_nets.get("A5") == "USB_CC1" and j10.pin_nets.get("B5") == "USB_CC2"
        pl = fcfull.placement()
        assert {"H1", "H2", "H3", "H4"} <= set(pl)

        # Gates pass cleanly on Rev A
        assert run_gate("circuit_completeness", tmp_path, []).status == GateStatus.PASS
        assert run_gate("bom_pcb_consistency", tmp_path, []).status == GateStatus.PASS

        # Real decoupling bank extracted directly from PCB netlist (Rev B dual-LDO)
        decaps = extract_real_rail_decaps(tmp_path)
        assert len(decaps.get("3V3", [])) >= 10
        assert len(decaps.get("3V3_SENS", [])) >= 4
        assert len(decaps.get("5V", [])) >= 2
        assert len(decaps.get("VDDA", [])) >= 1
        assert len(decaps.get("VCAP", [])) >= 2
        assert pcb.exists()

    def test_cpl_mm_validator_jlc_cpl_and_assembly_smt_classification(self, tmp_path):
        from fluxpcb import partslib
        from fluxpcb.mfg import assembly as mfg_asm
        from fluxpcb.mfg.gerber import check_pos_units_mm, write_jlc_cpl

        # Inch-exported positions.csv must be flagged by check_pos_units_mm
        inch_csv = tmp_path / "pos_in.csv"
        inch_csv.write_text(
            'Ref,Val,Package,PosX,PosY,Rot,Side\n'
            '"C1","18pF","0603",0.20,-0.20,0.0,top\n'
            '"C2","18pF","0603",1.80,-1.70,0.0,top\n',
            encoding="utf-8",
        )
        chk_in = check_pos_units_mm(str(inch_csv), 50.0, 50.0)
        assert chk_in["ok"] is False and chk_in["likely_inches"] is True

        # Millimeter positions.csv passes and converts cleanly to JLC SMT CPL
        mm_csv = tmp_path / "pos_mm.csv"
        mm_csv.write_text(
            'Ref,Val,Package,PosX,PosY,Rot,Side\n'
            '"C1","18pF","0603",5.0,-5.0,90.0,top\n'
            '"U1","H743","BGA",45.0,-42.0,0.0,bottom\n',
            encoding="utf-8",
        )
        chk_mm = check_pos_units_mm(str(mm_csv), 50.0, 50.0)
        assert chk_mm["ok"] is True and chk_mm["likely_inches"] is False

        jlc_csv = tmp_path / "jlc_cpl.csv"
        out = write_jlc_cpl(str(mm_csv), str(jlc_csv))
        assert out is not None and jlc_csv.exists()
        txt = jlc_csv.read_text(encoding="utf-8")
        assert "Designator,Mid X,Mid Y,Layer,Rotation" in txt
        assert "5.0000mm" in txt and "Top" in txt and "Bottom" in txt

        # Every Rev B BOM part (including LGA IMUs, crystals, USB-C, microSD, SOD-123)
        # must classify as smt or tht with ZERO unknown parts!
        bom = []
        for need in partslib.fc_roles({}):
            part = partslib.select(need["role"], need.get("value"))
            for ref in need["refs"]:
                bom.append({
                    "ref": ref, "role": need["role"], "mpn": part.mpn,
                    "value": part.value, "package": part.package,
                    "footprint": part.footprint,
                })
        cls = mfg_asm.classify(bom)
        assert cls["unknown"] == [], f"unclassified BOM refs: {cls['unknown']}"
        assert {"U1", "U2", "U3", "U4", "U5", "U6", "U7", "U10", "D2", "D3", "Y1", "Y2", "J10", "J17"} <= set(cls["smt"])

    def test_silicon_level_circuit_audit_catches_orphan_nets_backfeed_and_sensor_pins(self, tmp_path):
        from fluxpcb.gates import run_gate
        from fluxpcb.models import GateStatus

        pcb = tmp_path / "pcb" / "board" / "silicon_flaws.kicad_pcb"
        pcb.parent.mkdir(parents=True)
        pwm_pads = "\n".join(
            f'    (pad "{i}" thru_hole circle (net 1 "5V"))' for i in range(1, 9)
        ) + "\n" + "\n".join(
            f'    (pad "{i}" thru_hole circle (net 2 "GND"))' for i in range(9, 17)
        )
        pcb.write_text(
            '(kicad_pcb (version 20240108)\n'
            '  (footprint "Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12"\n'
            '    (property "Reference" "J10") (property "Value" "USB-C")\n'
            '    (pad "A4" smd rect (net 1 "5V"))\n'
            '    (pad "A5" smd rect (net 3 "CC1")) (pad "B5" smd rect (net 4 "CC2")))\n'
            '  (footprint "Resistor_SMD:R_0603_1608Metric"\n'
            '    (property "Reference" "R2") (property "Value" "5.1k")\n'
            '    (pad "1" smd rect (net 3 "CC1")) (pad "2" smd rect (net 2 "GND")))\n'
            '  (footprint "Resistor_SMD:R_0603_1608Metric"\n'
            '    (property "Reference" "R3") (property "Value" "5.1k")\n'
            '    (pad "1" smd rect (net 4 "CC2")) (pad "2" smd rect (net 2 "GND")))\n'
            '  (footprint "flux:HDR_3x08_P2.54"\n'
            '    (property "Reference" "J11") (property "Value" "PWM")\n'
            f'{pwm_pads})\n'
            '  (footprint "flux:BMI088"\n'
            '    (property "Reference" "U2") (property "Value" "BMI088")\n'
            '    (pad "3" smd rect (net 5 "3V3")) (pad "4" smd rect (net 2 "GND"))\n'
            '    (pad "5" smd rect (net 6 "IMU1_CS2"))\n'
            '    (pad "16" smd rect (net 7 "IMU1_INT")))\n'
            '  (footprint "flux:IST8310"\n'
            '    (property "Reference" "U6") (property "Value" "IST8310")\n'
            '    (pad "2" smd rect (net 5 "3V3")) (pad "9" smd rect (net 2 "GND")))\n'
            ')\n',
            encoding="utf-8",
        )
        r = run_gate("circuit_completeness", tmp_path, [])
        assert r.status == GateStatus.FAIL
        issues = "\n".join(f["issue"] for f in r.findings)
        assert "单脚孤立信号网 IMU1_INT" in issues
        assert "防倒灌二极管/ORing" in issues
        assert "Pin10(SDO2) 悬空" in issues
        assert "Pin5(CAD0)/Pin6(CAD1) 悬空" in issues
        assert "Pin10(C1) 缺少对地电容" in issues

    def test_rev_b_h743_mcu_ball_nets_cover_pdr_on_vdda_and_all_5_sensor_ints(self):
        from fluxpcb.kicadgen import fcfull

        bn = fcfull.mcu_ball_nets()
        assert bn.get("E7") == "3V3"          # PDR_ON strapped high
        assert bn.get("L1") == "VDDA"         # Analog VDDA filtered
        assert bn.get("M1") == "VDDA"         # VREF+ filtered
        vals = set(bn.values())
        for sig in ("IMU1_INT", "IMU2_INT1", "BARO1_INT", "BARO2_INT", "MAG_INT"):
            assert sig in vals, f"sensor interrupt {sig} not wired to MCU GPIO"

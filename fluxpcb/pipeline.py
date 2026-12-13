#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pipeline — Complete 12-component routing pipeline.

All 12 components connected:
  1. MetaDevLoop (diagnose→evolve→select)          — after routing
  2. MetaMetaLoop (harness self-improvement)       — after routing
  3. DevRouteLoop (route→verify→repair)            — CORE LOOP
  4. PCBDesignAgent (stackup/placement/routing)    — before routing
  5. CommRuntime (state binding)                   — spine
  6. SubagentTeam (classification + ordering)      — inside DevRouteLoop
  7. DispatchRuntime (LLM+rules)                   — inside DevRouteLoop
  8. FeedbackRuntime (feedback + repair)           — inside DevRouteLoop
  9. Router (NCER + fallbacks)                     — inside DevRouteLoop
  10. VerifierSuite (PI/SI/Thermal/SPICE/EMC)      — inside DevRouteLoop
  11. ManufacturingInspector (DFM + fab)           — after routing
  12. GroundingMap (visualization)                 — final output

Usage:
    from fluxpcb.pipeline import RoutePipeline
    result = RoutePipeline().route(board_path, timeout_s=300)
"""
from __future__ import annotations

import os
import sys
import time
from typing import Any, Optional

from .contracts import (
    BoardDesignPlan,
    BoardState,
    DispatchPlan,
    ManufacturingReport,
    NetTask,
    RouteResult,
    Trajectory,
    VerificationReport,
)


class RoutePipeline:
    """Complete 12-component routing pipeline."""

    def __init__(self, config: Optional[dict] = None):
        """Initialize the pipeline.

        Args:
            config: Optional configuration dict
        """
        self.config = config or {}
        self.comm = None
        self.subagents = None
        self.dispatch = None
        self.router = None
        self.verifiers = None
        self.feedback = None
        self.design_agent = None
        self.dev_loop = None
        self.meta_loop = None
        self.meta_meta = None
        self.mfg_inspector = None
        self.grounding = None
        self._active_components = set()
        self._initialize_components()

    def _initialize_components(self):
        """Initialize all 12 components."""
        # Component 5: Communication runtime
        from .runtime.comm import CommRuntime
        self.comm = CommRuntime()
        self._active_components.add(5)

        # Component 6: Subagents
        from .subagents.team import SubagentTeam
        self.subagents = SubagentTeam()
        self._active_components.add(6)

        # Component 7: Dispatch runtime
        from .dispatch.dispatcher import DispatchRuntime
        self.dispatch = DispatchRuntime(comm=self.comm)
        self._active_components.add(7)

        # Component 8: Feedback runtime
        from .feedback.feedback_runtime import FeedbackRuntime
        self.feedback = FeedbackRuntime(comm=self.comm)
        self._active_components.add(8)

        # Component 10: Verifiers (with repair operators + formal domain kernel bridge)
        from .verifiers.suite import DomainKernelVerifier, VerifierSuite
        from .verifiers.power_integrity import PowerIntegrityVerifier
        from .verifiers.signal_integrity import SignalIntegrityVerifier
        from .verifiers.thermal import ThermalVerifier
        from .verifiers.spice import SpiceVerifier
        from .verifiers.emc import EMCVerifier
        self.verifiers = VerifierSuite([
            PowerIntegrityVerifier(),
            SignalIntegrityVerifier(),
            ThermalVerifier(),
            SpiceVerifier(),
            EMCVerifier(),
            DomainKernelVerifier(),
        ], comm=self.comm)
        self._active_components.add(10)

    def get_component_status(self) -> dict:
        """Get the status of all 12 components.

        Returns:
            dict mapping component number to status
        """
        from .meta.devloop import MetaDevLoop
        from .meta.meta_loop import MetaMetaLoop
        from .devloop.route_loop import DevRouteLoop
        from .design_agent.pcb_design_agent import PCBDesignAgent
        from .mfg.inspector import ManufacturingInspector
        from .viz.grounding_map import GroundingMap

        return {
            1: 'connected' if self.meta_loop is not None else 'available',
            2: 'connected' if self.meta_meta is not None else 'available',
            3: 'connected' if self.dev_loop is not None else 'available',
            4: 'connected' if self.design_agent is not None else 'available',
            5: 'connected' if self.comm is not None else 'missing',
            6: 'connected' if self.subagents is not None else 'missing',
            7: 'connected' if self.dispatch is not None else 'missing',
            8: 'connected' if self.feedback is not None else 'missing',
            9: 'connected' if self.router is not None else 'available',
            10: 'connected' if self.verifiers is not None else 'missing',
            11: 'connected' if self.mfg_inspector is not None else 'available',
            12: 'connected' if self.grounding is not None else 'available',
        }

    def route(self, board_path: str, timeout_s: int = 300) -> dict:
        """Route a board using the complete 12-component pipeline.

        Args:
            board_path: Path to .kicad_pcb file
            timeout_s: Timeout in seconds

        Returns:
            dict with routing results
        """
        t0 = time.time()

        # Load board
        import pcbnew
        b = pcbnew.LoadBoard(board_path)
        if b is None:
            return {'error': 'Failed to load board', 'completionPct': 0.0}

        b.BuildConnectivity()

        # Component 5: Bind state
        binding = self.comm.bind_state(b)
        fingerprint = binding.fingerprint

        # Collect copper stack and map each pad's true layer index (not hardcoded 0)
        lids = list(b.GetEnabledLayers().CuStack())
        lid_to_idx = {lid: idx for idx, lid in enumerate(lids)}
        net_pads = {}
        for fp in b.GetFootprints():
            for pad in fp.Pads():
                nc = pad.GetNetCode()
                if nc == 0:
                    continue
                nn = pad.GetNetname()
                if nn not in net_pads:
                    net_pads[nn] = []
                p = pad.GetPosition()
                pad_lid = pad.GetLayer()
                layer_idx = lid_to_idx.get(pad_lid, 0)
                if pad_lid not in lid_to_idx:
                    for lid_cand in lids:
                        if pad.IsOnLayer(lid_cand):
                            layer_idx = lid_to_idx[lid_cand]
                            break
                net_pads[nn].append((p.x / 1e6, p.y / 1e6, layer_idx))

        # Auto-discover spec.yaml beside the board if caller did not pass spec
        spec_dict = self.config.get('spec') or {}
        if not spec_dict and board_path:
            from pathlib import Path
            bp = Path(board_path)
            for cand_dir in (bp.parent, bp.parent.parent, bp.parent.parent.parent):
                sf = cand_dir / 'spec.yaml'
                if sf.exists():
                    try:
                        import yaml as _yaml
                        spec_dict = _yaml.safe_load(sf.read_text(encoding='utf-8')) or {}
                    except Exception:
                        spec_dict = {}
                    break

        # Create board state (carry spec in stackup metadata for Component 10 domain kernels)
        board_state = BoardState(
            board=b,
            fingerprint=fingerprint,
            net_pads=net_pads,
            stackup={'spec': spec_dict, 'copper_layers': len(lids)},
            board_path=board_path,
        )

        # Component 4: Design agent (stackup/placement/routing plan)
        from .design_agent.pcb_design_agent import PCBDesignAgent
        self.design_agent = PCBDesignAgent(spec_dict, board_state)
        design_plan = self.design_agent.plan()
        self._active_components.add(4)

        # Wire Component 4 lowered NetClassRules (diff pairs + power widths) into Component 7
        if self.dispatch is not None:
            self.dispatch.rules = design_plan.net_class_rules

        # Component 9: Router (unified wrapper with route(tasks, plans, guide) interface)
        from pathlib import Path
        kg_dir = str(Path(__file__).resolve().parent / 'kicadgen')
        if kg_dir not in sys.path:
            sys.path.insert(0, kg_dir)

        from .router.unified import Router, RouterConfig
        engine = self.config.get('engine', 'auto')
        rcfg = RouterConfig(
            timeout_s=timeout_s,
            engine=engine,
            allow_vippo=bool(self.config.get('allow_vippo', False)),
            pf_mode=str(self.config.get('pf_mode', 'keep')),
            pf_max_iters=int(self.config.get('pf_max_iters', 24)),
            rules=self.config.get('rules'),
        )
        self.router = Router(b, lids, rcfg)
        self._active_components.add(9)

        # Component 3: DevRouteLoop (CORE: route→verify→repair)
        from .devloop.route_loop import DevRouteLoop
        self.dev_loop = DevRouteLoop(
            board_state=board_state,
            design_plan=design_plan,
            comm=self.comm,
            subagents=self.subagents,
            dispatch=self.dispatch,
            router=self.router,
            verifiers=self.verifiers,
            feedback=self.feedback,
        )
        self._active_components.add(3)

        # Run the dev loop (route→verify→repair until convergence)
        max_iter = int(self.config.get('max_iter', 5))
        dev_result = self.dev_loop.run(max_iter=max_iter)

        # Extract routing results
        total_expected = sum(max(0, len(pads)-1) for pads in net_pads.values() if len(pads) >= 2)
        if dev_result.route_result:
            rr = dev_result.route_result
            if rr.metrics.get('engine') == 'pathfinder':
                unconnected = int(rr.opens)
                completion_pct = float(rr.completion_pct)
                routed_pairs = max(0, total_expected - unconnected)
            else:
                routed_pairs = len(rr.routed)
                unconnected = max(0, total_expected - routed_pairs)
                completion_pct = 100.0 * routed_pairs / total_expected if total_expected > 0 else 0.0
            result_dict = {
                'routed_pairs': routed_pairs,
                'opens': unconnected,
                'vias': rr.vias,
                'completion_pct': completion_pct,
                'metrics': rr.metrics,
            }
        else:
            # Fallback: run NCER directly if dev loop produced nothing
            from .router.ncer import NCERRouter as _NCER
            _ncer = _NCER(b, lids)
            result_dict = _ncer.run(net_pads, timeout_s)
            routed_pairs = result_dict.get('routed_pairs', 0)
            unconnected = max(0, total_expected - routed_pairs)
            completion_pct = 100.0 * routed_pairs / total_expected if total_expected > 0 else 0.0

        # Fill copper zones & save routed board BEFORE final verification and
        # manufacturing inspection, preserving companion .kicad_pro/.kicad_dru
        # rules so KiCad DRC and disk-reading verifiers judge the real copper
        # against the board's true process rules (not KiCad's bare defaults).
        active_board = board_state.board if board_state.board is not None else b
        output_path = self.config.get('output_path') or board_path.replace('.kicad_pcb', '_routed.kicad_pcb')
        try:
            import shutil as _shutil
            from pathlib import Path as _Path
            from . import repair_drc as _rdrc

            src_p, dst_p = _Path(board_path), _Path(output_path)
            if src_p.resolve() != dst_p.resolve():
                for suf in ('.kicad_pro', '.kicad_dru'):
                    src_side = src_p.with_suffix(suf)
                    dst_side = dst_p.with_suffix(suf)
                    if src_side.exists() and not dst_side.exists():
                        _shutil.copy2(src_side, dst_side)

            if active_board.GetAreaCount() > 0:
                try:
                    pcbnew.ZONE_FILLER(active_board).Fill(active_board.Zones())
                except Exception:
                    pass
            # Clean silkscreen references (avoid pad overlap, ref overlap, edge clipping)
            try:
                from .kicadgen.silk_cleanup import cleanup_silkscreen as _clean_silk
                _clean_silk(active_board)
            except Exception:
                pass
            # Re-measure real post-zone-fill ratsnest opens via kernel.state
            try:
                from .kernel.state import unconnected_count as _unconn_cnt
                post_fill_opens = _unconn_cnt(active_board)
                if post_fill_opens < unconnected:
                    unconnected = post_fill_opens
                    routed_pairs = max(0, total_expected - unconnected)
                    completion_pct = (
                        100.0 if total_expected == 0
                        else round(100.0 * routed_pairs / total_expected, 2)
                    )
            except Exception:
                active_board.BuildConnectivity()

            _rdrc.save_preserving_project(active_board, output_path)
            # Transactionally trim any DRC-reported dangling tracks/vias
            try:
                trim_res = _rdrc.trim_dangling_auto(output_path, rounds=6)
                if trim_res.get('removed', 0) > 0:
                    active_board = pcbnew.LoadBoard(output_path)
                    active_board.BuildConnectivity()
            except Exception:
                pass
            board_state.board = active_board
            board_state.board_path = output_path
            binding = self.comm.bind_state(active_board)
            fingerprint = binding.fingerprint
            board_state.fingerprint = fingerprint
        except Exception:
            pass

        # Component 10: Verify + repair (skill-package operators + domain kernels)
        if dev_result.verification and dev_result.converged and board_state.board_path == board_path:
            verification = dev_result.verification
        else:
            verification = self.verifiers.run_and_repair(board_state, design_plan)

        # Component 8: Feedback — observe the REAL RouteResult + VerificationReport
        obs_result = dev_result.route_result or RouteResult(
            opens=unconnected,
            shorts=int(result_dict.get('shorts', 0)),
            drc_errors=int(result_dict.get('drc_errors', 0)),
            vias=int(result_dict.get('vias', 0)),
            completion_pct=completion_pct,
            fingerprint=fingerprint,
        )
        feedback_event = self.feedback.observe(
            action={'pipeline': 'route', 'output_path': board_state.board_path,
                    'fingerprint': fingerprint.board_hash},
            result=obs_result,
            verification=verification,
        )

        # Component 11: ManufacturingInspector (real copper DFM + IPC-7351 + IPC-2221 + fab)
        from .mfg.inspector import ManufacturingInspector
        self.mfg_inspector = ManufacturingInspector()
        self._active_components.add(11)

        mfg_report = self.mfg_inspector.inspect(board_state, design_plan)

        # Component 1: MetaDevLoop (diagnose→evolve→select)
        from .meta.devloop import MetaDevLoop
        from .meta.strategy_store import StrategyStore
        try:
            self.meta_loop = MetaDevLoop(
                store=StrategyStore(),
            )
            # Hand the loop what it can read: this board's rounds as
            # packets.  Before this it was called with packets=None and
            # returned status='no_data' on every board.
            meta_result = self.meta_loop.run(
                budget_s=min(300, int(timeout_s * 0.1)),
                packets=_packets_of(dev_result))
            self._active_components.add(1)
        except Exception as e:
            meta_result = {'error': str(e)}

        # Component 2: MetaMetaLoop (harness self-improvement)
        from .meta.meta_loop import MetaMetaLoop
        try:
            self.meta_meta = MetaMetaLoop()
            # a generation it can read; the Trajectory object it used to
            # get has no as_dict and was silently dropped
            gens = []
            if isinstance(meta_result, dict) and meta_result.get('status'):
                gens.append({'results': [meta_result],
                             'proposals': meta_result.get('proposals') or [],
                             'diagnosis': meta_result.get('diagnosis') or {}})
            harness_diff = self.meta_meta.improve(gens)
            self._active_components.add(2)
        except Exception as e:
            harness_diff = {'error': str(e)}

        # Component 12: GroundingMap (visualization)
        from .viz.grounding_map import GroundingMap
        try:
            self.grounding = GroundingMap()
            grounding_data = self.grounding.build(
                route_result=dev_result.route_result,
                verification=verification,
                mfg=mfg_report,
                trajectory=dev_result.trajectory,
            )
            grounding_path = self.grounding.render(grounding_data)
            self._active_components.add(12)
        except Exception as e:
            grounding_data = {'error': str(e)}
            grounding_path = None

        elapsed = time.time() - t0

        return {
            'completionPct': completion_pct,
            'unconnected': total_expected - routed_pairs,
            'total_pairs': total_expected,
            'routed_pairs': routed_pairs,
            'vias': result_dict.get('vias', 0),
            'seconds': elapsed,
            'timedOut': elapsed > timeout_s,
            'fingerprint': fingerprint.to_dict(),
            'verification_passed': verification.passed,
            'manufacturing_passed': mfg_report.passed,
            'components_active': sorted(self._active_components),
            'components_status': self.get_component_status(),
            'dev_loop_iterations': dev_result.iterations,
            'dev_loop_converged': dev_result.converged,
            'grounding_map': grounding_path,
        }


def _packets_of(dev_result) -> list:
    """The loop's rounds as packets the meta loop can read.

    A FailurePacket wants rounds with decision/why/operators and a board
    fingerprint; `DevRouteLoop.run` now records exactly that per round in
    its trajectory events.  Returns None when there is nothing (the meta
    loop then says no_data, which is the truth).
    """
    if dev_result is None or not getattr(dev_result, 'trajectory', None):
        return None
    out = []
    for ev in dev_result.trajectory.events:
        act = (ev.action if hasattr(ev, 'action') else
               (ev.get('action') if isinstance(ev, dict) else {})) or {}
        plans = act.get('plans') or {}
        out.append({
            'board': getattr(dev_result, 'board_path', '') or '',
            'outcome': 'clean' if getattr(dev_result, 'converged', False) else 'fail',
            'rounds': [{'stage': 'route', 'mode': 'devloop',
                        'round': act.get('iteration'),
                        'decision': 'commit' if getattr(dev_result, 'converged', False)
                        else 'rollback',
                        'why': str((act.get('verification') or {}).get('passed')),
                        'operators': sorted(plans),
                        'decider': (plans.get('*') or {}).get('decider')
                        if isinstance(plans, dict) else None,
                        'board_fp': act.get('fingerprint') or ''}],
            'operator_trace': [],
            'instrument_ok': True,
            'wall_seconds': getattr(dev_result, 'seconds', None),
        })
    return out


def route_board(board_path: str, timeout_s: int = 300) -> dict:
    """Convenience function to route a board.

    Args:
        board_path: Path to .kicad_pcb file
        timeout_s: Timeout in seconds

    Returns:
        dict with routing results
    """
    pipeline = RoutePipeline()
    return pipeline.route(board_path, timeout_s)

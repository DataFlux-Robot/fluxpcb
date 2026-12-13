#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""route_loop — Dev Route Loop (Component 3).

Per-board route→verify→repair convergence loop.

Orchestrates:
  1. Component 6 (SubagentTeam) — classify + order
  2. Component 7 (DispatchRuntime) — per-net params
  3. Component 9 (Router) — route
  4. Component 10 (VerifierSuite) — verify
  5. Component 8 (FeedbackRuntime) — feedback + repair

Converges when opens==0 and shorts==0 and drc==0.

`run` orchestrates the components (tasks, dispatch plans, a router that
takes them).  A board FILE that came off any router is repaired by
`repair_board`: the same stage the benchmark runs on every cell —
transactional rounds of operator passes, then the stub trim — so a
board is repaired the same way wherever it came from.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

from ..contracts import (
    BoardDesignPlan,
    BoardState,
    DispatchPlan,
    FeedbackEvent,
    NetTask,
    RouteResult,
    Trajectory,
    VerificationReport,
)


@dataclass
class DevLoopResult:
    """Result of the dev loop."""
    route_result: Optional[RouteResult] = None
    verification: Optional[VerificationReport] = None
    trajectory: Optional[Trajectory] = None
    iterations: int = 0
    converged: bool = False
    seconds: float = 0.0


class DevRouteLoop:
    """Dev Route Loop — per-board convergence loop.

    Orchestrates route→verify→repair until convergence.
    """

    def __init__(
        self,
        board_state: BoardState,
        design_plan: BoardDesignPlan,
        comm: Any = None,
        subagents: Any = None,
        dispatch: Any = None,
        router: Any = None,
        verifiers: Any = None,
        feedback: Any = None,
    ):
        """Initialize the dev loop.

        Args:
            board_state: Board state (Component 5)
            design_plan: Design plan (Component 4)
            comm: CommRuntime (Component 5)
            subagents: SubagentTeam (Component 6)
            dispatch: DispatchRuntime (Component 7)
            router: Router (Component 9)
            verifiers: VerifierSuite (Component 10)
            feedback: FeedbackRuntime (Component 8)
        """
        self.board_state = board_state
        self.design_plan = design_plan
        self.comm = comm
        self.subagents = subagents
        self.dispatch = dispatch
        self.router = router
        self.verifiers = verifiers
        self.feedback = feedback

    def run(self, max_iter: int = 5) -> DevLoopResult:
        """Run the dev loop until convergence.

        Args:
            max_iter: Maximum iterations

        Returns:
            DevLoopResult with final state
        """
        t0 = time.time()
        result = DevLoopResult()
        trajectory = Trajectory(board_hash=self.board_state.fingerprint.board_hash)
        # Persistent per-net repair overrides carried across iterations
        # (fixes the prior bug where dispatch_plans was wiped each round).
        repair_overrides: dict[str, dict[str, Any]] = {}

        for i in range(max_iter):
            result.iterations = i + 1

            # Step 1: Classify + order (Component 6)
            classification, tasks = self.subagents.dispatch(self.board_state, self.comm)

            # Step 2: Dispatch per-net params (Component 7) + apply persistent repairs
            dispatch_plans: dict[str, DispatchPlan] = {}
            for task in tasks:
                plan = self.dispatch.dispatch(task)
                self._apply_repair_overrides(plan, repair_overrides)
                dispatch_plans[task.net] = plan

            # Step 3: Route (Component 9)
            route_result = self.router.route(
                tasks,
                dispatch_plans,
                self.design_plan.route_guide,
            )
            # Keep board_state.board synchronized if router reloaded/swapped board
            if getattr(self.router, 'board', None) is not None:
                self.board_state.board = self.router.board

            # Refresh state fingerprint AFTER routing so downstream verifiers
            # and feedback never consume a stale pre-route fingerprint.
            if self.comm is not None and self.board_state.board is not None:
                try:
                    binding = self.comm.bind_state(self.board_state.board)
                    self.board_state.fingerprint = binding.fingerprint
                    route_result.fingerprint = binding.fingerprint
                except Exception:
                    pass

            # Step 4: Verify (Component 10)
            verification = self.verifiers.run_all(self.board_state, self.design_plan)

            # Step 5: Feedback (Component 8) — with the decisions of this
            # iteration attached: who planned each net and why, what the
            # verification said, and which board state it was measured on
            fp = ''
            try:
                fp = getattr(self.comm.get_fingerprint(), 'board_hash', '') or ''
            except Exception:
                fp = getattr(self.board_state.fingerprint, 'board_hash', '') or ''
            feedback_event = self.feedback.observe(
                action={
                    'iteration': i,
                    'route': route_result,
                    'fingerprint': fp,
                    'repair_overrides': {k: dict(v) for k, v in repair_overrides.items()},
                    'classification': {k: getattr(v, 'value', str(v))
                                       for k, v in (classification or {}).items()},
                    'plans': {net: {'planner': str(getattr(p, 'planner', '')),
                                    'rationale': getattr(p, 'rationale', ''),
                                    'escape_strategy': getattr(p, 'escape_strategy', ''),
                                    'track_width': getattr(p, 'track_width', 0.0),
                                    'decider': getattr(p, 'decider', {})}
                              for net, p in (dispatch_plans or {}).items()},
                    'tasks': {t.net: {'class': getattr(t.cls, 'value', ''),
                                      'specialist': getattr(t, 'specialist', ''),
                                      'repair_operator': getattr(t, 'repair_operator', '')}
                              for t in (tasks or [])},
                    'verification': {'passed': getattr(verification, 'passed', None),
                                     'unknown': list(getattr(verification, 'unknown', []) or []),
                                     'needed_information': list(
                                         getattr(verification, 'needed_information', []) or [])},
                },
                result=route_result,
                verification=verification,
            )
            trajectory.events.append(feedback_event)

            # Always preserve the latest routing/verification result (even if not yet converged)
            result.route_result = route_result
            result.verification = verification

            # Check convergence: BOTH geometry (opens/shorts/DRC == 0) AND
            # no hard verification failure (unknown/skip do not falsely fail
            # when optional external solvers are absent, but any 'fail' blocks).
            geom_clean = (
                route_result.opens == 0 and
                route_result.shorts == 0 and
                route_result.drc_errors == 0
            )
            has_hard_verif_fail = any(
                getattr(vr, 'status', '') == 'fail'
                for vr in (getattr(verification, 'results', None) or [])
            )
            if geom_clean and not has_hard_verif_fail:
                result.converged = True
                break

            # Repair: persist feedback-guided overrides for the next iteration
            if self.feedback and (not geom_clean or has_hard_verif_fail):
                self._repair(route_result, tasks, dispatch_plans,
                             verification=verification,
                             repair_overrides=repair_overrides)

        result.trajectory = trajectory
        result.seconds = time.time() - t0

        return result

    def repair_board(self, board_path: str, drc_json: str = None,
                     rounds: int = 3, params=None, allowed_ops=None,
                     trim: bool = True) -> dict:
        """Repair a routed board file: the benchmark's repair stage.

        Zone-refilled, DRC'd, then up to `rounds` rounds in which every
        operator is judged on its own (repair_drc.repair_rounds), then
        dangling stubs taken off (repair_drc.trim_dangling).  The DRC is
        asked three times per evaluation and judged on the union
        (verifiers.txn.steady).  The board file is changed in place;
        nothing is kept that the DRC did not confirm.

        Returns {'before', 'after', 'rounds', 'trim'} — the claims as
        dicts and the two stage records — and 'clean': the board has no
        error-severity finding and no open.
        """
        import pcbnew

        from ..repair_drc import (no_assert_dialogs, repair_rounds,
                                  run_drc, save_preserving_project,
                                  trim_dangling)
        from ..verifiers.params import OperatorParams
        from ..verifiers.txn import claims_from_drc, steady

        no_assert_dialogs()
        drc_json = drc_json or board_path + '.drc.json'

        def once(path):
            b = pcbnew.LoadBoard(path)
            pcbnew.ZONE_FILLER(b).Fill(b.Zones())
            # the save must not rewrite the project: the DRC reads the
            # board's own rules from it, in another process
            save_preserving_project(b, path)
            d = run_drc(path, drc_json)
            if d.get('ok') is False:
                raise RuntimeError(d.get('error', 'DRC report not ok'))
            return claims_from_drc(d)

        evaluate = steady(once)
        before = evaluate(board_path)
        rep = repair_rounds(board_path, drc_json, evaluate, rounds=rounds,
                            params=params or OperatorParams(),
                            allowed_ops=allowed_ops, initial=before)
        stubs = (trim_dangling(board_path, drc_json, evaluate, initial=rep.last)
                 if trim else None)
        after = evaluate(board_path)
        return {'before': before.as_dict(), 'after': after.as_dict(),
                'rounds': rep.as_dict(), 'trim': stubs,
                'clean': after.total == 0 and after.rule_congruent}

    def _apply_repair_overrides(
        self,
        plan: DispatchPlan,
        repair_overrides: dict[str, dict[str, Any]],
    ) -> None:
        """Apply persisted repair overrides (wildcard '*' then net-specific)."""
        for key in ('*', plan.net):
            ov = repair_overrides.get(key)
            if not ov:
                continue
            if ov.get('escape_strategy'):
                plan.escape_strategy = ov['escape_strategy']
            if ov.get('track_width_scale'):
                plan.track_width = round(
                    max(plan.track_width, plan.neck_width_mm) * float(ov['track_width_scale']),
                    4,
                )
            if ov.get('max_skew_mm') and plan.max_skew_mm > 0:
                plan.max_skew_mm = min(plan.max_skew_mm, float(ov['max_skew_mm']))
            if ov.get('retry_seed') is not None:
                plan.decider = dict(plan.decider or {})
                plan.decider['retry_seed'] = int(ov['retry_seed'])
            if ov.get('rationale_suffix'):
                plan.rationale = f"{plan.rationale} [{ov['rationale_suffix']}]".strip()

    def _repair(
        self,
        route_result: RouteResult,
        tasks: list[NetTask],
        dispatch_plans: dict[str, DispatchPlan],
        verification: Optional[VerificationReport] = None,
        repair_overrides: Optional[dict[str, dict[str, Any]]] = None,
    ):
        """Translate routing/domain failures into persistent repair overrides."""
        if not self.feedback:
            return
        try:
            suggestions = self.feedback.suggest_repairs(
                route_result, verification=verification
            )
        except TypeError:
            suggestions = self.feedback.suggest_repairs(route_result)

        for suggestion in suggestions:
            net = suggestion.get('net') or '*'
            strat = suggestion.get('strategy', '')
            if repair_overrides is not None:
                slot = repair_overrides.setdefault(net, {})
                if strat:
                    slot['escape_strategy'] = strat
                    slot['rationale_suffix'] = f"repair:{strat}"
                if strat == 'widen_power':
                    slot['track_width_scale'] = min(
                        2.0, float(slot.get('track_width_scale', 1.0)) * 1.25
                    )
                elif strat == 'tune_meander':
                    slot['max_skew_mm'] = 0.25
                elif strat in ('escape_first', 'reroute_diff_pair'):
                    slot['retry_seed'] = int(slot.get('retry_seed', 0)) + 1
            if net in dispatch_plans and strat:
                dispatch_plans[net].escape_strategy = strat

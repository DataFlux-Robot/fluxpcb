#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""suite — Verifier Suite (Component 10).

Aggregates all verifiers into a single suite. Enhanced with the
pcb-hybrid-routing-advanced repair operator library.

Usage:
    from fluxpcb.verifiers.suite import VerifierSuite
    suite = VerifierSuite([...])
    report = suite.run_all(board_state, plan)
    # or with auto-repair:
    report = suite.run_and_repair(board_state, plan)
"""
from __future__ import annotations

from typing import Any, Optional

from ..contracts import (
    BoardDesignPlan,
    BoardState,
    VerificationReport,
    VerificationResult,
)
from .base import Verifier


class DomainKernelVerifier:
    """Component 10 bridge to the formal physics domain kernels (`kernels/profile.py`).

    Runs `profile='full'` (`power.drop_path`, `power.j`, `thermal.tj`,
    `signal.z0`, `signal.zdiff`, `signal.skew`, `signal.coupled`) whenever a
    `spec` and canonical board state are available, surfacing any refuted
    domain assertion directly to `DevRouteLoop` and `FeedbackRuntime`.
    """

    name = "domain_kernels"
    severity = "error"

    def run(self, state: BoardState, plan: BoardDesignPlan) -> VerificationResult:
        spec = (getattr(state, 'stackup', None) or {}).get('spec')
        board_path = getattr(state, 'board_path', '') or ''
        if not spec or not board_path:
            return VerificationResult(
                name=self.name,
                status="skip",
                severity="info",
                findings=[],
                needed_information=["spec.yaml and board_path required for domain_kernels"],
            )
        from pathlib import Path
        import shutil
        import tempfile
        bp = Path(board_path)
        if not bp.exists() and getattr(state, 'board', None) is None:
            return VerificationResult(
                name=self.name,
                status="unknown",
                severity="warning",
                findings=[],
                needed_information=[f"board file not saved on disk yet: {bp}"],
            )
        from ..proof import conjectures, state as proof_state
        from ..kernels import profile as profile_mod

        in_mem = getattr(state, 'board', None)
        if in_mem is not None and hasattr(in_mem, 'Save'):
            with tempfile.TemporaryDirectory(prefix='flux_domver_') as td:
                tmp_pcb = Path(td) / (bp.name or 'board.kicad_pcb')
                for suf in ('.kicad_pro', '.kicad_dru'):
                    src_side = bp.with_suffix(suf)
                    if src_side.exists():
                        shutil.copy2(src_side, tmp_pcb.with_suffix(suf))
                try:
                    import pcbnew as _pcb
                    if in_mem.GetAreaCount() > 0:
                        _pcb.ZONE_FILLER(in_mem).Fill(in_mem.Zones())
                except Exception:
                    pass
                from .. import repair_drc as _rdrc
                _rdrc.save_preserving_project(in_mem, str(tmp_pcb))
                rules, _ = proof_state.board_rules(tmp_pcb)
                st = proof_state.extract(tmp_pcb, rules)
        else:
            rules, _ = proof_state.board_rules(bp)
            st = proof_state.extract(bp, rules)
        dom_claims, unformalized = conjectures.from_spec(spec, st)
        if not dom_claims:
            return VerificationResult(
                name=self.name,
                status="skip",
                severity="info",
                findings=[],
                evidence={"unformalized": unformalized},
            )
        rep = profile_mod.run_domain(dom_claims, profile_mod.parse("full"), st)
        findings = []
        needed = []
        worst = "pass"
        for row in rep.get("claims", []):
            st_val = row.get("status", "unknown")
            if st_val == "refuted" or row.get("ok") is False:
                worst = "fail"
                findings.append({
                    "type": row.get("pred", "domain"),
                    "id": row.get("id", ""),
                    "net": row.get("net") or row.get("id", "").split(":")[-1],
                    "issue": row.get("witness") or f"{row.get('id')} refuted ({row.get('measured')} {row.get('units','')})",
                    "witness": row.get("witness", ""),
                    "measured": row.get("measured"),
                    "limit": row.get("limit"),
                    "units": row.get("units", ""),
                    "status": st_val,
                })
            elif st_val == "unknown":
                if worst == "pass":
                    worst = "unknown"
                needed.extend(row.get("needed_information") or [f"{row.get('id')}: unknown"])
        return VerificationResult(
            name=self.name,
            status=worst,
            severity="error" if worst == "fail" else "warning",
            findings=findings,
            evidence={
                "profile": rep.get("profile"),
                "claims": rep.get("claims", []),
                "unformalized": unformalized,
                "board_digest": st.get("digest"),
            },
            needed_information=needed,
        )


class VerifierSuite:
    """Verifier suite — runs all verifiers and aggregates results.

    Enhanced with RepairOperators (skill package) for auto-repair.
    """

    def __init__(self, verifiers: Optional[list[Verifier]] = None, comm: Any = None):
        """Initialize verifier suite.

        Args:
            verifiers: List of verifiers to run
            comm: CommRuntime for state binding
        """
        self.verifiers = verifiers or []
        self.comm = comm

        # Component 10 enhancement: repair operator library (skill package)
        from .operators import RepairOperators
        self.repair_ops = RepairOperators()

    def run_all(self, state: BoardState, plan: BoardDesignPlan) -> VerificationReport:
        """Run all verifiers and aggregate results.

        Args:
            state: Board state
            plan: Design plan

        Returns:
            VerificationReport with all results
        """
        results = []
        for verifier in self.verifiers:
            try:
                result = verifier.run(state, plan)
                results.append(result)
            except Exception as e:
                # a verifier that raised decided nothing: `unknown` with
                # the reason, never a fabricated pass or an unrelated fail
                results.append(VerificationResult(
                    name=getattr(verifier, 'name', type(verifier).__name__),
                    status="unknown",
                    severity="warning",
                    findings=[],
                    needed_information=[f'{type(e).__name__}: {e}'],
                ))

        return VerificationReport(
            results=results,
            fingerprint=state.fingerprint,
        )

    def run_and_repair(self, state: BoardState, plan: BoardDesignPlan) -> VerificationReport:
        """Run all verifiers, then auto-repair violations using skill operators.

        This is the Component 10 enhancement: verify → classify morphology →
        dispatch the right repair operator (width_cascade / policy_waiver /
        plane_bridge / topology_swap / endpoint_attach).

        Args:
            state: Board state
            plan: Design plan

        Returns:
            VerificationReport with repair ledger in evidence
        """
        # Step 1: verify
        report = self.run_all(state, plan)

        # Step 2: extract violations from report findings
        violations = self._extract_violations(report)

        # Step 3: dispatch repair operators by morphology
        if violations and state.board is not None:
            repair_results = self.repair_ops.dispatch_repair(state.board, violations)
            repair_ledger = [
                {
                    'operator': r.operator,
                    'success': r.success,
                    'repaired': r.repaired_count,
                    'failed': r.failed_count,
                    'notes': r.notes,
                }
                for r in repair_results
            ]
            # Attach repair ledger to the report
            report.repair_ledger = repair_ledger

        return report

    def _extract_violations(self, report: VerificationReport) -> list:
        """Extract Violation objects from a verification report's findings.

        Args:
            report: VerificationReport

        Returns:
            List of Violation objects
        """
        from .operators import Violation

        violations = []
        for result in report.results:
            for finding in result.findings:
                if isinstance(finding, dict):
                    v = Violation(
                        type=finding.get('type', result.name),
                        net=finding.get('net', ''),
                        net2=finding.get('net2', ''),
                        actual_mm=finding.get('actual', 0.0),
                        required_mm=finding.get('required', 0.0),
                        location=finding.get('location', (0.0, 0.0)),
                        items=finding.get('items', []),
                    )
                    violations.append(v)
        return violations

    def run_single(self, name: str, state: BoardState, plan: BoardDesignPlan) -> Optional[VerificationResult]:
        """Run a single verifier by name."""
        for verifier in self.verifiers:
            if verifier.name == name:
                return verifier.run(state, plan)
        return None

    def add(self, verifier: Verifier):
        """Add a verifier to the suite."""
        self.verifiers.append(verifier)

    @property
    def verifier_names(self) -> list[str]:
        return [v.name for v in self.verifiers]

    @property
    def operator_names(self) -> list[str]:
        """Get the repair operator names (skill package)."""
        return [
            'width_cascade_surgery',
            'policy_waiver_probe',
            'plane_bridge',
            'topology_swap',
            'endpoint_attach',
        ]

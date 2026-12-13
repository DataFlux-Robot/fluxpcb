#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""inspector — Manufacturing Inspector (Component 11).

Manufacturing readiness and fab package:
  - DFM checks (JLC rules)
  - IPC-7351 footprint validation
  - IPC-2221 generic DFM
  - Panelization

Wraps existing tools: ipc2221_dfm.py, panelization.py
"""
from __future__ import annotations

from typing import Any, Optional

from ..contracts import (
    BoardDesignPlan,
    BoardState,
    ManufacturingReport,
    StateFingerprint,
)


class ManufacturingInspector:
    """Manufacturing inspector — checks manufacturing readiness."""

    def __init__(self, ipc: Any = None, panelizer: Any = None):
        """Initialize manufacturing inspector.

        Args:
            ipc: IPC2221DFM instance
            panelizer: Panelizer instance
        """
        self.ipc = ipc
        self.panelizer = panelizer

    def inspect(self, state: BoardState, plan: BoardDesignPlan) -> ManufacturingReport:
        """Run manufacturing inspection.

        Args:
            state: Board state
            plan: Design plan

        Returns:
            ManufacturingReport with violations
        """
        dfm_violations = []
        ipc7351_violations = []
        ipc2221_violations = []

        # Run IPC-2221 DFM checks
        if self.ipc:
            try:
                report = self.ipc.check(state.board_path or "board.kicad_pcb")
                ipc2221_violations = [
                    {
                        'rule': v.get('rule', ''),
                        'severity': v.get('severity', 'error'),
                        'description': v.get('description', ''),
                    }
                    for v in report.get('violations', [])
                ]
            except Exception as e:
                ipc2221_violations = [{'rule': 'ipc2221_error', 'description': str(e)}]

        # Run IPC-7351 footprint validation
        ipc7351_violations = self._check_footprints(state)

        # Run DFM checks against BOTH declared netclass rules AND actual copper geometry
        dfm_violations = self._check_dfm(state, plan)

        # Run IPC-2221 DFM checks (auto-run if board_path exists and self.ipc unset)
        if self.ipc is None and getattr(state, 'board_path', ''):
            try:
                from ..kicadgen.ipc2221_dfm import IPC2221DFM
                self._auto_ipc = IPC2221DFM()
                rep_ipc = self._auto_ipc.check(state.board_path)
                ipc2221_violations = [
                    {
                        'rule': v.get('rule', ''),
                        'severity': v.get('severity', 'warning'),
                        'description': v.get('description', ''),
                    }
                    for v in (rep_ipc.get('violations') or [])
                ]
            except Exception:
                pass

        # Panelization
        panel = {}
        if self.panelizer:
            try:
                panel = self._panelize(state)
            except Exception as e:
                panel = {'error': str(e)}

        return ManufacturingReport(
            panel=panel,
            dfm_violations=dfm_violations,
            ipc7351_violations=ipc7351_violations,
            ipc2221_violations=ipc2221_violations,
            fingerprint=state.fingerprint,
        )

    def _check_footprints(self, state: BoardState) -> list[dict]:
        """IPC-7351: land pattern against the nominal, plus the pad floor."""
        violations = []

        if not state.board:
            return violations

        try:
            for fp in state.board.GetFootprints():
                for pad in fp.Pads():
                    size = pad.GetSize()
                    if size.x < 0.2 * 1e6 or size.y < 0.2 * 1e6:
                        violations.append({
                            'rule': 'ipc7351_pad_size',
                            'severity': 'warning',
                            'description': f'Pad {pad.GetNumber()} on {fp.GetReference()} too small',
                        })
        except Exception:
            pass

        try:
            from . import ipc7351
            r = ipc7351.check_board(state.board)
            for f in r['findings']:
                violations.append({
                    'rule': f['rule'], 'severity': f['severity'],
                    'description': f['description'],
                    'ref': f['ref'], 'package': f['package'],
                })
            self._ipc7351_checked = r['checked']
            self._ipc7351_skipped = r['skipped']
        except Exception as e:
            violations.append({'rule': 'ipc7351_error',
                               'severity': 'warning',
                               'description': str(e)})

        return violations

    def _profile(self, state):
        """The dated fab profile this board is judged against."""
        from .fab_profile import active_profile
        proj = None
        path = getattr(state, 'board_path', '') or ''
        if path:
            from pathlib import Path
            p = Path(path)
            for d in (p.parent, p.parent.parent, p.parent.parent.parent):
                if (d / 'spec.yaml').exists() or (d / 'project.yaml').exists():
                    proj = d
                    break
        return active_profile(proj)

    def _measure_copper(self, state: BoardState) -> dict[str, float]:
        """Measure actual minimum copper / drill geometry from the live board."""
        measured: dict[str, float] = {}
        b = getattr(state, 'board', None)
        if b is None:
            return measured
        min_track = None
        min_via_d = None
        min_drill = None
        min_annular = None
        try:
            import pcbnew
            for t in b.GetTracks():
                if t.Type() == pcbnew.PCB_VIA_T:
                    vd = t.GetWidth(pcbnew.F_Cu) / 1e6
                    dr = t.GetDrillValue() / 1e6
                    ann = (vd - dr) / 2.0
                    if vd > 0:
                        min_via_d = vd if min_via_d is None else min(min_via_d, vd)
                    if dr > 0:
                        min_drill = dr if min_drill is None else min(min_drill, dr)
                    if dr > 0 and vd > 0:
                        min_annular = ann if min_annular is None else min(min_annular, ann)
                else:
                    w = t.GetWidth() / 1e6
                    if w > 0:
                        min_track = w if min_track is None else min(min_track, w)
        except Exception:
            pass
        if min_track is not None:
            measured['track_width'] = round(min_track, 4)
        if min_via_d is not None:
            measured['via_diameter'] = round(min_via_d, 4)
        if min_drill is not None:
            measured['via_drill'] = round(min_drill, 4)
        if min_annular is not None:
            measured['annular_ring'] = round(min_annular, 4)
        try:
            ds = b.GetDesignSettings()
            if getattr(ds, 'm_MinClearance', 0) > 0:
                measured['clearance'] = round(ds.m_MinClearance / 1e6, 4)
            if getattr(ds, 'm_CopperEdgeClearance', 0) > 0:
                measured['copper_edge'] = round(ds.m_CopperEdgeClearance / 1e6, 4)
        except Exception:
            pass
        return measured

    def _check_dfm(self, state: BoardState, plan: BoardDesignPlan) -> list[dict]:
        """Check DFM compliance against the fab profile on BOTH planned rules and actual copper."""
        violations = []
        prof = self._profile(state)
        lim = prof.dfm_limits()

        # 1. Planned netclass limits
        min_track = lim.get('min_track_width', 0.09)
        if plan.net_class_rules.widths:
            for cls, width in plan.net_class_rules.widths.items():
                if width < min_track:
                    violations.append({
                        'rule': 'dfm_track_width',
                        'severity': 'error',
                        'description': f'Track width {width}mm < {min_track}mm for {cls}',
                        'profile': prof.profile_id,
                        'retrieved': prof.retrieved,
                    })

        min_clearance = lim.get('min_clearance', 0.09)
        if plan.net_class_rules.clearances:
            for cls, clearance in plan.net_class_rules.clearances.items():
                if clearance < min_clearance:
                    violations.append({
                        'rule': 'dfm_clearance',
                        'severity': 'error',
                        'description': f'Clearance {clearance}mm < {min_clearance}mm for {cls}',
                        'profile': prof.profile_id,
                        'retrieved': prof.retrieved,
                    })

        # 2. Actual copper geometry measurements + JLC tier & cost-reduction advice
        measured = self._measure_copper(state)
        self.last_measured = measured
        self.last_tier = prof.board_tier(measured) if measured else {'tier': 'unknown'}
        self.last_tier_advice = prof.drop_tier_advice(measured) if measured else []

        copper_checks = (
            ('track_width', 'min_track_width', 'dfm_actual_track_width'),
            ('via_diameter', 'min_via_diameter', 'dfm_actual_via_diameter'),
            ('via_drill', 'min_drill', 'dfm_actual_via_drill'),
            ('annular_ring', 'min_annular_ring', 'dfm_actual_annular_ring'),
        )
        for m_key, l_key, rule_id in copper_checks:
            if m_key in measured and l_key in lim and measured[m_key] < lim[l_key]:
                violations.append({
                    'rule': rule_id,
                    'severity': 'error',
                    'description': (
                        f'Actual {m_key} {measured[m_key]}mm < {lim[l_key]}mm '
                        f'({prof.profile_id})'
                    ),
                    'measured_mm': measured[m_key],
                    'limit_mm': lim[l_key],
                    'profile': prof.profile_id,
                    'retrieved': prof.retrieved,
                })

        return violations

    def export_fab_package(
        self,
        state: BoardState,
        out_dir: Any,
        verify_gerber: bool = False,
    ) -> dict:
        """Export complete manufacturing package (Gerber + Drill + CPL + STEP +
        SHA256 release_manifest.json) with optional Gerber-to-netlist check."""
        import hashlib
        import json
        from pathlib import Path
        from .gerber import GerberExporter
        from .. import env as _env

        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        board_path = getattr(state, 'board_path', '') or ''
        if not board_path or not Path(board_path).exists():
            return {'ok': False, 'error': 'board_path missing or does not exist'}

        cli = str(_env.kicad_cli() or 'kicad-cli')
        exp = GerberExporter(kicad_cli=cli)
        pkg = exp.export(str(board_path), str(out_path))

        # Hash every generated manufacturing artifact
        files_meta = []
        for p in sorted(out_path.rglob('*')):
            if p.is_file() and p.name != 'release_manifest.json':
                h = hashlib.sha256(p.read_bytes()).hexdigest()
                files_meta.append({
                    'path': str(p.relative_to(out_path)).replace('\\', '/'),
                    'bytes': p.stat().st_size,
                    'sha256': h,
                })

        gerber_check = None
        if verify_gerber and pkg.get('gerbers'):
            try:
                from ..proof import gerber as proof_gerber, state as proof_state
                rules, _ = proof_state.board_rules(board_path)
                st = proof_state.extract(board_path, rules)
                st_layers = list(st.get('layers') or [])
                ext_idx = {'.gtl': 0, '.gbl': -1}
                for k in range(1, 15):
                    ext_idx[f'.g{k}'] = k
                layer_files: dict[str, str] = {}
                for gf in pkg.get('gerbers') or []:
                    gp = Path(gf)
                    suf = gp.suffix.lower()
                    low = gp.name.lower()
                    if suf == '.gm1' or 'edge_cuts' in low:
                        layer_files['Edge.Cuts'] = str(gp)
                        continue
                    matched = None
                    for lname in st_layers:
                        if f'-{lname.lower()}.' in low or f'_{lname.lower()}.' in low:
                            matched = lname
                            break
                    if matched is None and suf in ext_idx and st_layers:
                        idx = ext_idx[suf]
                        if -len(st_layers) <= idx < len(st_layers):
                            matched = st_layers[idx]
                    if matched:
                        layer_files[matched] = str(gp)
                drills = [str(d) for d in (pkg.get('drill') or []) if str(d).lower().endswith('.drl')]
                drill_path = drills[0] if drills else None
                if 'Edge.Cuts' in layer_files and len(layer_files) >= 2:
                    raw_gc = proof_gerber.check(st, layer_files, drill_path)
                    gerber_check = {
                        'ok': bool(raw_gc.get('ok')),
                        'reasons': raw_gc.get('reasons') or [],
                        'layers_checked': sorted(layer_files.keys()),
                        'equiv': raw_gc.get('equiv'),
                        'coverage': raw_gc.get('coverage'),
                        'digest': raw_gc.get('digest'),
                    }
                else:
                    gerber_check = {
                        'ok': False,
                        'error': f'insufficient Gerber copper/edge layers mapped: {sorted(layer_files.keys())}',
                    }
            except Exception as e:
                gerber_check = {'ok': False, 'error': f'{type(e).__name__}: {e}'}

        manifest = {
            'board': str(board_path),
            'n_files': len(files_meta),
            'files': files_meta,
            'measured_copper': getattr(self, 'last_measured', {}),
            'tier': getattr(self, 'last_tier', {}),
            'drop_tier_advice': getattr(self, 'last_tier_advice', []),
            'gerber_verify': gerber_check,
        }
        mpath = out_path / 'release_manifest.json'
        mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding='utf-8')
        return {
            'ok': bool(pkg.get('gerbers')) and (gerber_check is None or gerber_check.get('ok', False)),
            'manifest': str(mpath),
            'export': pkg,
            'n_files': len(files_meta),
            'gerber_verify': gerber_check,
        }

    def _panelize(self, state: BoardState) -> dict:
        """Panelize for real: a .kicad_pcb with N copies, frame and fiducials.

        `panel_copies` defaults to 1 (no panel): a one-up "panel" is not a
        manufacturing artefact.  The copies are placed by the existing
        guillotine packer and written next to the board as `panel.kicad_pcb`.
        """
        copies = int(getattr(self, 'panel_copies', 1) or 1)
        if not self.panelizer:
            return {'status': 'not_panelized'}
        if copies <= 1:
            return {'status': 'not_requested', 'copies': 1,
                    'why': 'panel_copies <= 1'}
        path = getattr(state, 'board_path', '') or ''
        if not path:
            return {'status': 'error', 'error': 'no board path'}
        try:
            import pcbnew
            b = state.board or pcbnew.LoadBoard(str(path))
            bb = b.GetBoardEdgesBoundingBox()
            w, h = bb.GetWidth() / 1e6, bb.GetHeight() / 1e6
            panel = self.panelizer.panelize([(w, h, path)] * copies)
            out = str(path).replace('.kicad_pcb', '_panel.kicad_pcb')
            r = self.panelizer.generate_kicad_panel(panel, out, src_path=path)
            r['copies'] = len(panel.boards)
            return r
        except Exception as e:
            return {'status': 'error', 'error': f'{type(e).__name__}: {e}'}

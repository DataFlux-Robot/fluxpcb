#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gerber — Gerber Exporter (Component 11).

Exports fab package: Gerber + drill + pos + STEP.
Wraps kicad-cli commands.
"""
from __future__ import annotations

import os
import subprocess
from typing import Any, Optional


class GerberExporter:
    """Gerber exporter — produces fab package."""

    def __init__(self, kicad_cli: str = "kicad-cli"):
        """Initialize Gerber exporter.

        Args:
            kicad_cli: Path to kicad-cli executable
        """
        self.kicad_cli = kicad_cli

    def export(self, board_path: str, out_dir: str) -> dict:
        """Export fab package.

        Args:
            board_path: Path to .kicad_pcb file
            out_dir: Output directory

        Returns:
            dict with exported file paths
        """
        os.makedirs(out_dir, exist_ok=True)

        result = {
            'gerbers': [],
            'drill': [],
            'pos': None,
            'jlc_cpl': None,
            'step': None,
        }

        # Export Gerbers
        result['gerbers'] = self._export_gerbers(board_path, out_dir)

        # Export drill files
        result['drill'] = self._export_drill(board_path, out_dir)

        # Export position file (strictly in millimeters + JLC SMT CPL)
        result['pos'] = self._export_pos(board_path, out_dir)
        if result['pos']:
            result['jlc_cpl'] = write_jlc_cpl(
                result['pos'], os.path.join(out_dir, 'jlc_cpl.csv'))

        # Export STEP
        result['step'] = self._export_step(board_path, out_dir)

        return result

    def _export_gerbers(self, board_path: str, out_dir: str) -> list[str]:
        """Export Gerber files."""
        gerber_dir = os.path.join(out_dir, 'gerbers')
        os.makedirs(gerber_dir, exist_ok=True)

        try:
            subprocess.run([
                self.kicad_cli, 'pcb', 'export', 'gerbers',
                '--output', gerber_dir,
                board_path,
            ], capture_output=True, timeout=60)

            return [
                os.path.join(gerber_dir, f)
                for f in sorted(os.listdir(gerber_dir))
                if f.lower().endswith((
                    '.gbr', '.gbl', '.gtl', '.gbs', '.gts',
                    '.gbo', '.gto', '.gbp', '.gtp', '.gm1',
                    '.g1', '.g2', '.g3', '.g4', '.g5', '.g6', '.gbrjob',
                ))
            ]
        except Exception:
            return []

    def _export_drill(self, board_path: str, out_dir: str) -> list[str]:
        """Export drill files."""
        drill_dir = os.path.join(out_dir, 'drill')
        os.makedirs(drill_dir, exist_ok=True)

        try:
            subprocess.run([
                self.kicad_cli, 'pcb', 'export', 'drill',
                '--output', drill_dir,
                board_path,
            ], capture_output=True, timeout=60)

            return [
                os.path.join(drill_dir, f)
                for f in os.listdir(drill_dir)
                if f.endswith(('.drl', '.xln'))
            ]
        except Exception:
            return []

    def _export_pos(self, board_path: str, out_dir: str) -> Optional[str]:
        """Export position file strictly in millimeters (never default inches)."""
        try:
            pos_path = os.path.join(out_dir, 'positions.csv')
            subprocess.run([
                self.kicad_cli, 'pcb', 'export', 'pos',
                '--output', pos_path,
                '--format', 'csv',
                '--units', 'mm',
                '--side', 'both',
                '--exclude-dnp',
                board_path,
            ], capture_output=True, timeout=60)

            return pos_path if os.path.exists(pos_path) else None
        except Exception:
            return None

    def _export_step(self, board_path: str, out_dir: str) -> Optional[str]:
        """Export STEP file."""
        try:
            step_path = os.path.join(out_dir, 'board.step')
            subprocess.run([
                self.kicad_cli, 'pcb', 'export', 'step',
                '--output', step_path,
                board_path,
            ], capture_output=True, timeout=120)

            return step_path if os.path.exists(step_path) else None
        except Exception:
            return None


def write_jlc_cpl(positions_csv: str, out_csv: str) -> Optional[str]:
    """Convert KiCad mm positions.csv into JLC SMT CPL format
    (``Designator,Mid X,Mid Y,Layer,Rotation`` with ``mm`` unit suffix)."""
    import csv

    if not positions_csv or not os.path.exists(positions_csv):
        return None
    rows_out = []
    with open(positions_csv, encoding='utf-8-sig', newline='') as fh:
        for r in csv.DictReader(fh):
            ref = (r.get('Ref') or r.get('Designator') or '').strip()
            if not ref:
                continue
            try:
                x = float(r.get('PosX') or r.get('Mid X') or 0.0)
                y = float(r.get('PosY') or r.get('Mid Y') or 0.0)
                rot = float(r.get('Rot') or r.get('Rotation') or 0.0) % 360.0
            except ValueError:
                continue
            side_raw = (r.get('Side') or r.get('Layer') or 'top').strip().lower()
            layer = 'Bottom' if side_raw.startswith('b') else 'Top'
            rows_out.append({
                'Designator': ref,
                'Mid X': f'{x:.4f}mm',
                'Mid Y': f'{y:.4f}mm',
                'Layer': layer,
                'Rotation': f'{rot:.2f}',
            })
    with open(out_csv, 'w', encoding='utf-8', newline='') as fh:
        w = csv.DictWriter(
            fh, fieldnames=['Designator', 'Mid X', 'Mid Y', 'Layer', 'Rotation'])
        w.writeheader()
        w.writerows(rows_out)
    return out_csv


def check_pos_units_mm(positions_csv: str, board_w_mm: float,
                       board_h_mm: float) -> dict[str, Any]:
    """Verify CPL coordinates span realistic millimeter dimensions (catching
    accidental 25.4x inch export scaling)."""
    import csv

    xs, ys = [], []
    with open(positions_csv, encoding='utf-8-sig', newline='') as fh:
        for r in csv.DictReader(fh):
            try:
                xs.append(float(str(r.get('PosX', '')).replace('mm', '')))
                ys.append(float(str(r.get('PosY', '')).replace('mm', '')))
            except ValueError:
                continue
    if len(xs) < 2:
        return {'ok': True, 'rows': len(xs), 'span_x_mm': 0.0, 'span_y_mm': 0.0}
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    max_board = max(board_w_mm, board_h_mm)
    # On any board >= 25mm, inch-exported spans collapse below board/10
    likely_inches = (max_board >= 25.0) and (max(span_x, span_y) < max_board * 0.15)
    return {
        'ok': not likely_inches,
        'rows': len(xs),
        'span_x_mm': round(span_x, 3),
        'span_y_mm': round(span_y, 3),
        'likely_inches': likely_inches,
    }

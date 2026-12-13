"""Built-in tools: the routing primitives, callable through one registry.

Inline tools are pcbnew-free geometry; subprocess tools run under
KICAD_PYTHON through drivers/ so the meta process never loads pcbnew.
"""
from __future__ import annotations

from .registry import ToolSpec, ToolRegistry

SCHEMA_INT = {'type': 'integer'}


def _seg(args):
    return (args['net'], (args['ax'], args['ay']),
            (args['bx'], args['by']), args.get('obs_hw', 0.1))


def geomir_plan(args):
    """Candidate verified polylines between two anchors (pure geometry)."""
    # routegrid bootstraps its directory onto sys.path on import; import it
    # through the package first so geomir's internal `from routegrid` works.
    from ..kicadgen import routegrid as _rg  # noqa: F401
    from ..kicadgen import geomir
    # plan_paths takes one obstacle list PER LAYER; the tool interface is
    # single-layer, so nest it.
    segs = [[tuple(s) for s in (args.get('segs') or [])]]
    rects = [[tuple(r) for r in (args.get('rects') or [])]]
    plans, rejects = geomir.plan_paths(
        (args['ax'], args['ay']), (args['bx'], args['by']),
        args['width'], args['nc'], segs, rects,
        bounds=tuple(args['bounds']) if args.get('bounds') else None,
        width_ladder=tuple(args.get('width_ladder') or (args['width'],)),
        rules=args.get('rules') or None,
        planes_by_layer=None)
    return {'plans': plans, 'rejects': rejects}


def fanout_calc(args):
    """IPC-7095 dogbone fanout geometry for a BGA (pure)."""
    from ..kicadgen.ipc7095_fanout import calc_bga_escape_routing
    return calc_bga_escape_routing(
        args['n_balls'], args['pitch'], args['via_drill'], args['via_pad'],
        args['ball_pad'], args['track_width'])


def bga_escape_plan(args):
    """Min-cost max-flow escape plan for one BGA (pure)."""
    from ..kicadgen.bga_escape_solver import run as _run
    return _run(**args)


def probe_toolchain(args):
    """Inspect local KiCad / Lean / ngspice / Freerouting / openEMS availability."""
    from .adapters import probe_all
    return probe_all()


def compile_spec(args):
    """Lower spec.yaml into IPC-2141 diff pairs, IPC-2221 power widths, and domain claims."""
    from pathlib import Path
    import yaml as _yaml
    from ..proof import conjectures
    spec = args.get('spec')
    if not spec and args.get('spec_path'):
        spec = _yaml.safe_load(Path(args['spec_path']).read_text(encoding='utf-8')) or {}
    if not isinstance(spec, dict):
        raise ValueError('compile_spec requires spec dict or spec_path')
    rules = args.get('rules') or {'clearance': 127_000, 'track_min': 127_000}
    lowered = conjectures.lower_constraints(spec, rules=rules)
    return {'lowered': lowered, 'diff_pairs': conjectures.extract_diff_pairs(spec)}


def route_board_tool(args):
    """Run the 12-component RoutePipeline (PathFinder v4) on a .kicad_pcb file."""
    from ..pipeline import RoutePipeline
    board_path = args['board_path']
    cfg = {
        'engine': args.get('engine', 'pathfinder'),
        'pf_mode': args.get('pf_mode', 'full'),
        'pf_max_iters': int(args.get('pf_max_iters', 18)),
        'allow_vippo': bool(args.get('allow_vippo', False)),
        'max_iter': int(args.get('max_iter', 2)),
    }
    if args.get('spec'):
        cfg['spec'] = args['spec']
    if args.get('output_path'):
        cfg['output_path'] = args['output_path']
    pipe = RoutePipeline(config=cfg)
    return pipe.route(board_path, timeout_s=int(args.get('timeout_s', 180)))


def certify_board_tool(args):
    """Run Lean 4 + Fab + full physical domain certification on a .kicad_pcb."""
    from ..proof import framework, spec as spec_mod
    spec = None
    if args.get('spec_path'):
        spec = spec_mod.load(args['spec_path']).raw
    elif isinstance(args.get('spec'), dict):
        spec = args['spec']
    profile = args.get('profile') or ('full' if spec is not None else 'lean+fab')
    r = framework.certify(
        args['board_path'],
        profile=profile,
        spec=spec,
        process=args.get('process'),
        assembly=bool(args.get('assembly', False)),
        schematic=args.get('schematic'),
    )
    return {
        'ok': r['ok'],
        'digest': r.get('digest'),
        'profile': r.get('profile'),
        'summary': r.get('summary'),
        'reasons': r.get('reasons', [])[:12],
        'unformalized': len(r.get('unformalized', [])),
        'seconds': r.get('seconds'),
    }


def inspect_mfg_tool(args):
    """Run real copper DFM + IPC-7351 + JLC cost-tier audit on a .kicad_pcb."""
    import pcbnew
    from ..contracts import BoardDesignPlan, BoardState
    from ..mfg.inspector import ManufacturingInspector
    b = pcbnew.LoadBoard(args['board_path'])
    state = BoardState(board=b, board_path=args['board_path'])
    insp = ManufacturingInspector()
    rep = insp.inspect(state, BoardDesignPlan())
    return {
        'passed': rep.passed,
        'dfm_violations': rep.dfm_violations,
        'ipc7351_violations': rep.ipc7351_violations,
        'ipc2221_violations': rep.ipc2221_violations,
        'tier_advice': getattr(insp, 'last_tier_advice', None),
    }


def drop_tier_advice_tool(args):
    """Identify which PCB design parameters lock the JLC pricing tier and how to drop it."""
    from ..mfg.fab_profile import active_profile
    prof = active_profile(args.get('project_dir'))
    measured = args.get('measured') or {}
    return {
        'profile_id': prof.profile_id,
        'retrieved': prof.retrieved,
        'advice': prof.drop_tier_advice(measured),
    }


def plan_placement_tool(args):
    """Optimize component placement using multi-objective SA (netlist HPWL + rotation + decoupling + edge)."""
    from ..placement import refine
    new_place, c0, c1 = refine(
        args['place'],
        args['footprints'],
        float(args['board_w']),
        float(args['board_h']),
        nets=args.get('nets'),
        edge_refs=tuple(args.get('edge_refs') or ()),
        decap_refs=tuple(args.get('decap_refs') or ()),
        allow_rotate=bool(args.get('allow_rotate', True)),
        iterations=int(args.get('iterations', 1500)),
        seed=int(args.get('seed', 42)),
        log=lambda *a, **k: None,
    )
    return {'placement': new_place, 'cost_before': c0, 'cost_after': c1}


def phys_audit_tool(args):
    """Run single-board physical audit (IR-drop, return path, susceptibility, resonance, thermal)."""
    from pathlib import Path
    from .phys_audit import run as phys_run
    return phys_run(
        Path(args['board_path']),
        Path(args['spec_path']),
        mode=args.get('mode', 'fast'),
        out_dir=args.get('out_dir'),
        runs_drc=int(args.get('drc_runs', 1)),
    )


def builtins() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name='geomir_plan', category='route', source='builtin',
        fn='fluxpcb.tools.builtins.geomir_plan',
        description=('Verified polyline candidates between two anchors '
                     'against exact obstacle lists; returns plans and '
                     'the rejected candidates with their blockers'),
        input_schema={'type': 'object', 'required': ['ax', 'ay', 'bx', 'by',
                                                     'width', 'nc'],
                      'properties': {
                          'ax': {'type': 'number'}, 'ay': {'type': 'number'},
                          'bx': {'type': 'number'}, 'by': {'type': 'number'},
                          'width': {'type': 'number'}, 'nc': SCHEMA_INT,
                          'segs': {'type': 'array'},
                          'rects': {'type': 'array'},
                          'rules': {'type': 'object'},
                          'bounds': {'type': 'array'}}},
        emits=('plan',), cost_band='light'))
    reg.register(ToolSpec(
        name='fanout_calc', category='plan', source='builtin',
        fn='fluxpcb.tools.builtins.fanout_calc',
        description='IPC-7095 parametric dogbone fanout geometry',
        input_schema={'type': 'object',
                      'required': ['n_balls', 'pitch', 'via_drill',
                                   'via_pad', 'ball_pad', 'track_width'],
                      'properties': {k: {'type': 'number'} for k in
                                     ('n_balls', 'pitch', 'via_drill',
                                      'via_pad', 'ball_pad', 'track_width')}},
        emits=('plan',), cost_band='light'))
    reg.register(ToolSpec(
        name='bga_escape_plan', category='plan', source='builtin',
        fn='fluxpcb.tools.builtins.bga_escape_plan',
        description='Min-cost max-flow escape assignment for a BGA',
        input_schema={'type': 'object'},
        emits=('plan',), cost_band='medium'))
    # subprocess tools: drivers/ + KICAD_PYTHON
    for name, desc, emits, cost in (
            ('maze_route', 'Grid A* corridor between two anchors with '
             'exact re-verification', ('tracks', 'vias'), 'light'),
            ('explore_route', 'Visibility-graph A* route between anchors '
             'with exact-clearance edges', ('tracks', 'vias'), 'light'),
            ('eikonal_route', 'Eikonal wavefront route between anchors '
             '(CPU fallback without GPU)', ('tracks', 'vias'), 'medium'),
            ('ncer_board', 'Negotiated-congestion route-all for a board',
             ('tracks', 'vias'), 'heavy'),
            ('freerouting_board', 'Headless Freerouting on a rule-patched '
             'DSN (all router options exposed)', ('board',), 'heavy'),
            ('pathfinder_board', 'PathFinder negotiated-congestion '
             'route-all (fluxrouter)', ('tracks', 'vias'), 'heavy')):
        reg.register(ToolSpec(
            name=name, category='route', source='builtin',
            driver=f'{name}.py',
            description=desc, emits=emits, cost_band=cost,
            input_schema={'type': 'object'}))

    # High-level engineering workflow tools for MCP agents
    reg.register(ToolSpec(
        name='probe_toolchain', category='knowledge', source='builtin',
        fn='fluxpcb.tools.builtins.probe_toolchain',
        description='Detect installed KiCad, pcbnew, Lean 4 kernel, ngspice, and Freerouting paths',
        input_schema={'type': 'object', 'properties': {}},
        cost_band='light'))
    reg.register(ToolSpec(
        name='compile_spec', category='plan', source='builtin',
        fn='fluxpcb.tools.builtins.compile_spec',
        description='Compile spec.yaml into IPC-2141 diff-pair geometries and IPC-2221 power trunk widths',
        input_schema={'type': 'object', 'properties': {
            'spec': {'type': 'object'},
            'spec_path': {'type': 'string'},
            'rules': {'type': 'object'},
        }},
        cost_band='light'))
    reg.register(ToolSpec(
        name='route_board', category='route', source='builtin',
        fn='fluxpcb.tools.builtins.route_board_tool',
        description='Route a .kicad_pcb through the full 12-component RoutePipeline (PathFinder v4)',
        input_schema={'type': 'object', 'required': ['board_path'], 'properties': {
            'board_path': {'type': 'string'},
            'output_path': {'type': 'string'},
            'engine': {'type': 'string'},
            'pf_mode': {'type': 'string'},
            'max_iter': SCHEMA_INT,
            'timeout_s': SCHEMA_INT,
            'allow_vippo': {'type': 'boolean'},
        }},
        emits=('board', 'tracks', 'vias'), cost_band='heavy'))
    reg.register(ToolSpec(
        name='certify_board', category='verify', source='builtin',
        fn='fluxpcb.tools.builtins.certify_board_tool',
        description='Certify a .kicad_pcb with Lean 4 connectivity/netlist kernel, exact-nm Fab kernel, and physical domain kernels',
        input_schema={'type': 'object', 'required': ['board_path'], 'properties': {
            'board_path': {'type': 'string'},
            'spec_path': {'type': 'string'},
            'profile': {'type': 'string'},
            'process': {'type': 'string'},
            'assembly': {'type': 'boolean'},
            'schematic': {'type': 'string'},
        }},
        cost_band='medium'))
    reg.register(ToolSpec(
        name='inspect_mfg', category='verify', source='builtin',
        fn='fluxpcb.tools.builtins.inspect_mfg_tool',
        description='Run real copper DFM, IPC-7351 footprint, and JLC manufacturing tier audit on a .kicad_pcb',
        input_schema={'type': 'object', 'required': ['board_path'], 'properties': {
            'board_path': {'type': 'string'},
        }},
        cost_band='light'))
    reg.register(ToolSpec(
        name='drop_tier_advice', category='plan', source='builtin',
        fn='fluxpcb.tools.builtins.drop_tier_advice_tool',
        description='Report which geometry parameters hold the current JLC pricing tier and how to drop cost',
        input_schema={'type': 'object', 'required': ['measured'], 'properties': {
            'measured': {'type': 'object'},
            'project_dir': {'type': 'string'},
        }},
        cost_band='light'))
    reg.register(ToolSpec(
        name='plan_placement', category='plan', source='builtin',
        fn='fluxpcb.tools.builtins.plan_placement_tool',
        description='Multi-objective simulated-annealing placement refinement (real netlist HPWL, 90-deg rotation, decoupling loop, edge connectors)',
        input_schema={'type': 'object', 'required': ['place', 'footprints', 'board_w', 'board_h'],
                      'properties': {
                          'place': {'type': 'object'},
                          'footprints': {'type': 'object'},
                          'board_w': {'type': 'number'},
                          'board_h': {'type': 'number'},
                          'nets': {'type': 'object'},
                          'edge_refs': {'type': 'array'},
                          'decap_refs': {'type': 'array'},
                          'allow_rotate': {'type': 'boolean'},
                          'iterations': SCHEMA_INT,
                          'seed': SCHEMA_INT,
                      }},
        emits=('placement',), cost_band='light'))
    reg.register(ToolSpec(
        name='phys_audit', category='verify', source='builtin',
        fn='fluxpcb.tools.builtins.phys_audit_tool',
        description='Run single-board physical audit (DC IR-drop, return path, EM susceptibility, cavity resonance, thermal)',
        input_schema={'type': 'object', 'required': ['board_path', 'spec_path'], 'properties': {
            'board_path': {'type': 'string'},
            'spec_path': {'type': 'string'},
            'mode': {'type': 'string'},
            'out_dir': {'type': 'string'},
            'drc_runs': SCHEMA_INT,
        }},
        cost_band='heavy'))
    return reg


DEFAULT = builtins()

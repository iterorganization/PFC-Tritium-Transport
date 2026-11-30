"""Read a regular PFC-TT input folder: the bin table, the materials, the binned fluxes of every pulse type and the
scenario script. The scenario script is executed with small stand-ins for PFC-TT's `scenario` and
`plasma_data_handling` modules, so the event list is exactly the one PFC-TT builds (no rebuild)."""
import contextlib
import glob
import io
import os
import runpy
import sys
import types

import pandas as pd


class _Pulse:
    def __init__(self, pulse_type, nb_pulses=1, ramp_up=0.0, steady_state=0.0, ramp_down=0.0, waiting=0.0,
                 tritium_fraction=0.0, heat_scaling=1.0, flux_scaling=1.0, **kw):
        self.pulse_type, self.nb_pulses = pulse_type, int(nb_pulses)
        self.ramp_up, self.steady_state, self.ramp_down = float(ramp_up), float(steady_state), float(ramp_down)
        self.waiting, self.tritium_fraction = float(waiting), float(tritium_fraction)
        self.heat_scaling, self.flux_scaling = float(heat_scaling), float(flux_scaling)
        self.extra = kw


class _Scenario:
    last = None

    def __init__(self, pulses=None, baking_temp=None, **kw):
        self.pulses, self.baking_temp, self.extra = list(pulses or []), baking_temp, kw
        _Scenario.last = self


class _PDH:
    last = None

    def __init__(self, pulse_type_to_data=None, **kw):
        self.pulse_type_to_data, self.extra = dict(pulse_type_to_data or {}), kw
        _PDH.last = self


class _CsvPath(str):
    """Stands in for the DataFrame read_csv would return; remembers which file was asked for."""


def read_scenario(script):
    """Execute a PFC-TT scenario script. Returns (pulses, baking_temp, {pulse_type: flux file name})."""
    fake_s = types.ModuleType('scenario'); fake_s.Scenario, fake_s.Pulse = _Scenario, _Pulse
    fake_p = types.ModuleType('plasma_data_handling'); fake_p.PlasmaDataHandling = _PDH
    saved = {k: sys.modules.get(k) for k in ('scenario', 'plasma_data_handling')}
    real_read_csv = pd.read_csv
    sys.modules['scenario'], sys.modules['plasma_data_handling'] = fake_s, fake_p
    pd.read_csv = lambda path, *a, **k: _CsvPath(path)
    _Scenario.last = _PDH.last = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            ns = runpy.run_path(script, run_name='__lem_scenario__')
    finally:
        pd.read_csv = real_read_csv
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    sc = ns.get('scenario') if isinstance(ns.get('scenario'), _Scenario) else _Scenario.last
    if sc is None:
        raise ValueError(f'{script} does not build a Scenario')
    fluxes = {}
    if _PDH.last is not None:
        fluxes = {k: os.path.basename(str(v)) for k, v in _PDH.last.pulse_type_to_data.items()}
    return sc.pulses, sc.baking_temp, fluxes


def scenario_events(pulses, baking_temp, T_coolant):
    """Event list in the order PFC-TT runs it: each Pulse object gives nb_pulses x (pulse or bake, then wait)."""
    ev = []
    for p in pulses:
        for _ in range(p.nb_pulses):
            if p.pulse_type.upper() == 'BAKE':
                ev.append(dict(type='bake', ru=p.ramp_up, ss=p.steady_state, rd=p.ramp_down,
                               T=float(baking_temp) if baking_temp else None))
            else:
                pulse_def = p.extra.get('pulse_def', 'classic')
                pulse = dict(type='pulse', ru=p.ramp_up, ss=p.steady_state, rd=p.ramp_down,
                             fT=p.tritium_fraction, hs=p.heat_scaling, fs=p.flux_scaling, ptype=p.pulse_type)
                if pulse_def == 'timing':
                    profile = {}
                    for quantity in ('flux', 'heat'):
                        times = [float(t) for t in p.extra[f'timing_{quantity}']]
                        fractions = [float(f) for f in p.extra[f'fraction_{quantity}']]
                        if len(times) < 2 or len(times) != len(fractions):
                            raise ValueError(f"invalid {quantity} timing profile for pulse type '{p.pulse_type}'")
                        if times[0] != 0 or any(b <= a for a, b in zip(times, times[1:])):
                            raise ValueError(f"{quantity} timing points must start at zero and increase strictly")
                        profile[quantity] = dict(times=times, fractions=fractions)
                    pulse['profile'] = profile
                    pulse['ru'], pulse['ss'], pulse['rd'] = 0.0, max(
                        profile['flux']['times'][-1], profile['heat']['times'][-1]), 0.0
                elif pulse_def != 'classic':
                    raise ValueError(f"unsupported pulse definition '{pulse_def}' for pulse type '{p.pulse_type}'")
                ev.append(pulse)
            if p.waiting > 0:
                ev.append(dict(type='wait', dt=p.waiting, T=T_coolant))
    return ev


def find_file(folder, name):
    """Locate a file by name anywhere under the input folder."""
    hits = glob.glob(os.path.join(folder, '**', name), recursive=True)
    return sorted(hits, key=len)[0] if hits else None


def resolve_input_folder(folder, scenario=None, input_table=None, materials=None, flux=None):
    """Find the pieces of a PFC-TT input folder. flux: optional {pulse_type: path} overriding the scenario's
    mapping. Returns a dict of absolute paths plus the pulse-type to flux-file mapping actually used."""
    folder = os.path.abspath(folder)
    if scenario is None:
        cands = [f for f in glob.glob(os.path.join(folder, '**', '*.py'), recursive=True)
                 if 'Scenario(' in open(f, errors='ignore').read()]
        if len(cands) != 1:
            raise ValueError(f'found {len(cands)} scenario scripts in {folder}; pass --scenario')
        scenario = cands[0]
    input_table = input_table or find_file(folder, 'input_table.csv')
    materials = materials or find_file(folder, 'materials.csv')
    if not input_table or not materials:
        raise ValueError('input_table.csv or materials.csv not found; pass them explicitly')
    pulses, bake_T, sc_flux = read_scenario(scenario)
    used = sorted({p.pulse_type for p in pulses if p.pulse_type.upper() != 'BAKE'})
    fl = {}
    for pt in used:
        if flux and pt in flux:
            fl[pt] = os.path.abspath(flux[pt])
        elif pt in sc_flux and find_file(folder, sc_flux[pt]):
            fl[pt] = find_file(folder, sc_flux[pt])
        else:
            raise ValueError(f"no flux file for pulse type '{pt}' (scenario asks for "
                             f"'{sc_flux.get(pt)}'); pass --flux {pt}=FILE")
    return dict(folder=folder, scenario=os.path.abspath(scenario), input_table=os.path.abspath(input_table),
                materials=os.path.abspath(materials), flux=fl, baking_temp=bake_T, pulses=pulses)


BC_COLUMNS = ('BC Plasma Facing Surface', 'BC rear surface')


# PFC-TT's values when a boundary-condition cell (or column) is empty (hisp csv_bin_loader)
BC_DEFAULTS = {'BC Plasma Facing Surface': 'Robin - Surf. Rec. + Implantation', 'BC rear surface': 'Neumann - no flux'}


def _bc_value(v, col):
    return v.strip() if isinstance(v, str) and v.strip() else BC_DEFAULTS[col]


def rear_condition(value):
    """The LEM's rear_bc for PFC-TT's 'BC rear surface': 'dirichlet' for "Dirichlet - 0 concentration", 'neumann'
    for "Neumann - no flux" (also PFC-TT's default for an empty cell), None if the LEM cannot do it."""
    t = _bc_value(value, 'BC rear surface').lower().replace(' ', '')
    if t.startswith('dirichlet') and '-0concentration' in t:
        return 'dirichlet'
    if t.startswith('neumann'):
        return 'neumann'
    return None


def unsupported_boundary_conditions(raw, ids):
    """Rows whose boundary conditions the LEM cannot reproduce. The LEM has c = 0 at the plasma-facing surface
    (PFC-TT's "Dirichlet - 0 concentration + Implantation") and at the rear either c = 0 ("Dirichlet - 0
    concentration") or no flux ("Neumann - no flux"). Recombination (Robin) is not implemented. Empty cells mean
    PFC-TT's defaults (BC_DEFAULTS: Robin at the front, no flux at the rear). Returns [(Sim. ID, column, value)]."""
    bad = []
    for col in BC_COLUMNS:
        for i in raw.index:
            vv = _bc_value(raw.at[i, col] if col in raw.columns else '', col)
            if col == 'BC rear surface':
                ok = rear_condition(vv) is not None
            else:
                t = vv.lower().replace(' ', '')
                ok = t.startswith('dirichlet') and '-0concentration' in t
            if not ok:
                bad.append((ids[i], col, vv))
    return bad


def sim_name(row_index, r, sim_id=None):
    """PFC-TT file stem, e.g. sim_71_flux_49_w_none. sim_id: the table's 'Sim. ID' (default: row + 1)."""
    mode = str(r['mode']).lower() if str(r['mode']).strip() not in ('', 'nan') else 'none'
    sid = int(sim_id) if sim_id is not None else row_index + 1
    return f"sim_{sid}_flux_{int(r['bin'])}_{str(r.get('material', 'W')).lower()}_{mode}"


def sim_ids(raw):
    """Sim. ID per row of a raw input table (PFC-TT: the 'Sim. ID' column if present, else the 1-based row)."""
    for col in raw.columns:
        if col.replace('.', '').replace('_', '').replace(' ', '').lower() in ('simid', 'simulationid'):
            return [int(v) for v in raw[col]]
    return [i + 1 for i in range(len(raw))]

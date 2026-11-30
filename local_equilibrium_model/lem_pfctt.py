#!/usr/bin/env python3
"""Run the local-equilibrium model (LEM) on a PFC-TT input folder, with the same outputs as a FESTIM run.

Every simulation (row of input_table.csv) is one bin, run on its own lem.Wall through the whole scenario. Bins are
independent: SLURM array tasks run in parallel, each running its bins (--chunk of them) one after the other.

Commands
  prepare   read the input folder (scenario script, input_table.csv, materials.csv, flux files), check it and write
            case.json: paths of the input files, bin list, scenario events and all settings
  run       run some bins of a case (one SLURM array task: --task, default $SLURM_ARRAY_TASK_ID, and --chunk;
            or --sims / --rows). Bins that are finished already are skipped unless --force
  local     run all bins of a case on this machine (--jobs processes in parallel), then merge
  merge     collect the runtimes of the bins (runtime_per_bin.csv, runtime_summary.json)
  profiles-json   convert profiles saved as npz (plain layout) to PFC-TT style <sim>_profiles.json

Typical use: from the PFC-TT home folder, with the settings at the top of slurm_lem_jobs.sh,
  ~/local_equilibrium_model/slurm_lem_jobs.sh simulations/SOLPS012_boron_DT_mix
or without SLURM (run from anywhere; the paths in case.json are absolute):
  python lem_pfctt.py prepare --input-folder simulations/SOLPS012_boron_DT_mix --pfctt-layout
  python lem_pfctt.py local --case simulations/SOLPS012_boron_DT_mix/lem_SOLPS012_boron_DT_mix/case.json --jobs 8

Output points (prepare options; they set when results are written, not the solver's time steps). Wall.step is
called at every output point and at every corner of the waveforms:
  --n-ramp   pulses: points in each ramp side (everything before / after the flat top), equally spaced; for a
             piecewise-linear pulse shared among its linear pieces by duration, at least one per piece
  --n-ss     pulses: points in the flat top, equally spaced
  --n-wait   waits: log-spaced points (1e-3 dt ... dt), as the release is fastest at the start
  --n-bake   bakes: points in each bake phase (ramp-up, flat top, ramp-down), equally spaced
  --n-prof   profiles per phase, at the output points nearest j/n_prof of the phase (0: no profiles)

Output folder with --pfctt-layout (as FESTIM's; <name> = name of the input folder):
  <input folder>/lem_<name>/
    results_<name>/sim_*.json            per-bin results in FESTIM's format (+ an "lem" key: phases, settings, runtime)
    profiles_<name>/sim_*_profiles.json  depth profiles in FESTIM's format
    logs/sim_<id>_<job>.out / .err       one log per simulation (and lem_task_*, lem_merge_* from SLURM)
    meta/sim_*.json                      per-bin runtime and summary (marks a bin as finished; used by merge)
    case.json                            inputs, settings, events, bins
    runtime_per_bin.csv, runtime_summary.json   after merge: runtime per bin and of the whole run
Without --pfctt-layout (plain layout) the output goes to --out, with bins/ for the results and profiles/ as npz.
"""
import argparse
import glob
import json
import os
import platform
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lem
import pfctt
from pfctt import run_bin_recorded



def parse_kv(items, cast=str):
    out = {}
    for it in items or []:
        k, v = it.split('=', 1)
        out[k.strip()] = cast(v.strip())
    return out


def _write_json(path, obj, **kw):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(obj, f, **kw)
    os.replace(tmp, path)


def _fl(a, sig=8):
    return [float(f'{v:.{sig}g}') for v in np.asarray(a, dtype=float)]


DEFAULT_DIRS = dict(results='bins', profiles='profiles', meta='meta', logs='logs')


def out_dir(c, key):
    """Folder of one kind of output of a case: results (one json per bin), profiles, meta, logs."""
    return os.path.join(c['out'], c.get('dirs', DEFAULT_DIRS)[key])


def results_dir(folder):
    """The per-bin results of a LEM output folder (bins/ in the plain layout, results_<case>/ in the PFC-TT layout)."""
    cp = os.path.join(folder, 'case.json')
    if os.path.exists(cp):
        return out_dir(json.load(open(cp)), 'results')
    return os.path.join(folder, 'bins')


def parse_ids(spec):
    """'1-31' or '1,4,7-9' or '0-4, 10-15' -> set of Sim. IDs"""
    out = set()
    for part in str(spec).replace(' ', '').split(','):
        if not part:
            continue
        lo, _, hi = part.strip().partition('-')
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


# ---------------------------------------------------------------- prepare
def cmd_prepare(a):
    flux = parse_kv(a.flux)
    folders = a.input_folder
    srcs = [pfctt.resolve_input_folder(f, a.scenario, a.input_table, a.materials, flux) for f in folders]
    r = srcs[0]
    st = lem.Settings(h0=a.h0 * 1e-9, growth=a.growth, wait=a.wait, isotope_exchange=a.isotope_exchange,
                      dt_max_pulse=a.dt_max_pulse, T_coolant=a.T_coolant)
    run_st = pfctt.RunSettings(n_ramp=a.n_ramp, n_ss=a.n_ss, n_wait=a.n_wait, n_bake=a.n_bake,
                               n_prof=0 if a.no_profiles else a.n_prof,
                           T_bake=float(r['baking_temp']) if r['baking_temp'] else pfctt.RunSettings.T_bake)
    events = pfctt.scenario_events(r['pulses'], r['baking_temp'], st.T_coolant)
    for f, rs in zip(folders[1:], srcs[1:]):            # one case = one time line: the scenarios must agree
        ev = pfctt.scenario_events(rs['pulses'], rs['baking_temp'], st.T_coolant)
        if json.dumps(ev, sort_keys=True, default=float) != json.dumps(events, sort_keys=True, default=float):
            raise SystemExit(f"the scenario of {f} differs from the one of {folders[0]}: run them as separate "
                             f"cases (different --out folders)")
    bins = []
    for k, rs in enumerate(srcs):
        raw = pd.read_csv(rs['input_table'])
        pt0, f0 = next(iter(rs['flux'].items()))
        tab = pfctt.read_bins(rs['input_table'], f0, pt0)
        ids = pfctt.sim_ids(raw)
        sel = tab.index if not a.bins else tab.index[tab['bin'].isin(a.bins)]
        if a.sims:                                       # one range per input folder, e.g. --sims 1-31 32-59
            if len(a.sims) != len(folders):
                raise SystemExit(f"--sims needs one range per input folder ({len(folders)}), got {a.sims}")
            want = parse_ids(a.sims[k])
            sel = [i for i in sel if ids[i] in want]
            if not sel:
                raise SystemExit(f"no Sim. ID of {a.sims[k]} in {rs['input_table']}")
        bad = pfctt.unsupported_boundary_conditions(raw.loc[list(sel)], ids)
        if bad:
            lines = '\n'.join(f"  Sim. ID {sid}: {col} = '{v}'" for sid, col, v in bad[:20])
            raise SystemExit(f"{rs['input_table']}: the LEM has c = 0 at the plasma-facing surface ('Dirichlet - 0 "
                             f"concentration + Implantation') and c = 0 or no flux at the rear ('Dirichlet - 0 "
                             f"concentration', 'Neumann - no flux'); recombination (Robin) is not implemented "
                             f"(empty cells are PFC-TT's defaults: Robin at the front, no flux at the rear):\n{lines}" + (f"\n  ... and {len(bad) - 20} more" if len(bad) > 20 else ""))
        for i in sel:
            bins.append(dict(row=int(i), source=k, sim_id=ids[i],
                             sim=pfctt.sim_name(i, dict(bin=tab.loc[i, 'bin'], mode=raw.loc[i, 'mode'],
                                                        material=raw.loc[i, 'Material']), ids[i]),
                             bin=int(tab.loc[i, 'bin']), loc=tab.loc[i, 'loc'], mode=tab.loc[i, 'mode'] or 'None',
                             material=str(raw.loc[i, 'Material']).strip(), A=float(tab.loc[i, 'A'])))
    dup = sorted({b['sim'] for b in bins if sum(c['sim'] == b['sim'] for c in bins) > 1})
    if dup:
        raise SystemExit(f"the same simulation name appears in more than one input folder: {dup[:5]} "
                         f"(give the bins different 'Sim. ID's)")
    material_names = sorted({b['material'] for b in bins})
    mats = {name: pfctt.read_materials(srcs[next(b['source'] for b in bins if b['material'] == name)]['materials'],
                                     material=name, overrides=parse_kv(a.override, float))
            for name in material_names}
    temperature_models = {}
    for name in material_names:
        try:
            temperature_models[name] = lem.TEMPERATURE_MODELS[lem.temperature_kind(name)]
        except ValueError as err:
            raise SystemExit(str(err))
    default_mat = mats.get('W', next(iter(mats.values())))
    if a.pfctt_layout:
        # like a FESTIM run: <input folder>/lem_<name>/{results_<name>, profiles_<name>, logs}, <name> = input folder
        name = os.path.basename(os.path.normpath(r['folder']))
        out = os.path.abspath(a.out or os.path.join(r['folder'], f'lem_{name}'))
        dirs = dict(results=f'results_{name}', profiles=f'profiles_{name}', meta='meta', logs='logs')
        case_name = a.case or name
    else:
        if not a.out:
            raise SystemExit('--out is needed (or --pfctt-layout, which writes into the input folder)')
        out = os.path.abspath(a.out)
        dirs = dict(DEFAULT_DIRS)
        case_name = a.case or os.path.basename(out.rstrip('/'))
    for d in dirs.values():
        os.makedirs(os.path.join(out, d), exist_ok=True)
    case = dict(case=case_name, out=out, dirs=dirs, profile_format='festim_json' if a.pfctt_layout else 'npz',
                created=time.strftime('%Y-%m-%d %H:%M:%S'),
                inputs=dict(input_folder=r['folder'], scenario=r['scenario'], input_table=r['input_table'],
                            materials=r['materials'], flux=r['flux'], overrides=parse_kv(a.override, float)),
                sources=[dict(input_folder=rs['folder'], scenario=rs['scenario'], input_table=rs['input_table'],
                              materials=rs['materials'], flux=rs['flux']) for rs in srcs],
                settings=dict(st.as_dict(), **run_st.as_dict()), save_profiles=run_st.n_prof > 0,
                n_traps=len(default_mat.traps),
                n_traps_by_material={name: len(mat.traps) for name, mat in mats.items()},
                temperature_models=temperature_models,
                version=lem.__version__, events=events, bins=bins)
    # an existing run in the same folder: continue it only if it was made the same way, else rerun with --force
    old_p = os.path.join(out, 'case.json')
    meta_d = os.path.join(out, dirs['meta'])
    done = sorted(f for f in os.listdir(meta_d) if f.endswith('.json')) if os.path.isdir(meta_d) else []
    if done:
        old = json.load(open(old_p)) if os.path.exists(old_p) else {}
        keys = ('settings', 'save_profiles', 'events', 'inputs', 'version')
        changed = [k for k in keys if json.dumps(old.get(k), sort_keys=True, default=float)
                   != json.dumps(case[k], sort_keys=True, default=float)]
        if a.force:
            for f in done:
                os.remove(os.path.join(meta_d, f))
            print(f"--force: the {len(done)} finished sim(s) in {out} will be run again (their files are overwritten)")
        elif changed:
            raise SystemExit(f"{out} has {len(done)} finished sim(s) made with other {', '.join(changed)}. "
                             f"Rerun them all with --force (slurm_lem_jobs.sh: FORCE=1), or use another output folder.")
        else:
            print(f"{out}: {len(done)} sim(s) finished already with the same settings; only the others will run "
                  f"(--force to rerun all)")
    _write_json(old_p, case, indent=1)
    days = sum(pfctt.event_duration(e, run_st) for e in events) / 86400
    n = dict(pulse=0, wait=0, bake=0)
    for e in events:
        n[e['type']] = n.get(e['type'], 0) + 1
    if len(srcs) > 1:
        for k, rs in enumerate(srcs):
            kb = [b for b in bins if b['source'] == k]
            print(f"  input folder {k}: {rs['folder']}: {len(kb)} bins, Sim. IDs "
                  f"{min(b['sim_id'] for b in kb)}-{max(b['sim_id'] for b in kb)}")
    locs = {}
    for b in bins:
        locs[str(b['loc'])] = locs.get(str(b['loc']), 0) + 1
    for name, model in temperature_models.items():
        print(f"  temperature model for {name}: {model}")
    print(f"{case['case']}: {len(bins)} bins ({', '.join(f'{v} {k}' for k, v in locs.items())}), {n['pulse']} pulses, {n['wait']} waits, {n['bake']} bakes, "
          f"{days:.1f} days -> {os.path.join(out, 'case.json')}")
    return case


def sources(c):
    """Input folders of a case: case['sources'] (several folders) or case['inputs'] (one, older cases)."""
    return c.get('sources') or [dict(c['inputs'])]


def load_case(path):
    """Case, settings and, per input folder: raw table, materials {name: material}, bin tables {ptype: table}."""
    c = json.load(open(path))
    st = lem.Settings.from_dict(c['settings'])
    rs = pfctt.RunSettings.from_dict(dict({k: c[k] for k in ('n_tot', 'n_prof') if k in c}, **c['settings']))  # old cases
    src = []
    for k, s in enumerate(sources(c)):
        raw = pd.read_csv(s['input_table'])
        names = {b.get('material', str(raw.loc[b['row'], 'Material']).strip()) for b in c['bins']
                 if b.get('source', 0) == k}
        mats = {name: pfctt.read_materials(s['materials'], material=name, overrides=c['inputs']['overrides'])
                for name in names}
        tabs = {pt: pfctt.read_bins(s['input_table'], f, pt) for pt, f in s['flux'].items()}
        src.append(dict(raw=raw, mats=mats, tabs=tabs))
    return c, st, rs, src


# ---------------------------------------------------------------- run
def pfctt_json(c, b, raw, ser, st, info):
    """PFC-TT per-bin JSON (per unit area: m^-2, m^-2 s^-1), plus the 'lem' key."""
    n = len(ser['t']); sh = ser['shares']
    out = {}
    out['D'] = {'data': _fl(ser['mobile_D'])}
    out['D_inlet_flux'] = {'data': _fl(ser['D_inlet_flux'])}
    out['D_outlet_flux'] = {'data': _fl(ser['D_outlet_flux'])}
    out['T'] = {'data': _fl(ser['mobile_T'])}
    out['T_inlet_flux'] = {'data': _fl(ser['T_inlet_flux'])}
    out['T_outlet_flux'] = {'data': _fl(ser['T_outlet_flux'])}
    for k in range(sh.shape[1]):                                   # D and T of each trap, as the model holds them
        out[f'trap{k + 1}_D'] = {'data': _fl(ser['trap_D'][:, k])}
        out[f'trap{k + 1}_T'] = {'data': _fl(ser['trap_T'][:, k])}
    out['t'] = _fl(ser['t'], 12)
    mode = str(raw['mode']) if isinstance(raw['mode'], str) else 'None'
    out.update(sim_id=b.get('sim_id', b['row'] + 1), flux_id=b['bin'], mode=mode, material=str(raw['Material']),
               location=str(raw['location']), thickness=float(raw['Thickness (m)']),
               cu_thickness=float(raw['Cu thickness (m)']), ion_scaling_factor=float(raw['f (ion flux scaling factor)']),
               surface_area=float(raw['Surface area (m^2)']), parent_bin_surf_area=float(raw['S. Area parent bin (m^2)']))
    cfg = {}
    for k_out, k_in in (('rtol', 'rtol'), ('atol', 'atol'), ('fp_max_stepsize', 'FP max. stepsize (s)'),
                        ('max_stepsize_no_fp', 'Max. stepsize no FP (s)'),
                        ('bc_plasma_facing_surface', 'BC Plasma Facing Surface'), ('bc_rear_surface', 'BC rear surface')):
        if k_in in raw.index:
            v = raw[k_in]
            cfg[k_out] = v.item() if hasattr(v, 'item') else v
    out['bin_configuration'] = cfg
    out['temperature_at_x0'] = _fl(ser['T_s'], 7)
    out['temperature_at_rear'] = _fl(ser['T_r'], 7)
    out['lem'] = dict(
        version=lem.__version__, case=c['case'], settings=c['settings'],
        temperature_model=c.get('temperature_models', {}).get(
            b.get('material', str(raw['Material']).strip()), 'surface_temperature'),
        phase=ser['phase'], event=[int(v) for v in ser['event']],
        trapped_T=_fl(ser['trapped_T']), trapped_D=_fl(ser['trapped_D']), c_s=_fl(ser['c_s'], 6), X_m=_fl(ser['X_m'], 6),
        runtime=info,
        notes=['per unit area: inventories in m^-2, fluxes in m^-2 s^-1',
               'trapped inventory per trap: the real trap populations of the model',
               'inlet flux: diffusive flux out through the plasma-facing surface (positive = out), outlet flux: out through the rear',
               'temperature_at_rear: W linear profile to the rear temperature (as PFC-TT), boron uniform'])
    return out


def festim_profiles(p, phases=None, with_lem=True):
    """Profiles in the format of PFC-TT's FESTIM runs: {D_profile, T_profile, trap<k>_D_profile, trap<k>_T_profile},
    each {x, t, data[t][x]} in m^-3, plus 'lem' (phase and event of every time). x = cell centres (m); unlike
    FESTIM's trap profiles (two values per node, DG elements) every profile here has one value per cell."""
    x, t = np.asarray(p['x']), np.asarray(p['t'])
    sel = np.ones(len(t), bool) if not phases else np.isin(p['phase'], phases)
    mob, mobT = np.asarray(p['mobile'], float), np.asarray(p['mobile_T'], float)
    mk = lambda d: dict(x=_fl(x, 7), t=_fl(t[sel], 12), data=[_fl(r, 6) for r in d[sel]])
    out = dict(D_profile=mk(np.clip(mob - mobT, 0, None)), T_profile=mk(mobT))
    traps, trapsT = np.asarray(p['traps'], float), np.asarray(p['traps_T'], float)
    for k in range(traps.shape[2]):
        out[f'trap{k + 1}_D_profile'] = mk(np.clip(traps[:, :, k] - trapsT[:, :, k], 0, None))
        out[f'trap{k + 1}_T_profile'] = mk(trapsT[:, :, k])
    if with_lem:     # FESTIM's files have only the profiles; this extra key is left out in the PFC-TT layout
        out['lem'] = dict(phase=[str(v) for v in np.asarray(p['phase'])[sel]],
                          event=[int(v) for v in np.asarray(p['event'])[sel]], units='m^-3; x = cell centres (m)')
    return out


def _job_label():
    """SLURM job id as in PFC-TT's log names (array tasks: <array job>_<task>), or 'local'."""
    if os.environ.get('SLURM_ARRAY_JOB_ID'):
        return f"{os.environ['SLURM_ARRAY_JOB_ID']}_{os.environ.get('SLURM_ARRAY_TASK_ID', '0')}"
    return os.environ.get('SLURM_JOB_ID', 'local')


def bin_log_header(c, b, spec, st, rs, raw_row):
    """Text at the top of a bin's log: inputs, bin, implantation, material, boundary conditions, settings."""
    S = c.get('sources', [c['inputs']])[b.get('source', 0)]
    L = ['=' * 60, f"LEM {lem.__version__}: Sim ID {b.get('sim_id')} ({b['sim']})", '=' * 60,
         f"Using input directory: {S['input_folder']}", f"  scenario:    {S['scenario']}",
         f"  input table: {S['input_table']}", f"  materials:   {S['materials']}",
         f"  flux files:  {S['flux']}", '',
         f"Running Sim ID {b.get('sim_id')} (bin {b['bin']})",
         f"  Material: {b['material']}", f"  Mode: {b['mode']}", f"  Location: {b['loc']}",
         f"  Thickness: {spec.thickness * 1e3:.4g} mm", f"  Surface area: {spec.area:.4f} m²",
         f"  Cu thickness: {spec.cu_thickness * 1e3:.4g} mm",
         f"  Rear: {'c = 0 (Dirichlet)' if spec.rear_bc == 'dirichlet' else 'no flux (Neumann)'}"]
    for col, lab in (('f (ion flux scaling factor)', 'f (ion flux scaling factor)'),):
        if col in raw_row.index:
            L.append(f"  {lab}: {raw_row[col]}")
    for ptype, ft in spec.flat_top.items():
        imp = ft.implanted()
        L.append(f"  Flat top ({ptype}): ion flux {ft.flux_ion:.4e}, atom flux {ft.flux_atom:.4e} part/m²/s, "
                 f"heat {ft.heat:.4e} W/m²")
        for sp in ('ion', 'atom'):
            if imp['G_' + sp] > 0:
                E, ang = getattr(ft, 'E_' + sp), getattr(ft, 'angle_' + sp)
                refl = 1 - imp['G_' + sp] / getattr(ft, 'flux_' + sp)
                L.append(f"    {sp}s: E={E:.2f} eV, α={ang:.2f}°: range {imp['R_' + sp] * 1e9:.3f} nm, width "
                         f"{st.width_ratio * imp['R_' + sp] * 1e9:.3f} nm, reflection {refl:.4f}")
    m = spec.material
    L += ['', f"Material {m.name}: D_0={m.D0:.4e} m²/s, E_D={m.E_D:.4f} eV, "
              f"temperature model {c.get('temperature_models', {}).get(b['material'], m.temperature_model)}"]
    for k, tr in enumerate(m.traps, 1):
        L.append(f"  Trap {k}: n={tr.n:.4e} m^-3, k_0={tr.k0:.4g}, E_k={tr.E_k}, p_0={tr.p0:.4g}, E_p={tr.E_p}")
    for col in ('BC Plasma Facing Surface', 'BC rear surface'):
        if col in raw_row.index:
            L.append(f"  {col}: {raw_row[col]}")
    L += ['', f"Settings: wait={st.wait}, isotope_exchange={st.isotope_exchange}, h0={st.h0 * 1e9:.3g} nm, "
              f"growth={st.growth}, dt0={st.dt0} s, dt_max pulse/wait le/kinetic/bake={st.dt_max_pulse}/"
              f"{st.dt_max_wait}/{st.dt_max_kinetic}/{st.dt_max_bake} s, newton_rtol={st.newton_rtol}",
          f"  output points: n_ramp={rs.n_ramp}, n_ss={rs.n_ss}, n_wait={rs.n_wait}, n_bake={rs.n_bake}, "
          f"n_prof={rs.n_prof}", '']
    return '\n'.join(L) + '\n'


def run_bins(case_path, which=None, force=False, quiet=False):
    """Run the bins with these indices in case['bins'] (all if None). Every bin gets its own log files
    (logs/sim_<id>_<job>.out and .err); a bin that fails is reported there and the others still run."""
    import traceback
    import warnings
    c, st, rs, src = load_case(case_path)
    todo = [b for i, b in enumerate(c['bins']) if which is None or i in which]
    festim = c.get('profile_format') == 'festim_json'
    done, failed = [], []
    for b in todo:
        S = src[b.get('source', 0)]
        raw, mats, tabs = S['raw'], S['mats'], S['tabs']
        meta_p = os.path.join(out_dir(c, 'meta'), b['sim'] + '.json')
        if os.path.exists(meta_p) and not force:
            if not quiet:
                print(f"{b['sim']}: done already (use --force to rerun)")
            continue
        log_base = os.path.join(out_dir(c, 'logs'), f"sim_{b.get('sim_id', b['row'] + 1)}_{_job_label()}")
        with open(log_base + '.out', 'w') as log, open(log_base + '.err', 'w') as err, \
                warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            try:
                rws = {pt: t.loc[b['row']] for pt, t in tabs.items()}
                material = b.get('material', str(raw.loc[b['row'], 'Material']).strip())
                spec = pfctt.bin_spec(rws, mats[material], name=b['sim'])
                log.write(bin_log_header(c, b, spec, st, rs, raw.loc[b['row']])); log.flush()
                started = time.time()
                log.write(f"Running ({time.strftime('%Y-%m-%d %H:%M:%S')}, host {platform.node()}) ...\n"); log.flush()
                ser, prof, info = run_bin_recorded(spec, c['events'], st, rs, c['save_profiles'])
                w0 = time.perf_counter()
                res_p = os.path.join(out_dir(c, 'results'), b['sim'] + '.json')
                _write_json(res_p, pfctt_json(c, b, raw.loc[b['row']], ser, st, info))
                prof_p = None
                if prof:
                    if festim:
                        prof_p = os.path.join(out_dir(c, 'profiles'), b['sim'] + '_profiles.json')
                        _write_json(prof_p, festim_profiles(prof, with_lem=False))
                    else:
                        prof_p = os.path.join(out_dir(c, 'profiles'), b['sim'] + '_profiles.npz')
                        np.savez_compressed(prof_p[:-4] + '.tmp.npz', **prof)
                        os.replace(prof_p[:-4] + '.tmp.npz', prof_p)
                info['write_s'] = time.perf_counter() - w0
                I_T = ser['trapped_T'] + ser['mobile_T']; I_D = ser['trapped_D'] + ser['mobile_D']
                meta = dict(b, runtime=info, host=platform.node(), task=os.environ.get('SLURM_ARRAY_TASK_ID'),
                            job=os.environ.get('SLURM_JOB_ID'), started=started, finished=time.time(),
                            final=dict(T_m2=float(I_T[-1]), D_m2=float(I_D[-1]), T_max_m2=float(I_T.max()),
                                       D_max_m2=float(I_D.max()), front_depth_m=info['front_depth_m']))
                _write_json(meta_p, meta, indent=1)
                log.write('\n' + '=' * 60 + '\n✓ Simulation complete!\n'
                          f"  Quantities saved to: {res_p}\n"
                          + (f"  Profiles saved to: {prof_p}\n  Profile export times: {info['n_profiles']} timesteps\n"
                             if prof_p else '')
                          + f"  Output points: {info['n_points']}; calls of Wall.step: {info['n_calls']}; "
                            f"sub-steps: {info['n_steps']}; failed (retried) sub-steps: {info['n_failed_substeps']}; "
                            f"fallbacks: {info['n_budget_flags']}\n"
                          + ''.join(f"  fallback at t = {t:.6g} s ({mode}): {m}\n" for t, mode, m in info['fallbacks'])
                          + f"  Total runtime: {info['wall_s']:.2f} seconds = {info['wall_s'] / 60:.2f} minutes "
                          f"(+ {info['write_s']:.2f} s writing)\n" + '=' * 60 + '\n')
                done.append(b['sim'])
                if not quiet:
                    print(f"{b['sim']}: {info['wall_s']:.1f} s run + {info['write_s']:.1f} s write, "
                          f"{info['n_points']} points, {info['n_profiles']} profiles", flush=True)
                if info.get('n_budget_flags'):
                    msg = (f"{b['sim']}: {info['n_budget_flags']} step(s) used the fallback sub-step "
                           f"(times and reasons at the end of {log_base}.out)")
                    err.write(msg + '\n'); print(msg, flush=True)
            except Exception:
                tb = traceback.format_exc()
                err.write(tb); log.write('\n✗ Simulation failed, see ' + log_base + '.err\n')
                print(f"{b['sim']}: FAILED (see {log_base}.err)\n{tb}", flush=True)
                failed.append(b['sim'])
            for w in caught:
                err.write(f"{w.filename}:{w.lineno}: {w.category.__name__}: {w.message}\n")
    if failed:
        raise SystemExit(f"{len(failed)} bin(s) failed: {', '.join(failed)}")
    return done


def cmd_run(a):
    c = json.load(open(a.case))
    which = None
    if a.sims:
        which = {i for i, b in enumerate(c['bins']) if b.get('sim_id', b['row'] + 1) in set(a.sims)}
    elif a.rows:
        if len(sources(c)) > 1:
            raise SystemExit('this case has several input folders: select bins with --sims (Sim. IDs)')
        which = {i for i, b in enumerate(c['bins']) if b['row'] in set(a.rows)}
    else:
        task = a.task if a.task is not None else os.environ.get('SLURM_ARRAY_TASK_ID')
        if task is not None:
            task = int(task)
            which = set(range(task * a.chunk, min((task + 1) * a.chunk, len(c['bins']))))
            if not which:
                print(f'task {task}: no bins (chunk {a.chunk}, {len(c["bins"])} bins)'); return
    run_bins(a.case, which, a.force)


def _work(args):
    case, index, force = args
    return run_bins(case, {index}, force, quiet=True)


def cmd_local(a):
    from concurrent.futures import ProcessPoolExecutor, as_completed
    c = json.load(open(a.case))
    t0 = time.perf_counter()
    jobs = [(a.case, i, a.force) for i in range(len(c['bins']))]
    if a.jobs > 1:
        with ProcessPoolExecutor(max_workers=a.jobs) as ex:
            for k, f in enumerate(as_completed([ex.submit(_work, j) for j in jobs])):
                for s in f.result():
                    print(f'[{k + 1}/{len(jobs)}] {s}', flush=True)
    else:
        for j in jobs:
            _work(j)
    wall = time.perf_counter() - t0
    print(f'{len(jobs)} bins in {wall:.0f} s wall with {a.jobs} process(es)')
    cmd_merge(argparse.Namespace(case=a.case, wall=wall, workers=a.jobs))


# ---------------------------------------------------------------- merge
def cmd_merge(a):
    """Collect the runtimes of the finished bins: runtime_per_bin.csv and runtime_summary.json."""
    c = json.load(open(a.case))
    out = c['out']
    rt, missing, stamps = [], [], []
    for b in c['bins']:
        mp = os.path.join(out_dir(c, 'meta'), b['sim'] + '.json')
        if not os.path.exists(mp):
            missing.append(b['sim']); continue
        m = json.load(open(mp))
        if 'started' in m and 'finished' in m:
            stamps.append((m['started'], m['finished']))
        r = m['runtime']
        rt.append(dict(sim=b['sim'], sim_id=b.get('sim_id', b['row'] + 1), source=b.get('source', 0), bin=b['bin'],
                       loc=b['loc'], mode=b['mode'], n_cells=r['n_cells'],
                       wall_s=r['wall_s'], cpu_s=r['cpu_s'], write_s=r.get('write_s', np.nan),
                       **{k: v for k, v in r['time_by_phase_s'].items()}, n_points=r['n_points'],
                       n_profiles=r['n_profiles'], host=m.get('host'), task=m.get('task')))
    if not rt:
        print('no finished bins'); return
    R = pd.DataFrame(rt).sort_values('wall_s', ascending=False)
    R.to_csv(os.path.join(out, 'runtime_per_bin.csv'), index=False)
    phases = [k for k in R.columns if k.startswith(('pulse_', 'wait', 'bake_'))]
    per_task = R.groupby('task', dropna=False)['wall_s'].sum() if R['task'].notna().any() else None
    summ = dict(case=c['case'], n_bins=len(R), missing=missing,
                total_cpu_s=float(R.cpu_s.sum()), sum_wall_s=float(R.wall_s.sum()),
                mean_wall_s=float(R.wall_s.mean()), median_wall_s=float(R.wall_s.median()),
                slowest=R.head(5)[['sim', 'loc', 'wall_s']].to_dict('records'),
                fastest=R.tail(3)[['sim', 'loc', 'wall_s']].to_dict('records'),
                time_by_phase_s={k: float(R[k].sum()) for k in phases},
                write_s=float(R.write_s.sum()),
                slowest_array_task_s=float(per_task.max()) if per_task is not None else None,
                local_wall_s=getattr(a, 'wall', None), local_workers=getattr(a, 'workers', None),
                elapsed_s=(max(f for _, f in stamps) - min(s for s, _ in stamps)) if stamps else None,
                first_bin_started=time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(min(s for s, _ in stamps)))
                if stamps else None,
                last_bin_finished=time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(max(f for _, f in stamps)))
                if stamps else None,
                settings=dict((k, c['settings'][k]) for k in ('n_ramp', 'n_ss', 'n_wait', 'n_bake', 'h0', 'growth', 'wait', 'dt_max_pulse') if k in c['settings']))
    _write_json(os.path.join(out, 'runtime_summary.json'), summ, indent=1)
    print(f"{c['case']}: {len(R)} bins, {len(missing)} missing")
    print(f"runtime: {summ['total_cpu_s']:.0f} s CPU in total, per bin mean {summ['mean_wall_s']:.1f} s, "
          f"slowest {R.wall_s.iloc[0]:.1f} s ({R.sim.iloc[0]})")
    if summ['elapsed_s'] is not None:
        print(f"whole run: {summ['elapsed_s']:.0f} s ({summ['elapsed_s'] / 60:.1f} min) from the first bin's start "
              f"({summ['first_bin_started']}) to the last bin's end ({summ['last_bin_finished']})")


# ---------------------------------------------------------------- profiles to PFC-TT json
def cmd_profiles_json(a):
    """npz profiles (plain layout) -> json in FESTIM's format, next to them."""
    c = json.load(open(a.case))
    sims = a.sim or [b['sim'] for b in c['bins']]
    for s_ in sims:
        src = os.path.join(out_dir(c, 'profiles'), s_ + '_profiles.npz')
        if not os.path.exists(src):
            print(f"{s_}: no npz profiles (in the PFC-TT layout they are written as json already)"); continue
        dst = os.path.join(out_dir(c, 'profiles'), s_ + '_profiles.json')
        _write_json(dst, festim_profiles(np.load(src), a.phase))
        print(dst)


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('prepare', help='read a PFC-TT input folder and write case.json')
    p.add_argument('--input-folder', required=True, nargs='+',
                   help='one or more PFC-TT input folders (several: same scenario, bins go into one case)')
    p.add_argument('--scenario', help='scenario script (default: the only *.py in the folder that builds a Scenario)')
    p.add_argument('--input-table'); p.add_argument('--materials')
    p.add_argument('--flux', nargs='*', metavar='PTYPE=FILE', help="flux file per pulse type, overriding the scenario's")
    p.add_argument('--override', nargs='*', metavar='KEY=VALUE', help='material overrides: D0, E_D, k_0, E_k, p_0, E_p')
    p.add_argument('--out', help='output folder (default with --pfctt-layout: <input folder>/lem_<name>)')
    p.add_argument('--case', help='case name (default: name of --out; with --pfctt-layout the input folder name)')
    p.add_argument('--pfctt-layout', action='store_true',
                   help='write like a FESTIM run of PFC-TT: <input folder>/lem_<name>/ with results_<name>/ '
                        '(sim_*.json), profiles_<name>/ (sim_*_profiles.json, FESTIM format) and logs/ '
                        '(sim_<id>_<job>.out/.err)')
    p.add_argument('--bins', nargs='*', type=int, help='only these bin numbers')
    p.add_argument('--sims', nargs='*', metavar='IDS',
                   help="Sim. IDs to take from each input folder, one per folder in the same order, e.g. 1-31 32-59")
    p.add_argument('--n-ramp', type=int, default=50, help='output points in each ramp side of a pulse')
    p.add_argument('--n-ss', type=int, default=10, help='output points in the flat top of a pulse')
    p.add_argument('--n-wait', type=int, default=50, help='output points in a wait (log-spaced)')
    p.add_argument('--n-bake', type=int, default=10, help='output points in each bake phase')
    p.add_argument('--h0', type=float, default=0.02, help='first cell at the surface (nm)')
    p.add_argument('--growth', type=float, default=1.03, help='cell width ratio')
    p.add_argument('--wait', default='kinetic', choices=['kinetic', 'le'],
                   help="waits: 'kinetic' = McNabb-Foster with trapping kinetics (default), 'le' = local "
                        "equilibrium")
    p.add_argument('--isotope-exchange', default='kinetic', choices=['kinetic', 'instant'],
                   help="D/T exchange in the traps: 'kinetic' = each trap at its detrapping rate (default), "
                        "'instant' = every trap takes the mobile mix at once (as before 2026-11-23)")
    p.add_argument('--dt-max-pulse', type=float, default=1.0, help='largest time step in a pulse (s)')
    p.add_argument('--T-coolant', type=float, default=343.0)
    p.add_argument('--n-prof', type=int, default=3, help='profile outputs per phase')
    p.add_argument('--no-profiles', action='store_true')
    p.add_argument('--force', action='store_true',
                   help='the output folder has finished sims: run them all again (otherwise only missing ones run, '
                        'and only if the settings are the same)')
    p.set_defaults(fn=cmd_prepare)
    p = sub.add_parser('run', help='run bins of a case (one SLURM array task)')
    p.add_argument('--case', required=True)
    p.add_argument('--task', type=int, help='array task index (default $SLURM_ARRAY_TASK_ID)')
    p.add_argument('--chunk', type=int, default=1, help='bins per task')
    p.add_argument('--rows', nargs='*', type=int, help='input_table rows (0-based) to run instead of a task')
    p.add_argument('--sims', nargs='*', type=int, help="Sim. IDs to run instead of a task")
    p.add_argument('--force', action='store_true', help='rerun bins that are done')
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser('local', help='run all bins here, then merge')
    p.add_argument('--case', required=True); p.add_argument('--jobs', type=int, default=os.cpu_count() or 1)
    p.add_argument('--force', action='store_true')
    p.set_defaults(fn=cmd_local)
    p = sub.add_parser('merge', help='collect the runtimes of the bins')
    p.add_argument('--case', required=True)
    p.set_defaults(fn=cmd_merge)
    p = sub.add_parser('profiles-json', help='write PFC-TT style <sim>_profiles.json from the npz')
    p.add_argument('--case', required=True); p.add_argument('--sim', nargs='*', help='sim names (default: all)')
    p.add_argument('--phase', nargs='*', help='only these phases (RU SS RD WAIT BAKE_RU BAKE_SS BAKE_RD)')
    p.set_defaults(fn=cmd_profiles_json)
    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()

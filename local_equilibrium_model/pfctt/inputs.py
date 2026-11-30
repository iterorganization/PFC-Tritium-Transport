"""PFC-TT input files -> core objects: materials.csv -> lem.Material, input_table.csv + binned SOLPS flux file ->
one table row per (sub-)bin -> lem.BinSpec."""
import os

import numpy as np
import pandas as pd

import lem

from .folder import rear_condition


def read_materials(path, material='W', overrides=None):
    """One material block of a PFC-TT materials.csv (blocks of 3 columns per material) as a lem.Material.
    Trap densities are given as fractions of Mat_density there. overrides: e.g. {'D0': 4.1e-7, 'E_D': 0.39,
    'k_0': 7.1e-16}; 'k_0', 'E_k', 'p_0', 'E_p' are applied to every trap."""
    raw = pd.read_csv(path, header=None)
    col = None
    for c in range(0, raw.shape[1], 3):
        if str(raw.iloc[0, c]).strip() == 'Material_name' and str(raw.iloc[0, c + 1]).strip() == material:
            col = c
            break
    if col is None:
        raise ValueError(f'material {material} not found in {path}')
    m, traps, cur = {}, [], None
    for k, v in raw.iloc[:, col:col + 2].values:
        if not isinstance(k, str):
            continue
        k = k.strip()
        if k == 'Trap_density':
            cur = {'n': float(v)}
            traps.append(cur)
        elif cur is not None and k in ('k_0', 'E_k', 'p_0', 'E_p'):
            cur[k] = float(v)
        else:
            m[k] = v
    D0, ED = float(m['D0']), float(m['E_D'])
    for k, v in (overrides or {}).items():
        if k == 'D0':
            D0 = float(v)
        elif k in ('E_D', 'ED'):
            ED = float(v)
        elif k in ('k_0', 'E_k', 'p_0', 'E_p'):
            for t in traps:
                t[k] = float(v)
        else:
            raise KeyError(f'unknown material override {k}')
    density = float(m['Mat_density'])
    return lem.Material(material, D0, ED, [lem.Trap(t['n'] * density, t['k_0'], t['E_k'], t['p_0'], t['E_p'])
                                           for t in traps])


def _column(tab, *names):
    """The first column whose name matches one of names (ignoring case, spaces, dots and underscores)."""
    norm = lambda s: str(s).lower().replace(' ', '').replace('.', '').replace('_', '')
    want = {norm(n) for n in names}
    for c in tab.columns:
        if norm(c) in want:
            return c
    return None


def read_bins(input_table, flux_file, pulse_type='FP'):
    """One row per (sub-)bin of input_table.csv with the flat-top values of flux_file, as PFC-TT uses them
    (hisp plasma_data_handling: get_particle_flux, get_heat):
      ion flux scaled by xi = f S_parent / S_sub (PFC-TT's ion_scaling_factor), atom flux by the atom_view_factor
      (column 'atom_view_factor' if the table has one, else 1), for every pulse type;
      heat: FP: q = heat_total - heat_ion (1 - xi); other pulse types: q = heat_total.
    rear: the LEM's rear_bc from 'BC rear surface' ('dirichlet', 'neumann'; empty = PFC-TT's default, no flux;
    None if the LEM cannot do it). The location is a label only."""
    tab = pd.read_csv(input_table)
    fl = pd.read_csv(flux_file, comment='#').set_index('Bin_Index')
    fin = lambda v: v is not None and np.isfinite(float(v))
    avf_col = _column(tab, 'atom_view_factor', 'atom view factor')
    rear_col = _column(tab, 'BC rear surface')
    out = []
    for i, r in tab.iterrows():
        b = int(r['Bin number'])
        where = f"{os.path.basename(str(input_table))} row {i} (bin {b})"
        if b not in fl.index:
            raise ValueError(f"{where}: bin {b} is not in the flux file {flux_file}")
        f = fl.loc[b]
        Spar, Ssub, fi = r['S. Area parent bin (m^2)'], r['Surface area (m^2)'], r['f (ion flux scaling factor)']
        if not fin(fi):
            fi = 0.0
        xi = fi * Spar / Ssub
        avf = float(r[avf_col]) if avf_col is not None and fin(r[avf_col]) else 1.0
        Gi = max(float(f.Flux_Ion), 0.0) * xi if fin(f.Flux_Ion) else 0.0
        Ga = max(float(f.Flux_Atom), 0.0) * avf if fin(f.Flux_Atom) else 0.0
        if not fin(f.heat_total):
            raise ValueError(f"{where}: no heat_total in the flux file")
        q = float(f.heat_total)
        if pulse_type == 'FP':                                                 # ion heat on the wetted fraction
            q -= (float(f.heat_ion) if fin(f.heat_ion) else 0.0) * (1 - xi)
        L, dCu = r['Thickness (m)'], r['Cu thickness (m)']
        if not (fin(L) and float(L) > 0):
            raise ValueError(f"{where}: thickness {L} is not a positive number")
        dCu = float(dCu) if fin(dCu) else 0.0                                  # empty Cu thickness = no Cu
        ft = lem.FlatTop(flux_ion=Gi, flux_atom=Ga, E_ion=float(f.E_ion), E_atom=float(f.E_atom),
                         angle_ion=float(f.alpha_ion), angle_atom=float(f.alpha_atom), heat=q)
        ft.implanted(where=f'{where}: ')                                       # check now: missing energies
        out.append(dict(row=i, bin=b, mode=r['mode'] if isinstance(r['mode'], str) else '', loc=r['location'],
                        A=float(Ssub), L=float(L), dCu=dCu, xi=xi, atom_view_factor=avf, flat_top=ft,
                        rear=rear_condition(r[rear_col] if rear_col is not None else '')))
    return pd.DataFrame(out)


def bin_spec(rows, material, name=None):
    """lem.BinSpec of one bin from its rows of read_bins, one per plasma type: {pulse type: row}."""
    r = next(iter(rows.values()))
    if r['rear'] is None:
        raise ValueError(f"bin {r['bin']} row {r['row']}: the LEM cannot do its rear boundary condition "
                         "(only 'Dirichlet - 0 concentration' and 'Neumann - no flux')")
    return lem.BinSpec(name=name or f"bin {r['bin']} row {r['row']}", material=material, thickness=r['L'],
                       cu_thickness=r['dCu'], area=r['A'], location=str(r['loc']), rear_bc=r['rear'],
                       flat_top={pt: row['flat_top'] for pt, row in rows.items()})


def is_first_wall(location):
    """Only used to split the totals into FW and Div: 'Div'/'Divertor' (any case) is divertor, every other
    location (FW, Lim, or anything else) is summed as FW. The physics does not depend on the location."""
    return str(location).strip().upper() not in ('DIV', 'DIVERTOR')


def bin_specs(folder, sims=None, pulse_types=None, **resolve_kw):
    """lem.BinSpec of the bins of a PFC-TT input folder (all, or the given Sim. IDs), e.g. to set up a lem.Wall
    for real-time use from a PFC-TT case. pulse_types: which flux files to use (default: all the scenario uses)."""
    from .folder import resolve_input_folder, sim_ids, sim_name
    r = resolve_input_folder(folder, **resolve_kw)
    raw = pd.read_csv(r['input_table'])
    ids = sim_ids(raw)
    tabs = {pt: read_bins(r['input_table'], f, pt) for pt, f in r['flux'].items() if pulse_types is None or pt in pulse_types}
    mats, out = {}, []
    for i in range(len(raw)):
        if sims is not None and ids[i] not in set(sims):
            continue
        name = str(raw.loc[i, 'Material']).strip()
        if name not in mats:
            mats[name] = read_materials(r['materials'], name)
        rows = {pt: t.loc[i] for pt, t in tabs.items()}
        r0 = next(iter(rows.values()))
        out.append(bin_spec(rows, mats[name], name=sim_name(i, dict(bin=r0['bin'], mode=raw.loc[i, 'mode'],
                                                                    material=name), ids[i])))
    return out

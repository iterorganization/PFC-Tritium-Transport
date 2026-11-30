#!/usr/bin/env python3
"""Wall pumping of the LEM run in Simulink (CSV from run_lem_scenario.m) vs the same bins run through PFC-TT with
the LEM (results_<name>/ of lem_<name>/) and, optionally, with FESTIM (results_<name>/).

    python compare_simulink.py lem_simulink_SOLPS012_10D_1T_boron_dt0.1.csv \
        --lem   ~/PFC-Tritium-Transport/simulations/SOLPS012_10D_1T_boron/lem_SOLPS012_10D_1T_boron/results_SOLPS012_10D_1T_boron \
        --festim ~/PFC-Tritium-Transport/simulations/SOLPS012_10D_1T_boron/results_SOLPS012_10D_1T_boron \
        --sims 26 33 44 81 --window 16200 16650 --out pulse10_simulink.png

The PFC-TT results are summed over the given Sim. IDs with their surface areas (the same bins as lem_fp.sims in the
Simulink run). Wall pumping = d(T + D inventory)/dt from differences between output points for every curve (the
Simulink CSV also has the rate at the end of each step, which is plotted as a thin line).
"""
import argparse
import glob
import json
import os

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def summed_inventory(folder, sims):
    """t and area-weighted T + D inventory (mobile + trapped) of the given Sim. IDs in a PFC-TT-style results folder."""
    tot, t_ref = None, None
    for s in sims:
        files = glob.glob(os.path.join(os.path.expanduser(folder), f'sim_{s}_*.json'))
        if len(files) != 1:
            raise SystemExit(f'{folder}: expected one file for Sim. ID {s}, found {len(files)}')
        d = json.load(open(files[0]))
        t = np.asarray(d['t'], float)
        I = sum(np.asarray(d[k]['data'], float) for k in d
                if k in ('D', 'T') or (k.startswith('trap') and isinstance(d[k], dict) and 'data' in d[k]))
        I = I * d['surface_area']
        if tot is None:
            t_ref, tot = t, I
        else:
            tot = tot + np.interp(t_ref, t, I)
    return t_ref, tot


ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('csv')
ap.add_argument('--lem', help='results_<name> folder of the LEM run through PFC-TT')
ap.add_argument('--festim', help='results_<name> folder of the FESTIM run')
ap.add_argument('--sims', nargs='+', type=int, required=True, help='the Sim. IDs of the Simulink run (lem_fp.sims)')
ap.add_argument('--window', nargs=2, type=float, metavar=('T0', 'T1'), help='time window to plot (s)')
ap.add_argument('--out', default='simulink_vs_pfctt.png')
a = ap.parse_args()

sl = pd.read_csv(a.csv)
t = sl['t_s'].to_numpy(); I = (sl['inventory_T'] + sl['inventory_D']).to_numpy()
curves = {'LEM Simulink': (t, I)}
if a.lem:
    curves['LEM PFC-TT'] = summed_inventory(a.lem, a.sims)
if a.festim:
    curves['FESTIM'] = summed_inventory(a.festim, a.sims)

t0, t1 = a.window if a.window else (t[0], t[-1])
fig, ax = plt.subplots(figsize=(8, 5))
style = {'FESTIM': dict(color='tab:orange', lw=2), 'LEM PFC-TT': dict(color='tab:green', lw=2),
         'LEM Simulink': dict(color='k', lw=1.2, ls='--')}
for name, (tt, II) in curves.items():
    m = (tt >= t0 - 1) & (tt <= t1)
    wp = np.diff(II[m]) / np.diff(tt[m])
    ax.plot(tt[m][1:], wp, label=name, **style[name])
m = (t >= t0) & (t <= t1)
ax.plot(t[m], (sl['wall_pumping_T'] + sl['wall_pumping_D']).to_numpy()[m], color='0.5', lw=0.6,
        label='LEM Simulink (rate output)')
ax.axhline(0, color='k', lw=0.8, ls=':')
ax.set(xlabel='time [s]', ylabel='wall pumping [atoms/s]', title=f"Sims {', '.join(map(str, a.sims))}")
ax.grid(alpha=0.3); ax.legend()
plt.tight_layout(); plt.savefig(a.out, dpi=150); print(a.out)

# inventories at the end of the window and the uptake over it
print(f"{'':16s} {'inventory at end':>18s} {'uptake in window':>18s}")
for name, (tt, II) in curves.items():
    print(f"{name:16s} {np.interp(t1, tt, II):18.4e} {np.interp(t1, tt, II) - np.interp(t0, tt, II):18.4e}")

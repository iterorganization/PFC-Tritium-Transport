"""Per-bin comparison of a LEM run with a FESTIM run of the same PFC-TT case (same result format).

  python compare_bins.py --festim <case>/results_<case> --lem <case>/lem_<case>/results_<case> \
      --festim-profiles <case>/profiles_<case> --lem-profiles <case>/lem_<case>/profiles_<case> \
      --pulse 10 --reps 24 31 44 65 --out compare_<case>

For one pulse (--pulse, counted from 1) and the wait after it:
  1. bins_inventory.png: inventory ratio LEM/FESTIM at the end of the pulse and at the end of the wait, against
     each bin's share of the machine inventory (log), coloured by material and location.
  2. bins_pumped.png: amount pumped per phase (ramp-up, flat top, ramp-down, wait), LEM - FESTIM as % of the bin's
     total |amount| over the four phases (a phase that pumps almost nothing does not blow up).
  3. bin_<sim>.png for each --reps bin: inventory and outgassing (inlet flux) over the pulse and the wait, each
     code on its own output times, and the trapped H (all traps, D + T) against depth at the end of the pulse and
     at the end of the wait.
  4. bins.csv: everything per bin.

Amount pumped in a phase (per bin, atoms) = change of the inventory + what left through the rear (outlet flux),
i.e. implanted - outgassed at the plasma-facing surface. It needs no implanted flux, so it is the same for both
codes. Inventory = mobile + all traps, D + T, times the bin's surface area.

Phase times come from the LEM file ('lem' key: phase and event of every output point). FESTIM is read at those
times by interpolation on its own output times (the corners of the waveform are output times of both codes)."""
import argparse
import glob
import json
import os
import re

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

GROUPS = {('B', 'FW'): ('tab:blue', 'o'), ('B', 'Div'): ('tab:cyan', 's'),
          ('W', 'FW'): ('tab:red', '^'), ('W', 'Div'): ('tab:orange', 'D')}


def sim_files(folder, suffix='.json'):
    out = {}
    for f in glob.glob(os.path.join(folder, 'sim_*' + suffix)):
        m = re.match(r'sim_(\d+)_', os.path.basename(f))
        if m:
            out[int(m.group(1))] = f
    return out


def load(f):
    d = json.load(open(f))
    t = np.asarray(d['t'], float)
    arr = lambda k: np.asarray(d[k]['data'], float)
    inv = arr('D') + arr('T')
    k = 1
    while f'trap{k}_D' in d:
        inv = inv + arr(f'trap{k}_D') + arr(f'trap{k}_T')
        k += 1
    out_flux = arr('D_outlet_flux') + arr('T_outlet_flux')
    in_flux = arr('D_inlet_flux') + arr('T_inlet_flux')
    loc = 'Div' if str(d.get('location', '')).strip().lower().startswith('div') else 'FW'
    return dict(t=t, inv=inv, out=out_flux, inn=in_flux, A=float(d['surface_area']), mat=str(d['material']),
                loc=loc, lem=d.get('lem'))


def at(t, y, tq):
    """y at the times tq, on its own grid (interpolation; exact at output times)."""
    return np.interp(tq, t, y)


def integral(t, y, a, b):
    """Integral of y from a to b on its own grid (the end points interpolated)."""
    m = (t > a) & (t < b)
    tt = np.r_[a, t[m], b]
    return np.trapezoid(np.r_[at(t, y, a), y[m], at(t, y, b)], tt)


def phase_times(lem, pulse):
    """Start and end of ramp-up, flat top, ramp-down of pulse number `pulse` (from 1) and of the wait after it."""
    ev, ph = np.asarray(lem['lem']['event']), np.asarray(lem['lem']['phase'])
    t = lem['t']
    pulses = sorted({int(e) for e, p in zip(ev, ph) if p in ('RU', 'SS', 'RD')})
    if pulse > len(pulses):
        raise SystemExit(f'the scenario has {len(pulses)} pulses, not {pulse}')
    e = pulses[pulse - 1]
    tb = {}
    for p in ('RU', 'SS', 'RD'):
        m = (ev == e) & (ph == p)
        if m.any():
            tb[p] = t[m].max()
    m = (ev == e + 1) & (ph == 'WAIT')
    t_end_wait = t[m].max() if m.any() else None
    m = ev < e
    t0 = t[m].max() if m.any() else 0.0
    out, prev = {}, t0
    for p, name in (('RU', 'ramp-up'), ('SS', 'flat top'), ('RD', 'ramp-down')):
        if p in tb:
            out[name] = (prev, tb[p]); prev = tb[p]
    if t_end_wait is not None:
        out['wait'] = (prev, t_end_wait)
    return out


def trapped_profile(f, tq):
    """Trapped H (all traps, D + T) against depth at the profile time nearest tq: (x, y, time used)."""
    d = json.load(open(f))
    keys = sorted(k for k in d if re.match(r'trap\d+_[DT]_profile$', k))
    t = np.asarray(d[keys[0]]['t'], float)
    i = int(np.argmin(np.abs(t - tq)))
    x = np.asarray(d[keys[0]]['x'], float)
    y = sum(np.asarray(d[k]['data'][i], float) for k in keys)
    o = np.argsort(x, kind='stable')
    return x[o], y[o], t[i]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--festim', required=True); ap.add_argument('--lem', required=True)
    ap.add_argument('--festim-profiles'); ap.add_argument('--lem-profiles')
    ap.add_argument('--pulse', type=int, default=10)
    ap.add_argument('--reps', type=int, nargs='*', default=[24, 31, 44, 65])
    ap.add_argument('--out', default='compare_bins')
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    F, L = sim_files(a.festim), sim_files(a.lem)
    sims = sorted(set(F) & set(L))
    if not sims:
        raise SystemExit('no Sim. ID in both folders')
    missing = sorted(set(F) ^ set(L))
    if missing:
        print(f'only in one of the two folders (left out): {missing}')
    lem0 = load(L[sims[0]])
    phases = phase_times(lem0, a.pulse)
    t_pulse_end, t_wait_end = phases['ramp-down'][1], phases['wait'][1]
    print('phases of pulse', a.pulse, {k: tuple(round(v, 3) for v in ab) for k, ab in phases.items()})

    rows = []
    data = {}
    for s in sims:
        f, l = load(F[s]), load(L[s])
        data[s] = (f, l)
        r = dict(sim=s, material=l['mat'], location=l['loc'], area=l['A'])
        for name, tq in (('pulse_end', t_pulse_end), ('wait_end', t_wait_end)):
            r[f'inv_F_{name}'] = l['A'] * at(f['t'], f['inv'], tq)
            r[f'inv_L_{name}'] = l['A'] * at(l['t'], l['inv'], tq)
        for name, (t0, t1) in phases.items():
            for code, d in (('F', f), ('L', l)):
                dI = at(d['t'], d['inv'], t1) - at(d['t'], d['inv'], t0)
                r[f'pumped_{code}_{name}'] = d['A'] * (dI + integral(d['t'], d['out'], t0, t1))
        rows.append(r)

    tot_F = sum(r['inv_F_wait_end'] for r in rows)
    for r in rows:
        r['share'] = r['inv_F_wait_end'] / tot_F
        for name in ('pulse_end', 'wait_end'):
            r[f'ratio_{name}'] = r[f'inv_L_{name}'] / r[f'inv_F_{name}'] if r[f'inv_F_{name}'] > 0 else np.nan
        norm = sum(abs(r[f'pumped_F_{n}']) for n in phases)
        for n in phases:
            r[f'pumped_diff_{n}_pct'] = 100 * (r[f'pumped_L_{n}'] - r[f'pumped_F_{n}']) / norm if norm > 0 else np.nan

    keys = list(rows[0].keys())
    with open(os.path.join(a.out, 'bins.csv'), 'w') as fh:
        fh.write(','.join(keys) + '\n')
        for r in rows:
            fh.write(','.join(f'{r[k]:.6g}' if isinstance(r[k], float) else str(r[k]) for k in keys) + '\n')

    # 1. inventory ratio against share
    fig, axs = plt.subplots(1, 2, figsize=(11, 4.5), sharey=True)
    for ax, name, title in ((axs[0], 'pulse_end', f'end of pulse {a.pulse}'), (axs[1], 'wait_end', 'end of the wait')):
        for (mat, loc), (col, mk) in GROUPS.items():
            g = [r for r in rows if r['material'] == mat and r['location'] == loc]
            if g:
                ax.scatter([r['share'] for r in g], [r[f'ratio_{name}'] for r in g], c=col, marker=mk, s=35,
                           label=f'{mat} {loc}', edgecolor='k', lw=0.4)
        for r in rows:
            if r['sim'] in a.reps or abs(r[f'ratio_{name}'] - 1) > 0.05:
                ax.annotate(str(r['sim']), (r['share'], r[f'ratio_{name}']), fontsize=7, xytext=(3, 3),
                            textcoords='offset points')
        ax.axhline(1, color='k', lw=0.8)
        ax.set(xscale='log', xlabel='share of the machine inventory (FESTIM, end of the wait)', title=title)
        ax.grid(True, which='both', alpha=0.3)
    axs[0].set_ylabel('inventory LEM / FESTIM')
    axs[0].legend(fontsize=9)
    fig.tight_layout(); fig.savefig(os.path.join(a.out, 'bins_inventory.png'), dpi=200); plt.close(fig)

    # 2. pumped amount per phase
    fig, axs = plt.subplots(1, len(phases), figsize=(3.2 * len(phases), 4), sharey=True)
    for ax, n in zip(np.atleast_1d(axs), phases):
        for (mat, loc), (col, mk) in GROUPS.items():
            g = [r for r in rows if r['material'] == mat and r['location'] == loc]
            if g:
                ax.scatter([r['share'] for r in g], [r[f'pumped_diff_{n}_pct'] for r in g], c=col, marker=mk, s=30,
                           label=f'{mat} {loc}', edgecolor='k', lw=0.4)
        ax.axhline(0, color='k', lw=0.8)
        ax.set(xscale='log', title=n, xlabel='share of inventory')
        ax.grid(True, which='both', alpha=0.3)
    np.atleast_1d(axs)[0].set_ylabel('pumped, LEM - FESTIM\n[% of the bin\'s total |pumped|]')
    np.atleast_1d(axs)[0].legend(fontsize=8)
    fig.tight_layout(); fig.savefig(os.path.join(a.out, 'bins_pumped.png'), dpi=200); plt.close(fig)

    # 3. representative bins
    t0, t1 = phases['ramp-up'][0], t_wait_end
    PF = sim_files(a.festim_profiles, '_profiles.json') if a.festim_profiles else {}
    PL = sim_files(a.lem_profiles, '_profiles.json') if a.lem_profiles else {}
    for s in a.reps:
        if s not in data:
            print(f'Sim {s}: not in both result folders'); continue
        f, l = data[s]
        fig, axs = plt.subplots(1, 3, figsize=(15, 4.3))
        for d, lab, st in ((f, 'FESTIM', dict(color='tab:red', lw=2.5)),
                           (l, 'LEM', dict(color='tab:green', lw=1.8, ls='--'))):
            m = (d['t'] >= t0) & (d['t'] <= t1)
            axs[0].plot(d['t'][m] - t0, d['inv'][m], label=lab, **st)
            axs[1].plot(d['t'][m] - t0, d['inn'][m], label=lab, **st)
        for ax in axs[:2]:
            for (p0, p1) in phases.values():
                ax.axvline(p1 - t0, color='0.6', ls=':', lw=0.8)
            ax.set_xlabel(f'time within pulse {a.pulse} [s]'); ax.grid(True, alpha=0.3)
        for ax in axs[:2]:
            ax.set_xlim(0, t1 - t0)
        axs[0].set_ylabel('inventory [m$^{-2}$]'); axs[1].set_ylabel('outgassing (inlet flux) [m$^{-2}$ s$^{-1}$]')
        axs[0].legend()
        if s in PF and s in PL:
            ymax = 0.0
            for tq, ls, when in ((t_pulse_end, '-', 'end of pulse'), (t_wait_end, '--', 'end of wait')):
                for P, lab, col in ((PF, 'FESTIM', 'tab:red'), (PL, 'LEM', 'tab:green')):
                    x, y, tu = trapped_profile(P[s], tq)
                    m = x > 0
                    axs[2].plot(x[m] * 1e9, y[m], color=col, ls=ls, label=f'{lab}, {when} (t = {tu - t0:.0f} s)')
                    ymax = max(ymax, float(np.max(y)))
                    if abs(tu - tq) > 0.01 * max(tq - t0, 1.0):
                        print(f'Sim {s}: {lab} has no profile near t = {tq:g} s; nearest {tu:g} s used')
            axs[2].set(xscale='log', xlabel='depth [nm]', ylabel='trapped H, all traps [m$^{-3}$]', ylim=(0, 1.1 * ymax))
            axs[2].legend(fontsize=7); axs[2].grid(True, which='both', alpha=0.3)
        else:
            axs[2].text(0.5, 0.5, 'no profiles for this bin', ha='center', transform=axs[2].transAxes)
        r = next(r for r in rows if r['sim'] == s)
        fig.suptitle(f"Sim {s}: {r['material']} {r['location']}, inventory LEM/FESTIM = {r['ratio_pulse_end']:.4f} "
                     f"(end of pulse), {r['ratio_wait_end']:.4f} (end of wait)")
        fig.tight_layout(); fig.savefig(os.path.join(a.out, f'bin_{s}.png'), dpi=200); plt.close(fig)

    # summary
    print(f"\n{len(rows)} bins; machine inventory LEM/FESTIM: end of pulse "
          f"{sum(r['inv_L_pulse_end'] for r in rows) / sum(r['inv_F_pulse_end'] for r in rows):.4f}, end of wait "
          f"{sum(r['inv_L_wait_end'] for r in rows) / tot_F:.4f}")
    big = sorted(rows, key=lambda r: -r['share'])
    print('\nlargest bins (share of inventory, ratio at the end of the pulse / wait):')
    for r in big[:10]:
        print(f"  Sim {r['sim']:3d} {r['material']} {r['location']:3s} {100 * r['share']:6.2f} %  "
              f"{r['ratio_pulse_end']:.4f} / {r['ratio_wait_end']:.4f}")
    off = [r for r in rows if abs(r['ratio_wait_end'] - 1) > 0.05 or abs(r['ratio_pulse_end'] - 1) > 0.05]
    print(f'\nbins more than 5 % off: {len(off)}')
    for r in sorted(off, key=lambda r: -r['share']):
        print(f"  Sim {r['sim']:3d} {r['material']} {r['location']:3s} {100 * r['share']:8.4f} %  "
              f"{r['ratio_pulse_end']:.4f} / {r['ratio_wait_end']:.4f}")
    print(f'\nfigures and bins.csv in {a.out}/')


if __name__ == '__main__':
    main()

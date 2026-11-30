"""Run one bin through a PFC-TT scenario with the core model (lem.Wall), with PFC-TT-like outputs.

The scenario is a list of events (pulses, waits, bake-outs; see pfctt/folder.py:scenario_events). Each event is
turned into calls of Wall.step: at every corner of its flux/heat/temperature waveform and at every output time.
Between calls the inputs are linear, so ramps are followed exactly; the model takes its own sub-steps inside.

Output points (RunSettings; they set when results are written, not the solver's time steps):
  * pulses: each ramp side (everything before / after the flat top) is split into n_ramp segments, the flat top
    into n_ss; for piecewise-linear pulses shared among the linear pieces by duration, at least one per piece.
    Results are written at every segment end.
  * waits: n_wait log-spaced times from dt 1e-3 to dt (release is fast at first).
  * bakes: n_bake equally spaced times in each bake phase (ramp-up, flat top, ramp-down).
  Profiles are saved at n_prof of those points per phase: the points nearest j/n_prof of the phase (j = 1..n_prof);
  in waits at dt 10^-(n_prof-1) ... 1e-1, 1.

Per-isotope quantities, in PFC-TT names (per unit area, m^-2 and m^-2 s^-1):
  D, T                  mobile D and T
  trap<k>_X             trapped X in trap k (the real trap populations of the model)
  X_inlet_flux          flux of X leaving through the plasma-facing surface (positive = out), at the output time
  X_outlet_flux         flux of X leaving through the rear (positive = out)
  The implanted flux is not part of either; the inventory changes by implanted - inlet - outlet.
  temperature_at_x0, temperature_at_rear"""
import time
from dataclasses import dataclass, asdict, fields

import numpy as np

import lem

PHASE_CODES = {'ramp-up': 'RU', 'flat top': 'SS', 'ramp-down': 'RD'}


@dataclass
class RunSettings:
    """Settings of the scenario driver (not of the physics)."""
    ramps: bool = True           # linear ramps of flux and heat for pulses given by ru / ss / rd
    n_ramp: int = 50             # output points in each ramp side of a pulse (before / after the flat top)
    n_ss: int = 10               # output points in the flat top
    n_wait: int = 50             # output points in a wait (log-spaced)
    n_bake: int = 10             # output points in each bake phase
    n_prof: int = 3              # profile outputs per phase (0: none)
    T_bake: float = 493.15
    bake_ramp_up: float = 151200.0
    bake_steady: float = 2592000.0
    bake_ramp_down: float = 108000.0

    def as_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        """From a dict; unknown keys are ignored. Reads the old names too (nseg, ss_split, n_tot)."""
        d = dict(d)
        for old, new in (('nseg', 'n_ramp'), ('ss_split', 'n_ss'), ('n_tot', 'n_wait'), ('n_tot', 'n_bake')):
            if old in d and new not in d:
                d[new] = d[old]
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


# ---------------------------------------------------------------- waveforms
def _allocate_steps(durations, total):
    """Share `total` segments among pieces of the given durations: at least one per piece, the rest by duration."""
    durations = np.asarray(durations, dtype=float)
    if total < len(durations):
        raise ValueError(f'{total} segments are fewer than the number of pieces ({len(durations)})')
    extra = (total - len(durations)) * durations / durations.sum()
    counts = 1 + np.floor(extra).astype(int)
    remainder = total - int(counts.sum())
    if remainder:
        order = np.argsort(extra - np.floor(extra))[::-1]
        counts[order[:remainder]] += 1
    return counts


def waveform(p, rs):
    """Flux and heat fractions of a pulse as functions of the time since its start, its corners and duration.
    Without ramps (rs.ramps False) the flux is constant at the level that gives the same dose as the trapezoid
    (lev = (ss + (ru + rd)/2) / duration) and the heat is at its flat-top value."""
    if 'profile' in p:
        prof = p['profile']
        tf = np.asarray(prof['flux']['times'], float); ff = np.asarray(prof['flux']['fractions'], float)
        th = np.asarray(prof['heat']['times'], float); fh = np.asarray(prof['heat']['fractions'], float)
        dur = max(tf[-1], th[-1])
        knots = np.unique(np.concatenate([[0.0, dur], tf, th]))
        return (lambda t: float(np.interp(t, tf, ff, left=0, right=0)),
                lambda t: float(np.interp(t, th, fh, left=0, right=0)), knots, dur)
    ru, ss, rd = p['ru'], p['ss'], p['rd']
    dur = ru + ss + rd
    if rs.ramps and (ru > 0 or rd > 0):
        def f(t):
            if t < ru:
                return t / ru
            if t <= ru + ss:
                return 1.0
            return max(0.0, (dur - t) / rd) if rd > 0 else 0.0
        return f, f, np.unique([0.0, ru, ru + ss, dur]), dur
    lev = (ss + 0.5 * (ru + rd)) / dur if dur > 0 else 0.0
    return (lambda t: lev), (lambda t: 1.0), np.array([0.0, dur]), dur


def pulse_segments(p, rs):
    """Output segments of a pulse: list of (phase, duration). Ramps: n_ramp segments each, flat top: n_ss;
    piecewise-linear pulses: n_ramp before and after the flat top (the highest, then longest plateau), shared
    among the linear pieces by duration (at least one per piece)."""
    if 'profile' in p:
        prof = p['profile']
        tf = np.asarray(prof['flux']['times'], float); ff = np.asarray(prof['flux']['fractions'], float)
        th = np.asarray(prof['heat']['times'], float); fh = np.asarray(prof['heat']['fractions'], float)
        knots = np.unique(np.concatenate([[0.0], tf, th]))
        pieces = list(zip(knots[:-1], knots[1:]))
        durations = np.diff(knots)

        def is_flat(a, b):
            dF = np.interp(b, tf, ff, left=0, right=0) - np.interp(a, tf, ff, left=0, right=0)
            dH = np.interp(b, th, fh, left=0, right=0) - np.interp(a, th, fh, left=0, right=0)
            return abs(dF) <= 1e-9 and abs(dH) <= 1e-9
        flat = np.array([is_flat(a, b) for a, b in pieces])
        runs, i = [], 0
        while i < len(pieces):
            if flat[i]:
                j = i
                while j + 1 < len(pieces) and flat[j + 1]:
                    j += 1
                runs.append((i, j)); i = j + 1
            else:
                i += 1
        if runs:
            level = lambda r: round(float(np.interp(pieces[r[0]][0], tf, ff)), 9)
            length = lambda r: float(durations[r[0]:r[1] + 1].sum())
            r0, r1 = max(runs, key=lambda r: (level(r), length(r)))
            before, ft, after = list(range(0, r0)), list(range(r0, r1 + 1)), list(range(r1 + 1, len(pieces)))
        else:
            i_split = int(np.argmax([np.interp(0.5 * (a + b), tf, ff) for a, b in pieces]))
            before, ft, after = list(range(0, i_split + 1)), [], list(range(i_split + 1, len(pieces)))
        counts = np.zeros(len(pieces), dtype=int)
        for idx, n in ((before, max(1, rs.n_ramp)), (ft, max(1, rs.n_ss)), (after, max(1, rs.n_ramp))):
            if idx:
                counts[idx] = _allocate_steps(durations[idx], max(n, len(idx)))
        labels = ['ramp-up'] * len(before) + ['flat top'] * len(ft) + ['ramp-down'] * len(after)
        segs = []
        for (a, b), lab, count in zip(pieces, labels, counts):
            edges = np.linspace(a, b, int(count) + 1)
            segs += [(lab, u1 - u0) for u0, u1 in zip(edges[:-1], edges[1:])]
        return segs
    if not rs.ramps or (p['ru'] <= 0 and p['rd'] <= 0):
        return [('flat top', p['ru'] + p['ss'] + p['rd'])]
    k, m = max(1, rs.n_ss), max(1, rs.n_ramp)
    return ([('ramp-up', p['ru'] / m)] * m * (p['ru'] > 0)
            + [('flat top', p['ss'] / k)] * k * (p['ss'] > 0)
            + [('ramp-down', p['rd'] / m)] * m * (p['rd'] > 0))


def bake_profile(ev, rs, T_coolant):
    """Temperature of a bake-out vs time since its start, its duration and corners."""
    ev = ev or {}
    Tb = ev.get('T') or rs.T_bake; Tc = T_coolant
    if 'dt' in ev and not any(k in ev for k in ('ru', 'ss', 'rd')):
        return (lambda t: Tb), float(ev['dt']), np.array([0.0, float(ev['dt'])])
    ru, ss, rd = ev.get('ru', rs.bake_ramp_up), ev.get('ss', rs.bake_steady), ev.get('rd', rs.bake_ramp_down)
    dur = ru + ss + rd

    def T_of(t):
        if ru > 0 and t < ru:
            return Tc + (Tb - Tc) * t / ru
        if t <= ru + ss:
            return Tb
        return Tb - (Tb - Tc) * min(1.0, (t - ru - ss) / rd) if rd > 0 else Tc
    return T_of, dur, np.unique([0.0, ru, ru + ss, dur])


def event_duration(ev, rs):
    t = ev['type']
    if t == 'pulse':
        if 'profile' in ev:
            return max(ev['profile'][k]['times'][-1] for k in ('flux', 'heat'))
        return ev['ru'] + ev['ss'] + ev['rd']
    if t == 'wait':
        return ev['dt']
    if t == 'bake':
        if 'dt' in ev and not any(k in ev for k in ('ru', 'ss', 'rd')):
            return ev['dt']
        return ev.get('total', ev.get('ru', rs.bake_ramp_up) + ev.get('ss', rs.bake_steady)
                      + ev.get('rd', rs.bake_ramp_down))
    return 0.0


def _ends(n_seg, n_out):
    """Indices of the segment ends nearest j/n_out of a phase with n_seg segments."""
    if n_seg <= 0 or n_out <= 0:
        return []
    return sorted({max(0, int(round(j * n_seg / n_out)) - 1) for j in range(1, n_out + 1)})


# ---------------------------------------------------------------- recorder
class Recorder:
    def __init__(self, wall, rs, profiles=True):
        self.wall, self.B, self.rs, self.st = wall, wall.bins[0], rs, wall.st
        self.n_prof = rs.n_prof if profiles else 0
        self.cols = {k: [] for k in ('t', 'event', 'phase', 'T_s', 'T_r', 'trapped_T', 'trapped_D', 'mobile_T',
                                     'mobile_D', 'c_s', 'X_m', 'share', 'J_in_T', 'J_in_D', 'J_out_T', 'J_out_D',
                                     'trap_T', 'trap_D')}
        self.prof = {k: [] for k in ('t', 'event', 'phase', 'T_s', 'CT', 'CD', 'mobile', 'mobT', 'traps', 'trapsT',
                                     'c_s', 'X_m', 'share')}
        self.timing = {k: 0.0 for k in ('pulse_RU', 'pulse_SS', 'pulse_RD', 'wait', 'bake_RU', 'bake_SS', 'bake_RD')}
        self.counts = dict(segments=0, steps=0, calls=0, failed=0, budget=0)
        self.fallbacks = []                  # (time at the start of the call (s), mode, message), the first 50

    def _step(self, dt, fs=0.0, hs=0.0, fT=0.0, T=None, pulse_type=None):
        r = self.wall.step(dt, fs, hs, fT, T=T, pulse_type=pulse_type)
        b = r.bins[0]
        self.counts['steps'] += b['substeps']; self.counts['calls'] += 1; self.counts['failed'] += b['failed']
        if b['budget'] is not None:
            self.counts['budget'] += 1
            if len(self.fallbacks) < 50:
                self.fallbacks.append((round(r.t - dt, 6), b['mode'], b['budget']))
        return r

    def _point(self, t, iev, ph, prof):
        s = self.B.snapshot(arrays=prof)
        Ts = np.atleast_1d(np.asarray(self.B.Tc, float))
        c = self.cols
        for k, v in (('t', t), ('event', iev), ('phase', ph), ('T_s', float(Ts[0])), ('T_r', float(Ts[-1])),
                     ('trapped_T', s['trapped_T']), ('trapped_D', s['trapped_D']), ('mobile_T', s['mobile_T']),
                     ('mobile_D', s['mobile_D']), ('c_s', s['c_max']), ('X_m', s['front']),
                     ('share', np.asarray(s['shares'], float)), ('J_in_T', s['J_in_T']), ('J_in_D', s['J_in_D']),
                     ('J_out_T', s['J_out_T']), ('J_out_D', s['J_out_D']),
                     ('trap_T', np.asarray(s['trap_T'], float)), ('trap_D', np.asarray(s['trap_D'], float))):
            c[k].append(v)
        if prof:
            p = self.prof
            for k, v in (('t', t), ('event', iev), ('phase', ph), ('T_s', float(Ts[0])),
                         ('CT', s['CT'].astype(np.float32)), ('CD', s['CD'].astype(np.float32)),
                         ('mobile', s['mobile'].astype(np.float32)), ('mobT', s['mobT'].astype(np.float32)),
                         ('traps', s['traps'].astype(np.float32)), ('trapsT', s['trapsT'].astype(np.float32)),
                         ('c_s', s['c_max']), ('X_m', s['front']), ('share', np.asarray(s['shares'], float))):
                p[k].append(v)

    # ------------------------------------------------------------ events
    def pulse(self, p, t0, iev):
        rs = self.rs
        segs = pulse_segments(p, rs)
        by = {}
        for i, s in enumerate(segs):
            by.setdefault(s[0], []).append(i)
        prof = set()                                         # results at every segment end, profiles at some
        for ph, idx in by.items():
            prof |= {idx[k] for k in _ends(len(idx), self.n_prof)}
        ff, fh, knots, dur = waveform(p, rs)
        fs, hs, fT = p.get('fs', 1.0), p.get('hs', 1.0), float(p.get('fT', 0.0))
        self.wall.restart_steps()
        self._step(0.0, fs * ff(0.0), hs * fh(0.0), fT, pulse_type=p.get('ptype', 'FP'))
        tr = 0.0
        for i, (ph, dt) in enumerate(segs):
            c0 = time.perf_counter()
            ends = [k for k in knots if tr + 1e-12 < k < tr + dt - 1e-12] + [tr + dt]   # corners inside: stop there
            ta = tr
            for tb in ends:
                self._step(tb - ta, fs * ff(tb), hs * fh(tb), fT); ta = tb
            tr += dt
            self.timing['pulse_' + PHASE_CODES[ph]] += time.perf_counter() - c0
            self.counts['segments'] += 1
            self._point(t0 + tr, iev, PHASE_CODES[ph], i in prof)
        return t0 + tr

    def wait(self, ev, t0, iev):
        dt = ev['dt']
        if ev.get('T') is not None and abs(float(ev['T']) - self.st.T_coolant) > 1e-9:
            raise ValueError(f"wait at {ev['T']} K: waits are at the coolant temperature ({self.st.T_coolant} K, the "
                             f"temperature model without heat); change T_coolant instead")
        n = max(1, self.rs.n_wait)
        frac = np.logspace(-3, 0, n) if n > 1 else np.array([1.0])
        pf = np.logspace(-(self.n_prof - 1), 0, self.n_prof) if self.n_prof > 1 else np.array([1.0])
        prof_idx = {int(np.argmin(np.abs(np.log(frac) - np.log(f)))) for f in pf} if self.n_prof > 0 else set()
        c0 = time.perf_counter()
        self.wall.restart_steps()
        fT = float(self.wall.fT[0])
        self._step(0.0, 0.0, 0.0, fT)
        ta = 0.0
        for i, f in enumerate(frac):
            self._step(dt * f - ta, 0.0, 0.0, fT); ta = dt * f
            self.timing['wait'] += time.perf_counter() - c0; c0 = time.perf_counter()
            self._point(t0 + dt * f, iev, 'WAIT', i in prof_idx)
        return t0 + dt

    def bake(self, ev, t0, iev):
        rs = self.rs
        T_of, dur, knots = bake_profile(ev, rs, self.st.T_coolant)
        ev = ev or {}
        if 'dt' in ev and not any(k in ev for k in ('ru', 'ss', 'rd')):
            phases = [('SS', 0.0, dur)]
        else:
            ru, ss, rd = ev.get('ru', rs.bake_ramp_up), ev.get('ss', rs.bake_steady), ev.get('rd', rs.bake_ramp_down)
            phases = [(c, a, d) for c, a, d in (('RU', 0.0, ru), ('SS', ru, ss), ('RD', ru + ss, rd)) if d > 0]
        times, ph, prof_idx = [], [], set()
        n, npf = max(1, self.rs.n_bake), self.n_prof
        for code, start, d in phases:
            jp = {int(round(j * n / npf)) - 1 for j in range(1, npf + 1)} if npf > 0 else set()
            for k, u in enumerate(np.arange(1, n + 1) / n):
                if k in jp:
                    prof_idx.add(len(times))
                times.append(start + u * d); ph.append('BAKE_' + code)
        if not times:
            return t0
        self.wall.restart_steps()
        fT = float(self.wall.fT[0])
        self._step(0.0, 0.0, 0.0, fT, T=T_of(0.0))
        ta = 0.0
        for i, tt in enumerate(times):
            c0 = time.perf_counter()
            for tb in [k for k in knots if ta + 1e-9 < k < tt - 1e-9] + [tt]:
                self._step(tb - ta, 0.0, 0.0, fT, T=T_of(tb)); ta = tb
            self.timing['bake_' + ph[i][5:]] += time.perf_counter() - c0
            self._point(t0 + tt, iev, ph[i], i in prof_idx)
        self._step(0.0, 0.0, 0.0, fT, T=None)                       # back to the temperature model
        return t0 + dur

    # ------------------------------------------------------------ results
    def series(self):
        c = {k: (np.array(v) if k not in ('phase',) else list(v)) for k, v in self.cols.items()}
        t = c['t']
        out = dict(t=t, event=c['event'].astype(int), phase=c['phase'], T_s=c['T_s'], T_r=c['T_r'],
                   trapped_T=c['trapped_T'], trapped_D=c['trapped_D'], mobile_T=c['mobile_T'], mobile_D=c['mobile_D'],
                   c_s=c['c_s'], X_m=c['X_m'], shares=np.array(c['share']).reshape(len(t), -1),
                   trap_T=np.array(c['trap_T']).reshape(len(t), -1), trap_D=np.array(c['trap_D']).reshape(len(t), -1))
        for iso in ('T', 'D'):
            out[iso + '_inlet_flux'] = c['J_in_' + iso]
            out[iso + '_outlet_flux'] = c['J_out_' + iso]
        return out

    def profiles(self):
        p = self.prof
        if not p['t']:
            return {}
        return dict(x=self.B.x, w=self.B.w, t=np.array(p['t']), event=np.array(p['event'], dtype=np.int32),
                    phase=np.array(p['phase']), T_s=np.array(p['T_s']), CT=np.array(p['CT']), CD=np.array(p['CD']),
                    mobile=np.array(p['mobile']), mobile_T=np.array(p['mobT']), traps=np.array(p['traps']),
                    traps_T=np.array(p['trapsT']), c_s=np.array(p['c_s']), X_m=np.array(p['X_m']),
                    shares=np.array(p['share']))


def run_bin_recorded(spec, events, st, rs, profiles=True):
    """Run one bin (lem.BinSpec) through the events with PFC-TT style outputs. Returns (series, profiles, info)."""
    w0, c0 = time.perf_counter(), time.process_time()
    wall = lem.Wall([spec], st)
    R = Recorder(wall, rs, profiles)
    t = 0.0
    R._point(0.0, -1, 'INIT', False)                                  # empty wall
    for i, ev in enumerate(events):
        typ = ev['type']
        if typ == 'pulse':
            t = R.pulse(ev, t, i)
        elif typ == 'wait':
            t = R.wait(ev, t, i)
        elif typ == 'bake':
            t = R.bake(ev, t, i)
    ser = R.series()
    info = dict(wall_s=time.perf_counter() - w0, cpu_s=time.process_time() - c0,
                time_by_phase_s={k: round(v, 4) for k, v in R.timing.items()}, n_cells=len(R.B.w),
                n_segments=R.counts['segments'], n_steps=R.counts['steps'], n_calls=R.counts['calls'],
                n_failed_substeps=R.counts['failed'], n_budget_flags=R.counts['budget'], fallbacks=R.fallbacks,
                n_points=len(ser['t']), n_profiles=len(R.prof['t']), front_depth_m=R.B.front_depth())
    return ser, (R.profiles() if profiles else {}), info


def run_bin(spec, events, st, rs):
    """Run one bin through the events; T and D (trapped + mobile, m^-2) after every event."""
    wall = lem.Wall([spec], st)
    R = Recorder(wall, RunSettings(**dict(rs.as_dict(), n_wait=1, n_bake=1)), profiles=False)
    t = 0.0
    out = dict(T=[], D=[])
    for i, ev in enumerate(events):
        t = {'pulse': R.pulse, 'wait': R.wait, 'bake': R.bake}.get(ev['type'], lambda e, t, i: t)(ev, t, i)
        inv = wall.bins[0].inventory()
        out['T'].append(inv['trapped_T'] + inv['mobile_T']); out['D'].append(inv['trapped_D'] + inv['mobile_D'])
    return dict(T=np.array(out['T']), D=np.array(out['D']), wall=wall)

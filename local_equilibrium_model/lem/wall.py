"""Wall: a set of bins advanced together, one call per time step (real time) or per output time (scenario runs).

    wall = Wall([spec1, spec2, ...], Settings())
    r = wall.step(dt, flux_scaling, heat_scaling, f_T)          # inputs at the END of the step
    r.total['wall_pumping_T'], r.total['outgassing_T'], r.bins[0]['inventory'], r.ok, ...

Inputs are machine-wide numbers (one value for all bins; an array with one value per bin is accepted too). Within a
step they go linearly from the values of the previous call to the new ones: a ramp is followed exactly when the
step ends at its corners, and a jump is made with a step of length 0 (dt = 0 only sets the new values).

Mode of each step (from the flux scaling, not from the bin's own flux, so shadowed bins follow the machine):
  plasma: flux scaling > 0 at the start or at the end of the step -> local-equilibrium solver with the source
  wait:   no flux, no imposed temperature -> Settings.wait ('kinetic' McNabb-Foster, or 'le')
  bake:   no flux, temperature imposed with T=... -> Settings.bake ('le' by default)
Leaving a kinetic wait, the state is brought back to local equilibrium (equilibrate), keeping each cell's H and T.

Budget: a call can be limited in two ways (both off by default):
  Settings.max_call_time (s): computing time of the whole call. Each bin gets an equal share of the time left when
      its turn comes. Before a sub-step that does not finish the step, the bin checks that it and one more (for the
      fallback) still fit, using the average cost of its recent sub-steps. Meant for real time; results can then depend on the
      speed of the computer.
  Settings.max_substeps: sub-steps per bin and call (reproducible).
When a limit is reached, or the sub-step keeps failing (below 1e-12 s), the rest of the step is done in one
fallback sub-step; if that fails too, the bin keeps its state for the rest (its time still advances). The call then
returns ok = False and the bin's 'budget' entry says what happened."""
import array
import time

import numpy as np

from .bin import BinModel


def _per_bin(v, n, name):
    a = np.asarray(v, float)
    if a.ndim == 0:
        return np.full(n, float(a))
    if a.shape != (n,):
        raise ValueError(f'{name}: one value, or one per bin ({n}), not shape {a.shape}')
    return a


class Wall:
    def __init__(self, specs, settings):
        self.st = settings
        self.bins = [BinModel(s, settings) for s in specs]
        n = len(self.bins)
        self.t = 0.0
        self.fs = np.zeros(n); self.hs = np.zeros(n); self.fT = np.zeros(n)
        self.T_imposed = [None] * n
        self.ptype = [next(iter(b._plasma)) for b in self.bins]

    # ------------------------------------------------------------ helpers
    def restart_steps(self):
        """Start the next sub-steps from dt0 again (the PFC-TT driver calls this at every event)."""
        for b in self.bins:
            b._dt = self.st.dt0

    def temperature(self, i, a, hs0, hs1, T0, T1):
        """Temperature of bin i at fraction a of the step: from the heat flux, or the imposed one."""
        b = self.bins[i]
        if T0 is None and T1 is None:
            return b.temperature(b.heat(hs0 + a * (hs1 - hs0), self.ptype[i]))
        Ta = b.temperature(b.heat(hs0, self.ptype[i])) if T0 is None else T0
        Tb = b.temperature(b.heat(hs1, self.ptype[i])) if T1 is None else T1
        return Ta + a * (np.asarray(Tb) - np.asarray(Ta)) if a > 0 else Ta

    # ------------------------------------------------------------ the step
    def step(self, dt, flux_scaling=0.0, heat_scaling=0.0, f_T=0.0, T=None, pulse_type=None):
        """Advance every bin by dt (s). flux_scaling, heat_scaling, f_T: values at the end of the step (flux and heat
        relative to the flat top; f_T = T fraction of the implanted flux). T: imposed temperature (K) at the end
        of the step (bake-outs), None = from the heat flux. pulse_type: which flat top of the bins to use
        (default: the one used before; bins have 'FP' unless given several). Returns a StepResult."""
        c_wall = time.perf_counter()
        n = len(self.bins)
        fs1 = _per_bin(flux_scaling, n, 'flux_scaling'); hs1 = _per_bin(heat_scaling, n, 'heat_scaling')
        fT1 = _per_bin(f_T, n, 'f_T')
        if pulse_type is not None:
            for i, b in enumerate(self.bins):
                if pulse_type not in b._plasma:
                    raise KeyError(f"bin {b.spec.name} has no flat top for plasma type '{pulse_type}'")
                self.ptype[i] = pulse_type
        T1 = [T] * n if (T is None or np.ndim(T) == 0) else list(T)
        res = []
        limit = self.st.max_call_time
        for i, b in enumerate(self.bins):
            # time limit: an equal share of what is left for this bin and the ones after it
            deadline = (time.perf_counter() + (c_wall + limit - time.perf_counter()) / (n - i)) if limit > 0 else None
            res.append(self._step_bin(i, b, float(dt), self.fs[i], fs1[i], self.hs[i], hs1[i], self.fT[i], fT1[i],
                                      self.T_imposed[i], T1[i], deadline))
        self.fs, self.hs, self.fT, self.T_imposed = fs1, hs1, fT1, T1
        self.t += float(dt)
        return StepResult(self, res, dt, time.perf_counter() - c_wall)

    def _step_bin(self, i, b, dt, fs0, fs1, hs0, hs1, fT0, fT1, T0, T1, deadline=None):
        st = self.st
        if fs0 > 0 or fs1 > 0:
            mode = 'plasma'
        elif T0 is not None or T1 is not None:
            mode = 'bake'
        else:
            mode = 'wait'
        solver = 'le' if mode == 'plasma' else (st.wait if mode == 'wait' else st.bake)
        dt_max = (st.dt_max_pulse if mode == 'plasma' else st.dt_max_kinetic if solver == 'kinetic'
                  else st.dt_max_wait if mode == 'wait' else st.dt_max_bake)
        if mode != b.mode:
            b._dt = st.dt0
            b.mode = mode
        acc = dict(implanted=0.0, implanted_T=0.0, out_front=0.0, out_front_T=0.0, out_rear=0.0, out_rear_T=0.0)
        info = dict(mode=mode, solver=solver, substeps=0, newton=0, failed=0, budget=None)
        if dt <= 0:
            return self._bin_result(b, i, fs1, fT1, acc, info)
        Tstart = self.temperature(i, 0.0, hs0, hs1, T0, T1)
        if solver == 'le':
            b.equilibrate(Tstart)
        ptype = self.ptype[i]
        t, h_try = 0.0, min(b._dt, dt_max)
        h_fb = None
        eps = 1e-12 * max(dt, 1.0)
        while t < dt - eps:
            if st.max_substeps and info['substeps'] >= st.max_substeps:
                h_fb = self._fallback(b, i, t, dt, fs0, fs1, hs0, hs1, fT0, fT1, T0, T1, solver, ptype, acc, info,
                                      'sub-step limit')
                break
            if (deadline is not None and b._cost is not None and dt - t > h_try     # more than one sub-step left
                    and time.perf_counter() + 2 * b._cost > deadline):
                h_fb = self._fallback(b, i, t, dt, fs0, fs1, hs0, hs1, fT0, fT1, T0, T1, solver, ptype, acc, info,
                                      'time limit')
                break
            c_sub = time.perf_counter()
            h = min(h_try, dt - t)
            truncated = h < h_try
            a = (t + h) / dt
            Tend = self.temperature(i, a, hs0, hs1, T0, T1)
            if solver == 'le':
                fs = fs0 + a * (fs1 - fs0); fT = fT0 + a * (fT1 - fT0)
                src = b.source(fs, ptype) if fs > 0 else np.zeros_like(b.x)
                its, ok = b.substep_equilibrium(Tend, src, fT * src, h)
            else:
                fs = fT = 0.0
                its, ok = b.substep_kinetic(Tend, h)
            info['newton'] += its
            cost = time.perf_counter() - c_sub
            b._cost = cost if b._cost is None else 0.7 * b._cost + 0.3 * cost     # recent average per sub-step
            if not ok:
                info['failed'] += 1
                h_try = 0.3 * h
                if h_try < 1e-12:
                    h_fb = self._fallback(b, i, t, dt, fs0, fs1, hs0, hs1, fT0, fT1, T0, T1, solver, ptype, acc, info,
                                          'sub-step collapsed')
                    break
                continue
            self._accumulate(b, h, fs, fT, ptype, acc)
            t += h; info['substeps'] += 1
            fac = 1.3 if its <= 4 else (0.8 if its > 8 else 1.0)
            h_try = min((h_try if truncated else h) * fac, dt_max)
        if info['budget'] is not None and h_fb:
            h_try = min(max(h_try, h_fb), dt_max)    # a fallback that worked: the next call may start that long
        b._dt = h_try
        return self._bin_result(b, i, fs1, fT1, acc, info)

    def _accumulate(self, b, h, fs, fT, ptype, acc):
        """Amounts over a sub-step (m^-2), with the rates at its end (backward Euler: they close the balance)."""
        G = fs * b._plasma[ptype]['G'] if fs > 0 else 0.0
        Jf, JfT, Jr, JrT = b.boundary_fluxes()
        acc['implanted'] += h * G; acc['implanted_T'] += h * fT * G
        acc['out_front'] += h * Jf; acc['out_front_T'] += h * JfT
        acc['out_rear'] += h * Jr; acc['out_rear_T'] += h * JrT

    def _fallback(self, b, i, t, dt, fs0, fs1, hs0, hs1, fT0, fT1, T0, T1, solver, ptype, acc, info, reason):
        """One sub-step over the rest of the step; if it fails, the bin keeps its state for the rest."""
        h = dt - t
        Tend = self.temperature(i, 1.0, hs0, hs1, T0, T1)
        if solver == 'le':
            src = b.source(fs1, ptype) if fs1 > 0 else np.zeros_like(b.x)
            its, ok = b.substep_equilibrium(Tend, src, fT1 * src, h)
        else:
            its, ok = b.substep_kinetic(Tend, h)
        info['newton'] += its
        if ok:
            self._accumulate(b, h, fs1 if solver == 'le' else 0.0, fT1, ptype, acc)
            info['substeps'] += 1
            info['budget'] = f'{reason}: rest of the step ({h:.3g} s) in one fallback sub-step'
            return h
        else:
            info['budget'] = f'{reason}: state kept for the rest of the step ({h:.3g} s), the fallback sub-step failed'
            return None

    def _bin_result(self, b, i, fs1, fT1, acc, info):
        inv = b.inventory()
        Jf, JfT, Jr, JrT = b.boundary_fluxes()
        G = fs1 * b._plasma[self.ptype[i]]['G'] if fs1 > 0 else 0.0
        rate = dict(implanted_T=fT1 * G, implanted_D=(1 - fT1) * G, out_front_T=JfT, out_front_D=Jf - JfT,
                    out_rear_T=JrT, out_rear_D=Jr - JrT)
        amount = dict(implanted_T=acc['implanted_T'], implanted_D=acc['implanted'] - acc['implanted_T'],
                      out_front_T=acc['out_front_T'], out_front_D=acc['out_front'] - acc['out_front_T'],
                      out_rear_T=acc['out_rear_T'], out_rear_D=acc['out_rear'] - acc['out_rear_T'])
        T = np.atleast_1d(np.asarray(b.Tc, float))
        return dict(name=b.spec.name, inventory=inv, rate=rate, amount=amount, T_surface=float(T[0]),
                    T_rear=float(T[-1]), **info)

    # ------------------------------------------------------------ for MATLAB / Simulink
    VALUE_NAMES = (['t', 'ok', 'cpu_s']
                   + [f'{q}_{X}' for X in ('T', 'D') for q in ('inventory', 'trapped', 'mobile', 'implanted',
                                                            'outgassing', 'permeation', 'wall_pumping')]
                   + [f'{q}_{X}_amount' for X in ('T', 'D')
                      for q in ('implanted', 'outgassing', 'permeation', 'wall_pumping')])

    def step_values(self, dt, flux_scaling=0.0, heat_scaling=0.0, f_T=0.0, T=None, pulse_type=None, out='array'):
        """Wall.step returning only numbers, in the order of Wall.VALUE_NAMES (machine totals; ok as 1/0). One call
        and one container, so a caller in another process (MATLAB) crosses over only once per step.
        out: 'array' (Python array.array of doubles, default), 'list', 'numpy' or 'string' (comma-separated) -
        whichever MATLAB converts fastest; double(...) works for 'array' and 'numpy', str2double(split(...)) for
        'string'."""
        r = self.step(dt, flux_scaling, heat_scaling, f_T, T=T, pulse_type=pulse_type)
        v = dict(r.total, t=r.t, ok=float(r.ok), cpu_s=r.cpu_s)
        vals = [float(v[k]) for k in self.VALUE_NAMES]
        if out == 'array':
            return array.array('d', vals)
        if out == 'list':
            return vals
        if out == 'numpy':
            return np.array(vals)
        if out == 'string':
            return ','.join(repr(x) for x in vals)
        raise ValueError(f"out must be 'array', 'list', 'numpy' or 'string', not {out!r}")

    # ------------------------------------------------------------ state
    def state(self):
        """Everything needed to continue later (copies)."""
        return dict(t=self.t, fs=self.fs.copy(), hs=self.hs.copy(), fT=self.fT.copy(), T_imposed=list(self.T_imposed),
                    ptype=list(self.ptype),
                    bins=[dict(c=b.c.copy(), Ck=b.Ck.copy(), cT=b.cT.copy(), CkT=b.CkT.copy(), Tc=np.copy(b.Tc),
                               eq=b.eq, dt=b._dt, mode=b.mode) for b in self.bins])

    def set_state(self, s):
        self.t = s['t']; self.fs, self.hs, self.fT = s['fs'].copy(), s['hs'].copy(), s['fT'].copy()
        self.T_imposed, self.ptype = list(s['T_imposed']), list(s['ptype'])
        for b, x in zip(self.bins, s['bins']):
            b.c, b.Ck, b.cT, b.CkT = x['c'].copy(), x['Ck'].copy(), x['cT'].copy(), x['CkT'].copy()
            b.Tc, b.eq, b._dt, b.mode = np.copy(x['Tc']), x['eq'], x['dt'], x['mode']


class StepResult:
    """Result of one call of Wall.step.
    bins: per bin (per unit area, m^-2 and m^-2 s^-1): inventory (trapped/mobile T and D, per trap), rate (at the
          end of the step) and amount (over the step) of implanted_X, out_front_X (outgassing through the
          plasma-facing surface) and out_rear_X (through the rear), X = T, D; T_surface, T_rear, mode, solver,
          substeps, newton, failed, budget.
    total: machine totals (atoms and atoms/s, summed with the bin areas): inventory_X, trapped_X, mobile_X,
           implanted_X, outgassing_X (out through the plasma-facing surface, back to the plasma), permeation_X (out
           through the rear, into what is behind the bin; 0 for rear_bc 'neumann'), and
           wall_pumping_X = implanted_X - outgassing_X (what the wall takes from the plasma), as rates at the end of
           the step, and the same as amounts over the step with the suffix '_amount'.
           Balance: d(inventory)/dt = wall_pumping - permeation.
    ok: False if a bin ran out of its sub-step budget or a fallback failed. cpu_s: time spent in the call."""

    def __init__(self, wall, bins, dt, cpu_s):
        self.t, self.dt, self.bins, self.cpu_s = wall.t, dt, bins, cpu_s
        self.ok = all(r['budget'] is None for r in bins)
        tot = {}
        for r, b in zip(bins, wall.bins):
            A = b.spec.area
            for X in ('T', 'D'):
                inv = r['inventory']
                add = {f'trapped_{X}': inv[f'trapped_{X}'], f'mobile_{X}': inv[f'mobile_{X}'],
                       f'inventory_{X}': inv[f'trapped_{X}'] + inv[f'mobile_{X}']}
                for kind, sfx in (('rate', ''), ('amount', '_amount')):
                    v = r[kind]
                    add[f'implanted_{X}{sfx}'] = v[f'implanted_{X}']
                    add[f'outgassing_{X}{sfx}'] = v[f'out_front_{X}']
                    add[f'permeation_{X}{sfx}'] = v[f'out_rear_{X}']
                    add[f'wall_pumping_{X}{sfx}'] = v[f'implanted_{X}'] - v[f'out_front_{X}']
                for k, v in add.items():
                    tot[k] = tot.get(k, 0.0) + A * v
        self.total = tot

    def __repr__(self):
        t = self.total
        return (f"StepResult(t={self.t:g} s, ok={self.ok}, inventory T/D = {t['inventory_T']:.3e}/{t['inventory_D']:.3e}"
                f", wall pumping T/D = {t['wall_pumping_T']:.3e}/{t['wall_pumping_D']:.3e} /s)")

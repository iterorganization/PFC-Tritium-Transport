"""A PFC-TT scenario as input signals for a step-by-step caller (Simulink): the machine-wide flux scaling, heat
scaling and T fraction as piecewise-linear signals (their corners), and reference inventories from running the same
bins through the scenario with the PFC-TT driver."""
import numpy as np

import lem
from .folder import resolve_input_folder, scenario_events
from .inputs import bin_specs
from .run import RunSettings, waveform, event_duration, run_bin


def events_of(folder, T_coolant=343.0, n_events=None):
    """Events (pulses, waits, bakes) of the scenario in a PFC-TT input folder; the first n_events if given."""
    r = resolve_input_folder(folder)
    ev = [e for e in scenario_events(r['pulses'], r['baking_temp'], T_coolant) if e['type'] in ('pulse', 'wait', 'bake')]
    return ev[:n_events] if n_events else ev


def event_signals(events, rs=None):
    """Corners of flux_scaling, heat_scaling and tritium_fraction over the events: dict of lists t, flux_scaling,
    heat_scaling, tritium_fraction (a jump is two corners at the same time), and t_end (end of every event).
    Interpolate linearly between corners. Bake-outs need an imposed temperature and are not supported."""
    rs = rs or RunSettings()
    t, fs, hs, fT, ends = [0.0], [0.0], [0.0], [0.0], []
    t0, f_T = 0.0, 0.0

    def add(tt, a, b, c):
        t.append(float(tt)); fs.append(float(a)); hs.append(float(b)); fT.append(float(c))
    for ev in events:
        if ev['type'] == 'pulse':
            ff, fh, knots, dur = waveform(ev, rs)
            sF, sH, f_T = ev.get('fs', 1.0), ev.get('hs', 1.0), float(ev.get('fT', 0.0))
            add(t0, fs[-1], hs[-1], f_T)                                  # T fraction of this pulse from its start
            for k in knots:
                add(t0 + k, sF * ff(k), sH * fh(k), f_T)
            add(t0 + dur, 0.0, 0.0, f_T)                                  # nothing after the pulse
        elif ev['type'] == 'wait':
            dur = ev['dt']
            add(t0 + dur, 0.0, 0.0, f_T)
        else:
            raise ValueError("bake-outs need an imposed temperature: not supported as Simulink signals yet")
        t0 += dur
        ends.append(float(t0))
    return dict(t=t, flux_scaling=fs, heat_scaling=hs, tritium_fraction=fT, t_end=ends)


def scenario_signals(folder, n_events=None, T_coolant=343.0):
    """event_signals of the scenario in a PFC-TT input folder (first n_events if given)."""
    return event_signals(events_of(folder, T_coolant, n_events))


def reference_inventory(folder, sims, n_events=None, settings=None):
    """Machine totals (atoms, summed with the bin areas) of T and D after every event, from running the bins with
    the PFC-TT driver (large sub-steps, no time limit): dict t_end, T, D."""
    st = settings or lem.Settings()
    events = events_of(folder, st.T_coolant, n_events)
    rs = RunSettings()
    T = np.zeros(len(events)); D = np.zeros(len(events))
    for spec in bin_specs(folder, sims):
        out = run_bin(spec, events, st, rs)
        T += spec.area * out['T']; D += spec.area * out['D']
    ends = np.cumsum([event_duration(e, rs) for e in events])
    return dict(t_end=ends.tolist(), T=T.tolist(), D=D.tolist())

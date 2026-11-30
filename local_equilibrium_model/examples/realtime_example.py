#!/usr/bin/env python3
"""Real-time use of the LEM: build the bins once, then call Wall.step every time step with the machine-wide flux
and heat scaling and T fraction (as Simulink would). Here the bins come from a PFC-TT input folder; they can just
as well be built directly from numbers (see lem/__init__.py).

    python examples/realtime_example.py ~/PFC-Tritium-Transport/simulations/SOLPS012_10D_1T_boron 26 44
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import lem      # noqa: E402
import pfctt    # noqa: E402

folder, sims = sys.argv[1], [int(s) for s in sys.argv[2:]] or None
wall = lem.Wall(pfctt.bin_specs(folder, sims), lem.Settings(max_call_time=0.008))

dt = 0.01                                   # Simulink time step (s)
schedule = [(60, 0, 1), (200, 1, 1), (60, 1, 0), (300, 0, 0)]       # (duration, scaling at start, at end)
t_cpu = 0.0
for dur, f0, f1 in schedule:
    n = int(round(dur / dt))
    for k in range(1, n + 1):
        f = f0 + (f1 - f0) * k / n          # what Simulink would pass at the end of this step
        r = wall.step(dt, flux_scaling=f, heat_scaling=f, f_T=0.5)
        t_cpu = max(t_cpu, r.cpu_s)
        if not r.ok:
            print(f't = {r.t:.2f} s: step flagged:', [b['budget'] for b in r.bins if b['budget']])
    tot = r.total
    print(f"t = {r.t:6.1f} s  T inventory {tot['inventory_T']:.3e}  wall pumping T {tot['wall_pumping_T']:+.3e} /s"
          f"  outgassing T {tot['outgassing_T']:.3e} /s  (D: {tot['inventory_D']:.3e}, {tot['wall_pumping_D']:+.3e},"
          f" {tot['outgassing_D']:.3e})")
print(f'slowest call: {1e3 * t_cpu:.1f} ms')

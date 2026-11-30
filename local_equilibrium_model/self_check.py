#!/usr/bin/env python3
"""Quick consistency checks of the core on a synthetic boron bin (no input files, under a minute):
  1. local equilibrium: c_of_u inverts u_of_c
  2. front law: on a cold wall with saturated traps, the inventory after a constant pulse follows sqrt(2 n_t Psi)
  3. time-step independence: dt_max_pulse 1 s vs 0.25 s
  4. isotopes: a constant T fraction 0.5 gives T/(D+T) = 0.5
  5. balance: inventory = implanted - outgassing - permeation, through pulses and kinetic waits
  6. kinetic and equilibrium waits agree for these traps (1350 s at 343 K)
  7. one call of 10 ms costs less than 10 ms for this bin (a real-time step)
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lem  # noqa: E402

ok = True


def check(name, cond, detail):
    global ok
    ok &= bool(cond)
    print(f"[{'ok' if cond else 'FAIL'}] {name}: {detail}")


nb = 1.34e29
mat = lem.Material('B', 1.07e-6, 0.3, [lem.Trap(f * nb, 7.4627e-17, 0.3, 1e13, E)
                                      for f, E in ((0.687, 1.052), (0.521, 1.199), (0.247, 1.389), (0.128, 1.589))])
G, R = 1e21, 3e-9
spec = lem.BinSpec('check', mat, 5e-6, lem.FlatTop(flux_ion=G, reflection_ion=0.0, range_ion=R, width_ion=0.57 * R, heat=0.0))
inv = lambda r: r.total['inventory_T'] + r.total['inventory_D']

# 1
B = lem.BinModel(spec, lem.Settings())
ch = B.c_half(343.0); c = np.logspace(8, 22, 50)
err = np.max(np.abs(B.c_of_u(B.u_of_c(c, ch), ch) / c - 1))
check('c_of_u inverts u_of_c', err < 1e-8, f'max relative error {err:.1e}')

# 2, 3
res = {}
for dtm in (1.0, 0.25):
    w = lem.Wall([spec], lem.Settings(dt_max_pulse=dtm))
    w.step(0, 1, 0, 0.0)
    res[dtm] = inv(w.step(100, 1, 0, 0.0))
I0 = np.sqrt(2 * B.nk.sum() * G * R * 100.0)
check('front law sqrt(2 n_t Psi), saturated traps', abs(res[1.0] / I0 - 1) < 0.05, f'{res[1.0]:.4e} vs {I0:.4e}')
check('dt_max_pulse 1 s vs 0.25 s', abs(res[0.25] / res[1.0] - 1) < 1e-3, f'{res[1.0]:.6e} vs {res[0.25]:.6e}')

# 4, 5
w = lem.Wall([spec], lem.Settings())
net = 0.0
for _ in range(3):
    for dt, fs in ((0, 1), (100, 1), (0, 0), (600, 0)):
        r = w.step(dt, fs, 0, 0.5)
        net += sum(r.total[f'wall_pumping_{X}_amount'] - r.total[f'permeation_{X}_amount'] for X in 'TD')
check('T fraction 0.5 is kept', abs(r.total['inventory_T'] / inv(r) - 0.5) < 1e-6,
      f"T/(D+T) = {r.total['inventory_T'] / inv(r):.8f}")
check('inventory = implanted - outgassing - permeation', abs(inv(r) / net - 1) < 1e-9, f'{inv(r):.10e} vs {net:.10e}')

# 6
out = {}
for wait in ('kinetic', 'le'):
    w = lem.Wall([spec], lem.Settings(wait=wait))
    w.step(0, 1, 0, 0); w.step(100, 1, 0, 0); w.step(0, 0, 0, 0)
    out[wait] = inv(w.step(1350, 0, 0, 0))
check('kinetic vs equilibrium wait', abs(out['le'] / out['kinetic'] - 1) < 0.01,
      f"{out['kinetic']:.6e} vs {out['le']:.6e}")

# 7
w = lem.Wall([spec], lem.Settings())
w.step(0, 1, 0, 0); w.step(20, 1, 0, 0)
cpu = []
for k in range(200):
    t0 = time.perf_counter(); w.step(0.01, 1, 0, 0); cpu.append(time.perf_counter() - t0)
check('one 10 ms step of this bin', max(cpu) < 0.01, f'mean {1e3 * np.mean(cpu):.2f} ms, max {1e3 * max(cpu):.2f} ms')

print('ALL OK' if ok else 'SOME CHECKS FAILED')
sys.exit(0 if ok else 1)

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import lem                      # noqa: E402
import pfctt                    # noqa: E402
import lem_pfctt                # noqa: E402

NB = 1.34e29
BORON = lem.Material('B', 1.07e-6, 0.3, [lem.Trap(f * NB, 7.4627e-17, 0.3, 1e13, E)
                                        for f, E in ((0.687, 1.052), (0.521, 1.199), (0.247, 1.389), (0.128, 1.589))])
W = lem.Material('W', 1.6e-7, 0.2, [lem.Trap(1e-4 * 6.3e28, 3.58e-16, 0.28, 1e13, E) for E in (0.85, 1.0)])


def flat_top(G=1e21, q=0.0, R=3e-9):
    return lem.FlatTop(flux_ion=G, heat=q, reflection_ion=0.0, range_ion=R, width_ion=0.57 * R)


def spec(L=1e-6, mat=BORON, ft=None, **kw):
    return lem.BinSpec('test', mat, L, ft or flat_top(), **kw)


def total(r):
    return r.total['inventory_T'] + r.total['inventory_D']


def write_inputs(d, table, flux):
    pd.DataFrame([table]).to_csv(os.path.join(d, 't.csv'), index=False)
    pd.DataFrame([flux]).to_csv(os.path.join(d, 'f.dat'), index=False)
    return os.path.join(d, 't.csv'), os.path.join(d, 'f.dat')


TABLE = {'Sim. ID': 1, 'Bin number': 0, 'Material': 'B', 'Thickness (m)': 1e-6, 'Cu thickness (m)': 0,
         'mode': 'wetted', 'S. Area parent bin (m^2)': 10.0, 'Surface area (m^2)': 2.0,
         'f (ion flux scaling factor)': 0.5, 'location': 'FW'}
FLUX = dict(Bin_Index=0, Flux_Ion=1e20, Flux_Atom=2e20, E_ion=129.66, E_atom=51.86, alpha_ion=60.0,
            alpha_atom=45.0, heat_total=1e5, heat_ion=1e3)


class CoreTests(unittest.TestCase):
    def test_local_equilibrium_inversion(self):
        B = lem.BinModel(spec(), lem.Settings())
        ch = B.c_half(400.0)
        c = np.logspace(10, 24, 50)
        self.assertTrue(np.allclose(B.c_of_u(B.u_of_c(c, ch), ch), c, rtol=1e-9))

    def test_balance_is_closed_in_every_mode(self):
        # inventory = sum of (wall pumping - permeation) amounts, through plasma, kinetic wait, le wait and bake,
        # for both rear conditions; a thin, hot layer so that H reaches the rear
        net_of = lambda r: sum(r.total[f'wall_pumping_{X}_amount'] - r.total[f'permeation_{X}_amount'] for X in 'TD')
        for rear in ('dirichlet', 'neumann'):
            for wait in ('kinetic', 'le'):
                w = lem.Wall([spec(L=2e-8, ft=flat_top(q=3e5), rear_bc=rear)], lem.Settings(wait=wait))
                net, perm = 0.0, 0.0
                for args in ((0, 0, 0, 0.4), (20, 1, 1, 0.4), (30, 1, 1, 0.4), (5, 0, 0, 0.4), (600, 0, 0, 0.4)):
                    r = w.step(*args)
                    net += net_of(r); perm += r.total['permeation_T_amount'] + r.total['permeation_D_amount']
                r = w.step(100, 0, 0, 0.4, T=600.0); net += net_of(r)
                self.assertEqual(r.bins[0]['mode'], 'bake')
                self.assertAlmostEqual(total(r) / net, 1.0, places=9)
                if rear == 'neumann':
                    self.assertEqual(perm, 0.0)
                else:
                    self.assertGreater(perm, 1e-3 * total(r))      # the test does reach the rear

    def test_rear_without_flux(self):
        # no flux through the rear: its flux is exactly 0, and a cold thin layer fills up completely (all traps
        # full through the whole thickness), while with c = 0 at the rear the last cells stay emptier
        L = 2e-8
        res = {}
        for rear in ('dirichlet', 'neumann'):
            w = lem.Wall([spec(L=L, rear_bc=rear)], lem.Settings())
            w.step(0, 1, 0, 0.0); r = w.step(300, 1, 0, 0.0)
            b = w.bins[0]
            res[rear] = (b.Ck.sum(1) / b.nk.sum(), r.bins[0]['rate']['out_rear_D'])
        occ, out = res['neumann']
        self.assertEqual(out, 0.0)
        self.assertGreater(occ.min(), 0.99)
        self.assertGreater(res['dirichlet'][1], 0.0)
        self.assertLess(res['dirichlet'][0][-1], occ[-1])

    def test_wall_pumping_is_front_only(self):
        # wall pumping = implanted - outgassing through the plasma-facing surface; the rear is permeation
        w = lem.Wall([spec(L=2e-8, ft=flat_top(q=3e5))], lem.Settings())
        w.step(0, 1, 1, 0.0); r = w.step(100, 1, 1, 0.0)
        rate, A, t = r.bins[0]['rate'], 1.0, r.total
        self.assertGreater(rate['out_rear_D'], 0.0)
        self.assertAlmostEqual(t['wall_pumping_D'], A * (rate['implanted_D'] - rate['out_front_D']))
        self.assertAlmostEqual(t['outgassing_D'], A * rate['out_front_D'])
        self.assertAlmostEqual(t['permeation_D'], A * rate['out_rear_D'])

    def test_bad_rear_condition(self):
        with self.assertRaises(ValueError):
            spec(rear_bc='robin')

    def test_tritium_balance(self):
        w = lem.Wall([spec(L=1e-7)], lem.Settings())
        netT = 0.0
        for args in ((10, 1, 0, 0.3), (10, 1, 0, 1.0), (300, 0, 0, 1.0), (10, 1, 0, 0.0)):
            r = w.step(*args); netT += r.total['wall_pumping_T_amount'] - r.total['permeation_T_amount']
        self.assertAlmostEqual(r.total['inventory_T'] / netT, 1.0, places=6)

    def test_isotope_fraction_is_carried(self):
        w = lem.Wall([spec()], lem.Settings())
        w.step(0, 1, 0, 0.5); r = w.step(30, 1, 0, 0.5)
        self.assertAlmostEqual(r.total['inventory_T'] / total(r), 0.5, places=6)
        r = w.step(1000, 0, 0, 0.5)                                       # kinetic wait keeps the mix
        self.assertAlmostEqual(r.total['inventory_T'] / total(r), 0.5, places=6)

    def test_deep_traps_keep_their_isotope_when_cold(self):
        w = lem.Wall([spec()], lem.Settings())
        w.step(0, 1, 0, 0.0); w.step(50, 1, 0, 0.0)
        r = w.step(50, 1, 0, 1.0)                                        # T pulse on a D-loaded cold wall
        b = w.bins[0]
        tr = b.inventory()
        self.assertLess(tr['trap_T'][3] / (tr['trap_T'][3] + tr['trap_D'][3]), 0.5)   # trap 4 keeps its D

    def test_step_is_independent_of_how_it_is_cut(self):
        # one call of 20 s = 20 calls of 1 s (inputs linear), for a ramp
        a = lem.Wall([spec(ft=flat_top(q=4e5))], lem.Settings()); b = lem.Wall([spec(ft=flat_top(q=4e5))], lem.Settings())
        ra = a.step(20, 1, 1, 0.2)
        for k in range(1, 21):
            rb = b.step(1, k / 20, k / 20, 0.2)
        self.assertAlmostEqual(total(ra) / total(rb), 1.0, places=3)

    def test_kinetic_wait_matches_bdf_reference(self):
        # backward-Euler McNabb-Foster vs scipy BDF on the same grid and start (single isotope)
        from scipy.integrate import solve_ivp
        w = lem.Wall([spec(L=3e-7)], lem.Settings(dt_max_kinetic=2.0))
        w.step(0, 1, 0, 0); w.step(30, 1, 0, 0); w.step(0, 0, 0, 0)
        b = w.bins[0]
        c0, C0 = b.c.copy(), b.Ck.copy()
        N, K = len(c0), C0.shape[1]
        T = 343.0
        aL, aR = b._couplings(T); k, p = b._kp(T); n = b.nk[None, :]

        def rhs(t, y):
            c = y[:N]; C = y[N:].reshape(N, K)
            R = k * c[:, None] * (n - C) - p * C
            cl = np.r_[0.0, c[:-1]]; cr = np.r_[c[1:], 0.0]
            return np.concatenate([(aL * (cl - c) + aR * (cr - c)) / b.w - R.sum(1), R.ravel()])
        ref = solve_ivp(rhs, (0, 300), np.concatenate([c0, C0.ravel()]), method='BDF', rtol=1e-8,
                        atol=np.r_[np.full(N, 1e8), np.full(N * K, 1e16)])
        Iref = (ref.y[:N, -1] * b.w).sum() + (ref.y[N:, -1].reshape(N, K) * b.w[:, None]).sum()
        I0 = b.U @ b.w
        r = w.step(300, 0, 0, 0)
        self.assertEqual(r.bins[0]['solver'], 'kinetic')
        self.assertAlmostEqual((I0 - total(r)) / (I0 - Iref), 1.0, delta=0.01)   # released amount within 1 %

    def test_kinetic_and_le_waits_agree_for_boron(self):
        out = {}
        for wait in ('kinetic', 'le'):
            w = lem.Wall([spec(L=2e-6)], lem.Settings(wait=wait))
            w.step(0, 1, 0, 0); w.step(100, 1, 0, 0); out[wait] = total(w.step(1350, 0, 0, 0))
        self.assertAlmostEqual(out['le'] / out['kinetic'], 1.0, delta=0.01)

    def test_budget_flags_the_step(self):
        w = lem.Wall([spec()], lem.Settings(max_substeps=3))
        r = w.step(10, 1, 0, 0)
        self.assertFalse(r.ok)
        self.assertIn('fallback', r.bins[0]['budget'])
        self.assertTrue(np.isclose(w.t, 10))
        self.assertTrue(lem.Wall([spec()], lem.Settings(max_substeps=1000)).step(10, 1, 0, 0).ok)

    def test_time_limit_flags_the_step(self):
        w = lem.Wall([spec(), spec()], lem.Settings(max_call_time=1e-6))
        w.step(0, 1, 0, 0); w.step(0.01, 1, 0, 0)                       # first call measures the sub-step cost
        r = w.step(10, 1, 0, 0)
        self.assertFalse(r.ok)
        self.assertTrue(all(b['budget'].startswith('time limit') for b in r.bins))
        self.assertTrue(np.isclose(w.t, 10.01))
        self.assertGreater(r.total['inventory_D'], 0)

    def test_step_values_match_step(self):
        a = lem.Wall([spec()], lem.Settings()); b = lem.Wall([spec()], lem.Settings())
        r = a.step(10, 1, 0, 0.3); v = b.step_values(10, 1, 0, 0.3)
        names = list(lem.Wall.VALUE_NAMES)
        self.assertEqual(len(v), len(names))
        for k in ('inventory_T', 'wall_pumping_D', 'outgassing_T_amount'):
            self.assertAlmostEqual(v[names.index(k)] / r.total[k], 1.0, places=12)
        self.assertEqual(v[names.index('ok')], 1.0)

    def test_state_can_be_saved_and_restored(self):
        w = lem.Wall([spec()], lem.Settings())
        w.step(0, 1, 0, 0.1); w.step(10, 1, 0, 0.1)
        s = w.state()
        a = total(w.step(10, 1, 0, 0.1))
        w.set_state(s)
        self.assertEqual(total(w.step(10, 1, 0, 0.1)), a)

    def test_machine_total_uses_the_areas(self):
        w = lem.Wall([spec(area=2.0), spec(area=3.0)], lem.Settings())
        w.step(0, 1, 0, 0); r = w.step(10, 1, 0, 0)
        per_m2 = r.bins[0]['inventory']['trapped_D'] + r.bins[0]['inventory']['mobile_D']
        self.assertAlmostEqual(r.total['inventory_D'] / (5.0 * per_m2), 1.0, places=12)

    def test_trap_T_update_limits(self):
        C_old = np.array([[2.0, 4.0]]); CT_old = np.array([[1.0, 1.0]]); C_new = np.array([[1.0, 6.0]])
        A, B = lem.BinModel.trap_T_update(C_old, CT_old, C_new, 0.0)
        self.assertTrue(np.allclose(A, [[0.5, 1.0]]) and np.allclose(B, [[0.0, 2.0]]))
        A, B = lem.BinModel.trap_T_update(C_old, CT_old, C_new, 1.0)
        self.assertTrue(np.allclose(A, 0) and np.allclose(B, C_new))

    def test_missing_energy_is_an_error_only_with_flux(self):
        self.assertEqual(lem.FlatTop(flux_ion=0.0, heat=1e5).implanted()['G_ion'], 0.0)
        with self.assertRaisesRegex(ValueError, 'ion flux'):
            lem.FlatTop(flux_ion=1e20, heat=1e5).implanted()


class TemperatureTests(unittest.TestCase):
    def test_models_follow_material_and_cu(self):
        st = lem.Settings(); q = 5e5
        self.assertAlmostEqual(lem.temperature.surface('W', q, 0.006, 0.002, st),
                               st.T_coolant + q * (1 / 1e4 + 0.002 / 400 + 0.006 / 170))
        self.assertAlmostEqual(lem.temperature.surface('W', q, 0.006, 0.0, st), st.T_coolant + 1.1e-4 * q)
        self.assertAlmostEqual(lem.temperature.surface('B', q, 1e-6, 0.002, st), st.T_coolant + 6.1e-4 * q)
        self.assertAlmostEqual(lem.temperature.surface('SS', 3.5e5, 1e-3, 0, st), st.T_coolant + 180.0)
        for kind in ('W', 'B', 'SS'):                                   # no heat = coolant
            self.assertEqual(lem.temperature.surface(kind, 0.0, 1e-3, 0.002, st), st.T_coolant)

    def test_kind_from_material_name(self):
        self.assertEqual([lem.temperature_kind(n) for n in ('W', 'w_hightraps', 'B', 'SS316L')], ['W', 'W', 'B', 'SS'])
        with self.assertRaises(ValueError):
            lem.temperature_kind('Be')

    def test_tungsten_profile_is_linear_to_the_rear(self):
        b = lem.BinModel(spec(L=6e-3, mat=W, cu_thickness=0.002), lem.Settings())
        T = b.temperature(5e5)
        st = lem.Settings()
        Tr = lem.temperature.rear('W', 5e5, 6e-3, 0.002, st)
        self.assertAlmostEqual(T[-1], T[0] + (Tr - T[0]) * b.x[-1] / b.L, places=6)

    def test_custom_temperature_model(self):
        m = lem.Material('X', 1e-7, 0.2, W.traps, temperature_model=lambda q, x, spec, st: 400.0 + 0 * x)
        w = lem.Wall([spec(mat=m)], lem.Settings())
        self.assertAlmostEqual(w.step(1, 1, 1, 0).bins[0]['T_surface'], 400.0)


class AdapterTests(unittest.TestCase):
    def test_read_bins_scales_ions_and_atoms(self):
        d = tempfile.mkdtemp()
        t, f = write_inputs(d, dict(TABLE, atom_view_factor=0.25), FLUX)
        r = pfctt.read_bins(t, f).iloc[0]
        imp = r['flat_top'].implanted()
        self.assertAlmostEqual(imp['R_ion'] * 1e9, 3.118, places=3)          # PFC-TT log, sim 44
        self.assertAlmostEqual(imp['R_atom'] * 1e9, 1.703, places=3)
        self.assertAlmostEqual(imp['G_ion'], (1 - 0.6916) * 1e20 * 0.5 * 10 / 2, delta=1e16)
        self.assertAlmostEqual(r['flat_top'].flux_atom, 0.25 * 2e20)
        self.assertAlmostEqual(r['flat_top'].heat, 1e5 - 1e3 * (1 - 2.5))          # FP: ion heat on the wetted part
        self.assertAlmostEqual(pfctt.read_bins(t, f, 'GDC').iloc[0]['flat_top'].heat, 1e5)   # others: heat_total

    def test_missing_values_in_the_inputs(self):
        d = tempfile.mkdtemp()
        flux = dict(FLUX, Flux_Ion=0.0, E_ion=np.nan, alpha_ion=np.nan, heat_ion=np.nan)
        t, f = write_inputs(d, dict(TABLE, **{'Cu thickness (m)': np.nan, 'f (ion flux scaling factor)': 0}), flux)
        r = pfctt.read_bins(t, f).iloc[0]
        self.assertEqual(r['dCu'], 0.0)
        self.assertEqual(r['flat_top'].implanted()['G_ion'], 0.0)
        write_inputs(d, TABLE, dict(flux, E_atom=np.nan))
        with self.assertRaisesRegex(ValueError, 'atom flux'):
            pfctt.read_bins(t, f)

    def test_timing_scenario_becomes_a_profile_pulse(self):
        pulse = SimpleNamespace(
            pulse_type='FP', nb_pulses=1, ramp_up=0, steady_state=0, ramp_down=0, waiting=12, tritium_fraction=1,
            heat_scaling=0.97, flux_scaling=0.91,
            extra=dict(pulse_def='timing', timing_flux=[0, 10, 20], fraction_flux=[0, 1, 0],
                       timing_heat=[0, 5, 20], fraction_heat=[0, 0.5, 0]))
        events = pfctt.scenario_events([pulse], None, 343)
        self.assertEqual(pfctt.event_duration(events[0], pfctt.RunSettings()), 20)
        self.assertEqual(events[1], {'type': 'wait', 'dt': 12, 'T': 343})

    def test_profile_segments_label_phases(self):
        pulse = dict(type='pulse', profile=dict(flux=dict(times=[0, 10, 30, 40], fractions=[0, 1, 1, 0]),
                                                heat=dict(times=[0, 10, 30, 40], fractions=[0, 0.5, 0.5, 0])))
        segs = pfctt.pulse_segments(pulse, pfctt.RunSettings(n_ramp=4, n_ss=2))
        self.assertEqual([s[0] for s in segs], ['ramp-up'] * 4 + ['flat top'] * 2 + ['ramp-down'] * 4)

    def test_recorded_run_reproduces_the_ramp(self):
        # recorded scenario run = direct Wall.step calls at the corners
        ev = [dict(type='pulse', ru=10, ss=30, rd=10, fT=0.3, hs=1, fs=0.8, ptype='FP'), dict(type='wait', dt=200, T=343)]
        rs = pfctt.RunSettings(n_ramp=5, n_ss=3, n_wait=5, n_prof=0)
        ser, _, info = pfctt.run_bin_recorded(spec(ft=flat_top(q=3e5)), ev, lem.Settings(), rs, profiles=False)
        w = lem.Wall([spec(ft=flat_top(q=3e5))], lem.Settings())
        w.step(0, 0, 0, 0.3)                                              # f_T is linear within a step too
        for dt, f in ((10, 1), (30, 1), (10, 0)):
            r = w.step(dt, 0.8 * f, f, 0.3)
        i = int(np.argmin(np.abs(ser['t'] - 50)))
        self.assertAlmostEqual((ser['trapped_D'][i] + ser['mobile_D'][i]) / r.total['inventory_D'], 1.0, delta=2e-3)
        self.assertEqual(info['n_budget_flags'], 0)
        self.assertEqual(len(ser['t']), 1 + 5 + 3 + 5 + 5)               # initial + every segment end + wait points

    def test_old_output_names_are_read(self):
        rs = pfctt.RunSettings.from_dict(dict(nseg=7, ss_split=4, n_tot=20, n_prof=2))
        self.assertEqual((rs.n_ramp, rs.n_ss, rs.n_wait, rs.n_bake, rs.n_prof), (7, 4, 20, 20, 2))

    def test_unsupported_boundary_conditions_are_found(self):
        front = 'Dirichlet - 0 concentration + Implantation'
        raw = pd.DataFrame({'BC Plasma Facing Surface': [front, 'Robin', front, ''],
                            'BC rear surface': ['', 'Dirichlet - 0 concentration', 'Robin - Surf. Rec.',
                                                'Neumann - no flux']})
        self.assertEqual(pfctt.unsupported_boundary_conditions(raw, [1, 2, 3, 4]),
                         [(2, 'BC Plasma Facing Surface', 'Robin'),
                          (4, 'BC Plasma Facing Surface', 'Robin - Surf. Rec. + Implantation'),   # PFC-TT's default
                          (3, 'BC rear surface', 'Robin - Surf. Rec.')])

    def test_rear_condition_from_the_table(self):
        self.assertEqual(pfctt.rear_condition('Dirichlet - 0 concentration'), 'dirichlet')
        self.assertEqual(pfctt.rear_condition('Neumann - no flux'), 'neumann')
        self.assertEqual(pfctt.rear_condition(''), 'neumann')                     # PFC-TT's default
        self.assertEqual(pfctt.rear_condition(float('nan')), 'neumann')
        self.assertIsNone(pfctt.rear_condition('Robin - Surf. Rec.'))
        with tempfile.TemporaryDirectory() as d:
            for rear in ('Dirichlet - 0 concentration', 'Neumann - no flux'):
                t, f = write_inputs(d, dict(TABLE, **{'BC rear surface': rear}), FLUX)
                rows = {'FP': pfctt.read_bins(t, f).iloc[0]}
                self.assertEqual(pfctt.bin_spec(rows, BORON).rear_bc, rear.split()[0].lower())


if __name__ == '__main__':
    unittest.main()

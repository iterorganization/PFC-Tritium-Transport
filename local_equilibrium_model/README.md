# Local-equilibrium model (LEM)

A reduced model of hydrogen isotope retention and wall pumping for the ITER first wall and divertor.

It has two parts:
- **the core (`lem/`)** reads no files. You describe the material and the bins (geometry and flat-top plasma
  values), and advance the wall with `Wall.step(dt, flux_scaling, heat_scaling, f_T)`, one call per time step. This
  is what a real-time code (Simulink) calls.
- **the PFC-TT adapter (`pfctt/`, `lem_pfctt.py`)** reads a regular PFC-TT input folder, turns it into the same
  core objects and a scenario, calls `Wall.step` through the scenario, and writes PFC-TT-format results.

**What it solves.**
- **With plasma and during bake-outs:** one nonlinear diffusion equation for the mobile H, with every trap in local
  equilibrium with it (Oriani's assumption, for several traps).
- **During waits (no flux):** McNabb–Foster with trapping kinetics (`wait='kinetic'`, default), or the same
  equilibrium equation without source (`wait='le'`).

The filling front, the refilling of the layer emptied during a wait, and the release when the surface heats up all
come out of the equations; nothing about them is prescribed.

## Installation and environments

The LEM needs Python ≥ 3.9 with numpy, scipy and pandas. There is nothing to install: the code runs from this
folder (`lem/` is the model, `pfctt/` reads PFC-TT input folders). Check a new setup with

```bash
python self_check.py          # ends with ALL OK
```

Which environment depends on how the LEM is run:

- **PFC-TT route** (`lem_pfctt.py`, `slurm_lem_jobs.sh`): any environment with numpy, scipy and pandas, e.g. the
  PFC-TT environment. Set `CONDA_ENV` at the top of `slurm_lem_jobs.sh`.
- **Simulink route** (PCSSP module `pcssp/lem`): a separate environment whose numpy and scipy are installed with
  **pip**, not conda. MATLAB runs Python in-process (in its own memory, so a call costs ~0.01 ms instead of ~1.75 ms
  out of process), and conda's numpy/scipy are built with Intel MKL, whose symbols clash with MATLAB's own maths
  libraries and crash MATLAB. The pip builds use OpenBLAS with renamed symbols and don't clash:

  ```bash
  conda create -n lem_pip python=3.11
  conda activate lem_pip
  pip install numpy scipy pandas
  python self_check.py
  ```

  Then set `cfg.python` in `lem_config.m` of the PCSSP module to this environment's Python
  (e.g. `~/.conda/envs/lem_pip/bin/python3`) and `cfg.lem_path` to this folder. MATLAB can load only one Python per
  session: if another Python was loaded first, restart MATLAB.
  
## The equations

Starting point: McNabb–Foster, with mobile concentration c and trapped concentration C_k = n_k θ_k per trap k:

```
∂c/∂t   = ∂/∂x ( D ∂c/∂x ) − Σ_k ∂C_k/∂t + S
∂C_k/∂t = k_k c (n_k − C_k) − p_k C_k
```

Adding them, the trapping terms cancel exactly. With the total H per volume u = c + Σ_k C_k:

```
∂u/∂t = ∂/∂x ( D ∂c/∂x ) + S        (conservation; only mobile H diffuses)
```

**Local equilibrium** (∂C_k/∂t ≈ 0) closes the system:

```
θ_k = c / (c + c_k),     c_k = p_k / k_k     (the mobile concentration at which trap k is half full)
u(c, T) = c + Σ_k n_k c / (c + c_k)
```

With **plasma and during bake-outs**, one equation is solved for c(x, t):

```
∂u(c, T)/∂t = ∂/∂x ( D ∂c/∂x ) + Γ_ion(t) g_ion(x) + Γ_atom(t) g_atom(x)
c = 0 at the surface ("Dirichlet - 0 concentration + Implantation"); at the back c = 0 ("Dirichlet - 0
concentration", BinSpec rear_bc='dirichlet') or no flux ("Neumann - no flux", rear_bc='neumann')
```

- **Implantation:** separate Gaussians for ions and atoms, at their ranges from the TRIM fits (`rp_fit`, the same
  values PFC-TT prints in its logs). Their widths are `width_ratio` × range (0.57; PFC-TT's implantation calculator
  gives 0.56–0.59). The fluxes are after reflection (`gamma_fit`). Both come from the bin's `FlatTop` (energies and
  angles), unless reflection and range are given directly. The flux scaling multiplies ions and atoms, as in
  PFC-TT. The PFC-TT adapter scales the ion flux (and the ion heat) of every bin by f × (parent area) / (sub-bin
  area), PFC-TT's `ion_scaling_factor`, and the atom flux by `atom_view_factor` (a column of the input table if
  there is one, else 1).
- **Isotopes:** D and T have the same D, k and p. The total is solved first; the T part then follows from one
  *linear* equation per step. The traps' total filling is in equilibrium, but their D/T mix is not: an atom only
  changes isotope when it is released and its site is refilled from the mobile H, so each trap k swaps its mix
  at its own detrapping rate p_k. In a step of length h a share ω_k = 1 − exp(−p_k h) of its atoms is swapped
  and takes the mobile T fraction f_m = c_T/c; the rest keeps the trap's mix; sites that fill take the mobile mix
  and atoms released by a falling occupancy leave with the trap's mix (`BinModel.trap_T_update`). With each trap's T
  written as A_k + B_k f_m, the T balance of a cell, `w (c_T + Σ_k (A_k + B_k c_T/c) − u_T^old)/h = diffusion of
  c_T + w f_T S`, is linear in c_T: one tridiagonal solve. D is the total minus T. Hot traps (p_k h ≫ 1) take the
  mobile mix at once; at 345 K boron traps 2–4 (1/p of hours to centuries) keep their isotope.
  `isotope_exchange = 'instant'` (`--isotope-exchange instant`) gives every trap the mobile mix at once, as
  versions before 2026-11-23 did.
- **Temperature:**
  - as in PFC-TT, it depends on the material and the Cu thickness, not on the location;
  - W with a Cu layer: W/Cu slab (T. Wauters), T_rear = T_cool + q (1/h + d_Cu/k_Cu), T_surf = T_rear + q L/k_W;
  - W without Cu: T_surf = T_cool + 1.1e-4 q (Delaporte-Mathurin et al. 2020), T_rear from the Hodille et al. 2021 fit;
  - W profile linear from the surface to the rear (`lem/temperature.py`: `surface`, `rear`, `profile`);
  - boron layers: uniform, T = T_cool + 1.1e-4 q + 5e-4 q (contact resistance);
  - steel: linear from 250 °C at the surface to 175 °C at the rear at 0.35 MW/m², scaled with q above the coolant
    (PFC-TT's `calculate_temperature_SS`);
  - the model is chosen from the material name: `W`, `B`, `SS`, or names built on them (`W_hightraps`,
    `SS316L`, `B_...`); any other name needs `Material(temperature_model=function)`, else it is an error.
    `prepare` prints the model used for each material, and it is stored in `case.json` (`temperature_models`)
    and in every bin file (`"lem"` → `temperature_model`);
  - with no heat every model gives T_coolant, so waits are simply "heat = 0".
- **Numerics:**
  - grid: geometric from the surface, first cell 0.02 nm, widths growing ×1.03, out to the bin thickness;
  - time: backward Euler on u (so H is conserved exactly, also across temperature steps), with Newton on c; the
    Jacobian is tridiagonal, with ∂u/∂c = 1 + Σ_k n_k c_k / (c + c_k)² on the diagonal (this is where Oriani's
    effective diffusivity D/(∂u/∂c) enters); adaptive steps;
  - within one call of `Wall.step` the inputs go linearly from the previous call's values to the new ones, and
    the model takes its own sub-steps; the PFC-TT adapter calls it at every corner of the waveforms and at every
    output time, so ramps are followed exactly.

**Waits** (no flux; `Settings.wait`, `--wait`):
- **`kinetic` (default):** McNabb–Foster with trapping kinetics, on the bin's own grid, with backward Euler and
  Newton on c. Each trap's new value is solved locally from the cell's new c,
  C_k = (C_k,old + h k_k c n_k)/(1 + h(k_k c + p_k)), so the Jacobian is tridiagonal as in the equilibrium solver.
  T is solved with the same equations (T is trapped into the free sites of the total and released at p_k), which
  is linear in c_T once the total is known, so isotope exchange in the wait is exact. It starts from the trap
  populations at the end of the pulse; when the flux comes back, the state is brought back to local equilibrium
  keeping each cell's H and T (`equilibrate`). Largest sub-step `dt_max_kinetic` (10 s).
- **`le`:** the same equilibrium equation without a source (largest sub-step `dt_max_wait`, 100 s).

For the boron and W traps used here the two give the same inventories and wall pumping within a few per cent for
1350 s waits: at 343 K a released atom is retrapped within about a nanometre, so the mobile concentration is set by
trap 1 (1/p = 5 min in boron, 0.3 s in W) and the deeper traps stay full. The equilibrium wait releases too much in
the first ~20 s (all traps empty in the first nanometres when c → 0 at the surface) and, for a trap whose 1/p is
comparable to the wait, during the whole wait. The kinetic wait does not depend on that.

**Bake-outs** (no flux, temperature imposed with `Wall.step(..., T=...)`) use the equilibrium equation
(`Settings.bake = 'le'`, sub-steps up to 1 h). At about 490 K over days, every trap re-equilibrates quickly.

**When local equilibrium holds.** With fixed c and T, each trap relaxes towards equilibrium with the time constant
1/(k c + p). Equilibrium is a good approximation where that is short compared with the changes of c and T: at
elevated temperature, and wherever the mobile concentration is high, or where the trap is full anyway (c ≫ c_half).
It is not for a partly filled trap at the coolant temperature with a low mobile concentration: boron trap 1 at
c ≈ 10¹⁸–10¹⁹ (and trap 2 at c ≈ 10¹⁶) early in the ramps of cold FW bins relaxes over tens of seconds to hours.
That is the one known deviation during pulses (see Limitations).

## Files

| file | contents |
|---|---|
| `lem/settings.py` | `Settings`: grid, sub-steps, wait/bake/isotope models, temperature constants |
| `lem/material.py` | `Trap`, `Material` |
| `lem/implantation.py` | `FlatTop` (flat-top plasma values of a bin), TRIM fits (`rp_fit`, `gamma_fit`) |
| `lem/temperature.py` | temperature models (W, B, SS) |
| `lem/bin.py` | `BinSpec` (one bin), `BinModel` (state, equilibrium and kinetic sub-steps, isotopes, outputs) |
| `lem/wall.py` | `Wall` (`step`, `state`, `set_state`), `StepResult` |
| `pfctt/folder.py` | reading a PFC-TT input folder and scenario script, boundary-condition check, sim names |
| `pfctt/inputs.py` | materials.csv → `Material`, input table + flux file → `BinSpec` (`read_bins`, `bin_spec`, `bin_specs`) |
| `pfctt/run.py` | scenario driver: waveforms, output points, `Recorder`, `run_bin_recorded` |
| `lem_pfctt.py` | command line: `prepare`, `run`, `local`, `merge`, `profiles-json` |
| `examples/realtime_example.py` | stepping a few bins every 10 ms, as Simulink would |
| `slurm_lem_jobs.sh` | SLURM run of a PFC-TT folder like FESTIM's (results inside the folder) |
| `self_check.py`, `tests/` | consistency checks and unit tests |

## Real-time use (core only)

Requirements: Python 3.10+, numpy, scipy (pandas only for the PFC-TT adapter).

```python
import lem
mat = lem.Material('B', D0=1.07e-6, E_D=0.3, traps=[lem.Trap(n=9.2e28, k0=7.46e-17, E_k=0.3, p0=1e13, E_p=1.052),
                                                    ...])          # n in m^-3
spec = lem.BinSpec('div_1', mat, thickness=2e-6, area=0.5, cu_thickness=0.0, location='Div',
                   flat_top=lem.FlatTop(flux_ion=1e22, flux_atom=5e21, E_ion=50, E_atom=5,
                                        angle_ion=60, angle_atom=45, heat=5e6))
wall = lem.Wall([spec, ...], lem.Settings(max_call_time=0.008))
# every time step (values at the END of the step; machine-wide numbers):
r = wall.step(dt, flux_scaling, heat_scaling, f_T)
r.total['wall_pumping_T'], r.total['outgassing_T'], r.total['inventory_T']    # atoms/s, atoms (machine)
r.ok                                                                            # False: a bin used a fallback
```

- **Inputs:** `flux_scaling` and `heat_scaling` multiply each bin's flat-top flux and heat; `f_T` is the T
  fraction of the implanted flux. They are machine-wide numbers (an array with one value per bin also works).
  Within a step they go linearly from the previous call's values to the new ones; `dt = 0` only sets new values
  (a jump). `T=` imposes a temperature (bake-outs); `pulse_type=` picks another flat top if a bin has several.
- **Mode, per call:** flux scaling above 0 at the start or end of the step → plasma (equilibrium solver); no flux →
  wait (`Settings.wait`); no flux and an imposed T → bake (`Settings.bake`).
- **Outputs** (`StepResult`): per bin (per m²) the inventories (trapped/mobile, T/D, per trap), and the implanted
  flux and the outgassing through the surface and the rear, both as rates at the end of the step and as amounts
  over the step; machine totals (× bin areas) of `inventory_X`, `implanted_X`, `outgassing_X` (out through the
  plasma-facing surface, back to the plasma), `permeation_X` (out through the rear; 0 with a no-flux rear) and
  `wall_pumping_X` = implanted − outgassing (what the wall takes from the plasma), and the same with `_amount`.
  The amounts close the balance exactly: inventory = Σ implanted − Σ outgassing − Σ permeation.
- **Budget:** two optional limits, both off by default.
  - `Settings.max_call_time` (s): computing time of the whole call, shared by the bins (each gets an equal share of
    what is left when its turn comes). Before a sub-step that doesn't finish the step, a bin checks that this
    sub-step and one more still fit, from the average cost of its recent sub-steps. For real time; results can then
    depend slightly on the speed of the computer.
  - `Settings.max_substeps`: sub-steps per bin and call (reproducible).

  When a limit is reached, or a sub-step keeps failing, the rest of the step is done in one fallback sub-step (if
  that fails too, the bin keeps its state for the rest), and `r.ok` is False with the reason in
  `r.bins[i]['budget']`. A single sub-step can't be interrupted, so a call can still take longer than the limit if
  one sub-step is slow.
- **Restart:** `wall.state()` / `wall.set_state(s)`.
- **Bins from a PFC-TT folder:** `pfctt.bin_specs(folder, sims=[26, 44])` gives the `BinSpec`s of those bins.
- **Cost:** each sub-step is one tridiagonal Newton solve per bin, about 0.5–1 ms per bin in Python for 250–550
  cells (most of it Python overhead). With 4 bins stepped every 10 ms through a pulse and a wait: about 3 ms per
  call on average, 5 ms at the 99th percentile; about 4 calls in 10⁴ took longer than 10 ms on the shared test
  machine with the same work inside (machine jitter). The first call after a change of mode starts from `dt0`
  (1 ms) and takes a few more sub-steps; with `max_call_time = 0.008` those few calls used the fallback (3 flags in
  55 000 calls), and the inventory was the same to 10⁻⁸.

## Running a PFC-TT input folder like FESTIM (SLURM)

`slurm_lem_jobs.sh` works like PFC-TT's `run_on_cluster/slurm_folder_jobs.sh`: from the PFC-TT home folder,

```bash
~/local_equilibrium_model/slurm_lem_jobs.sh simulations/SOLPS012_boron_DT_mix            # all sims
~/local_equilibrium_model/slurm_lem_jobs.sh simulations/SOLPS012_boron_DT_mix "0-4, 10"  # these Sim. IDs
```

The settings (output points, profiles, wait and isotope models, sims per job, partition, time, environment) are at
the top of the script; keep a copy per study if you like. Results are written into the input folder:

```
<input folder>/lem_<name>/
    results_<name>/sim_*.json             per-bin results: same names, keys and format as FESTIM's results_<name>/
    profiles_<name>/sim_*_profiles.json   D_profile, T_profile, trap<k>_D/T_profile, each {x, t, data}, as FESTIM
    logs/sim_<id>_<job>.out / .err        one log per sim: inputs, bin, implantation, material, settings, runtime;
                                          warnings and errors in .err (lem_task_* / lem_merge_*: the SLURM jobs)
    runtime_per_bin.csv, runtime_summary.json   (merge)
    case.json, meta/                      what was read and the settings; per-bin run information
```

So an analysis script that reads `<input folder>/results_<name>/` for FESTIM reads
`<input folder>/lem_<name>/results_<name>/` for the LEM. Two differences remain: the LEM's results files have an
extra key `lem` (run information), and its profiles are at its own output times (`N_PROF` per phase) and on its own
grid (cell centres, one value per cell for every profile; FESTIM's trap profiles have two values per node).
A failed sim is reported in its `.err` and the other sims of the job still run.

Without SLURM the same layout comes from
`python lem_pfctt.py prepare --input-folder <folder> --pfctt-layout ...` and
`python lem_pfctt.py local --case <folder>/lem_<name>/case.json --jobs 8`.

## Running a PFC-TT input folder

No FESTIM or PFC-TT installation is needed: the scenario script is read with stand-ins for its PFC-TT imports.

```bash
cd local_equilibrium_model
# 1. read the PFC-TT input folder -> results/<name>/case.json
python lem_pfctt.py prepare --input-folder ~/PFC-Tritium-Transport/simulations/SOLPS012_10D_1T_boron \
    --out results/boron_lem --n-ss 300
# 2. run all bins here (then merge), or one bin (with SLURM: slurm_lem_jobs.sh)
python lem_pfctt.py local --case results/boron_lem/case.json --jobs 8
python lem_pfctt.py run --case results/boron_lem/case.json --sims 44             # one bin by Sim. ID
# 3. profiles of the plain layout as FESTIM-style json
python lem_pfctt.py profiles-json --case results/boron_lem/case.json --sim sim_44_flux_22_b_none
```

**Several input folders in one case.** For example, one folder for the first wall and one for the divertor, with
the same scenario. `--sims` takes one Sim. ID range per folder, in the same order:

```bash
python lem_pfctt.py prepare --input-folder ~/PFC-Tritium-Transport/simulations/limiter_fw_boron_cooled \
    ~/PFC-Tritium-Transport/simulations/limiter_div_boron --sims 1-31 32-59 \
    --out results/limiter_boron --n-ss 300
python lem_pfctt.py local --case results/limiter_boron/case.json --jobs 8
```

- **What's kept per folder:** each bin keeps its own folder's input table, materials and flux file.
- **Naming:** bins are named by the tables' `Sim. ID`, so the selected IDs must be unique across the folders.
- **Scenarios:** must be identical, since one case has one time line. If they differ, `prepare` stops and tells
  you to run separate cases.
- **Selecting bins with `run`:** `--sims` (Sim. IDs); `--rows` is only for single-folder cases.

**Input checks.** The `location` column does not change the physics, so any value works. It is only used to
split the totals: `Div`/`Divertor` is summed as divertor, everything else (FW, Lim, …) as FW. Energies or angles may be empty (NaN) in the flux file wherever that species has no flux, and an
empty Cu thickness means no Cu. A nonzero flux without an energy or angle, a bin missing from the flux file, or a
missing heat flux stops `prepare` with the row and bin named.

`prepare` options:

| option | default | meaning |
|---|---|---|
| `--input-folder` | | one or more PFC-TT input folders |
| `--sims` | all | Sim. IDs per input folder, e.g. `1-31 32-59` |
| `--n-ramp` | 50 | output points in each ramp side of a pulse (before / after the flat top) |
| `--n-ss` | 10 | output points in the flat top |
| `--n-wait` | 50 | output points in a wait (log-spaced, 10⁻³ dt … dt) |
| `--n-bake` | 10 | output points in each bake phase |
| `--n-prof` | 3 | profile outputs per phase |
| `--h0` | 0.02 nm | first cell at the surface |
| `--growth` | 1.03 | cell width ratio |
| `--wait` | `kinetic` | waits: `kinetic` (McNabb–Foster) or `le` (local equilibrium) |
| `--isotope-exchange` | `kinetic` | `kinetic` (each trap at its own p_k) or `instant` (as before 2026-11-23) |
| `--dt-max-pulse` | 1 s | largest time step in a pulse |
| `--T-coolant` | 343 K | coolant temperature |

`prepare` also takes `--scenario`, `--input-table`, `--materials`, `--flux PTYPE=FILE`, `--override KEY=VALUE`,
`--bins`, `--no-profiles` and `--case`.

- **Output points** (`n_ramp`, `n_ss`, `n_wait`, `n_bake`, `n_prof`) only set where results are written; `Wall.step`
  is called there and at the waveform corners, and the solver takes its own time steps in between. For a
  piecewise-linear pulse, the `n_ramp` points of a ramp side are shared among its linear pieces by duration (at
  least one per piece). Cases made before 2026-11-27 with `nseg`, `ss_split`, `n_tot` are still read
  (`nseg` → `n_ramp`, `ss_split` → `n_ss`, `n_tot` → `n_wait` and `n_bake`).
- **Other settings:** anything else in `lem.Settings` (`lem/settings.py`) or `pfctt.RunSettings`
  (`pfctt/run.py`) can be changed in `case.json` → `"settings"` before running. For example `dt_max_kinetic`,
  `dt_max_wait`, `dt_max_bake`, `bake`, `width_ratio`, `temperature_gradient`, `newton_rtol`, `ramps`, `T_bake`.

**Run time** (11 pulses + 11 waits, 82 bins, `--n-ramp 50`): `SOLPS012_10D_1T_boron` about 1300 s CPU (about 7 s
for a 1 µm boron bin, 9 s for 5 µm boron, 10–50 s for W tiles). So about 3 minutes with 8 jobs.

## Outputs

`case.json` (from `prepare`): settings, event list, bins, and `version`, the LEM version (`lem.__version__`, a date)
that prepared the case; the same version is written into every bin and total file.

Per bin (`run`):
- `bins/<sim>.json` (per m², PFC-TT format): `D`, `T` are the solved mobile inventories and `trap<k>_D/T` the
  model's D and T in each trap; `temperature_at_x0` and `temperature_at_rear`. `X_inlet_flux` and `X_outlet_flux`
  are the diffusive fluxes of X leaving through the plasma-facing surface (D ∂c/∂x at x = 0) and through the rear
  (−D ∂c/∂x at x = L), positive = out of the material, at the output time, as in PFC-TT. The implanted flux is
  not part of either: the inventory changes by implanted − inlet − outlet. The key `"lem"` holds the run
  settings, the phases, the trapped totals, `c_s` (peak mobile concentration) and `X_m` (front depth: the deepest
  depth where the trapped H is half its maximum);
- `profiles/<sim>_profiles.npz` with `CT`, `CD`, `mobile`, `mobile_T`, `traps` (per trap) and `traps_T` (T per
  trap); `profiles-json`
  writes PFC-TT-style JSON;
- `meta/<sim>.json`: runtime per phase, host and SLURM task (read by `merge`), the number of calls of
  `Wall.step` and sub-steps, failed (retried) sub-steps, and `n_budget_flags`: steps that needed the fallback (0
  without a sub-step limit, unless a sub-step collapsed). The run prints a line for bins with any.

After `merge`:
- `runtime_per_bin.csv`, `runtime_summary.json`: wall time per bin and per kind of phase, and the time of the
  whole run (`elapsed_s`, from the first bin's start to the last bin's end, with both clock times). This works for
  `local` and for SLURM, and survives a later `merge`; `local` also stores its own wall time (`local_wall_s`).
  `merge` prints it as `whole run: ... s`. After rerunning some bins with `--force`, it spans the old and new runs.

`logs/` holds one log per simulation, and with `slurm_lem_jobs.sh` also the SLURM output (`lem_task_*` per array
task, `lem_merge_*`).

## Validation (pulse 10, against PFC-TT with rtol = 1e-30)

The tables below were made with version 2026.11.23 (before the core was separated from PFC-TT and the kinetic wait
moved to backward Euler on the bin grid). The current version gives the same results within 0.15% per bin at every
event end (boron sims 26 and 44, W sims 3 and 40) and is slightly closer to PFC-TT after many pulses (e.g. sim 26,
D after 11 pulses: 1.0045 of PFC-TT instead of 1.0059). Machine total of `SOLPS012_10D_1T_boron`, both versions
with the same output points (400 per phase), difference to PFC-TT:

| window [s from the start of pulse 10] | 0–20 | 20–64 | 64–85 | 85–110 | 110–450 | wait 450–470 | wait 470–600 | wait 600–1800 |
|---|---|---|---|---|---|---|---|---|
| PFC-TT [atoms] | 5.95e22 | 1.50e23 | 3.11e21 | −2.31e23 | 6.13e23 | −6.42e21 | −1.74e22 | −5.63e22 |
| 2026.11.23 [%] | +1.3 | +1.1 | −31 | +0.6 | +0.6 | −2.8 | +1.3 | +1.2 |
| current [%] | +1.2 | +1.1 | −32 | +0.3 | +0.2 | −2.9 | +1.1 | +1.2 |

Uptake per window = inventory difference over the window; difference to PFC-TT in % of the window and, for small
windows, in % of the whole pulse.

**Machine total, `SOLPS012_10D_1T_boron`:**

| window [s] | 0–20 | 20–64 | 64–85 | 85–110 | 110–450 | 0–450 |
|---|---|---|---|---|---|---|
| PFC-TT [atoms] | 5.95e22 | 1.50e23 | 3.11e21 | −2.31e23 | 6.13e23 | 5.95e23 |
| LEM [%] | −1.0 | +0.3 | −50 | −0.6 | +0.6 | +0.1 |
| LEM [% of pulse] | −0.1 | +0.1 | −0.3 | −0.2 | +0.6 | +0.1 |

**Machine total, all-W case:**

| window [s] | 0–20 | 20–64 | 64–85 | 85–110 | 110–450 | 0–450 |
|---|---|---|---|---|---|---|
| PFC-TT [atoms] | 2.90e21 | 4.01e21 | 2.68e20 | 5.36e20 | 1.48e22 | 2.26e22 |
| LEM [%] | +0.8 | +0.7 | +7.8 | +2.1 | +0.3 | +0.6 |
| LEM [% of pulse] | +0.1 | +0.1 | +0.1 | 0.0 | +0.2 | +0.6 |

The 64–85 s window holds little net H: it is the release spike after the heat-load jump at 65 s, nearly cancelled
by the refilling after it, so its relative difference is not meaningful on its own.

**Isotopes, the T pulse after 10 D pulses (pulse 11 of `SOLPS012_10D_1T_boron`)**: T inventory, LEM ÷ PFC-TT,
median (range) per group; sims 25, 30, 34 excluded.

| | 10 s into the T pulse | 65 s | end of the T pulse | end of the run (after the wait) |
|---|---|---|---|---|
| B divertor (28) | 1.009 (1.00–1.42) | 1.003 (1.00–1.01) | 1.002 (1.00–1.00) | 1.002 (1.00–1.00) |
| B FW shadowed (7) | 1.05 (1.05–1.05) | 1.006 (1.00–1.02) | 1.001 (1.00–1.00) | 1.001 (1.00–1.00) |
| W (39) | 1.002 (0.99–1.01) | 1.004 (1.00–1.01) | 1.002 (1.00–1.00) | 1.001 (1.00–1.01) |
| *same with instant exchange* | *2.2 / 1.06 / 1.27* | *1.7 / 1.02 / 1.09* | *1.03 / 1.15 / 1.00* | *1.03 / 1.15 / 1.03* |

The T fraction of the surface flux in sim 44 follows FESTIM's from the first seconds of the T pulse (instant
exchange: mostly D for the first ~60 s). D and the total agree to within 0.6% at the end of the run.

**Per bin, `SOLPS012_10D_1T_boron`** (median and range; sims 25, 30, 34 excluded):

| | W, 39 bins | B divertor, 28 bins | B FW shadowed, 7 bins |
|---|---|---|---|
| inventory, end of pulse 9 | 1.003 (1.00–1.00) | 1.002 (1.00–1.00) | 1.005 (1.00–1.01) |
| dwell release after pulse 9 | 1.006 (0.99–1.01) | 0.997 (0.99–1.00) | 1.007 (0.91–1.07) |
| pulse 10, 0–20 s | 1.007 (1.00–1.02) | 1.009 (1.00–1.19) | 1.04 (1.01–1.05) |
| pulse 10, 85–110 s | 1.003 (0.98–1.02) | 1.000 (0.87–1.01) | 0.95 (0.85–1.23) |
| pulse 10, flat top 110–450 s | 1.003 (1.00–1.01) | 1.002 (0.99–1.02) | 1.01 (1.00–1.02) |

- **The wider ranges are in windows where a bin's net change is small.** For example, in a FW shadowed bin the
  dwell release is under 1% of the inventory, so a 0.1% difference in the total shows up as 10%.
- **The depth profiles agree well:** in sims 26, 28 and 44 the trapped H agrees with FESTIM's
  to within 1–2% in every depth band at the end of the pulse and after the dwell.
- **Representative bins:** with 4 representative boron bins (one per wall region, areas set to the region totals),
  the LEM reproduces PFC-TT's grouped result as closely as the full one, so groupings can be tested with the LEM.

## Checks

```bash
python self_check.py        # ~1 min, synthetic boron bin
python -m pytest tests -q   # unit tests (core: balance, isotopes, kinetic wait vs BDF, budget, state; temperatures;
                            # adapter: inputs, scenarios, recorded run)
```

`self_check.py` tests seven things:
1. the equilibrium inversion;
2. the analytical filling-front law in the saturated limit (within 5%);
3. time-step independence;
4. a constant T fraction is kept exactly;
5. the balance (inventory = implanted − outgassing − permeation) through pulses and kinetic waits;
6. kinetic and equilibrium waits agree for the boron traps;
7. a 10 ms step of one bin takes less than 10 ms.

## Limitations

- **Trapping kinetics are neglected with plasma and during bakes** (local equilibrium). This fails where trap 1 is cold
  and the mobile concentration is low: in the FW shadowed boron bins (e.g. sims 24, 37) during the first ~60 s of
  the ramp, the LEM takes up H too early and then too little (up to ~25% per bin around 45–55 s). The window
  integrals and the inventory stay close, and at machine level the effect is small. A fix would be to solve trap 1
  kinetically during pulses in cold bins.
- **Real time:** the cost per call is about 0.5–1 ms per bin in Python, so about ten bins fit in a 10 ms step.
  More bins need the bins stepped together (one solve over all cells) or a compiled kernel.
- **Pulse types:** a bin can have several flat tops (`pulse_type`), but PFC-TT's time-dependent RISP data and the
  `Bake+GDC` type (bake temperature with GDC flux) are not read by the adapter.
- **D and T must have the same D, k and p** (true for the current materials). Otherwise the T equation is no
  longer exact.
- **Boundary conditions:** c = 0 at the plasma-facing surface; at the back c = 0 or no flux (`BC rear surface`
  "Dirichlet - 0 concentration" or "Neumann - no flux"). Surface recombination (Robin) and non-zero concentrations
  are not implemented; `prepare` reads the `BC Plasma Facing Surface` and `BC rear surface` columns and stops,
  naming the Sim. IDs, if a bin uses one. Empty cells mean PFC-TT's defaults: Robin at the front (not supported),
  no flux at the rear.
- **Thin boron layers (100 nm, sims 25, 30, 34)** let H through to the rear. They are excluded from the per-bin
  table above as unphysical, but agree with FESTIM: inventory 1.000, dwell release 0.97–1.00, rear flux in the
  flat top and in the wait within about 1–8%. Their window ratios in pulse 10 can look large where the layer is
  saturated and the net change is tiny (sim 34: < 0.1% of its inventory).

## References

- R. A. Oriani, *The diffusion and trapping of hydrogen in steel*, Acta Metall. 18 (1970) 147 — local equilibrium
  between mobile and trapped hydrogen.
- A. McNabb, P. K. Foster, Trans. Metall. Soc. AIME 227 (1963) 618 — trapping kinetics (as solved by FESTIM).

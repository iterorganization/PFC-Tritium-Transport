"""HISP with PFC-TT's own classes: the contract between the two codes.

- HISP's time functions (UFL/numpy) against PFC-TT's PlasmaDataHandling and pulse
  shapes, which remain the reference for fluxes and heat loads
- HISP's temperature against the previous implementation (pulse looked up with
  Scenario.get_pulse, heat flux from get_heat, material law)
- a FESTIM model built and initialised from a real Bin
"""
import tempfile

import numpy as np
import pandas as pd
import pytest

from bins_from_csv.csv_bin import Bin, BinConfiguration
from materials.materials import Material, Trap
from plasma_data_handling import PlasmaDataHandling
from plasma_data_handling.helpers import periodic_pulse_function
from scenario import Pulse, Scenario

from hisp.festim_models.new_mb_model import make_dynamic_mb_model, make_particle_flux_function
from hisp.temperature import calculate_temperature_W, make_temperature_function
from hisp.time_functions import make_heat_flux_function, pulse_shape
from hisp.time_functions import make_particle_flux_function as flux_function


def _bin(material_name="W", bc_plasma_facing="Dirichlet - 0 concentration + Implantation"):
    material = Material(
        name=material_name,
        Mat_density=6.3e28,
        D0=4.1e-7,
        E_D=0.39,
        K_R=7.94e-17,
        E_R=-2.0,
        N_traps=1,
        traps=[Trap(Trap_density=1e-3, k_0=8.96e-17, E_k=0.2, p_0=1e13, E_p=0.87)],
    )
    config = BinConfiguration(
        rtol=1e-10,
        atol=1e10,
        fp_max_stepsize=5.0,
        max_stepsize_no_fp=100.0,
        bc_plasma_facing_surface=bc_plasma_facing,
        bc_rear_surface="Dirichlet - 0 concentration",
    )
    return Bin(
        flux_id=1,
        material=material,
        thickness=6e-3,
        cu_thickness=2e-3,
        mode="high_wetted",
        parent_bin_surf_area=26.0,
        surface_area=0.886,
        f_ion_flux_fraction=0.8,
        location="FW",
        bin_configuration=config,
        calculate_implantation_params=False,
    )


def _data(scale):
    return pd.DataFrame(
        {
            "Bin_Index": [0, 1, 2],
            "Flux_Ion": [1e20 * scale, 2e20 * scale, 3e20 * scale],
            "Flux_Atom": [4e19 * scale, 5e19 * scale, 6e19 * scale],
            "heat_total": [1e6 * scale, 2e6 * scale, 3e6 * scale],
            "heat_ion": [1e5 * scale, 2e5 * scale, 3e5 * scale],
        }
    )


@pytest.fixture
def plasma_data_handling():
    return PlasmaDataHandling(
        pulse_type_to_data={"FP": _data(1.0), "FP_D": _data(0.5), "GDC": _data(0.01), "BAKE": _data(0.0)}
    )


def _scenario():
    """All pulse definitions, repeated pulses, a bake and a Bake+GDC."""
    return Scenario(
        pulses=[
            Pulse(pulse_type="FP", nb_pulses=5, ramp_up=400, steady_state=600, ramp_down=400, waiting=3600,
                  tritium_fraction=0.5, heat_scaling=0.7, flux_scaling=0.9),
            Pulse(pulse_type="FP_D", nb_pulses=3, pulse_def="steps", transition=[100, 50, 200],
                  steady_STATE=[300, 400], fraction=[0.6, 1.0], waiting=1000, tritium_fraction=0.0),
            Pulse(pulse_type="FP", nb_pulses=2, pulse_def="timing",
                  timing_flux=[0.0, 300.0, 900.0, 1300.0], fraction_flux=[0.0, 1.0, 1.0, 0.0],
                  timing_heat=[0.0, 200.0, 1000.0, 1300.0], fraction_heat=[0.0, 1.0, 1.0, 0.0],
                  waiting=700, tritium_fraction=0.3, hydrogen_fraction=0.2),
            Pulse(pulse_type="BAKE", nb_pulses=1, ramp_up=5000, steady_state=20000, ramp_down=4000,
                  waiting=1000, tritium_fraction=0.0),
            Pulse(pulse_type="Bake+GDC", nb_pulses=2, ramp_up=1000, steady_state=3000, ramp_down=1000,
                  waiting=500, tritium_fraction=0.0, gdc_ramp_up=100, gdc_steady_state=2000,
                  gdc_ramp_down=100),
        ],
        baking_temp=493.15,
    )


def _sample_times(scenario, n=4000, seed=0):
    """Random times plus every breakpoint of every pulse (and just around it)."""
    rng = np.random.default_rng(seed)
    t_max = scenario.get_maximum_time()
    times = list(rng.uniform(0, t_max, n))
    start = 0.0
    for pulse in scenario.pulses:
        for i in range(pulse.nb_pulses):
            s = start + i * pulse.total_duration
            for shape in (pulse_shape(pulse, "flux"), pulse_shape(pulse, "heat")):
                for tb in shape.times:
                    times += [s + tb - 1e-3, s + tb + 1e-3]
        start += pulse.nb_pulses * pulse.total_duration
    return [t for t in times if 0 <= t < t_max]


def _t_rel(scenario, t):
    pulse = scenario.get_pulse(t)
    return pulse, (t - scenario.get_time_start_current_pulse(t)) % pulse.total_duration


# --------------------------------------------------------------------------- shapes and fluxes


@pytest.mark.parametrize("quantity", ["flux", "heat"])
@pytest.mark.parametrize("pulse_index", [0, 1, 2])
def test_hisp_pulse_shapes_match_periodic_pulse_function(quantity, pulse_index):
    pulse = _scenario().pulses[pulse_index]
    shape = pulse_shape(pulse, quantity)
    for t_rel in np.linspace(0, pulse.total_duration, 2001)[:-1]:
        expected = periodic_pulse_function(t_rel, pulse=pulse, quant=quantity, value=1.0, value_off=0)
        assert shape(float(t_rel)) == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize("ion", [True, False])
@pytest.mark.parametrize("isotope", ["D", "T", "H"])
def test_hisp_particle_flux_matches_get_particle_flux(plasma_data_handling, ion, isotope):
    scenario, bin = _scenario(), _bin()
    flux = flux_function(scenario, plasma_data_handling, bin, ion=ion, isotope=isotope)
    times = _sample_times(scenario)
    expected = []
    for t in times:
        pulse, t_rel = _t_rel(scenario, t)
        fraction = {
            "T": pulse.tritium_fraction,
            "H": pulse.hydrogen_fraction,
            "D": 1 - pulse.tritium_fraction - pulse.hydrogen_fraction,
        }[isotope]
        expected.append(plasma_data_handling.get_particle_flux(pulse=pulse, bin=bin, t_rel=t_rel, ion=ion) * fraction)
    expected = np.array(expected)
    values = np.array([float(flux(t)) for t in times])
    # relative to the peak: at the end of a ramp the flux itself is close to 0
    assert np.allclose(values, expected, rtol=1e-12, atol=1e-12 * np.abs(expected).max())


def test_hisp_heat_flux_matches_get_heat(plasma_data_handling):
    scenario, bin = _scenario(), _bin()
    heat = make_heat_flux_function(scenario, plasma_data_handling, bin)
    times = _sample_times(scenario)
    expected = []
    for t in times:
        pulse, t_rel = _t_rel(scenario, t)
        expected.append(0.0 if pulse.pulse_type in ("BAKE", "Bake+GDC") else plasma_data_handling.get_heat(pulse, bin, t_rel))
    expected = np.array(expected)
    values = np.array([float(heat(t)) for t in times])
    assert np.allclose(values, expected, rtol=1e-12, atol=1e-12 * np.abs(expected).max())


def test_hisp_temperature_matches_previous_implementation(plasma_data_handling):
    scenario, bin, coolant = _scenario(), _bin(), 343.0
    T = make_temperature_function(scenario, plasma_data_handling, bin, coolant_temp=coolant)
    x = np.linspace(0, bin.thickness, 5)
    for t in _sample_times(scenario, n=1500):
        pulse, t_rel = _t_rel(scenario, t)
        if pulse.pulse_type in ("BAKE", "Bake+GDC"):
            value, off = scenario.baking_temp, coolant
            if t_rel < pulse.ramp_up:
                expected = (value - off) / pulse.ramp_up * t_rel + off
            elif t_rel < pulse.ramp_up + pulse.steady_state:
                expected = value
            else:
                expected = max(value - (value - off) / pulse.ramp_down * (t_rel - pulse.ramp_up - pulse.steady_state), off)
            expected = np.full_like(x, expected)
        else:
            heat = plasma_data_handling.get_heat(pulse, bin, t_rel)
            expected = calculate_temperature_W(x, heat, coolant, bin.thickness, bin.cu_thickness)
        assert np.allclose(T(np.array([x]), t), expected, rtol=1e-12, atol=1e-9), t


def test_particle_flux_is_split_between_three_isotopes(plasma_data_handling):
    scenario = Scenario([
        Pulse(pulse_type="FP", nb_pulses=1, ramp_up=0, steady_state=10, ramp_down=0,
              waiting=10, tritium_fraction=0.3, hydrogen_fraction=0.2),
    ])
    bin = _bin()
    total = plasma_data_handling.get_particle_flux(scenario.pulses[0], bin, 5.0, ion=True)

    def flux(**kwargs):
        return make_particle_flux_function(scenario, plasma_data_handling, bin, ion=True, **kwargs)(5.0)

    assert flux(tritium=False, hydrogen=True) == pytest.approx(0.2 * total)
    assert flux(tritium=True) == pytest.approx(0.3 * total)
    assert flux(tritium=False) == pytest.approx(0.5 * total)


# --------------------------------------------------------------------------- FESTIM model


def _build_model(bin):
    with tempfile.TemporaryDirectory() as tmpdir:
        return make_dynamic_mb_model(
            bin=bin,
            temperature=lambda x, t: 500.0 + 0.0 * x[0],
            deuterium_ion_flux=lambda t: 1e20,
            tritium_ion_flux=lambda t: 1e20,
            deuterium_atom_flux=lambda t: 1e20,
            tritium_atom_flux=lambda t: 1e20,
            final_time=100.0,
            folder=tmpdir,
            exports=False,
            profile_export=False,
        )


def test_bin_has_what_hisp_needs():
    bin = _bin()
    for attribute in ("material", "thickness", "bin_configuration", "bin_number", "sim_id", "flux_id", "mode",
                      "location", "surface_area", "ion_scaling_factor"):
        assert hasattr(bin, attribute), attribute
    for attribute in ("bc_plasma_facing_surface", "bc_rear_surface", "atol", "rtol", "fp_max_stepsize",
                      "max_stepsize_no_fp"):
        assert hasattr(bin.bin_configuration, attribute), attribute


@pytest.mark.parametrize(
    "bc_plasma_facing",
    [
        "Dirichlet - 0 concentration + Implantation",
        "Robin - Surf. Rec. + Implantation",
        "Dirichlet - Analyttical implantation approximation",
    ],
)
def test_model_from_real_bin_initialises(bc_plasma_facing):
    bin = _bin(bc_plasma_facing=bc_plasma_facing)
    model, quantities = _build_model(bin)
    assert "D" in quantities and "T" in quantities
    model.initialise()
    assert model.mesh.vertices[0] == 0.0
    assert np.isclose(model.mesh.vertices[-1], bin.thickness)
    volume = model.subdomains[0]
    assert volume.material.D_0 == bin.material.D0
    assert volume.material.E_D == bin.material.E_D
    assert len(model.species) == 2 + 2 * bin.material.N_traps
    assert model.settings.rtol == bin.bin_configuration.rtol
    assert model.settings.atol == bin.bin_configuration.atol

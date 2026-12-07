"""Pulse and Scenario: isotope fractions and scenario files."""
import pytest

from scenario import Pulse, Scenario


def test_pulse_hydrogen_fraction_defaults_to_zero():
    assert Pulse(pulse_type="FP", nb_pulses=1).hydrogen_fraction == 0.0


def test_pulse_rejects_fractions_summing_above_one():
    with pytest.raises(ValueError, match="sum to at most 1"):
        Pulse(pulse_type="FP", nb_pulses=1, tritium_fraction=0.7, hydrogen_fraction=0.4)


def test_scenario_file_round_trip_keeps_hydrogen_fraction(tmp_path):
    scenario = Scenario([
        Pulse(pulse_type="FP", nb_pulses=2, ramp_up=1, steady_state=2, ramp_down=1,
              waiting=4, tritium_fraction=0.3, hydrogen_fraction=0.2),
    ])
    path = tmp_path / "scenario.csv"
    scenario.to_txt_file(str(path))
    pulse = Scenario.from_txt_file(str(path)).pulses[0]
    assert pulse.hydrogen_fraction == pytest.approx(0.2)
    assert pulse.tritium_fraction == pytest.approx(0.3)


def test_old_scenario_file_without_hydrogen_column(tmp_path):
    path = tmp_path / "old.csv"
    path.write_text(
        "pulse_type,nb_pulses,ramp_up,steady_state,ramp_down,waiting,tritium_fraction\n"
        "FP,1,1,2,1,4,0.5\n"
    )
    assert Scenario.from_txt_file(str(path)).pulses[0].hydrogen_fraction == 0.0

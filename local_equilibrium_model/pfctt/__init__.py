"""PFC-TT adapter of the LEM: reads a PFC-TT input folder, turns it into core objects (lem.Material, lem.BinSpec)
and a scenario (events), drives lem.Wall through it and writes PFC-TT-like results (used by lem_pfctt.py)."""
from .folder import (read_scenario, scenario_events, find_file, resolve_input_folder, BC_COLUMNS,
                     unsupported_boundary_conditions, rear_condition, sim_name, sim_ids)
from .inputs import read_materials, read_bins, bin_spec, bin_specs, is_first_wall
from .signals import events_of, event_signals, scenario_signals, reference_inventory
from .run import (RunSettings, waveform, pulse_segments, bake_profile, event_duration, Recorder, run_bin_recorded,
                  run_bin)

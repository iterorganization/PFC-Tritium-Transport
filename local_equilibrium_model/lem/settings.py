"""Numerical and physical settings of the core model."""
from dataclasses import dataclass, asdict, fields


@dataclass
class Settings:
    # mesh
    h0: float = 2e-11              # first cell at the surface (m)
    growth: float = 1.03           # cell width ratio
    width_ratio: float = 0.57      # implantation width / range (PFC-TT implantation calculator: 0.56-0.59)
    # time stepping (sub-steps inside one call of Wall.step)
    dt0: float = 1e-3              # first sub-step after a change of mode (s)
    dt_max_pulse: float = 1.0      # largest sub-step with plasma (s)
    dt_max_wait: float = 100.0     # largest sub-step of a local-equilibrium wait (s)
    dt_max_kinetic: float = 10.0   # largest sub-step of a kinetic (McNabb-Foster) wait (s)
    dt_max_bake: float = 3600.0    # largest sub-step of a bake-out (imposed temperature, no flux) (s)
    newton_rtol: float = 1e-8      # Newton stops when every |dc| < newton_rtol * max(c, floor)
    newton_max_iter: int = 40
    max_substeps: int = 0          # per bin and call of Wall.step; 0 = no limit (see lem/wall.py: budget)
    max_call_time: float = 0.0     # seconds of computing per call of Wall.step, shared by the bins; 0 = no limit
    # models
    isotope_exchange: str = 'kinetic'  # 'kinetic': each trap swaps D/T at its own detrapping rate p_k
                                       # 'instant': every trap takes the mobile mix at once
    wait: str = 'kinetic'          # no flux: 'kinetic' (McNabb-Foster) or 'le' (local equilibrium)
    bake: str = 'le'               # no flux and an imposed temperature: 'le' or 'kinetic'
    temperature_gradient: bool = True   # W and SS: linear profile from the surface to the rear temperature
    # temperature models
    T_coolant: float = 343.0       # K
    h_fw: float = 1e4              # W/m2/K, coolant heat transfer (W with a Cu layer)
    k_cu: float = 400.0            # W/m/K
    k_w: float = 170.0             # W/m/K
    div_slope: float = 1.1e-4      # K per W/m2: surface of W without Cu, and the base of the boron temperature

    def __post_init__(self):
        if self.wait not in ('kinetic', 'le'):
            raise ValueError(f"wait must be 'kinetic' or 'le', not '{self.wait}'")
        if self.bake not in ('kinetic', 'le'):
            raise ValueError(f"bake must be 'kinetic' or 'le', not '{self.bake}'")
        if self.isotope_exchange not in ('kinetic', 'instant'):
            raise ValueError(f"isotope_exchange must be 'kinetic' or 'instant', not '{self.isotope_exchange}'")

    def as_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        """Settings from a dict; keys that are not settings of the core are ignored."""
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})

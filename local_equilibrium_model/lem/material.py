"""Material: diffusion and traps."""
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Union

import numpy as np

KB = 8.617333e-5          # eV/K


@dataclass
class Trap:
    n: float              # trap site density (m^-3)
    k0: float             # trapping rate pre-factor (m^3/s)
    E_k: float            # trapping activation energy (eV)
    p0: float             # detrapping rate pre-factor (1/s)
    E_p: float            # detrapping energy (eV)


@dataclass
class Material:
    """name: material name. temperature_model: 'W', 'B' or 'SS' (the PFC-TT models, see lem/temperature.py), or a
    function f(q, x, spec, settings) -> temperature per cell (K). Default: from the name ('W_...' -> 'W',
    'SS316L' -> 'SS')."""
    name: str
    D0: float             # m^2/s
    E_D: float            # eV
    traps: List[Trap] = field(default_factory=list)
    temperature_model: Optional[Union[str, Callable]] = None

    def __post_init__(self):
        if not self.traps:
            raise ValueError(f'material {self.name}: no traps')
        if self.temperature_model is None:
            from .temperature import temperature_kind
            self.temperature_model = temperature_kind(self.name)

    def arrays(self):
        """n, k0, E_k, p0, E_p as arrays (one value per trap)."""
        return tuple(np.array([getattr(t, k) for t in self.traps], float) for k in ('n', 'k0', 'E_k', 'p0', 'E_p'))

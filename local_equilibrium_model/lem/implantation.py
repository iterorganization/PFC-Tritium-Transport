"""Flat-top plasma loading of a bin and the implantation it gives (reflection and range from TRIM fits)."""
from dataclasses import dataclass
from typing import Optional

import numpy as np


def rp_fit(E, theta):
    """Mean implantation depth (m) of H isotopes in W; E in eV, theta in degrees."""
    a, b, c, d = -1.489e-13, 1.364e-10, 3.327e-4, 6.372e-1
    return (a * theta + b) * np.power(np.maximum(E, 1e-3), c * theta + d)

def sigma_fit(E, theta):
    """Implantation width (m) of H isotopes in W; E in eV, theta in degrees."""
    aa, bb, cc, dd = -4.758e-14, 7.699e-11, 2.378e-4, 6.342e-1
    return (aa * theta + bb) * np.power(np.maximum(E, 1e-3), cc * theta + dd)

def gamma_fit(E, theta):
    """Particle reflection coefficient; E in eV, theta in degrees."""
    C = 1.186e-5 * theta**2 - 3.599e-3 * theta + 2.795e-1
    E0 = 3.958e-1 * theta**2 - 5.260e1 * theta + 2.795e3
    gi = 2.279e-5 * theta**2 + 3.911e-3 * theta + 2.808e-1
    return np.clip(C * np.exp(-E / E0) + gi, 0, 1)


def _finite(v):
    return v is not None and np.isfinite(float(v))


@dataclass
class FlatTop:
    """Flat-top values of one bin (flux_scaling = heat_scaling = 1), e.g. from SOLPS.
    flux_ion, flux_atom: incident particle fluxes (m^-2 s^-1), with any per-bin factor already applied
                         (PFC-TT: ion_scaling_factor on the ions, atom_view_factor on the atoms)
    E_ion, E_atom:       energies (eV); angle_ion, angle_atom: incidence angles (degrees). Only needed for a
                         species whose flux is not zero.
    heat:                heat flux (W/m2) used by the temperature model
    Reflection, range and width come from the TRIM fits; give reflection_*/range_*/width_* to override them."""
    flux_ion: float = 0.0
    flux_atom: float = 0.0
    E_ion: float = float('nan')
    E_atom: float = float('nan')
    angle_ion: float = float('nan')
    angle_atom: float = float('nan')
    heat: float = 0.0
    reflection_ion: Optional[float] = None
    reflection_atom: Optional[float] = None
    range_ion: Optional[float] = None
    range_atom: Optional[float] = None
    width_ion: Optional[float] = None
    width_atom: Optional[float] = None

    def implanted(self, where=''):
        """Implanted fluxes after reflection (m^-2 s^-1), ranges (m) of ions and atoms and widths (m) of ions and atoms:
        dict(G_ion, G_atom, R_ion, R_atom, s_ion, s_atom)."""
        out = {}
        for sp in ('ion', 'atom'):
            G = getattr(self, 'flux_' + sp)
            G = max(float(G), 0.0) if _finite(G) else 0.0                     # missing flux = no flux
            if G <= 0:
                out['G_' + sp], out['R_' + sp], out['s_' + sp] = 0.0, 0.0, 0.0
                continue
            E, a = getattr(self, 'E_' + sp), getattr(self, 'angle_' + sp)
            refl, rng, wid = (getattr(self, 'reflection_' + sp), getattr(self, 'range_' + sp),
                            getattr(self, 'width_' + sp))
            if (refl is None or rng is None or wid is None) and not (_finite(E) and _finite(a)):
                raise ValueError(f"{where}{sp} flux {G:.3g} but no energy/angle (E = {E}, angle = {a})")
            refl = float(gamma_fit(E, a)) if refl is None else float(refl)
            rng = float(rp_fit(E, a)) if rng is None else float(rng)
            wid = float(sigma_fit(E, a)) if wid is None else float(wid)
            out['G_' + sp], out['R_' + sp], out['s_' + sp] = (1 - refl) * G, rng, wid
        if not _finite(self.heat):
            raise ValueError(f"{where}heat flux is not a number ({self.heat})")
        return out

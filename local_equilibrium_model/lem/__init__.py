"""Local-equilibrium model (LEM) for hydrogen isotope retention and wall pumping.

The core reads no files: describe the material and the bins, then advance the wall step by step.

    from lem import Trap, Material, FlatTop, BinSpec, Settings, Wall
    mat = Material('B', D0=1.07e-6, E_D=0.3, traps=[Trap(n=9.2e28, k0=7.46e-17, E_k=0.3, p0=1e13, E_p=1.05), ...])
    spec = BinSpec('div_1', mat, thickness=2e-6, area=0.5,
                   flat_top=FlatTop(flux_ion=1e22, flux_atom=5e21, E_ion=50, E_atom=5, angle_ion=60, angle_atom=45,
                                    heat=5e6))
    wall = Wall([spec], Settings())
    r = wall.step(0.01, flux_scaling=1.0, heat_scaling=1.0, f_T=0.5)

PFC-TT input folders are read by the separate package pfctt (lem_pfctt.py), which drives the same Wall.

Physics in short (details in lem/bin.py and the README):
  with plasma, every trap is in local equilibrium with the mobile H at its depth, theta_k = c/(c + c_half_k),
  c_half_k = p_k/k_k, so u(c) = c + sum_k n_k c/(c + c_half_k) and one nonlinear diffusion equation is solved,
  du(c)/dt = d/dx(D dc/dx) + S, c = 0 at the surface and the rear; T follows from a linear equation, each trap
  exchanging D/T at its own detrapping rate. Without plasma (waits) the full McNabb-Foster equations are solved
  ('kinetic', default) or the same equilibrium equation without source ('le')."""
from .settings import Settings
from .material import KB, Trap, Material
from .implantation import FlatTop, rp_fit, gamma_fit
from .temperature import temperature_kind, MODELS as TEMPERATURE_MODELS
from . import temperature
from .bin import BinSpec, BinModel, geometric_edges
from .wall import Wall, StepResult

__version__ = '2026.11.24'
version = __version__          # same, for MATLAB (which cannot read names starting with '_')

NA = 6.02214076e23
M_T = 3.01605          # g/mol
M_D = 2.01410          # g/mol

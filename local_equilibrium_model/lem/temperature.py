"""Temperature models, as in PFC-TT (hisp/festim_models/new_mb_model.py):
  W with a Cu layer: W/Cu slab (T. Wauters): T_rear = T_coolant + q (1/h + d_Cu/k_Cu), T_surf = T_rear + q L/k_W
  W without Cu:      T_surf = T_coolant + 1.1e-4 q (Delaporte-Mathurin et al. 2020), T_rear from Hodille et al. 2021
  B:                 uniform, T = T_coolant + 1.1e-4 q + R_c q, R_c = 5e-4 m2 K/W (JET-ILW contact resistance)
  SS:                250 C at the surface and 175 C at the rear at 0.35 MW/m2, linear in q above the coolant
W and SS have a linear profile from the surface to the rear (Settings.temperature_gradient); boron is uniform.
With q = 0 every model gives T_coolant."""
import numpy as np

# rear of W without Cu: Hodille et al. 2021 Nucl. Fusion 61 126003, Table I
_q_hod = np.array([10e6, 5e6, 1e6]); _T_hod = np.array([552.0, 436.0, 347.0])
_qm = _q_hod / 1e6                                                # least-squares slope, written out (no LAPACK call)
SLOPE_T_REAR = float(((_qm - _qm.mean()) * (_T_hod - _T_hod.mean())).sum() / ((_qm - _qm.mean())**2).sum()) / 1e6
R_C_JET = 5e-4                                                    # m2 K/W

MODELS = {
    'W': 'W: W/Cu slab with a Cu layer, else 1.1e-4 q at the surface and the Hodille et al. rear fit; linear in depth',
    'B': 'B: uniform, T_coolant + 1.1e-4 q + 5e-4 q (contact resistance)',
    'SS': 'SS: linear from 250 C to 175 C at 0.35 MW/m2, scaled with q (PFC-TT calculate_temperature_SS)',
}


def temperature_kind(material):
    """Temperature model for a material name (W, B, SS). Names such as 'W_hightraps' or 'SS316L' use the model of
    their base material. Raises ValueError for anything else."""
    m = str(material).strip().upper()
    for kind in ('SS', 'W', 'B'):
        if m == kind or m.startswith(kind + '_') or (kind == 'SS' and m.startswith('SS')):
            return kind
    raise ValueError(f"no temperature model for material '{material}' (W, B and SS; names like 'W_...' or "
                     f"'SS316L' use their base material; or give Material(temperature_model=function))")


def surface(kind, q, L, dCu, st):
    """Surface temperature (K) for heat flux q (W/m2)."""
    if kind == 'W':
        if dCu > 0:
            return st.T_coolant + q * (1 / st.h_fw + dCu / st.k_cu + L / st.k_w)
        return st.T_coolant + st.div_slope * q
    if kind == 'B':
        return st.T_coolant + st.div_slope * q + R_C_JET * q
    if kind == 'SS':
        return st.T_coolant + q / 3.5e5 * (250 - 70)
    raise ValueError(f'unknown temperature model {kind}')


def rear(kind, q, L, dCu, st):
    """Rear temperature (K); boron: same as the surface."""
    if kind == 'W':
        if dCu > 0:
            return st.T_coolant + q * (1 / st.h_fw + dCu / st.k_cu)
        return st.T_coolant + SLOPE_T_REAR * q
    if kind == 'SS':
        return st.T_coolant + q / 3.5e5 * (175 - 70)
    return surface(kind, q, L, dCu, st)


def profile(kind, q, x, L, dCu, st):
    """Temperature per cell at depths x: a number (uniform) or an array (linear from surface to rear)."""
    Ts = surface(kind, q, L, dCu, st)
    if kind == 'B' or not st.temperature_gradient:
        return Ts
    return Ts + (rear(kind, q, L, dCu, st) - Ts) * x / L

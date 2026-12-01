# 06 — Temperature Models

**Previous:** [05 — Mesh](05_mesh.md) | **Next:** [07 — Running](07_running.md)

---

`FW_example/temperature_models.py` optionally overrides HISP's built-in
temperature models with custom functions calibrated to the tutorial geometry.

Full model documentation: [wiki/Temperature-Models.md](../../wiki/Temperature-Models.md).

## When to use a custom model

HISP has built-in temperature models for W (with/without Cu substrate),
B, and SS. Use a custom model when:
- You have experimental or FEM-derived surface temperature data.
- You want to test sensitivity to a different thermal conductivity assumption.
- You are using a material not in the built-in set.

For this tutorial, the custom W model uses a **simple linear profile** based on
1-D steady-state conduction, calibrated to the 6 mm W + 2 mm Cu + 70 °C
coolant geometry.

## Calibration triads

```python
W_HEAT_TEMP_TRIADS = [
    (0.0,    343.0,  343.0),   # no heat → coolant temperature everywhere
    (2.0e5,  369.0,  344.0),   # 0.2 MW/m²
    (5.0e5,  399.0,  346.0),   # 0.5 MW/m²
    (1.0e6,  456.0,  349.0),   # 1.0 MW/m² (FW design limit)
]
```

Each triad is `(heat_load [W/m²], T_surface [K], T_rear [K])`; the model
interpolates linearly between triads.

*Derivation (0.5 MW/m² example):*
$$\Delta T_W = \frac{q \cdot L_W}{k_W} = \frac{5\times10^5 \times 0.006}{160} \approx 19 \text{ K}$$

## The model function interface

```python
def w_temperature_model(x, heat_flux, thickness, **kwargs):
    """
    x         : position in W layer [m], 0 = plasma-facing surface
    heat_flux  : incident heat load [W/m²]
    thickness  : W layer thickness [m]
    **kwargs   : reserved for future HISP arguments
    Returns   : temperature [K] at x (scalar or array)
    """
    t_surface, t_rear = _interpolate_temperatures(heat_flux, W_HEAT_TEMP_TRIADS)
    return t_surface + (t_rear - t_surface) * (x / float(thickness))
```

with `_interpolate_temperatures` using `hisp.interp` (the same as `np.interp`):

```python
from hisp import interp

def _interpolate_temperatures(heat_flux, triads):
    q, t_s, t_r = zip(*triads)
    return interp(heat_flux, q, t_s), interp(heat_flux, q, t_r)
```

**Write the model with arithmetic, `ufl` functions and `hisp.interp`, not numpy
functions.** HISP turns the temperature into a UFL expression that FESTIM
evaluates during the run, so `x` and `heat_flux` (and `t`, `t_abs`) are UFL
expressions. HISP calls the model once per scenario row; `heat_flux` then
follows the pulse in time. For conditions use `ufl.conditional(ufl.lt(a, b),
value_if_true, value_if_false)` instead of `if`. The same function is also
called with numbers (to record the surface temperature), which `hisp.interp`
and `ufl` arithmetic handle too.

The model can also take any of: `heat_flux_peak` (heat flux in the middle of
the steady state of the pulse), `coolant_temp`, `copper_thickness`, `bin`,
`pulse`, `t` (time since the start of the pulse), `t_abs`, `scenario`,
`plasma_data_handling`.

## Registration

```python
TEMPERATURE_MODELS = {
    "W":           w_temperature_model,
    "W_hightraps": w_temperature_model,  # same geometry, reuse model
}
```

Keys must exactly match material names in `materials.csv`. Any material not
listed here uses HISP's default model.

---

**Next:** [07 — Running](07_running.md)

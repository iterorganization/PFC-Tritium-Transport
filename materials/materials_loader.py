"""Load materials from `input_files/materials.csv` into Material objects.

This loader is intentionally tolerant to column naming variations used in
the materials CSV (e.g., `D0` vs `D_0`, `Mat_density` vs `mat_density`,
repeated trap columns like `Trap_density_1`, `k_0_1`, ...).

The `D0` cell may hold a reference to a diffusivity dataset of the
h-transport-materials (htm) database instead of a number:

    htm:<material>/<author>_<year>[#N]      e.g. htm:tungsten/holzner_2020

`<material>` is the htm material name. All the isotopes the paper reports are
used (a manual `E_D` is ignored). When the paper has several entries for an
isotope the reference must pick one with `#N` (1-based, in htm order); the
error for an ambiguous reference lists the exact references to choose from.
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import pandas as pd

from materials.materials import Material, parse_isotope


def _is_nan(x):
    return x is None or (isinstance(x, float) and (x != x))


# Optional rows of the block layout: the isotope that D0 refers to
_OPTIONAL_HEADER_KEYS = {'d0_isotope', 'd_0_isotope', 'd_isotope'}


def _read_optional_rows(arr, r, col, val_col, flat):
    """Read any optional header rows starting at row r; return the next row index."""
    nrows, ncols = arr.shape
    while r < nrows and not _is_nan(arr[r, col]) and str(arr[r, col]).strip().lower() in _OPTIONAL_HEADER_KEYS:
        value = arr[r, val_col] if val_col < ncols else None
        flat['D0_isotope'] = None if _is_nan(value) else value
        r += 1
    return r


# ── Diffusivities from the h-transport-materials (htm) database ───────────────

HTM_PREFIX = "htm:"
_HTM_ISOTOPES = ("H", "D", "T")
_HTM_SYNTAX = "htm:<material>/<author>_<year>[#N], e.g. htm:tungsten/holzner_2020"


@dataclass
class DiffusivityEntry:
    isotope: str
    D0: float  # m^2/s
    E_D: float  # eV
    T_range: Optional[Tuple[float, float]] = None  # K, range the fit is valid for
    doi: Optional[str] = None


@dataclass
class HTMDataset:
    reference: str  # normalised reference, e.g. "htm:tungsten/holzner_2020"
    label: str  # e.g. "tungsten, holzner 2020"
    entries: Dict[str, DiffusivityEntry]  # isotope -> entry


def is_htm_reference(value) -> bool:
    return isinstance(value, str) and value.strip().lower().startswith(HTM_PREFIX)


def _to_entry(x) -> DiffusivityEntry:
    t_range = None
    try:
        t_range = tuple(float(r.to("K").magnitude) for r in x.range)
    except Exception:
        pass
    return DiffusivityEntry(
        isotope=str(x.isotope).upper(),
        D0=float(x.pre_exp.to("m**2/s").magnitude),
        E_D=float(x.act_energy.to("eV/particle").magnitude),
        T_range=t_range,
        doi=getattr(x, "doi", None),
    )


def _describe(x) -> str:
    entry = _to_entry(x)
    t_range = f", fitted {entry.T_range[0]:.0f}-{entry.T_range[1]:.0f} K" if entry.T_range else ""
    doi = f", doi {entry.doi}" if entry.doi else ""
    return f"D0={entry.D0:.4e} m2/s, E_D={entry.E_D:.4f} eV{t_range}{doi}"


def resolve_htm_dataset(reference: str) -> HTMDataset:
    """Resolve an ``htm:`` reference into the diffusivity of each isotope it reports."""
    try:
        import h_transport_materials as htm
    except ImportError as e:
        raise ImportError(
            f"{reference!r} needs the h-transport-materials package "
            "(`pip install h-transport-materials`)"
        ) from e

    body = reference.strip()[len(HTM_PREFIX):]
    material, _, rest = body.partition("/")
    rest, _, pick = rest.partition("#")
    author, _, year = rest.rpartition("_")
    material, author, year = material.strip().lower(), author.strip().lower(), year.strip()
    if not (material and author and year) or (pick and not pick.strip().isdigit()):
        raise ValueError(f"Invalid dataset reference {reference!r}; expected {_HTM_SYNTAX}")
    pick = int(pick) if pick else None

    in_material = [x for x in htm.diffusivities if str(x.material).lower() == material]
    if not in_material:
        known = sorted({str(x.material) for x in htm.diffusivities})
        raise ValueError(
            f"{reference!r}: no htm diffusivity data for material {material!r}. "
            f"Available materials: {', '.join(known)}"
        )
    matching = [
        x for x in in_material
        if str(x.author).lower() == author and str(x.year) == year
    ]
    if not matching:
        known = sorted({f"{str(x.author).lower()}_{x.year}" for x in in_material})
        raise ValueError(
            f"{reference!r}: no {author} {year} dataset for {material}. "
            f"Available for {material}: {', '.join(known)}"
        )

    by_isotope: Dict[str, List] = {}
    for x in matching:
        iso = str(x.isotope).upper()
        if iso in _HTM_ISOTOPES:
            by_isotope.setdefault(iso, []).append(x)

    base = f"{HTM_PREFIX}{material}/{author}_{year}"
    ambiguous = {iso: xs for iso, xs in by_isotope.items() if len(xs) > 1}
    if ambiguous and pick is None:
        lines = [f"{reference!r} is ambiguous: the dataset has several entries per isotope."]
        for iso, xs in ambiguous.items():
            for i, x in enumerate(xs, start=1):
                lines.append(f"  {iso} #{i}: {_describe(x)}")
        lines.append(f"Pick one with e.g. {base}#1")
        raise ValueError("\n".join(lines))

    entries: Dict[str, DiffusivityEntry] = {}
    for iso, xs in by_isotope.items():
        if len(xs) == 1:
            chosen = xs[0]
        elif pick <= len(xs):
            chosen = xs[pick - 1]
        else:
            raise ValueError(
                f"{reference!r}: {iso} has only {len(xs)} entries, #{pick} does not exist"
            )
        entries[iso] = _to_entry(chosen)

    return HTMDataset(
        reference=base + (f"#{pick}" if ambiguous else ""),
        label=f"{material}, {author} {year}",
        entries=entries,
    )


def _first(flat: Dict[str, object], *keys):
    return next((flat[k] for k in keys if k in flat and not _is_nan(flat[k])), None)


def resolve_diffusivity_source(name: str, flat: Dict[str, object]) -> Dict[str, object]:
    """Decide where a material's D0 / E_D come from and print it.

    An htm reference in the D0 cell is replaced by the numbers of the dataset's
    ``D0_isotope`` entry, and the values of every isotope in the dataset are added
    as ``D_dataset_values``. Otherwise the manual values are used as they are.
    Returns the (possibly updated) copy of ``flat``.
    """
    D0_raw = _first(flat, 'D0', 'D_0')
    E_D_raw = _first(flat, 'E_D', 'E_D_eV')
    D0_isotope = parse_isotope(_first(flat, 'D0_isotope', 'D_0_isotope', 'D_isotope'))

    if not is_htm_reference(D0_raw):
        try:
            given_for = f" (given for {D0_isotope}, other isotopes scaled with sqrt(m_ref/m))" if D0_isotope else ""
            print(f"[materials] {name}: diffusivity from the materials table: "
                  f"D0={float(D0_raw or 0.0):.4e} m2/s, E_D={float(E_D_raw or 0.0):.4f} eV{given_for}")
        except (TypeError, ValueError):
            pass  # Material.from_dict reports the invalid number
        return flat

    dataset = resolve_htm_dataset(D0_raw)
    if D0_isotope is None:
        raise ValueError(
            f"Material {name}: D0 is a dataset reference ({D0_raw!r}), so D0_isotope "
            "(H, D or T) is required: the isotope the trap k_0 / E_k were derived from"
        )
    if D0_isotope not in dataset.entries:
        raise ValueError(
            f"Material {name}: D0_isotope={D0_isotope} is not in dataset "
            f"{dataset.reference} (it has {', '.join(dataset.entries)})"
        )

    print(f"[materials] {name}: diffusivity from htm dataset {dataset.reference} ({dataset.label})")
    for iso, e in dataset.entries.items():
        t_range = f", fitted {e.T_range[0]:.0f}-{e.T_range[1]:.0f} K" if e.T_range else ""
        print(f"[materials]   {iso}: D0={e.D0:.4e} m2/s, E_D={e.E_D:.4f} eV{t_range}")
    missing = [iso for iso in _HTM_ISOTOPES if iso not in dataset.entries]
    if missing:
        print(f"[materials]   {', '.join(missing)}: not in the dataset, scaled with sqrt(m_ref/m) by the model")
    print(f"[materials]   trap k_0 / E_k are taken to refer to {D0_isotope}")
    if E_D_raw is not None:
        print(f"[materials]   manual E_D={E_D_raw} ignored: the dataset provides it")

    ref_entry = dataset.entries[D0_isotope]
    resolved = dict(flat)
    resolved['D0'] = ref_entry.D0
    resolved['E_D'] = ref_entry.E_D
    resolved['D_dataset'] = dataset.reference
    resolved['D_dataset_values'] = {
        iso: {"D0": e.D0, "E_D": e.E_D} for iso, e in dataset.entries.items()
    }
    return resolved


def load_materials(csv_path: Union[str, Path] = "input_files/materials.csv") -> Dict[str, Material]:
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Materials CSV not found: {csv_path}")

    # Try to detect two common layouts by reading raw cells (header=None):
    # 1) Vertical: standard CSV where each ROW is one material and columns are fields.
    # 2) Horizontal/transposed: each material occupies a pair of columns (key,value), repeated
    #    across the sheet (often with blank separator columns between blocks).

    df_raw = pd.read_csv(csv_path, header=None, dtype=object)
    # Temporarily collect raw flat dicts per material name (to allow merging blocks)
    flats_per_material: Dict[str, list[Dict[str, object]]] = {}

    # Inspect the first row of raw cells: presence of 'Material_name' tokens indicates
    # the horizontal/transposed layout used in your CSV example. For the fixed layout
    # we expect blocks of two columns (key, value) repeated across the sheet. When
    # the file follows the fixed order, we can deterministically parse each block by
    # reading rows in the expected parameter order.
    first_row = [str(x).strip().lower() if pd.notna(x) else '' for x in df_raw.iloc[0].tolist()]
    arr = df_raw.values
    nrows, ncols = arr.shape

    # Find candidate key columns where the first row indicates a material block
    block_cols = [i for i, v in enumerate(first_row) if v in ('material_name', 'material name')]

    if block_cols:
        # Deterministic parser using the known input order
        expected_header_order = [
            'Material_name', 'Mat_density', 'D0', 'E_D', 'K_R', 'E_R', 'N_traps'
        ]
        trap_block_order = ['Trap_density', 'k_0', 'E_k', 'p_0', 'E_p']

        for col in block_cols:
            val_col = col + 1
            flat: Dict[str, object] = {}
            r = 0
            # read the expected header order in sequence; if a row does not match the expected
            # key label we still read the value (tolerant), but we advance the row pointer.
            for hdr in expected_header_order:
                # optional rows (D0_isotope) may sit between the standard header rows
                r = _read_optional_rows(arr, r, col, val_col, flat)
                if r >= nrows:
                    break
                key_cell = arr[r, col]
                value_cell = arr[r, val_col] if val_col < ncols else None
                # store using canonical header name
                flat[hdr] = None if _is_nan(value_cell) else value_cell
                r += 1
            r = _read_optional_rows(arr, r, col, val_col, flat)

            # determine number of traps (may be string); coerce to int if possible
            try:
                N_traps_val = flat.get('N_traps')
                N_traps = int(float(N_traps_val)) if N_traps_val is not None else 0
            except Exception:
                N_traps = 0

            # read traps: each trap is represented by trap_block_order rows
            for ti in range(1, N_traps + 1):
                for tk in trap_block_order:
                    if r >= nrows:
                        break
                    value_cell = arr[r, val_col] if val_col < ncols else None
                    # name numbered trap keys: Trap_density_1, k_0_1, ...
                    flat_key = f"{tk}_{ti}"
                    flat[flat_key] = None if _is_nan(value_cell) else value_cell
                    r += 1

            # store this flat dict under the detected material name (from Material_name)
            mat_name = flat.get('Material_name') or flat.get('Material') or flat.get('name')
            if mat_name is None:
                # fallback: try to read the value from the material name cell if present elsewhere
                # search the column for a first non-empty value in the value column
                for rr in range(nrows):
                    v = arr[rr, val_col] if val_col < ncols else None
                    if not _is_nan(v) and str(v).strip() != '':
                        mat_name = str(v).strip()
                        break
            if mat_name is None:
                mat_name = f"material_col_{col}"

            flats_per_material.setdefault(str(mat_name), []).append(flat)

    # If nothing found using markers, try a fallback: interpret every pair of columns as a material block
    if not flats_per_material:
        for col in range(0, ncols - 1, 2):
            flat = {}
            counts = {}
            trap_key_set = {'Trap_density', 'k_0', 'E_k', 'p_0', 'E_p'}
            for r in range(nrows):
                key = arr[r, col]
                val = arr[r, col + 1] if col + 1 < ncols else None
                if _is_nan(key) or str(key).strip() == '':
                    continue
                key_s = str(key).strip()
                if key_s in trap_key_set:
                    counts[key_s] = counts.get(key_s, 0) + 1
                    new_key = f"{key_s}_{counts[key_s]}"
                else:
                    new_key = key_s
                flat[new_key] = None if _is_nan(val) else val
                if flat:
                    # name detection: prefer explicit 'Material_name' or 'Material' keys
                    name_guess = None
                    for k in ('Material_name', 'Material', 'name', 'Name'):
                        if k in flat and flat[k] is not None:
                            name_guess = str(flat[k]).strip()
                            break
                    if not name_guess:
                        # fallback to column index label
                        name_guess = f"material_col_{col}"
                    flats_per_material.setdefault(name_guess, []).append(flat)

    # Merge collected flats per material name into a single flat dict per material
    materials: Dict[str, Material] = {}
    trap_key_set = {'Trap_density', 'k_0', 'E_k', 'p_0', 'E_p'}
    for name, flats in flats_per_material.items():
        merged: Dict[str, object] = {}
        trap_counts: Dict[str, int] = {}
        for flat in flats:
            for k, v in flat.items():
                if k in trap_key_set or any(k.startswith(tk + '_') for tk in trap_key_set):
                    # normalize trap keys: if key already suffixed, keep as-is; otherwise number
                    base = k.split('_')[0]
                    if base in trap_key_set:
                        # if already suffixed like Trap_density_2, keep numeric suffix
                        if '_' in k:
                            # ensure no collision
                            merged[k] = v
                        else:
                            # unsuffixed trap key -> assign next index
                            trap_counts[base] = trap_counts.get(base, 0) + 1
                            merged[f"{base}_{trap_counts[base]}"] = v
                    else:
                        merged[k] = v
                else:
                    # non-trap key: prefer first non-null value
                    if k not in merged or merged.get(k) is None:
                        merged[k] = v

        # Ensure the material has a name in the merged dict
        if 'Material_name' not in merged and 'Material' not in merged and 'name' not in merged:
            merged['Material_name'] = name

        mat = Material.from_dict(resolve_diffusivity_source(name, merged))
        materials[mat.name] = mat

    return materials

    # If not horizontal, attempt vertical layout reading with header row
    df = pd.read_csv(csv_path, header=0)
    for _, row in df.iterrows():
        row_dict = {k: (v if pd.notna(v) else None) for k, v in row.to_dict().items()}
        mat = Material.from_dict(row_dict)
        materials[mat.name] = mat

    return materials


if __name__ == "__main__":
    m = load_materials()
    print(f"Loaded materials: {list(m.keys())}")

"""Materials: D0_isotope row and htm:<material>/<author>_<year>[#N] references in the D0 cell."""
import pytest

from materials.materials import Material
from materials.materials_loader import load_materials, resolve_htm_dataset


def test_material_parses_D0_isotope():
    base = dict(name="W", Mat_density=6.3e28, D0=1e-7, E_D=0.3)
    assert Material.from_dict(base).D0_isotope is None
    assert Material.from_dict({**base, "D0_isotope": "t"}).D0_isotope == "T"
    assert Material.from_dict({**base, "D0_isotope": ""}).D0_isotope is None
    with pytest.raises(ValueError, match="D0_isotope"):
        Material.from_dict({**base, "D0_isotope": "He"})


def test_materials_csv_with_and_without_D0_isotope_row(tmp_path):
    rows = [
        "Material_name,W,,Material_name,SS",
        "Mat_density,6.3E+28,,Mat_density,8.4E+28",
        "D0,2.0E-07,,D0,1.4E-06",
        "E_D,0.28,,E_D,0.59",
        "{iso_row}",
        "K_R,7.9E-17,,K_R,1.7E-24",
        "E_R,-2,,E_R,-0.59",
        "N_traps,1,,N_traps,1",
        "Trap_density,1E-04,,Trap_density,8E-04",
        "k_0,3.5E-16,,k_0,6.7E-26",
        "E_k,0.28,,E_k,0.59",
        "p_0,1E+13,,p_0,1E+13",
        "E_p,0.85,,E_p,0.7",
    ]
    with_row = tmp_path / "with_row.csv"
    with_row.write_text("\n".join(rows).format(iso_row="D0_isotope,D,,D0_isotope,T") + "\n")
    without_row = tmp_path / "without_row.csv"
    without_row.write_text("\n".join(r for r in rows if "{iso_row}" not in r) + "\n")

    materials = load_materials(with_row)
    assert materials["W"].D0_isotope == "D"
    assert materials["SS"].D0_isotope == "T"
    # the rows after the optional one still parse in place
    assert materials["W"].K_R == pytest.approx(7.9e-17)
    assert materials["SS"].traps[0].E_p == pytest.approx(0.7)

    legacy = load_materials(without_row)
    assert legacy["W"].D0_isotope is None
    assert legacy["W"].K_R == pytest.approx(7.9e-17)


class TestHTMDatasets:
    @pytest.fixture(autouse=True)
    def _need_htm(self):
        pytest.importorskip("h_transport_materials")

    def test_resolve_reports_every_isotope_of_the_paper(self):
        dataset = resolve_htm_dataset("htm:tungsten/holzner_2020")
        assert set(dataset.entries) == {"H", "D"}  # no tritium in this paper
        assert dataset.entries["H"].D0 == pytest.approx(2.06e-7)
        assert dataset.entries["H"].E_D == pytest.approx(0.28)
        assert dataset.entries["D"].D0 == pytest.approx(1.6e-7)
        assert dataset.entries["H"].T_range == (1600.0, 2600.0)

    def test_ambiguous_reference_lists_candidates_to_pick_from(self):
        with pytest.raises(ValueError, match="ambiguous") as err:
            resolve_htm_dataset("htm:tungsten/zhou_2024")
        assert "htm:tungsten/zhou_2024#1" in str(err.value)
        first = resolve_htm_dataset("htm:tungsten/zhou_2024#1")
        second = resolve_htm_dataset("htm:tungsten/zhou_2024#2")
        assert set(first.entries) == {"H", "D", "T"}
        assert first.entries["H"].D0 != second.entries["H"].D0

    def test_unknown_reference_lists_what_is_available(self):
        with pytest.raises(ValueError, match="holzner_2020"):
            resolve_htm_dataset("htm:tungsten/nobody_1999")
        with pytest.raises(ValueError, match="Available materials"):
            resolve_htm_dataset("htm:unobtainium/holzner_2020")
        with pytest.raises(ValueError, match="Invalid dataset reference"):
            resolve_htm_dataset("htm:tungsten")

    @staticmethod
    def _load_w(tmp_path, d0, e_d="", isotope="H"):
        """Load a one-material (W) materials.csv with the given D0 / E_D / D0_isotope cells."""
        path = tmp_path / "materials.csv"
        path.write_text("\n".join([
            "Material_name,W",
            "Mat_density,6.3E+28",
            f"D0,{d0}",
            f"E_D,{e_d}",
            f"D0_isotope,{isotope}",
            "K_R,7.9E-17",
            "E_R,-2",
            "N_traps,1",
            "Trap_density,1E-04",
            "k_0,3.5E-16",
            "E_k,0.28",
            "p_0,1E+13",
            "E_p,0.85",
        ]) + "\n")
        return load_materials(path)["W"]

    def test_material_takes_values_from_dataset_and_ignores_manual(self, tmp_path, capsys):
        material = self._load_w(tmp_path, "htm:tungsten/holzner_2020", e_d="0.99", isotope="H")
        assert material.D0 == pytest.approx(2.06e-7)
        assert material.E_D == pytest.approx(0.28)  # the manual 0.99 is ignored
        assert material.D_dataset == "htm:tungsten/holzner_2020"
        assert material.D_dataset_values["D"] == {"D0": pytest.approx(1.6e-7), "E_D": pytest.approx(0.28)}
        # the rest of the table is parsed as usual
        assert material.K_R == pytest.approx(7.9e-17)
        assert material.traps[0].E_p == pytest.approx(0.85)
        out = capsys.readouterr().out
        assert "htm dataset htm:tungsten/holzner_2020" in out
        assert "manual E_D=0.99 ignored" in out
        assert "T: not in the dataset" in out

    def test_dataset_reference_requires_D0_isotope(self, tmp_path):
        with pytest.raises(ValueError, match="D0_isotope"):
            self._load_w(tmp_path, "htm:tungsten/holzner_2020", isotope="")
        with pytest.raises(ValueError, match="not in dataset"):
            self._load_w(tmp_path, "htm:tungsten/holzner_2020", isotope="T")

    def test_manual_material_reports_its_source(self, tmp_path, capsys):
        material = self._load_w(tmp_path, "2.06E-07", e_d="0.28", isotope="H")
        assert material.D0 == pytest.approx(2.06e-7) and material.D_dataset is None
        out = capsys.readouterr().out
        assert "materials table" in out and "given for H" in out

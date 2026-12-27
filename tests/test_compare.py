# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression coverage for reproducible scenario comparisons."""

import base64
import csv
import re
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from backend.core.simulation_engine import solve_scenario
from backend.scripts.compare import compare, parse_variations, variants


WINDOW = Path("scenarios/scenario_5.yaml")


@pytest.fixture
def wall():
    return {
        "name": 'Study <test> & "quotes"',
        "variables": {"thickness": 80, "outside": -5, "end": "${thickness} + 20"},
        "canvas": {"bounds": [0, "${end}", 0, 60], "grid": 5},
        "materials": [{"id": "BRICK", "lambda": 0.5}],
        "elements": [
            {"type": "rect", "material": "AIR_INT", "width": 10, "height": 60},
            {"type": "rect", "material": "BRICK", "x": 10, "width": "${thickness}", "height": 60},
        ],
        "measurements": {
            "surface_metrics": [{"name": "Inside", "type": "min", "boundary": "internal"}],
            "derived": [{"name": "Factor", "formula": "frsi"}],
        },
        "boundary_conditions": {"convective": {"external": {"T": "${outside}"}}},
    }


def test_comparison_exports_numerical_results_and_reusable_cases(tmp_path, wall):
    source = tmp_path / "source.yaml"
    original = yaml.safe_dump(wall)
    source.write_text(original)
    out = tmp_path / "report"
    inputs = parse_variations(["thickness=80,100", "outside=-5,0"])
    rows = compare([source], out, variations=inputs, target=0.7, plots=False)
    assert source.read_text() == original
    assert [(r["input.variables.thickness"], r["outdoor_C"]) for r in rows] == [
        (80, -5), (80, 0), (100, -5), (100, 0)]
    assert rows[0]["delta_minimum_K"] == 0
    assert rows[2]["delta_minimum_K"] > 0
    assert rows[2]["delta_flow_W_m"] < 0
    assert rows[2]["margin_fRsi"] == pytest.approx(rows[2]["fRsi"] - 0.7)
    assert abs(rows[0]["balance_W_m"]) < 1e-10
    assert rows[0]["cold_material"] == "BRICK"
    with (out / "summary.csv").open(encoding="utf-8-sig") as file:
        csv_rows = list(csv.DictReader(file))
    assert csv_rows[1]["psi_W_mK"] == csv_rows[1]["delta_psi_W_mK"] == ""
    assert float(csv_rows[2]["measurement.Factor"]) == pytest.approx(rows[2]["fRsi"])
    html = (out / "index.html").read_text()
    assert "Study &lt;test&gt;" in html and "Study <test>" not in html
    assert "<img" not in html
    cases = re.findall('data:application/yaml;base64,([^"]+)', html)
    assert len(cases) == 4
    cfg = yaml.safe_load(base64.b64decode(cases[2]))
    assert cfg["variables"]["end"] == "${thickness} + 20"
    rerun = solve_scenario({"name": "Rerun", "cfg": cfg}, render_plot=False)
    assert rerun["flux_int"] == pytest.approx(rows[2]["flow_W_m"])


def test_comparison_embeds_diagram_and_heatmap_and_handles_missing_results(tmp_path, wall):
    wall["measurements"] = {}
    file = tmp_path / "wall.yaml"
    file.write_text(yaml.safe_dump(wall))
    rows = compare([file], tmp_path, adaptive=False, target=0.70)
    assert rows[0]["mesh"] == "uniform"
    assert rows[0]["cold_x_mm"] is rows[0]["margin_fRsi"] is None
    html = (tmp_path / "index.html").read_text()
    assert '<svg ' in html and 'data:image/png;base64,iVBOR' in html
    assert '<circle' not in html


def test_two_sources_have_one_baseline_and_distinct_readings(tmp_path, wall):
    a, b = tmp_path / "first.yaml", tmp_path / "second.yaml"
    a.write_text(yaml.safe_dump(wall))
    wall["variables"]["thickness"] = 120
    wall["measurements"]["surface_metrics"][0]["name"] = "Second surface"
    b.write_text(yaml.safe_dump(wall))
    rows = compare([a, b], tmp_path, plots=False)
    assert rows[1]["delta_minimum_K"] == pytest.approx(rows[1]["minimum_C"] - rows[0]["minimum_C"])
    with (tmp_path / "summary.csv").open(encoding="utf-8-sig") as file:
        first, second = csv.DictReader(file)
    assert first["measurement.Second surface"] == second["measurement.Inside"] == ""
    assert second["measurement.Second surface"]


@pytest.mark.parametrize("specs", [
    ["typo=5"], ["thickness=abc"], ["thickness=1,,2"], ["thickness=nan"],
    ["outside=inf"], ["end=6"], ["thickness=0,0"], ["thickness=1", "variables.thickness=2"],
    ["materials.0.lambda=-1"], ["materials.8.lambda=1"],
])
def test_bad_inputs_are_rejected(wall, specs):
    with pytest.raises(ValueError):
        list(variants(wall, parse_variations(specs)))


def test_unused_or_reference_only_parameter_rejected(wall):
    cfg = wall
    cfg["variables"].update(unused=1, oned_length=60)
    cfg["measurements"]["psi_reference"] = [{"length_mm": "${oned_length}", "u_value": 1.3}]
    for name in ("unused", "oned_length"):
        with pytest.raises(ValueError, match="does not change"):
            list(variants(cfg, parse_variations([f"{name}=200,250"])))


def test_material_and_element_mistakes_stop_a_study(wall):
    for key, value in (("material", "TYPO"), ("type", "rectangle_typo"), ("width", "${missing}")):
        bad = deepcopy(wall)
        bad["elements"][1][key] = value
        with pytest.raises(ValueError):
            list(variants(bad, {}))
    wall["transient"] = {"enabled": True}
    with pytest.raises(ValueError, match="steady-state"):
        list(variants(wall, {}))


def test_unfilled_gap_gives_contact_coordinates_before_solving(tmp_path, wall):
    wall["elements"][1]["x"] = 15
    source = tmp_path / "bad.yaml"
    source.write_text(yaml.safe_dump(wall))
    with pytest.raises(ValueError, match=r"air touch at \(10\.000, 2\.500\) mm"):
        compare([source], tmp_path, adaptive=False)
    assert not (tmp_path / "index.html").exists()


def test_parameter_changes_move_the_entire_assembly_and_respect_bounds():
    source = yaml.safe_load(WINDOW.read_text())
    before = deepcopy(source)
    inputs = parse_variations(["wall_thick=450", "win_pos=100", "reveal_ins_mm=20"])
    (_, cfg, geom), = list(variants(source, inputs))
    assert source == before
    assert cfg["variables"]["wall_thick"] == 450
    assert geom.model.canvas.x_max == 750
    assert geom.points["Frame_BL"].x == 330
    assert geom.points["ISG_Alu_BL"].x == 400
    assert geom.points["RevIns_BL"].y == 1530
    assert geom.points["InsTaper_TL"].y == 1530
    # The thinner wall needs the smaller setback. Validate them as one pair.
    (_, _, thin), = list(variants(source, parse_variations(["wall_thick=200", "win_pos=80"])))
    assert thin.points["Frame_BL"].x == 100
    for invalid in ("reveal_ins_mm=-1", "win_pos=305", "ins_thick_min=201"):
        with pytest.raises(ValueError, match="must be"):
            list(variants(source, parse_variations([invalid])))


def test_thickness_study_matches_the_original_window_and_bare_reveal(tmp_path):
    study = compare([WINDOW], tmp_path, variations=parse_variations(["reveal_ins_mm=0,30"]),
                    plots=False)
    reference = solve_scenario({"name": "Bare reveal", "cfg": "scenarios/scenario_3.yaml"},
                               render_plot=False)
    assert study[0]["flow_W_m"] == pytest.approx(reference["flux_int"])
    assert study[0]["minimum_C"] == pytest.approx(reference["temp_min"])
    assert study[0]["cold_material"] == "WALL"
    assert study[1]["cold_material"] == "WALL"
    assert study[1]["flow_W_m"] < study[0]["flow_W_m"]
    assert study[1]["minimum_C"] > study[0]["minimum_C"] + 3
    assert study[1]["cold_x_mm"] == pytest.approx(190, abs=0.625)
    assert study[1]["cold_y_mm"] == pytest.approx(1500)


def test_scenario_one_changes_wall_and_reference_together():
    cfg = yaml.safe_load(Path("scenarios/scenario_1.yaml").read_text())
    for inputs, _, geom in variants(cfg, parse_variations(["wall_thick=360,450"])):
        width = inputs["variables.wall_thick"]
        assert geom.points["Frame_BL"].x == 50 + width - 150 - 70
        assert geom.points["ISG_Alu_BL"].x == 50 + width - 150
        assert geom.model.measurements.psi_reference[0].layers_mm["WALL"] == width
        assert geom.vars["x_wall_ext"] == 50 + width

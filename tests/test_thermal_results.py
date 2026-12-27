# Copyright (C) 2026 Thomas
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""Conservation and reference checks independent of the ISO point probes."""

import numpy as np
import pytest
import yaml

from backend.core.geometry import MaterialID
from backend.core.simulation_engine import solve_scenario
from backend.core.solver import calculate_thermal_results


def run(cfg, **kwargs):
    return solve_scenario({"name": cfg["name"], "cfg": cfg, "file_suffix": "test"},
                          render_plot=False, **kwargs)


def slab(side="left", ti=20.0, te=-5.0):
    """100 mm of homogeneous material between two air strips, 60 mm long."""
    vertical = side in ("bottom", "top")
    width, height = (60, 120) if vertical else (120, 60)
    start = 0 if side in ("left", "bottom") else 110
    return {
        "name": "Slab",
        "materials": [{"id": "SLAB", "lambda": 0.5}],
        "canvas": {"bounds": [0, width, 0, height], "grid": 10},
        "elements": [
            {"type": "rect", "material": "SLAB", "params": {
                "x": 0 if vertical else 10, "y": 10 if vertical else 0,
                "width": 60 if vertical else 100, "height": 100 if vertical else 60}},
            {"type": "rect", "material": "AIR_INT", "params": {
                "x": 0 if vertical else start, "y": start if vertical else 0,
                "width": 60 if vertical else 10, "height": 10 if vertical else 60}},
        ],
        "boundary_conditions": {"convective": {
            "internal": {"T": ti, "R": 0.15}, "external": {"T": te, "R": 0.05},
            "internal_check": {"R": 0.25}}},
        "measurements": {
            "psi_reference": [{"length_mm": 60, "layers_mm": {"SLAB": 100}}],
            "surface_metrics": [{"name": "Cold face", "type": "min",
                                 "boundary": "internal", "materials": ["SLAB"]}],
            "derived": [{"name": "Psi", "formula": "psi_value"},
                        {"name": "fRsi", "formula": "frsi"}],
        },
    }


@pytest.mark.parametrize("side", ["left", "right", "bottom", "top"])
@pytest.mark.parametrize(("ti", "te"), [(22, -3), (15, 30)])
def test_mirrored_slab_conserves_signed_heat_flow(side, ti, te):
    result = run(slab(side, ti, te), use_adaptive_mesh=False)
    conductance = 0.060 / (0.15 + 0.1 / 0.5 + 0.05)
    assert result["flux_int"] == pytest.approx((ti - te) * conductance)
    assert result["flux_ext"] == pytest.approx(-result["flux_int"])
    assert result["l2d"] == pytest.approx(conductance)
    assert result["psi_value"] == pytest.approx(0, abs=1e-10)
    surface = ti - (ti - te) * 0.25 / (0.25 + 0.1 / 0.5 + 0.05)
    assert result["temp_min"] == pytest.approx(surface)
    assert result["frsi_factor"] == pytest.approx((surface - te) / (ti - te))
    spot = result["cold_spot"]
    assert spot["material"] == "SLAB" and spot["metric"] == "Cold face"
    assert spot["value"] == result["temp_min"]
    normal, tangent = (("x_mm", "y_mm") if side in ("left", "right") else ("y_mm", "x_mm"))
    assert spot[normal] == pytest.approx(10 if side in ("left", "bottom") else 110)
    assert spot[tangent] in (5, 15, 25, 35, 45, 55)


def test_legacy_uniform_results_use_signed_flux_and_actual_film_drop():
    # A single hot cell loses heat to four faces. The conductances already
    # include film resistance, so the drop across each film is q * R / area.
    temp = np.full((3, 3), 15.)
    temp[1, 1] = 20.
    grid = np.full((3, 3), MaterialID.WALL)
    grid[1, 1] = MaterialID.AIR_INT
    g = np.full((3, 3), 0.1)
    result = calculate_thermal_results(temp, g, g, grid, grid == MaterialID.AIR_INT,
                                       dx_m=0.02, rsi=0.13)
    assert result["L2D"] == pytest.approx(2 / 25)
    assert result["MinT"] == pytest.approx(20 - 0.5 * 0.13 / 0.02)


def test_no_fabricated_psi_or_missing_surface_minimum():
    cfg = slab()
    del cfg["measurements"]["psi_reference"]
    cfg["measurements"]["surface_metrics"][0]["materials"] = ["GLASS"]
    result = run(cfg)
    assert result["l2d"] > 0
    assert result["psi_value"] is None
    assert result["measurements"]["Psi"]["value"] is None
    assert result["temp_min"] is None
    assert result["frsi_factor"] is None
    assert result["cold_spot"] is None
    assert "location" not in result["measurements"]["Cold face"]


def test_equal_temperatures_have_no_normalized_metrics():
    result = run(slab(ti=20, te=20))
    assert result["flux_int"] == pytest.approx(0, abs=1e-10)
    assert result["temp_min"] == pytest.approx(20)
    assert result["l2d"] is result["psi_value"] is result["frsi_factor"] is None


def test_no_second_pass_still_measures_surface_on_design_field():
    cfg = slab()
    cfg["measurements"]["derived"] = []
    cfg["measurements"]["surface_metrics"].append(
        {"name": "Outside", "type": "avg", "boundary": "external"})
    result = run(cfg)
    assert result["measurements"]["Cold face"]["value"] == pytest.approx(20 - 25 * 0.15 / 0.4)
    assert result["measurements"]["Outside"]["value"] == pytest.approx(-5 + 25 * 0.05 / 0.4)
    assert "location" not in result["measurements"]["Outside"]
    assert result["frsi_factor"] is None


def test_original_window_heat_balance_and_projected_lengths():
    with open("scenarios/scenario_1.yaml") as source:
        cfg = yaml.safe_load(source)
    result = run(cfg)
    assert result["flux_int"] > 0
    assert result["flux_int"] + result["flux_ext"] == pytest.approx(0, abs=1e-8)
    detached = result["window_reference_conductance"]
    assert detached > 0.37 * 1.1  # exposed glass alone
    expected_reference = 1.5 / (0.13 + 0.36 / 0.8 + 0.04) + detached
    assert result["psi_value"] == pytest.approx(result["flux_int"] / 25 - expected_reference)
    assert result["measurements"]["Psi"]["value"] == result["psi_value"]


def test_corner_reports_surface_minimum_without_a_window_reference():
    with open("scenarios/scenario_10_corner_360_450.yaml") as source:
        cfg = yaml.safe_load(source)
    result = run(cfg)
    assert result["flux_int"] > 0
    assert result["flux_int"] + result["flux_ext"] == pytest.approx(0, abs=1e-8)
    assert result["psi_value"] is None
    assert result["temp_min"] == result["measurements"]["MinT_Corner"]["value"]
    assert result["frsi_factor"] == pytest.approx((result["temp_min"] + 5) / 25)


@pytest.mark.parametrize(("inside", "outside"), [("bottom", "top"), ("top", "bottom"),
                                                  ("left", "right"), ("right", "left")])
def test_padded_boundaries_have_matching_signed_measurements(inside, outside):
    # Six complete 10 mm cells, including the two half cells at the films.
    cfg = slab()
    cfg["canvas"]["bounds"] = [0, 60, 0, 60]
    cfg["elements"] = [{"type": "rect", "material": "SLAB", "params": {
        "x": 0, "y": 0, "width": 60, "height": 60}}]
    cfg["boundary_conditions"]["convective"] = {
        inside: {"T": 25, "R": 0.15}, outside: {"T": 15, "R": 0.05}}
    cfg["measurements"]["boundary_flux"] = [
        {"name": side, "boundary": side} for side in (inside, outside)
    ]
    cfg["measurements"]["psi_reference"] = [{"length_mm": 60, "u_value": 1 / 0.32}]
    result = run(cfg, use_adaptive_mesh=False)
    assert result["flux_int"] == pytest.approx(1.875)
    assert result["measurements"][inside]["value"] == pytest.approx(1.875)
    assert result["measurements"][outside]["value"] == pytest.approx(-1.875)
    assert result["psi_value"] == pytest.approx(0, abs=1e-10)
    assert result["temp_min"] == pytest.approx(25 - 10 * 0.25 / 0.42)
    assert result["temp"].shape == (6, 6)
    normal = "x_mm" if inside in ("left", "right") else "y_mm"
    assert result["cold_spot"][normal] == pytest.approx(0 if inside in ("left", "bottom") else 60)


def test_anisotropic_mesh_uses_normal_cell_dimension():
    cfg = slab("top")
    cfg["refinement_zones"] = [{"x_min": 0, "x_max": 60, "y_min": 0, "y_max": 120,
                                "target_dx": 2, "target_dy": 5, "priority": 1}]
    result = run(cfg)
    assert result["temp_min"] == pytest.approx(7.5)
    assert result["psi_value"] == pytest.approx(0, abs=1e-10)
    assert result["cold_spot"]["y_mm"] == pytest.approx(110)
    assert result["cold_spot"]["x_mm"] % 2 == pytest.approx(1)


def test_face_coordinates_follow_the_model_origin_and_assessed_materials():
    cfg = slab()
    cfg["canvas"]["bounds"] = [-120, 0, -20, 40]
    for element in cfg["elements"]:
        element["params"]["x"] -= 120
        element["params"]["y"] -= 20
    cfg["measurements"]["surface_metrics"].extend([
        {"name": "Absent", "type": "min", "boundary": "internal", "materials": ["GLASS"], "assess": True},
        {"name": "Outer", "type": "max", "boundary": "external"},
    ])
    with pytest.warns(UserWarning, match="Absent"):
        result = run(cfg, use_adaptive_mesh=False)
    assert result["cold_spot"] is None
    inner = result["measurements"]["Cold face"]["location"]
    assert inner["x_mm"] == pytest.approx(-110)
    assert -20 < inner["y_mm"] < 40
    assert result["measurements"]["Outer"]["location"]["x_mm"] == pytest.approx(-10)


@pytest.mark.parametrize("reference", [
    {"length_mm": -20, "u_value": 2},
    {"length_mm": 60},
    {"length_mm": 60, "u_value": 1, "layers_mm": {"SLAB": 100}},
    {"length_mm": 60, "layers_mm": {"MISSING": 100}},
    {"length_mm": "${missing}", "u_value": 1.5},
])
def test_invalid_references_are_rejected(reference):
    cfg = slab()
    cfg["measurements"]["psi_reference"] = [reference]
    with pytest.raises(ValueError):
        run(cfg)


def test_yaml_materials_and_formulas_do_not_leak_between_runs():
    from backend.core.declarative_geometry import DeclarativeGeometry

    first = slab()
    first["variables"] = {"x": 3, "twice": "${x} * 2"}
    first["materials"].append({"id": "WALL", "lambda": 0.001})
    a = DeclarativeGeometry(first)
    b = DeclarativeGeometry(slab())
    assert a._resolve_material("WALL")[1] == 0.001
    assert b._resolve_material("WALL")[1] != 0.001
    assert first["variables"]["twice"] == "${x} * 2"
    assert a.data["variables"]["twice"] == 6


def test_invalid_selection_never_runs_every_scenario():
    from backend.core.simulation_engine import _select_scenarios

    assert _select_scenarios(["a", "b", "c"], ["1,3", "2"]) == ["a", "c", "b"]
    for token in ("0", "abc", "4", "1,"):
        with pytest.raises(ValueError):
            _select_scenarios(["a", "b", "c"], [token])


def test_air_film_probe_and_indoor_map_use_the_surface_not_air_cells():
    cfg = slab()
    cfg["measurements"]["point_probes"] = [{"name": "Wall", "x": 10, "y": 25}]
    result = run(cfg, use_adaptive_mesh=False)
    assert result["measurements"]["Wall"]["value"] == pytest.approx(10.625)
    indoor = result["indoor_faces"]
    assert indoor["segments"].shape == (6, 2, 2)
    np.testing.assert_allclose(indoor["segments"][:, :, 0], 10)
    np.testing.assert_allclose(indoor["temperature"], 7.5)


@pytest.mark.parametrize("key", ["SLAB", 1001])
def test_check_film_overrides_do_not_change_design_heat_flow(key):
    cfg = slab()
    cfg["materials"][0]["solver_id"] = 1001
    cfg["boundary_conditions"]["surface_resistance"] = {key: 0.1}
    result = run(cfg)
    assert result["flux_int"] == pytest.approx(3.75)
    assert result["temp_min"] == pytest.approx(20 - 25 * 0.1 / 0.35)


def test_dirichlet_faces_include_the_half_cells():
    cfg = slab()
    cfg["elements"] = [{"type": "rect", "material": "SLAB", "width": 120, "height": 60}]
    cfg["boundary_conditions"] = {"dirichlet": {"left": 24, "right": 0}}
    cfg["measurements"] = {"point_probes": [
        {"name": "Left face", "x": 0, "y": 5}, {"name": "Right face", "x": 120, "y": 5}]}
    result = run(cfg, use_adaptive_mesh=False)
    np.testing.assert_allclose(result["temp"][0], np.arange(23, 0, -2))
    assert result["measurements"]["Left face"]["value"] == pytest.approx(24)
    assert result["measurements"]["Right face"]["value"] == pytest.approx(0, abs=1e-10)
    assert result["l2d"] is None


def test_mixed_air_and_prescribed_surface_balance():
    cfg = slab()
    cfg["elements"][0]["params"]["width"] = 110
    cfg["boundary_conditions"]["dirichlet"] = {"right": -5}
    result = run(cfg, use_adaptive_mesh=False)
    assert result["name"] == cfg["name"]
    assert result["flux_int"] == pytest.approx(25 * 0.06 / (0.15 + 0.11 / 0.5))
    assert result["flux_fixed"] == pytest.approx(-result["flux_int"])
    assert result["flux_ext"] == 0


def test_isothermal_material_has_its_own_heat_balance():
    cfg = slab()
    cfg["materials"].append({"id": "WATER", "lambda": 0.6})
    cfg["elements"].append({"type": "rect", "material": "WATER",
                            "x": 50, "y": 0, "width": 20, "height": 60})
    cfg["boundary_conditions"]["fixed_materials"] = {"WATER": 10}
    result = run(cfg, use_adaptive_mesh=False)
    np.testing.assert_allclose(result["temp"][:, 5:7], 10)
    assert result["flux_fixed"] != 0
    assert result["flux_int"] + result["flux_ext"] + result["flux_fixed"] == pytest.approx(0, abs=1e-9)
    assert result["psi_value"] is result["frsi_factor"] is result["l2d"] is None


def test_frame_film_and_assessment_do_not_depend_on_labels():
    cfg = slab()
    cfg["materials"].append({"id": "FRAME", "lambda": 0.5})
    cfg["elements"].append({"type": "rect", "material": "FRAME", "x": 10, "y": 30,
                            "width": 100, "height": 30})
    metrics = cfg["measurements"]["surface_metrics"]
    metrics.append({"name": "MinT_Frame", "type": "min", "boundary": "internal", "materials": ["FRAME"]})
    first = run(cfg)
    assert first["cold_spot"]["material"] == "SLAB"
    assert first["measurements"]["MinT_Frame"]["value"] > first["temp_min"]
    metrics[1]["name"] = "Surface_Frame"
    metrics[0]["name"] = "Masonry"
    second = run(cfg)
    assert first["frsi_factor"] == pytest.approx(second["frsi_factor"])
    metrics[0]["assess"] = False
    metrics[1]["assess"] = True
    assert run(cfg)["cold_spot"]["material"] == "FRAME"


def test_reference_window_replaces_rebate_with_air_and_includes_glass_edge():
    with open("scenarios/scenario_5.yaml") as source:
        cfg = yaml.safe_load(source)
    cfg["variables"].update(grid_size=5, off_y=300)
    installed = run(cfg, use_adaptive_mesh=False)
    cfg["elements"] = [element for element in cfg["elements"]
                       if element["type"] == "window_detail" or element.get("material") == "AIR_INT"]
    cfg["canvas"]["bounds"][2] = 300
    cfg["measurements"]["psi_reference"] = []
    cfg["measurements"]["surface_metrics"] = []
    detached = run(cfg, use_adaptive_mesh=False)
    assert detached["l2d"] == pytest.approx(installed["window_reference_conductance"])
    assert detached["psi_value"] == pytest.approx(0, abs=1e-10)


def test_uniform_nonmultiple_size_preserves_reference_length():
    cfg = slab()
    cfg["canvas"]["bounds"][3] = 69
    for element in cfg["elements"]:
        element["params"]["height"] = 69
    cfg["measurements"]["psi_reference"][0]["length_mm"] = 69
    result = run(cfg, use_adaptive_mesh=False)
    assert result["mesh"]["y_coords"][-1] == pytest.approx(69)
    assert result["psi_value"] == pytest.approx(0, abs=1e-10)


def test_air_short_circuit_is_rejected_outside_comparison_cli():
    cfg = slab()
    cfg["elements"][0]["params"]["height"] = 50
    with pytest.raises(ValueError, match="air touch"):
        run(cfg)

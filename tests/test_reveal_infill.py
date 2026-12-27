"""Check the physical layout and numerical assumptions of the reveal study."""

import numpy as np
import pytest
import yaml

from backend.core.declarative_geometry import DeclarativeGeometry
from backend.core.geometry import MaterialID, build_material_grid
from backend.core.mesh import UniformMesh
from backend.core.simulation_engine import solve_scenario
from backend.scripts.compare_reveal_infill import BASE, VARIANTS, make_config, surface_details
from backend.scripts.compare_window_position import position_config


@pytest.mark.parametrize("wall", [360.0, 450.0])
@pytest.mark.parametrize("variant", VARIANTS)
def test_retained_rebate_and_flush_frame(wall, variant):
    geom = DeclarativeGeometry(make_config(variant, wall))
    v = geom.data["variables"]
    mesh = UniformMesh(geom, grid_size_mm=2.5)
    mesh.generate()
    material, _ = build_material_grid(geom, mesh.xc, mesh.yc)

    def at(x, y):
        return build_material_grid(geom, np.array([x]), np.array([y]))

    # The 60 mm dimension is perpendicular to the wall depth, not along it.
    fill, k = at(v["x_wall_int"] + 10, v["y_reveal"] + 30)
    assert fill.item() == (MaterialID.AIR_INT if variant == "open" else MaterialID.REVEAL_INS)
    if variant != "open":
        assert k.item() == VARIANTS[variant][1]

    # Every variant preserves the entire original masonry rebate.
    for x in (v["x_rebate"] + 1, v["x_wall_ext"] - 1):
        for y in (v["y_reveal"] + 1, v["y_rebate"] - 1):
            assert at(x, y)[0].item() == MaterialID.WALL
    assert at(v["x_frame"] + 35, v["y_rebate"] + 5)[0].item() == MaterialID.SPACER
    assert at(v["x_wall_ext"] - 1, v["y_frame"] + 20)[0].item() == MaterialID.FRAME
    outside = MaterialID.STYRODUR if variant == "local_external_collar" else MaterialID.AIR_EXT
    assert at(v["x_wall_ext"] + 1, v["y_frame"] + 20)[0].item() == outside
    assert at(v["x_wall_ext"] + v["external_ins_thick"] + 1,
              v["y_frame"] + 20)[0].item() == MaterialID.AIR_EXT
    if VARIANTS[variant][2]:
        for x in (v["x_wall_int"] + 1, v["x_rebate"] + 10, v["x_frame"] - 1):
            assert at(x, v["y_rebate"] + 5)[0].item() == MaterialID.INSULATION

    # No artificial opening between room and outdoors at the frame/old rebate.
    for a, b in ((material[:-1], material[1:]), (material[:, :-1], material[:, 1:])):
        assert not np.any(((a == 0) & (b == 1)) | ((a == 1) & (b == 0)))


def test_surface_pass_matches_one_dimensional_wall():
    config = make_config("aac")
    geom = DeclarativeGeometry(config)
    result = solve_scenario({"name": "reveal_reference", "cfg": geom},
                            use_adaptive_mesh=False, render_plot=False)
    details, _ = surface_details(result, geom)
    # Far from the reveal the solution must recover the analytical wall result
    # for Rsi=0.25, confirming that the returned field is the second pass.
    x = result["mesh"]["x_coords"]
    column = np.searchsorted(x, geom.data["variables"]["x_wall_int"])
    r_half = 0.0025 / (2 * 0.8)
    actual = (result["temp"][0, column] * 0.25 + 20 * r_half) / (0.25 + r_half)
    expected = 20 - 25 * 0.25 / (0.25 + 0.360 / 0.8 + 0.04)
    assert actual == pytest.approx(expected, abs=0.01)
    assert result["psi_value"] is None
    assert result["conditions"]["surface_rsi"] == 0.25
    assert result["conditions"]["surface_overrides"] == {"FRAME": 0.13, "GLASS": 0.13}
    assert details["cold_x_from_inner_wall_mm"] > 200
    assert details["cold_y_from_old_reveal_mm"] == pytest.approx(60)
    assert details["connection_surface_min_c"] == pytest.approx(result["temp_min"])
    assert details["fill_area_surface_min_c"] > details["connection_surface_min_c"]
    assert result["frsi_factor"] == pytest.approx((result["temp_min"] + 5) / 25)


@pytest.mark.parametrize("wall", [360.0, 450.0])
@pytest.mark.parametrize("homogeneous", [False, True])
def test_previous_window_is_behind_intact_rebate(wall, homogeneous):
    geom = DeclarativeGeometry(position_config("previous", wall, 2.5, homogeneous))
    v = geom.data["variables"]
    assert v["x_frame"] + v["frame_depth"] == v["x_rebate"]
    assert v["y_frame"] == v["y_reveal"] + 10
    m, _ = build_material_grid(geom, np.array([v["x_rebate"] - 1, v["x_rebate"] + 1]),
                              np.array([v["y_reveal"] + 30]))
    assert m.tolist() == [[MaterialID.FRAME, MaterialID.WALL]]
    mesh = UniformMesh(geom, grid_size_mm=2.5)
    mesh.generate()
    material, _ = build_material_grid(geom, mesh.xc, mesh.yc)
    assert not np.any(material == MaterialID.REVEAL_INS)
    for a, b in ((material[:-1], material[1:]), (material[:, :-1], material[:, 1:])):
        assert not np.any(((a == 0) & (b == 1)) | ((a == 1) & (b == 0)))
    if homogeneous:
        assert 1 / (0.13 + 0.070 / v["frame_lambda"] + 0.04) == pytest.approx(1.3)
        assert not np.any(material == MaterialID.GLASS)


def test_published_scenarios_match_the_study():
    """The CLI and the variants loaded through the UI must use the same inputs."""
    expected = {
        f"scenario_13{chr(98 + index)}_{variant}.yaml": make_config(variant)
        for index, variant in enumerate(VARIANTS) if variant != "aac"
    }
    expected.update({
        "scenario_14_previous_position.yaml": position_config("previous", grid=2.5),
        "scenario_14b_previous_uw13_equivalent.yaml": position_config("previous", grid=2.5, homogeneous=True),
        "scenario_14c_flush_uw13_equivalent.yaml": position_config("flush_aac", grid=2.5, homogeneous=True),
    })
    for filename, config in expected.items():
        assert yaml.safe_load((BASE.parent / filename).read_text(encoding="utf-8")) == config, filename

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

import pytest
from backend.core.run_iso_tests import column_probes
from backend.core.simulation_engine import solve_scenario


@pytest.mark.slow
def test_iso_case_1_checkpoints(iso_case_1_data):
    probes = list(column_probes())
    assert len(probes) == 28
    iso_case_1_data["measurements"]["point_probes"].extend(probes)
    result = solve_scenario({"name": "ISO 1", "cfg": iso_case_1_data}, render_plot=False)
    for name, reading in result["measurements"].items():
        assert reading["passed"], f"{name}: {reading}"


@pytest.mark.slow
@pytest.mark.parametrize("use_adaptive", [False, True])
def test_iso_case_2_checkpoint(iso_case_2_data, use_adaptive):
    """
    ISO 10211 Case 2: Multi-Material Bridge
    This test verifies temperatures at points A-I and heat flux using the full simulation engine.
    The engine handles convective boundary conditions via domain padding.
    Parameterized to test both Uniform (Standard) and Adaptive (Optimization) meshes.
    """
    # Wrap data in scenario definition expected by solve_scenario
    scenario_def = {
        "name": f"ISO Case 2 Test ({'Adaptive' if use_adaptive else 'Uniform'})",
        "file_suffix": "test_iso_case_2",
        "cfg": iso_case_2_data
    }
    
    result = solve_scenario(scenario_def, use_adaptive_mesh=use_adaptive, render_plot=False)
    measurements = result["measurements"]
    for name in [*"ABCDEFGHI", "Interior Heat Flux"]:
        reading = measurements[name]
        assert reading["passed"], f"{name}: {reading}"
    assert result["flux_int"] == pytest.approx(measurements["Interior Heat Flux"]["value"])
    assert result["flux_int"] + result["flux_ext"] == pytest.approx(0, abs=1e-6)
    assert result["psi_value"] is None

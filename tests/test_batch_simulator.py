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
import pandas as pd
from unittest.mock import MagicMock, patch
from backend.core.batch_simulator import BatchSimulator, get_nested_value, set_nested_value, flatten_dict

class TestDictHelpers:
    def test_get_nested_value(self):
        data = {'a': 1, 'b': {'c': 2, 'd': [3, 4]}}
        assert get_nested_value(data, 'a') == 1
        assert get_nested_value(data, 'b.c') == 2
        assert get_nested_value(data, 'b.d.0') == 3
        # assert get_nested_value(data, 'b.d.1') == 4

    def test_set_nested_value(self):
        data = {'a': 1, 'b': {'c': 2, 'd': [3, 4]}}
        set_nested_value(data, 'a', 10)
        assert data['a'] == 10
        set_nested_value(data, 'b.c', 20)
        assert data['b']['c'] == 20
        set_nested_value(data, 'b.d.1', 40)
        assert data['b']['d'][1] == 40

    def test_flatten_dict(self):
        data = {'a': 1, 'b': {'c': 2}}
        flat = flatten_dict(data)
        assert flat['a'] == 1
        assert flat['b.c'] == 2

class TestBatchSimulator:
    @pytest.fixture
    def sample_config(self):
        return {
            "name": "Slab",
            "variables": {"thickness": 0.1},
            "canvas": {"bounds": [0, 1, 0, 1], "grid": 0.1},
            "elements": [{"type": "rect", "material": "WALL", "width": "${thickness}", "height": 1}],
        }

    @patch('backend.core.batch_simulator.solve_scenario')
    @patch('backend.core.batch_simulator.multiprocessing.Pool')
    def test_run_sweep(self, mock_pool, mock_solve, sample_config):
        # Mock pool
        pool_instance = MagicMock()
        mock_pool.return_value.__enter__.return_value = pool_instance
        def side_effect_map(func, iterable):
            return [func(item) for item in iterable]
        pool_instance.map.side_effect = side_effect_map

        # Mock solve_scenario
        mock_solve.return_value = {
            "name": "test",
            "measurements": {
                "Psi": {"value": 0.5},
                "fRsi": {"value": 0.7}
            }
        }

        sim = BatchSimulator(sample_config)
        df = sim.run_sweep('variables.thickness', 0.1, 0.3, 0.1)
        
        assert len(df) == 3
        assert df.iloc[0]['psi_value'] == 0.5
        assert df.iloc[0]['value'] == pytest.approx(0.1)


def test_sweep_rejects_changes_to_only_the_reference():
    simulator = BatchSimulator({
        "name": "Slab",
        "variables": {"length": 60, "width": 100},
        "canvas": {"bounds": [0, 100, 0, 60], "grid": 5},
        "elements": [{"type": "rect", "material": "WALL", "width": "${width}", "height": 60}],
        "measurements": {"psi_reference": [{"length_mm": "${length}", "u_value": 1.5}]},
    })
    available = simulator.get_optimizable_parameters()
    assert "variables.width" in available
    assert "variables.length" not in available
    assert "measurements.psi_reference.0.u_value" not in available
    with pytest.raises(ValueError, match="does not change"):
        simulator.run_sweep("variables.length", 60, 120, 10)

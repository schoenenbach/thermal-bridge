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
import numpy as np
from backend.core.solver import (
    calculate_conductances, 
    calculate_conductances_uniform,
    solve,
    calculate_thermal_results
)

def test_conductance_uniform_1d():
    """Test standard conductance calculation for uniform 1D case."""
    # 3x3 grid, uniform conductivity k=1, uniform grid size 1m
    cond = np.ones((3, 3))
    dx = 1.0
    dy = 1.0
    
    Gh, Gv = calculate_conductances(cond, dx, dy)
    
    # For horizontal: G = (2*dy) / (dx/k + dx/k) = 2 / (1 + 1) = 1.0
    # Expected Gh shape: (3, 3) - solver returns same size array (using roll)
    assert Gh.shape == (3, 3)
    assert np.allclose(Gh, 1.0)
    
    # For vertical: G = (2*dx) / (dy/k + dy/k) = 1.0
    # Expected Gv shape: (3, 3)
    assert Gv.shape == (3, 3)
    assert np.allclose(Gv, 1.0)

def test_conductance_harmonic_mean():
    """Test harmonic mean logic for interface conductivity."""
    # 1x2 grid: Left k=1, Right k=2
    # dx=1, dy=1
    cond = np.array([[1.0, 2.0]])
    dx_arr = np.array([1.0, 1.0])
    dy_arr = np.array([1.0])
    
    Gh, Gv = calculate_conductances(cond, dx_arr, dy_arr)
    
    # Horizontal interface:
    # R_left = 0.5/1 = 0.5
    # R_right = 0.5/2 = 0.25
    # R_total = 0.75
    # G = 1/0.75 = 1.333...
    
    expected_G = 1.0 / ( (1.0/(1.0+1e-12)) + (1.0/(2.0+1e-12)) ) * 2.0 * 1.0
    # Note: calculate_conductances formula: G = 2*dy / (dxL/kL + dxR/kR)
    # = 2*1 / (1/1 + 1/2) = 2 / 1.5 = 1.333
    
    assert np.isclose(Gh[0, 0], 1.33333333)

def test_solve_linear_gradient(solver_lib):
    """Test solving a simple 1D linear gradient."""
    # 10x10 uniform grid
    rows, cols = 10, 10
    temp = np.zeros((rows, cols))
    
    # Uniform conductivity k=1
    cond = np.ones((rows, cols))
    
    # Conductances
    Gh, Gv = calculate_conductances_uniform(cond)
    
    # Fixed boundaries: Top=10, Bottom=0
    fixed_mask = np.zeros((rows, cols), dtype=bool)
    fixed_values = np.zeros((rows, cols))
    
    fixed_mask[0, :] = True  # Bottom row
    fixed_values[0, :] = 0.0
    
    fixed_mask[-1, :] = True # Top row
    fixed_values[-1, :] = 10.0
    
    # Initial guess
    temp[:] = 5.0
    temp[0, :] = 0.0
    temp[-1, :] = 10.0
    
    # Solve
    temp = solve(temp, Gh, Gv, fixed_mask, fixed_values, 
          max_iter=5000, tol=1e-6, verbose=False)
    
    # Check middle row (index 4.5 -> 5 approx)
    # Expected profile: 0, 1.11, 2.22... 10
    # Actually for 10 rows:
    # y=0 -> T=0
    # y=9 -> T=10
    # Gradient is 10/9 per row = 1.111
    # Row 5 (y=5) should be 5 * 1.111 = 5.555
    
    expected_row_5 = 5 * (10.0 / 9.0)
    assert np.allclose(temp[5, :], expected_row_5, atol=1e-3)

def test_solve_convergence(solver_lib):
    """Test that solver reports convergence."""
    # Tiny 5x5 grid
    rows, cols = 5, 5
    temp = np.zeros((rows, cols))
    cond = np.ones((rows, cols))
    Gh, Gv = calculate_conductances_uniform(cond)
    
    fixed_mask = np.zeros((rows, cols), dtype=bool)
    fixed_mask[0,0] = True
    fixed_values = np.zeros((rows, cols))
    
    # Solve
    final_temp = solve(temp, Gh, Gv, fixed_mask, fixed_values, 
                       max_iter=1000, tol=1e-5, verbose=False)
    
    # Any check? Just ensure it ran without error
    assert final_temp is not None
    assert final_temp.shape == (rows, cols)


@pytest.mark.parametrize("shape", [(1, 1), (1, 6), (7, 1), (4, 5)])
def test_sparse_matrix_matches_local_heat_balance(shape):
    """Check all four neighbours including partial fixed edges and row ends."""
    from backend.core.solver import build_sparse_system

    rng = np.random.default_rng(42)
    gh, gv, values = rng.uniform(0.01, 2, (3, *shape))
    fixed = rng.integers(0, 2, shape, dtype=np.int32)
    matrix, rhs = build_sparse_system(gh, gv, fixed, values)
    expected = np.zeros(matrix.shape)
    rows, cols = shape
    for y, x in np.ndindex(shape):
        i = y * cols + x
        if fixed[y, x]:
            expected[i, i] = 1
            continue
        for dy, dx, g in [(0, 1, gh), (0, -1, gh), (1, 0, gv), (-1, 0, gv)]:
            v, u = y + dy, x + dx
            if 0 <= v < rows and 0 <= u < cols:
                link = g[min(y, v), min(x, u)]
                expected[i, v * cols + u] = -link
                expected[i, i] += link
    np.testing.assert_allclose(matrix.toarray(), expected)
    np.testing.assert_array_equal(rhs.reshape(shape), fixed * values)


def test_unanchored_conducting_component_is_rejected():
    field = np.zeros((1, 4))
    gh = np.array([[1., 0., 1., 0.]])
    mask = np.array([[True, False, False, False]])
    with pytest.raises(ValueError, match="isolated"):
        solve(field, gh, field, mask, field)


def test_native_sor_fails_on_exhausted_iteration_budget():
    field = np.zeros((1, 4))
    mask = np.array([[True, False, False, True]])
    with pytest.raises(RuntimeError, match="converge"):
        solve(field, np.ones_like(field), field, mask, np.array([[20., 0., 0., -5.]]),
              backend="sor", max_iter=1)

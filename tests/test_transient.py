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
import os
from backend.core.geometry import SketchGeometry, build_material_grid, build_transient_grid, MaterialID
from backend.core.mesh import UniformMesh
from backend.core.solver import solve_transient, get_solver_lib

def test_transient_solver_1d_diffusion():
    """
    Test 1D heat diffusion in a bar.
    Left side fixed at 20C, Right side fixed at 0C.
    Initial temp 0C.
    Check if temperature propagates correctly over time.
    """
    # Setup Geometry (100mm bar)
    geom = SketchGeometry()
    # Use 30mm height with 10mm grid -> 3 rows
    geom.set_canvas(0, 100, 0, 30)
    geom.add_point("A", 0, 0)
    geom.add_point("B", 100, 0)
    geom.add_point("C", 100, 30)
    geom.add_point("D", 0, 30)
    geom.add_shape(["A", "B", "C", "D"], MaterialID.WALL) # Lambda ~0.81, rho~1800, c~1000
    
    # Mesh
    mesh = UniformMesh(geom, grid_size_mm=10.0) # 10x3 cells
    mesh.generate()
    
    # Material Grids
    grid_map, cond = build_material_grid(geom, mesh.xc, mesh.yc)
    rho, cp = build_transient_grid(geom, grid_map)
    
    # Capacitance
    dx = 0.01 # 10mm
    dy = 0.01 # 10mm
    # C = rho * cp * dx * dy
    capacitance = rho * cp * dx * dy
    
    # Conductance
    # G = (2*dy) / (dx/k + dx/k) = dy * k / dx
    # Horizontal G
    k = 0.81
    Gh = np.zeros_like(cond)
    Gh[:, :-1] = dy * k / dx
    
    Gv = np.zeros_like(cond) # Adiabatic top/bottom (ignore vertical flow or set to 0)
    
    # Setup State
    # Shape (NY, NX) -> (1, 10)
    temp = np.zeros_like(cond)
    mask = np.zeros_like(cond, dtype=int)
    values = np.zeros_like(cond)
    
    # Fix Left (20C)
    mask[:, 0] = 1
    values[:, 0] = 20.0
    temp[:, 0] = 20.0
    
    # Fix Right (0C) - actually let it float? No, let's fix it for steady state target.
    mask[:, -1] = 1
    values[:, -1] = 0.0
    temp[:, -1] = 0.0
    
    # Run loop
    dt = 60.0 # 1 minute
    steps = 60 # 1 hour
    
    temp_prev = temp.copy()
    
    for _ in range(steps):
        temp_prev[:] = temp[:]
        temp = solve_transient(temp, temp_prev, Gh, Gv, capacitance, mask, values, dt)
        
    print(f"Final Temp: {temp}")
    
    # Check that temperature increased in the middle
    # Center node index 5 (x=55mm), middle row 1
    mid_idx = 5
    t_mid = temp[1, mid_idx]
    
    assert t_mid > 0.0, "Temperature should diffuse into the bar"
    assert t_mid < 20.0, "Temperature should not exceed source"
    
    # Check monotonicity (closer to source = hotter)
    for i in range(mesh.nx - 1):
        assert temp[1, i] >= temp[1, i+1] - 1e-9, "Temperature should be monotonic"

def test_transient_conservation():
    """Insulated edge cells retain their energy, including on one-row grids."""
    initial = np.array([[30., 10., 0.]])
    capacity = np.array([[1., 2., 4.]])
    gh = np.ones_like(initial)
    gv = np.zeros_like(initial)
    mask = np.zeros_like(initial, dtype=bool)

    def advance(temp, steps):
        return solve_transient(temp, temp, gh, gv, capacity, mask, initial,
                               dt=0.25, steps=steps, tol=1e-10)

    result = advance(initial, 3)
    assert np.sum(result * capacity) == pytest.approx(50.0, abs=1e-8)
    assert result[0, 0] < 30 and result[0, -1] > 0
    single = advance(initial, 1)
    assert not np.allclose(single, result)
    np.testing.assert_allclose(advance(advance(single, 1), 1), result)
    np.testing.assert_array_equal(initial, [[30., 10., 0.]])


def test_native_sor_agrees_with_sparse_at_insulated_edges():
    from backend.core.solver import solve

    initial = np.zeros((4, 6))
    mask = np.zeros_like(initial, dtype=bool)
    mask[0, 0] = mask[-1, -1] = True
    fixed = initial.copy()
    fixed[-1, -1] = 20
    gh = np.ones_like(initial)
    gv = gh * 0.5
    args = (initial, gh, gv, mask, fixed)
    expected = solve(*args, verbose=False)
    actual = solve(*args, backend="sor", omega=1.5, tol=1e-11, verbose=False)
    np.testing.assert_allclose(actual, expected, atol=1e-8)


if __name__ == "__main__":
    test_transient_solver_1d_diffusion()
    print("Test Passed")


def test_stiff_step_matches_direct_euler_and_conserves_energy():
    # A thin metal link couples the two interior cells far more strongly
    # than their boundary films. One sweep cannot equilibrate them.
    gh = np.array([[0.5, 200., 0.2, 0.]])
    gv = np.zeros_like(gh)
    old = np.array([[20., 7.5, 7.5, -5.]])
    capacity = np.array([[0., 30., 90., 0.]])
    fixed = np.array([[True, False, False, True]])
    expected = old[0, 1:3]
    for _ in range(2):
        expected = np.linalg.solve([[200.6, -200], [-200, 200.5]],
                                   [10 + 0.1 * expected[0], -1 + 0.3 * expected[1]])
    result = solve_transient(old, old, gh, gv, capacity, fixed, old, dt=300, steps=2, max_iter=1)
    np.testing.assert_allclose(result[0, 1:3], expected, atol=1e-10)
    first = solve_transient(old, old, gh, gv, capacity, fixed, old, dt=300, max_iter=1)
    incoming = 0.5 * (20 - first[0, 1]) + 0.2 * (-5 - first[0, 2])
    assert np.sum((first - old) * capacity) / 300 == pytest.approx(incoming, abs=1e-9)


def test_storage_uses_registry_or_explicit_values():
    from backend.core.declarative_geometry import DeclarativeGeometry

    cfg = {"name": "Store", "canvas": {"bounds": [0, 10, 0, 10], "grid": 1}, "elements": [],
           "materials": [{"id": "CUSTOM", "lambda": 0.5, "density": 450, "heat_capacity": 1500}]}
    geom = DeclarativeGeometry(cfg)
    grid = np.array([[geom.material_id("CUSTOM"), geom.material_id("insulation_generic")]])
    rho, cp = build_transient_grid(geom, grid)
    np.testing.assert_allclose(rho * cp, [[675000, 28000]])
    assert geom._resolve_material(MaterialID.WALL) == geom._resolve_material("WALL")
    with pytest.raises(ValueError, match="Unknown numeric"):
        geom._resolve_material(123456)
    del cfg["materials"][0]["density"]
    with pytest.raises(ValueError, match="density"):
        build_transient_grid(DeclarativeGeometry(cfg), grid)

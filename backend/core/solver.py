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

"""
Unified Solver Module for Thermal Bridge Calculations

Consolidates all solver logic:
- C++ library loading
- Conductance calculation
- Temperature field solving
- Psi-value / fRsi calculation
- Result plotting
"""

import os
import ctypes
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from io import BytesIO
from typing import Tuple, Dict, Optional, Union, BinaryIO

from backend.core.boundary import interface_faces
from backend.core.config import TEMP_INT, TEMP_EXT, RSI_WALL

# --- C++ Library Loading ---
SO_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "solver", "thermal_solver_core.so"))
_lib = None


def get_solver_lib():
    """Load and return the C++ solver library (singleton pattern)."""
    global _lib
    if _lib is not None:
        return _lib
    
    lib = ctypes.CDLL(SO_PATH)
    real = ctypes.POINTER(ctypes.c_double)
    integer = ctypes.POINTER(ctypes.c_int)
    size = ctypes.c_int
    scalar = ctypes.c_double
    lib.solve_general_conductance.argtypes = [
        real, real, real, integer, real, size, size, size, scalar, scalar
    ]
    lib.solve_general_conductance.restype = scalar
    lib.solve_transient_step.argtypes = [
        real, real, real, real, real, integer, real, size, size, size, scalar, scalar
    ]
    lib.solve_transient_step.restype = scalar
    if hasattr(lib, "solve_red_black"):
        lib.solve_red_black.argtypes = [real, real, integer, real, size, size, size, scalar]
        lib.solve_red_black.restype = scalar
    _lib = lib
    return lib


# --- Conductance Calculation ---
def calculate_conductances(cond: np.ndarray, 
                           dx_array: np.ndarray, 
                           dy_array: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Calculate horizontal (Gh) and vertical (Gv) conductance matrices.
    
    Uses harmonic mean for interface conductivity, suitable for variable mesh.
    
    Args:
        cond: 2D array of thermal conductivities [W/(m·K)]
        dx_array: 1D array of cell widths (nx elements) [mm]
        dy_array: 1D array of cell heights (ny elements) [mm]
        
    Returns:
        Tuple of (Gh, Gv) conductance matrices [W/(m·K)]
    """
    # Handle uniform grid case
    if np.isscalar(dx_array) or dx_array.ndim == 0:
        dx_array = np.full(cond.shape[1], float(dx_array))
    if np.isscalar(dy_array) or dy_array.ndim == 0:
        dy_array = np.full(cond.shape[0], float(dy_array))
    
    if any(not np.all(np.isfinite(v) & (v > 0)) for v in (dx_array, dy_array, cond)):
        raise ValueError("Cell sizes and conductivities must be finite and positive")
    rx = dx_array[None, :] / cond
    ry = dy_array[:, None] / cond
    Gh = 2 * dy_array[:, None] / (rx + np.roll(rx, -1, axis=1))
    Gv = 2 * dx_array[None, :] / (ry + np.roll(ry, -1, axis=0))
    return Gh, Gv


def calculate_conductances_uniform(cond: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Simplified conductance calculation for uniform grids.
    
    For uniform dx=dy grids, G = k_harmonic (geometric factors cancel).
    
    Args:
        cond: 2D array of thermal conductivities
        
    Returns:
        Tuple of (Gh, Gv) conductance matrices
    """
    k_right = np.roll(cond, -1, axis=1)
    Gh = 2 * cond * k_right / (cond + k_right + 1e-12)
    
    k_down = np.roll(cond, -1, axis=0)
    Gv = 2 * cond * k_down / (cond + k_down + 1e-12)
    
    return Gh, Gv


# --- Sparse Matrix Assembly ---
from scipy import sparse
from scipy.sparse.linalg import factorized, spsolve


def build_sparse_system(Gh: np.ndarray, 
                        Gv: np.ndarray, 
                        fixed_mask: np.ndarray, 
                        fixed_values: np.ndarray) -> Tuple[sparse.csr_matrix, np.ndarray]:
    """
    Build sparse matrix system Ax = b for steady-state heat equation.
    
    The discretized equation for node (i,j) is:
        Sum(G_neighbor * (T_neighbor - T_ij)) = 0
    
    Rearranging:
        T_ij * Sum(G_neighbors) = Sum(G_neighbor * T_neighbor)
    
    For Dirichlet (fixed) nodes: row is identity, RHS is fixed value.
    
    Args:
        Gh: Horizontal conductance matrix (i,j) -> (i,j+1)
        Gv: Vertical conductance matrix (i,j) -> (i+1,j)
        fixed_mask: Boolean mask of fixed temperature nodes
        fixed_values: Fixed temperature values
        
    Returns:
        Tuple of (A, b) where A is sparse CSR matrix, b is RHS vector
    """
    rows, cols = Gh.shape
    n = rows * cols
    fixed = np.asarray(fixed_mask, dtype=bool)
    free = ~fixed.ravel()

    # Each link contributes to both endpoints. Exclude the last column/row
    # because conductance arrays have a spare entry at each domain edge.
    diagonal = np.zeros((rows, cols), dtype=float)
    diagonal[:, 1:] += Gh[:, :-1]
    diagonal[:, :-1] += Gh[:, :-1]
    diagonal[1:, :] += Gv[:-1, :]
    diagonal[:-1, :] += Gv[:-1, :]
    diagonal[fixed] = 1.0

    # In row-major order horizontal neighbours are one entry apart and
    # vertical neighbours are cols entries apart. Keep fixed columns in
    # free equations, but give each fixed row just its identity entry.
    bands = {0: diagonal.ravel()}
    if cols > 1:
        horizontal = np.negative(Gh, dtype=float)
        horizontal[:, -1] = 0  # no link from a row end to the next row
        links = horizontal.ravel()[:-1]
        bands[-1] = links * free[1:]
        bands[1] = links * free[:-1]
    if rows > 1:
        links = -Gv[:-1, :].ravel()
        bands[-cols] = links * free[cols:]
        bands[cols] = links * free[:-cols]
    matrix = sparse.diags(list(bands.values()), list(bands), shape=(n, n), format="csr")
    rhs = np.where(fixed, fixed_values, 0.0).ravel()
    return matrix, rhs


def _check_stationary_anchors(Gh, Gv, fixed_mask, matrix=None):
    """Every conductive component needs at least one prescribed temperature."""
    fixed = np.asarray(fixed_mask, dtype=bool)
    if not fixed.any():
        raise ValueError("Stationary model needs a fixed temperature or air boundary")
    if np.all(Gh[:, :-1] > 0) and np.all(Gv[:-1, :] > 0):
        return
    if matrix is None:
        matrix, _ = build_sparse_system(Gh, Gv, fixed, np.zeros_like(Gh))
    count, labels = sparse.csgraph.connected_components(matrix, directed=False)
    if np.unique(labels[fixed.ravel()]).size != count:
        raise ValueError("A thermally isolated region has no fixed temperature or air boundary")


def solve_sparse(Gh: np.ndarray,
                 Gv: np.ndarray,
                 fixed_mask: np.ndarray,
                 fixed_values: np.ndarray,
                 verbose: bool = True) -> np.ndarray:
    """
    Solve steady-state heat equation using sparse direct solver (spsolve).
    
    This is faster and more robust than iterative SOR for stiff systems.
    
    Args:
        Gh: Horizontal conductance matrix
        Gv: Vertical conductance matrix
        fixed_mask: Boolean mask of fixed temperature nodes
        fixed_values: Fixed temperature values
        verbose: Print timing info
        
    Returns:
        2D temperature field
    """
    import time
    
    rows, cols = Gh.shape
    
    if verbose:
        print(f"  Building sparse system ({rows}x{cols} = {rows*cols} nodes)...")
    
    t0 = time.perf_counter()
    A, b = build_sparse_system(Gh, Gv, fixed_mask, fixed_values)
    _check_stationary_anchors(Gh, Gv, fixed_mask, A)
    t_build = time.perf_counter() - t0
    
    if verbose:
        print(f"  Matrix assembly: {t_build*1000:.1f}ms, nnz={A.nnz}")
    
    t0 = time.perf_counter()
    T_flat = spsolve(A, b)
    if not np.all(np.isfinite(T_flat)):
        raise RuntimeError("Stationary solution contains non-finite temperatures")
    t_solve = time.perf_counter() - t0
    
    if verbose:
        print(f"  Direct solve: {t_solve*1000:.1f}ms")
    
    return T_flat.reshape(rows, cols)


def solve_with_cavity_iteration(
    cond: np.ndarray,
    grid_map: np.ndarray,
    dx_m: float,
    dy_m: float,
    fixed_mask: np.ndarray,
    fixed_values: np.ndarray,
    cavity_material_id: int = 8,
    max_cavity_iterations: int = 10,
    cavity_tol: float = 0.01,
    eps_hot: float = 0.9,
    eps_cold: float = 0.9,
    verbose: bool = True
) -> Tuple[np.ndarray, list]:
    """
    Solve with iterative λ_eq recalculation for air cavities per ISO 10077-2.
    
    The solver performs the following iteration:
    1. Detect all cavity regions via flood-fill
    2. Solve temperature field with current λ_eq values
    3. Calculate new λ_eq from surface temperatures for each cavity
    4. Update conductivity array with new λ_eq
    5. Repeat 2-4 until max surface temperature change < cavity_tol
    
    Args:
        cond: Initial conductivity array (will be modified)
        grid_map: Material ID array
        dx_m: Grid cell width (m)
        dy_m: Grid cell height (m)
        fixed_mask: Boolean mask of fixed temperature nodes
        fixed_values: Fixed temperature values
        cavity_material_id: Material ID for cavity cells (default: 8 = CAVITY)
        max_cavity_iterations: Maximum outer iterations (default: 10)
        cavity_tol: Convergence tolerance for temperature change (K)
        eps_hot: Emissivity of hot (interior) cavity surface
        eps_cold: Emissivity of cold (exterior) cavity surface
        verbose: Print iteration progress
        
    Returns:
        Tuple of (temperature_field, lambda_eq_history) where lambda_eq_history
        is a list of λ_eq values per iteration for each cavity
    """
    from backend.core.cavity import (
        detect_cavities,
        update_cavity_conductivities,
        get_cavity_surface_temperatures
    )
    
    # Detect cavities
    cavities = detect_cavities(grid_map, dx_m, dy_m, cavity_material_id)
    
    if not cavities:
        if verbose:
            print("[cavity] No cavities detected, using standard solve")
        Gh, Gv = calculate_conductances(cond, 
                                        np.full(cond.shape[1], dx_m * 1000),  # Convert to mm
                                        np.full(cond.shape[0], dy_m * 1000))
        temp = solve_sparse(Gh, Gv, fixed_mask, fixed_values, verbose=verbose)
        return temp, []
    
    if verbose:
        print(f"[cavity] Detected {len(cavities)} cavity region(s)")
        for i, cav in enumerate(cavities):
            print(f"  Cavity {i+1}: d={cav.d*1000:.1f}mm, b={cav.b*1000:.1f}mm, cells={len(cav.cells)}")
    
    lambda_history = []
    temp_prev = None
    
    for iteration in range(max_cavity_iterations):
        # Calculate conductances with current λ values
        dx_mm = np.full(cond.shape[1], dx_m * 1000)
        dy_mm = np.full(cond.shape[0], dy_m * 1000)
        Gh, Gv = calculate_conductances(cond, dx_mm, dy_mm)
        
        # Solve temperature field
        temp = solve_sparse(Gh, Gv, fixed_mask, fixed_values, verbose=False)
        
        # Update cavity conductivities based on new temperatures
        cond, lambda_list = update_cavity_conductivities(
            cond, cavities, temp, eps_hot, eps_cold
        )
        lambda_history.append(lambda_list)
        
        if verbose:
            lambda_str = ", ".join([f"{l:.4f}" for l in lambda_list])
            print(f"  Iter {iteration+1}: λ_eq = [{lambda_str}] W/mK")
        
        # Check convergence (max temperature change)
        if temp_prev is not None:
            max_delta_T = np.max(np.abs(temp - temp_prev))
            if verbose:
                print(f"    ΔT_max = {max_delta_T:.4f}K")
            if max_delta_T < cavity_tol:
                if verbose:
                    print(f"[cavity] Converged in {iteration+1} iterations")
                break
        
        temp_prev = temp.copy()
    else:
        if verbose:
            print(f"[cavity] Warning: Did not converge in {max_cavity_iterations} iterations")
    
    return temp, lambda_history


# --- Solving ---
def _native_grid(temp, Gh, Gv, fixed_mask, fixed_values):
    """Put all physical cells inside the C++ sweep, including insulated edges.

    The native kernels reserve their outer row/column for boundary values.
    A fixed ring with zero outgoing links makes an insulated edge a zero
    flux face without overwriting the edge cell or losing its heat capacity.
    """
    if temp.ndim != 2 or any(a.shape != temp.shape for a in (Gh, Gv, fixed_mask, fixed_values)):
        raise ValueError("Temperature, conductances and boundary arrays must share a 2D shape")
    field, gh, gv, values = (np.pad(np.asarray(a, dtype=np.float64, order="C"), 1)
                             for a in (temp, Gh, Gv, fixed_values))
    mask = np.pad(np.asarray(fixed_mask, dtype=np.int32, order="C"), 1, constant_values=1)
    gh[:, -2] = 0
    gv[-2, :] = 0
    np.copyto(field, values, where=mask.astype(bool))
    return field, gh, gv, mask, values


def _pointer(array):
    return array.ctypes.data_as(ctypes.POINTER(np.ctypeslib.as_ctypes_type(array.dtype)))


def solve(temp: np.ndarray,
          Gh: np.ndarray,
          Gv: np.ndarray,
          fixed_mask: np.ndarray,
          fixed_values: np.ndarray,
          max_iter: int = 100000,
          tol: float = 1e-7,
          omega: float = 1.90,
          batch_size: int = 5000,
          verbose: bool = True,
          progress_callback=None,
          backend: str = "sparse") -> np.ndarray:
    """
    Solve the temperature field for steady-state heat conduction.
    
    Args:
        temp: Initial temperature field (used as initial guess for SOR, ignored for sparse)
        Gh: Horizontal conductance matrix
        Gv: Vertical conductance matrix
        fixed_mask: Boolean mask of fixed temperature nodes
        fixed_values: Fixed temperature values
        max_iter: Maximum iterations (SOR only)
        tol: Convergence tolerance (SOR only)
        omega: SOR relaxation factor 1.85-1.95 typical (SOR only)
        batch_size: Iterations per batch for progress checking (SOR only)
        verbose: Print progress updates
        progress_callback: Optional callable(step, max_iter, diff) (SOR only)
        backend: Solver backend - "sparse" (default, direct solve) or "sor" (legacy iterative)
        
    Returns:
        Solved temperature field
    """
    # Use sparse direct solver by default
    if backend == "sparse":
        return solve_sparse(Gh, Gv, fixed_mask, fixed_values, verbose=verbose)
    
    # Legacy SOR solver path
    if backend != "sor":
        import warnings
        warnings.warn(f"Unknown backend '{backend}', falling back to 'sor'")
    
    _check_stationary_anchors(Gh, Gv, fixed_mask)
    lib = get_solver_lib()
    
    arrays = _native_grid(temp, Gh, Gv, fixed_mask, fixed_values)
    pointers = tuple(_pointer(a) for a in arrays)
    rows, cols = arrays[0].shape
    for k in range(0, max_iter, batch_size):
        count = min(batch_size, max_iter - k)
        diff = lib.solve_general_conductance(*pointers, rows, cols, count, omega, tol)
        step = k + count
        if verbose and step % 10000 == 0:
            print(f"  Iteration {step}/{max_iter}: Diff={diff:.2e}")
            
        if progress_callback:
            progress_callback(step, max_iter, diff)
        
        if diff < tol:
            if verbose:
                print(f"  Converged in {step} iterations (diff={diff:.2e})")
            return arrays[0][1:-1, 1:-1].copy()
    raise RuntimeError(f"SOR failed to converge in {max_iter} iterations")


class TransientSolver:
    """Implicit Euler for fixed links and reservoirs, with a reusable direct fallback."""

    def __init__(self, Gh, Gv, capacitance, fixed_mask, fixed_values):
        self.fixed = np.asarray(fixed_mask, dtype=bool)
        self.values = fixed_values
        self.gh, self.gv = Gh, Gv
        self.capacity = np.where(self.fixed, 0.0, capacitance)
        if not np.all(np.isfinite(self.capacity) & (self.capacity >= 0)):
            raise ValueError("Invalid thermal capacitance")
        self.matrix, self.rhs = build_sparse_system(Gh, Gv, self.fixed, fixed_values)
        self.direct_dt = None
        self.direct = None

    def _balanced(self, field, previous, dt, tol):
        # The free rows contain outgoing conduction. The inward flux at
        # reservoirs must equal the total rate of heat storage.
        storage = self.capacity * (field - previous) / dt
        residual = self.matrix @ field.ravel() - self.rhs + storage.ravel()
        incoming = heat_flow_from_mask(field, self.gh, self.gv, self.fixed)
        scale = max(1.0, abs(incoming), np.abs(storage).sum())
        return (np.max(np.abs(residual)) <= tol and
                abs(storage.sum() - incoming) <= tol * scale)

    def advance(self, previous, dt, *, guess=None, max_iter=100, tol=1e-4, omega=1.0):
        if not (0 < dt < np.inf and tol > 0 and max_iter >= 1):
            raise ValueError("Invalid time step, tolerance or iteration limit")
        if previous.shape != self.capacity.shape:
            raise ValueError("Temperatures and capacitance must share the same grid")
        # A small temperature update alone can hide a large heat imbalance
        # at a highly conductive metal link.
        limit = max(1e-9, min(tol, 1e-7))
        if self.direct_dt != dt:
            lib = get_solver_lib()
            arrays = _native_grid(previous if guess is None else guess, self.gh, self.gv,
                                  self.fixed, self.values)
            old = np.pad(np.asarray(previous, dtype=np.float64, order="C"), 1)
            cap = np.pad(np.asarray(self.capacity, dtype=np.float64, order="C"), 1)
            pointers = tuple(_pointer(a) for a in (arrays[0], old, *arrays[1:3], cap, *arrays[3:]))
            for start in range(0, max_iter, 25):
                count = min(25, max_iter - start)
                diff = lib.solve_transient_step(*pointers, *old.shape, count, dt, omega)
                if diff < tol:
                    field = arrays[0][1:-1, 1:-1]
                    if self._balanced(field, previous, dt, limit):
                        return field.copy()

            self.direct = factorized((self.matrix + sparse.diags(self.capacity.ravel() / dt)).tocsc())
            self.direct_dt = dt
        rhs = self.rhs + (self.capacity * previous / dt).ravel()
        field = self.direct(rhs).reshape(previous.shape)
        if not self._balanced(field, previous, dt, limit):
            raise RuntimeError("Implicit time step failed the local or global heat balance")
        return field


def solve_transient(temp_current: np.ndarray,
                    temp_prev: np.ndarray,
                    Gh: np.ndarray,
                    Gv: np.ndarray,
                    capacitance: np.ndarray,
                    fixed_mask: np.ndarray,
                    fixed_values: np.ndarray,
                    dt: float,
                    steps: int = 1,
                    max_iter: int = 100,
                    tol: float = 1e-4,
                    omega: float = 1.0) -> np.ndarray:
    """
    Solve for the next time step(s) using Implicit Euler.
    
    Args:
        temp_current: Current temperature field (initial guess for new step)
        temp_prev: Temperature field at previous time step
        Gh, Gv: Conductance matrices
        capacitance: Node heat capacity [J/K]
        fixed_mask: Fixed node mask
        fixed_values: Fixed node values
        dt: Time step [s]
        steps: Number of time steps to perform (usually 1)
        max_iter: Max SOR iterations per step
        tol: Convergence tolerance
        omega: SOR relaxation factor
        
    Returns:
        Updated temperature field (new time step)
    """
    if dt <= 0 or steps < 1 or max_iter < 1:
        raise ValueError("Time step, steps and iterations must be positive")
    if temp_current.shape != temp_prev.shape or temp_current.shape != capacitance.shape:
        raise ValueError("Temperatures and capacitance must share the same grid")

    solver = TransientSolver(Gh, Gv, capacitance, fixed_mask, fixed_values)
    for _ in range(steps):
        temp_current = solver.advance(temp_prev, dt, guess=temp_current, max_iter=max_iter,
                                      tol=tol, omega=omega)
        temp_prev = temp_current
    return temp_current


# --- Psi / fRsi Calculation ---
def heat_flow_from_mask(temp: np.ndarray, Gh: np.ndarray, Gv: np.ndarray,
                        mask: np.ndarray) -> float:
    """Net heat leaving a region in W/m. Each crossing link is counted once."""
    # A positive link flow points right/up. Reverse it if the masked cell
    # is the second endpoint. Absolute values would lose real flow reversals.
    region = np.asarray(mask, dtype=bool)
    total = 0.0
    for g, a, b in ((Gh, np.s_[:, :-1], np.s_[:, 1:]),
                    (Gv, np.s_[:-1, :], np.s_[1:, :])):
        crossing = region[a] != region[b]
        flow = g[a][crossing] * (temp[a][crossing] - temp[b][crossing])
        total += np.sum(np.where(region[a][crossing], flow, -flow))
    return float(total)


def surface_temperatures(temp, Gh, Gv, grid_map, air_mask, dx_m, dy_m, resistance,
                         *, origin_mm=None, cond=None, segments=False):
    """Return solid-face temperatures, material IDs and face lengths in metres.

    Use the actual solved link heat flow to recover the temperature drop
    across the air film. A corner cell can contribute two different faces.
    With a grid origin, also return the x and y midpoints of those faces
    in model coordinates (mm), in exactly the same order as the readings.
    """
    temperatures, materials, lengths = [], [], []
    if origin_mm is not None:
        x_edges = origin_mm[0] + np.r_[0., np.cumsum(dx_m * 1000)]
        y_edges = origin_mm[1] + np.r_[0., np.cumsum(dy_m * 1000)]
        xs, ys, lines = [], [], []
    for side, (y, x), air, solid, area, depth in interface_faces(grid_map, air_mask, dx_m, dy_m):
        g = Gh[y, x] if side in ("left", "right") else Gv[y, x]
        q = g * (temp[air] - temp[solid])
        # Reconstruct from the solid. This automatically uses the film actually
        # applied on this face, including material and side-specific overrides.
        if cond is not None:
            temperatures.append(temp[solid] + q * depth / (2 * cond[solid] * area))
        else:
            temperatures.append(temp[air] - q * resistance / area)
        materials.append(grid_map[solid])
        lengths.append(area)
        if origin_mm is not None:
            if side in ("left", "right"):
                xs.append(x_edges[x + 1])
                ys.append((y_edges[y] + y_edges[y + 1]) / 2)
            else:
                xs.append((x_edges[x] + x_edges[x + 1]) / 2)
                ys.append(y_edges[y + 1])
            if segments:
                half = area * 500
                dx, dy = (0, half) if side in ("left", "right") else (half, 0)
                lines.append(np.column_stack((xs[-1] - dx, ys[-1] - dy,
                                              xs[-1] + dx, ys[-1] + dy)).reshape(-1, 2, 2))
    values = np.concatenate(temperatures), np.concatenate(materials), np.concatenate(lengths)
    if origin_mm is None:
        return values
    values = (*values, np.concatenate(xs), np.concatenate(ys))
    return (*values, np.concatenate(lines)) if segments else values


def detached_window_conductance(cond, dx, dy, window, indoor, rsi, rse):
    """Solve the detached horizontal window section at a unit air temperature drop.

    Cut adiabatically at the frame base and the far glass edge. Preserve
    room air, replace the exterior reveal, rails and insulation by outdoor
    air, and retain the actual frame, sash and glass cells on the same mesh.
    """
    from backend.core.geometry import MaterialID
    from backend.core.boundary import apply_film_coefficients

    rows, cols = np.nonzero(window)
    if not rows.size:
        raise ValueError("Window reference requires a frame or glazing")
    ys = slice(rows.min(), rows.max() + 1)
    xs = slice(max(0, cols.min() - 1), cols.max() + 2)
    solid, inside = window[ys, xs], indoor[ys, xs]
    grid = np.where(solid, MaterialID.FRAME, np.where(inside, MaterialID.AIR_INT, MaterialID.AIR_EXT))
    if not solid.any(axis=1).all() or solid[:, [0, -1]].any():
        raise ValueError("Window reference needs a continuous section with air space on both sides")
    k = cond[ys, xs]
    gh, gv = calculate_conductances(k, dx[xs], dy[ys])
    apply_film_coefficients(gh, gv, grid, k, dx[xs], dy[ys],
                            {MaterialID.AIR_INT: rsi, MaterialID.AIR_EXT: rse})
    field = solve_sparse(gh, gv, ~solid, inside.astype(float), verbose=False)
    conductance = heat_flow_from_mask(field, gh, gv, inside)
    if conductance <= 0:
        raise ValueError("The reference window needs both interior and exterior exposure")
    return conductance


def reference_conductance(components, conductivities, rsi, rse):
    """Sum U times projected length for the specified 1D reference in W/(m·K)."""
    if not components:
        return None
    total = 0.0
    for component in components:
        values = (component.length_mm, component.u_value, *component.layers_mm.values())
        if any(isinstance(v, str) for v in values):
            raise ValueError("Unresolved variable in Ψ reference")
        u = component.u_value
        if u is None:
            resistance = rsi + rse
            for material, thickness_mm in component.layers_mm.items():
                k = conductivities.get(material)
                if k is None or not np.isfinite(k) or k <= 0:
                    raise ValueError(f"Missing or invalid conductivity for Ψ reference material {material}")
                resistance += thickness_mm / (1000 * k)
            u = 1.0 / resistance
        total += component.length_mm / 1000 * u
    return total


def calculate_thermal_results(temp: np.ndarray,
                               Gh: np.ndarray,
                               Gv: np.ndarray,
                               grid_map: np.ndarray,
                               mask_int: np.ndarray,
                               dx_m: float,
                               rsi: float = RSI_WALL,
                               t_int: float = TEMP_INT,
                               t_ext: float = TEMP_EXT) -> Dict:
    """Uniform square-cell results using conductances including the air films."""
    flux = heat_flow_from_mask(temp, Gh, Gv, mask_int)
    ny, nx = temp.shape
    surfaces, _, _ = surface_temperatures(
        temp, Gh, Gv, grid_map, mask_int, np.full(nx, dx_m), np.full(ny, dx_m), rsi
    )
    minimum = float(surfaces.min()) if surfaces.size else None
    delta = t_int - t_ext
    return {
        "L2D": flux / delta if delta else None,
        "fRsi": (minimum - t_ext) / delta if delta and minimum is not None else None,
        "MinT": minimum,
    }


# --- Plotting ---
def plot_temperature_map(temp_grid: np.ndarray,
                         width_mm: float,
                         height_mm: float,
                         filename: Union[str, BinaryIO, None],
                         title: str,
                         wall_thick_mm: Optional[float] = None,
                         grid_size_mm: Optional[float] = None,
                         x_coords: Optional[np.ndarray] = None,
                         y_coords: Optional[np.ndarray] = None,
                         cold_spot: Optional[Dict] = None):
    """
    Plot temperature distribution with isotherm contour lines.
    Supports both uniform (imshow) and adaptive (pcolormesh) grids.
    
    If filename is None, returns a BytesIO buffer containing the PNG.
    If filename is str, saves to that path and returns filename.
    If filename is a file-like object, saves to it and returns it.
    """
    plt.figure(figsize=(10, 8))
    
    if x_coords is not None and y_coords is not None:
        # Adaptive Mesh: Use pcolormesh
        # x_coords, y_coords are face coordinates (len+1)
        X, Y = np.meshgrid(x_coords, y_coords)
        im = plt.pcolormesh(X, Y, temp_grid, cmap='jet', shading='flat')
    else:
        # Uniform Mesh: Use imshow
        # We need to correctly set extent if coordinates are shifted
        x_min, y_min = 0, 0
        if x_coords is not None and y_coords is not None:
             x_min, y_min = x_coords[0], y_coords[0]
             
        im = plt.imshow(temp_grid, cmap='jet', origin='lower',
                        extent=[x_min, x_min + width_mm, y_min, y_min + height_mm])
                        
    plt.gca().set_aspect('equal', adjustable='box')
    plt.colorbar(im, label='Temperature [°C]')
    
    # Add isotherms
    min_t = np.min(temp_grid)
    max_t = np.max(temp_grid)
    step = 2.0
    
    # Reserve label space in display units so close isotherms do not overlap.
    # The dashed line gets first choice, including on a finely graded mesh.
    ax = plt.gca()
    ax.apply_aspect()
    occupied = []

    def add_boundary_labels(cs):
        for level, segments in zip(cs.levels, cs.allsegs):
            for vertices in segments:
                if len(vertices) < 2:
                    continue
                for x, y in (vertices[0], vertices[-1]):
                    if np.isclose(y, yc[0]):
                        offset, ha, va = (0, 4), "center", "bottom"
                    elif np.isclose(x, xc[0]):
                        offset, ha, va = (4, 0), "left", "center"
                    else:
                        continue
                    px, py = ax.transData.transform((x, y)) / ax.figure.dpi
                    if any(abs(px - a) < 0.47 and abs(py - b) < 0.20 for a, b in occupied):
                        continue
                    occupied.append((px, py))
                    plt.annotate(f"{level:.1f}°C", (x, y), xytext=offset,
                                 textcoords="offset points", fontsize=7,
                                 ha=ha, va=va, alpha=0.9, clip_on=True,
                                 bbox=dict(boxstyle="round,pad=0.1", fc="white", ec="none", alpha=0.6))
                    break

    if max_t > min_t and min(temp_grid.shape) >= 2:
        # Regular levels (excluding 12.6)
        levels = np.arange(np.ceil(min_t), np.floor(max_t) + 1, step)
        levels = levels[np.abs(levels - 12.6) > 0.05]
        
        if len(levels) > 0 or (min_t < 12.6 < max_t):
            # Setup coordinates for contour
            if x_coords is not None and y_coords is not None:
                xc = (x_coords[:-1] + x_coords[1:]) / 2.0
                yc = (y_coords[:-1] + y_coords[1:]) / 2.0
                X_cen, Y_cen = np.meshgrid(xc, yc)
            else:
                xc = np.linspace(0, width_mm, temp_grid.shape[1])
                yc = np.linspace(0, height_mm, temp_grid.shape[0])
                X_cen, Y_cen = np.meshgrid(xc, yc)

            if min_t < 12.6 < max_t:
                critical = plt.contour(X_cen, Y_cen, temp_grid, levels=[12.6],
                                       colors='black', linewidths=0.8, alpha=0.8, linestyles='dashed')
                add_boundary_labels(critical)

            if len(levels) > 0:
                regular = plt.contour(X_cen, Y_cen, temp_grid, levels=levels,
                                      colors='black', linewidths=0.5, alpha=0.6, linestyles='solid')
                add_boundary_labels(regular)
    
    # Title
    full_title = title
    extras = []
    if wall_thick_mm is not None:
        extras.append(f"Wall {wall_thick_mm:g} mm")
    if grid_size_mm is not None:
        extras.append(f"Grid {grid_size_mm:g} mm")
    if cold_spot:
        plt.plot(cold_spot["x_mm"], cold_spot["y_mm"], "o", markersize=10,
                 markeredgewidth=2, markeredgecolor="black", markerfacecolor="white",
                 zorder=5, clip_on=False)
        extras.append(f"Surface minimum {cold_spot['value']:.2f} °C on {cold_spot['material']}")
    if extras:
        full_title += f"\n({', '.join(extras)})"
    
    plt.title(full_title)
    plt.xlabel('Depth [mm]')
    plt.ylabel('Facade Length [mm]')
    
    # Set axis limits to match domain (pcolormesh doesn't auto-set tight??)
    # Set axis limits to match domain
    if x_coords is not None and y_coords is not None:
        plt.xlim(x_coords[0], x_coords[-1])
        plt.ylim(y_coords[0], y_coords[-1])
    else:
        plt.xlim(0, width_mm)
        plt.ylim(0, height_mm)
    
    if filename is None:
        buf = BytesIO()
        plt.savefig(buf, dpi=150)
        plt.close()
        buf.seek(0)
        return buf
    elif isinstance(filename, str):
        plt.savefig(filename, dpi=150)
        plt.close()
        return filename
    else:
        # Assume file-like
        plt.savefig(filename, dpi=150)
        plt.close()
        return filename


def plot_geometry(grid_map: np.ndarray,
                  width_mm: float,
                  height_mm: float,
                  filename: Union[str, BinaryIO, None] = "geometry_debug.png",
                  x_coords: Optional[np.ndarray] = None,
                  y_coords: Optional[np.ndarray] = None,
                  equal_aspect: bool = False,
                  highlight_bbox: Optional[Tuple[float, float, float, float]] = None,
                  material_names: Optional[Dict[int, str]] = None,
                  material_colors: Optional[Dict[int, str]] = None):
    """
    Plot material ID map for geometry verification.
    
    Args:
        grid_map: Material ID grid
        width_mm: Domain width in mm
        height_mm: Domain height in mm
        filename: Output filename
        x_coords: X face coordinates (for adaptive mesh)
        y_coords: Y face coordinates (for adaptive mesh)
        equal_aspect: If True, use equal aspect ratio (shows true proportions)
        highlight_bbox: Optional bounding box to highlight (x, y, w, h)
        material_names: Optional mapping of material ID to name for legend
        material_colors: Optional mapping of material ID to hex color string
    """
    # Adjust figure size based on aspect ratio
    aspect = width_mm / height_mm
    if equal_aspect:
        fig_width = 12
        fig_height = max(3, fig_width / aspect)  # Minimum height for readability
    else:
        fig_width, fig_height = 12, 10
    
    plt.figure(figsize=(fig_width, fig_height))
    
    # Derive color range from actual material IDs
    unique_mats = np.unique(grid_map)
    n_materials = len(unique_mats)
    
    # Construct a custom colormap that matches the unique materials in order
    from matplotlib.colors import ListedColormap
    
    # Default fallback palette
    fallback_cmap = plt.get_cmap('tab20' if n_materials > 10 else 'tab10', max(n_materials, 10))
    
    color_list = []
    for i, m_id in enumerate(unique_mats):
        if material_colors and m_id in material_colors:
            color_list.append(material_colors[m_id])
        else:
            # Fallback to standard palette
            color_list.append(fallback_cmap(i))
            
    cmap = ListedColormap(color_list)
    
    # Create normalized version for proper coloring
    # Map unique materials to sequential indices 0..N-1
    mat_to_idx = {m: i for i, m in enumerate(unique_mats)}
    grid_normalized = np.vectorize(lambda x: mat_to_idx[x])(grid_map)
    
    if x_coords is not None and y_coords is not None:
        X, Y = np.meshgrid(x_coords, y_coords)
        # vmin/vmax range matches 0..N-1 indices
        im = plt.pcolormesh(X, Y, grid_normalized, cmap=cmap, shading='flat', 
                           vmin=0, vmax=n_materials-1)
        
        # Set limits based on coords
        plt.xlim(x_coords[0], x_coords[-1])
        plt.ylim(y_coords[0], y_coords[-1])
    else:
        im = plt.imshow(grid_normalized, cmap=cmap, origin='lower',
                        extent=[0, width_mm, 0, height_mm], 
                        interpolation='nearest', vmin=0, vmax=n_materials-1)
        # Default limits
        plt.xlim(0, width_mm)
        plt.ylim(0, height_mm)
    
    # Create patches for legend instead of colorbar for clear categorical labeling
    from matplotlib.patches import Patch
    
    legend_handles = []
    
    # Helper to clean up labels
    def get_label(m_id):
        if material_names and m_id in material_names:
            return material_names[m_id]
        return str(m_id)

    # For each material index (0..N-1), use the explicit color from our list
    for i, m_id in enumerate(unique_mats):
        color = color_list[i]
        label = get_label(int(m_id))
        legend_handles.append(Patch(color=color, label=label))
    
    # Place legend outside: upper left anchored to the right of the plot
    plt.legend(handles=legend_handles, bbox_to_anchor=(1.02, 1), loc='upper left', borderaxespad=0., title="Materials")
    
    if equal_aspect:
        plt.gca().set_aspect('equal', adjustable='box')
                        
    plt.title(f'Geometry: {filename}')
    plt.xlabel('Depth [mm]')
    plt.ylabel('Facade Length [mm]')
    
    # Draw highlight box if specified
    if highlight_bbox is not None:
        from matplotlib.patches import Rectangle
        ax = plt.gca()
        x, y, w, h = highlight_bbox
        rect = Rectangle((x, y), w, h, linewidth=2.5, 
                          edgecolor='red', facecolor='none', linestyle='--')
        ax.add_patch(rect)
    
    plt.grid(True, color='white', alpha=0.3)
    
    # Adjust layout to accommodate external legend
    plt.tight_layout()
    # Adjust layout to accommodate external legend
    plt.tight_layout()
    
    if filename is None:
        buf = BytesIO()
        plt.savefig(buf, dpi=150, bbox_inches='tight')
        plt.close()
        buf.seek(0)
        return buf
    elif isinstance(filename, str):
        plt.savefig(filename, dpi=150, bbox_inches='tight')
        plt.close()
        return filename
    else:
        plt.savefig(filename, dpi=150, bbox_inches='tight')
        plt.close()
        return filename
